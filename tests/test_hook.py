"""The hook: tracks and decision indexes when a prompt names a project, the domain rules, scene rules on prompts and
tool calls, map rows, plans, compaction (lessons, touched projects), PreCompact, the Stop check and the worker's brief."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import harness_copy
from memo_cross import hook
from memo_cross.cli import main
from memo_cross.core import Memory

HARNESS_HOOKS = os.environ.get("MEMOTREE_HARNESS_HOOKS", "")     # a harness's hooks/ to compare with (optional)


def write(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode, encoding="utf-8") as f:
        f.write(text)


class HookTest(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="memocross_w_")
        self.alpha = os.path.join(self.root, "projects", "alpha")
        self.beta = os.path.join(self.root, "projects", "beta")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [{"type": "harness", "home": self.root}]}

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def hk(self, tool="claude", cfg=None):
        return hook.Hook(Memory(cfg or self.cfg, "test"), tool)

    def run_hook(self, event, tool="claude", cfg=None, **fields):
        h = dict({"hook_event_name": event, "session_id": "s1", "cwd": self.beta}, **fields)
        return self.hk(tool, cfg).run(h)

    def prompt(self, text, **kw):
        return self.run_hook("UserPromptSubmit", prompt=text, **kw)

    def transcript(self, rows):
        p = os.path.join(self.work, "t.jsonl")
        write(p, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        return p

    # --- tracks ----------------------------------------------------------------------------------------
    def test_first_prompt_marks_the_working_project(self):
        self.assertNotIn("の最新の track", self.run_hook("SessionStart", source="startup"))
        self.assertNotIn("の最新の track", self.prompt("続きをやって"))      # the first prompt: cwd marked as shown
        self.assertNotIn("の最新の track", self.prompt("beta の続き"))       # already in the context
        out = self.run_hook("SessionStart", source="startup", cfg=dict(self.cfg, hook={"startup_track": True}))
        self.assertIn("%s の最新の track" % os.path.join(self.beta, "AGENTS.md"), out)

    def test_named_project_once_then_again_when_changed(self):
        out = self.prompt("Alpha の結果を見て")
        self.assertIn("%s の最新の track" % os.path.join(self.alpha, "AGENTS.md"), out)
        self.assertIn("S1 Use an angle restraint", out)
        self.assertNotIn("%s の最新の track" % os.path.join(self.alpha, "AGENTS.md"), self.prompt("alpha をもう一度"))
        write(os.path.join(self.alpha, "AGENTS.md"), "\n- 2026-11-27：新しい行\n", "a")
        self.assertIn("新しい行", self.prompt("al の続き"))

    def test_skill_line_is_localized_bounded_and_shown_once_per_session(self):
        for name in ("figure-layout", "figure-review", "unlisted-figures"):
            write(os.path.join(self.root, "skills", name, "SKILL.md"),
                  "---\ndescription: 図解を描くときに読む。Use this skill to render a diagram. "
                  "A longer description must fit within sixty characters.\n---\n")
        h = "この作業に関わる skill："
        task = "figure-layout と figure-review を使って図解を描く"
        self.assertNotIn(h, self.prompt("図解"))
        line, = [line for line in self.prompt(task).splitlines() if line.startswith(h)]
        self.assertEqual(line.count("（"), 3)
        self.assertIn("figure-layout（図解を描くときに読む。", line)
        self.assertIn("figure-review（図解を描くときに読む。", line)
        self.assertTrue(line.endswith("（Skill tool で参照）"))
        self.assertNotIn("must fit within sixty", line)
        self.assertNotIn(h, self.prompt(task))
        self.assertNotIn(h, self.prompt(task, cwd=self.alpha))
        english = self.prompt("Use figure-layout to render a diagram", session_id="english",
                              cfg=dict(self.cfg, language="en"))
        self.assertIn("Skills for this task: figure-layout (", english)
        self.assertIn("(read with the Skill tool)", english)

    def test_a_skill_line_cut_for_budget_is_not_marked_as_shown(self):
        write(os.path.join(self.root, "skills", "slide-design", "SKILL.md"),
              "---\ndescription: Build an accessible slide layout using clear typography.\n---\n")
        hk, st = self.hk(), {}
        task = "Design a slide layout"
        self.assertEqual(hk.skill_line(task, st, 10), "")
        self.assertNotIn("skills", st)
        self.assertIn("slide-design", hk.skill_line(task, st, 200))

    @unittest.skipUnless(hook.fcntl, "requires POSIX flock")
    def test_contended_state_renders_from_snapshot_without_saving(self):
        self.assertIn("S1 Use an angle restraint", self.prompt("alpha", cwd=self.work))
        path = Path(self.cfg["state_dir"], "hook", "s1.json")
        before = path.read_bytes()
        with open(str(path) + ".lock", "a") as lock, mock.patch.object(hook, "STATE_LOCK_WAIT", 0.05):
            hook.fcntl.flock(lock, hook.fcntl.LOCK_EX)
            out = self.prompt("alpha beta", cwd=self.work)
        self.assertIn("/beta/AGENTS.md の最新の track", out)
        self.assertNotIn("S1 Use an angle restraint", out)
        self.assertEqual(path.read_bytes(), before)
        self.assertIn("/beta/AGENTS.md の最新の track", self.prompt("beta", cwd=self.work))

    def test_save_failure_keeps_client_output_and_releases_session_lock(self):
        state = Path(self.cfg["state_dir"], "hook")
        m = Memory(self.cfg, "test")

        def run(session):
            h = {"hook_event_name": "UserPromptSubmit", "session_id": session, "cwd": self.work, "prompt": "alpha"}
            out = io.BytesIO()
            hook.main("claude", m, io.BytesIO(json.dumps(h).encode()), out)
            return out.getvalue()

        normal = run("normal")
        replace = os.replace

        def deny(src, dst):
            if Path(dst) == state / "denied.json":
                raise PermissionError("session snapshot")
            return replace(src, dst)

        with mock.patch.object(hook.os, "replace", side_effect=deny):
            self.assertEqual(run("denied"), normal)
        self.assertTrue(normal)
        self.assertFalse((state / "denied.json").exists())
        self.assertEqual(list(state.glob(".session-*")), [])
        self.assertEqual(run("denied"), normal)
        self.assertTrue((state / "denied.json").exists())

    def test_directory_name_names_the_project(self):
        self.assertIn("%s の最新の track" % os.path.join(self.alpha, "AGENTS.md"), self.prompt("projects/alpha/LOG.md を見て"))

    def test_project_separator_variants_and_standalone_aliases(self):
        cfg = dict(self.cfg, projects={"alpha": {"aliases": ["ion_pump_qm", "beta-report", "methods review"]}})
        h = self.hk(cfg=cfg)
        alpha = os.path.join(self.alpha, "AGENTS.md")
        for name in ("Ion pump qm", "ION-pump_QM", "methods-review", "BETA report", "beta-report"):
            with self.subTest(name=name):
                self.assertEqual(h.named("Read " + name + "."), [alpha])
        for prompt in ("read the methods", "read the review", "foo-ion pump qm-bar", "ion, pump, qm", "ion\npump qm"):
            with self.subTest(prompt=prompt):
                self.assertEqual(h.named(prompt), [])

    def test_separator_variants_must_have_one_owner(self):
        cfg = dict(self.cfg, projects={"alpha": {"aliases": ["run-log"]}, "beta": {"aliases": ["run_log"]}})
        h = self.hk(cfg=cfg)
        self.assertEqual(h.named("Read RUN LOG"), [])
        self.assertEqual(h.named("Read RUN-LOG"), [os.path.join(self.alpha, "AGENTS.md")])

    def test_recall_words_as_the_harness(self):
        self.prompt("最初の発言")
        self.prompt("alpha を見て")
        out = self.prompt("前に決めたこと覚えてる？")
        self.assertIn("%s の最新の track" % os.path.join(self.alpha, "AGENTS.md"), out)
        self.assertIn("%s の最新の track" % os.path.join(self.beta, "AGENTS.md"), out)
        self.assertNotIn("の最新の track", self.prompt("do you remember?"))
        cfg = dict(self.cfg, hook={"recall_words": r"\bremember\b"})
        self.assertIn("の最新の track", self.prompt("do you remember?", cfg=cfg))

    def test_long_track_keeps_constraints_first(self):
        write(os.path.join(self.alpha, "AGENTS.md"), "\n## 参照先\n" + ("- " + "x" * 80 + "\n") * 120, "a")
        out = hook.track_text("alpha", self.alpha, 900)
        self.assertLessEqual(len(out), 900)
        self.assertIn("S1 Use an angle restraint", out)
        self.assertIn("（ここまで。続きは %s）" % os.path.join(self.alpha, "AGENTS.md"), out)
        codex = self.prompt("alpha", tool="codex")
        self.assertLessEqual(len(codex), hook.TOTAL["codex"])
        self.assertIn("S2 Report energies", codex)

    def test_dry_run_matches_fresh_hook_and_never_uses_session_state(self):
        prompt = "alpha の続き"
        command = "qsub run.pbs"
        for tool in ("claude", "codex"):
            with self.subTest(tool=tool):
                state = Path(self.work, "state-" + tool)
                cfg = dict(self.cfg, state_dir=str(state))
                config = Path(self.work, tool + ".json")
                config.write_text(json.dumps(cfg), encoding="utf-8")
                expected = self.prompt(prompt, cwd=self.alpha, cfg=cfg, tool=tool)
                out = self.run_hook("PreToolUse", cfg=cfg, tool=tool, cwd=self.alpha,
                                    tool_name="Bash" if tool == "claude" else "exec_command",
                                    tool_input={"command": command})
                context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
                self.assertNotIn("の最新の track", self.prompt(prompt, cwd=self.alpha, cfg=cfg, tool=tool))

                def snapshot():
                    return {p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                            for p in [state, *state.rglob("*")]}

                before = snapshot()
                with (redirect_stdout(io.StringIO()) as buf,
                      mock.patch.object(hook.Hook, "load", side_effect=AssertionError("session read")),
                      mock.patch.object(hook.Hook, "save", side_effect=AssertionError("session write")),
                      mock.patch.object(hook.Hook, "flush_log", side_effect=AssertionError("log write"))):
                    self.assertEqual(main(["--config", str(config), "hook", tool, "--dry-run", "--prompt",
                                           prompt, "--cwd", self.alpha, "--tool-command", command]), 0)
                self.assertEqual(snapshot(), before)
                text = buf.getvalue()
                self.assertIn(expected, text)
                self.assertIn(context, text)
                self.assertIn("hook の出力：計 %d 字" % (len(expected) + len(context)), text)
                self.assertIn("## 当たった project\n- alpha", text)
                self.assertIn("- ジョブ:1", text)
                self.assertIn("- alpha:S1", text)
                self.assertIn("## 当たった決定\n- alpha:D2", text)

    def test_dry_run_diagnoses_cuts_without_creating_state(self):
        with mock.patch.dict(hook.TOTAL, {"codex": 400}), redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(hook.dry_run("codex", self.cfg, "alpha qsub", self.beta), 0)
        text = buf.getvalue()
        self.assertIn("## 字数で省いた項目", text)
        self.assertIn("- omitted: " + os.path.join(self.alpha, "AGENTS.md"), text)
        self.assertIn("- decision index: alpha:D2", text)
        self.assertFalse(os.path.exists(self.cfg["state_dir"]))

    # --- decision indexes ---------------------------------------------------------------------------
    def test_decision_index_after_a_printed_track(self):
        out = self.prompt("alpha の続き")
        ix = out.index("alpha の決定の索引")
        self.assertGreater(ix, out.index("の最新の track"))
        self.assertIn("- 計算：D2・D3（2 件）", out)
        self.assertIn("- 却下：× 1 件", out)
        self.assertNotIn("ωB97X-D", out[ix:])                     # headings and numbers only

    def test_working_projects_index_once_per_context(self):
        out = self.run_hook("SessionStart", source="startup", cwd=self.alpha)
        self.assertIn("alpha の決定の索引", out)
        self.assertNotIn("の最新の track", out)
        self.assertNotIn("の決定の索引", self.prompt("続き", cwd=self.alpha))
        self.assertIn("alpha の決定の索引", self.run_hook("SessionStart", source="compact", cwd=self.alpha))

    def test_named_indexes_and_constraints_precede_status_in_the_budget(self):
        gamma = os.path.join(self.work, "gamma")
        cfg = dict(self.cfg, sources=self.cfg["sources"] + [{"type": "project", "name": "gamma", "root": gamma}])
        for root in (self.alpha, self.beta, gamma):
            name = os.path.basename(root)
            write(os.path.join(root, "AGENTS.md"), "# Track\n\n## 現状\n" + ("- " + "x" * 200 + "\n") * 80
                  + "\n## 本 project 固有の制約\nS1 " + name + " constraint\n")
            write(os.path.join(root, "DECISIONS.md"), "## Settings\nD1 2026-11-29 · decision body\n")
        for tool in ("claude", "codex"):
            with self.subTest(tool=tool):
                out = self.prompt("alpha beta gamma", cfg=cfg, tool=tool, cwd=self.work)
                self.assertLessEqual(len(out), hook.TOTAL[tool])
                names = ("alpha", "beta", "gamma")
                for name in names:
                    self.assertIn("S1 " + name + " constraint", out)
                    self.assertIn(hook.IHEAD % name + "\n- Settings：D1", out)
                no_indexes = dict(cfg, exclude_paths=[os.path.join(root, "DECISIONS.md") for root in (self.alpha, self.beta, gamma)])
                plain = self.prompt("alpha beta gamma", cfg=no_indexes, tool=tool, cwd=self.work, session_id="no_indexes")
                index_heads = tuple(hook.IHEAD % name for name in names)
                self.assertEqual("\n\n".join(b for b in out.split("\n\n") if not b.startswith(index_heads)), plain)

    def test_oversized_constraints_name_each_omitted_id_and_keep_index_pointers(self):
        for root in (self.alpha, self.beta):
            letter = os.path.basename(root)[0]
            write(os.path.join(root, "AGENTS.md"), "# Track\n\n## 本 project 固有の制約\n"
                  + "S1 " + letter * 2700 + "\n  Continuation of S1\n"
                  + "S2 " + letter * 4800 + "\nS3 " + letter * 4800 + "\n")
            write(os.path.join(root, "DECISIONS.md"), "## " + "x" * hook.INDEX_MAX + "\nD1 2026-11-29 · decision body\n")
        out = self.prompt("alpha beta", cwd=self.work)
        self.assertLessEqual(len(out), hook.TOTAL["claude"])
        self.assertEqual(out.count("Continuation of S1"), 2)
        for root in (self.alpha, self.beta):
            self.assertIn("（ここまで。続きは %s） (S2, S3)" % os.path.join(root, "AGENTS.md"), out)
        pointer = hook.SKIP % "、".join(os.path.join(root, "DECISIONS.md") for root in (self.alpha, self.beta))
        self.assertIn(pointer, out)
        self.assertEqual(out.count(hook.SKIP.split("%s")[0]), 1)
        roots = (self.alpha, self.beta)
        cfg = dict(self.cfg, sources=[{"type": "project", "root": root, "name": os.path.basename(root)}
                                      for root in roots])
        omitted = [os.path.join(root, "AGENTS.md") + " (S1, S2, S3)" for root in roots]
        fallback = hook.REST % "、".join(omitted)
        # Omit the tracks and leave exactly enough space for their paths and IDs, regardless of TMPDIR.
        with mock.patch.object(hook, "TRACK_MAX", 0), mock.patch.dict(hook.TOTAL, {"claude": len(fallback)}):
            out = self.hk(cfg=cfg).event("UserPromptSubmit", {"prompt": "alpha beta", "cwd": self.work}, {})
        self.assertEqual(out, fallback)

    def test_decision_bodies_are_off_by_default(self):
        write(os.path.join(self.alpha, "DECISIONS.md"), "## Calculation\nD1 2026-11-29 · Configure orbital thresholds.\n")
        self.assertNotIn("alpha:D1 2026", self.prompt("alpha orbital thresholds", cwd=self.work))

    @mock.patch.object(hook, "DECISION_MAX", 1200)
    def test_spare_room_shows_at_most_three_whole_ranked_decisions(self):
        path = os.path.join(self.alpha, "DECISIONS.md")
        write(path, "## Calculation\n"
              "D1 2026-11-29 · Configure orbital thresholds for closed shells.\n"
              "D2 2026-11-29 · Use orbital thresholds after calibration.\n"
              "D3 2026-11-29 · Log orbital thresholds with each case.\n"
              "D4 2026-11-29 · Add orbital thresholds to the appendix.\n"
              "D5 2026-11-29 · 〔保留〕 orbital thresholds orbital thresholds\n")
        write(os.path.join(self.alpha, "log", "decisions_replaced.md"),
              "D6 2026-11-29 · Old orbital thresholds orbital thresholds\n")
        with mock.patch.object(Memory, "refresh", side_effect=AssertionError("full search index")):
            out = self.prompt("alpha orbital thresholds", cwd=self.work)
        lines = [line for line in out.splitlines() if line.startswith("alpha:D")]
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(line.removeprefix("alpha:") in Path(path).read_text().splitlines()[1:5] for line in lines))
        self.assertNotIn("Old orbital thresholds", out)
        excluded = dict(self.cfg, exclude_paths=[path])
        self.assertNotIn("alpha:D", self.prompt("alpha orbital thresholds", cfg=excluded, cwd=self.work))

    @mock.patch.object(hook, "DECISION_MAX", 1200)
    def test_ranked_decisions_use_spare_room_and_skip_oversized_bodies(self):
        second = "D2 2026-11-29 · calibrate orbital thresholds. " + "y" * 480
        write(os.path.join(self.alpha, "DECISIONS.md"), "## Calculation\n"
              + "D1 2026-11-29 · orbital thresholds " + "x" * 1200 + "\n"
              + second + "\n")
        out = self.prompt("alpha orbital thresholds", cwd=self.work)
        self.assertNotIn("alpha:D1", out)
        self.assertIn("alpha:" + second, out)
        with mock.patch.dict(hook.TOTAL, {"claude": 650}):
            out = self.hk().event("UserPromptSubmit", {"prompt": "alpha orbital thresholds", "cwd": self.work}, {})
        self.assertLessEqual(len(out), 650)
        self.assertNotIn("alpha:D2", out)

    def test_index_from_the_body_and_long_lists(self):
        lines = ["# beta", "", "<!-- 索引：record が作る。手で直さない -->", "- 古い：D99（1 件）", "<!-- 索引ここまで -->", "", "## 文書"]
        lines += ["D%d 2026-01-%02d · 決定の本文 %d" % (i, 1 + i % 28, i) for i in range(1, 61)]
        lines += ["D61 2026-02-01 · 〔保留〕 まだ", "", "## 却下", "× 2026-01-02 · 案 · 理由"]
        write(os.path.join(self.beta, "DECISIONS.md"), "\n".join(lines) + "\n")
        full = hook.index(self.beta, 5000)
        self.assertIn("- 文書：D1・D2", full)
        self.assertNotIn("D99", full)
        self.assertNotIn("D61", full)                              # an inactive line
        minimum = hook.least(self.beta)
        budget = minimum + 40
        small = hook.index(self.beta, budget)
        self.assertLessEqual(len(small), budget)
        self.assertIn("…", small)
        self.assertIn("・D60（60 件）", small)                      # the newest numbers and the count
        self.assertIsNone(hook.index(self.beta, minimum - 1))

    # --- domain rules ---------------------------------------------------------------------------------
    def moved_rules(self):
        write(os.path.join(self.root, "RESEARCH.md"), "\n## 各 project の track から移した規則\n### alpha から\n"
              "- alpha の移した規則\n### gamma から\n- gamma の移した規則\n### 共通\n- Al と書く行\n", "a")

    def test_domain_rules_with_a_research_project(self):
        self.moved_rules()
        out = self.prompt("alpha の続き")
        self.assertIn("分野 研究 の共通の規則（%s" % os.path.join(self.root, "RESEARCH.md"), out)
        self.assertIn("Cite papers by DOI.", out)
        self.assertNotIn("Check the free nodes", out)              # a scene's section
        self.assertIn("- alpha の移した規則", out)
        self.assertIn("- Al と書く行", out)                         # a line naming an alias
        self.assertNotIn("gamma の移した規則", out)
        self.assertLess(out.index("の共通の規則（"), out.index("の最新の track"))
        self.assertNotIn("の共通の規則（", self.prompt("beta と alpha"))

    def test_domain_rules_at_startup_for_a_research_cwd(self):
        self.moved_rules()
        out = self.run_hook("SessionStart", source="startup", cwd=self.alpha)
        self.assertIn("alpha の移した規則", out)
        self.assertNotIn("shared rules", self.run_hook("SessionStart", source="startup", cwd=self.beta))

    # --- scenes ---------------------------------------------------------------------------------------
    def test_scene_on_prompt_words_once(self):
        out = self.prompt("qsub で投げて")
        self.assertIn("場面「ジョブ」の規則", out)
        self.assertIn("ID ジョブ:1", out)
        self.assertIn("- Never delete a job you did not submit.", out)
        self.assertNotIn("場面「ジョブ」", self.prompt("ジョブの状態は？"))

    def test_scene_on_a_tool_call(self):
        out = json.loads(self.run_hook("PreToolUse", tool_name="Bash", tool_input={"command": "qsub run.pbs"}, cwd=self.alpha))
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("場面「ジョブ」", ctx)
        self.assertIn("場面「研究のジョブ」", ctx)                  # alpha's field is 研究
        self.assertIn("- Point -o of the job script at the dated dir.", ctx)
        self.assertEqual(self.run_hook("PreToolUse", tool_name="Bash", tool_input={"command": "qsub b.pbs"}, cwd=self.alpha), "")

    def test_subagent_has_its_own_scene_state(self):
        call = dict(tool_name="Bash", tool_input={"command": "qsub run.pbs"}, cwd=self.beta)
        self.assertIn("場面「ジョブ」", self.run_hook("PreToolUse", **call))
        self.assertIn("場面「ジョブ」", self.run_hook("PreToolUse", agent_id="a1", **call))
        self.assertEqual(self.run_hook("PreToolUse", agent_id="a1", **call), "")

    def test_research_scene_not_outside_research(self):
        out = json.loads(self.run_hook("PreToolUse", tool_name="Write", tool_input={"file_path": "/x/run.pbs"}))
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("場面「ジョブ」", ctx)
        self.assertNotIn("研究のジョブ", ctx)

    def test_codex_command_list_and_workdir(self):
        out = self.run_hook("PreToolUse", tool="codex", tool_name="exec_command", cwd="",
                            tool_input={"command": ["bash", "-lc", "qsub a.pbs"], "workdir": self.alpha})
        self.assertIn("場面「研究のジョブ」", out)

    def test_worker_request_already_carrying_a_block(self):
        brief = self.hk().brief(self.beta, "qsub を流す")
        self.assertIn("場面「ジョブ」の規則", brief)
        self.assertNotIn("場面「ジョブ」", self.prompt(brief + hook.CTX_END + "qsub を流して"))

    def test_scene_log(self):
        out, err = io.BytesIO(), io.StringIO()
        h = {"hook_event_name": "UserPromptSubmit", "session_id": "s9", "cwd": self.beta, "prompt": "qsub"}
        path = os.path.join(self.work, "c.json")
        write(path, json.dumps(self.cfg))
        hook.main("claude", path, io.BytesIO(json.dumps(h).encode()), out)
        with open(os.path.join(self.work, "state", "scene_log.tsv"), encoding="utf-8") as f:
            log = f.read().splitlines()
        self.assertEqual(log[0].split("\t"), list(hook.LOGCOLS))
        row = log[1].split("\t")
        self.assertEqual((row[2], row[3], row[5], row[6], row[8], row[9]), ("claude", "UserPromptSubmit", "ジョブ", "ジョブ:1", "full", "word"))
        self.assertNotIn("Never delete", "\n".join(log))           # IDs only, never the text

    # --- compaction -------------------------------------------------------------------------------------
    def test_compaction_shows_again_with_lessons(self):
        write(os.path.join(self.root, "AGENTS.md"), "\n## 教訓（Lessons）\n- 誤った → 直した\n", "a")
        self.prompt("最初")
        self.prompt("alpha と qsub")
        out = self.run_hook("SessionStart", source="compact")
        self.assertIn("%s の最新の track" % os.path.join(self.alpha, "AGENTS.md"), out)
        self.assertNotIn("場面「ジョブ」", out)                      # the rules come again with their next tool call
        self.assertIn("%s の教訓" % os.path.join(self.root, "AGENTS.md"), out)
        self.assertIn("誤った → 直した", out)
        self.assertNotIn("%s の最新の track" % os.path.join(self.beta, "AGENTS.md"), out)   # the cwd track, unchanged
        self.assertNotIn("の最新の track", self.prompt("alpha"))
        again = self.run_hook("SessionStart", source="compact")       # nothing named or touched since
        self.assertIn("memo-cross：前に出した track", again)
        self.assertNotIn("場面「ジョブ」", again)
        call = {"tool_name": "Bash", "tool_input": {"command": "qsub run.pbs"}}
        self.assertIn("場面「ジョブ」", self.run_hook("PreToolUse", **call))

    def test_compaction_brings_touched_projects(self):
        tr = self.transcript([{"type": "assistant", "timestamp": "2099-01-01T00:00:00Z", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": os.path.join(self.alpha, "LOG.md")}}]}}])
        out = self.run_hook("SessionStart", source="compact", transcript_path=tr)
        self.assertIn("%s の最新の track" % os.path.join(self.alpha, "AGENTS.md"), out)

    def test_precompact(self):
        write(os.path.join(self.root, "AGENTS.md"), "\n## Compact Instructions\n- 要約は日本語で書く。\n", "a")
        write(os.path.join(self.alpha, "20261101_trial", "PLAN.md"), "| 段 | 内容 | 合格の条件 | 承認 | 状態 | 操作 |\n"
              "|---|---|---|---|---|---|\n| 1 | 試験 | 通る | 不要 | 済み | |\n| 2 | 本番 | 収束 | 要 | 未 | `qsub` |\n")
        with open(os.path.join(self.alpha, "AGENTS.md"), encoding="utf-8") as f:
            track = f.read()
        write(os.path.join(self.alpha, "AGENTS.md"), track.replace("1. Compare the barrier", "1. 段取りは `%s/20261101_trial/PLAN.md`。Compare the barrier" % self.alpha))
        out = self.run_hook("PreCompact", cwd=self.alpha)
        self.assertIn("要約は日本語で書く。", out)
        self.assertIn("今は段 2「本番」", out)
        self.assertIn("今は段 2「本番」", self.prompt("alpha"))   # plans also come with the tracks

    # --- map rows -----------------------------------------------------------------------------------------
    def test_map_rows(self):
        out = self.prompt("MDTool の既定と enzymes の棚")
        self.assertIn("- 知識 %s" % os.path.join(self.root, "knowledge", "tools", "mdtool.md"), out)
        self.assertIn("- 文献の棚 enzymes：酵素の速度論", out)
        self.assertNotIn("地図の行", self.prompt("MDTool"))
        self.prompt("alpha")
        row = self.prompt("alpha の場所はどこ")
        self.assertIn("- project alpha：別名 Alpha, al", row)
        self.assertNotIn("- project alpha", self.prompt("alpha"))

    def test_notifications_and_other_events(self):
        for note in ("<task-notification>alpha qsub</task-notification>", "[jobwait 123 done] alpha qsub"):
            out = self.prompt(note)
            self.assertNotIn("の最新の track", out)
            self.assertNotIn("scene", out)
        self.assertEqual(self.run_hook("Notification"), "")

    # --- Stop -----------------------------------------------------------------------------------------------
    def stop(self, *blocks, said=""):
        rows = [{"type": "user", "message": {"content": "直して"}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": said}] + list(blocks)}}]
        return self.run_hook("Stop", transcript_path=self.transcript(rows))

    def test_stop_check(self):
        out = json.loads(self.stop(said="値を間違えました。直しました。"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("間違えました", out["reason"])
        bash = {"type": "tool_use", "name": "Bash", "input": {"command": "record incident alpha 題 行"}}
        self.assertEqual(self.stop(bash, said="値を間違えました。"), "")
        self.assertEqual(self.stop(said="値を間違えました。incident でない：試算の言い直し"), "")
        self.assertEqual(self.stop(said="できました。"), "")
        self.assertEqual(self.run_hook("Stop", transcript_path=self.transcript([]), stop_hook_active=True), "")

    def test_stop_check_on_a_refused_call(self):
        rows = [{"type": "user", "message": {"content": "流して"}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                                          "content": "PreToolUse:Bash hook error: refused"}]}}]
        self.assertIn("hook による道具の呼び出しの拒否", self.run_hook("Stop", transcript_path=self.transcript(rows)))
        self.assertIn("a hook refused a tool call",
                      self.run_hook("Stop", transcript_path=self.transcript(rows), cfg=dict(self.cfg, language="en")))

    # --- the brief ------------------------------------------------------------------------------------------
    def test_brief(self):
        self.moved_rules()
        b = self.hk().brief(os.path.join(self.alpha, "runs"))
        self.assertTrue(b.startswith("memo-cross：alpha の決定の引き方と制約"))
        self.assertIn("S1 Use an angle restraint", b)
        self.assertIn("有効な決定 2 件", b)
        self.assertIn("### alpha から", b)
        self.assertLess(b.index("### alpha から"), b.index("### gamma から"))   # its own subsection first
        self.assertNotIn("ωB97X-D", b)
        beta = self.hk().brief(self.beta, "qsub を流す")
        self.assertIn("S1 Generate the CLI reference", beta)
        self.assertIn("場面「ジョブ」の規則", beta)
        self.assertNotIn("研究のジョブ", beta)
        self.assertEqual(self.hk().brief(self.work), "")

    def test_brief_main(self):
        out = io.BytesIO()
        path = os.path.join(self.work, "c.json")
        write(path, json.dumps(self.cfg))
        self.assertEqual(hook.brief_main(self.alpha, True, path, io.BytesIO("qsub".encode()), out), 0)
        self.assertIn("場面「研究のジョブ」", out.getvalue().decode())

    # --- configuration and failure ---------------------------------------------------------------------------
    def test_config_scenes_and_core_rules(self):
        rules = os.path.join(self.work, "rules.md")
        write(rules, "# Deploy\n\n## 必ず守る\n- Purge the CDN cache after a deploy.\n\n## Compact Instructions\n- keep ids\n")
        cfg = dict(self.cfg, sources=[{"type": "project", "name": "web", "root": self.beta}], core_rules=rules,
                   scenes=[{"name": "deploy", "prompt": "deploy", "command": "make deploy", "rules": rules}])
        self.assertIn("Purge the CDN cache", self.run_hook("UserPromptSubmit", cfg=cfg, prompt="deploy the docs"))
        self.assertIn("keep ids", self.run_hook("PreCompact", cfg=cfg))

    def test_hidden_project_is_not_shown(self):
        out = self.prompt("alpha", cfg=dict(self.cfg, exclude_paths=[self.alpha]))
        self.assertNotIn("%s の最新の track" % os.path.join(self.alpha, "AGENTS.md"), out)
        self.assertNotIn("alpha の決定の索引", out)

    def test_zone_hides_plans_but_not_the_track(self):
        write(os.path.join(self.alpha, "20261101_trial", "PLAN.md"), "| 段 | 内容 | 合格の条件 | 承認 | 状態 | 操作 |\n"
              "|---|---|---|---|---|---|\n| 1 | 秘密の段 | 通る | 不要 | 未 | |\n")
        write(os.path.join(self.alpha, "AGENTS.md"), "\n- `%s/20261101_trial/PLAN.md`\n" % self.alpha, "a")
        write(os.path.join(self.root, "hooks", "zones.tsv"), self.alpha + "\n")
        out = self.prompt("alpha")
        self.assertIn("の最新の track", out)
        self.assertNotIn("秘密の段", out)

    def test_main_never_fails(self):
        out, err = io.BytesIO(), io.StringIO()
        old, sys.stderr = sys.stderr, err
        try:
            self.assertEqual(hook.main("claude", os.path.join(self.work, "none.json"), io.BytesIO(b"not json"), out), 0)
        finally:
            sys.stderr = old
        self.assertEqual(out.getvalue(), b"")
        self.assertIn("無視", err.getvalue())

    def test_register_and_run(self):
        import argparse
        p = argparse.ArgumentParser()
        sub = p.add_subparsers(dest="cmd")
        hook.register(sub)
        a = p.parse_args(["brief", self.beta])
        self.assertEqual((a.cmd, a.dir, a.stdin), ("brief", self.beta, None))
        self.assertEqual(p.parse_args(["hook", "codex"]).tool, "codex")
        self.assertEqual(hook.COMMANDS, ("hook", "brief"))


@unittest.skipUnless(HARNESS_HOOKS and os.path.isfile(os.path.join(HARNESS_HOOKS, "track.py")),
                     "set MEMOTREE_HARNESS_HOOKS to a harness hooks/ dir to compare with it")
class SameAsTheHarness(unittest.TestCase):
    """The pieces that must match the harness's hooks, run on the same temporary harness copy."""

    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="memocross_w_")
        self.alpha = os.path.join(self.root, "projects", "alpha")
        write(os.path.join(self.root, "RESEARCH.md"), "\n## 各 project の track から移した規則\n### alpha から\n- alpha の行\n"
              "### gamma から\n- gamma の行\n### 共通\n- Alpha と書く行\n", "a")
        write(os.path.join(self.alpha, "AGENTS.md"), "\n## 参照先（続き）\n" + ("- " + "y" * 70 + "\n") * 80, "a")
        self.env = dict(os.environ, HARNESS_CORE=os.path.join(self.root, "AGENTS.md"),
                        HARNESS_PROJECTS=os.path.join(self.root, "desk", "projects.tsv"),
                        HARNESS_RESEARCH=os.path.join(self.root, "RESEARCH.md"), HARNESS_SCENES=os.path.join(self.root, "scenes.tsv"),
                        HARNESS_SCENE_LOG=os.path.join(self.work, "scene_log.tsv"), HARNESS_STATE_DIR=os.path.join(self.work, "st"),
                        HARNESS_KG=os.path.join(self.work, "none.sqlite"), JOBWAIT_STATE=os.path.join(self.work, "jw"))
        os.makedirs(self.env["JOBWAIT_STATE"])
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [{"type": "harness", "home": self.root}]}

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def harness(self, code):
        r = subprocess.run([sys.executable, "-B", "-c", "import sys, json; sys.path.insert(0, %r)\n%s" % (HARNESS_HOOKS, code)],
                           env=self.env, capture_output=True, text=True, cwd=self.work, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_decision_index(self):
        theirs = json.loads(self.harness("import context; print(json.dumps([context.index(%r, b) for b in (2000, 60, 20)]))" % self.alpha))
        mine = [hook.index(self.alpha, b) for b in (2000, 60, 20)]
        strip = lambda s: s and s.rsplit("\n", 1)[0]
        self.assertEqual([strip(x) for x in mine], [strip(x) for x in theirs])

    def test_priority_cut(self):
        body = hook.track_body(os.path.join(self.alpha, "AGENTS.md"))
        theirs = json.loads(self.harness("import track; s = open(%r).read(); print(json.dumps([track.priority_cut(track.current(s), "
                                         "'P', b) for b in (600, 1500, 3000)]))" % os.path.join(self.alpha, "AGENTS.md")))
        mine = [hook.priority_cut(body, "P", b + len(hook.MORE % "P") - len("（ここまで。続きは P を Read）")) for b in (600, 1500, 3000)]
        self.assertEqual([m.rsplit("\n", 1)[0] for m in mine], [t.rsplit("\n", 1)[0] for t in theirs])

    def test_research_text_and_constraints(self):
        theirs = json.loads(self.harness(
            "import track, context, scenes; pj = track.projects(); rx = [r for r, t, d in pj if d == %r][0]\n"
            "print(json.dumps([track.research_text([('alpha', rx)], True, scenes.rows()), [l for l, s in context.constraints(%r)]]))"
            % (self.alpha, self.alpha)))
        hk = hook.Hook(Memory(self.cfg, "test"), "claude")
        p = hk.by_track(os.path.join(self.alpha, "AGENTS.md"))
        f = os.path.join(self.root, "RESEARCH.md")
        self.assertEqual(hk.domain_body(f, [("alpha", p["rx"])], True), theirs[0])
        self.assertEqual([l for l, s in hk.constraints(p, f)], theirs[1])

    def test_prompt_prints_the_same_tracks(self):
        h = {"hook_event_name": "UserPromptSubmit", "session_id": "c1", "cwd": self.work, "prompt": "alpha と beta を見て"}
        r = subprocess.run([sys.executable, "-B", os.path.join(HARNESS_HOOKS, "track.py"), "codex"], input=json.dumps(h),
                           env=self.env, capture_output=True, text=True, cwd=self.work, timeout=60)
        theirs = r.stdout
        mine = hook.Hook(Memory(self.cfg, "test"), "codex").run(dict(h, session_id="m1"))
        for name in ("alpha", "beta"):
            path = os.path.join(self.root, "projects", name, "AGENTS.md")
            self.assertEqual(path in theirs, "%s の最新の track" % path in mine, name)
        for line in ("- 計算：D2・D3（2 件）", "- 却下：× 1 件", "- 文書：D1（1 件）"):
            self.assertEqual(line in theirs, line in mine, line)


if __name__ == "__main__":
    unittest.main()
