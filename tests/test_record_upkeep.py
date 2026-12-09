"""Minor incidents (one LOG line) and moving decisions that a later line replaces in its text, in English and Japanese."""

import datetime
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from research_mem import checks, nightly, refs, store, writer
from research_mem.cli import main
from research_mem.core import Memory
from research_mem.writer import WriteError, Writer

FILES = {
    "en": {"DECISIONS.md": "# p decisions\n\n## Decisions\nD1 2026-01-01 · use A · \"A\"\nD2 2026-01-02 · replaces D1: use B · \"B\"\n"
                           "D3 2026-01-03 · corrects D2: use B2 · \"B2\"\nD4 2026-01-04 · keep C · \"C\"\n\n## Rejected\n",
           "LOG.md": "# p LOG\n\n## 2026-01-01 start\n- x\n", "AGENTS.md": "# p\n\n## To-do\n1. x\n"},
    "ja": {"DECISIONS.md": "# p — 決定と却下\n\n## 計算\nD1 2026-01-01 · A を使う · 「A」\nD2 2026-01-02 · D1 を置き換え：B を使う · 「B」\n"
                           "D3 2026-01-03 · D2 を訂正：B2 を使う · 「B2」\nD4 2026-01-04 · C を残す · 「C」\n\n## 却下\n",
           "LOG.md": "# p LOG\n\n## 2026-01-01 開始\n- x\n", "AGENTS.md": "# p\n\n## 今後の作業\n1. x\n"},
}


class Upkeep(unittest.TestCase):
    def make(self, lang):
        tmp = tempfile.mkdtemp(prefix="researchmem_u_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        d = os.path.join(tmp, "p")
        os.makedirs(os.path.join(d, "log"))
        for name, text in FILES[lang].items():
            with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                f.write(text)
        m = Memory({"store": os.path.join(tmp, "s"), "state_dir": os.path.join(tmp, "st"), "language": lang,
                    "sources": [{"type": "project", "name": "p", "root": d}]}, "test")
        return m, d

    def read(self, *parts):
        with open(os.path.join(*parts), encoding="utf-8") as f:
            return f.read()

    def test_minor_incident_is_one_line_and_skips_the_affects_check(self):
        for lang, head in (("en", "incident (minor): Ran the test twice"), ("ja", "incident（軽微）：Ran the test twice")):
            with self.subTest(lang=lang):
                m, d = self.make(lang)
                w = Writer(m, related=False)
                res = w.incident_minor("p", "Ran the test twice")
                today = w.today()
                self.assertEqual(res["written"], ["## %s %s" % (today, head)])
                log = self.read(d, "LOG.md")
                self.assertIn("## %s %s\n\n## 2026-01-01" % (today, head), log)
                out = []
                checks.incidents(os.path.join(d, "LOG.md"), datetime.date.fromisoformat(today), out, m.words)
                self.assertEqual(out, [])
                with self.assertRaises(WriteError):
                    w.incident_minor("p", "  ")

    def test_cli_minor_flag(self):
        m, d = self.make("en")
        p = __import__("argparse").ArgumentParser()
        writer.register(p.add_subparsers(dest="cmd"))
        self.assertEqual(writer.run(m, p.parse_args(["record", "incident", "p", "--minor", "Slip"])), 0)
        self.assertIn("incident (minor): Slip", self.read(d, "LOG.md"))
        self.assertEqual(writer.run(m, p.parse_args(["record", "incident", "p", "--minor", "Slip", "extra"])), 2)

    def test_move_replaced(self):
        for lang, heads in (("en", ["## 2026-01-03 corrected by D3", "## 2026-01-02 replaced by D2"]),
                            ("ja", ["## 2026-01-03 D3 で訂正", "## 2026-01-02 D2 で置き換え"])):
            with self.subTest(lang=lang):
                m, d = self.make(lang)
                self.assertEqual([x[2:4] for x in nightly.replaced(m)], [("D1", "2"), ("D2", "3")])
                w = Writer(m, related=False)
                before = self.read(d, "DECISIONS.md")
                w.index("p", dry_run=True, move_replaced=True)
                self.assertEqual(self.read(d, "DECISIONS.md"), before)
                self.assertFalse(os.path.exists(os.path.join(d, "log", "decisions_replaced.md")))
                res = w.index("p", move_replaced=True)
                self.assertEqual([l[:2] for l in res["moved"]], ["D1", "D2"])
                left = self.read(d, "DECISIONS.md")
                self.assertNotIn("D1 2026", left)
                self.assertNotIn("D2 2026", left)
                self.assertIn("D3 2026-01-03", left)
                self.assertIn("D4 2026-01-04", left)
                arch = self.read(d, "log", "decisions_replaced.md").splitlines()
                self.assertEqual([l for l in arch if l.startswith("## ")], heads)       # newest first
                for line in FILES[lang]["DECISIONS.md"].splitlines()[3:5]:
                    self.assertIn(line, arch)                                           # verbatim
                m.refresh()
                self.assertEqual(nightly.replaced(m), [])
                self.assertEqual({r["id"]: r["status"] for r in m.records.values() if r["kind"] == "decision"},
                                 {"p:D1": "superseded", "p:D2": "corrected", "p:D3": "active", "p:D4": "active"})
                self.assertIn(m.words.replaced_none % os.path.join(d, "DECISIONS.md"),
                              w.index("p", move_replaced=True)["messages"])

    def test_move_replaced_leaves_quoted_words_and_pending_decisions(self):
        texts = {"en": "# p decisions\n\n## Decisions\nD1 2026-01-01 · use A · \"A\"\n"
                       "D2 2026-01-02 · also use B · \"this replaces D1 only if B fails\"\n"
                       "D3 2026-01-03 · [Pending] replaces D1: use C · \"maybe C\"\n\n## Rejected\n",
                 "ja": "# p — 決定と却下\n\n## 計算\nD1 2026-01-01 · A を使う · 「A」\n"
                       "D2 2026-01-02 · B も使う · 「D1 を置き換えるのではなく、B も使う」\n"
                       "D3 2026-01-03 · 〔保留〕D1 を置き換え：C を使う · 「C かも」\n\n## 却下\n"}
        for lang, text in texts.items():
            with self.subTest(lang=lang):
                m, d = self.make(lang)
                with open(os.path.join(d, "DECISIONS.md"), "w", encoding="utf-8") as f:
                    f.write(text)
                self.assertEqual(nightly.replaced(m), [])
                Writer(m, related=False).index("p", move_replaced=True)
                self.assertEqual(self.read(d, "DECISIONS.md"), text)
                self.assertFalse(os.path.exists(os.path.join(d, "log", "decisions_replaced.md")))

    def test_decisions_and_history_read_replacements_as_the_writer_does(self):
        texts = {"en": ("# p decisions\n\n## Decisions\nD1 2026-01-01 · use A · \"A\"\n"
                        "D2 2026-01-02 · also use B · \"this replaces D1 only if B fails\"\n"
                        "D3 2026-01-03 · [Pending] replaces D1: use C · \"maybe C\"\n",
                        "D4 2026-01-04 · replaces D1: use D · \"D\"\n"),
                 "ja": ("# p — 決定と却下\n\n## 計算\nD1 2026-01-01 · A を使う · 「A」\n"
                        "D2 2026-01-02 · B も使う · 「D1 を置き換えるのではなく、B も使う」\n"
                        "D3 2026-01-03 · 〔保留〕D1 を置き換え：C を使う · 「C かも」\n",
                        "D4 2026-01-04 · D1 を置き換え：D を使う · 「D」\n")}
        for lang, (text, replacing) in texts.items():
            with self.subTest(lang=lang):
                m, d = self.make(lang)
                path = os.path.join(d, "DECISIONS.md")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                m.refresh()
                self.assertEqual([x["id"] for x in refs.decisions(m, "p")["decisions"]], ["p:D1", "p:D2"])
                res = refs.history(m, "p", "D1")
                self.assertEqual([(x["id"], x["state"]) for x in res["nodes"]], [("p:D1", m.words.state_active)])
                self.assertEqual(res["edges"], [])
                with open(path, "a", encoding="utf-8") as f:
                    f.write(replacing)
                m.refresh()
                self.assertEqual([x["id"] for x in refs.decisions(m, "p")["decisions"]], ["p:D2", "p:D4"])
                res = refs.history(m, "p", "D1")
                self.assertEqual([(x["id"], x["state"]) for x in res["nodes"]],
                                 [("p:D1", m.words.state_superseded), ("p:D4", m.words.state_active)])
                self.assertEqual([(x["from"], x["rel"], x["to"]) for x in res["edges"]], [("p:D4", "supersedes", "p:D1")])


class ReconcileTest(unittest.TestCase):
    today = datetime.date(2026, 12, 5)

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.p, self.q = self.home / "projects" / "p", self.home / "projects" / "q"
        self.p.mkdir(parents=True)
        self.q.mkdir()
        self.state = self.home / "state"
        self.config = {"state_dir": str(self.state), "store": str(self.home / "store"), "timezone": "Asia/Tokyo",
                       "sources": [{"type": "project", "name": p.name, "root": str(p)} for p in (self.p, self.q)]}

    def touch_at(self, path, stamp):
        path.touch()
        seconds = datetime.datetime.fromisoformat(stamp).timestamp()
        os.utime(path, (seconds, seconds))

    def test_reasons_and_order_with_active_decisions(self):
        self.touch_at(self.p / "new.py", "2026-12-04T15:00:00+00:00")  # Dec. 5 in Tokyo
        exact_age = self.today - datetime.timedelta(days=checks.RECONCILE_AGE_DAYS)
        decisions = self.p / "DECISIONS.md"
        missing = self.p / "absent"
        decisions.write_text(f"## Decisions\nD1 2026-01-06 · `{missing}` and [code](new.py)\n"
                             "D2 2026-12-05 · [gone](gone.py)\nD3 2026-12-04 · [new](new.py)\n"
                             "D4 2025-01-01 · age only\nD5 2026-01-02 · marked verified once\n"
                             f"D7 {exact_age} · on the boundary\nD8 2026-01-05 · [Pending] [new](new.py)\n"
                             "D9 2026-01-06 · [new](new.py)\nD10 2026-12-05 · replaces D9: done\n"
                             "D11 2026-12-05 · [same day](new.py)\n", encoding="utf-8")
        self.state.mkdir()
        # the age is the record's own: a `used` mark an earlier version left in the state directory is not read
        (self.state / "usage-host.jsonl").write_text(
            '{"time":"2026-11-01T00:00:00+00:00","event":"used","ids":["p:D5"],"outcome":"verified"}\n', encoding="utf-8")
        m = Memory(self.config)
        rows = checks.reconcile(m, "p", today=self.today)
        self.assertEqual([r["id"] for r in rows], ["p:D1", "p:D2", "p:D3", "p:D4", "p:D5"])
        self.assertEqual(rows[0], {"id": "p:D1", "date": "2026-01-06", "source": f"{decisions}:2",
                                  "reasons": [m.words.reconcile_missing % missing,
                                              m.words.reconcile_newer % (self.p / "new.py"),
                                              m.words.reconcile_overdue % checks.RECONCILE_AGE_DAYS]})
        self.assertEqual([len(r["reasons"]) for r in rows], [3, 1, 1, 1, 1])
        self.assertEqual(rows[4]["reasons"], [m.words.reconcile_overdue % checks.RECONCILE_AGE_DAYS])

    def test_track_items_archive_and_reference_scope(self):
        self.config["language"] = "ja"
        records = self.home / "records"
        self.config["records_dir"] = str(records)
        (records / "p").mkdir(parents=True)
        self.touch_at(self.p / "new.py", "2026-12-05T09:00:00+09:00")
        external = self.home / "external.py"
        self.touch_at(external, "2026-12-05T09:00:00+09:00")
        (self.p / "outside.py").symlink_to(external)
        (self.p / "dir").mkdir()
        self.touch_at(self.p / "dir", "2026-12-05T09:00:00+09:00")
        self.config["exclude_paths"] = [str(self.p / "hidden.py")]
        path = self.p / "AGENTS.md"
        path.write_text("## 現状\n- 2026-12-04（11:52）：開始。〔A7〕\n- 2026-12-05：[当日](new.py)\n\n"
                        "## 今後の作業\n1. 作業を続ける。〔A8〕\n2. 2026-12-04：[外](outside.py)\n\n"
                        "## 本 project 固有の制約\nS1 [設定](new.py) (2026-12-04)\n"
                        "S2 [dir](dir) (2026-12-04)\nS3 [hidden](hidden.py) (2026-12-04)\n", encoding="utf-8")
        (records / "p" / "ARCHIVE.md").write_text("## A7 2026-12-05 現状\n- 2026-12-04（11:52）：開始。 [元](new.py)\n\n"
                                                 "## A8 2026-12-04 今後の作業\n1. 作業を続ける。 [元](new.py)\n",
                                                 encoding="utf-8")
        (records / "p" / "LOG.md").write_text(f"## 2026-12-04 作業\n- `{self.p / 'new.py'}`\n- [無い](gone.py)\n", encoding="utf-8")
        (self.p / "20261204_note").mkdir()                      # history is not reconciled: the log and dated notes
        (self.p / "20261204_note" / "README.md").write_text("# 経過\n- [無い](gone.py) と [新](../new.py)\n", encoding="utf-8")
        expanduser = os.path.expanduser
        with mock.patch("os.path.expanduser", side_effect=lambda p: str(self.home / "user-home") if p == "~" else expanduser(p)):
            rows = checks.reconcile(Memory(self.config), today=self.today)
        self.assertEqual([(r["id"], r["date"], r["source"]) for r in rows],
                         [(f"p:{rid}", "2026-12-04", f"{path}:{line}") for rid, line in (("A7", 2), ("A8", 6), ("S1", 10))])
        self.assertTrue(all(r["reasons"] == ["記録日より後に更新された file: %s" % (self.p / "new.py")] for r in rows))

    def test_cli_project_limit_json_and_read_only(self):
        path = self.p / "AGENTS.md"
        path.write_text("## State\n- 2026-12-04: [missing](one)\n- 2026-12-05: [missing](two)\n", encoding="utf-8")
        (self.q / "DECISIONS.md").write_text("## Decisions\nD1 2026-12-05 · new decision\n", encoding="utf-8")
        config = self.home / "config.json"
        config.write_text(json.dumps(self.config), encoding="utf-8")
        before = {f: (f.read_bytes(), f.stat().st_mtime_ns) for f in self.home.rglob("*") if f.is_file()}

        def run(*args):
            with redirect_stdout(io.StringIO()) as out, mock.patch.object(checks, "local_today", return_value=self.today):
                self.assertEqual(main(["--config", str(config), "reconcile", *args]), 0)
            return out.getvalue()

        rows = json.loads(run("--json", "--limit", "1"))
        self.assertEqual(rows, [{"id": "p:track:State", "date": "2026-12-04",
                                 "reasons": [f"Missing path: {self.p / 'one'}"], "source": f"{path}:2"}])
        self.assertEqual(run("p").splitlines(), [f"p:track:State\t2026-12-04\tMissing path: {self.p / 'one'}\t{path}:2",
                                                f"p:track:State\t2026-12-05\tMissing path: {self.p / 'two'}\t{path}:3"])
        self.assertEqual(json.loads(run("q", "--json")), [])
        self.assertEqual(json.loads(run("--limit", "0", "--json")), [])
        self.assertEqual({f: (f.read_bytes(), f.stat().st_mtime_ns) for f in self.home.rglob("*") if f.is_file()}, before)


if __name__ == "__main__":
    unittest.main()
