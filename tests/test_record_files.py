"""The record tool writing into a project's own files (through writer.Writer), and into the store for the rest."""

import json
import os
import shutil
import tempfile
import unittest

from helpers import harness_copy
from research_mem.core import Memory, MemoryError_


class RecordFiles(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_w_")
        self.alpha = os.path.join(self.root, "projects", "alpha")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [{"type": "harness", "home": self.root}]}
        self.m = Memory(self.cfg, "test")
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def text(self, *parts):
        with open(os.path.join(self.alpha, *parts), encoding="utf-8") as f:
            return f.read()

    def call(self, args):
        try:
            return {"structuredContent": self.m.record_from(args)}
        except MemoryError_ as e:
            return {"isError": True, "content": [{"type": "text", "text": str(e)}]}

    def test_decision_goes_to_decisions_md(self):
        out = self.call({"project": "alpha", "kind": "decision", "title": "角度拘束を入れる", "words": "入れて",
                         "topic": "計算"})
        self.assertFalse(out.get("isError"), out)
        res = out["structuredContent"]
        self.assertEqual(res["id"], "alpha:D5")
        self.assertIn("D5 ", self.text("DECISIONS.md"))
        self.assertIn("角度拘束を入れる · 「入れて」", self.text("DECISIONS.md"))
        self.assertIn("alpha:D5", self.m.records)                      # refreshed after writing

    def test_log_and_incident(self):
        self.call({"project": "alpha", "kind": "log", "title": "試験を流した", "body": "- 3 件が通った\n- 1 件を直した"})
        out = self.call({"project": "alpha", "kind": "incident", "title": "取り違え", "body": "問題：x\n対処：y",
                         "affects": "none: 他に使っていない", "rule": "取り違えない", "on": ["none"]})["structuredContent"]
        log = self.text("LOG.md")
        self.assertIn("試験を流した", log)
        self.assertIn("- 3 件が通った", log)
        self.assertIn("incident：取り違え", log)
        self.assertIn("影響先 なし（他に使っていない）", log)
        self.assertTrue(out["id"].startswith("alpha:log:"))

    def test_rejection_and_done(self):
        self.call({"project": "alpha", "kind": "rejection", "title": "GPU を増やす", "body": "費用が高い"})
        self.assertIn("GPU を増やす", self.text("DECISIONS.md"))
        out = self.call({"project": "alpha", "kind": "done", "number": 1})["structuredContent"]
        self.assertNotIn("Compare the barrier with the mutant.", self.text("AGENTS.md").split("## 今後の作業")[1].split("##")[0])
        self.assertIn("Compare the barrier with the mutant.", self.text("LOG.md"))
        self.assertTrue(out["created"])

    def test_refusals_are_tool_errors(self):
        out = self.call({"project": "alpha", "kind": "decision", "title": "words が無い"})
        self.assertTrue(out["isError"])
        out = self.call({"kind": "log", "title": "project が無い", "body": "x"})
        self.assertTrue(out["isError"])
        self.assertIn("project の指定が必要", json.dumps(out, ensure_ascii=False))

    def test_store_kinds_stay_in_the_store(self):
        res = self.call({"project": "alpha", "kind": "knowhow", "title": "tip", "body": "use a cache"})["structuredContent"]
        self.assertTrue(res["id"].startswith("alpha:k-"))
        self.assertTrue(res["path"].startswith(os.path.join(self.work, "store")))

    def test_hidden_project_files_are_refused(self):
        m = Memory(dict(self.cfg, exclude_paths=[os.path.join(self.alpha, "DECISIONS.md")]), "test")
        with self.assertRaises(MemoryError_):
            m.record("alpha", "decision", "x", "", words="y", topic="計算")


if __name__ == "__main__":
    unittest.main()
