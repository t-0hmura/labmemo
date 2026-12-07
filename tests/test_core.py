import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import patch

from helpers import harness_copy
from memo_cross.core import OUT_MAX, Memory, MemoryError_
from memo_cross.text import complete_excerpt, term_counts, units
from memo_cross.writer import Writer


class CoreOnFixture(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="memocross_w_")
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

    # --- recall -----------------------------------------------------------------------------------
    def test_recall_gives_state_and_constraints_and_only_matching_rules(self):
        r = self.m.recall("alpha", task="submit the GPU job for the restrained MD")
        self.assertEqual(r["project"], "alpha")
        self.assertEqual(r["domains"], ["研究"])
        self.assertTrue(any(x["title"] == "現状" for x in r["state"]))
        self.assertEqual(sorted(x["id"] for x in r["constraints"]), ["alpha:S1", "alpha:S2"])
        self.assertTrue(any("free nodes" in x["snippet"] for x in r["rules"]))

    def test_recall_without_task_shows_no_rules(self):
        r = self.m.recall("alpha")
        self.assertNotIn("rules", r)
        self.assertNotIn("decisions", r)
        self.assertEqual(r["skills"], [])

    def test_recall_ranks_at_most_three_skills_and_search_finds_the_shared_records(self):
        for skill in ["diagram-review", "figures", "layouts", "panel-review"]:
            path = Path(self.root, "skills", skill, "SKILL.md")
            path.parent.mkdir()
            path.write_text("---\ndescription: Render a diagram with a clear figure layout.\n---\n"
                            "# Design\n\n## Drawing\nUse arrows to show relationships.\n", encoding="utf-8")
        result = self.m.recall("beta", task="use diagram-review to render an explanatory figure")
        self.assertEqual(len(result["skills"]), 3)
        self.assertEqual(result["skills"][0]["id"], "global:skill:diagram-review")
        self.assertTrue(all(r["kind"] == "skill" and r["scope"] == "global" for r in result["skills"]))
        self.assertFalse(any(r["kind"] == "skill" for r in result["rules"]))
        results = self.m.search("render diagram", projects=["beta"], kinds=["skill"])["results"]
        self.assertEqual(len(results), 4)
        self.assertEqual(self.m.recall("beta", task="restart the routing service")["skills"], [])
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), OUT_MAX)

    def test_research_rules_stay_out_of_a_non_research_project(self):
        r = self.m.recall("beta", task="submit the GPU job")
        self.assertFalse(any(x["scope"].startswith("domain:") for x in r["rules"]))

    def test_recall_counts_other_projects_without_showing_them(self):
        r = self.m.recall("beta", task="restrained MD wild type")
        self.assertIn("elsewhere", r)
        self.assertFalse(any(x["project"] == "alpha" for k in ("state", "constraints", "rules", "decisions")
                             for x in r.get(k, [])))

    def test_recall_needs_a_project(self):
        with self.assertRaises(MemoryError_):
            self.m.recall(None, path=self.work)

    def test_recall_returns_complete_decisions_and_constraints_when_they_fit(self):
        action = ("For a frostlock release, double-check the current project scope and read the dispatch "
                  "instructions before sharing any material with outside reviewers. Record the delivery in "
                  "the work log once they confirm they received it.")
        alpha = os.path.join(self.root, "projects", "alpha")
        with open(os.path.join(alpha, "DECISIONS.md"), "a", encoding="utf-8") as f:
            f.write("\nD99 2026-01-10 · " + action + "\n")
        with open(os.path.join(alpha, "AGENTS.md"), "a", encoding="utf-8") as f:
            f.write("\n## 本 project 固有の制約\nS99 " + action + "\n")
        recalled = self.m.recall("alpha", task="frostlock release")
        self.assertEqual(recalled["decisions"][0]["snippet"], action)
        self.assertEqual(recalled["constraints"][-1]["snippet"], action)
        self.assertLessEqual(len(json.dumps(recalled, ensure_ascii=False)), OUT_MAX)
        self.assertNotEqual(self.m.search("alpha:D99")["results"][0]["snippet"], action)

    def test_recall_counts_the_truncation_notice_in_its_budget(self):
        with patch("memo_cross.core.OUT_MAX", 1000):
            out = self.m.recall("alpha", task="submit the GPU job for the restrained MD")
        self.assertIn("truncated", out)
        self.assertLessEqual(len(json.dumps(out, ensure_ascii=False)), 1000)

    def test_complete_excerpt_fits_matched_sentences_and_counts_json_escapes(self):
        action = 'Use "widest" for the rim. Save the map.'
        text = "This earlier sentence has unrelated information. " + action + " This later sentence is also irrelevant."
        expected = "…" + action + "…"
        budget = len(json.dumps(expected, ensure_ascii=False))
        self.assertEqual(complete_excerpt(text, set(units("widest")), budget), expected)
        self.assertEqual(complete_excerpt(text, set(units("widest")), budget - 1),
                         '…Use "widest" for the rim.…')
        self.assertIsNone(complete_excerpt(text, set(units("widest")), 8))

    def test_complete_excerpt_preserves_japanese_and_inline_code(self):
        action = "転記には`候補。確定`を使う。"
        text = "途中の説明を先にまとめて書く。" + action + "続きを別の資料に長く書く。"
        self.assertEqual(complete_excerpt(text, set(units("転記")), len(action) + 4), "…" + action + "…")

    def test_complete_excerpt_prefers_a_matching_sentence_that_fits(self):
        action = "Check the frostlock before sending the file."
        text = "Frostlock " + "description " * 25 + "continues here. " + action
        self.assertEqual(complete_excerpt(text, {"frostlock"}, len(action) + 3), "…" + action)

    def test_complete_excerpt_can_omit_a_trailing_decision_quote(self):
        action = "Preserve the original reference. Read its current use first."
        text = action + " · 「" + "Background " * 100 + "」"
        self.assertEqual(complete_excerpt(text, {"reference"}, len(action) + 3, decision=True), action + "…")

    # --- search -----------------------------------------------------------------------------------
    def test_japanese_search_across_projects(self):
        hits = self.m.search("角度拘束")["results"]
        self.assertEqual(hits[0]["id"], "alpha:S1")

    def test_exact_id_comes_first(self):
        self.assertEqual(self.m.search("alpha:D2")["results"][0]["id"], "alpha:D2")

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
        self.assertEqual(memory.recall("alpha", task="xylophone"), self.m.recall("alpha", task="xylophone"))

    def test_search_rereads_an_edited_keywords_table(self):
        table = Path(self.work, "keywords.tsv")
        table.write_text("alpha:D2\txylophone\n", encoding="utf-8")
        config = dict(self.cfg, keywords=[str(table)])
        memory = Memory(config, "test")
        self.assertEqual([r["id"] for r in memory.search("xylophone")["results"]], ["alpha:D2"])
        self.assertTrue(Path(memory._cache_file()).is_file())
        fresh = Memory(config, "test")
        with mock.patch.object(Memory, "_save_disk", side_effect=AssertionError("rewrote the cache")), \
                mock.patch("memo_cross.core.term_counts", wraps=term_counts) as count:
            fresh.recall("alpha", task="xylophone")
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
        self.assertEqual(self.m.recall("beta", task="job names by date").get("rules", [])
                         and [x["id"] for x in self.m.recall("beta", task="job names by date")["rules"]
                              if x["id"] == r["id"]], [])
        rec = self.m.records[r["id"]]
        from memo_cross.store import sha
        self.m.store.review(r["id"], "active", "global", sha(rec["title"] + "\n" + rec["text"]), "ok")
        self.assertEqual(self.m.read([r["id"]])["records"][0]["status"], "active")
        self.assertIn(r["id"], [x["id"] for x in self.m.recall("beta", task="job names by date")["rules"]])

    def test_a_trial_reaches_only_the_project_it_names(self):
        r = self.m.record("", "rule", "Date-only job names", "Job names must not reveal the research.")
        rev = self.m.read([r["id"]])["records"][0]["revision"]
        self.m.store.review(r["id"], "trial", "project:beta", rev, "try on beta")
        self.assertIn(r["id"], [x["id"] for x in self.m.recall("beta", task="job names research")["rules"]])
        self.assertNotIn(r["id"], [x["id"] for x in self.m.recall("alpha", task="job names research")["rules"]])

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


class PlainMarkdownSources(unittest.TestCase):
    def test_a_project_and_a_notes_folder_without_a_harness(self):
        work = tempfile.mkdtemp(prefix="memocross_p_")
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
