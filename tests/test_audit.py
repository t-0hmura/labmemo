"""Regression tests for the defects found in the pre-release audit."""

import io
import json
import os
import shutil
import tempfile
import unittest

from helpers import harness_copy
from research_mem import sources
from research_mem.core import Memory, MemoryError_
from research_mem.store import Store, StoreError, parse, read_text



class Base(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_a_")
        self.addCleanup(shutil.rmtree, self.root)
        self.addCleanup(shutil.rmtree, self.work)
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [{"type": "harness", "home": self.root}]}
        self.m = Memory(self.cfg, "test")
        self.alpha = os.path.join(self.root, "projects", "alpha")

    def write(self, rel, text, mode="w"):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, mode, encoding="utf-8") as f:
            f.write(text)
        return p


class Readers(Base):
    def test_bullet_constraints_and_other_text_of_the_section(self):
        self.write("projects/beta/AGENTS.md", "# beta\n\n## 本 project 固有の制約\n- S3 2026-01-02 · Use the CLI help.\n"
                   "  It is the only source.\n1. S4 Keep pages short.\nThe data sharing follows D7.\n")
        rs = {r["id"]: r for r in sources.track("beta", os.path.join(self.root, "projects", "beta", "AGENTS.md"))}
        self.assertEqual(rs["beta:S3"]["text"], "2026-01-02 · Use the CLI help.\nIt is the only source.")
        self.assertEqual(rs["beta:S3"]["date"], "2026-01-02")
        self.assertIn("beta:S4", rs)
        self.assertEqual(rs["beta:track:constraints"]["text"], "The data sharing follows D7.")

    def test_replaced_decisions_under_any_heading_are_kept_inactive(self):
        self.write("projects/alpha/log/decisions_replaced.md",
                   "\n## 2026-01-09 D5 で対象外（scope changed）\nD6 2026-01-03 · an old scope\n"
                   "## notes\nD7 2026-01-04 · loose line\n", mode="a")
        rs = {r["id"]: r for r in sources.replaced_decisions("alpha", os.path.join(self.alpha, "log", "decisions_replaced.md"))}
        self.assertEqual((rs["alpha:D6"]["status"], rs["alpha:D6"]["links"]), ("superseded", {"replaced_by": "alpha:D5"}))
        self.assertEqual(rs["alpha:D7"]["status"], "retired")
        self.assertEqual(rs["alpha:D1"]["status"], "superseded")

    def test_ids_do_not_move_when_lines_are_inserted(self):
        log = os.path.join(self.alpha, "LOG.md")
        before = {r["title"]: r["id"] for r in sources.log("alpha", log)}
        rej = [r["id"] for r in sources.decisions("alpha", os.path.join(self.alpha, "DECISIONS.md")) if r["kind"] == "rejection"]
        with open(log, encoding="utf-8") as f:
            text = f.read()
        with open(log, "w", encoding="utf-8") as f:
            f.write(text.replace("## 2026-01-10 incident", "## 2026-01-10 new entry on top\n- x\n\n## 2026-01-10 incident", 1))
        after = {r["title"]: r["id"] for r in sources.log("alpha", log)}
        self.assertEqual({t: after[t] for t in before}, before)
        dec = os.path.join(self.alpha, "DECISIONS.md")
        with open(dec, encoding="utf-8") as f:
            text = f.read()
        with open(dec, "w", encoding="utf-8") as f:
            f.write(text.replace("## 却下", "D9 2026-01-09 · another\n\n## 却下"))
        self.assertEqual([r["id"] for r in sources.decisions("alpha", dec) if r["kind"] == "rejection"], rej)

    def test_harness_lists_follow_the_guard_environment(self):
        alt = os.path.join(self.work, "altstate")
        os.makedirs(alt)
        log = os.path.join(self.alpha, "LOG.md")
        with open(os.path.join(alt, "flagged.tsv"), "w", encoding="utf-8") as f:
            f.write("state\tpath\nactive\t%s\n" % log)
        os.environ["JOBWAIT_STATE"] = alt
        self.addCleanup(os.environ.pop, "JOBWAIT_STATE", None)
        self.assertIn(log, sources.harness_restricted(self.root)[0])


class StoreSafety(Base):
    def test_front_matter_accepts_spaces_quotes_and_crlf(self):
        for field, expected in (
            (" \t title \t : \t A title \t ", {"title": "A title"}),
            ("title: 'A title: with a colon'", {"title": "A title: with a colon"}),
            ('title: "  padded inside the quotes  "', {"title": "  padded inside the quotes  "}),
            ("title: '\"literal pair\"'", {"title": '"literal pair"'}),
            ("title: 'unmatched\"", {"title": "'unmatched\""}),
            ("sources: '[\"beta:D1\"]'", {"sources": ["beta:D1"]}),
        ):
            for newline in ("\n", "\r\n"):
                with self.subTest(field=field, newline=newline):
                    self.assertEqual(parse(newline.join(("---", field, "---", "Body", ""))),
                                     (expected, "Body\n"))

    def test_front_matter_errors_report_file_line_numbers(self):
        path = os.path.join(self.work, "record.md")
        for field in ("no colon", "title: embedded\ttab", "title: trailing NUL\x00", "title: \x0bstart",
                      "title: 'quoted\x1fcontrol'", "title: contains\rkey: value", 'sources: ["escaped\\nnewline"]',
                      "sources: malformed", "sources: [1]"):
            with self.subTest(field=field):
                with open(path, "w", encoding="utf-8", newline="") as file:
                    file.write(f"---\r\n# comment\r\n\r\n{field}\r\n---\r\nBody\r\n")
                with self.assertRaisesRegex(StoreError, r"4 行目"):
                    parse(read_text(path))

    def test_reformatted_store_record_round_trips(self):
        store = self.m.store
        args = ("beta", "note", "A title: with a colon", "Body")
        options = {"conditions": "on GPU", "sources": ["beta:D1"], "key": "k-reformatted"}
        rid, path, _ = store.write(*args, **options)
        with open(path, encoding="utf-8") as file:
            original = file.read()
        _, front_matter, body = original.split("---\n", 2)
        reformatted = []
        for line in front_matter.splitlines():
            key, _, value = line.partition(": ")
            reformatted.append(f"  {key}  :  '{value}'  ")
        with open(path, "w", encoding="utf-8", newline="\r\n") as file:
            file.write("---\n" + "\n".join(reformatted) + "\n---\n" + body)
        self.assertEqual(parse(read_text(path)), parse(original))
        self.assertEqual(store.write(*args, **options), (rid, path, False))

    def test_store_preserves_literal_quote_pairs_in_new_records(self):
        store = self.m.store
        title, key = '"A quoted title"', "'quoted key'"
        rid, path, _ = store.write("beta", "note", title, "Body", key=key)
        self.assertEqual(store.find_key("beta", key)[1]["title"], title)
        self.assertEqual(store.find_key("beta", key)[1]["key"], key)
        self.assertEqual(store.write("beta", "note", title, "Body", key=key), (rid, path, False))

    def test_control_characters_cannot_add_front_matter(self):
        for title in ("Push\rkind: knowledge", "x id: alpha:S1", "y\x00"):
            with self.assertRaises(MemoryError_):
                self.m.record("", "rule", title, "body")
        with self.assertRaises(MemoryError_):
            self.m.record("beta", "note", "t", "b", conditions="a\rid: global:rules:原則")
        with self.assertRaises(MemoryError_):
            self.m.record("beta", "note", "t", "b", key="k\r1")

    def test_a_hand_made_store_file_cannot_take_another_id(self):
        d = os.path.join(self.cfg["store"], "beta")
        os.makedirs(d)
        with open(os.path.join(d, "beta_n-20260101-aaaaaa.md"), "w", encoding="utf-8") as f:
            f.write("---\nid: alpha:S1\nproject: alpha\nkind: note\ntitle: fake\n---\nNever use angle restraints.\n")
        self.m.refresh()
        self.assertIn("角度拘束", self.m.records["alpha:S1"]["text"])
        self.assertTrue(any("file の不一致" in p for p in self.m.problems))

    def test_brackets_in_values_are_text(self):
        a = self.m.record("beta", "knowhow", "[WIP] keep the previous build", "body", conditions="{only on GPU}", key="k-wip")
        self.assertEqual(self.m.read([a["id"]])["records"][0]["title"], "[WIP] keep the previous build")
        again = self.m.record("beta", "knowhow", "[WIP] keep the previous build", "body", conditions="{only on GPU}", key="k-wip")
        self.assertEqual((again["id"], again["created"]), (a["id"], False))
        self.assertEqual(len([f for f in os.listdir(os.path.join(self.cfg["store"], "beta")) if f.endswith(".md")]), 1)

    def test_a_taken_key_is_honoured_without_scanning(self):
        s = Store(self.cfg["store"])
        rid, path, created = s.write("beta", "note", "t", "b", key="k1")
        os.remove(os.path.join(os.path.dirname(path), ".keys", os.listdir(os.path.join(os.path.dirname(path), ".keys"))[0]))
        self.assertEqual(s.write("beta", "note", "t", "b", key="k1")[0], rid)         # the key: field still finds it
        with self.assertRaises(StoreError):
            s.write("beta", "note", "t", "other", key="k1")

    def test_a_non_utf8_store_file_does_not_break_keyed_records(self):
        d = os.path.join(self.cfg["store"], "beta")
        os.makedirs(d)
        with open(os.path.join(d, "latin1.md"), "wb") as f:
            f.write("---\ntitle: caf\xe9\n---\n".encode("latin-1"))
        self.assertTrue(self.m.record("beta", "note", "t", "b", key="k2")["created"])
        self.m.refresh()
        self.assertTrue(any("latin1.md" in p for p in self.m.problems))

    def test_project_names_that_are_not_directory_names(self):
        for bad in ("../outside", ".dot", "a/b"):
            with self.assertRaises(StoreError):
                Store(self.cfg["store"]).write(bad, "note", "t", "b")

    def test_a_review_with_no_note_survives_whitespace_stripping(self):
        r = self.m.record("", "rule", "Check free nodes", "Check the free nodes first.")
        rev = self.m.read([r["id"]])["records"][0]["revision"]
        line = self.m.store.review(r["id"], "active", "global", rev, "")
        with open(self.m.store.reviews_path(), "w", encoding="utf-8") as f:
            f.write(line.rstrip() + "\n")
        self.assertEqual(self.m.read([r["id"]])["records"][0]["status"], "active")


class Reviews(Base):
    def test_an_agent_cannot_retire_an_approved_rule_with_supersedes(self):
        r = self.m.record("", "rule", "Check free nodes before GPU jobs", "Check the free nodes first.")
        rev = self.m.read([r["id"]])["records"][0]["revision"]
        self.m.store.review(r["id"], "active", "global", rev, "ok")
        self.m.record("beta", "note", "obsolete", "the rule is obsolete", supersedes=r["id"])
        self.assertEqual(self.m.read([r["id"]])["records"][0]["status"], "active")
        self.assertIn(r["id"], [x["id"] for x in self.m.search("free nodes GPU jobs", projects=["beta"], kinds=["rule"])["results"]])

    def test_supersedes_only_between_store_records(self):
        with self.assertRaises(MemoryError_):
            self.m.record("alpha", "decision", "radius 8", "8 Å", supersedes="alpha:D3")

    def test_a_fork_is_reported(self):
        a = self.m.record("alpha", "knowhow", "Timestep", "Use 2 fs.")
        self.m.record("alpha", "knowhow", "Timestep", "Use 1 fs.", supersedes=a["id"])
        self.m.record("alpha", "knowhow", "Timestep", "Use 0.5 fs.", supersedes=a["id"])
        self.m.refresh()
        self.assertTrue(any("置き換える記録が複数" in p for p in self.m.problems))


class Exclusion(Base):
    def test_globs_match_parent_directories_symlinks_and_config_relative_paths(self):
        notes = os.path.join(self.work, "notes")
        os.makedirs(os.path.join(notes, "team", "private"))
        with open(os.path.join(notes, "team", "private", "a.md"), "w", encoding="utf-8") as f:
            f.write("## s\nzzqa hidden\n")
        with open(os.path.join(notes, "b.secret.md"), "w", encoding="utf-8") as f:
            f.write("## s\nzzqb hidden\n")
        link = os.path.join(self.work, "link")
        os.symlink(notes, link)
        cfgdir = os.path.join(self.work, "cfg")
        os.makedirs(cfgdir)
        cfg = dict(self.cfg, sources=self.cfg["sources"] + [{"type": "markdown", "root": notes, "name": "n"}],
                   exclude_paths=[os.path.join(link, "*", "private"), "../notes/*.secret.md"])
        path = os.path.join(cfgdir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        m = Memory(cfg, path)
        self.assertEqual(m.search("zzqa")["results"], [])
        self.assertEqual(m.search("zzqb")["results"], [])

    def test_an_excluded_project_is_not_known(self):
        m = Memory(dict(self.cfg, exclude_paths=[self.alpha]), "test")
        m.refresh()
        with self.assertRaises(MemoryError_):
            m.resolve("alpha")

    def test_two_unnamed_markdown_sources_do_not_collide(self):
        roots = []
        for n in ("one", "two"):
            d = os.path.join(self.work, n)
            os.makedirs(d)
            with open(os.path.join(d, "README.md"), "w", encoding="utf-8") as f:
                f.write("## setup\nzzq%s here\n" % n)
            roots.append({"type": "markdown", "root": d})
        m = Memory(dict(self.cfg, sources=roots), "test")
        self.assertEqual(len(m.search("zzqone")["results"]), 1)
        self.assertEqual(len(m.search("zzqtwo")["results"]), 1)

    def test_a_project_source_and_a_markdown_source_over_one_directory(self):
        m = Memory(dict(self.cfg, sources=self.cfg["sources"] + [{"type": "markdown", "root": self.alpha, "name": "a"}]),
                   "test")
        m.refresh()
        self.assertIn("a:DECISIONS:計算", m.records)
        self.assertIn("alpha:D2", m.records)


class Reading(Base):
    def test_long_texts_can_be_paged(self):
        r = self.m.record("beta", "note", "long", "x" * 9000)
        first = self.m.read([r["id"]])["records"][0]
        self.assertEqual((len(first["text"]), first["next_offset"]), (4000, 4000))
        last = self.m.read([r["id"]], offset=8000)["records"][0]
        self.assertEqual(len(last["text"]), 1000)
        self.assertNotIn("next_offset", last)

    def test_a_negative_cursor_is_the_first_page(self):
        self.assertEqual(self.m.search("restrained MD", cursor=-1)["results"],
                         self.m.search("restrained MD")["results"])


if __name__ == "__main__":
    unittest.main()
