"""The hook records that it ran, and `research-mem check` reports a failure or a long silence."""

import argparse
import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import harness_copy
from research_mem import checks, cli, hook
from research_mem.core import Memory


class HookHealthTest(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_w_")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "index_dir": os.path.join(self.work, "index"), "language": "en",
                    "sources": [{"type": "harness", "home": self.root}]}
        self.cfg_path = os.path.join(self.work, "config.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def memory(self):
        return Memory(self.cfg, "test")

    def run_hook(self, payload):
        out = io.BytesIO()
        self.assertEqual(hook.main("claude", self.cfg_path, io.BytesIO(json.dumps(payload).encode()), out), 0)
        return out.getvalue().decode()

    def record(self):
        return hook.health(self.memory())

    def write_record(self, **fields):
        path = hook.health_path(self.memory())
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(fields, f)

    def check(self):
        p = argparse.ArgumentParser()
        p.add_argument("--json", action="store_true")
        p.add_argument("--records", action="store_true")
        with redirect_stdout(io.StringIO()) as buf:
            code = cli.cmd_check(self.memory(), p.parse_args([]))
        return code, buf.getvalue()

    def test_a_call_that_worked_is_recorded(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": self.work,
                       "prompt": "alpha の続き"})
        got = self.record()
        self.assertTrue(got.get("ok_at"), got)
        self.assertEqual("UserPromptSubmit", got.get("ok_event"))
        self.assertEqual("claude", got.get("tool"))
        self.assertNotIn("error", got)

    def test_a_success_is_recorded_at_most_once_a_minute(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": self.work, "prompt": "x"})
        first = self.record()["ok_at"]
        self.write_record(ok_at=first, ok_event="UserPromptSubmit", tool="claude")   # fresh file, same minute
        self.run_hook({"hook_event_name": "SessionStart", "session_id": "s2", "cwd": self.work, "source": "startup"})
        self.assertEqual("UserPromptSubmit", self.record()["ok_event"])

    def test_an_internal_error_is_recorded_and_check_reports_it(self):
        with mock.patch.object(hook.Hook, "run", side_effect=RuntimeError("no index")):
            self.run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": self.work, "prompt": "x"})
        got = self.record()
        self.assertIn("no index", got.get("error", ""))
        self.assertEqual("UserPromptSubmit", got.get("error_event"))
        self.assertEqual(1, got.get("errors"))
        code, text = self.check()
        self.assertEqual(1, code)
        self.assertIn("no index", text)

    def test_check_reports_a_hook_that_has_been_silent(self):
        old = (datetime.datetime.now().astimezone() - datetime.timedelta(days=20)).isoformat(timespec="seconds")
        self.write_record(ok_at=old, ok_event="UserPromptSubmit", tool="claude")
        code, text = self.check()
        self.assertEqual(1, code)
        self.assertIn("20 days ago", text)

    def test_check_shows_the_last_call_and_keeps_its_exit_code(self):
        self.write_record(ok_at=datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                          ok_event="PreToolUse", tool="claude")
        _, text = self.check()                       # the fixture has a problem of its own, so only the hook matters
        self.assertIn("hook: last ran", text)
        self.assertIn("PreToolUse", text)
        self.assertEqual([], checks.hook_state(self.memory()))

    def test_check_says_so_when_no_hook_has_run(self):
        _, text = self.check()
        self.assertEqual([], checks.hook_state(self.memory()))   # not a problem: the client writes it on the next run
        self.assertIn("no record yet", text)


if __name__ == "__main__":
    unittest.main()
