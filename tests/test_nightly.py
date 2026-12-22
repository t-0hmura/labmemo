"""`research-mem nightly`: every step runs, a failing step does not stop the others, and the report is written."""

import argparse
import contextlib
import datetime
import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import harness_copy
from research_mem.i18n import tx
from research_mem import checks, nightly, refs
from research_mem.core import Memory

STEPS = ["log months", "track state", "obsolete", "changed premises", "replaced lines", "references", "record form",
         "incident review", "same-subject decisions", "similar incidents", "shared across projects", "search misses", "reconcile", "shelf catalog",
         "statements", "approved cases", "stale records"]
READ_ONLY = ["read only"] + [s for s in STEPS if s != "statements"]   # the default run reports and writes nothing
WITHOUT_FILES = [s for s in STEPS if s not in ("log months", "shelf catalog")]   # --no-rotate --no-catalog


class NightlyTest(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_n_")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [{"type": "harness", "home": self.root}]}
        self.m = Memory(self.cfg, "test")
        alpha = os.path.join(self.root, "projects", "alpha")
        with open(os.path.join(alpha, "AGENTS.md"), "a", encoding="utf-8") as f:
            f.write("- 2026-01-12：the radius follows D1\n")       # D1 was replaced by D3

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def snapshot(self):
        """{path: bytes} of every file under the fixture, to show that a read-only run changes none of them."""
        out = {}
        for dirpath, _, names in os.walk(self.root):
            for name in names:
                f = os.path.join(dirpath, name)
                with open(f, "rb") as fh:
                    out[f] = fh.read()
        return out

    def append(self, project, name, text):
        path = os.path.join(self.root, "projects", project, name)
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
        return path

    def candidates(self, name):
        sections = nightly.nightly(self.m, rotate=False, catalog=False, today=datetime.date(2026, 12, 5))
        rows, error = {name: (rows, error) for name, rows, error in sections}[name]
        self.assertEqual(error, "")
        return rows

    def test_same_subject_decisions_use_active_text_and_mark_agent_choices(self):
        alpha = self.append("alpha", "DECISIONS.md", """
## バックアップ
D4 2026-12-05 · 旧手順では計算結果のバックアップを圧縮して保管する
D5 2026-12-05 · D4 を置き換え：計算結果のバックアップを圧縮して保管する · （agent が選択）
D6 2026-12-05 · 計算結果のバックアップを圧縮して保管する
D7 2026-12-05 · 〔保留〕計算結果のバックアップを圧縮して保管する
D8 2026-12-05 · 計算結果の集計時には原子座標と溶媒分子の配置を検査する
""")
        beta = self.append("beta", "DECISIONS.md", "D2 2026-12-05 · 計算結果のバックアップを圧縮して保管する\n")
        rows = self.candidates("same-subject decisions")
        self.assertEqual(len(rows), 3, rows)
        self.assertTrue(any("`research-mem read alpha:D5 alpha:D6`" in row for row in rows), rows)
        across = next(row for row in rows if "`research-mem read alpha:D5 beta:D2`" in row)
        self.assertIn("alpha:D5 ［agent が選択］ (%s:16)" % alpha, across)
        self.assertIn("beta:D2 (%s:5)" % beta, across)
        self.assertIn("共通する語：", across)
        self.assertIn("圧縮", across)
        self.assertNotIn("alpha:D4", "\n".join(rows))
        self.assertNotIn("alpha:D7", "\n".join(rows))
        self.assertNotIn("alpha:D8", "\n".join(rows))

    def test_incidents_need_a_group_and_use_the_title_and_cause(self):
        alpha = self.append("alpha", "LOG.md", "\n## 2026-12-01 incident：Lost checkpoint symlinks\n"
                            "- 原因：checkpoint paths reused stale symlinks.\n")
        self.assertEqual(self.candidates("similar incidents"), [])
        beta = self.append("beta", "LOG.md", "# beta LOG\n\n## 2026-12-02 incident：Stale checkpoint symlinks\n"
                           "- 原因：checkpoint paths reused stale symlinks.\n"
                           "\n## 2026-12-03 incident：Wrong units in tables\n"
                           "- 原因：conversion factors were inverted.\n"
                           "- 対処：checkpoint paths reused stale symlinks.\n")
        rows = self.candidates("similar incidents")
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("2026-12-01 incident：Lost checkpoint symlinks (%s:11)" % alpha, rows[0])
        self.assertIn("2026-12-02 incident：Stale checkpoint symlinks (%s:3)" % beta, rows[0])
        self.assertIn("reused", rows[0])
        self.assertNotIn("Wrong units", rows[0])
        self.assertIn('`research-mem note rule "…"`', rows[0])
        self.assertIn("持ち主が `research-mem review`", rows[0])

    def test_shared_decision_and_constraint_until_global_rule_is_active(self):
        content = "Keep trajectory checksums beside archived replicas"
        alpha = self.append("alpha", "DECISIONS.md", "D4 2026-12-05 · %s\n" % content)
        beta = self.append("beta", "AGENTS.md", "S2 %s.\n" % content)
        rows = self.candidates("shared across projects")
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("alpha:D4 (%s:13)" % alpha, rows[0])
        self.assertIn("beta:S2 (%s:8)" % beta, rows[0])
        self.assertIn("checksums", rows[0])
        self.assertIn('共通の規則を `research-mem note rule "…"`', rows[0])

        rule = self.m.record("", "rule", content, "")
        rid = rule["id"]
        rev = self.m.read([rid])["records"][0]["revision"]
        self.assertEqual(self.candidates("shared across projects"), rows)
        self.m.store.review(rid, "active", "project:alpha", rev, "alpha only")
        self.assertEqual(self.candidates("shared across projects"), rows)
        self.m.store.review(rid, "active", "global", rev, "approved")
        self.assertEqual(self.candidates("shared across projects"), [])

    def test_candidate_sections_cap_their_lines(self):
        for project in ("alpha", "beta"):
            for i in range(nightly.CANDIDATE_LIMIT + 1):
                self.append(project, "DECISIONS.md", "D%d 2026-12-05 · protocol%d checksum%d\n" % (i + 10, i, i))
                self.append(project, "LOG.md", "\n## 2026-12-05 incident：checkpoint%d symlink%d\n" % (i, i))
        sections = nightly.nightly(self.m, rotate=False, catalog=False)
        lines = nightly.report(sections, "now")
        for name in STEPS[8:11]:
            self.assertIn("## %s：%d" % (tx(name), nightly.CANDIDATE_LIMIT), lines)

    def test_steps_and_report(self):
        today = datetime.date(2026, 12, 5)
        with open(os.path.join(self.root, "projects", "beta", "DECISIONS.md"), "a", encoding="utf-8") as f:
            for number in range(2, 23):
                f.write("D%d 2026-01-11 · Read the project's reference pages\n" % number)
        sections = nightly.nightly(self.m, today=today, apply=True)
        self.assertEqual([s[0] for s in sections], STEPS)
        self.assertEqual([s[2] for s in sections], [""] * len(STEPS))
        obsolete = dict((s[0], s[1]) for s in sections)["obsolete"]
        self.assertTrue(any("alpha:D1 置換済み" in x for x in obsolete), obsolete)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "bookshelf", "CATALOG.tsv")))
        lines = nightly.report(sections, "now")
        self.assertEqual(lines[0], "research-mem nightly now")
        self.assertIn("## 古い記録：%d" % len(obsolete), lines)
        review = dict((s[0], s[1]) for s in sections)["incident review"]
        self.assertEqual(len(review), 1, sections)            # an incident and no review in the fixture
        self.assertEqual(sum(row == review[0] for _, rows, _ in sections for row in rows), 1)   # reported once
        worklist = checks.reconcile(self.m, today=today)
        self.assertEqual(len(worklist), checks.RECONCILE_LIMIT)
        self.assertGreater(len(checks.reconcile(self.m, limit=30, today=today)), len(worklist))
        self.assertEqual([line for line in lines if "research-mem reconcile" in line or line.startswith("## 照合")],
                         ["照合の候補: %d 件（`research-mem reconcile` を実行）" % len(worklist)])

    def test_options_and_a_failing_step(self):
        with mock.patch.object(refs, "check", side_effect=OSError("disk")):
            sections = nightly.nightly(self.m, rotate=False, catalog=False, apply=True)
        self.assertEqual([s[0] for s in sections], WITHOUT_FILES)
        self.assertEqual(dict((s[0], s[2]) for s in sections)["references"], "OSError: disk")
        self.assertTrue(dict((s[0], s[1]) for s in sections)["obsolete"])  # the other steps still ran

    def test_a_candidate_step_failure_does_not_stop_the_other_candidates(self):
        for project in ("alpha", "beta"):
            self.append(project, "DECISIONS.md", "D10 2026-12-05 · Verify checksums of archived trajectories\n")
        with mock.patch.object(nightly, "similar_incidents", side_effect=OSError("disk")):
            sections = nightly.nightly(self.m, rotate=False, catalog=False, apply=True)
        result = {name: (rows, error) for name, rows, error in sections}
        self.assertEqual(result["similar incidents"], ([], "OSError: disk"))
        self.assertTrue(result["same-subject decisions"][0])
        self.assertTrue(result["shared across projects"][0])

    def test_the_default_run_changes_no_file(self):
        """Without --apply the two writing steps report what they would do."""
        alpha = os.path.join(self.root, "projects", "alpha")
        with open(os.path.join(alpha, "LOG.md"), "a", encoding="utf-8") as f:
            f.write("\n## 2026-01-11 Earlier month\n- 2026-01-11: one line.\n")
        before = self.snapshot()
        sections = nightly.nightly(self.m, today=datetime.date(2026, 12, 5))
        self.assertEqual([s[0] for s in sections], READ_ONLY)
        self.assertEqual(before, self.snapshot())
        rows = {name: lines for name, lines, _ in sections}
        self.assertTrue(any("--apply" in line for line in rows["read only"]))
        self.assertTrue(any("2026-01" in line and "LOG.md" in line for line in rows["log months"]), rows["log months"])
        self.assertTrue(any("CATALOG.tsv" in line for line in rows["shelf catalog"]), rows["shelf catalog"])

    def test_apply_moves_the_earlier_months(self):
        alpha = os.path.join(self.root, "projects", "alpha")
        with open(os.path.join(alpha, "LOG.md"), "a", encoding="utf-8") as f:
            f.write("\n## 2026-01-11 Earlier month\n- 2026-01-11: one line.\n")
        log = os.path.join(alpha, "LOG.md")
        old = os.stat(log).st_mtime - 4000                 # the move waits for a file that just changed
        os.utime(log, (old, old))
        nightly.nightly(self.m, today=datetime.date(2026, 12, 5), apply=True)
        self.assertTrue(os.path.isfile(os.path.join(alpha, "log", "2026-01.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "bookshelf", "CATALOG.tsv")))

    def test_cli_writes_the_report(self):
        p = argparse.ArgumentParser()
        nightly.register(p.add_subparsers(dest="cmd"))
        out = os.path.join(self.work, "n.txt")
        with redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(nightly.run(self.m, p.parse_args(["nightly", "--no-rotate", "--out", out])), 0)
        with open(out, encoding="utf-8") as f:
            self.assertEqual(f.read(), buf.getvalue())
        self.assertNotIn("## 使用", buf.getvalue())                # no usage step

    def test_cli_writes_the_report_to_a_bare_file_name(self):
        p = argparse.ArgumentParser()
        nightly.register(p.add_subparsers(dest="cmd"))
        with contextlib.chdir(self.work), redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(nightly.run(self.m, p.parse_args(["nightly", "--no-rotate", "--out", "n.txt"])), 0)
        with open(os.path.join(self.work, "n.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), buf.getvalue())


if __name__ == "__main__":
    unittest.main()
