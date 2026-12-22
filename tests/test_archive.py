"""ARCHIVE.md: the track's state and to-do items keep their first sentence, the full text moves there verbatim."""

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from research_mem import checks, writer
from research_mem.cli import main
from research_mem.core import Memory
from research_mem.words import EN, JA

LONG = ("- 2026-12-01：Moved the shop to the new host (see D4. The old host stays up). The cron jobs moved on the 2nd.\n"
        "  The mail relay is still on the old host.\n")
TODO = ("1. Ask who pays for the domain. It runs out in March; the invoice went to the old address.\n"
        "   - the registrar's page lists two contacts\n")
TRACK = ("# shop\n\n## State\n- 2026-12-02: The cart is small.\n" + LONG +
         "\nA paragraph that is not an item. It stays.\n\n## To-do\n" + TODO + "2. Ship on Fridays.\n\n## Constraints\nNone.\n")
TRACK_JA = ("# 店\n\n## 現状\n- 2026-12-01：新しい host に移した（D4。古い host は残す）。cron は 2 日に移した。\n"
            "\n## 今後の作業\n1. ［判断］ 公開の可否（D12・D26）。残り：(a) 文書の校正。\n")


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.home / "config.json"
        self.repo = self.home / "work" / "shop"
        self.repo.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "XDG_STATE_HOME": str(self.home / "state")},
                                     clear=True))
        self.setup(TRACK)

    def setup(self, track, language="en", record=None):
        (self.repo / "AGENTS.md").write_text(track, encoding="utf-8")
        cfg = {"store": str(self.home / "store"), "language": language, "record": record or {},
               "sources": [{"type": "project", "name": "shop", "root": str(self.repo)}]}
        self.config.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = main(["--config", str(self.config), *args])
        return code, out.getvalue(), err.getvalue()

    def text(self, name):
        return (self.repo / name).read_text(encoding="utf-8")

    def test_no_write_cuts_an_item(self):
        """Neither the old setting, the old command, a record nor nightly leaves a part of an item in the track."""
        task = "42. Review D5. " + "word " * 1800 + "and decide.\n"
        oldest = "- 2025-01-01: Moved the shop. It took a day.\n"
        rest = ("## State\n" + "".join("- 2026-01-0%d: Work. More of it.\n" % i for i in range(1, 4)) + "## To-do\n" + task +
                "## Constraints\nS1 Keep.\n")
        self.setup(rest.replace("## State\n", "## State\n" + oldest), record={"archive": True})
        (self.repo / "LOG.md").write_text("# shop — Log\n", encoding="utf-8")
        self.assertEqual(self.cli("record", "archive", "shop")[0], 0)
        self.assertIn(oldest, self.text("AGENTS.md"))
        code, out, err = self.cli("record", "log", "shop", "A note", "one line")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.text("AGENTS.md"), rest)                                # the oldest state line moved whole
        self.assertIn(oldest, self.text("LOG.md"))
        self.assertIn("8 KB", out)                                                   # and the size is reported
        self.assertIn("To-do", out)
        self.assertEqual(self.cli("nightly", "--no-catalog", "--no-rotate", "--apply")[0], 0)
        self.assertEqual(self.text("AGENTS.md"), rest)
        self.assertFalse((self.repo / "ARCHIVE.md").exists())

    def test_the_originals_an_older_version_moved_are_still_read(self):
        (self.repo / "AGENTS.md").write_text("# shop\n\n## State\n%s\n- 2026-12-01: Moved the shop. [A1]\n\n## To-do\n"
                                             % EN.archive_note, encoding="utf-8")
        (self.repo / "ARCHIVE.md").write_text("# shop\n\n## A1 2026-12-02 State\n- 2026-12-01: Moved the shop. The mail relay is "
                                              "still on the old host ([source](missing.md)).\n", encoding="utf-8")
        m = Memory(config_path=str(self.config))
        self.assertIn("mail relay", json.dumps(m.read(["shop:A1"]), ensure_ascii=False))
        self.assertIn("shop:A1", json.dumps(m.search("mail relay", projects=["shop"]), ensure_ascii=False))
        self.assertTrue(any(r["id"] == "shop:A1" and "missing.md" in r["reasons"][0] for r in checks.reconcile(m, "shop")))
        code, out, err = self.cli("recall", "shop")
        self.assertEqual(code, 0, err)
        self.assertIn("[A1]", out)
        self.assertNotIn(EN.archive_note, out)

    def test_cli_read_includes_the_end_of_long_records(self):
        body = "あ" * 13000 + "END"
        (self.repo / "ARCHIVE.md").write_text("## A1 2026-01-01 State\n" + body + "\n", encoding="utf-8")
        for args in ((), ("--json",)):
            with self.subTest(args=args):
                code, out, err = self.cli("read", "shop:A1", *args)
                self.assertEqual(code, 0, err)
                self.assertTrue(body in out)

    def test_excluded_archive_does_not_swallow_the_size_warning(self):
        self.setup("## Purpose\n" + "x" * 9000 + "\n## Constraints\nS1 Keep.\n")
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        cfg["exclude_paths"] = [str(self.repo / "ARCHIVE.md")]
        w = writer.Writer(Memory(cfg))
        before = self.text("AGENTS.md")
        message, = w.prune_tracks()["messages"]
        self.assertIn("%d bytes over the limit" % (len(before.encode()) - writer.TRACK_BYTES), message)
        self.assertIn("Purpose", message)
        self.assertEqual(before, self.text("AGENTS.md"))
        self.assertFalse((self.repo / "ARCHIVE.md").exists())

if __name__ == "__main__":
    unittest.main()
