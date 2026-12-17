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

    def test_items_keep_their_first_sentence_and_the_archive_has_the_full_text(self):
        code, out, err = self.cli("record", "archive", "shop")
        self.assertEqual(code, 0, err)
        self.assertIn("A1, A2", out)
        track, archive = self.text("AGENTS.md"), self.text("ARCHIVE.md")
        self.assertIn("- 2026-12-01：Moved the shop to the new host (see D4. The old host stays up). [A1]\n", track)
        self.assertIn("1. Ask who pays for the domain. [A2]\n", track)
        self.assertNotIn("mail relay", track)
        self.assertNotIn("two contacts", track)
        for kept in ("- 2026-12-02: The cart is small.\n", "2. Ship on Fridays.\n", "A paragraph that is not an item. It stays.\n",
                     "## Constraints\nNone.\n"):
            self.assertIn(kept, track)
        self.assertEqual(track.count(EN.archive_note), 1)
        self.assertLess(track.index("## State"), track.index(EN.archive_note))
        self.assertLess(track.index(EN.archive_note), track.index("- 2026-12-02"))
        self.assertTrue(archive.startswith("# shop — Archive"))
        today = writer.Writer(Memory(config_path=str(self.config))).today()
        self.assertIn("\n## A1 %s State\n%s" % (today, LONG), archive)                # the lines as they were
        self.assertIn("\n## A2 %s To-do\n%s" % (today, TODO), archive)

    def test_a_second_run_changes_nothing(self):
        self.cli("record", "archive", "shop")
        before = (self.text("AGENTS.md"), self.text("ARCHIVE.md"))
        code, out, _ = self.cli("record", "archive", "shop")
        self.assertEqual(code, 0)
        self.assertIn("one sentence already", out)
        self.assertEqual((self.text("AGENTS.md"), self.text("ARCHIVE.md")), before)

    def test_numbers_go_on_and_a_line_that_grew_moves_again(self):
        self.cli("record", "archive", "shop")
        track = self.text("AGENTS.md").replace("- 2026-12-02: The cart is small.\n",
                                              "- 2026-12-02: The cart is small. It holds nine items since the 3rd.\n")
        track = track.replace("1. Ask who pays for the domain. [A2]\n", "1. Ask who pays for the domain. [A2] Mei pays.\n")
        (self.repo / "AGENTS.md").write_text(track, encoding="utf-8")
        code, out, err = self.cli("record", "archive", "shop")
        self.assertEqual(code, 0, err)
        self.assertIn("A3, A4", out)
        track, archive = self.text("AGENTS.md"), self.text("ARCHIVE.md")
        self.assertIn("- 2026-12-02: The cart is small. [A3]\n", track)
        self.assertIn("1. Ask who pays for the domain. [A4]\n", track)
        self.assertIn("State\n- 2026-12-02: The cart is small. It holds nine items since the 3rd.\n", archive)
        self.assertIn("To-do\n1. Ask who pays for the domain. [A2] Mei pays.\n", archive)      # A2 is still found from A4
        self.assertEqual(archive.count("\n## A"), 4)

    def test_every_record_does_it_when_the_config_says_so(self):
        (self.repo / "LOG.md").write_text("# shop — Log\n", encoding="utf-8")
        code, _, err = self.cli("record", "log", "shop", "A note", "one line")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.text("AGENTS.md"), TRACK)                               # off unless asked for
        self.assertFalse((self.repo / "ARCHIVE.md").exists())
        self.setup(TRACK, record={"archive": True})
        code, out, err = self.cli("record", "log", "shop", "Another note", "one line")
        self.assertEqual(code, 0, err)
        self.assertIn("ARCHIVE.md", out)
        self.assertIn("1. Ask who pays for the domain. [A2]\n", self.text("AGENTS.md"))
        self.assertIn("Another note", self.text("LOG.md"))

    def test_cli_read_includes_the_end_of_long_records(self):
        body = "あ" * 13000 + "END"
        (self.repo / "ARCHIVE.md").write_text("## A1 2026-01-01 State\n" + body + "\n", encoding="utf-8")
        for args in ((), ("--json",)):
            with self.subTest(args=args):
                code, out, err = self.cli("read", "shop:A1", *args)
                self.assertEqual(code, 0, err)
                self.assertTrue(body in out)

    def test_oversize_track_uses_the_same_plan_for_nightly_preview_and_apply(self):
        purpose = "Publish the atlas. " + "explanation " * 800 + "\n"
        task = "17. Check D15 and S2.\n   " + "steps " * 1600 + "\n"
        ref = "- Read the appendix. " + "details " * 1200 + "\n"
        rules = "## Constraints\nS2 Always keep the raw input. Keep the quote too.\n"
        oldest = "- 2025-01-01: Moved the shop.\n"
        self.setup("## Purpose\n" + purpose + "## State\n" + oldest +
                   "".join("- 2026-01-0%d: Work.\n" % i for i in range(1, 4)) +
                   "## To-do\n" + task + rules + "## References\n" + ref)
        before = self.text("AGENTS.md")
        args = ("nightly", "--no-catalog", "--no-rotate")
        rc, out, err = self.cli(*args)
        self.assertEqual(rc, 0, err)
        self.assertIn("items to shorten 3", out)
        self.assertNotIn("8 KB", out)
        self.assertEqual(before, self.text("AGENTS.md"))
        for name in ("ARCHIVE.md", "LOG.md"):
            self.assertFalse((self.repo / name).exists())
        rc, out, err = self.cli(*args, "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("items shortened 3", out)
        after = self.text("AGENTS.md")
        self.assertLessEqual(len(after.encode()), writer.TRACK_BYTES)
        self.assertIn(oldest, self.text("LOG.md"))
        self.assertNotIn(oldest, after)
        self.assertIn(rules, after)
        for item, prefix in ((purpose, "Publish the atlas."), (task, "17. Check D15 and S2."), (ref, "- Read the appendix.")):
            mark = next(line.split()[-1] for line in after.splitlines() if line.startswith(prefix))
            self.assertRegex(mark, r"^\[A\d+\]$")
            rc, out, err = self.cli("read", "shop:" + mark[1:-1])
            self.assertEqual(rc, 0, err)
            self.assertIn(item.rstrip(), out)

    def test_record_compacts_long_single_sentences_without_opt_in(self):
        task = "42. Review D5 " + "word " * 1800 + "and decide.\n"
        self.setup("## State\n## To-do\n" + task + "## Constraints\nS1 Keep.\n")
        (self.repo / "LOG.md").write_text("# shop — Log\n", encoding="utf-8")
        rc, out, err = self.cli("record", "log", "shop", "A note", "one line")
        self.assertEqual(rc, 0, err)
        self.assertIn("items shortened 1", out)
        self.assertIn("42. Review D5 ", self.text("AGENTS.md"))
        self.assertIn("… [A1]", self.text("AGENTS.md"))
        self.assertIn(task, self.text("ARCHIVE.md"))
        self.assertLessEqual(len(self.text("AGENTS.md").encode()), writer.TRACK_BYTES)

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

    def test_reconcile_still_checks_paths_in_shortened_paragraphs(self):
        self.setup("## Purpose\nPublish the atlas. " + "data " * 2000 + "[source](missing.md)\n")
        m = Memory(config_path=str(self.config))
        writer.Writer(m).prune_tracks()
        self.assertNotIn("missing.md", self.text("AGENTS.md"))
        row, = checks.reconcile(m, "shop")
        self.assertEqual(row["id"], "shop:A1")
        self.assertIn("missing.md", row["reasons"][0])

    def test_the_full_text_is_read_and_found_by_its_number(self):
        self.cli("record", "archive", "shop")
        m = Memory(config_path=str(self.config))
        got = m.read(["shop:A1"])
        self.assertIn("mail relay is still on the old host", json.dumps(got, ensure_ascii=False))
        hits = m.search("mail relay", projects=["shop"])
        self.assertIn("shop:A1", json.dumps(hits, ensure_ascii=False))
        code, out, err = self.cli("recall", "shop")
        self.assertEqual(code, 0, err)
        self.assertNotIn("mail relay", out)                                    # recall gives the track

    def test_japanese_marks_and_full_stops_inside_brackets(self):
        self.setup(TRACK_JA, language="ja")
        code, _, err = self.cli("record", "archive", "shop")
        self.assertEqual(code, 0, err)
        track = self.text("AGENTS.md")
        self.assertIn("- 2026-12-01：新しい host に移した（D4。古い host は残す）。〔A1〕\n", track)
        self.assertIn("1. ［判断］ 公開の可否（D12・D26）。〔A2〕\n", track)
        self.assertIn(JA.archive_note, track)
        self.assertIn("## A2 ", self.text("ARCHIVE.md"))
        self.assertIn("残り：(a) 文書の校正。", self.text("ARCHIVE.md"))
        self.assertEqual(self.cli("record", "archive", "shop")[1].strip(), JA.archive_none % "shop")

    def test_only_long_first_sentences_of_multiple_sentences_are_cut(self):
        for n in (121, 300, 301):
            first = "あ" * (n - 1) + "。"
            with self.subTest(length=n):
                self.assertEqual(writer.first_sentence(first), first)
                self.assertEqual(writer.first_sentence(first + "次。"), first if n <= 300 else first[:300] + "…")
        single = "- " + "word " * 80 + "\n  continued.\n"
        self.assertEqual(writer.one_line_items(single.splitlines(True), [(0, 2, "State")], 1),
                         (single.splitlines(True), []))

    def test_a_long_first_sentence_is_cut(self):
        long = "- 2026-12-03：" + "あ" * 300 + "。次の文。\n"
        self.setup("# 店\n\n## 現状\n" + long + "\n## 今後の作業\n", language="ja")
        self.cli("record", "archive", "shop")
        line = next(l for l in self.text("AGENTS.md").split("\n") if l.startswith("- 2026-12-03"))
        self.assertEqual(len(line), len("- ") + writer.SENTENCE_WIDTH + len("…〔A1〕"))
        self.assertIn(long, self.text("ARCHIVE.md"))
        before = self.text("AGENTS.md")
        self.cli("record", "archive", "shop")
        self.assertEqual(self.text("AGENTS.md"), before)


if __name__ == "__main__":
    unittest.main()
