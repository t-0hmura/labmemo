"""The hook around the layered selector (test_layers.py): project names, the session state and its lock, the dry run,
scene rules on tool calls and the scene log, compaction, PreCompact, the Stop check and the worker's brief."""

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
from research_mem import hook
from research_mem.cli import main
from research_mem.core import Memory


def write(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode, encoding="utf-8") as f:
        f.write(text)


class HookImportTest(unittest.TestCase):
    def test_import_skips_modules_used_on_demand(self):
        code = ("import sys\n"
                "from research_mem import hook\n"
                "print(sorted({'shlex', 'subprocess', 'importlib.metadata'} & sys.modules.keys()))")
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                                env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "[]")


class HookTest(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_w_")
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

    # --- projects ----------------------------------------------------------------------------------------
    def head(self, path):
        return "research-mem：project %s の状態（%s）" % (os.path.basename(path), os.path.join(path, "AGENTS.md"))

    @unittest.skipUnless(hook.fcntl, "requires POSIX flock")
    def test_contended_state_renders_from_snapshot_without_saving(self):
        self.assertIn("S1 Use an angle restraint", self.prompt("alpha", cwd=self.work))
        path = Path(self.cfg["state_dir"], "hook", "s1.json")
        before = path.read_bytes()
        with open(str(path) + ".lock", "a") as lock, mock.patch.object(hook, "STATE_LOCK_WAIT", 0.05):
            hook.fcntl.flock(lock, hook.fcntl.LOCK_EX)
            out = self.prompt("alpha beta", cwd=self.work)
        self.assertIn("- project beta", out)
        self.assertNotIn("S1 Use an angle restraint", out)
        self.assertEqual(path.read_bytes(), before)
        self.assertIn("- project beta", self.prompt("beta", cwd=self.work))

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
        self.assertIn(self.head(self.alpha), self.prompt("projects/alpha/LOG.md を見て", cwd=self.work))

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
        self.prompt("alpha を見て", cwd=self.work)
        self.assertIn(self.head(self.alpha), self.prompt("前に決めたこと覚えてる？", cwd=self.work))
        self.assertNotIn(self.head(self.alpha), self.prompt("do you remember?", cwd=self.work))
        cfg = dict(self.cfg, hook={"recall_words": r"\bremember\b"})
        self.assertIn(self.head(self.alpha), self.prompt("do you remember?", cwd=self.work, cfg=cfg))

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
                self.assertNotIn(self.head(self.alpha), self.prompt(prompt, cwd=self.alpha, cfg=cfg, tool=tool))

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

    def test_dry_run_names_a_state_left_out_without_creating_state(self):
        with mock.patch.dict(hook.TOTAL, {"codex": 400}), redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(hook.dry_run("codex", self.cfg, "alpha qsub", self.work), 0)
        text = buf.getvalue()
        self.assertIn("research-mem：省いた状態（project の現状の file を参照）：" + os.path.join(self.alpha, "AGENTS.md"), text)
        self.assertIn("## 字数で省いた項目", text)
        self.assertFalse(os.path.exists(self.cfg["state_dir"]))

    # --- domain rules ---------------------------------------------------------------------------------
    # --- scenes ---------------------------------------------------------------------------------------
    def test_scene_on_a_tool_call(self):
        out = json.loads(self.run_hook("PreToolUse", tool_name="Bash", tool_input={"command": "qsub run.pbs"}, cwd=self.alpha))
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("「ジョブ」の作業", ctx)
        self.assertIn("「研究のジョブ」の作業", ctx)                  # alpha's field is 研究
        self.assertIn(" Point -o of the job script at the dated dir.", ctx)
        self.assertEqual(self.run_hook("PreToolUse", tool_name="Bash", tool_input={"command": "qsub b.pbs"}, cwd=self.alpha), "")

    def test_subagent_has_its_own_scene_state(self):
        call = dict(tool_name="Bash", tool_input={"command": "qsub run.pbs"}, cwd=self.beta)
        self.assertIn("「ジョブ」の作業", self.run_hook("PreToolUse", **call))
        self.assertIn("「ジョブ」の作業", self.run_hook("PreToolUse", agent_id="a1", **call))
        self.assertEqual(self.run_hook("PreToolUse", agent_id="a1", **call), "")

    def test_research_scene_not_outside_research(self):
        out = json.loads(self.run_hook("PreToolUse", tool_name="Write", tool_input={"file_path": "/x/run.pbs"}))
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("「ジョブ」の作業", ctx)
        self.assertNotIn("研究のジョブ", ctx)

    def test_codex_command_list_and_workdir(self):
        out = self.run_hook("PreToolUse", tool="codex", tool_name="exec_command", cwd="",
                            tool_input={"command": ["bash", "-lc", "qsub a.pbs"], "workdir": self.alpha})
        self.assertIn("「研究のジョブ」の作業", out)

    def test_worker_request_already_carrying_a_block(self):
        brief = self.hk().brief(self.beta, "qsub を流す")
        self.assertIn("「ジョブ」の作業の規則", brief)
        self.assertNotIn("「ジョブ」の作業", self.prompt(brief + hook.CTX_END + "qsub を流して"))

    def test_scene_log(self):
        out, err = io.BytesIO(), io.StringIO()
        path = os.path.join(self.work, "c.json")
        write(path, json.dumps(self.cfg))
        for h in ({"hook_event_name": "UserPromptSubmit", "session_id": "s9", "cwd": self.beta, "prompt": "qsub"},
                  {"hook_event_name": "PreToolUse", "session_id": "s9", "cwd": self.beta, "tool_name": "Bash",
                   "tool_input": {"command": "ls"}}):                # the prompt's words: the rules come with the call
            hook.main("claude", path, io.BytesIO(json.dumps(h).encode()), out)
        with open(os.path.join(self.work, "state", "scene_log.tsv"), encoding="utf-8") as f:
            log = f.read().splitlines()
        self.assertEqual(log[0].split("\t"), list(hook.LOGCOLS))
        row = log[1].split("\t")
        self.assertEqual((row[2], row[3], row[5], row[6], row[8], row[9]), ("claude", "PreToolUse", "ジョブ", "ジョブ:1", "context", "word"))
        self.assertNotIn("Never delete", "\n".join(log))           # IDs only, never the text

    # --- compaction -------------------------------------------------------------------------------------
    def test_compaction_brings_touched_projects(self):
        tr = self.transcript([{"type": "assistant", "timestamp": "2099-01-01T00:00:00Z", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": os.path.join(self.alpha, "LOG.md")}}]}}])
        out = self.run_hook("SessionStart", source="compact", transcript_path=tr)
        self.assertIn(self.head(self.alpha), out)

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
        self.assertEqual(self.stop(said="値を間違えました。incident でない：試算の言い直し"), "")
        self.assertEqual(self.stop(said="できました。"), "")
        self.assertEqual(self.run_hook("Stop", transcript_path=self.transcript([]), stop_hook_active=True), "")

    def test_stop_requires_a_successful_incident_command(self):
        def check(cmd, failed=False, result_id="t"):
            rows = [{"type": "assistant", "message": {"content": [
                {"type": "text", "text": "値を間違えました。"},
                {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": cmd}}]}}]
            if result_id:
                rows.append({"type": "user", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": result_id, "is_error": failed, "content": "output"}]}})
            return self.run_hook("Stop", transcript_path=self.transcript(rows))

        command = "research-mem record incident --minor alpha 題"
        for cmd in ('echo "record incident"', "printf '%s' 'research-mem record incident'",
                    "cat <<EOF\nrecord incident\nEOF", command + " || true", command + " | tail"):
            with self.subTest(cmd=cmd):
                self.assertTrue(check(cmd))
        self.assertTrue(check(command, failed=True))
        self.assertTrue(check(command, result_id="other"))
        self.assertTrue(check(command, result_id=None))
        self.assertFalse(check("cd /tmp && /bin/" + command))
        self.assertFalse(check("record incident alpha 題 行"))

    def test_stop_check_on_a_refused_call(self):
        rows = [{"type": "user", "message": {"content": "流して"}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                                          "content": "PreToolUse:Bash hook error: refused"}]}}]
        self.assertIn("hook による道具の呼び出しの拒否", self.run_hook("Stop", transcript_path=self.transcript(rows)))
        self.assertIn("a hook refused a tool call",
                      self.run_hook("Stop", transcript_path=self.transcript(rows), cfg=dict(self.cfg, language="en")))
        saved = dict(hook.STOP_TEXT)
        try:                                       # a harness that gives the refusal sign empty text turns it off
            hook.STOP_TEXT.update(guard="", reason="失敗の兆候（%s）")
            self.assertEqual(self.run_hook("Stop", transcript_path=self.transcript(rows)), "")
        finally:
            hook.STOP_TEXT.clear()
            hook.STOP_TEXT.update(saved)

    # --- the brief ------------------------------------------------------------------------------------------
    def moved_rules(self):
        write(os.path.join(self.root, "RESEARCH.md"), "\n## 各 project の track から移した規則\n### alpha から\n"
              "- alpha の移した規則\n### gamma から\n- gamma の移した規則\n### 共通\n- Al と書く行\n", "a")

    def test_brief(self):
        self.moved_rules()
        b = self.hk().brief(os.path.join(self.alpha, "runs"))
        self.assertTrue(b.startswith("research-mem：alpha の決定の引き方と制約"))
        self.assertIn("S1 Use an angle restraint", b)
        self.assertIn("有効な決定 2 件", b)
        self.assertIn("### alpha から", b)
        self.assertLess(b.index("### alpha から"), b.index("### gamma から"))   # its own subsection first
        self.assertNotIn("ωB97X-D", b)
        beta = self.hk().brief(self.beta, "qsub を流す")
        self.assertIn("S1 Generate the CLI reference", beta)
        self.assertIn("「ジョブ」の作業の規則", beta)
        self.assertNotIn("研究のジョブ", beta)
        self.assertEqual(self.hk().brief(self.work), "")

    def test_brief_main(self):
        out = io.BytesIO()
        path = os.path.join(self.work, "c.json")
        write(path, json.dumps(self.cfg))
        self.assertEqual(hook.brief_main(self.alpha, True, path, io.BytesIO("qsub".encode()), out), 0)
        self.assertIn("「研究のジョブ」の作業", out.getvalue().decode())

    # --- configuration and failure ---------------------------------------------------------------------------
    def test_config_scenes_and_core_rules(self):
        rules = os.path.join(self.work, "rules.md")
        write(rules, "# Deploy\n\n## 必須\n- Purge the CDN cache after a deploy.\n\n## Compact Instructions\n- keep ids\n")
        cfg = dict(self.cfg, sources=[{"type": "project", "name": "web", "root": self.beta}], core_rules=rules,
                   scenes=[{"name": "deploy", "prompt": "deploy", "command": "make deploy", "rules": rules}])
        self.assertEqual(self.run_hook("UserPromptSubmit", cfg=cfg, prompt="deploy the docs"), "")   # the next call has them
        self.assertIn("Purge the CDN cache", self.run_hook("PreToolUse", cfg=cfg, tool_name="Bash", tool_input={"command": "ls"}))
        self.assertIn("keep ids", self.run_hook("PreCompact", cfg=cfg))

    def test_hidden_project_is_not_shown(self):
        self.assertIn(self.head(self.alpha), self.prompt("alpha", cwd=self.work, session_id="shown"))
        self.assertNotIn("alpha", self.prompt("alpha", cwd=self.work, cfg=dict(self.cfg, exclude_paths=[self.alpha])))

    def test_zone_hides_plans_but_not_the_state(self):
        write(os.path.join(self.alpha, "20261101_trial", "PLAN.md"), "| 段 | 内容 | 合格の条件 | 承認 | 状態 | 操作 |\n"
              "|---|---|---|---|---|---|\n| 1 | 秘密の段 | 通る | 不要 | 未 | |\n")
        with open(os.path.join(self.alpha, "AGENTS.md"), encoding="utf-8") as f:
            track = f.read()
        write(os.path.join(self.alpha, "AGENTS.md"), track.replace("1. Compare the barrier",
                                                                   "1. `%s/20261101_trial/PLAN.md`。Compare the barrier" % self.alpha))
        call = {"tool_name": "Write", "tool_input": {"file_path": os.path.join(self.alpha, "notes.md")}, "cwd": self.work}
        self.run_hook("PreToolUse", session_id="open", **call)       # the session writes in the project: its plans
        self.assertIn("秘密の段", self.prompt("続き", cwd=self.work, session_id="open"))
        write(os.path.join(self.root, "hooks", "zones.tsv"), self.alpha + "\n")
        self.assertIn(self.head(self.alpha), json.loads(self.run_hook("PreToolUse", **call))["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("秘密の段", self.prompt("続き", cwd=self.work))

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


if __name__ == "__main__":
    unittest.main()
