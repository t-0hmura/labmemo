"""The record tool writing into a project's own files (through writer.Writer), and into the store for the rest."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from helpers import harness_copy
from research_mem import sources
from research_mem.cli import main
from research_mem.core import Memory, MemoryError_


class StoreOnlyRecords(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = root / "sample"
        self.project.mkdir()
        self.config = root / "config.json"
        self.config.write_text(json.dumps({
            "store": "store", "state_dir": "state", "index_dir": "state", "keywords": "store/keywords.tsv",
            "write_project_files": False, "record": {"archive": True},
            "sources": [{"type": "project", "name": "sample", "root": "sample"}]
        }), encoding="utf-8")
        for name, data in (("AGENTS.md", "## To-do\n1. Keep me.\n"),
                           ("DECISIONS.md", "## Decisions\nD1 2026-01-01 · Keep · \"yes\"\n"),
                           ("LOG.md", "# Log\n")):
            (self.project / name).write_text(data, encoding="utf-8")
        self.original = self.snapshot()

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.project.rglob("*") if p.is_file()}

    def tearDown(self):
        self.assertEqual(self.snapshot(), self.original)

    def run_cli(self, *args, status=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = main(["--config", str(self.config), *args])
        self.assertEqual(code, status, err.getvalue())
        return err.getvalue() if status else out.getvalue()

    def test_decisions_keep_attribution_and_are_retrievable(self):
        message = self.run_cli("record", "decide", "sample", "Keep originals", "Keep every copy",
                               "--title", "Retention", "--keywords", "backup, copies")
        self.run_cli("record", "decide", "sample", "Use a local cache", "--by", "agent")
        m = Memory(config_path=str(self.config))
        m.refresh()
        records = {r["by"]: r for r in m.records.values() if r.get("store")}
        self.assertEqual(set(records), {"agent", "user"})
        self.assertIn("Use a local cache", records["agent"]["text"])
        user = records["user"]
        self.assertEqual((user["title"], user["kind"]), ("Retention", "decision"))
        self.assertIn(user["id"], message)
        self.assertIn(user["source"]["path"], message)
        self.assertIn("Keep every copy", self.run_cli("read", user["id"]))
        self.assertIn(user["id"], self.run_cli("search", "originals"))
        self.assertIn(user["id"], (self.config.parent / "store/keywords.tsv").read_text(encoding="utf-8"))

    def test_incidents_keep_rule_targets_errors_and_impact(self):
        target = str(self.project / "data.txt")
        self.run_cli("record", "incident", "sample", "Mismatch", "Problem: wrong input",
                     "--rule", "Verify the file", "--on", target, "--error", "bad input format",
                     "--affects", "search: two hits")
        self.run_cli("record", "incident", "--minor", "sample", "Typo")
        m = Memory(config_path=str(self.config))
        m.refresh()
        records = [r for r in m.records.values() if r.get("store") and r["kind"] == "incident"]
        self.assertEqual(len(records), 2)
        self.assertTrue(any("Typo" in r["title"] for r in records))
        body = next(r["text"] for r in records if "Mismatch" in r["title"])
        self.assertIn("wrong input", body)
        self.assertIn("search: two hits", body)
        self.assertEqual(sources.incident_rule(body),
                         ("Verify the file", [os.path.realpath(target)], [sources.signature("bad input format")]))

    def test_structured_records_keep_the_quote_and_rule_in_the_store(self):
        m = Memory(config_path=str(self.config))
        decision = m.record_from({"project": "sample", "kind": "decision", "title": "Cache", "words": "Use it"})
        self.assertIn("Use it", m.records[decision["id"]]["text"])
        incident = m.record("sample", "incident", "Slip", "Problem: bad data", affects="none: isolated",
                            rule="Verify input", on=["none"])
        self.assertIn("Verify input", m.records[incident["id"]]["text"])
        with self.assertRaises(MemoryError_):
            m.record("sample", "decision", "Change", "text", words="Yes", key="retry")

    def test_file_edits_are_refused_without_a_partial_record(self):
        for args in (("reject", "sample", "proposal", "reason"), ("retract", "sample", "D1", "why"),
                     ("done", "sample", "1"), ("log", "sample", "title", "body"), ("archive", "sample"),
                     ("rule", "sample", "id", "--rule", "rule", "--on", "none"), ("index", "sample"),
                     ("attempt", "sample", "file", "retry", "failed"),
                     *(("decide", "sample", "change", "yes", opt, "D1")
                       for opt in ("--topic", "--replaces", "--corrects"))):
            with self.subTest(args=args):
                self.assertIn("write_project_files", self.run_cli("record", *args, status=2))
        self.assertFalse(list((self.config.parent / "store").rglob("*.md")))

    def test_store_failure_never_falls_back_to_project_files(self):
        (self.config.parent / "store").write_text("existing data", encoding="utf-8")
        self.run_cli("record", "decide", "sample", "Keep every copy", "yes", status=2)
        self.assertEqual((self.config.parent / "store").read_text(encoding="utf-8"), "existing data")

    def test_index_preview_and_note_are_still_available(self):
        self.run_cli("record", "index", "sample", "--dry-run", "--move-replaced")
        result = json.loads(self.run_cli("note", "note", "Example", "--project", "sample", "--body", "details"))
        self.assertIn("details", self.run_cli("read", result["id"]))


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
