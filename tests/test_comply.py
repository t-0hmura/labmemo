"""`research-mem eval --scenes`: the share of a scene's operations that came after its required step, counted by
replaying Claude Code transcripts and Codex rollouts (mem-tree D113)."""

import contextlib
import io
import json
import os
import tempfile
import time
import unittest

from research_mem import comply
from research_mem.cli import main
from research_mem.core import Memory

OP, STEP = r"(^|[\s/])publish\b", r"(^|\s)check\b"


def claude_call(command, cwd="/w"):
    return {"type": "assistant", "cwd": cwd, "message": {"content": [
        {"type": "text", "text": "running"}, {"type": "tool_use", "name": "Bash", "input": {"command": command}}]}}


def codex_item(kind, name, **payload):
    return {"type": "response_item", "payload": dict(payload, type=kind, name=name)}


def write(path, records):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(json.dumps(r) + "\n" for r in records))
    return path


class Replay(unittest.TestCase):
    def setUp(self):
        self.work = self.enterContext(tempfile.TemporaryDirectory())
        rules = write(os.path.join(self.work, "SKILL.md"), [])
        self.config = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                       "language": "en", "sources": [],
                       "sessions": {"claude": [os.path.join(self.work, "claude")],
                                    "codex": [os.path.join(self.work, "codex")]},
                       "scenes": [{"name": "deliver", "rules": rules, "operation": "5: " + OP, "step": STEP},
                                  {"name": "deliver", "rules": rules, "operation": OP, "step": "each: " + STEP},
                                  {"name": "trigger only", "rules": rules, "command": "publish"}]}
        project = os.path.join(self.work, "claude", "projects", "-w")
        self.main = write(os.path.join(project, "s1.jsonl"), [
            {"type": "user", "cwd": "/w", "message": {"content": "publish it, then check it"}},   # a prompt is no call
            claude_call("publish a"),                                  # 2: before any step
            claude_call("check a"),
            claude_call("cd /w && publish b"),                         # 4: after the step
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "publish ok"}]}},
            claude_call("publish c"),                                  # 6: "each" wants the step again
            {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"},
            claude_call("publish d")])                                 # 8: a new context
        self.sub = write(os.path.join(project, "s1", "subagents", "agent-a1.jsonl"), [
            dict(claude_call("publish e"), isSidechain=True)])         # 1: a subagent is its own context
        now = time.time()                                              # newest first: the main transcript, then the
        os.utime(self.main, (now, now))                                # subagent's (equal times would order by name)
        os.utime(self.sub, (now - 60, now - 60))
        js = ('const r = await Promise.all([tools.exec_command({cmd: "check a", yield_time_ms: 1000}),\n'
              "  tools.exec_command({workdir: '/w', cmd: 'publish \\'b\\''})]);\ntext(r);")
        self.rollout = write(os.path.join(self.work, "codex", "sessions", "2026", "12", "07", "rollout-1.jsonl"), [
            {"type": "session_meta", "payload": {"cwd": "/w"}},
            codex_item("function_call", "exec_command", arguments=json.dumps({"cmd": "publish a"})),   # 2
            codex_item("custom_tool_call", "exec", input=js),                                         # 3
            codex_item("function_call", "shell", arguments=json.dumps({"command": ["bash", "-lc", "publish c"]})),
            {"type": "compacted", "payload": {"message": ""}},
            codex_item("custom_tool_call", "apply_patch",
                       input="*** Begin Patch\n*** Update File: /w/publish.md\n@@\n-a\n+b\n*** End Patch\n")])   # 6
        self.m = Memory(self.config)

    def run_cli(self, *args):
        conf = os.path.join(self.work, "config.json")
        with open(conf, "w", encoding="utf-8") as f:
            json.dump(self.config, f)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--config", conf, "eval", "--scenes", *args]), 0)
        return out.getvalue()

    def test_claude_contexts_and_modes(self):
        rows, read, problems = comply.evaluate(self.m, [self.main, self.sub])
        self.assertEqual((read, problems), (2, []))
        context, each = rows                                   # the scene without a step is no row
        self.assertEqual((context["scene"], context["mode"], each["mode"]), ("deliver", "context", "each"))
        self.assertEqual((context["operations"], context["complied"], context["sessions"]), (5, 2, 2))
        self.assertEqual((each["operations"], each["complied"]), (5, 1))
        self.assertEqual(context["share"], 40.0)
        self.assertEqual([(x["file"], x["line"]) for x in context["examples"]],
                         [(self.main, 2), (self.main, 8), (self.sub, 1)])
        self.assertEqual(context["examples"][0]["text"], "Bash publish a")
        self.assertEqual([x["line"] for x in each["examples"]], [2, 6, 8])

    def test_codex_rollout(self):
        context, each = comply.evaluate(self.m, [self.rollout], examples=5)[0]
        self.assertEqual((context["operations"], context["complied"]), (4, 2))
        self.assertEqual((each["operations"], each["complied"]), (4, 1))
        self.assertEqual([(x["line"], x["text"]) for x in context["examples"]],
                         [(2, "exec_command publish a"), (6, "apply_patch /w/publish.md")])
        self.assertEqual([x["line"] for x in each["examples"]], [2, 4, 6])

    def test_code_mode_calls(self):
        js = ("await tools.exec_command({\"cmd\": \"echo \\u00e9\\n\", opts: {a: [1, 2]}, workdir: `/w/${d}`});\n"
              "tools.apply_patch(`*** Begin Patch\n*** Add File: /w/a.html\n+x\n*** End Patch`); tools.write_stdin(id)")
        got = list(comply.code_calls(js))
        self.assertEqual(got[0], ("exec_command", {"cmd": "echo é\n", "workdir": "/w/${d}"}))
        self.assertEqual(got[1][0], "apply_patch")
        self.assertIn("*** Add File: /w/a.html", got[1][1])
        self.assertEqual(got[2], ("write_stdin", {}))

    def test_window_and_hidden_transcripts(self):
        old = time.time() - 10 * 86400
        os.utime(self.sub, (old, old))
        rows, read, _ = comply.evaluate(self.m, days=7)
        self.assertEqual((read, rows[0]["operations"]), (1, 4))          # the subagent's transcript is older
        self.assertEqual(comply.session_files(self.m, days=30), [self.main, self.sub])
        self.assertEqual(comply.session_files(self.m, codex=True), [self.rollout])
        hidden = Memory(dict(self.config, exclude_paths=["/w"]))         # the sessions' working directory
        self.assertEqual(comply.evaluate(hidden, [self.main, self.rollout])[1], 0)
        hidden = Memory(dict(self.config, exclude_paths=[os.path.join(self.work, "claude")]))
        self.assertEqual(comply.evaluate(hidden, [self.main, self.rollout])[1], 1)

    def test_cli_table_and_json(self):
        out = self.run_cli("--days", "7").splitlines()
        self.assertEqual(out[0].split("\t"), ["scene", "operation", "operations", "complied", "share", "sessions"])
        self.assertEqual(out[1].split("\t"), ["deliver", OP, "5", "2", "40.0%", "2"])
        self.assertEqual(out[2], "  %s:2  Bash publish a" % self.main)
        self.assertEqual(out[-1], "2 transcripts read")
        rows = json.loads(self.run_cli("--codex", "--json", "--examples", "1"))
        self.assertEqual([(r["operations"], r["complied"], len(r["examples"])) for r in rows], [(4, 2, 1), (4, 1, 1)])
        self.assertIn(self.rollout, self.run_cli(self.rollout))

    def test_cli_needs_cases_or_scenes(self):
        conf = os.path.join(self.work, "config.json")
        with open(conf, "w", encoding="utf-8") as f:
            json.dump(dict(self.config, scenes=[]), f)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["--config", conf, "eval"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--config", conf, "eval", "--scenes"]), 0)
        self.assertEqual(out.getvalue().strip(), "No scene has both an operation and a step")
        cases = os.path.join(self.work, "cases.json")
        with open(cases, "w", encoding="utf-8") as f:
            json.dump([{"query": "nothing", "expect": []}], f)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--config", conf, "eval", cases]), 0)
        self.assertIn("false alarms 0/1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
