"""Dated directories, HTML reports, the shelf of papers, rule origins, the knowledge index and skill references."""

from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from helpers import harness_copy
from research_mem import core, sources
from research_mem.core import Memory


class MoreSources(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_w_")
        self.alpha = os.path.join(self.root, "projects", "alpha")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [{"type": "harness", "home": self.root}]}
        self.m = Memory(self.cfg, "test")
        self.m.refresh()
        self.r = self.m.records

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def test_dated_readme(self):
        lead = self.r["alpha:dir:20261101_trial/README:lead"]
        self.assertEqual((lead["kind"], lead["date"], lead["project"]), ("note", "2026-11-01", "alpha"))
        self.assertEqual(lead["title"], "20261101_trial — 試験の計算")
        self.assertIn("50 ns", self.r["alpha:dir:20261101_trial/README:結果"]["text"])
        self.assertEqual(self.r["alpha:dir:20261101_trial/README:結果"]["title"], "20261101_trial: 結果")
        self.assertIn("template", self.r["alpha:dir:20261101_trial/sub/README:入力"]["text"])

    def test_html_report(self):
        ids = sorted(k for k in self.r if k.startswith("alpha:dir:20261102_report/report.html"))
        self.assertEqual(ids, ["alpha:dir:20261102_report/report.html:Alpha-barrier-report",
                               "alpha:dir:20261102_report/report.html:Method",
                               "alpha:dir:20261102_report/report.html:Result"])
        text = "\n".join(self.r[k]["text"] for k in ids)
        self.assertIn("17.5 kcal/mol", text)
        for hidden in ("not text", "axis label", "iVBOR", "color:red"):
            self.assertNotIn(hidden, text)

    def test_html_keeps_doi_and_arxiv_links(self):
        from research_mem import sources
        p = os.path.join(self.work, "links.html")
        with open(p, "w", encoding="utf-8") as f:
            f.write('<h2>Refs</h2><p><a href="https://doi.org/10.1000/xyz">paper</a> and '
                    '<a href="https://arxiv.org/abs/2101.00001">preprint</a>, <a href="https://example.com">site</a></p>')
        body = "\n".join(l for s in sources.html_sections(p) for l in s[3])
        self.assertIn("https://doi.org/10.1000/xyz", body)
        self.assertIn("https://arxiv.org/abs/2101.00001", body)
        self.assertNotIn("example.com", body)

    def test_base64_split_across_chunks(self):
        from research_mem import sources
        p = os.path.join(self.work, "big.html")
        with open(p, "w", encoding="utf-8") as f:
            f.write('<h2>A</h2><p>before</p><img src="data:image/png;base64,' + "QUJD" * 5000 + '"><p>after</p>')
        secs = sources.html_sections(p, chunk=1000)
        body = "\n".join(l for s in secs for l in s[3])
        self.assertIn("before", body)
        self.assertIn("after", body)
        self.assertNotIn("QUJD", body)

    def test_papers(self):
        smith = self.r["shelf:Smith_2020_rates"]
        self.assertEqual((smith["kind"], smith["scope"], smith["project"]), ("paper", "global", ""))
        self.assertEqual(smith["title"], "Smith J 2020 Rate Constants of Model Enzymes")
        self.assertIn("DOI: 10.1000/example.1", smith["text"])
        self.assertIn("arXiv: 2101.00001", self.r["shelf:Lee_2021_barriers"]["text"])
        hits = [x["id"] for x in self.m.search("umbrella sampling barrier")["results"]]
        self.assertIn("shelf:Lee_2021_barriers", hits)

    def test_shelf_indexes(self):
        self.assertEqual(self.r["shelf:index:棚"]["kind"], "shelf")
        self.assertIn("速度定数", self.r["shelf:index:enzymes:lead"]["text"])
        self.assertIn("Smith 2020", self.r["shelf:index:enzymes/kinetics:lead"]["text"])

    def test_catalog_change_rereads_the_paper(self):
        cat = os.path.join(self.root, "bookshelf", "CATALOG.tsv")
        with open(cat, encoding="utf-8") as f:
            text = f.read()
        with open(cat, "w", encoding="utf-8") as f:
            f.write(text.replace("Rate Constants of Model Enzymes", "Turnover of Model Enzymes"))
        self.m.refresh()
        self.assertEqual(self.m.records["shelf:Smith_2020_rates"]["title"], "Smith J 2020 Turnover of Model Enzymes")

    def test_shelf_without_catalog(self):
        os.remove(os.path.join(self.root, "bookshelf", "CATALOG.tsv"))
        m = Memory(self.cfg, "test")
        m.refresh()
        self.assertEqual(m.records["shelf:Smith_2020_rates"]["title"], "Smith 2020 rates")
        self.assertIn("shelf:index:enzymes/kinetics:lead", m.records)

    def test_bookshelf_source(self):
        cfg = dict(self.cfg, sources=[{"type": "bookshelf", "root": os.path.join(self.root, "bookshelf")}])
        m = Memory(cfg, "test")
        m.refresh()
        self.assertEqual(sorted(k for k in m.records if not k.startswith("shelf:index")),
                         ["shelf:Lee_2021_barriers", "shelf:Smith_2020_rates"])

    def test_origins_knowledge_index_and_references(self):
        origins = [r for r in self.r.values() if r["kind"] == "origin"]
        self.assertEqual(len(origins), 2)
        self.assertEqual({r["title"] for r in origins}, {"原則"})
        row = self.r["global:knowledge-index:tools/mdtool"]
        self.assertIn("別名：MDTool", row["text"])
        self.assertIn("1 対象 1 file", self.r["global:knowledge:INDEX:置き場の規則"]["text"])
        self.assertIn("30 minutes", self.r["global:skill:jobs/references/queues:lead"]["text"])
        self.assertIn("one GPU", self.r["global:skill:jobs/references/queues:GPU"]["text"])
        self.assertNotIn("global:knowledge:tools/INDEX:lead", self.r)

    def test_dated_off_for_a_project_source(self):
        cfg = dict(self.cfg, sources=[{"type": "project", "name": "alpha", "root": self.alpha, "dated": False}])
        m = Memory(cfg, "test")
        m.refresh()
        self.assertFalse([k for k in m.records if ":dir:" in k])

    def test_zone_hides_dated_notes(self):
        zones = os.path.join(self.root, "hooks", "zones.tsv")
        os.makedirs(os.path.dirname(zones), exist_ok=True)
        with open(zones, "w") as f:
            f.write(self.alpha + "\n")
        self.m.refresh()
        ids = [k for k in self.m.records if k.startswith("alpha:dir:")]
        self.assertFalse([k for k in ids if "report.html" in k])          # hidden, as the guard hides it
        self.assertIn("alpha:dir:20261101_trial/README:結果", ids)          # a README.md stays readable
        self.assertIn("alpha:D2", self.m.records)

    def test_new_file_in_a_dated_dir(self):
        p = os.path.join(self.alpha, "20261101_trial", "report_extra.md")
        with open(p, "w", encoding="utf-8") as f:
            f.write("# extra\n\n## 追記\nA second trial.\n")
        self.m.refresh()
        self.assertIn("alpha:dir:20261101_trial/report_extra:追記", self.m.records)

    def test_parallel_listing_keeps_serial_order_and_follows_symlinks(self):
        dd = os.path.join(self.work, "20261101_trial")
        os.makedirs(os.path.join(dd, "report_two"))
        os.symlink("report_two", os.path.join(dd, "report_one"))
        for rel in ["README.md", "report_two/x.md", "report_two/y.html"] + ["run%03d.out" % i for i in range(130)]:
            with open(os.path.join(dd, rel), "w", encoding="utf-8") as f:
                f.write("Example")
        serial = sources.dated_files(dd)
        with ThreadPoolExecutor(max_workers=2) as pool:
            with patch.object(pool, "map", wraps=pool.map) as map_batches:
                self.assertEqual(sources.dated_files(dd, pool), serial)
                map_batches.assert_called_once()
        self.assertIn(os.path.join(dd, "report_one", "y.html"), serial[0])

    def test_disk_terms_reused_and_changed_record_recounted(self):
        query = "distinctive fallback vocabulary"
        before = self.m.search(query, projects=["alpha"])
        fresh = Memory(self.cfg, "test")
        with patch.object(core, "term_counts", wraps=core.term_counts) as count:
            fresh.refresh(search=True)
            self.assertEqual(fresh.search(query, projects=["alpha"]), before)
            count.assert_not_called()                 # the term counts of the records come from their own file
            with open(os.path.join(self.alpha, "DECISIONS.md"), "a", encoding="utf-8") as f:
                f.write("\n## New decisions\nD4 2026-01-10 · Use distinctive fallback vocabulary\n")
            count.reset_mock()
            fresh.refresh(search=True)
            after = fresh.search(query, projects=["alpha"])
            count.assert_called_once()
        self.assertEqual(after["results"][0]["id"], "alpha:D4")
        self.assertEqual(after, Memory(self.cfg, "test", state_dir=os.path.join(self.work, "cold")).search(
            query, projects=["alpha"]))

    def _make_legacy_v2(self):
        cache = self.m._cache_file()
        legacy = os.path.join(self.m.state_dir, "cache.json")
        files = {"%s\t%s" % k: [list(v[0]), v[1]] for k, v in self.m._cache.items()
                 if self.m._keep_parsed(k[0], v[0])}
        data = {"version": [2, core.__version__, self.m.words.cache_key], "dirs": self.m._dirs,
                "files": files, "all_files": self.m._cache_all}
        if os.path.exists(cache):
            os.unlink(cache)
        shutil.rmtree(self.m._cache_root(), ignore_errors=True)
        with open(legacy, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return cache, legacy

    def test_v2_disk_cache_reuses_parsed_html(self):
        cache, legacy = self._make_legacy_v2()
        with patch.object(sources, "html_sections", side_effect=AssertionError("parsed HTML again")):
            fresh = Memory(self.cfg, "test")
            self.assertEqual(fresh.search("windows umbrella", projects=["alpha"]),
                             self.m.search("windows umbrella", projects=["alpha"]))
        with open(cache, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"][0], core.CACHE_VERSION)
        with open(legacy, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"][0], 2)

    def test_legacy_writer_cannot_replace_the_migrated_cache(self):
        self.m.search("windows umbrella", projects=["alpha"])
        terms_backup = tempfile.mkdtemp(dir=self.work)
        shutil.copytree(self.m._terms_cache_dir(), os.path.join(terms_backup, "terms"))
        cache, legacy = self._make_legacy_v2()
        os.makedirs(self.m._cache_root(), exist_ok=True)
        shutil.copytree(os.path.join(terms_backup, "terms"), self.m._terms_cache_dir())
        new = Memory(self.cfg, "test")
        with patch.object(core, "term_counts", side_effect=AssertionError("recomputed compatible terms")):
            new.refresh()
        self.assertTrue(os.path.isfile(cache))             # even an up-to-date legacy cache is migrated
        with open(cache, "rb") as f:
            saved = f.read()

        # An older process atomically replaces its cache with an old-format snapshot.
        old_tmp = legacy + ".tmp"
        with open(old_tmp, "w", encoding="utf-8") as f:
            json.dump({"version": [2, core.__version__, new.words.cache_key], "files": {}, "dirs": {}}, f)
        os.replace(old_tmp, legacy)
        restarted = Memory(self.cfg, "test")
        with patch.object(sources, "html_sections", side_effect=AssertionError("parsed HTML again")), \
                patch.object(core, "term_counts", side_effect=AssertionError("lost cached terms")):
            restarted.refresh()
        self.assertEqual(restarted.records, new.records)
        with open(cache, "rb") as f:
            self.assertEqual(f.read(), saved)
        with open(legacy, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"][0], 2)

    def test_disk_cache(self):
        old = core.BIG
        core.BIG = 1                                    # every file counts as large
        try:
            m = Memory(self.cfg, "test")
            m.refresh()
            self.assertTrue(os.path.isfile(os.path.join(self.work, "state", "cache-v%d.json" % core.CACHE_VERSION)))
            m2 = Memory(self.cfg, "test")
            m2._load_disk()
            key = (os.path.join(self.alpha, "20261102_report", "report.html"), "dated:alpha")
            self.assertIn(key, m2._cache)
            m2.refresh()
            self.assertEqual(sorted(m2.records), sorted(m.records))
        finally:
            core.BIG = old


if __name__ == "__main__":
    unittest.main()
