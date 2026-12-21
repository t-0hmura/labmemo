"""Edge cases of writing, hiding and searching: multi-line fields, keys, interrupted writes, shared decision numbers,
section order, stable log ids, hidden files in the cache and on the shelf, and the record tool's annotations."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from research_mem import fulltext, refs, writer
from research_mem.core import Memory, MemoryError_


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="researchmem_e_")
        self.addCleanup(shutil.rmtree, self.t, True)
        self.d = os.path.join(self.t, "a")
        put(os.path.join(self.d, "AGENTS.md"), "# a\n\n## 今後の作業\n1. one\n2. two\n")
        put(os.path.join(self.d, "DECISIONS.md"), "# a\n\n## 決定\n- D1 2026-10-01 · x · 「y」\n\n## 却下\n× 2026-10-01 · p · r\n")
        put(os.path.join(self.d, "LOG.md"), "# a LOG\n\n## 2026-11-01 old\n- x\n")
        self.cfg = {"store": os.path.join(self.t, "store"), "state_dir": os.path.join(self.t, "state"),
                    "language": "ja", "sources": [{"type": "project", "name": "a", "root": self.d}]}
        self.m = Memory(dict(self.cfg), None)

    def decisions(self):
        return text(os.path.join(self.d, "DECISIONS.md"))


class Writes(Base):
    def test_multi_line_fields_stay_on_one_line(self):
        r = self.m.record("a", "decision", "Use the CDN", "Two reasons:\n- cost\n## 却下\nD900 2026-01-01 · fake",
                          words="CDNに\nして")
        self.assertEqual(r["id"], "a:D2")
        self.m.record("a", "rejection", "Self-host", "slow\nand costly")
        lines = self.decisions().split("\n")
        self.assertEqual(lines.count("## 却下"), 1)
        d2 = [l for l in lines if l.startswith("- D2 ")]
        self.assertEqual(len(d2), 1)
        self.assertTrue(d2[0].endswith("· 「CDNに して」"), d2[0])
        self.assertIn("× %s · Self-host · slow and costly" % writer.Writer(self.m).today(), lines)
        self.m.record("a", "log", "a\ntitle", "one\n## two")
        log = text(os.path.join(self.d, "LOG.md"))
        self.assertIn("## %s a title\n- one\n- ## two\n" % writer.Writer(self.m).today(), log)

    def test_a_failed_track_prune_after_the_write_is_a_warning(self):
        with mock.patch.object(writer.Writer, "_prune_track", side_effect=writer.Changed("AGENTS.md")):
            r = self.m.record("a", "decision", "use X", "", words="w")
        self.assertEqual(r["id"], "a:D2")
        self.assertTrue(any("2 回続けて変わった" in w for w in r["warnings"]))
        self.assertEqual(self.decisions().count("use X"), 1)

    def test_new_decision_follows_its_sections_order(self):
        put(os.path.join(self.d, "DECISIONS.md"), "# a\n\n## 運用\n- D30 2026-11-01 · a · 「x」\n- D31 2026-11-02 · b · 「x」\n\n"
            "## 計算\n- D2 2026-09-01 · c · 「x」\n- D5 2026-09-05 · d · 「x」\n")
        self.m.record("a", "decision", "new", "", words="w", topic="計算")
        lines = self.decisions().rstrip("\n").split("\n")
        self.assertTrue(lines[-1].startswith("- D32 "), lines[-1])

    def test_affects_starting_with_none_but_holding_a_result(self):
        self.m.record("a", "incident", "slip", "what happened", affects="none found by rg：0 hits", rule="r", on="none")
        self.assertIn("- 影響先：none found by rg：0 hits", text(os.path.join(self.d, "LOG.md")))
        self.m.record("a", "incident", "slip 2", "what happened", affects="none: nothing else uses it", rule="r",
                      on="none")
        self.assertIn("- 影響先 なし（nothing else uses it）", text(os.path.join(self.d, "LOG.md")))

    def test_a_retried_move_does_not_copy_the_history_twice(self):
        moved = ["- D1 2026-10-01 · x · 「y」"]
        path, _, new = writer.archive_write(self.d, moved, "2026-11-27 D2 で置き換え")
        put(path, new)
        _, seen2, new2 = writer.archive_write(self.d, moved, "2026-11-27 D3 で置き換え")
        self.assertEqual(new2, seen2)
        self.assertEqual(new2.count(moved[0]), 1)

    def test_projects_sharing_numbers_lock_each_other(self):
        b = os.path.join(self.t, "b")
        put(os.path.join(b, "AGENTS.md"), "# b\n")
        held, why = writer.take_locks(self.d, also=[b])
        self.assertIsNone(why)
        try:
            self.assertTrue(os.path.exists(os.path.join(b, ".record.lock")))
            code = "from research_mem import writer; held, why = writer.take_locks(%r, wait=0.3); print(held is None)" % b
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                               env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
            self.assertEqual(r.stdout.strip(), "True", r.stderr)         # another process cannot take b's lock
        finally:
            held.close()

    def test_log_ids_stay_with_their_entries(self):
        r1 = self.m.record("a", "log", "nightly check", "first run")
        r2 = self.m.record("a", "log", "nightly check", "second run")
        self.assertNotEqual(r1["id"], r2["id"])
        self.m.refresh()
        self.assertIn("first run", self.m.read([r1["id"]])["records"][0]["text"])
        self.assertIn("second run", self.m.read([r2["id"]])["records"][0]["text"])

    def test_decisions_list_skips_store_records(self):
        m = Memory(dict(self.cfg, write_project_files=False), None)
        m.record("a", "decision", "in the store", "")
        m.refresh()
        self.assertEqual([x["id"] for x in refs.decisions(m, "a")["decisions"]], ["a:D1"])


class Hiding(Base):
    def test_cache_drops_the_text_of_a_file_hidden_later(self):
        rep = os.path.join(self.d, "20261101_x", "report.html")
        put(rep, "<html><body><h2>Secret</h2><p>SECRET-TOKEN-42 lives here</p></body></html>")
        original = Memory(dict(self.cfg), None)
        self.assertTrue(original.search("SECRET-TOKEN-42")["results"])
        def tree_text(directory):
            chunks = []
            for r, _, names in os.walk(directory):
                for n in names:
                    if n.endswith(".json"):
                        chunks.append(text(os.path.join(r, n)))
            return "\n".join(chunks)

        self.assertIn("SECRET-TOKEN-42", tree_text(original._files_cache_dir()))
        self.assertIn("secret-token-42", tree_text(original._terms_cache_dir()))
        m = Memory(dict(self.cfg, exclude_paths=[rep]), None)
        m.refresh()
        self.assertFalse(m.search("SECRET-TOKEN-42")["results"])
        kept_text = tree_text(original.cache_dir)
        self.assertNotIn("SECRET-TOKEN-42", kept_text)
        self.assertNotIn("secret-token-42", kept_text)

    def test_shelf_symlink_to_a_hidden_file(self):
        secret = os.path.join(self.t, "private")
        put(os.path.join(secret, "notes.md"), "# x\nHIDDEN-PHRASE from the private dir\n")
        shelf = os.path.join(self.t, "shelf")
        os.makedirs(os.path.join(shelf, "p1"))
        os.symlink(os.path.join(secret, "notes.md"), os.path.join(shelf, "p1", "ABSTRACT.md"))
        m = Memory(dict(self.cfg, sources=[{"type": "bookshelf", "root": shelf}], exclude_paths=[secret]), None)
        m.refresh()
        self.assertEqual(fulltext.papers(m, "HIDDEN-PHRASE")["results"], [])

    def test_shelf_without_catalog_keeps_papers_apart(self):
        shelf = os.path.join(self.t, "shelf")
        for p in ("smith2020", "jones2021"):
            put(os.path.join(shelf, "enzymes", p, "ABSTRACT.md"), "# %s\nA lipase study.\n" % p)
        m = Memory(dict(self.cfg, sources=[{"type": "bookshelf", "root": shelf}]), None)
        m.refresh()
        r = fulltext.papers(m, "lipase")
        self.assertEqual(sorted(x["id"] for x in r["results"]), ["shelf:jones2021", "shelf:smith2020"])

    def test_a_word_of_dashes_is_no_term(self):
        self.assertEqual([t["text"] for t in fulltext.terms("SN2 - reaction")], ["SN2", "reaction"])
        self.assertEqual(fulltext.terms("—"), [])


if __name__ == "__main__":
    unittest.main()


class CommonWords(unittest.TestCase):
    def test_a_word_in_most_records_is_still_found(self):
        """A small store whose main subject is in most records: the only query unit is "common" but still counts."""
        from research_mem.text import Index
        idx = Index()
        for i in range(8):
            idx.add("r%d" % i, "rollback step %d" % i if i < 6 else "unrelated note %d" % i)
        hits = idx.search("rollback")
        self.assertEqual(sorted(k for _, k, _ in hits), ["r%d" % i for i in range(6)])
        self.assertEqual(idx.search("nothing"), [])


class OneCharacterTerms(unittest.TestCase):
    """A one-character kanji is a term of its own, used when the query has no longer one."""

    def index(self):
        from research_mem.text import Index
        idx = Index()
        idx.add("a", "層の数を増やした実験の記録")
        idx.add("b", "鍵の受け渡しを手で行った")
        idx.add("c", "実験の記録をまとめた報告")
        return idx

    def test_a_one_character_query_finds_the_record(self):
        idx = self.index()
        self.assertEqual([k for _, k, _ in idx.search("層")], ["a"])
        self.assertEqual([k for _, k, _ in idx.search("鍵")], ["b"])

    def test_a_one_character_unit_does_not_move_a_query_of_words(self):
        idx = self.index()
        with_one = [(s, k) for s, k, _ in idx.search("実験の記録")]
        self.assertEqual([k for _, k in with_one], ["a", "c"])
        idx.docs["a"].pop("層", None)        # the same query against an index without the one-character unit
        idx.docs["b"].pop("鍵", None)
        idx.add_counts("a", idx.docs["a"])
        idx.add_counts("b", idx.docs["b"])
        self.assertEqual([(s, k) for s, k, _ in idx.search("実験の記録")], with_one)
