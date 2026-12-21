import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import harness_copy
from research_mem import sources
from research_mem.core import Memory, MemoryError_
from research_mem.text import Index, term_counts
from research_mem.writer import Writer


class CoreOnFixture(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_w_")
        self.addCleanup(shutil.rmtree, self.root)
        self.addCleanup(shutil.rmtree, self.work)
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [{"type": "harness", "home": self.root}]}
        self.m = Memory(self.cfg, "test")

    # --- names ------------------------------------------------------------------------------------
    def test_aliases_and_unknown_names(self):
        self.m.refresh()
        self.assertEqual(self.m.resolve("al"), "alpha")
        self.assertEqual(self.m.resolve("ALPHA"), "alpha")
        with self.assertRaises(MemoryError_) as e:
            self.m.resolve("alp")
        self.assertIn("alpha", str(e.exception))

    def test_ambiguous_alias(self):
        cfg = dict(self.cfg, projects={"alpha": {"aliases": ["shared"]}, "beta": {"aliases": ["shared"]}})
        m = Memory(cfg, "test")
        m.refresh()
        with self.assertRaises(MemoryError_) as e:
            m.resolve("shared")
        self.assertIn("複数", str(e.exception))

    def test_project_of_path(self):
        self.m.refresh()
        self.assertEqual(self.m.project_of_path(os.path.join(self.root, "projects", "alpha", "runs", "x.in")), "alpha")
        self.assertIsNone(self.m.project_of_path(self.work))

    # --- shared records -------------------------------------------------------------------------------
    def test_search_finds_the_shared_skills(self):
        for skill in ["diagram-review", "figures", "layouts", "panel-review"]:
            path = Path(self.root, "skills", skill, "SKILL.md")
            path.parent.mkdir()
            path.write_text("---\ndescription: Render a diagram with a clear figure layout.\n---\n"
                            "# Design\n\n## Drawing\nUse arrows to show relationships.\n", encoding="utf-8")
        results = self.m.search("render diagram", projects=["beta"], kinds=["skill"])["results"]
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r["kind"] == "skill" and r["scope"] == "global" for r in results))

    def test_research_rules_stay_out_of_a_non_research_project(self):
        rules = self.m.search("submit the GPU job", projects=["beta"], kinds=["rule"])["results"]
        self.assertFalse(any(x["scope"].startswith("domain:") for x in rules))

    # --- search -----------------------------------------------------------------------------------
    def test_japanese_search_across_projects(self):
        hits = self.m.search("角度拘束")["results"]
        self.assertEqual(hits[0]["id"], "alpha:S1")

    def test_exact_id_comes_first(self):
        self.assertEqual(self.m.search("alpha:D2")["results"][0]["id"], "alpha:D2")

    def test_short_ascii_words_in_search(self):
        path = Path(self.root, "projects", "alpha", "DECISIONS.md")
        with path.open("a", encoding="utf-8") as f:
            f.write("\n## Transfer\nD4 2026-01-09 · scp qsub Z xYz alpha D34 転送\n"
                    "D5 2026-01-09 · SCP QSUB z XYZ ALPHA d34 転送\n"
                    "D6 2026-01-09 · HIS protonation\n")

        def ids(query):
            return {r["id"] for r in self.m.search(query, kinds=["decision"])["results"]}

        for word in ("scp", "ｓｃｐ", "qsub", "xyz", "転送 scp"):   # an all-lower word does not match the all-capital one
            with self.subTest(word=word):
                self.assertEqual(ids(word), {"alpha:D4"})
        self.assertEqual(ids("z"), {"alpha:D5"})
        for word in ("Scp", "SCP", "QSUB", "Z", "xYz", "XYZ"):     # a word written with a capital matches both forms
            with self.subTest(word=word):
                self.assertEqual(ids(word), {"alpha:D4", "alpha:D5"})
        for word in ("His", "HIS", "His protonation"):
            with self.subTest(word=word):
                self.assertEqual(ids(word), {"alpha:D6"})
        self.assertEqual(ids("his"), set())
        for word in ("Alpha", "D34", "転送"):
            self.assertEqual(ids(word), {"alpha:D4", "alpha:D5"})
        self.assertEqual(self.m.search("ALPHA:d4")["results"][0]["id"], "alpha:D4")

    def test_short_keyword_variants_and_snippets(self):
        table = Path(self.work, "keywords.tsv")
        table.write_text("alpha:D2\tSCP, scp\nalpha:D3\tSCP\n", encoding="utf-8")
        cfg = dict(self.cfg, keywords=str(table))
        for query, expected in (("scp", {"alpha:D2"}), ("SCP", {"alpha:D2", "alpha:D3"})):
            self.assertEqual({r["id"] for r in Memory(cfg).search(query)["results"]}, expected)
        path = Path(self.root, "projects", "alpha", "DECISIONS.md")
        with path.open("a", encoding="utf-8") as f:
            f.write("\n## Transfer\nD4 2026-01-09 · SCP " + "x " * 100 + "scp transfer\n")
        self.assertIn("scp transfer", self.m.search("scp")["results"][0]["snippet"])

    def test_search_reuses_only_unchanged_files_after_restart(self):
        root = Path(self.work, "notes")
        root.mkdir()
        one, two = root / "one.md", root / "two.md"
        one.write_text("## Tasks\nscp transfer\n", encoding="utf-8")
        cfg = dict(self.cfg, sources=[{"type": "markdown", "root": str(root)}])
        running = Memory(cfg)
        running.search("scp")

        def compare(expected_reads):
            restarted = Memory(cfg)
            with mock.patch.object(sources, "read_lines", wraps=sources.read_lines) as read:
                restarted.search("scp")
                self.assertEqual([Path(c.args[0]) for c in read.call_args_list], expected_reads)
            with tempfile.TemporaryDirectory(dir=self.work) as empty:
                cold = Memory(cfg, state_dir=empty)
                for query in ("scp", "SCP", "transfer"):
                    expected = cold.search(query)
                    self.assertEqual(restarted.search(query), expected)
                    self.assertEqual(running.search(query), expected)
                self.assertEqual(restarted.records, cold.records)

        compare([])
        two.write_text("## Example\nscp transfer\n", encoding="utf-8")
        compare([two])
        before = one.stat()
        replacement = root / "tmp"
        replacement.write_text("## Tasks\nSCP transfer\n", encoding="utf-8")
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        replacement.replace(one)
        compare([one])  # same size and mtime, different inode
        two.unlink()
        compare([])
        all_cached = [Path(running._cache_file())] + list(Path(running._cache_root()).rglob("*.json"))
        for fp in all_cached:
            if fp.is_file():
                self.assertNotIn(str(two), fp.read_text(encoding="utf-8"))

    def test_search_detects_new_and_deleted_dated_reports(self):
        directory = Path(self.root, "projects", "alpha", "20261101_trial", "reports")
        directory.mkdir(exist_ok=True)
        report = directory / "new.md"
        query = "xylophone"
        self.assertEqual(self.m.search(query)["total"], 0)
        report.write_text("## Trial\nxylophone\n", encoding="utf-8")
        for expected in (1, 0):
            if not expected:
                report.unlink()
            with tempfile.TemporaryDirectory(dir=self.work) as empty:
                cold = Memory(self.cfg, state_dir=empty).search(query)
            self.assertEqual(cold["total"], expected)
            self.assertEqual(Memory(self.cfg).search(query), cold)
            self.assertEqual(self.m.search(query), cold)

    def test_search_builds_only_requested_postings_with_the_same_scores(self):
        self.m.search("角度拘束")
        lazy = self.m.index
        self.assertEqual(set(lazy.postings), {"角度", "度拘", "拘束"})
        full = Index(short_case=True)
        for rid, counts in lazy.docs.items():
            full.add_counts(rid, counts)
        for query in ("restrained MD", "D2", "角度拘束", "xylophone"):
            self.assertEqual(lazy.search(query), full.search(query))

    def test_search_cache_respects_markdown_source_settings(self):
        root = Path(self.work, "notes")
        root.mkdir()
        (root / "one.md").write_text("## Example\nscp transfer\n", encoding="utf-8")
        src = {"type": "markdown", "root": str(root)}
        Memory(dict(self.cfg, sources=[src])).search("scp")
        cfg = dict(self.cfg, sources=[dict(src, scope="project", kind="note", project="alpha")])
        hit, = Memory(cfg).search("scp", kinds=["note"])["results"]
        self.assertEqual((hit["project"], hit["scope"]), ("alpha", "project"))

    def test_superseded_only_on_request(self):
        self.assertFalse(any(h["id"] == "alpha:D1" for h in self.m.search("cluster radius")["results"]))
        old = self.m.search("cluster radius", statuses=["superseded"])["results"]
        self.assertEqual([h["id"] for h in old], ["alpha:D1"])

    def test_project_filter_keeps_applicable_shared_rules(self):
        ids = [h["id"] for h in self.m.search("GPU job free nodes", projects=["beta"])["results"]]
        self.assertFalse(any(i.startswith("domain:") or i.startswith("alpha:") for i in ids))
        ids = [h["id"] for h in self.m.search("GPU job free nodes", projects=["alpha"])["results"]]
        self.assertTrue(any(i.startswith("domain:研究:must") for i in ids))

    def test_paging(self):
        first = self.m.search("the", limit=1)
        self.assertLessEqual(len(first["results"]), 1)
        r = self.m.search("restrained MD", limit=1)
        if r["total"] > 1:
            self.assertEqual(r["next_cursor"], 1)
            nxt = self.m.search("restrained MD", limit=1, cursor=1)
            self.assertNotEqual(nxt["results"][0]["id"], r["results"][0]["id"])

    def test_files_are_reread_when_they_change(self):
        self.assertEqual(self.m.search("xylophone")["results"], [])
        p = os.path.join(self.root, "projects", "beta", "DECISIONS.md")
        with open(p, "a", encoding="utf-8") as f:
            f.write("- D2 2026-01-12 · Use the xylophone theme for the docs · 「xylophone で」\n")
        self.assertEqual(self.m.search("xylophone")["results"][0]["id"], "beta:D2")

    def test_search_matches_a_record_by_its_keyword(self):
        table = Path(self.work, "keywords.tsv")
        table.write_text("alpha:D2\txylophone, 音響装置\n", encoding="utf-8")
        fallback = Path(self.work, "fallback.tsv")
        fallback.write_text("record\tkeywords\n", encoding="utf-8")
        flagged = Path(self.root, "state", "flagged.tsv")
        flagged.parent.mkdir(exist_ok=True)
        flagged.write_text(f"active\t{table}\t2026-01-10\n", encoding="utf-8")
        memory = Memory(dict(self.cfg, keywords=[str(fallback), str(table)]), "test")
        self.assertEqual(self.m.search("xylophone")["results"], [])
        record = self.m.read(["alpha:D2"])["records"][0]
        for query in ("xylophone", "音響装置"):
            with self.subTest(query=query):
                hit, = memory.search(query)["results"]
                self.assertEqual(hit["id"], record["id"])
                self.assertEqual(hit["snippet"], record["snippet"])

    def test_search_rereads_an_edited_keywords_table(self):
        table = Path(self.work, "keywords.tsv")
        table.write_text("alpha:D2\txylophone\n", encoding="utf-8")
        config = dict(self.cfg, keywords=[str(table)])
        memory = Memory(config, "test")
        self.assertEqual([r["id"] for r in memory.search("xylophone")["results"]], ["alpha:D2"])
        self.assertTrue(Path(memory._cache_file()).is_file())
        fresh = Memory(config, "test")
        with mock.patch.object(Memory, "_save_disk", side_effect=AssertionError("rewrote the cache")), \
                mock.patch("research_mem.core.term_counts", wraps=term_counts) as count:
            fresh.refresh()
            count.assert_not_called()
            self.assertEqual(fresh.search("xylophone")["results"][0]["id"], "alpha:D2")
            count.assert_called_once_with("xylophone")

        table.write_text("alpha:D2\tthermograph\n", encoding="utf-8")
        for instance in (Memory(config, "test"), memory):
            self.assertEqual(instance.search("xylophone")["results"], [])
            self.assertEqual([r["id"] for r in instance.search("thermograph")["results"]], ["alpha:D2"])

    def test_existing_records_keep_their_keywords_table_and_accept_short_ids(self):
        first, second = Path(self.work, "keywords.tsv"), Path(self.work, "shared.tsv")
        first.write_text("alpha:D2\tcalorimeter\n", encoding="utf-8")
        second.write_text("# shared keywords\nskill:jobs\twork scheduling", encoding="utf-8")
        memory = Memory(dict(self.cfg, keywords=[str(first), str(second)]), "test")
        writer = Writer(memory)

        for given, rid, word in (("alpha:S1", "alpha:S1", "gyroscope"),
                                 ("skill:jobs", "global:skill:jobs", "pendulum"),
                                 ("knowledge:tools/mdtool", "global:knowledge-index:tools/mdtool", "oscilloscope")):
            with self.subTest(given=given):
                self.assertEqual(memory.search(word)["results"], [])
                writer.add_keywords(given, word)
                self.assertEqual([r["id"] for r in memory.search(word)["results"]], [rid])
        writer.add_keywords("global:skill:jobs", "PENDULUM, work scheduling")
        self.assertEqual(second.read_text(encoding="utf-8"), "# shared keywords\nskill:jobs\twork scheduling, pendulum")
        self.assertEqual(first.read_text(encoding="utf-8"), "alpha:D2\tcalorimeter\nalpha:S1\tgyroscope\n"
                         "global:knowledge-index:tools/mdtool\toscilloscope\n")

    def test_search_keyword_counts_follow_the_combined_text_tokenizer(self):
        for body, keyword in (("角度", "ひらがな"), ("ひらがな", "角度"), ("ひらがな", "ひらがな"),
                              ("angle angle", "angle spring")):
            with self.subTest(body=body, keyword=keyword):
                records = {"alpha:D2": {"title": "", "text": body}}
                index = self.m._build_index(records, {"alpha:D2": {keyword: keyword}})
                self.assertEqual(index.docs["alpha:D2"], term_counts(body + "\n" + keyword))

    def test_search_results_are_the_same_with_an_empty_keywords_table(self):
        table = Path(self.work, "keywords.tsv")
        table.write_text("record\tkeywords\n", encoding="utf-8")
        memory = Memory(dict(self.cfg, keywords=str(table)), "test")
        for query in ("角度拘束", "alpha:D2", "restrained MD"):
            with self.subTest(query=query):
                expected = self.m.search(query)
                self.assertTrue(expected["results"])
                self.assertEqual(memory.search(query), expected)

    def test_excluded_paths_are_invisible(self):
        cfg = dict(self.cfg, exclude_paths=[os.path.join(self.root, "projects", "alpha")])
        m = Memory(cfg, "test")
        self.assertFalse(any(h["project"] == "alpha" for h in m.search("角度拘束")["results"]))
        self.assertEqual(m.read(["alpha:S1"])["missing"], ["alpha:S1"])

    def test_harness_restricted_files_are_hidden_and_reread(self):
        log = os.path.join(self.root, "projects", "alpha", "LOG.md")
        self.assertTrue(any(h["kind"] == "incident" for h in self.m.search("job script log repo root")["results"]))
        os.makedirs(os.path.join(self.root, "state"), exist_ok=True)
        with open(os.path.join(self.root, "state", "flagged.tsv"), "w", encoding="utf-8") as f:
            f.write("# marks\nstate\tpath\tflagged\nactive\t%s\t2026-01-10\ncleared\t%s\t2026-01-10\n"
                    % (log, os.path.join(self.root, "projects", "alpha", "DECISIONS.md")))
        self.assertFalse(any(h["kind"] == "incident" for h in self.m.search("job script log repo root")["results"]))
        self.assertEqual(self.m.search("alpha:D2")["results"][0]["id"], "alpha:D2")        # cleared stays readable
        os.makedirs(os.path.join(self.root, "hooks"), exist_ok=True)
        notes = os.path.join(self.root, "projects", "beta", "notes.md")
        with open(notes, "w", encoding="utf-8") as f:
            f.write("## secret\nzzqx unpublished result\n")
        cfg = dict(self.cfg, sources=self.cfg["sources"] + [{"type": "markdown", "root": os.path.dirname(notes), "name": "b"}])
        m = Memory(cfg, "test")
        self.assertEqual(len(m.search("zzqx")["results"]), 1)
        with open(os.path.join(self.root, "hooks", "zones.tsv"), "w", encoding="utf-8") as f:
            f.write("# worker-only roots\n%s\n" % os.path.dirname(notes))
        self.assertEqual(m.search("zzqx")["results"], [])
        self.assertEqual(m.search("beta:S1")["results"][0]["id"], "beta:S1")             # AGENTS.md of a zone stays

    # --- read -------------------------------------------------------------------------------------
    def test_read_with_history(self):
        r = self.m.read(["alpha:D1", "nope:D9"], history=True)
        rec = r["records"][0]
        self.assertEqual(rec["status"], "superseded")
        self.assertEqual(rec["history"]["chain"][-1]["id"], "alpha:D3")
        self.assertEqual(r["missing"], ["nope:D9"])
        d3 = self.m.read(["alpha:D3"], history=True)["records"][0]
        self.assertEqual([x["id"] for x in d3["history"]["replaces"]], ["alpha:D1"])

    # --- record, review ------------------------------------------------------------------------------
    def test_record_is_idempotent_by_key_and_shows_related_records(self):
        a = self.m.record("beta", "knowhow", "Restrained MD logs", "Write the restrained MD logs to the dated dir.",
                          key="k1")
        self.assertTrue(a["created"])
        self.assertTrue(os.path.exists(a["path"]))
        b = self.m.record("beta", "knowhow", "Restrained MD logs", "Write the restrained MD logs to the dated dir.",
                          key="k1")
        self.assertEqual((b["id"], b["created"]), (a["id"], False))
        with self.assertRaises(MemoryError_):
            self.m.record("beta", "knowhow", "Restrained MD logs", "Something else.", key="k1")
        self.assertTrue(any(x["project"] == "alpha" for x in a.get("related_elsewhere", [])))
        self.assertEqual(self.m.search("restrained MD logs dated", projects=["beta"])["results"][0]["id"], a["id"])

    def test_record_rejects_bad_input(self):
        with self.assertRaises(MemoryError_):
            self.m.record("beta", "opinion", "t", "b")
        with self.assertRaises(MemoryError_):
            self.m.record("beta", "note", "two\nlines", "b")
        with self.assertRaises(MemoryError_):
            self.m.record("ghost", "note", "t", "b")
        with self.assertRaises(MemoryError_):
            self.m.record("beta", "note", "t", "b", supersedes="beta:nothing")

    def test_supersedes_between_store_records(self):
        a = self.m.record("alpha", "knowhow", "Timestep for restrained runs", "Use 2 fs.")
        b = self.m.record("alpha", "knowhow", "Timestep for restrained runs", "Use 1 fs with SHAKE off.",
                          supersedes=a["id"])
        old = self.m.read([a["id"]], history=True)["records"][0]
        self.assertEqual(old["status"], "superseded")
        self.assertEqual(old["history"]["chain"][-1]["id"], b["id"])

    def test_rules_are_candidates_until_the_owner_reviews_them(self):
        r = self.m.record("", "rule", "Name jobs by date only", "Job names must not reveal the research.")
        self.assertEqual(self.m.read([r["id"]])["records"][0]["status"], "candidate")
        rules = lambda: [x["id"] for x in self.m.search("job names by date", projects=["beta"], kinds=["rule"])["results"]]
        self.assertNotIn(r["id"], rules())
        rec = self.m.records[r["id"]]
        from research_mem.store import sha
        self.m.store.review(r["id"], "active", "global", sha(rec["title"] + "\n" + rec["text"]), "ok")
        self.assertEqual(self.m.read([r["id"]])["records"][0]["status"], "active")
        self.assertIn(r["id"], rules())

    def test_a_trial_reaches_only_the_project_it_names(self):
        r = self.m.record("", "rule", "Date-only job names", "Job names must not reveal the research.")
        rev = self.m.read([r["id"]])["records"][0]["revision"]
        self.m.store.review(r["id"], "trial", "project:beta", rev, "try on beta")
        rules = lambda p: [x["id"] for x in self.m.search("job names research", projects=[p], kinds=["rule"],
                                                          statuses=["active", "trial"])["results"]]
        self.assertIn(r["id"], rules("beta"))
        self.assertNotIn(r["id"], rules("alpha"))

    def test_hand_edit_after_review_needs_review_again(self):
        r = self.m.record("", "rule", "Check free nodes", "Check the free nodes first.")
        rec = self.m.read([r["id"]])["records"][0]
        self.m.store.review(r["id"], "active", "global", rec["revision"], "ok")
        with open(r["path"], "a", encoding="utf-8") as f:
            f.write("Also on weekends.\n")
        self.assertEqual(self.m.read([r["id"]])["records"][0]["status"], "needs-review")

    def test_results_stay_under_the_size_cap(self):
        for i in range(30):
            self.m.record("beta", "note", "Long note %d" % i, "restrained MD " + "x" * 3000)
        out = self.m.read([r for r in self.m.records if r.startswith("beta:n-")] + ["alpha:S1"])
        self.assertLess(len(json.dumps(out, ensure_ascii=False)), 13000)
        self.assertIn("truncated", out)

    def test_incremental_cache_writes_only_changed_file_and_recovers_corruption(self):
        root = Path(self.work, "inc_notes")
        root.mkdir()
        for i in range(8):
            (root / f"doc_{i}.md").write_text(f"## Sec {i}\nword_{i} common_token\n", encoding="utf-8")
        cfg = dict(self.cfg, sources=[{"type": "markdown", "root": str(root)}])
        Memory(cfg).search("common_token")
        manifest = Path(Memory(cfg)._cache_file())
        fdir = Path(Memory(cfg)._files_cache_dir())
        tdir = Path(Memory(cfg)._terms_cache_dir())
        snap_m = manifest.stat().st_ino
        snap_f = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns) for p in fdir.glob("*.json")}
        snap_t = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns) for p in tdir.glob("*.json")}
        self.assertEqual(len(snap_f), 8)
        self.assertEqual(len(snap_t), 8)

        (root / "doc_3.md").write_text("## Sec 3\nupdated_unique_3 common_token\n", encoding="utf-8")
        self.assertEqual(Memory(cfg).search("updated_unique_3")["total"], 1)
        self.assertEqual(manifest.stat().st_ino, snap_m)
        changed_f = [p.name for p in fdir.glob("*.json") if (p.stat().st_ino, p.stat().st_mtime_ns) != snap_f.get(p.name)]
        changed_t = [p.name for p in tdir.glob("*.json") if (p.stat().st_ino, p.stat().st_mtime_ns) != snap_t.get(p.name)]
        self.assertEqual(len(changed_f), 1)
        self.assertEqual(changed_f, changed_t)

        # Partial / corrupt files on disk are re-parsed and re-counted cleanly.
        (fdir / changed_f[0]).write_text("{truncated", encoding="utf-8")
        (tdir / changed_t[0]).write_text("{truncated", encoding="utf-8")
        with tempfile.TemporaryDirectory(dir=self.work) as empty:
            cold = Memory(cfg, state_dir=empty).search("updated_unique_3")
        self.assertEqual(Memory(cfg).search("updated_unique_3"), cold)

    def test_concurrent_refresh_and_search_keep_cache_consistent(self):
        from concurrent.futures import ThreadPoolExecutor
        from research_mem.writer import write
        root = Path(self.work, "conc_notes")
        root.mkdir()
        for i in range(10):
            write(str(root / f"f_{i}.md"), f"## T{i}\nalpha_{i} shared_term\n")
        cfg = dict(self.cfg, sources=[{"type": "markdown", "root": str(root)}])

        def atomic_worker(i):
            if i % 2 == 0:
                write(str(root / f"f_{i % 10}.md"), f"## T{i}\nbeta_{i} shared_term\n")
            return Memory(cfg).search("shared_term")["total"]

        with ThreadPoolExecutor(max_workers=6) as pool:
            totals = list(pool.map(atomic_worker, range(12)))
        self.assertEqual(totals, [10] * 12)

        def inplace_worker(i):
            if i % 2 == 0:
                (root / f"f_{i % 10}.md").write_text(f"## T{i}\ngamma_{i} shared_term\n", encoding="utf-8")
            return Memory(cfg).search("shared_term")["total"]

        with ThreadPoolExecutor(max_workers=6) as pool:
            inplace_totals = list(pool.map(inplace_worker, range(12)))
        self.assertTrue(all(1 <= t <= 10 for t in inplace_totals))
        with tempfile.TemporaryDirectory(dir=self.work) as empty:
            expected = Memory(cfg, state_dir=empty).search("shared_term")
        self.assertEqual(Memory(cfg).search("shared_term"), expected)

    def test_cache_dir_and_env_override_leave_state_dir_clean(self):
        from research_mem.index import index_path
        cfg_file = Path(self.work, "config.json")
        state = Path(self.work, "only_state")
        rel_cache = Path(self.work, "rel_cache")
        env_cache = Path(self.work, "env_cache")
        cfg = dict(self.cfg, state_dir=str(state), cache_dir="rel_cache")
        cfg_file.write_text(json.dumps(cfg), encoding="utf-8")

        m1 = Memory(cfg, str(cfg_file))
        self.assertEqual(Path(m1.cache_dir), rel_cache)
        self.assertEqual(Path(index_path(m1)).parent, rel_cache)
        m1.search("角度拘束")
        self.assertTrue((rel_cache / f"cache-v{m1._cache_meta()[0]}.json").is_file())
        self.assertFalse(state.exists())
        lm1 = m1.light()
        self.assertEqual(Path(lm1.cache_dir), rel_cache / "light")

        with mock.patch.dict(os.environ, {"RESEARCH_MEM_CACHE_DIR": str(env_cache)}):
            m2 = Memory(cfg, str(cfg_file))
            self.assertEqual(Path(m2.cache_dir), env_cache)
            self.assertEqual(Path(index_path(m2)).parent, env_cache)
            m2.search("角度拘束")
            self.assertTrue((env_cache / f"cache-v{m2._cache_meta()[0]}.json").is_file())


class PlainMarkdownSources(unittest.TestCase):
    def test_a_project_and_a_notes_folder_without_a_harness(self):
        work = tempfile.mkdtemp(prefix="researchmem_p_")
        self.addCleanup(shutil.rmtree, work)
        proj = os.path.join(work, "site")
        notes = os.path.join(work, "notes")
        os.makedirs(proj)
        os.makedirs(notes)
        with open(os.path.join(proj, "DECISIONS.md"), "w", encoding="utf-8") as f:
            f.write("# site\n\n## build\nD1 2026-02-01 · Build with the static generator · 「static で」\n")
        with open(os.path.join(notes, "deploy.md"), "w", encoding="utf-8") as f:
            f.write("# deploy\n\n## rollback\nKeep the previous build for one day.\n")
        m = Memory({"store": os.path.join(work, "store"), "state_dir": os.path.join(work, "state"),
                    "language": "ja", "sources": [{"type": "project", "name": "site", "root": proj, "aliases": ["web"]},
                                {"type": "markdown", "root": notes, "name": "notes"}]}, "test")
        self.assertEqual(m.search("static generator", projects=["web"])["results"][0]["id"], "site:D1")
        self.assertEqual(m.search("rollback previous build")["results"][0]["id"], "notes:deploy:rollback")


if __name__ == "__main__":
    unittest.main()
