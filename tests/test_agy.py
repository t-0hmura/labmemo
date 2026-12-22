import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from helpers import harness_copy
from research_mem import agy, hook
from research_mem.cli import main
from research_mem.core import Memory
from research_mem.index import RefIndex

CONV = "c0ffee00-0000-4000-8000-000000000001"


class AgyHookTest(unittest.TestCase):
    """agy's payloads (shapes captured from agy 1.5.25) go through the same hook as Claude Code's."""

    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_agy_")
        self.beta = os.path.join(self.root, "projects", "beta")
        rules = os.path.join(self.root, "skills", "deliver", "SKILL.md")
        os.makedirs(os.path.dirname(rules), exist_ok=True)
        with open(rules, "w", encoding="utf-8") as f:
            f.write("# deliver\n\n## 必須\n- 渡す前に `check.py scan` を流す。\n")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "index_dir": os.path.join(self.work, "index"), "language": "ja",
                    "sources": [{"type": "harness", "home": self.root}],
                    "scenes": [{"name": "渡す", "operation": r"^Write .*README", "step": r"stop:^Read .*SKILL\.md",
                                "projects": "*", "rules": rules}]}
        RefIndex(Memory(self.cfg, "test")).refresh()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def send(self, event, conv=CONV, root=CONV, **fields):
        d = dict({"hookEventName": event, "conversationId": conv, "rootConversationId": root, "cwd": self.beta,
                  "transcriptPath": os.path.join(self.work, "transcript_full.jsonl"), "modelName": "auto",
                  "workspacePaths": [self.beta]}, **fields)
        out = io.BytesIO()
        hook.main("agy", self.cfg, stdin=io.BytesIO(json.dumps(d).encode()), stdout=out)
        text = out.getvalue().decode().strip()
        return json.loads(text) if text else {}

    def tool(self, event, name, conv=CONV, **args):
        return self.send(event, conv=conv, toolCall={"id": "toolu_1", "name": name, "args": args}, stepIdx=3)

    def injected(self, out):
        return "\n\n".join(s["systemMessage"]["systemMessage"] for s in out.get("injectSteps", []))

    def test_tool_calls_and_conversations_read_as_the_hooks_own(self):
        self.assertEqual(agy.tool_call({"toolCall": {"name": "run_command", "args": {"CommandLine": "ls", "Cwd": "/w"}}}),
                         ("Bash", {"command": "ls", "workdir": "/w"}))
        self.assertEqual(agy.tool_call({"toolCall": {"name": "write_file", "args": {"Path": "/w/a.md", "Content": "x"}}}),
                         ("Write", {"file_path": "/w/a.md", "content": "x"}))
        self.assertEqual(agy.tool_call({"toolCall": {"name": "edit_file", "args": {"Path": "/w/a.md", "Target": "a", "Replacement": "b"}}}),
                         ("Edit", {"file_path": "/w/a.md", "old_string": "a", "new_string": "b"}))
        self.assertEqual(agy.tool_call({"toolCall": {"name": "edit_file", "args": {"Path": "/w/a.md", "Edits": [{"Target": "a", "Replacement": "b"}]}}}),
                         ("MultiEdit", {"file_path": "/w/a.md", "edits": [{"old_string": "a", "new_string": "b"}]}))
        self.assertEqual(agy.tool_call({"toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Reader", "Prompt": "check"}}}),
                         ("Agent", {"subagent_type": "research", "description": "Reader", "prompt": "check"}))
        self.assertEqual(agy.tool_call({"toolCall": {"name": "generate_image", "args": {"Prompt": "p"}}}),
                         ("generate_image", {"Prompt": "p"}))
        self.assertEqual(agy.base({"conversationId": "sub", "rootConversationId": "root", "cwd": "/w"}),
                         {"session_id": "root", "cwd": "/w", "transcript_path": "", "agent_id": "sub"})
        self.assertNotIn("agent_id", agy.base({"conversationId": "root"}))

    def test_an_operation_without_its_step_is_denied_and_the_rules_come_with_the_next_model_call(self):
        readme = os.path.join(self.beta, "README.md")
        out = self.tool("PreToolUse", "write_file", Path=readme, Content="x")
        self.assertEqual(out["decision"], "deny")
        self.assertIn("「渡す」の作業の操作", out["reason"])
        self.assertEqual(self.tool("PreToolUse", "read_file", Path="/skills/write/SKILL.md"), {})   # the step: no decision
        self.assertEqual(self.tool("PreToolUse", "write_file", Path=readme, Content="x"), {})       # agy's approval applies
        nxt = self.send("PreInvocation", invocationNum=1, initialNumSteps=6, lastUserInput="README を直して")
        self.assertIn("「渡す」の作業の規則の指示（全文は", self.injected(nxt))
        self.assertEqual(self.send("PreInvocation", invocationNum=2, lastUserInput="README を直して"), {})   # given once

    def test_the_first_model_call_of_a_turn_is_the_prompt(self):
        first = self.send("PreInvocation", cwd=self.work, invocationNum=0, initialNumSteps=1, lastUserInput="alpha の結果を見て")
        self.assertIn("project alpha の状態", self.injected(first))
        self.assertEqual(self.send("PreInvocation", cwd=self.work, invocationNum=1, lastUserInput="alpha の結果を見て"), {})

    def transcript(self, *rows):
        """Append transcript lines (type, created_at), as agy 1.5 writes them."""
        with open(os.path.join(self.work, "transcript_full.jsonl"), "a", encoding="utf-8") as f:
            for i, (kind, at) in enumerate(rows):
                f.write(json.dumps({"type": kind, "created_at": at, "step_index": i, "content": "CHECKPOINT USER_INPUT"},
                                   separators=(",", ":")) + "\n")

    def said(self):
        path = os.path.join(self.work, "state", "hook", CONV + ".ledger.jsonl")
        with open(path, encoding="utf-8") as f:
            return [r["text"] for r in map(json.loads, f) if r.get("kind") == "user"]

    def test_a_compaction_gives_the_state_and_the_statements_again_once(self):
        self.transcript(("USER_INPUT", "2026-01-01T00:00:00Z"), ("CHECKPOINT", "2026-01-01T00:00:01Z"))
        first = self.send("PreInvocation", cwd=self.work, invocationNum=0, lastUserInput="alpha の作業を続けて")
        self.assertIn("alpha", self.injected(first))
        self.assertNotIn("alpha の作業を続けて", self.injected(first))      # an old checkpoint is not a new compaction
        self.transcript(("GENERIC", "2026-01-01T00:01:00Z"), ("PLANNER_RESPONSE", "2026-01-01T00:01:01Z"))
        self.assertEqual(self.send("PreInvocation", cwd=self.work, invocationNum=1, lastUserInput="alpha の作業を続けて"), {})
        self.transcript(("CHECKPOINT", "2026-01-01T00:02:00Z"))
        after = self.injected(self.send("PreInvocation", cwd=self.work, invocationNum=2, lastUserInput="alpha の作業を続けて"))
        self.assertIn(os.path.join("alpha", "AGENTS.md"), after)
        self.assertIn("alpha の作業を続けて", after)
        self.assertEqual(self.send("PreInvocation", cwd=self.work, invocationNum=3, lastUserInput="alpha の作業を続けて"), {})

    def test_a_turn_started_by_a_notification_is_not_a_new_prompt(self):
        self.transcript(("USER_INPUT", "2026-01-01T00:00:00Z"))
        turn = dict(cwd=self.work, invocationNum=0)
        self.send("PreInvocation", lastUserInput="続けて", **turn)
        self.transcript(("SYSTEM_MESSAGE", "2099-01-01T00:00:00Z"))
        self.send("PreInvocation", lastUserInput="続けて", **turn)
        self.assertEqual(self.said(), ["続けて"])
        self.transcript(("USER_INPUT", "2099-01-01T00:00:01Z"))           # the user says the same words again
        self.send("PreInvocation", lastUserInput="続けて", **turn)
        self.send("PreInvocation", lastUserInput="次に進んで", **turn)
        self.assertEqual(self.said(), ["続けて", "続けて", "次に進んで"])

    def test_an_input_line_written_late_is_still_the_same_prompt(self):
        turn = dict(cwd=self.work, invocationNum=0, lastUserInput="続けて")
        self.send("PreInvocation", **turn)
        self.transcript(("USER_INPUT", "2099-01-01T00:00:00Z"), ("SYSTEM_MESSAGE", "2099-01-01T00:00:01Z"))
        self.send("PreInvocation", **turn)
        self.assertEqual(self.said(), ["続けて"])
        self.transcript(("USER_INPUT", "2000-01-01T00:00:00Z"))           # whatever the clocks say
        self.send("PreInvocation", **turn)
        self.assertEqual(self.said(), ["続けて", "続けて"])

    def test_a_missing_transcript_stops_nothing(self):
        for text in ("alpha を見て", "beta を見て"):
            self.send("PreInvocation", cwd=self.work, invocationNum=0, lastUserInput=text)
        self.assertEqual(self.said(), ["alpha を見て", "beta を見て"])

    def test_session_start_subagents_and_stop(self):
        self.assertEqual(self.send("SessionStart"), {})                    # nothing in work yet: nothing to give
        st = json.load(open(hook.Hook(Memory(self.cfg, "test"), "agy").state_path({"session_id": CONV})))
        self.assertIn("work", st)
        self.assertEqual(self.send("SessionStart", conv="sub-1"), {})       # a subagent's start is not the session's
        out = self.tool("PreToolUse", "write_file", conv="sub-1", Path=os.path.join(self.beta, "README.md"))
        self.assertEqual(out["decision"], "deny")                          # a subagent's own context
        self.assertEqual(self.send("Stop", executionNum=0, terminationReason="NO_TOOL_CALL", fullyIdle=True), {})


class AgySetupTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "PATH": ""}, clear=True))
        self.hooks = self.home / ".gemini" / "config" / "hooks.json"

    def run_cli(self, *args):
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            code = main(["setup", "agy", *args])
        self.assertEqual(code, 0, stderr.getvalue())
        return stdout.getvalue()

    def test_plan_apply_and_reapply_keep_other_hooks(self):
        self.hooks.parent.mkdir(parents=True)
        self.hooks.write_text(json.dumps({"lint": {"PostToolUse": [{"matcher": "run_command", "hooks": [{"command": "x"}]}]}}),
                              encoding="utf-8")
        plan = self.run_cli()
        self.assertIn(str(self.hooks), plan)
        self.assertNotIn("research-mem", self.hooks.read_text(encoding="utf-8"))   # a dry run writes nothing
        self.run_cli("--apply")
        data = json.loads(self.hooks.read_text(encoding="utf-8"))
        self.assertIn("lint", data)
        ours = data["research-mem"]
        self.assertEqual(sorted(ours), ["PostToolUse", "PreInvocation", "PreToolUse", "SessionStart", "Stop"])
        self.assertIn("write_file", ours["PreToolUse"][0]["matcher"])
        self.assertTrue(ours["PreInvocation"][0]["command"].endswith("hook agy"))
        self.assertTrue((self.home / ".gemini" / "config" / "skills" / "research-mem" / "SKILL.md").is_file())
        data["research-mem"]["enabled"] = False                              # the user's switch is kept
        self.hooks.write_text(json.dumps(data), encoding="utf-8")
        before = self.hooks.read_bytes()
        self.run_cli("--apply")
        self.assertEqual(self.hooks.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
