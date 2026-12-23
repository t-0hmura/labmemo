"""Code decides, not the agent's word: a success needs a command that succeeded after the last change (record attempt
--check), no credential reaches a record, and a failed search case can stop a change (eval --strict)."""

import contextlib
import io
import json
import os
import shutil
import time
import unittest
from unittest import mock

from helpers import workdir
from labmemo import cli, sources, verify
from labmemo.core import Memory

SID = "0f0f0f0f-1111-2222-3333-444444444444"
TOKEN = "ghp_" + "a1B2c3D4e5" * 3


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".000Z"


class VerifyTest(unittest.TestCase):
    language = "en"

    def setUp(self):
        self.work = workdir("labmemo_v_")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.root = os.path.join(self.work, "alpha")
        put(os.path.join(self.root, "AGENTS.md"), "# alpha\n\n## Constraints\n")
        put(os.path.join(self.root, "DECISIONS.md"), "# alpha decisions\n\n## Decisions\n\n## Rejected\n")
        put(os.path.join(self.root, "LOG.md"), "# alpha log\n")
        self.file = os.path.join(self.root, "run.py")
        put(self.file, "x = 1\n")
        self.now = time.time()
        os.utime(self.file, (self.now - 60, self.now - 60))
        self.logs = os.path.join(self.work, "claude")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "cache_dir": os.path.join(self.work, "cache"), "language": self.language,
                    "sessions": {"claude": [self.logs]},
                    "sources": [{"type": "project", "name": "alpha", "root": self.root}]}
        self.path = os.path.join(self.work, "config.json")
        self.configure()
        env = mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": SID})
        env.start()
        self.addCleanup(env.stop)

    def configure(self, **more):
        put(self.path, json.dumps(dict(self.cfg, **more)))

    def session(self, *calls, name=SID + ".jsonl"):
        """A Claude Code log: (command, seconds from now, result fields, toolUseResult)."""
        rows = []
        for i, (cmd, at, result, extra) in enumerate(calls):
            rows.append({"type": "assistant", "timestamp": stamp(self.now + at), "message": {"content": [
                {"type": "tool_use", "id": "t%d" % i, "name": "Bash", "input": {"command": cmd}}]}})
            if result is not None:
                rows.append({"type": "user", "timestamp": stamp(self.now + at + 1), "toolUseResult": extra, "message": {
                    "content": [dict({"type": "tool_result", "tool_use_id": "t%d" % i, "content": "ok"}, **result)]}})
        put(os.path.join(self.logs, "projects", "-w", name), "".join(json.dumps(r) + "\n" for r in rows))

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--config", self.path] + list(args))
        return code, out.getvalue() + err.getvalue()

    def attempt(self, check="pytest -q", outcome="worked"):
        return self.run_cli("record", "attempt", "alpha", self.file, "raised the limit", outcome, "--check", check)

    def log(self):
        with open(os.path.join(self.root, "LOG.md"), encoding="utf-8") as f:
            return f.read()

    def refused(self, *args, **kw):
        before = self.log()
        code, out = self.attempt(*args, **kw)
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.log(), before)
        return out

    # --- record attempt --check
    def test_a_success_after_the_last_change_is_recorded_with_its_command(self):
        self.session(("pytest -q", -30, {}, {}))
        code, out = self.attempt()
        self.assertEqual(code, 0, out)
        title = next(l for l in self.log().splitlines() if l.startswith("## "))[14:]
        self.assertEqual(sources.attempt(title)[:2], ("worked", self.file))
        self.assertIn("pytest -q", title)
        self.assertTrue(sources.CHECKED.search(title))

    def test_the_last_part_of_an_and_chain_counts(self):
        self.session(("cd /w &&  pytest -q", -30, {}, {}))
        self.assertEqual(self.attempt()[0], 0)

    def test_a_run_before_the_last_change_does_not_count(self):
        self.session(("pytest -q", -90, {}, {}))
        self.assertIn("run.py", self.refused())

    def test_the_last_run_decides(self):
        self.session(("pytest -q", -50, {}, {}), ("pytest -q", -20, {"is_error": True}, "Error: Exit code 1"))
        self.refused()
        self.session(("pytest -q", -50, {"is_error": True}, "Error: Exit code 1"), ("pytest -q", -20, {}, {}))
        self.assertEqual(self.attempt()[0], 0)

    def test_results_that_prove_nothing(self):
        for result, extra in (({"is_error": True}, "x"), ({}, {"interrupted": True}), ({}, {"backgroundTaskId": "b1"}),
                              ({}, {"returnCodeInterpretation": "No matches found"}),
                              ({"content": "Command running in background with ID: b1"}, None), (None, None)):
            with self.subTest(result=result, extra=extra):
                self.session(("pytest -q", -30, result, extra))
                self.refused()

    def test_a_line_that_can_hide_the_failure_does_not_count(self):
        for line in ("pytest -q | tail -3", "pytest -q; true", "pytest -q || true", "pytest -q &", "echo pytest -q",
                     "false; cd /w && pytest -q"):
            with self.subTest(line=line):
                self.session((line, -30, {}, {}))
                self.refused()
        for check in ("pytest -q | tail -3", "pytest -q; true", " "):
            with self.subTest(check=check):
                self.session((check, -30, {}, {}))
                self.refused(check)

    def test_a_subagent_of_the_session_counts_and_another_session_does_not(self):
        self.session(("pytest -q", -30, {}, {}), name="other.jsonl")
        self.refused()
        self.session(("pytest -q", -30, {}, {}), name=os.path.join(SID, "subagents", "agent-1.jsonl"))
        self.assertEqual(self.attempt()[0], 0)

    def test_the_check_goes_with_a_success_on_a_file(self):
        self.session(("pytest -q", -30, {}, {}))
        self.refused(outcome="failed")
        os.remove(self.file)
        self.refused()

    def test_no_session_log(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}):
            self.refused()

    def test_precheck_tells_a_checked_success_from_a_reported_one(self):
        self.session(("pytest -q", -30, {}, {}))
        self.attempt()
        self.run_cli("record", "attempt", "alpha", self.file, "guessed", "worked")
        lines = self.run_cli("precheck", self.file)[1].splitlines()
        bare = Memory(dict(self.cfg), self.path).words.attempt_reported
        self.assertEqual([bare in l for l in lines if "guessed" in l], [True])
        self.assertEqual([bare in l for l in lines if "raised the limit" in l], [False])

    # --- credentials
    def test_a_credential_is_refused_and_not_shown(self):
        for args in (("log", "alpha", "Token", "Used %s for the push" % TOKEN),
                     ("decide", "alpha", "Use GITHUB_TOKEN=abc123def456ghi", "yes"),
                     ("incident", "alpha", "Leak", "Authorization: Bearer abc.DEF123.ghi456", "--rule", "r", "--on", "none",
                      "--affects", "none", "x")):
            with self.subTest(args=args[0]):
                before = self.log()
                code, out = self.run_cli("record", *args)
                self.assertNotEqual(code, 0)
                self.assertEqual(self.log(), before)
                for value in (TOKEN, "abc123def456ghi", "DEF123"):
                    self.assertNotIn(value, out)
        code, out = self.run_cli("note", "note", "Token", "--body", TOKEN)
        self.assertNotEqual(code, 0)
        self.assertNotIn(TOKEN, out)

    def test_words_and_placeholders_pass(self):
        for text in ("the MY_TOKEN= variable", "GITHUB_TOKEN=<your token>", "HF_TOKEN=$HF_TOKEN", "sk-learn-extra-package-name-x",
                     "commit 16a6a79b2bc483e45ee48d351dfa2"):
            self.assertEqual(verify.credential(text), "", text)

    def test_a_configured_pattern(self):
        self.configure(ledger={"redact_patterns": ["corp-[a-z]+"]})
        self.assertNotEqual(self.run_cli("record", "log", "alpha", "T", "key corp-secret")[0], 0)
        self.configure(ledger={"redact_patterns": ["("]})
        self.assertNotEqual(self.run_cli("record", "log", "alpha", "T", "plain")[0], 0)

    # --- eval --strict
    def test_strict_evaluation_stops_on_a_miss_and_on_a_false_alarm(self):
        self.run_cli("record", "decide", "alpha", "Use the zebra solver", "yes")
        cases = os.path.join(self.work, "cases.json")
        for case, code in (({"query": "zebra", "projects": ["alpha"], "expect": ["alpha:D1"]}, 0),
                           ({"query": "zebra", "projects": ["alpha"], "expect": ["alpha:D9"]}, 1),
                           ({"query": "zebra", "projects": ["alpha"], "expect": []}, 1)):
            put(cases, json.dumps([case]))
            self.assertEqual(self.run_cli("eval", cases)[0], 0)
            self.assertEqual(self.run_cli("eval", cases, "--strict")[0], code, case)


class VerifyJapaneseTest(VerifyTest):
    language = "ja"

    def setUp(self):
        super().setUp()
        put(os.path.join(self.root, "AGENTS.md"), "# alpha\n\n## 本 project 固有の制約\n")
        put(os.path.join(self.root, "DECISIONS.md"), "# alpha の決定\n\n## 決定\n\n## 却下\n")


if __name__ == "__main__":
    unittest.main()
