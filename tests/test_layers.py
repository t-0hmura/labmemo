"""The layered hook: state, required rules, one-line references, the session's statements."""

import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from helpers import harness_copy, workdir
from labmemo import CONSOLE_SCRIPT, hook, ledger, selector
from labmemo.core import Memory
from labmemo.index import RefIndex, key, lead


def write(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode, encoding="utf-8") as f:
        f.write(text)


class LayersTest(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = workdir("researchmem_w_")
        self.alpha = os.path.join(self.root, "projects", "alpha")
        self.beta = os.path.join(self.root, "projects", "beta")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "index_dir": os.path.join(self.work, "index"), "language": "ja",
                    "sources": [{"type": "harness", "home": self.root}]}
        self.index().refresh()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def index(self, cfg=None):
        return RefIndex(Memory(cfg or self.cfg, "test"))

    def hk(self, tool="claude", cfg=None):
        return hook.Hook(Memory(cfg or self.cfg, "test"), tool)

    def run_hook(self, event, tool="claude", cfg=None, cwd=None, **fields):
        h = dict({"hook_event_name": event, "session_id": "s1", "cwd": cwd or self.work}, **fields)
        return self.hk(tool, cfg).run(h)

    def prompt(self, text, **kw):
        return self.run_hook("UserPromptSubmit", prompt=text, **kw)

    def tool(self, name, **kw):
        cwd = kw.pop("cwd", None)
        out = self.run_hook("PreToolUse", tool_name=name, tool_input=kw, cwd=cwd)
        return json.loads(out)["hookSpecificOutput"] if out else {}

    def state(self):
        with open(self.hk().state_path({"session_id": "s1"}), encoding="utf-8") as f:
            return json.load(f)

    # --- state -----------------------------------------------------------------------------------------
    def session(self, start, sid, tool="claude", cfg=None):
        """The hook's output for the first prompt and after a compaction, in a session that started in directory start."""
        with mock.patch.dict(os.environ):
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
            if start:
                os.environ["CLAUDE_PROJECT_DIR"] = start
            first = self.prompt("alpha の続き", tool=tool, cfg=cfg, session_id=sid)
            return first, self.run_hook("SessionStart", tool=tool, cfg=cfg, source="compact", session_id=sid)

    def test_a_track_claude_code_loads_itself_is_a_notice_with_the_lookup_and_the_domain_rules(self):
        track, sub = os.path.join(self.alpha, "AGENTS.md"), os.path.join(self.alpha, "sub")
        os.makedirs(sub)
        write(os.path.join(self.root, "RESEARCH.md"), "\n## 各 project の track から移した規則\n### alpha から\n- Domain-only rule.\n", "a")
        for i, start in enumerate((self.alpha, sub)):           # the session started in the project or below it
            for out in self.session(start, "n%d" % i):
                with self.subTest(start=start):
                    self.assertIn("project alpha の現状（%s）は Claude Code の読み込み対象" % track, out)
                    self.assertIn("有効な決定 ", out)
                    self.assertIn("Domain-only rule.", out)
                    self.assertNotIn("Compare the barrier with the mutant", out)
        user = os.path.join(self.root, ".claude", "CLAUDE.md")             # the user's own file, above the project: it does not count
        write(user, "# my notes\n")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": os.path.dirname(user)}):
            self.assertIn("Claude Code の読み込み対象", self.session(self.alpha, "n8")[1])
        self.assertNotIn("Claude Code の読み込み対象", self.session(self.alpha, "n7")[1])    # the same file as a project's .claude/CLAUDE.md counts
        os.remove(user)
        write(os.path.join(self.alpha, "CLAUDE.md"), "@AGENTS.md\n")       # Claude Code reads the track through the import
        self.assertIn("Claude Code の読み込み対象", self.session(self.alpha, "n9")[1])

    def test_a_track_claude_code_does_not_load_keeps_its_state(self):
        off = dict(self.cfg, hook={"native_track": "off"})
        for i, (start, tool, cfg, own) in enumerate([
            (self.alpha, "codex", self.cfg, ""),                 # another client
            (self.alpha, "claude", off, ""),                     # turned off
            ("", "claude", self.cfg, ""),                        # the start directory is unknown
            (self.alpha, "claude", self.cfg, os.path.join(self.alpha, "CLAUDE.md")),          # read in place of AGENTS.md
            (self.alpha, "claude", self.cfg, os.path.join(self.root, "CLAUDE.local.md")),     # also when it is above
        ]):
            with self.subTest(i=i):
                if own:
                    write(own, "# notes\n")
                first, compact = self.session(start, "k%d" % i, tool, cfg)
                self.assertIn("Compare the barrier with the mutant", first)
                self.assertIn("project alpha の状態", compact)                    # after a compaction, the short state
                self.assertIn("S1 Use an angle restraint", compact)
                self.assertNotIn("Compare the barrier with the mutant", compact)
                for out in (first, compact):
                    self.assertNotIn("Claude Code の読み込み対象", out)
                    self.assertNotIn("Claude Code が読み込む", out)
                if own:
                    os.remove(own)

    def test_client_attaches_a_track_below_the_start_directory(self):
        track = os.path.join(self.alpha, "AGENTS.md")
        settings = os.path.join(self.work, "settings.json")

        def attaches(start, tool="claude", cfg=None):
            with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": start, "CLAUDE_CONFIG_DIR": self.work}):
                hk = self.hk(tool, cfg)
                return selector.client_attaches(hk, track), selector.client_loads(hk, track)
        self.assertEqual(attaches(self.root), (True, False))
        self.assertEqual(attaches(self.alpha), (False, True))                # the start directory: client_loads
        self.assertEqual(attaches(self.root, "codex"), (False, False))
        self.assertEqual(attaches(self.root, cfg=dict(self.cfg, hook={"native_track": "off"})), (False, False))
        for path, pattern in ((settings, "**/alpha/AGENTS.md"),                                  # the user's settings
                              (os.path.join(self.root, ".claude", "settings.local.json"), self.alpha + "/*.md")):
            with self.subTest(path=path):
                write(path, json.dumps({"claudeMdExcludes": ["/nowhere/*", pattern]}))
                self.assertEqual(attaches(self.root), (False, False))
                os.remove(path)
        write(settings, "{not json")
        self.assertEqual(attaches(self.root), (True, False))
        for own, text, expected in ((os.path.join(self.alpha, "CLAUDE.md"), "# notes\n", False),   # read in its place
                                    (os.path.join(self.alpha, "CLAUDE.md"), "@AGENTS.md\n", True),
                                    (os.path.join(self.root, "CLAUDE.md"), "# notes\n", False)):  # one at the start
            with self.subTest(own=own, text=text):
                write(own, text)
                self.assertEqual(attaches(self.root)[0], expected)
                os.remove(own)

    def test_a_track_claude_code_attaches_gets_the_notice_outside_a_compaction(self):
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.root, "CLAUDE_CONFIG_DIR": self.work}):
            for out in (self.prompt("alpha の結果を見て"), self.prompt("前に決めたこと覚えてる？"),
                        self.tool("Edit", file_path=os.path.join(self.beta, "notes.md"))["additionalContext"]):
                self.assertIn("その dir の file を読むと Claude Code が読み込む", out)
                self.assertNotIn("の状態", out)
                self.assertNotIn("S1 Use an angle restraint", out)
                self.assertNotIn("Compare the barrier with the mutant", out)
            self.assertIn("有効な決定 ", self.prompt("前に決めたこと覚えてる？"))
            out = self.run_hook("SessionStart", source="compact")            # attached again only on the next read there
            self.assertIn("project alpha の状態", out)
            self.assertIn("S1 Use an angle restraint", out)
            self.assertNotIn("Claude Code が読み込む", out)
        en = dict(self.cfg, language="en")
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.root, "CLAUDE_CONFIG_DIR": self.work}):
            out = self.prompt("alpha", cfg=en, session_id="en")
        self.assertIn("Claude Code attaches the status of project alpha (%s) when a file in its directory is read"
                      % os.path.join(self.alpha, "AGENTS.md"), out)

    def compact_track(self, rows):
        """The alpha track with these constraint lines in place of S2, and two rules moved from it in the domain's file."""
        track = os.path.join(self.alpha, "AGENTS.md")
        with open(track, encoding="utf-8") as f:
            text = f.read()
        write(track, text.replace("S2 Report energies in kcal/mol.\n", "".join(r + "\n" for r in rows)))
        write(os.path.join(self.root, "RESEARCH.md"), "\n## 各 project の track から移した規則\n### 反応経路\n"
              "- 反応障壁は p2r で検証する。〔alpha S9〕\n- Keep the waters near the angle restraint site.〔alpha S10〕\n", "a")

    def test_after_a_compaction_the_state_has_the_constraints_that_concern_the_work_in_full(self):
        self.compact_track(["S2 Report energies in kcal/mol.",
                            "S3 Never delete a job that someone else submitted, and ask before qdel.",
                            "- A line without an ID, in the section."])
        self.prompt("alpha の結果を見て")
        self.prompt("SN2 の転移の angle restraint の入れ方を確認して")
        hk = self.hk()
        out = hk.run({"hook_event_name": "SessionStart", "session_id": "s1", "cwd": self.work, "source": "compact"})
        state = out.split("\n\n")[0]
        self.assertTrue(state.startswith("labmemo：project alpha の状態（%s）" % os.path.join(self.alpha, "AGENTS.md")))
        self.assertIn("\n記録と file・code、決定、制約の食い違いは報告が必要\nスライド・報告・配布物には、記録の番号", state)
        self.assertIn("\nS1 Use an angle restraint for SN2-type transfers (2026-01-05「角度拘束を入れる」)\n", state)
        self.assertIn("\nS2 Report energies in kcal/mol\n", state)                 # the others: ID and leading phrase
        self.assertIn("\nS3 Never delete a job that someone else sub…\n", state)
        self.assertIn("\nA line without an ID…\n", state)
        self.assertIn("\n〔alpha S9〕 反応障壁は p2r で検証する\n", state)           # the domain's moved rules alike
        self.assertIn("\n- Keep the waters near the angle restraint site.〔alpha S10〕\n", state)
        self.assertIn("有効な決定 ", state.splitlines()[-1])
        for left_out in ("Find the rate-limiting step", "Compare the barrier with the mutant", "the restrained MD",
                         "## 目的", "## 現状", "## 今後の作業"):
            self.assertNotIn(left_out, out)
        self.assertIn("compaction 前のユーザーの発言", out)                         # the statements stay
        self.assertIn("project alpha の状態", self.prompt("前に決めたこと覚えてる？"))   # elsewhere the state as before
        self.assertIn("Compare the barrier with the mutant", self.prompt("前に決めたこと覚えてる？"))

    def test_after_a_compaction_without_statements_every_constraint_is_its_id_and_leading_phrase(self):
        self.compact_track(["S2 Report energies in kcal/mol."])
        for i, (cfg, env) in enumerate([(dict(self.cfg, hook={"ledger": False}), {}),
                                        (self.cfg, {"LABMEMO_WORKER": "1"})]):
            with self.subTest(i=i), mock.patch.dict(os.environ, env):
                kw = {"cfg": cfg, "session_id": "w%d" % i, "cwd": self.alpha}
                self.run_hook("UserPromptSubmit", prompt="SN2 の angle restraint を確認して", **kw)
                out = self.run_hook("SessionStart", source="compact", **kw)
                self.assertIn("project alpha の状態", out)
                self.assertIn("\nS1 Use an angle restraint for SN2-type tran…\n", out)
                self.assertNotIn("角度拘束を入れる", out)

    def test_the_full_constraints_after_a_compaction_fit_their_cap(self):
        rows = ["S%d Use the angle restraint in case %d %s." % (i, i, " ".join(["word%d" % i] * 40)) for i in range(2, 14)]
        self.compact_track(rows)
        self.prompt("alpha の結果を見て")
        self.prompt("SN2 の転移の angle restraint の入れ方を確認して")
        full = set(rows) | {"S1 Use an angle restraint for SN2-type transfers (2026-01-05「角度拘束を入れる」)",
                            "- Keep the waters near the angle restraint site.〔alpha S10〕"}
        state = self.run_hook("SessionStart", source="compact").split("\n\n")[0].splitlines()
        given = [l for l in state if l in full]
        self.assertLessEqual(sum(len(l) + 1 for l in given), 1500)                # compact_state_max, the default
        self.assertTrue(1 < len(set(given) & set(rows)) < len(rows))
        self.assertEqual(len([l for l in state if l.startswith("S") and l.endswith("…")]), len(full - set(given)))
        small = dict(self.cfg, hook={"layers": {"compact_state_max": 400, "state_max": 1200}})
        self.prompt("alpha の SN2 の転移の angle restraint の入れ方を確認して", cfg=small, session_id="s2")
        state = self.run_hook("SessionStart", cfg=small, session_id="s2", source="compact").split("\n\n")[0]
        self.assertLessEqual(len(state), 1200)                                    # within the state room
        self.assertLessEqual(sum(len(l) + 1 for l in state.splitlines() if l in full), 400)
        self.assertIn(min(full, key=len), state)

    def test_leading_phrases(self):
        for text, phrase in [("Report energies in kcal/mol.", "Report energies in kcal/mol"),
                             ("Use 0.5 Å steps and 1,500 frames, then stop.", "Use 0.5 Å steps and 1,500 frames…"),
                             ("反応障壁は p2r で検証する。〔8yh1 S1〕", "反応障壁は p2r で検証する…"),
                             ("x" * 50, "x" * 40 + "…"), ("a; b", "a…"), ("短い", "短い")]:
            self.assertEqual(selector.leading_phrase(text), phrase)

    def test_first_named_project_is_entered_and_its_state_printed_once(self):
        self.assertEqual(self.run_hook("SessionStart", source="startup"), "")
        out = self.prompt("Alpha の結果を見て")
        self.assertIn("project alpha の状態", out)
        self.assertIn("S1 Use an angle restraint", out)
        self.assertIn("Compare the barrier with the mutant", out)
        self.assertIn("the restrained MD of the wild type", out)
        self.assertNotIn("runs/：the MD runs", out)                 # the other sections stay in the file
        self.assertEqual(self.prompt("alpha をもう一度"), "")
        write(os.path.join(self.alpha, "AGENTS.md"), "\n- 2026-11-27：新しい行\n", "a")
        self.assertEqual(self.prompt("al の続きは？"), "")          # a changed file does not print the state again

    def test_a_project_only_named_is_one_line(self):
        self.prompt("alpha の結果を見て")
        out = self.prompt("beta でも同じ図にしたい")
        self.assertNotIn("project beta の状態", out)
        self.assertIn("- project beta · docs site", out)
        self.assertIn(os.path.join(self.beta, "AGENTS.md"), out)
        self.assertLess(len(out), 400)
        self.assertEqual(self.prompt("beta の図はどう？"), "")      # once per context

    def test_moving_to_a_project_enters_it(self):
        self.prompt("alpha の結果を見て")
        out = self.prompt("次は beta の README を直して")
        self.assertIn("project beta の状態", out)
        self.assertEqual(sorted(os.path.basename(os.path.dirname(t)) for t in self.state()["work"]), ["alpha", "beta"])

    def test_an_ordinary_prompt_gets_nothing(self):
        self.prompt("alpha の結果を見て")
        for text in ("ありがとう", "それでお願い", "図の色を青にして"):
            self.assertEqual(self.prompt(text), "")

    def test_recall_words_print_the_state_of_the_projects_in_work(self):
        self.prompt("alpha の結果を見て")
        self.assertIn("project alpha の状態", self.prompt("前に決めたこと覚えてる？"))

    def test_state_heading_has_track_date_and_conflict_guidance(self):
        track = os.path.join(self.alpha, "AGENTS.md")
        stamp = datetime.datetime(2025, 8, 6, 12).timestamp()
        os.utime(track, (stamp, stamp))
        for lang, advice in [
            ("ja", "記録と file・code、決定、制約の食い違いは報告が必要"),
            ("en", "If a record, the files or code, a decision and a constraint disagree, report it."),
        ]:
            with self.subTest(lang=lang):
                cfg = dict(self.cfg, language=lang)
                head, sentence, naming, *_ = self.prompt("alpha", cfg=cfg, session_id=lang).splitlines()
                self.assertIn("2025-08-06", head)
                self.assertEqual(sentence, advice)
                self.assertIn("D12", naming)                 # how to name a record to the user
                code, output, _ = self.cli("recall", "alpha", cfg=cfg)
                self.assertEqual(code, 0)
                self.assertEqual(output.splitlines()[0], advice)
                self.assertEqual(output.count(advice), 1)

    def test_state_keeps_only_the_newest_entries_and_fits_the_cap(self):
        rows = "".join("- 2026-02-%02d：entry %d %s\n" % (i, i, "x" * 300) for i in range(1, 9))
        with open(os.path.join(self.alpha, "AGENTS.md"), encoding="utf-8") as f:
            text = f.read()
        write(os.path.join(self.alpha, "AGENTS.md"), text.replace("- 2026-01-10：", rows + "- 2026-01-10："))
        out = self.prompt("alpha の続き")
        self.assertIn("entry 8", out)
        self.assertIn("entry 7", out)
        self.assertNotIn("entry 6", out)
        self.assertIn("新しい 2 項目", out)
        small = dict(self.cfg, hook={"layers": {"state_max": 700}})
        out = self.run_hook("UserPromptSubmit", prompt="alpha の続き", cfg=small, session_id="s2")
        self.assertLessEqual(len(out), 700)
        self.assertIn("S1 Use an angle restraint", out)             # the constraints come first

    def test_writing_in_a_project_enters_it_unless_the_track_was_read(self):
        out = self.tool("Edit", file_path=os.path.join(self.alpha, "notes.md"))
        self.assertIn("project alpha の状態", out["additionalContext"])
        self.assertEqual(self.tool("Edit", file_path=os.path.join(self.alpha, "notes.md")), {})
        self.assertEqual(self.tool("Read", file_path=os.path.join(self.beta, "AGENTS.md")), {})
        self.assertEqual(self.tool("Write", file_path=os.path.join(self.beta, "x.md")), {})
        self.assertIn(os.path.join(self.beta, "AGENTS.md"), self.state()["work"])

    def test_patch_and_shell_writes_enter_the_destination_project_and_scene(self):
        patch = "*** Begin Patch\n*** Add File: %s/job.pbs\n+x\n*** End Patch" % self.alpha
        cases = [("apply_patch", patch), ("apply_patch", {"patch": patch})]
        cases += [("exec_command", {"cmd": cmd, "workdir": self.alpha}) for cmd in
                  ("echo x > job.pbs", "echo x >>job.pbs", "tee -a job.pbs", "sed -i '1d' job.pbs",
                   "cp %s/a job.pbs" % self.beta, "mv a job.pbs", "cp ../job.pbs .", "mv -t . ../job.pbs")]
        cases.append(("Bash", {"command": "cd %s && echo x > job.pbs" % self.alpha}))
        for name, inp in cases:
            with self.subTest(inp=inp):
                st = {}
                out = self.hk("codex").on_tool(dict(tool_name=name, tool_input=inp, cwd=self.work), st)
                self.assertIn("S1 Use an angle restraint", out)
                self.assertIn("Check the free nodes", out)
                self.assertEqual(list(st["work"]), [os.path.join(self.alpha, "AGENTS.md")])
                self.assertEqual(list(st["wrote"]), ["alpha"])
        for cmd in ("cat job.pbs", "bash job.pbs", "echo x > LOG.md"):
            st = {}
            self.hk("codex").on_tool(dict(tool_name="exec_command", tool_input={"cmd": cmd}, cwd=self.alpha), st)
            self.assertFalse(st.get("wrote"))

    def test_codex_cmd_matches_scene_commands(self):
        self.assertIn("Never delete a job", self.call(self.cfg, "exec_command", cmd="qsub x"))

    def test_writing_record_files_does_not_enter_or_refresh_a_project(self):
        records = ("LOG.md", "DECISIONS.md", "ARCHIVE.md", "log/2026-12.md", "log/decisions_replaced.md")
        for name in records:
            with self.subTest(name=name):
                self.assertEqual(self.tool("Write", file_path=os.path.join(self.alpha, name)), {})
                self.assertEqual(self.state()["work"], {})
        first = "2026-12-06T04:00:00"
        with mock.patch.object(hook, "now", return_value=first):
            out = self.tool("Write", file_path=os.path.join(self.alpha, "log", "notes.md"))
        self.assertIn("project alpha の状態", out["additionalContext"])
        with mock.patch.object(hook, "now", return_value="2026-12-06T04:02:00"):
            self.assertEqual(self.tool("Edit", file_path=os.path.join(self.alpha, "LOG.md")), {})
        self.assertEqual(self.state()["work"], {os.path.join(self.alpha, "AGENTS.md"): first})

    def test_writing_records_uses_the_configured_directory(self):
        records = os.path.join(self.beta, "records")
        cfg = dict(self.cfg, records_dir=records)
        out = self.run_hook("PreToolUse", cfg=cfg, tool_name="Write", cwd=self.beta,
                            tool_input={"file_path": "records/alpha/DECISIONS.md"})
        self.assertEqual(out, "")
        self.assertEqual(self.state()["work"], {})
        out = self.run_hook("PreToolUse", cfg=cfg, tool_name="Write",
                            tool_input={"file_path": os.path.join(self.alpha, "LOG.md")})
        self.assertIn("project alpha の状態", out)

    def test_compacting_drops_work_only_touched_before_the_previous_boundary(self):
        alpha, beta = (os.path.join(root, "AGENTS.md") for root in (self.alpha, self.beta))
        path = os.path.join(self.work, "t.jsonl")
        write(path, json.dumps({"type": "assistant", "timestamp": "2026-12-06T04:00:04Z", "message": {"content": [
            {"type": "tool_use", "name": "Write", "input": {"file_path": os.path.join(self.alpha, "notes.md")}}]}}) + "\n")
        with mock.patch.object(hook, "now", return_value="2026-12-06T04:00:04") as clock:
            self.tool("Write", file_path=os.path.join(self.alpha, "notes.md"))
            clock.return_value = "2026-12-06T04:00:06"
            self.tool("Write", file_path=os.path.join(self.beta, "notes.md"))
            clock.return_value = "2026-12-06T04:00:14"
            out = self.run_hook("SessionStart", source="compact")
            self.assertIn("project beta の状態", out)                                      # the project last worked in
            self.assertNotIn("project alpha の状態", out)
            self.assertIn("この session で触れたほかの project（戻るときは現状の file を読む）：alpha %s" % alpha, out)
            self.assertEqual(set(self.state()["work"]), {beta})
            clock.return_value = "2026-12-06T04:00:19"
            self.tool("Write", file_path=os.path.join(self.beta, "notes.md"))
            clock.return_value = "2026-12-06T04:00:24"
            out = self.run_hook("SessionStart", source="resume", transcript_path=path)   # a resume keeps the context:
            self.assertNotIn("の状態", out)                                               # no boundary, nothing leaves
            self.assertEqual(self.state()["work"], {beta: "2026-12-06T04:00:19"})
            self.assertEqual(self.state()["since"], "2026-12-06T04:00:14")
            clock.return_value = "2026-12-06T04:00:29"
            out = self.run_hook("SessionStart", source="compact", cwd=self.beta, transcript_path=path)
            self.assertNotIn("project alpha の状態", out)
            self.assertEqual(set(self.state()["work"]), {beta})
            clock.return_value = "2026-12-06T04:00:34"
            self.run_hook("SessionStart", source="compact", transcript_path=path)
            self.assertEqual(self.state()["work"], {})
            clock.return_value = "2026-12-06T04:00:39"
            self.run_hook("SessionStart", source="compact", transcript_path=path)
            self.assertEqual(self.state()["work"], {})

    def test_a_resume_gives_again_only_a_changed_track(self):
        readme = os.path.join(self.beta, "README.md")
        self.assertIn("project alpha の状態", self.prompt("alpha の結果を見て"))
        self.prompt("原子の構成と並び順は全候補でそろっている前提で")
        self.assertIn("Never delete a job", self.tool("Bash", command="qsub run.pbs", cwd=self.beta)["additionalContext"])
        out = self.run_hook("SessionStart", source="resume")
        self.assertNotIn("project alpha の状態", out)
        self.assertNotIn("compaction 前のユーザーの発言", out)
        self.assertEqual(self.tool("Read", file_path=readme, cwd=self.beta), {})               # the rules are in the context
        with open(os.path.join(self.alpha, "AGENTS.md"), "a", encoding="utf-8") as f:
            f.write("- 2026-12-07：a new status entry.\n")
        self.assertIn("project alpha の状態", self.run_hook("SessionStart", source="resume"))
        self.assertNotIn("project alpha の状態", self.run_hook("SessionStart", source="resume"))
        out = self.run_hook("SessionStart", source="compact")                                  # a compaction still gives all
        self.assertIn("project alpha の状態", out)
        self.assertIn("compaction 前のユーザーの発言", out)

    def test_a_resume_without_a_hook_state_gives_what_the_tools_touched(self):
        path = os.path.join(self.work, "t.jsonl")
        write(path, json.dumps({"type": "assistant", "timestamp": "2026-12-06T04:00:04Z", "message": {"content": [
            {"type": "tool_use", "name": "Write", "input": {"file_path": os.path.join(self.alpha, "notes.md")}}]}}) + "\n")
        self.assertIn("project alpha の状態", self.run_hook("SessionStart", source="resume", transcript_path=path))

    def test_a_compaction_right_after_a_resume_keeps_the_project_of_the_context(self):
        alpha = os.path.join(self.alpha, "AGENTS.md")
        with mock.patch.object(hook, "now", return_value="2026-12-07T03:00:00") as clock:
            self.prompt("始めて")
            clock.return_value = "2026-12-07T03:01:00"
            self.run_hook("SessionStart", source="compact")
            clock.return_value = "2026-12-07T03:02:00"
            self.tool("Write", file_path=os.path.join(self.alpha, "notes.md"))
            clock.return_value = "2026-12-07T03:10:00"
            self.run_hook("SessionStart", source="resume")  # the session restarts, then compacts before a tool call
            clock.return_value = "2026-12-07T03:11:00"
            self.assertIn("project alpha の状態", self.run_hook("SessionStart", source="compact"))
            self.assertEqual(set(self.state()["work"]), {alpha})

    def test_plan_blocks_come_once_per_context_and_again_when_the_stage_changes(self):
        plan = os.path.join(self.alpha, "PLAN.md")
        text = ("| 段 | 内容 | 合格の条件 | 承認 | 状態 | 操作 |\n|---|---|---|---|---|---|\n"
                "| 1 | 試験 | 通る | 不要 | 未 | |\n| 2 | 本番 | 収束 | 要 | 未 | |\n")
        write(os.path.join(self.alpha, "AGENTS.md"), "\n## 今後の作業\n- `%s`\n" % plan)
        write(plan, text)
        kw = {"cwd": self.alpha}

        def write_in_alpha():                               # the plans of the projects the session writes in
            self.run_hook("PreToolUse", tool_name="Write", tool_input={"file_path": os.path.join(self.alpha, "notes.md")}, **kw)
        write_in_alpha()
        self.assertIn("今は段 1「試験」", self.prompt("始めて", **kw))
        for _ in range(3):
            self.assertNotIn("段の一覧", self.prompt("続けて", **kw))
        for source in ("startup", "clear", "compact"):
            out = self.run_hook("SessionStart", source=source, **kw)
            if source != "compact":                         # a fresh context has written nothing yet
                self.assertNotIn("段の一覧", out)
                write_in_alpha()
                out = self.prompt("続けて", **kw)
            self.assertIn("今は段 1「試験」", out)
            self.assertNotIn("段の一覧", self.prompt("続けて", **kw))
        self.assertNotIn("段の一覧", self.run_hook("SessionStart", source="resume", **kw))   # the context keeps the list
        self.assertNotIn("段の一覧", self.prompt("続けて", **kw))
        write(plan, text.replace("通る | 不要 | 未", "通る | 不要 | 済み"))
        self.assertIn("今は段 2「本番」", self.prompt("続けて", **kw))
        self.assertNotIn("段の一覧", self.prompt("続けて", **kw))
        write(plan, text)
        self.assertNotIn("段の一覧", self.prompt("続けて", **kw))

    def test_a_plan_comes_only_for_a_project_the_session_writes_in(self):
        plan = os.path.join(self.beta, "PLAN.md")
        write(plan, "| 段 | 内容 | 合格の条件 | 承認 | 状態 | 操作 |\n|---|---|---|---|---|---|\n"
                    "| 1 | 試験 | 通る | 不要 | 未 | |\n")
        write(os.path.join(self.beta, "AGENTS.md"), "\n## 今後の作業\n- `%s`\n" % plan)
        self.assertNotIn("段の一覧", self.prompt("beta の結果を見て"))                 # named: the project is in work
        self.tool("Bash", command="ls %s" % self.beta)                                 # touched
        self.tool("Read", file_path=os.path.join(self.beta, "README.md"))
        self.assertNotIn("段の一覧", self.prompt("続けて"))
        self.assertNotIn("段の一覧", self.prompt("続けて", cwd=self.beta))             # its working directory
        self.tool("Edit", file_path=os.path.join(self.beta, "notes.md"), old_string="a", new_string="b")
        self.assertIn("今は段 1「試験」", self.prompt("続けて"))                       # written in
        self.assertNotIn("段の一覧", self.prompt("続けて"))                            # once per context

    def test_work_that_goes_on_in_a_project_keeps_it_first_after_a_compaction(self):
        names = ["p%s" % c for c in "abcdefghi"]
        with open(os.path.join(self.root, "desk", "projects.tsv"), "a", encoding="utf-8") as f:
            for n in names + ["pj"]:
                root = os.path.join(self.root, "projects", n)
                f.write("%s\t%s\t%s/AGENTS.md\tソフトウェア\tproject %s\n" % (n, n, root, n))
                write(os.path.join(root, "AGENTS.md"), "# %s — a project\n\n## 現状\n- 2026-01-11：the state of %s.\n" % (n, n))
        root = lambda n: os.path.join(self.root, "projects", n)
        clock = iter("2026-11-30T04:%02d:00" % i for i in range(60))
        with mock.patch.object(hook, "now", side_effect=lambda: next(clock)):
            for n in names:                                 # one line written in each of nine projects, pa first
                self.tool("Edit", file_path=os.path.join(root(n), "notes.md"))
            self.tool("Edit", file_path=os.path.join(root("pa"), "notes.md"))      # then the work goes on in pa
            first = self.state()["work"][os.path.join(root("pa"), "AGENTS.md")]
            self.tool("Bash", command="cd %s && ls runs" % root("pa"))
            self.tool("Bash", command="ls", cwd=root("pa"))
            self.tool("Bash", command="wc -c %s/AGENTS.md %s/AGENTS.md" % (root("pb"), root("pc")))   # only names their paths
            self.tool("Bash", command="cd %s && ls" % root("pj"))                  # a shell call does not enter a project
            work = self.state()["work"]
            self.assertGreater(work[os.path.join(root("pa"), "AGENTS.md")], first)
            self.assertEqual(max(work, key=work.get), os.path.join(root("pa"), "AGENTS.md"))
            self.assertNotIn(os.path.join(root("pj"), "AGENTS.md"), work)
            self.assertEqual(work[os.path.join(root("pb"), "AGENTS.md")], "2026-11-30T04:01:00")   # as it was
            self.tool("Bash", command="git -C %s/repo status" % root("pc"))
            self.assertGreater(self.state()["work"][os.path.join(root("pc"), "AGENTS.md")], "2026-11-30T04:02:00")
            self.tool("Edit", file_path=os.path.join(root("pa"), "notes.md"))
            small = dict(self.cfg, hook={"layers": {"state_max": 700}})
            out = self.run_hook("SessionStart", source="compact", cfg=small)
        self.assertIn("project pa の状態", out)
        self.assertEqual(out.count("の状態（"), 1)
        others = out[out.index("ほかの project"):].splitlines()[0]
        self.assertNotIn(os.path.join(root("pa"), "AGENTS.md"), others)
        self.assertIn(os.path.join(root("pi"), "AGENTS.md"), others)

    def test_a_project_left_out_after_a_compaction_comes_when_the_work_goes_back_to_it(self):
        with mock.patch.object(hook, "now", return_value="2026-12-06T04:00:04") as clock:
            self.tool("Write", file_path=os.path.join(self.alpha, "notes.md"))
            clock.return_value = "2026-12-06T04:00:06"
            self.tool("Write", file_path=os.path.join(self.beta, "notes.md"))
            clock.return_value = "2026-12-06T04:00:14"
            self.assertNotIn("project alpha の状態", self.run_hook("SessionStart", source="compact"))
            out = self.tool("Write", file_path=os.path.join(self.alpha, "notes.md"))
            self.assertIn("project alpha の状態", out["additionalContext"])
            self.assertNotIn("## 現状", out["additionalContext"])                                    # the short state
            self.assertEqual(self.tool("Write", file_path=os.path.join(self.alpha, "notes.md")), {})   # once

    def test_the_project_worked_in_comes_before_that_of_the_working_directory(self):
        self.tool("Write", file_path=os.path.join(self.beta, "notes.md"))
        out = self.run_hook("SessionStart", source="compact", cwd=self.alpha)
        self.assertIn("project beta の状態", out)
        self.assertNotIn("project alpha の状態", out)

    def test_the_order_of_the_projects_in_work_is_exact_within_a_minute(self):
        a, b = os.path.join(self.alpha, "AGENTS.md"), os.path.join(self.beta, "AGENTS.md")
        for sec, root in ((5, self.alpha), (20, self.beta), (40, self.alpha)):
            with mock.patch.object(hook, "now", return_value="2026-11-30T04:00:%02d" % sec):
                self.tool("Edit", file_path=os.path.join(root, "notes.md"))
        self.assertEqual(self.state()["work"], {a: "2026-11-30T04:00:40", b: "2026-11-30T04:00:20"})
        with mock.patch.object(hook, "now", return_value="2026-11-30T04:00:50"):
            self.tool("Edit", file_path=os.path.join(self.alpha, "notes.md"))
        self.assertEqual(self.state()["work"][a], "2026-11-30T04:00:40")        # the newest one: once a minute

    def test_the_state_at_a_write_stays_within_the_total_with_the_rules(self):
        write(os.path.join(self.root, "skills", "jobs", "SKILL.md"), "\n".join(
            ["---", "name: jobs", "description: Submitting jobs.", "---", "# jobs", "", "## 必須（場面：ジョブ）"]
            + ["- rule %d %s" % (i, "x" * 180) for i in range(19)]) + "\n")
        track = os.path.join(self.alpha, "AGENTS.md")
        with open(track, encoding="utf-8") as f:
            text = f.read()
        write(track, text.replace("1. Compare the barrier with the mutant.", "\n".join(
            "%d. to-do %s" % (i, "y" * 150) for i in range(1, 61))))
        cfg = dict(self.cfg, scenes=[{"name": "ジョブ", "paths": ["*.pbs"], "projects": "*",
                                      "rules": os.path.join(self.root, "skills", "jobs", "SKILL.md")}])
        out = self.run_hook("PreToolUse", cfg=cfg, tool_name="Write", tool_input={"file_path": os.path.join(self.alpha, "run.pbs")})
        text = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("rule 18", text)
        self.assertIn("project alpha の状態", text)
        self.assertIn("S1 Use an angle restraint", text)                  # the constraints first, the to-dos cut
        self.assertNotIn("60. to-do", text)
        self.assertGreater(len(text), 8000)
        self.assertLessEqual(len(text), hook.TOTAL["claude"])

    def test_a_worker_gets_no_state(self):
        with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
            out = self.prompt("alpha の結果を見て")
        self.assertNotIn("labmemo：project ", out)

    # --- references --------------------------------------------------------------------------------------
    def test_names_are_matched_across_spelling(self):
        self.prompt("alpha の結果を見て")
        out = self.prompt("md tool の設定と Lee 2021 barriers の論文、あと 10.1000/EXAMPLE.1 を見て")
        self.assertIn("- 知識 mdtool.md", out)
        self.assertIn("- 本棚の資料 Lee_2021_barriers", out)
        self.assertIn("- 本棚の資料 Smith_2020_rates", out)
        self.assertEqual(self.prompt("MDTool はどう？"), "")        # in this context already
        self.assertEqual(key("Mace polar"), key("MACE-POLAR"))
        self.assertEqual([n["label"] for _, n in self.index().names_in("arXiv:2101.00001v2 を読む")], ["Lee_2021_barriers"])

    def test_prompt_literature_words_gate_paper_and_shelf_names(self):
        names = "Lee_2021_barriers, enzymes, jobs, mdtool"
        cfg = dict(self.cfg, hook={"layers": {"ref_max": 1400}})
        for i, (word, show_literature) in enumerate((
            ("", False), ("paper-fetch", False), ("論文を読む", True), ("PAPER", True),
            ("書誌", True), ("bookshelf", True), ("本棚", True),
        )):
            with self.subTest(word=word):
                out = self.prompt(f"{names} {word}", cfg=cfg, session_id=f"lit-{i}")
                self.assertEqual("- 本棚の資料 Lee_2021_barriers" in out, show_literature)
                self.assertEqual("- 本棚 enzymes" in out, show_literature)
                self.assertIn("- skill jobs", out)
                self.assertIn("- 知識 mdtool.md", out)

    def test_prompt_bibliographic_identifiers_count_as_literature(self):
        cfg = dict(self.cfg, hook={"layers": {"literature_words": []}})
        doi = self.prompt("10.1000/EXAMPLE.1", cfg=cfg)
        arxiv = self.prompt("2101.00001v2", cfg=cfg)
        self.assertIn("- 本棚の資料 Smith_2020_rates", doi)
        self.assertIn("- 本棚の資料 Lee_2021_barriers", arxiv)

    def test_prompt_literature_words_can_be_replaced(self):
        cfg = dict(self.cfg, hook={"layers": {"literature_words": ["publication"]}})
        self.assertEqual(self.prompt("Lee_2021_barriers paper 論文", cfg=cfg), "")
        out = self.prompt("Lee_2021_barriers publication", cfg=cfg)
        self.assertIn("- 本棚の資料 Lee_2021_barriers", out)

    def test_a_name_inside_a_longer_name_is_left_out(self):
        write(os.path.join(self.root, "skills", "jobs-array", "SKILL.md"),
              "---\nname: jobs-array\ndescription: Array jobs.\n---\n\n# jobs-array\n")
        ix = self.index()
        ix.refresh()
        labels = lambda text: [n["label"] for _, n in ix.names_in(text) if n["kind"] == "skill"]
        self.assertEqual(labels("jobs array で流す"), ["jobs-array"])
        self.assertEqual(labels("jobs array と、別に jobs も見る"), ["jobs-array", "jobs"])

    def test_skill_and_decision_numbers(self):
        self.prompt("alpha の結果を見て")
        out = self.prompt("jobs skill を使う。D3 はどうなった？")
        self.assertIn("- skill jobs · Submitting jobs.", out)
        self.assertIn("- 決定 alpha:D3 · 2026-01-08", out)
        self.assertIn("DECISIONS.md:", out)
        self.assertNotIn("cluster radius is 6 Å · 「", out)          # a line, not the body with its quote

    def test_a_decision_number_with_its_project(self):
        self.assertIn("- 決定 alpha:D3 · 2026-01-08", self.prompt("alpha:D3 はどうなった？"))

    def test_references_stay_within_the_caps(self):
        self.prompt("alpha の結果を見て")
        out = self.prompt("mdtool, jobs, papers Lee_2021_barriers and Smith_2020_rates, beta, D2, D3, S1")
        self.assertLessEqual(len([l for l in out.splitlines() if l.startswith("- ")]), 5)
        self.assertLessEqual(len(out), 600)

    def test_reference_dates_come_from_the_decision_and_the_referenced_files(self):
        files = {
            "- project beta": os.path.join(self.beta, "AGENTS.md"),
            "- 知識 mdtool.md": os.path.join(self.root, "knowledge", "tools", "mdtool.md"),
            "- skill jobs": os.path.join(self.root, "skills", "jobs", "SKILL.md"),
            "- 本棚の資料 Lee_2021_barriers": os.path.join(
                self.root, "bookshelf", "enzymes", "kinetics", "Lee_2021_barriers", "ABSTRACT.md"),
        }
        stamp = datetime.datetime(2025, 8, 6, 12).timestamp()
        for path in files.values():
            os.utime(path, (stamp, stamp))
        self.prompt("alpha")
        cfg = dict(self.cfg, hook={"layers": {"ref_max": 1400}})
        out = self.prompt("beta と mdtool と jobs と Lee_2021_barriers の論文と D3", cfg=cfg)
        for label in files:
            line = next((line for line in out.splitlines() if line.startswith(label)), "")
            self.assertTrue(line, out)
            self.assertTrue(line.endswith(" · 2025-08-06"), line)
        decision = next(line for line in out.splitlines() if line.startswith("- 決定 alpha:D3"))
        self.assertEqual(decision.count("2026-01-08"), 1)
        self.assertNotIn("2025-08-06", decision)

    def test_reference_dates_do_not_displace_lines_or_repeat_a_date(self):
        for session in ("baseline", "limited", "dated"):
            self.prompt("alpha", session_id=session)
        text = "jobs と mdtool"
        with mock.patch.object(selector, "file_date", return_value=""):
            original = self.prompt(text, session_id="baseline")
        cfg = dict(self.cfg, hook={"layers": {"ref_max": len(original) + 1}})
        with mock.patch.object(selector, "file_date", return_value="2025-08-06"):
            self.assertEqual(self.prompt(text, cfg=cfg, session_id="limited"), original)
            dated = self.prompt(text, session_id="dated")
            self.assertEqual(dated.count("2025-08-06"), 2)
            hk = self.hk()
            line = selector.pack_refs(hk, {}, [("skill", "- skill jobs · 2025-08-06", "SKILL.md")], "Heading", 1, 100)
            self.assertEqual(line.count("2025-08-06"), 1)

    def test_titles_and_leading_phrases(self):
        self.assertEqual(selector.decision_title(self.hk().lex, "【水の数】5 Å 以内の水を残す"), "水の数")
        self.assertEqual(lead("D11・D18 を置き換え：設計の案のとおりに改良する。細部は別に決める"), "設計の案のとおりに改良する")
        self.assertTrue(lead("x" * 200).endswith("…"))

    # --- required rules --------------------------------------------------------------------------------------
    def test_scene_rules_come_with_the_tool_call_not_the_prompt(self):
        self.assertNotIn("Never delete a job", self.prompt("ジョブを投げて"))
        out = self.tool("Bash", command="qsub run.pbs", cwd=self.beta)
        self.assertIn("Never delete a job you did not submit.", out["additionalContext"])
        self.assertEqual(self.tool("Bash", command="qsub run2.pbs", cwd=self.beta), {})
        self.run_hook("SessionStart", source="compact")
        self.assertIn("Never delete a job", self.tool("Bash", command="qsub run3.pbs", cwd=self.beta)["additionalContext"])

    def test_a_prompt_in_a_scenes_words_gets_the_rules_with_the_next_tool_call(self):
        readme = os.path.join(self.beta, "README.md")
        self.assertNotIn("Never delete a job", self.prompt("ジョブを投げて"))
        self.assertFalse(self.run_hook("PreToolUse", tool_name="Read", tool_input={"file_path": readme}, cwd=self.beta,
                                       agent_id="a1"))                                           # not with a subagent's call
        self.assertIn("Never delete a job you did not submit.", self.tool("Read", file_path=readme, cwd=self.beta)["additionalContext"])
        self.assertEqual(self.tool("Bash", command="qsub run.pbs", cwd=self.beta), {})            # once per context
        self.prompt("ジョブの結果は？")
        self.assertEqual(self.tool("Read", file_path=readme, cwd=self.beta), {})

    def test_the_rules_given_before_a_compaction_come_again_with_the_next_tool_call_that_hits_them(self):
        readme = os.path.join(self.beta, "README.md")
        self.assertIn("Never delete a job", self.tool("Bash", command="qsub run.pbs", cwd=self.beta)["additionalContext"])
        self.run_hook("SessionStart", source="compact")
        self.assertEqual(self.tool("Read", file_path=readme, cwd=self.beta), {})                  # not with any tool call
        self.assertEqual(self.state()["due"], [])
        self.assertIn("Never delete a job you did not submit.", self.tool("Bash", command="qsub run2.pbs", cwd=self.beta)["additionalContext"])
        self.assertEqual(self.tool("Bash", command="qsub run3.pbs", cwd=self.beta), {})
        self.run_hook("SessionStart", source="startup")                                             # a new context: nothing is due
        self.assertEqual(self.tool("Read", file_path=readme, cwd=self.beta), {})

    def test_a_resume_of_a_session_older_than_the_hook_state_queues_no_rules(self):
        readme = os.path.join(self.beta, "README.md")
        self.assertIn("Never delete a job", self.tool("Bash", command="qsub run.pbs", cwd=self.beta)["additionalContext"])
        st = self.state()
        st.pop("work")                                      # the recovery path treats this resume like a compaction
        with open(self.hk().state_path({"session_id": "s1"}), "w", encoding="utf-8") as f:
            json.dump(st, f)
        self.run_hook("SessionStart", source="resume")
        self.assertEqual(self.tool("Read", file_path=readme, cwd=self.beta), {})
        self.assertIn("Never delete a job", self.tool("Bash", command="qsub run2.pbs", cwd=self.beta)["additionalContext"])

    # --- the rules at the operation they govern ---------------------------------------------------------------
    def deliver(self, *rows, **layers):
        """A config with the scene 渡す (three rules: an incident, a rule with sentences before its arrow, a plain rule)
        in the rows given [(operation, path globs)], and the layer settings given."""
        rules = os.path.join(self.root, "skills", "deliver", "SKILL.md")
        write(rules, "# deliver\n\n## 必須\n"
                     "- README を確かめずに渡した（2026-11-01 alpha：誤記が残った）→ 渡す前に `check.py scan` を流す（2026-11-01「必ず流して」）。\n"
                     "- 図は 1 枚ずつ開く。開かずに渡すと崩れが残る → 開いてから渡す。\n"
                     "- 公開は非公開のリンクで行う。\n")
        scenes = [{"name": "渡す", "operation": op, "paths": paths, "projects": "*", "rules": rules} for op, paths in rows]
        return dict(self.cfg, scenes=scenes, hook={"layers": layers})

    def call(self, cfg, name, agent=None, session_id="s1", **tool_input):
        """The additionalContext of a PreToolUse call ('' when the hook gives nothing)."""
        out = self.run_hook("PreToolUse", cfg=cfg, tool_name=name, tool_input=tool_input, cwd=self.beta,
                            session_id=session_id, **({"agent_id": agent} if agent else {}))
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    def test_an_operation_gets_each_instruction_once_per_interval(self):
        cfg = self.deliver((r"^Write .*\.html$|^mcp__claude-artifacts__publish_", "*.html"))
        hk = self.hk(cfg=cfg)
        short = "labmemo：「渡す」の作業の規則の指示（全文は %s の「必須」）\n" % hk.scenes[-1]["file"] + \
                "渡す:1 渡す前に `check.py scan` を流す。\n渡す:2 図は 1 枚ずつ開く。開かずに渡すと崩れが残る → 開いてから渡す。\n" \
                "渡す:3 公開は非公開のリンクで行う。"
        first = self.call(cfg, "Write", file_path="/w/a.html", content="x")
        self.assertEqual(first, short)                                                  # no history, no quotes
        self.assertNotIn("（2026-11-01「必ず流して」）", first)
        self.assertEqual(self.call(cfg, "Write", file_path="/w/b.html", content="x"), "")
        self.assertEqual(self.call(cfg, "mcp__claude-artifacts__publish_files", files=[{"as": "index.html", "path": "/w/b.html"}]),
                         "")
        self.assertEqual(self.call(cfg, "Read", file_path="/w/b.html"), "")              # a context hit: once per context
        self.assertEqual(self.call(cfg, "Bash", command="ls /w"), "")
        self.assertIn("規則の指示（全文は", self.call(cfg, "Write", agent="a1", file_path="/w/c.html"))   # a subagent's own context
        self.assertEqual(self.call(cfg, "Write", agent="a1", file_path="/w/c.html"), "")
        hk.run({"hook_event_name": "PreToolUse", "session_id": "s1", "cwd": self.beta, "tool_name": "Write",
                "tool_input": {"file_path": "/w/d.html"}})
        self.assertFalse(getattr(hk, "_pending_log", None))
        self.run_hook("SessionStart", source="compact", cfg=cfg)
        self.assertEqual(self.call(cfg, "Bash", command="ls /w"), "")                    # nothing comes back at once
        self.assertIn("規則の指示（全文は", self.call(cfg, "Write", file_path="/w/e.html"))     # the next hit: whole again
        self.assertEqual(self.call(cfg, "Write", file_path="/w/f.html"), "")

    def test_a_codex_patch_is_an_operation(self):
        cfg = self.deliver((r"^apply_patch .*\.html", ""))
        patch = "*** Begin Patch\n*** Add File: /w/a.html\n+x\n*** End Patch\n"
        self.assertIn("規則の指示（全文は", self.call(cfg, "apply_patch", patch=patch))
        out = self.run_hook("PreToolUse", tool="codex", cfg=cfg, tool_name="apply_patch", tool_input=patch, cwd=self.beta,
                            session_id="patch")
        self.assertIn("渡す:3 公開は非公開のリンクで行う。", json.loads(out)["hookSpecificOutput"]["additionalContext"])
        self.assertFalse(self.run_hook("PreToolUse", tool="codex", cfg=cfg, tool_name="apply_patch", tool_input=patch,
                                       cwd=self.beta, session_id="patch"))

    def carry_full_rules(self, cfg, session_id="s1"):
        hk = self.hk(cfg=cfg)
        self.prompt("\n".join(hk.view(s)[0] for s in hk.uniq(hk.scenes) if s["_op"]),
                    cfg=cfg, session_id=session_id)

    def test_carried_instruction_is_not_repeated_by_an_operation(self):
        cfg = self.deliver((r"^Write ", ""))
        hk = self.hk(cfg=cfg)
        self.prompt(hk.short_view(hk.scenes[-1], [1])[0], cfg=cfg)
        out = self.call(cfg, "Write", file_path="/w/a.md")
        self.assertNotIn("渡す:1 ", out)
        self.assertIn("渡す:2 ", out)
        self.assertIn("渡す:3 ", out)
        self.run_hook("SessionStart", source="resume", cfg=cfg)
        self.assertFalse(self.call(cfg, "Write", file_path="/w/b.md"))

    def test_operation_rows_choose_their_rules(self):
        cfg = self.deliver((r"1, 9: ^Write ", ""), (r"3: ^Write .*\.html$", ""), (r"2: ^Bash .*publish", ""))
        self.carry_full_rules(cfg)
        self.assertEqual(self.call(cfg, "Write", file_path="/w/a.md").splitlines()[1:], ["渡す:1 渡す前に `check.py scan` を流す。"])
        out = self.call(cfg, "Write", file_path="/w/a.html")    # only rule 3 is new
        self.assertEqual(out.splitlines()[1:], ["渡す:3 公開は非公開のリンクで行う。"])
        self.assertFalse(self.call(cfg, "Write", file_path="/w/a.html"))
        self.assertEqual(self.call(cfg, "Bash", command="./publish.sh").splitlines()[1:],
                         ["渡す:2 図は 1 枚ずつ開く。開かずに渡すと崩れが残る → 開いてから渡す。"])
        gone = self.deliver(("8: ^Write ", ""))                # no rule left to show: nothing after the whole block
        self.assertIn("規則の指示（全文は", self.call(gone, "Write", file_path="/w/x.md", session_id="gone"))
        self.assertEqual(self.call(gone, "Write", file_path="/w/x.md", session_id="gone"), "")

    def test_the_short_forms_of_one_call_share_op_max(self):
        cfg = self.deliver((r"^Write ", ""), op_max=80)
        twin = os.path.join(self.root, "skills", "twin", "SKILL.md")
        write(twin, "# twin\n\n## 必須\n- Keep the twin short.\n")
        cfg["scenes"].append({"name": "双子", "operation": "^Write ", "projects": "*", "rules": twin})
        self.carry_full_rules(cfg)
        out = self.call(cfg, "Write", file_path="/w/b.md")
        self.assertIn("渡す:3 公開は非公開のリンクで行う。", out)               # the first is whole beyond op_max
        self.assertNotIn("Keep the twin short.", out)
        self.assertTrue(out.endswith("labmemo：省いた作業別の規則（必要時に参照）：双子:1（%s の「必須」 を参照）" % twin), out)
        roomy = dict(cfg, hook={"layers": {"op_max": 1000}})
        self.assertIn("双子:1 Keep the twin short.", self.call(roomy, "Write", file_path="/w/c.md"))
        plain = dict(cfg, hook={})                              # the default, 400
        self.carry_full_rules(plain, "plain")
        self.assertIn("双子:1 Keep the twin short.", self.call(plain, "Write", file_path="/w/b.md", session_id="plain"))

    def test_an_operation_without_its_enforced_step_is_refused_until_the_step(self):
        cfg = self.deliver((r"1: ^Write .*README", ""))
        cfg["scenes"][0]["step"] = r"stop:^Skill (write|proofread-(ja|en))\b"
        call = lambda name, agent=None, **t: self.run_hook("PreToolUse", cfg=cfg, tool_name=name, tool_input=t, cwd=self.beta,
                                                           **({"agent_id": agent} if agent else {}))
        refused = lambda out: out and json.loads(out)["hookSpecificOutput"].get("permissionDecision") == "deny"
        reason = json.loads(call("Write", file_path="/w/README.md", content="x"))["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertTrue(reason.startswith("labmemo：停止。この呼び出しは「渡す」の作業の操作"), reason)
        self.assertIn("`^Skill (write|proofread-(ja|en))\\b`", reason)
        self.assertIn("渡す:1 渡す前に `check.py scan` を流す。", reason)
        self.assertNotIn("渡す:3", reason)                                           # the row's rule numbers
        self.assertTrue(refused(call("Write", file_path="/w/README.md")))            # again until the step comes
        self.assertEqual(call("Write", file_path="/w/notes.md"), "")                 # not the operation
        self.assertFalse(refused(call("Skill", skill="write")))
        self.assertIn("規則の指示（全文は", self.call(cfg, "Write", file_path="/w/README.md"))   # goes through, with the rules
        self.assertFalse(refused(call("Write", file_path="/w/README.md")))           # "context": once is enough
        self.assertTrue(refused(call("Write", agent="a1", file_path="/w/README.md")))   # a subagent's own context
        self.run_hook("SessionStart", source="compact", cfg=cfg)
        self.assertTrue(refused(call("Write", file_path="/w/README.md")))            # a compaction: the step again
        self.prompt("/proofread-ja README を直して", cfg=cfg)                        # a skill the user starts is the step
        self.assertFalse(refused(call("Write", file_path="/w/README.md")))
        self.run_hook("SessionStart", source="resume", cfg=cfg)
        self.assertFalse(refused(call("Write", file_path="/w/README.md")))           # a resumed context keeps it

    def test_a_skill_attached_again_whole_after_a_compaction_keeps_its_step(self):
        write(os.path.join(self.root, "skills", "smallsk", "SKILL.md"), "---\nname: smallsk\ndescription: Small.\n---\n# small\n")
        write(os.path.join(self.root, "skills", "bigsk", "SKILL.md"),
              "---\nname: bigsk\ndescription: Big.\n---\n# big\n" + "x" * 20000 + "\n")
        cfg = self.deliver((r"1: ^Write .*README", ""))
        cfg["scenes"][0]["step"] = r"stop:^Skill (smallsk|bigsk)\b"
        self.index(cfg).refresh()
        refused = lambda out: bool(out) and json.loads(out)["hookSpecificOutput"].get("permissionDecision") == "deny"
        for skill, kept in (("smallsk", True), ("bigsk", False)):
            with self.subTest(skill=skill):
                call = lambda name, **t: self.run_hook("PreToolUse", cfg=cfg, tool_name=name, tool_input=t, cwd=self.beta,
                                                       session_id=skill)
                self.assertFalse(refused(call("Skill", skill=skill)))
                self.assertFalse(refused(call("Write", file_path="/w/README.md")))
                self.run_hook("SessionStart", source="compact", cfg=cfg, session_id=skill)
                self.assertEqual(refused(call("Write", file_path="/w/README.md")), not kept)   # attached again whole
                self.run_hook("SessionStart", source="clear", cfg=cfg, session_id=skill)
                self.assertTrue(refused(call("Write", file_path="/w/README.md")))            # a cleared context

    def test_a_compaction_gives_back_this_parts_statements_the_open_turns_and_their_answers(self):
        rows = [{"t": "2026-01-01T00:00:00", "kind": "user", "text": "古い発言"},
                {"t": "2026-01-01T00:00:03", "kind": "answer", "q": "水は？", "text": "5 Å"},
                {"t": "2026-01-01T00:00:04", "kind": "answer", "q": "水は？", "text": "6 Å"},
                {"t": "2026-01-01T00:00:05", "kind": "end"},
                {"t": "2026-01-03T00:00:00", "kind": "user", "text": "今の発言"},
                {"t": "2026-01-03T00:00:01", "kind": "answer", "q": "塩は？", "text": "0.1 M"},
                {"t": "2026-01-03T00:00:02", "kind": "answer", "q": "塩は？", "text": "0.2 M"}]
        path = ledger.path_of(self.hk().state_path({"session_id": "s1"}))
        write(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        write(self.hk().state_path({"session_id": "s1"}), json.dumps({"since": "2026-01-02T00:00:00"}))
        out = self.run_hook("SessionStart", source="compact")
        self.assertIn("今の発言", out)
        self.assertNotIn("古い発言", out)                                       # answered before the last compaction
        self.assertNotIn("水は？", out)                                         # its turn has ended
        self.assertIn("質問「塩は？」への答え：0.2 M", out)
        self.assertNotIn("0.1 M", out)                                          # the question was asked again
        self.assertIn("（ほかの発言と答え 4 件は %s）" % path, out)
        self.assertIn("要約にある承認・答えは、原文（ここの発言・答え、控えの file、記録した決定）がある物だけを根拠にし", out)
        entries = [{"t": "1", "kind": "user", "text": "a"}, {"t": "3", "kind": "user", "text": "open"},
                   {"t": "5", "kind": "user", "text": "new"}]
        self.assertEqual([r["text"] for r in selector.current_statements(entries, "4", "2")], ["open", "new"])
        self.assertEqual([r["text"] for r in selector.current_statements(entries, "4", "")], ["a", "open", "new"])
        self.assertEqual([r["text"] for r in selector.current_statements(entries, "", "2")], ["a", "open", "new"])
        self.run_hook("Stop", session_id="s1")
        self.assertGreater(ledger.last_end(path), "2026-01-01T00:00:05")         # a turn's end is noted

    def test_codex_replays_only_unfinished_turns_and_latest_answers(self):
        path = ledger.path_of(self.hk("codex").state_path({"session_id": "s1"}))
        tr = os.path.join(self.work, "rollout.jsonl")
        events = []
        for turn, text, status in (("a", "answered before", "task_complete"),
                                   ("b", "interrupted", "turn_aborted"),
                                   ("c", "answered since", "task_complete"),
                                   ("d", "still open", "")):
            stamp = "2026-01-0%sT00:00:00" % ("abcd".index(turn) + 1)
            ledger.add(path, "user", text, stamp)
            item = {"type": "UserMessage", "content": [{"type": "text", "text": text}]}
            events.append({"type": "item_completed", "turn_id": turn, "item": item})
            if status:
                events.append({"type": status, "turn_id": turn})
        for answer in ("replaced", "latest"):
            ledger.add(path, "answer", answer, stamp, question="which?")
        write(tr, "".join(json.dumps({"type": "event_msg", "payload": e}) + "\n" for e in events))
        write(self.hk("codex").state_path({"session_id": "s1"}), json.dumps({"since": "2026-01-02T12:00:00"}))
        out = self.run_hook("SessionStart", tool="codex", source="compact", transcript_path=tr)
        for text in ("answered before", "answered since", "replaced"):
            self.assertNotIn(text, out)
        for text in ("interrupted", "still open", "latest"):
            self.assertIn(text, out)

    def transcript(self, *parts):
        """A Claude Code transcript: tool calls with given troubles, split by compactions."""
        path, lines = os.path.join(self.work, "t-%d.jsonl" % len(os.listdir(self.work))), []
        use = lambda cmd="ls": {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash",
                                                                                "input": {"command": cmd}}]}}
        err = lambda text: {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True,
                                                                       "content": text}]}}
        for i, (calls, hooks, refusals, incidents) in enumerate(parts):
            if i:
                lines.append({"type": "system", "subtype": "compact_boundary"})
            lines += [use() for _ in range(calls - incidents)] + [use("labmemo record incident alpha t l")] * incidents
            lines += [err("PreToolUse:Bash hook error: x")] * hooks + [err("The user doesn't want to proceed with this")] * refusals
        lines.append(dict(use(), isSidechain=True))
        write(path, "".join(json.dumps(r) + "\n" for r in lines))
        return path

    def test_troubles_since_the_last_compaction_or_a_break_suggest_a_handover_and_a_clear(self):
        path = self.transcript((40, 1, 0, 0), (40, 3, 1, 2))
        out = self.prompt("alpha の続き", transcript_path=path)
        self.assertIn("直前の圧縮からの guard の停止・拒否・incident は session 全体の 1.7 倍（道具 40 回で 6 件）", out)
        self.assertNotIn("guard の停止・拒否", self.prompt("次へ", transcript_path=path))          # once in each part
        calm = self.transcript((40, 1, 0, 0), (40, 1, 0, 0))
        self.assertNotIn("guard の停止・拒否", self.prompt("alpha の続き", transcript_path=calm, session_id="calm"))
        out = self.prompt("ありがとう、ここまでで", transcript_path=calm, session_id="calm")
        self.assertIn("作業の区切り（この session は圧縮 1 回）", out)
        self.assertNotIn("作業の区切り", self.prompt("ありがとう", transcript_path=calm, session_id="calm"))
        fresh = self.transcript((40, 5, 0, 0))
        self.assertNotIn("作業の区切り", self.prompt("ありがとう", transcript_path=fresh, session_id="fresh"))   # no compaction
        self.assertEqual(selector.trouble({"transcript_path": fresh}, {})["all"], [40, 5])

    def test_handover_triggers_share_one_warning_per_interval(self):
        hk = self.hk()
        for first_break in (False, True):
            tx = {"k": 1, "seg": [40, 0 if first_break else 5], "all": [80, 5]}
            with mock.patch.object(selector, "trouble", return_value=tx):
                self.assertTrue(selector.clear_note(hk, {}, {}, "", first_break))
                tx["seg"] = [40, 5]
                self.assertFalse(selector.clear_note(hk, {}, {}, "", not first_break))
                tx["k"] += 1
                self.assertTrue(selector.clear_note(hk, {}, {}, "", False))

    def test_a_relative_path_meets_the_exclusions_written_for_absolute_paths(self):
        dated = os.path.join(self.beta, "20261208_work")
        os.makedirs(dated, exist_ok=True)
        cfg = self.deliver((r"""1: ^Bash [\s\S]*>>?\s*['"]?(?![^\s'"]*\d{8}_[^\s'"]*README)[^\s'"<>()]*README\.md""", ""))
        cfg["scenes"][0]["step"] = r"stop:^Skill write\b"
        call = lambda c, cwd=self.beta: self.run_hook("PreToolUse", cfg=cfg, tool_name="Bash", tool_input={"command": c},
                                                      cwd=cwd)
        refused = lambda out: bool(out) and json.loads(out)["hookSpecificOutput"].get("permissionDecision") == "deny"
        self.assertFalse(refused(call("cat >> %s/README.md <<'EOF'\nx\nEOF" % dated)))     # absolute: excluded as before
        self.assertFalse(refused(call("cd %s && cat >> README.md <<'EOF'\nx\nEOF" % dated)))
        self.assertFalse(refused(call("cat >> README.md", cwd=dated)))                  # the session's own directory
        self.assertTrue(refused(call("cd %s && echo x > README.md" % self.beta)))       # a project README: still refused
        self.assertTrue(refused(call("cd %s && echo x > README.md; cd 20261208_work" % self.beta)))
        self.assertEqual(selector.absolute_command("cd sub && tee -a 'a b.md' < x > c.md", "/r"),
                         "cd sub && tee -a '/r/a b.md' < x > /r/c.md")              # /r/sub is no directory: cd stays

    def test_an_each_step_is_needed_before_every_operation_and_a_call_can_be_both(self):
        cfg = self.deliver((r"^Bash .*\bsbatch\s", ""))
        cfg["scenes"][0]["step"] = r"stop: each: \bsinfo\b"
        call = lambda c: self.run_hook("PreToolUse", cfg=cfg, tool_name="Bash", tool_input={"command": c}, cwd=self.beta)
        refused = lambda out: bool(out) and json.loads(out)["hookSpecificOutput"].get("permissionDecision") == "deny"
        self.assertIn("操作のたびに手順", json.loads(call("sbatch a.sh"))["hookSpecificOutput"]["permissionDecisionReason"])
        call("sinfo -p gpu")
        self.assertFalse(refused(call("sbatch a.sh")))
        self.assertTrue(refused(call("sbatch b.sh")))
        self.assertFalse(refused(call("sinfo && sbatch c.sh")))                      # the step first, then the operation
        plain = self.deliver((r"^Bash .*\bsbatch\s", ""))                             # without stop: counted, not refused
        plain["scenes"][0]["step"] = r"each: \bsinfo\b"
        out = self.run_hook("PreToolUse", cfg=plain, tool_name="Bash", tool_input={"command": "sbatch a.sh"}, cwd=self.beta,
                            session_id="plain")
        self.assertNotIn("permissionDecision", out)
        rows = hook.compile_scenes([dict(plain["scenes"][0], name="x", file="f", prompt="", command="", step="stop:context:a")])
        self.assertEqual((rows[0]["step_stop"], rows[0]["step_mode"], rows[0]["_step"].pattern), (True, "context", "a"))

    def test_a_scene_named_in_one_line_for_lack_of_room_comes_whole_with_its_next_call(self):
        scenes = []
        for name, tag, cmd in (("大3", "three", r"sbatch|srun"), ("大1", "one", r"qsub"), ("大2", "two", r"qsub|sbatch|srun")):
            rules = os.path.join(self.root, "skills", "big" + tag, "SKILL.md")
            write(rules, "\n".join(["---", "name: big" + tag, "description: Big.", "---", "# big", "", "## 必須（場面：%s）" % name]
                                   + ["- rule-%s %d %s" % (tag, i, "x" * 160) for i in range(15)]) + "\n")
            scenes.append({"name": name, "command": cmd, "projects": "*", "rules": rules})
        cfg = dict(self.cfg, scenes=scenes)
        call = lambda c: json.loads(self.run_hook("PreToolUse", cfg=cfg, tool_name="Bash", tool_input={"command": c}, cwd=self.beta)
                                    or '{"hookSpecificOutput": {"additionalContext": ""}}')["hookSpecificOutput"]["additionalContext"]
        first = call("qsub a.pbs")                          # 大1 whole; 大2 has no room and is named in the closing line
        self.assertIn("rule-one 14", first)
        self.assertNotIn("rule-two 0", first)
        self.assertIn("大2:", first)
        second = call("sbatch b.sh")                        # 大3 takes the room; 大2, named before, is not named again
        self.assertIn("rule-three 14", second)
        self.assertNotIn("rule-two 0", second)
        self.assertNotIn("大2:", second)
        third = call("qsub c.pbs")                          # 大2 now has the room: its rules come whole
        self.assertIn("rule-two 14", third)
        self.assertEqual(call("qsub d.pbs; sbatch e.sh"), "")

    def test_a_scene_is_counted_as_named_only_when_its_closing_line_was_printed(self):
        rules = os.path.join(self.root, "skills", "bigfour", "SKILL.md")
        write(rules, "\n".join(["---", "name: bigfour", "description: Big.", "---", "# big", "", "## 必須（場面：大4）"]
                               + ["- rule-four %d %s" % (i, "x" * 160) for i in range(15)]) + "\n")
        hk = self.hk(cfg=dict(self.cfg, scenes=[{"name": "大4", "command": "qsub", "projects": "*", "rules": rules}]))
        items = [(s, "command") for s in hk.scenes if s["name"] == "大4"]
        self.assertEqual(hk.pack(items, 5), ([], [], []))                      # not even the closing line fits
        texts, given, missed = hk.pack(items, 400)
        self.assertEqual((len(texts), given, [v[0]["name"] for v in missed]), (1, [], ["大4"]))
        self.assertIn("大4", texts[0])

    def test_a_tool_description_does_not_match_a_scene(self):
        self.assertEqual(self.tool("Bash", command="ls out", description="ジョブの出力を一覧する", cwd=self.beta), {})

    def test_a_request_to_a_subagent_is_handed_back_once_with_the_rules_it_lacks(self):
        ask = {"subagent_type": "general-purpose", "description": "run it", "prompt": "ジョブを投げて結果を返す"}
        out = self.tool("Agent", cwd=self.beta, **ask)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertTrue(out["permissionDecisionReason"].startswith(self.hk().lex.layer_request))
        self.assertIn("Never delete a job you did not submit.", out["permissionDecisionReason"])
        self.assertEqual(self.tool("Agent", cwd=self.beta, **ask), {})                           # issued again: it goes through
        write(os.path.join(self.root, "skills", "notes", "SKILL.md"), "# notes\n\n## 必須\n- Keep the notes short.\n")
        write(os.path.join(self.root, "scenes.tsv"), "ノート\tノート|メモ\t\t\t*\tskills/notes/SKILL.md\n", "a")
        first = self.run_hook("PreToolUse", tool_name="Agent", tool_input=ask, cwd=self.beta, session_id="twice")
        self.assertIn('"deny"', first)
        again = json.loads(self.run_hook("PreToolUse", tool_name="Agent", cwd=self.beta, session_id="twice",
                                         tool_input=dict(ask, prompt="ジョブを投げて結果をノートに書く")))["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", again)                                             # not refused a second time:
        self.assertIn("Keep the notes short.", again["additionalContext"])                        # what else it hits comes as context

        def fresh(sid, **kw):
            return self.run_hook("PreToolUse", tool_name="Agent", tool_input=dict(ask, **kw), cwd=self.beta, session_id=sid)
        block = out["permissionDecisionReason"].split("\n\n", 1)[1]
        self.assertFalse(fresh("carries", prompt=block + hook.CTX_END + ask["prompt"]))          # the agent wrote them in
        self.assertFalse(fresh("carries"))
        self.assertFalse(fresh("other-words", prompt="README を読んで要約する"))
        self.assertNotIn('"deny"', fresh("fork", subagent_type="fork"))                          # a fork shares the context
        self.run_hook("PreToolUse", tool_name="Bash", tool_input={"command": "qsub run.pbs"}, cwd=self.beta,
                      session_id="had")                                                           # a context that has the rules
        self.assertFalse(fresh("had"))

    def test_keywords_call_up_any_record(self):
        table = os.path.join(self.work, "keywords.tsv")
        write(table, "record\tkeywords\n# skills\nskill:jobs\t投入, batch queue, hpc\nalpha:D2\t汎関数, functional\n"
                     "beta:D1\tfunctional\n")
        cfg = dict(self.cfg, keywords=table)
        self.index(cfg).refresh()
        out = self.prompt("計算の投入の前に確認して", cfg=cfg, session_id="k1")
        self.assertIn("skill jobs", out)
        self.assertNotIn("alpha:D2", out)
        self.assertEqual(self.prompt("投入はまだ？", cfg=cfg, session_id="k1"), "")                # once per context
        self.assertEqual(self.prompt("計算の投入の前に確認して", session_id="k2"), "")            # no table, no keywords
        self.assertNotIn("alpha:D2", self.prompt("どの汎関数にする？", cfg=cfg, session_id="k3"))  # a project not in work
        self.prompt("alpha の続き", cfg=cfg, session_id="k4")
        out = self.prompt("Which functional for the batch-queue run?", cfg=cfg, session_id="k4")
        self.assertIn("alpha:D2", out)
        self.assertIn("skill jobs", out)
        self.assertNotIn("beta:D1", out)
        h = self.run_hook("PreToolUse", cfg=cfg, session_id="k5", tool_name="Bash", cwd=self.work,
                          tool_input={"command": "ls", "description": "ジョブ: List what the HPC queue holds"})
        self.assertEqual(h, "")
        h = self.run_hook("PreToolUse", cfg=cfg, session_id="k5", tool_name="Agent", cwd=self.work,
                          tool_input={"description": "Check the queue", "prompt": "List what the HPC queue holds"})
        self.assertIn("skill jobs", json.loads(h)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.index(cfg).names_in("hpc の投入"), [])                                # a keyword is not a name
        more = os.path.join(self.work, "more.tsv")                                                 # a second table
        write(more, "beta:D1\tbasis set\n")
        both = dict(cfg, keywords=[table, more])
        self.index(both).refresh()
        self.prompt("beta の続き", cfg=both, session_id="k7")
        self.assertIn("beta:D1", self.prompt("Which basis set?", cfg=both, session_id="k7"))
        two = dict(cfg, hook={"layers": {"keyword_hits": {"skill": 1, "*": 2}}})  # two of a record's keywords
        self.prompt("alpha の続き", cfg=two, session_id="k6")
        out = self.prompt("Which functional for the batch-queue run?", cfg=two, session_id="k6")
        self.assertIn("skill jobs", out)
        self.assertNotIn("alpha:D2", out)
        self.assertIn("alpha:D2", self.prompt("汎関数（functional）はどれにする？", cfg=two, session_id="k6"))

    def test_a_project_keyword_is_a_one_line_reference_not_its_name(self):
        table = os.path.join(self.work, "keywords.tsv")
        write(table, "project:beta\tsitegen, 静的サイト\n")
        cfg = dict(self.cfg, keywords=table)
        self.index(cfg).refresh()
        out = self.prompt("sitegen の続きをやろう", cfg=cfg, session_id="pk1")
        self.assertIn("- project beta · docs site", out)
        self.assertNotIn("project beta の状態", out)
        self.assertEqual(self.hk(cfg=cfg).named("sitegen の続きをやろう"), [])                     # not a name
        with open(self.hk(cfg=cfg).state_path({"session_id": "pk1"}), encoding="utf-8") as f:
            self.assertEqual(json.load(f).get("work") or {}, {})                                # it does not enter beta
        self.prompt("beta の README を直して", cfg=cfg, session_id="pk2")
        self.assertNotIn("project beta ·", self.prompt("静的サイトの設定は？", cfg=cfg, session_id="pk2"))  # beta in work

    def test_console_script_is_masked_in_shell_command_position(self):
        commands = ("labmemo search x", "/opt/bin/labmemo record decide other 'text'",
                    "~/.local/bin/labmemo recall other", "cd /x && labmemo recall other",
                    "false || labmemo search x", "true; labmemo search x",
                    "cat x | labmemo search x", "true\nlabmemo search x",
                    "(labmemo search x)", "echo $(labmemo search x)", 'echo "$(labmemo search x)"',
                    'echo "$(printf "%s" x; /opt/bin/labmemo search x)"',
                    "env X=1 labmemo search x", "env -u X /opt/bin/labmemo search x",
                    "timeout -k 5s 60s labmemo search x", "time -p /opt/bin/labmemo search x",
                    "time env X=1 timeout 60s labmemo search x",
                    "'/opt/My Bin/labmemo' search x", ["labmemo", "search", "x"])
        for command in commands:
            with self.subTest(command=command):
                self.assertNotIn(CONSOLE_SCRIPT, selector.project_command(command))
        for command in ("cat docs/labmemo.md", "command -v labmemo", "echo '$(labmemo search x)'",
                        "cat <<'EOF'\nlabmemo search x\nEOF"):
            with self.subTest(command=command):
                self.assertEqual(selector.project_command(command), command)
        self.assertTrue(selector.project_command("labmemo recall labmemo").endswith("recall labmemo"))

    def test_a_console_script_call_does_not_name_its_project_in_a_scene(self):
        cfg = dict(self.cfg, projects={"alpha": {"aliases": [CONSOLE_SCRIPT]}, "beta": {"aliases": ["other"]}})
        hk = hook.Hook(Memory(cfg, "test"), "claude", preview=True)
        executable_path = os.path.join(self.alpha, "bin", CONSOLE_SCRIPT)
        commands = [("labmemo search x", False), ("/opt/bin/labmemo record decide other 'text'", False),
                    ("cd /x && labmemo recall other", False), ("cat docs/labmemo.md", False),
                    (executable_path + " search x", False),
                    ("cat " + executable_path, True), ("labmemo search " + executable_path, True)]
        for cmd, names_alpha in commands:
            with self.subTest(command=cmd):
                hk.trace.clear()
                st = {}
                h = {"tool_name": "Bash", "cwd": self.beta, "tool_input": {"command": cmd}}
                selector.on_tool(hk, h, st)
                self.assertEqual(hk.trace["Matched projects"], {"alpha", "beta"} if names_alpha else {"beta"})

    def test_a_console_script_after_a_newline_is_not_a_project_operand(self):
        cfg = dict(self.cfg, projects={"alpha": {"aliases": [CONSOLE_SCRIPT]}})
        hk = self.hk(cfg=cfg)
        track = os.path.join(self.alpha, "AGENTS.md")
        executable = os.path.join(self.alpha, "bin", CONSOLE_SCRIPT)
        previous = "2000-01-01T00:00:00"
        st = {"work": {track: previous}}
        for command in (f"cd\n{executable} search x", "record decide\nlabmemo search x"):
            h = {"tool_name": "Bash", "cwd": self.beta, "tool_input": {"command": command}}
            selector.on_tool(hk, h, st)
            self.assertEqual(st["work"][track], previous)
        h["tool_input"]["command"] = f"cd {self.alpha} && labmemo search x"
        selector.on_tool(hk, h, st)
        self.assertGreater(st["work"][track], previous)

    def test_user_prompt_and_other_text_keep_the_console_script_alias(self):
        cfg = dict(self.cfg, projects={"alpha": {"aliases": [CONSOLE_SCRIPT]}})
        self.assertIn("- project alpha ·", self.prompt("labmemo の検索を直したい", cfg=cfg, cwd=self.beta))
        hk = self.hk(cfg=cfg)
        track = os.path.join(self.alpha, "AGENTS.md")
        request = {"tool_name": "Agent", "tool_input": {"prompt": "labmemo の検索を調べて"}}
        self.assertEqual(hk.named(hk.request_text(request)), [track])

    def test_recall_command_does_not_use_the_executable_as_the_qualifier_of_a_decision(self):
        cfg = dict(self.cfg, projects={"alpha": {"aliases": [CONSOLE_SCRIPT]}})
        hk = self.hk(cfg=cfg)
        self.assertNotIn("alpha:D2", {r["id"] for r in selector.recall_data(hk, None, command="labmemo search D2")["references"]})
        for kw in ({"command": "labmemo search alpha:D2"}, {"task": "labmemo の D2"}):
            with self.subTest(kw=kw):
                self.assertIn("alpha:D2", {r["id"] for r in selector.recall_data(hk, None, **kw)["references"]})

    # --- before a fetch and before a question ----------------------------------------------------------------
    def test_a_failure_in_the_layered_parts_leaves_the_rules(self):
        self.prompt("alpha の結果を見て")
        with mock.patch.object(selector, "name_refs", side_effect=RuntimeError("x")), \
                mock.patch("sys.stderr", new=io.StringIO()) as err:
            out = self.tool("Bash", command="curl -O https://example.org/x.pdf && qsub job.pbs", cwd=self.alpha)
        self.assertIn("層の道具の hook の誤りを無視", err.getvalue())
        self.assertIn("Never delete a job", out["additionalContext"])   # the scene's rules, by the hook as before

    def test_fetch_names_what_the_shelf_has(self):
        out = self.tool("WebSearch", query="Lee 2021 barriers umbrella sampling")
        self.assertIn("本棚・知識に既存", out["additionalContext"])
        self.assertIn("Lee_2021_barriers", out["additionalContext"])
        self.assertEqual(self.tool("WebSearch", query="Lee 2021 barriers pdf"), {})
        out = self.tool("Bash", command="cd /tmp/Smith_2020_rates && curl -LO https://doi.org/10.1000/example.1")
        self.assertIn("Smith_2020_rates", out["additionalContext"])
        self.assertEqual(self.tool("Bash", command="curl -LO https://example.org/Lee_2021_barriers.pdf"), {})   # a path is not a number

    def shelve(self, *rows):
        """Add papers to the fixture's shelf: (record name, first author, year, title, DOI, arXiv number)."""
        with open(os.path.join(self.root, "bookshelf", "CATALOG.tsv"), "a", encoding="utf-8") as f:
            for name, author, year, title, doi, arxiv in rows:
                f.write("\t".join(["methods/" + name, author, year, title, doi, arxiv, "pdf", name]) + "\n")
                write(os.path.join(self.root, "bookshelf", "methods", name, "ABSTRACT.md"), "# %s\n" % title)
        self.index().refresh()

    def test_a_common_word_does_not_call_a_paper_up(self):
        self.shelve(("Kromann_2016_benchmark", "Kromann J", "2016", "Towards a Barrier Height Benchmark Set", "10.1000/example.9", ""),
                    ("Zhao_2025_enzyme", "Zhao L", "2025", "An AI-powered Platform for On-the-fly Design with MLIPs", "", "2501.00002"),
                    ("Li_2024_stability", "Li X", "2024", "Stability of Folded Proteins", "", ""),
                    ("Chen_2022_M3GNet", "Chen C", "2022", "M3GNet: A Universal Graph Potential", "", ""))
        fetch = lambda **kw: self.tool("WebSearch", **kw).get("additionalContext", "")
        self.assertEqual(fetch(query="self-contradiction detection in long documents: benchmark results"), "")
        self.assertEqual(fetch(query="AI-powered simulations with MLIPs, on-the-fly"), "")       # ordinary words of a title
        self.assertEqual(fetch(query="thermal stability of li ion cells"), "")                    # a short family name alone
        self.assertEqual(self.prompt("benchmark の結果と stability を見て"), "")                  # the same names in a prompt
        self.assertIn("Kromann_2016_benchmark", fetch(query="Kromann barrier height benchmark"))  # with the first author
        self.assertIn("Li_2024_stability", fetch(query="protein stability, Li (2024)"))           # a short one with the year
        self.assertIn("Chen_2022_M3GNet", fetch(query="M3GNet universal potential"))              # a proper name stands alone
        out = self.tool("WebFetch", url="https://arxiv.org/abs/2501.00002", prompt="Give the title.")
        self.assertIn("Zhao_2025_enzyme", out["additionalContext"])                               # a number

    def test_fetch_is_silent_when_what_it_names_was_shown(self):
        self.shelve(("Kromann_2016_benchmark", "Kromann J", "2016", "Towards a Barrier Height Benchmark Set", "", ""))
        url = "https://arxiv.org/abs/2101.00001"
        self.assertIn("Lee_2021_barriers", self.tool("WebFetch", url=url, prompt="Give the title.")["additionalContext"])
        self.assertEqual(self.tool("WebFetch", url=url, prompt="Quote the barrier heights of the benchmark set."), {})
        self.assertEqual(self.tool("WebSearch", query="Lee 2021 barriers benchmark results"), {})   # no next-best record
        self.run_hook("SessionStart", source="compact")
        self.assertIn("Lee_2021_barriers", self.tool("WebFetch", url=url, prompt="Give the title.")["additionalContext"])

    def test_which_words_read_as_a_proper_name(self):
        proper = RefIndex.proper
        for w in ("MACE-POLAR-1", "MemGPT", "OMol25", "GFN2-xTB", "DL-FIND", "OpenMM", "AlphaFold-Multimer", "RK-682"):
            self.assertTrue(proper(w), w)
        for w in ("benchmark", "CLAUDE", "MLIPs", "WIREs", "AI-powered", "on-the-fly", "High-Efficiency", "Diels-Alder",
                  "Phase-1", "ML/MM-based", "DFT+U"):
            self.assertFalse(proper(w), w)
        self.assertEqual(RefIndex.title_words("WIREs review: a force-field-native platform for PET-MAD and MLIPs"), ["PET-MAD"])
        self.assertTrue(RefIndex.backed("Kastner_2011_umbrella", "kästner umbrella sampling review"))
        self.assertFalse(RefIndex.backed("Li_2024_stability", "stability of li ion cells"))

    def test_a_question_goes_through_even_when_the_records_cover_it(self):
        write(os.path.join(self.alpha, "DECISIONS.md"),
              "D4 2026-01-09 · The cluster keeps the waters within 5 Å of the substrate and the catalytic residues · 「水は 5 Å」\n",
              "a")
        self.index().refresh()
        self.prompt("alpha の結果を見て")
        q = "Which waters does the cluster keep: those within 5 Å of the substrate and catalytic residues, or all waters?"
        self.assertEqual(self.tool("AskUserQuestion", questions=[{"question": q, "header": "h", "multiSelect": False,
                                   "options": [{"label": "within 5 Å", "description": ""}]}]), {})

    def test_the_decisions_a_session_records_come_back_after_a_compaction(self):
        from labmemo.writer import Writer
        self.prompt("alpha の結果を見て")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "other", "CODEX_THREAD_ID": ""}):
            other = Writer(Memory(self.cfg, "test"), related=False).decide("alpha", "Keep the waters", "同じ", topic="計算")["id"]
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s1", "CODEX_THREAD_ID": ""}):
            mine = Writer(Memory(self.cfg, "test"), related=False).decide("alpha", "Cut at 5 Å", "5 Å で", topic="計算")["id"]
        self.index().refresh()
        out = self.run_hook("SessionStart", source="compact")
        self.assertIn("この session で記録した決定：", out)
        listed = out.split("この session で記録した決定：")[1]
        self.assertIn(mine, listed)
        self.assertNotIn(other, listed)                                         # another session's decision

    # --- the session's statements ------------------------------------------------------------------------------
    def test_ledger_redacts_secret_shapes(self):
        tokens = [
            "sk-" + "Synthetic0" * 3,
            "ghp_" + "S0" * 18,
            "github_pat_" + "Synthetic_0" * 3,
            "AKIA" + "0123456789ABCDEF",
            "xoxb-12345678-12345678-" + "Synthetic0" * 3,
        ]
        ordinary = [
            "通常の日本語と ordinary English prose.",
            "Open the files /work/" + tokens[0] + "/notes and " + tokens[1] + ".txt.",
            "Read doi:10.1234/" + tokens[2] + " for details.",
            "PATH_TOKEN=/work/notes.txt and TEST_API_KEY=10.1234/example",
        ]
        secrets = [
            ("Tokens: " + ", ".join(tokens) + ".", "Tokens: " + ", ".join(["[REDACTED]"] * 5) + "."),
            ("Authorization: Bearer firstPart.second-part.third_part", "Authorization: Bearer [REDACTED]"),
            ("SERVICE_API_KEY='sample-key'", "SERVICE_API_KEY='[REDACTED]'"),
            ('SERVICE_TOKEN="sample_token"', 'SERVICE_TOKEN="[REDACTED]"'),
            ("SERVICE_SECRET=sample_secret", "SERVICE_SECRET=[REDACTED]"),
            ("-----BEGIN RSA PRIVATE KEY-----\nsynthetic-key-material\n-----END RSA PRIVATE KEY-----",
             "-----BEGIN RSA PRIVATE KEY-----\n[REDACTED]\n-----END RSA PRIVATE KEY-----"),
        ]
        statement = "\n".join(ordinary + [raw for raw, _ in secrets] + ["後続の文。 End of statement."])
        expected = "\n".join(ordinary + [masked for _, masked in secrets] + ["後続の文。 End of statement."])
        path = os.path.join(self.work, "fixture.ledger.jsonl")
        self.assertTrue(ledger.add(path, "user", statement, "now", question="Question about " + tokens[0]))
        self.assertEqual(ledger.rows(path)[0]["text"], expected)
        self.assertEqual(ledger.rows(path)[0]["q"], "Question about [REDACTED]")

    def test_hook_applies_ledger_redaction_settings(self):
        token = "sk-" + "Synthetic0" * 3
        custom = dict(self.cfg, ledger={"redact_patterns": [r"demo:(?P<secret>[\w-]+)"]})
        off = dict(self.cfg, ledger={"redact": False})
        self.run_hook("UserPromptSubmit", cfg=custom, prompt="Keep demo:private-value " + token)
        self.run_hook("PostToolUse", cfg=custom, tool_name="AskUserQuestion",
                      tool_response={"answers": {"Question demo:private-value": "Answer " + token}})
        self.run_hook("UserPromptSubmit", cfg=off, prompt="Keep " + token)
        path = os.path.join(self.cfg["state_dir"], "hook", "s1.ledger.jsonl")
        rows = ledger.rows(path)
        self.assertEqual([row["text"] for row in rows],
                         ["Keep demo:[REDACTED] [REDACTED]", "Answer [REDACTED]", "Keep " + token])
        self.assertEqual(rows[1]["q"], "Question demo:[REDACTED]")

    def test_statements_and_answers_come_back_after_a_compaction(self):
        self.prompt("alpha の結果を見て")
        self.prompt("原子の構成と並び順は全候補でそろっている前提で")
        self.prompt("<task-notification>done</task-notification>")
        self.run_hook("PostToolUse", tool_name="AskUserQuestion", tool_input={},
                      tool_response={"questions": [], "answers": {"水はどうしますか？": "5 Å 以内 (Recommended)"}})
        out = self.run_hook("SessionStart", source="compact")
        self.assertIn("project alpha の状態", out)
        self.assertIn("compaction 前のユーザーの発言", out)
        self.assertIn("原子の構成と並び順は全候補でそろっている前提で", out)
        self.assertIn("質問「水はどうしますか？」への答え：5 Å 以内 (Recommended)", out)
        self.assertNotIn("task-notification", out)
        self.assertLess(out.index("alpha の結果を見て"), out.index("原子の構成"))            # oldest first

    def test_a_dry_run_shows_a_refused_call(self):
        cfg = self.deliver((r"^Bash .*\bsbatch\s", ""))
        cfg["scenes"][0]["step"] = r"stop: each: \bsinfo\b"
        with mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(hook.dry_run("claude", cfg, "alpha", self.beta, tool_command="sbatch a.sh"), 0)
        self.assertIn("操作のたびに手順", out.getvalue())

    def test_a_dry_run_keeps_no_statement(self):
        with mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(hook.dry_run("claude", self.cfg, "alpha の続き", self.work), 0)
        self.assertIn("alpha", out.getvalue())
        self.assertFalse(os.path.exists(self.cfg["state_dir"]))

    def test_disabled_ledger_skips_prompt_and_answer_writes_and_compaction_reads(self):
        self.prompt("alpha の古い発言")
        path = ledger.path_of(self.hk().state_path({"session_id": "s1"}))
        existing = ledger.rows(path)
        self.assertEqual([r["text"] for r in existing], ["alpha の古い発言"])
        cfg = dict(self.cfg, hook={"ledger": False})
        with mock.patch.object(ledger, "add") as add, mock.patch.object(ledger, "rows") as rows:
            self.prompt("alpha の新しい発言", cfg=cfg)
            self.run_hook("PostToolUse", cfg=cfg, tool_name="AskUserQuestion",
                          tool_response={"answers": {"Question?": "An answer"}})
            out = self.run_hook("SessionStart", cfg=cfg, source="compact")
            add.assert_not_called()
            rows.assert_not_called()
        self.assertIn("project alpha の状態", out)
        self.assertNotIn("alpha の古い発言", out)
        self.assertEqual(ledger.rows(path), existing)

    def test_statements_lists_and_deletes_by_age_in_the_hook_state_directory(self):
        state_dir = os.path.join(self.cfg["state_dir"], "hook")
        old_path = os.path.join(state_dir, "old.ledger.jsonl")
        boundary_path = os.path.join(state_dir, "boundary.ledger.jsonl")
        new_path = os.path.join(state_dir, "new.ledger.jsonl")
        now = datetime.datetime(2026, 2, 10, 12).timestamp()
        for path, days, body in [(old_path, 35, "old"), (boundary_path, 30, "edge"), (new_path, -1, "newer")]:
            write(path, body)
            stamp = now - days * 86400
            os.utime(path, (stamp, stamp))
        keep = [os.path.join(state_dir, "old.json"), os.path.join(state_dir, "nested", "nested.ledger.jsonl"),
                os.path.join(self.work, "elsewhere.ledger.jsonl")]
        for path in keep:
            write(path, "keep")
        link = os.path.join(state_dir, "linked.ledger.jsonl")
        os.symlink(keep[-1], link)
        with mock.patch.object(ledger.time, "time", return_value=now):
            self.assertEqual(self.cli("statements"), (0, "保存した発言 3 件、計 12 バイト。最古 2026-01-06、"
                                                      "最新 2026-02-11。30 日より古いファイル 1 件。\n", ""))
            self.assertTrue(os.path.isfile(old_path))
            self.assertEqual(self.cli("statements", "--delete"), (0, "保存した発言を 1 件削除\n", ""))
            self.assertFalse(os.path.exists(old_path))
            self.assertTrue(os.path.isfile(boundary_path))
            self.assertTrue(os.path.isfile(new_path))
            self.assertEqual(self.cli("statements", "--older-than", "0", "--delete"),
                             (0, "保存した発言を 2 件削除\n", ""))
        self.assertFalse(os.path.exists(boundary_path))
        self.assertFalse(os.path.exists(new_path))
        self.assertTrue(os.path.islink(link))
        for path in keep:
            self.assertTrue(os.path.isfile(path))

    def test_statements_uses_the_same_state_directory_override_as_the_hook(self):
        cfg = dict(self.cfg, language="en", hook={"state_dir": "custom-state"})
        self.assertEqual(self.cli("statements", cfg=cfg),
                         (0, "0 files of saved messages, 0 bytes total. Oldest: -. Newest: -. Older than 30 days: 0.\n", ""))
        self.assertFalse(os.path.exists(os.path.join(self.work, "custom-state")))
        event = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": self.work, "prompt": "statement"}
        self.assertEqual(hook.main("claude", os.path.join(self.work, "config.json"),
                                   stdin=io.BytesIO(json.dumps(event).encode()), stdout=io.BytesIO()), 0)
        state_path = os.path.join(self.work, "custom-state", "s1.ledger.jsonl")
        self.assertTrue(os.path.isfile(state_path))
        self.assertEqual(self.cli("statements", "--older-than", "0", "--delete", cfg=cfg),
                         (0, "Files of saved messages deleted: 1.\n", ""))
        self.assertFalse(os.path.exists(state_path))

    def test_statements_archives_only_ledgers_and_rejects_delete(self):
        state_dir = self.cfg["state_dir"]
        active = os.path.join(state_dir, "hook", "fixture.ledger.jsonl")
        cache = os.path.join(state_dir, "sessions", "claude", "fixture.json")
        write(active, "ledger contents")
        write(cache, "cached text")
        with self.assertRaises(SystemExit) as error:
            self.cli("statements", "--archive", "--delete")
        self.assertEqual(error.exception.code, 2)
        self.assertTrue(os.path.isfile(active))
        self.assertEqual(self.cli("statements", "--older-than", "0", "--archive"),
                         (0, "保存した発言を 1 件アーカイブに移動\n", ""))
        archived = os.path.join(state_dir, "archive", "hook", "fixture.ledger.jsonl")
        with open(archived, encoding="utf-8") as f:
            self.assertEqual(f.read(), "ledger contents")
        self.assertFalse(os.path.exists(active))
        self.assertTrue(os.path.isfile(cache))

    def test_statements_fit_the_cap_newest_first(self):
        path = os.path.join(self.work, "l.jsonl")
        for i in range(10):
            ledger.add(path, "user", "statement %d %s" % (i, "y" * 500), "2026-01-01T00:00:%02d" % i)
        chosen, left = ledger.pick(ledger.rows(path), "", 2000)
        self.assertEqual([r["text"][:11] for r in chosen], ["statement 7", "statement 8", "statement 9"])
        self.assertEqual(left, 7)
        chosen, _ = ledger.pick(ledger.rows(path), "2026-01-01T00:00:08", 1200)
        self.assertEqual([r["text"][:11] for r in chosen], ["statement 8", "statement 9"])

    # --- the index -------------------------------------------------------------------------------------------
    def test_index_rereads_only_changed_files(self):
        ix = self.index()
        self.assertEqual(ix.refresh(), 0)
        write(os.path.join(self.alpha, "DECISIONS.md"), "D4 2026-01-09 · A new decision about restraints · 「追加」\n", "a")
        self.assertEqual(ix.refresh(), 1)
        self.assertEqual(ix.get("alpha:D4")["date"], "2026-01-09")
        self.assertEqual(ix.max_decision("alpha"), 4)
        os.unlink(os.path.join(self.alpha, "DECISIONS.md"))
        ix.refresh()
        self.assertIsNone(ix.get("alpha:D4"))

    def test_rereading_a_file_replaces_its_rows(self):
        ix = self.index()
        self.assertTrue(ix.open())
        count = lambda: ix.db.execute("SELECT COUNT(*), COUNT(DISTINCT id) FROM rec").fetchone()
        before = count()
        self.assertEqual(before[0], before[1])
        for path, label, _ in ix.sources():                 # every file again, twice: a catalog's papers live elsewhere
            os.utime(path, (1, 1))
        self.assertGreater(ix.refresh(), 3)
        for path, label, _ in ix.sources():
            os.utime(path, (2, 2))
        ix.refresh()
        self.assertEqual(count(), before)
        self.assertEqual(ix.db.execute("SELECT COUNT(*) FROM term WHERE n NOT IN (SELECT n FROM rec)").fetchone()[0], 0)

    def test_one_index_however_the_configuration_is_spelled_and_a_host_driven_tool_call_starts_the_check(self):
        from labmemo.index import index_path
        link = self.work + "_link"
        os.symlink(self.work, link)
        self.addCleanup(os.unlink, link)
        other = dict(self.cfg, state_dir=os.path.join(link, "state"))
        self.assertEqual(index_path(Memory(other, "test")), index_path(Memory(self.cfg, "test")))
        shutil.rmtree(os.path.join(self.work, "index"))
        hk = self.hk()
        h = {"hook_event_name": "PreToolUse", "session_id": "s9", "cwd": self.work, "tool_name": "Bash",
             "tool_input": {"command": "ls"}}
        st, path = hk.load(h)
        with mock.patch.object(hk, "flush_log") as flush:
            hk.on_tool(h, st)
            flush.assert_not_called()                           # not while the session's lock is held
            hk.save(st, path)
        flush.assert_called_once()
        self.assertTrue(hk.want_refresh)

    def test_hook_without_an_index_still_prints_the_state(self):
        shutil.rmtree(os.path.join(self.work, "index"))
        self.assertIn("project alpha の状態", self.prompt("alpha の結果を見て mdtool も"))

    # --- the command line ----------------------------------------------------------------------------------------
    def cli(self, *args, cfg=None):
        import contextlib
        import io
        from labmemo.cli import main
        path = os.path.join(self.work, "config.json")
        write(path, json.dumps(cfg or self.cfg))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--config", path, *args])
        return code, out.getvalue(), err.getvalue()

    def test_recall_prints_the_state_the_rules_and_the_references(self):
        code, out, _ = self.cli("recall", "al", "--task", "cluster radius と mdtool", "--command", "qsub run.pbs")
        self.assertEqual(code, 0)
        self.assertIn("project alpha の状態", out)
        self.assertIn("Never delete a job you did not submit.", out)
        self.assertIn("- 知識 mdtool.md", out)
        self.assertIn("- 決定 alpha:D3", out)
        code, out, _ = self.cli("recall", "alpha", "--task", "cluster radius", "--json")
        self.assertEqual(json.loads(out)["project"], "alpha")                               # the records as JSON, as before
        self.assertEqual(self.cli("recall", "nowhere")[0], 1)

    def test_agent_choice_round_trips_through_the_cli_and_hook(self):
        text = "Calibrate the interferometer using an ultraviolet reference"
        code, out, err = self.cli("record", "decide", "alpha", text, "--by", "agent", "--topic", "計算")
        self.assertEqual(code, 0, err)
        self.assertIn(f"· {text} · （agent が選択）", out)
        code, out, err = self.cli("read", "alpha:D5", "--json")
        self.assertEqual(code, 0, err)
        record, = json.loads(out)["records"]
        self.assertEqual(record["by"], "agent")
        self.assertEqual(record["text"], text + " · （agent が選択）")
        for args in [("recall", "alpha", "--task", text), ("read", "alpha:D5"), ("decisions", "alpha"),
                     ("history", "alpha", "D5"), ("search", "alpha:D5")]:
            with self.subTest(command=args[0]):
                code, out, err = self.cli(*args)
                self.assertEqual(code, 0, err)
                self.assertIn("［agent が選択］", out)
        with mock.patch("sys.stdin", io.StringIO(text)):
            code, out, err = self.cli("related", self.beta)
        self.assertEqual(code, 0, err)
        self.assertIn("［agent が選択］", out)
        self.index().refresh()
        self.prompt("alpha の結果を見て")
        self.assertIn("- 決定 alpha:D5 ［agent が選択］ ·", self.prompt("D5 は？"))

    def test_recall_adds_the_skills_and_rules_that_are_relevant_enough(self):
        write(os.path.join(self.root, "skills", "figures", "SKILL.md"),
              "---\nname: figures\ndescription: Drawing diagrams and figures for a report.\n---\n# figures\n")
        self.index().refresh(force=True)

        def refs(task, cfg=None):
            return (self.cli("recall", "alpha", "--task", task, cfg=cfg)[1].split("参照", 1) + [""])[1]
        short = refs("delete the job and submit it again, then draw a diagram for the report")
        self.assertIn("- skill global:skill:figures", short)                 # by its name and stated purpose
        self.assertIn("Never delete a job you did not submit.", short)       # a rule that covers a fifth of the task
        long_task = ("先週の打ち合わせの続きで、来週の報告に向けて全体の流れを見直したい。まず前回の指摘を整理して、"
                     "それから delete the job and submit it again, and draw a diagram of the pipeline for the report, "
                     "最後に共同研究者へ送る文面も用意する。締切は金曜で、順番は任せる。")
        self.assertIn("- skill global:skill:figures", refs(long_task))       # a skill is ranked whatever the length
        self.assertNotIn("Never delete a job", refs(long_task))              # a small share of a long task: cut
        loose = dict(self.cfg, hook={"layers": {"recall_min": 0.02}})
        self.assertIn("Never delete a job", refs(long_task, loose))          # the cut is a setting
        self.assertNotIn("skill", refs("来週の予定を確認する"))               # nothing fits: nothing is added

    def test_recall_text_and_json_hold_the_same_records_within_their_scope(self):
        """The text and the JSON of recall come from one selection: the store's know-how and a reviewed rule are in
        both, and a research rule (RESEARCH.md, domain 研究) reaches alpha (研究) but not beta (ソフトウェア)."""
        write(os.path.join(self.root, "RESEARCH.md"),
              "\n## 計算\n- Always freeze the violet boundary atoms of every nanopore cluster model.\n", "a")
        code, out, err = self.cli("note", "knowhow", "violet nanopore stage", "--project", "alpha",
                                  "--body", "The violet nanopore runs need the cooled stage and a fresh boundary.")
        tip = json.loads(out)["id"]
        code, out, err = self.cli("note", "rule", "violet nanopore boundary check",
                                  "--body", "Check the violet nanopore boundary before every cluster run.")
        rule = json.loads(out)["id"]
        self.assertEqual(self.cli("review", rule, "active")[0], 0)
        task = "violet nanopore cluster boundary"

        def both(project):
            code, text, err = self.cli("recall", project, "--task", task)
            self.assertEqual(code, 0, err)
            code, out, err = self.cli("recall", project, "--task", task, "--json")
            self.assertEqual(code, 0, err)
            refs = json.loads(out)["references"]
            self.assertEqual([r["line"] for r in refs], text.split("参照", 1)[1].strip().splitlines()[1:]
                             if refs else [])
            return text, {r["id"] for r in refs}, refs
        text, ids, refs = both("alpha")
        self.assertIn(tip, ids)
        self.assertIn(rule, ids)
        self.assertIn("Always freeze the violet boundary", text)
        self.assertTrue(any(r.get("scope") == "domain:研究" for r in refs))
        text, ids, refs = both("beta")
        self.assertNotIn("Always freeze the violet boundary", text)   # a research rule is not a software project's
        self.assertFalse(any((r.get("scope") or "").startswith("domain:") for r in refs))

    def test_a_pending_decision_is_not_active(self):
        with open(os.path.join(self.alpha, "DECISIONS.md"), "a", encoding="utf-8") as f:
            f.write("D9 2026-01-20 · 〔保留〕 Use the violet cooled stage for every run · 「あとで」\n")
        m = Memory(self.cfg, "test")
        self.assertNotIn("alpha:D9", [r["id"] for r in m.search("violet cooled stage")["results"]])
        held = [r for r in m.search("violet cooled stage", statuses=["pending"])["results"] if r["id"] == "alpha:D9"]
        self.assertEqual([r["status"] for r in held], ["pending"])
        ix = self.index()
        ix.refresh()
        self.assertEqual(ix.get("alpha:D9")["status"], "pending")
        self.assertFalse([r for _, _, r in ix.search("violet cooled stage", kinds=("decision",)) if r["id"] == "alpha:D9"])
        self.prompt("alpha の作業を続ける")
        out = self.tool("AskUserQuestion", questions=[{"question": "violet cooled stage を毎回使いますか？",
                                                       "options": [{"label": "使う"}, {"label": "使わない"}]}])
        self.assertNotIn("alpha:D9", json.dumps(out, ensure_ascii=False))   # a pending decision answers nothing

    def test_note_takes_the_place_of_the_server_tools_and_used_and_usage_are_gone(self):
        code, out, _ = self.cli("note", "knowhow", "tip", "--project", "beta", "--body", "use a cache")
        rid = json.loads(out)["id"]
        self.assertTrue(json.loads(out)["created"])
        for args in (("used", rid, "applied", "--project", "beta"), ("usage",), ("usage", "--days", "7")):
            with self.subTest(args=args), self.assertRaises(SystemExit) as error:
                self.cli(*args)
            self.assertEqual(error.exception.code, 2)           # argparse: invalid choice

    def test_a_title_is_what_a_reference_shows(self):
        code, out, err = self.cli("record", "decide", "alpha", "Use the ωB97X-D functional for single points", "同じでいい",
                                  "--topic", "計算", "--title", "一点計算の汎関数")
        self.assertEqual(code, 0, err)
        self.index().refresh()
        self.prompt("alpha の結果を見て")
        self.assertIn("一点計算の汎関数 ·", self.prompt("D5 は？"))


if __name__ == "__main__":
    unittest.main()
