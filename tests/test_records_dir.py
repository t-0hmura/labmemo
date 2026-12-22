"""records_dir: a project's DECISIONS.md, LOG.md, log/ and ARCHIVE.md live in <records_dir>/<name>; AGENTS.md stays."""

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from research_mem import checks
from research_mem.cli import main
from research_mem.core import Memory

TRACK = ("# shop\n\n## State\n- 2026-12-01: Moved to the new host. The mail relay is still on the old one.\n\n"
         "## To-do\n1. Ask who pays for the domain.\n\n## Constraints\nS1 Never ship on a Monday.\n")


class RecordsDirTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.home / "cfg" / "config.json"
        self.repo = self.home / "work" / "shop"
        self.repo.mkdir(parents=True)
        self.records = self.home / "notes" / "shop"
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "XDG_STATE_HOME": str(self.home / "state")},
                                     clear=True))
        self.config.parent.mkdir()
        self.config.write_text(json.dumps({"store": str(self.home / "store"), "records_dir": "~/notes", "sources": []}),
                               encoding="utf-8")
        (self.repo / "AGENTS.md").write_text(TRACK, encoding="utf-8")

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = main(["--config", str(self.config), *args])
        return code, out.getvalue(), err.getvalue()

    def files(self, d):
        return sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file() and p.name != ".record.lock")

    def test_the_records_of_a_project_are_written_and_read_there(self):
        code, out, err = self.cli("add", str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertIn("wrote %s" % (self.records / "DECISIONS.md"), out)
        self.assertEqual(self.files(self.records), ["DECISIONS.md", "LOG.md"])
        for args in (("record", "decide", "shop", "Ship on Fridays", "fine by me"),
                     ("record", "decide", "shop", "replaces D1: Ship on Thursdays", "changed my mind", "--replaces", "D1"),
                     ("record", "reject", "shop", "Ship daily", "too much work"),
                     ("record", "log", "shop", "Moved the host", "one line"),
                     ("record", "done", "shop", "1"),
                     ("record", "archive", "shop")):
            code, out, err = self.cli(*args)
            self.assertEqual(code, 0, (args, err))
        self.assertEqual(self.files(self.repo), ["AGENTS.md"])                   # the project dir keeps its track only
        self.assertEqual(self.files(self.records), ["DECISIONS.md", "LOG.md", "log/decisions_replaced.md"])
        self.assertIn("D2 ", (self.records / "DECISIONS.md").read_text(encoding="utf-8"))
        self.assertIn("D1 ", (self.records / "log" / "decisions_replaced.md").read_text(encoding="utf-8"))
        log = (self.records / "LOG.md").read_text(encoding="utf-8")
        self.assertIn("Moved the host", log)
        self.assertIn("1. Ask who pays for the domain.", log)
        self.assertIn("mail relay", (self.repo / "AGENTS.md").read_text(encoding="utf-8"))     # no item is cut

        (self.records / "ARCHIVE.md").write_text("# shop\n\n## A1 2026-12-02 State\n- The mail relay stays.\n", encoding="utf-8")   # by an older version
        m = Memory(config_path=str(self.config))
        m.refresh()
        self.assertEqual(m.projects["shop"]["records"], str(self.records))
        got = json.dumps(m.search("which day do we ship", projects=["shop"]), ensure_ascii=False)
        self.assertIn("Ship on Thursdays", got)
        self.assertIn("Never ship on a Monday", got)
        self.assertIn(str(self.records / "DECISIONS.md"), got)
        self.assertIn("mail relay", json.dumps(m.read(["shop:A1"]), ensure_ascii=False))
        self.assertEqual(m.project_of_path(str(self.records / "LOG.md")), "shop")
        self.assertEqual(m.project_of_path(str(self.repo / "src" / "cart.py")), "shop")
        self.assertEqual(checks.project_layout(m), [])

        code, out, err = self.cli("recall", "shop", "--task", "which day do we ship")
        self.assertEqual(code, 0, err)
        self.assertIn("Never ship on a Monday", out)
        self.assertIn(str(self.records / "DECISIONS.md"), out)                   # where to read the decisions
        self.assertNotIn(str(self.repo / "DECISIONS.md"), out)

    def test_without_the_setting_the_records_stay_in_the_project(self):
        self.config.write_text(json.dumps({"store": str(self.home / "store"), "sources": []}), encoding="utf-8")
        self.assertEqual(self.cli("add", str(self.repo))[0], 0)
        self.assertEqual(self.cli("record", "decide", "shop", "Ship on Fridays", "fine by me")[0], 0)
        self.assertEqual(self.files(self.repo), ["AGENTS.md", "DECISIONS.md", "LOG.md"])
        self.assertFalse(self.records.exists())
        m = Memory(config_path=str(self.config))
        m.refresh()
        self.assertEqual(m.projects["shop"]["records"], str(self.repo))

    def test_check_names_a_missing_file_in_the_records_dir(self):
        self.assertEqual(self.cli("add", str(self.repo))[0], 0)
        (self.records / "LOG.md").unlink()
        m = Memory(config_path=str(self.config))
        m.refresh()
        self.assertEqual(checks.project_layout(m), [m.words.project_file_missing % (self.records / "LOG.md")])


if __name__ == "__main__":
    unittest.main()
