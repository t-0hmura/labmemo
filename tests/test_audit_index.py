"""Regression tests for parsing, discovery, the per-vault SQLite index, search and the reference graph."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from labmemo import db as db_mod
from labmemo import parse as parse_mod
from labmemo.cli import main as cli_main
from labmemo.config import ProjectSpec, atomic_write, load_workspace, locked_dir
from labmemo.db import MemoDB, prune_stale_dbs
from labmemo.parse import discover_candidate_files, parse_decisions_file, parse_log_file
from labmemo.hook import redact_secrets
from labmemo.setup import check_workspace
from labmemo.text import detect_secret, fts_query, split_lines, units
from labmemo.writer import Writer


class IndexCase(unittest.TestCase):
    """A personal vault with projects `mol-prep` and `solubility-qsar`, plus helpers to mount shared vaults."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = os.path.realpath(self._tmp.name)
        keys = ("LABMEMO_CONFIG", "LABMEMO_CACHE_DIR", "LABMEMO_WORKER", "LABMEMO_USER", "HOME")
        self._env = {k: os.environ.get(k) for k in keys}
        for k in keys:
            os.environ.pop(k, None)
        os.environ["HOME"] = os.path.join(self.base, "home")
        os.makedirs(os.environ["HOME"])
        self.cache = os.path.join(self.base, "cache")
        os.environ["LABMEMO_CACHE_DIR"] = self.cache
        self.cfg = os.path.join(self.base, "personal", "config.json")
        self.qsar = os.path.join(self.base, "work", "solubility-qsar")
        self.prep = os.path.join(self.base, "work", "mol-prep")
        os.makedirs(self.qsar)
        os.makedirs(self.prep)
        self.conf: dict = {"user": "alice", "projects": {"solubility-qsar": self.qsar, "mol-prep": self.prep}}

    def tearDown(self) -> None:
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def write(self, *parts: str, text: str) -> str:
        path = os.path.join(self.base, *parts)
        atomic_write(path, text)
        return path

    def workspace(self, **extra):
        self.conf.update(extra)
        atomic_write(self.cfg, json.dumps(self.conf))
        return load_workspace(self.cfg, cwd=self.qsar)

    def vault(self, name: str, *projects: str, isolated: bool = False, **conf) -> str:
        root = os.path.join(self.base, name)
        for p in projects:
            os.makedirs(os.path.join(root, p), exist_ok=True)
        body = {"projects": {p: p for p in projects}, "isolated": isolated, **conf}
        atomic_write(os.path.join(root, ".labmemo", "config.json"), json.dumps(body))
        self.conf.setdefault("spaces", {})[name] = {"path": root, "isolated": isolated}
        return root


class RelationParsingTests(IndexCase):
    def edges(self, body: str) -> set[tuple[str, str]]:
        p = self.write("work", "solubility-qsar", "DECISIONS.md", text=f"# d\n\n## P\n{body}\n")
        pf = parse_decisions_file("personal", "solubility-qsar", p)
        return {(e.rel, e.dst_id.split(":")[-1]) for e in pf.edges if e.rel in ("replaces", "corrects", "depends")}

    def test_prose_and_quotes_do_not_supersede(self) -> None:
        for body in (
            'D7 2026-12-20 · Use D4 dispersion, which replaces D3 for the conformers · "ok"',
            "D7 2026-12-20 · D3 を置き換えて D4 にする · 「はい」",
            'D7 2026-12-20 · Keep the scaffold split · "nothing replaces D1 yet"',
            'D7 2026-12-20 · Keep the split · "as noted · replaces D1 · fine"',
            "D7 2026-12-20 · D4 を使う · 「以前の案。D1 を置き換え。」",
            'D7 2026-12-20 · Use D4 dispersion (depends on pH range) · "ok"',
            'D7 2026-12-20 · Keep the split · "the old note said (rests on D1)"',
        ):
            self.assertEqual(self.edges(body), set(), body)

    def test_status_words_in_prose_do_not_retract(self) -> None:
        p = self.write(
            "work",
            "solubility-qsar",
            "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-20 · Skip rows marked [retracted] in the assay table · "yes"\n'
            'D2 2026-12-20 · Drop the batch · "drop" [retracted 2026-12-21: the [2+2] batch is fine]\n',
        )
        pf = parse_decisions_file("personal", "solubility-qsar", p)
        self.assertEqual([r.status for r in pf.records], ["active", "retracted"])

    def test_legacy_relations_in_their_position(self) -> None:
        self.assertEqual(self.edges("D7 2026-12-20 · D1・D2 を置き換え：【骨格分割】使う · 「はい」"), {("replaces", "D1"), ("replaces", "D2")})
        self.assertEqual(self.edges('D7 2026-12-20 · replaces D1, D2: use scaffolds · "ok"'), {("replaces", "D1"), ("replaces", "D2")})
        self.assertEqual(self.edges("D7 2026-12-20 · D1 を置き換え · 「前の案。D2 を置き換え。」"), {("replaces", "D1")})
        self.assertEqual(self.edges("D7 2026-12-20 · 【骨格分割】D1 を訂正：使う · 「はい」"), {("corrects", "D1")})
        self.assertEqual(self.edges('D7 2026-12-20 · [Split] replaces D1: use scaffolds · "ok"'), {("replaces", "D1")})
        self.assertEqual(self.edges('D7 2026-12-20 · Use scaffolds · replaces D1 · "ok"'), {("replaces", "D1")})
        self.assertEqual(self.edges("D7 2026-12-20 · 骨格分割を使う。 D1 を置き換え · 「はい」"), {("replaces", "D1")})
        self.assertEqual(self.edges("D7 2026-12-20 · 骨格分割を使う（D1・D2 を置き換え） · 「はい」"), {("replaces", "D1"), ("replaces", "D2")})
        self.assertEqual(self.edges("D7 2026-12-20 · 使う（前提：D1、mol-prep:D2） · 「はい」"), {("depends", "D1"), ("depends", "D2")})
        self.assertEqual(self.edges('D7 2026-12-20 · Use scaffolds · "ok"\n  - replaces: D1\n  - depends: D2'), {("replaces", "D1"), ("depends", "D2")})

    def test_partial_replacement_keeps_the_decision_active(self) -> None:
        texts = (
            "D2 の一部を置き換え：塩だけ除く · 「はい」",
            "塩だけ除く（D2 の (2) を置き換え） · 「はい」",
            "塩だけ除く。D2 の溶媒の指定を置き換える。 · 「はい」",
            'Strip salts only · replaces part of D2 · "ok"',
            'partly replaces D2: strip salts only · "ok"',
            "塩だけ除く · 「はい」\n  - replaces: D2 の一部",
            "塩だけ除く · 「はい」\n  - 訂正: D2 の (2)",
            'Strip salts only · "ok"\n  - replaces: part of D2',
            'Strip salts only · "ok"\n  - corrects: D2 (partially)',
        )
        for text in texts:
            self.write("work", "solubility-qsar", "DECISIONS.md", text=f'# d\n\n## P\nD2 2026-12-01 · Keep salts in water · "a"\nD7 2026-12-20 · {text}\n')
            with MemoDB(self.workspace()) as db, self.subTest(text=text):
                db.refresh()
                self.assertEqual(db.get_record("solubility-qsar:D2")["status"], "active")
                self.assertEqual([(r["id"], r["rel"]) for r in db.refs_of("solubility-qsar:D2")["incoming"]], [("solubility-qsar:D7", "mentions")])
                self.assertEqual({o["rel"] for o in db.refs_of("solubility-qsar:D7")["outgoing"]}, {"mentions"})
        # Whole decisions beside a part, and a project name that holds the word
        self.assertEqual(self.edges('D7 2026-12-20 · Strip salts · "ok"\n  - replaces: D1, D2 の一部'), {("replaces", "D1")})
        self.assertEqual(self.edges('D7 2026-12-20 · Strip salts · "ok"\n  - replaces: part-lib:D1 D2'), {("replaces", "D1"), ("replaces", "D2")})

    def test_entry_status_is_the_status_the_parser_gives(self) -> None:
        cases = {
            'Use scaffolds · "ok"': "active",
            "〔保留〕使う · 「はい」": "pending",
            "D1 を置き換え：〔保留〕使う · 「はい」": "pending",
            '[Pending] [Split] Use scaffolds · "ok"': "pending",
            '[Pending assays] Use scaffolds · "ok"': "active",
            'Use scaffolds · "ok" [retracted 2026-12-21: the [2+2] batch]': "retracted",
            'Use scaffolds · "they wrote [retracted]"': "active",
            "〔置き換え済み〕使う · 「はい」": "superseded",
        }
        for text, status in cases.items():
            p = self.write("work", "solubility-qsar", "DECISIONS.md", text=f"# d\n\n## P\nD7 2026-12-20 · {text}\n")
            with self.subTest(text=text):
                self.assertEqual(parse_mod.entry_status(text), status)
                self.assertEqual(parse_decisions_file("personal", "solubility-qsar", p).records[0].status, status)
                old = parse_decisions_file("personal", "solubility-qsar", p, archived_file=True).records[0].status
                self.assertEqual(old, "retracted" if status == "retracted" else "superseded")

    def test_only_a_newline_ends_a_line(self) -> None:
        for name, sep in (("U+2028", "\u2028"), ("U+2029", "\u2029"), ("U+0085", "\x85"), ("VT", "\x0b"), ("FF", "\x0c")):
            for eol in ("\n", "\r\n"):
                text = eol.join(
                    ("# d", "", "## P", 'D1 2026-12-01 · Keep salts · "a"',
                     f'D2 2026-12-02 · Report RMSE{sep}with the scaffold split · "yes{sep}please"', "  - depends: D1",
                     "  - evidence: Table 2", 'D3 2026-12-03 · Use DMSO · "b"', "")
                )
                path = os.path.join(self.qsar, "DECISIONS.md")
                with open(path, "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
                with self.subTest(separator=name, eol=eol):
                    recs = parse_decisions_file("personal", "solubility-qsar", path)
                    self.assertEqual([(r.id[-2:], r.line, r.end_line) for r in recs.records], [("D1", 4, 4), ("D2", 5, 7), ("D3", 8, 8)])
                    two = recs.records[1]
                    self.assertTrue("scaffold split" in two.body and two.body.endswith(f'"yes{sep}please"'))
                    self.assertEqual(two.evidence, "Table 2")
                    self.assertIn(("depends", "solubility-qsar:D1"), {(e.rel, e.dst_id) for e in recs.edges})
        self.assertEqual([split_lines(x) for x in ("", "a", "a\n", "a\n\n", "\n", "a\r\nb")], [[], ["a"], ["a"], ["a", ""], [""], ["a", "b"]])

    def test_unrelated_decision_stays_active(self) -> None:
        self.write(
            "work",
            "solubility-qsar",
            "DECISIONS.md",
            text='# d\n\n## P\nD3 2026-12-01 · Use DMSO stocks · "dmso"\nD9 2026-12-20 · Use D4 dispersion, which replaces D3 · "ok"\n',
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            self.assertEqual(db.get_record("solubility-qsar:D3")["status"], "active")

    def test_origin_of_a_promoted_decision_is_no_reference(self) -> None:
        p = self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD7 2026-12-20 · Use scaffolds · "ok"\n  - promoted_from: mol-prep:D5\n  - 昇格元: mol-prep:D6\n',
        )
        pf = parse_decisions_file("personal", "solubility-qsar", p)
        self.assertEqual([e for e in pf.edges if e.dst_id.split(":")[-1] in ("D5", "D6")], [])
        self.assertNotIn("mol-prep", pf.records[0].body)

    def test_held_decisions_are_listed_by_status(self) -> None:
        self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-01 · Keep salts · "a"\nD2 2026-12-02 · [Pending] Compare scalers first · "hold"\n',
        )
        self.workspace()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--config", self.cfg, "search", "scalers", "-k", "decision", "-s", "pending", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual([h["id"].split(":")[-1] for h in json.loads(out.getvalue())], ["D2"])

    def test_held_decisions_are_pending(self) -> None:
        self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-01 · Keep salts · "a"\n'
            "D2 2026-12-02 · 〔保留〕【骨格分割】D1 の代わりに使う · 「保留で」\n  - replaces: D1\n"
            'D3 2026-12-03 · [Pending] [Scaler choice] Compare scalers first · "hold"\n'
            'D4 2026-12-04 · replaces D1: 〔保留〕 Wait for the assay · "hold"\n'
            'D5 2026-12-05 · [Pending pKa values] Use measured ones · "ok"\n'
            'D6 2026-12-06 · 〔保留〕の決定は有効として扱わない規則にする · "ok"\n  - depends: D3\n',
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            rec = lambda n: db.get_record(f"solubility-qsar:D{n}")  # noqa: E731
            self.assertEqual([rec(n)["status"] for n in range(1, 6)], ["active", "pending", "pending", "pending", "active"])
            self.assertEqual((rec(2)["title"], rec(3)["title"]), ("骨格分割", "Scaler choice"))
            self.assertEqual({h["id"][-2:] for h in db.search("", kind="decision")} & {"D2", "D3", "D4"}, set())
            self.assertEqual(len(db.search("", kind="decision", status="pending")), 4)
            self.assertEqual(db.integrity_check()["superseded_citations"], [])

    def test_title_with_brackets(self) -> None:
        p = self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-20 · [Photochemical [2+2] ring closure] Exclude cyclobutanes · "yes"\n',
        )
        rec = parse_decisions_file("personal", "solubility-qsar", p).records[0]
        self.assertEqual(rec.title, "Photochemical [2+2] ring closure")
        self.assertTrue(rec.body.startswith("Exclude cyclobutanes"))


class PromptReferenceTests(IndexCase):
    def test_chemistry_names_are_not_decision_ids(self) -> None:
        self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-01 · Keep salts · "a"\nD3 2026-12-01 · Use DMSO stocks · "b"\n',
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            for prompt in ("Run B3LYP-D3(BJ) single points", "DFT-D1 vs DFT-D3", "add D3(BJ) here", "vitamin D3 assay", "D3 dispersion"):
                self.assertEqual(db.match_prompt_references(prompt, current_project="solubility-qsar"), [], prompt)
            for prompt in ("why D3?", "see solubility-qsar:D3"):
                ptrs = db.match_prompt_references(prompt, current_project="solubility-qsar")
                self.assertEqual([p["id"] for p in ptrs], ["solubility-qsar:D3"], prompt)

    def test_arxiv_ids_and_shelf_names(self) -> None:
        self.write("shelf", "paper", "yang2019-dmpnn", "SUMMARY.md", text="# Learned Representations\narXiv:1904.01561v5\n")
        self.write("shelf", "paper", "review", "SUMMARY.md", text="# A review\n")
        with MemoDB(self.workspace(bookshelves=[os.path.join(self.base, "shelf")])) as db:
            db.refresh()
            for prompt in ("compare with arXiv:1904.01561", "compare with yang2019-dmpnn"):
                self.assertEqual([p["id"] for p in db.match_prompt_references(prompt)], ["paper:paper/yang2019-dmpnn"], prompt)
            self.assertEqual(db.match_prompt_references("please review the split"), [])

    def test_default_keyword_table_is_indexed(self) -> None:
        self.workspace()
        ws = load_workspace(self.cfg, cwd=self.qsar)
        with MemoDB(ws) as db:
            Writer(ws, db, today="2026-12-25").decide(
                "solubility-qsar", "Use the scaffold split", "yes", keywords=["Murcko", "leakage"]
            )
        with MemoDB(load_workspace(self.cfg, cwd=self.qsar)) as db:
            db.refresh()
            ptrs = db.match_prompt_references("does murcko avoid leakage")
            self.assertEqual([p["id"] for p in ptrs], ["solubility-qsar:D1"])


class PageTextTests(IndexCase):
    def setUp(self) -> None:
        super().setUp()
        self.item = os.path.join(self.base, "shelf", "thesis", "smith2026")
        atomic_write(os.path.join(self.item, "SUMMARY.md"), "---\ntype: thesis\n---\n\n# Solubility thesis\nOverview.\n")
        self.ws = self.workspace(bookshelves=[os.path.join(self.base, "shelf")])

    def pages(self, name: str, text: str) -> str:
        path = os.path.join(self.item, ".pages", name)
        atomic_write(path, text)
        return path

    def test_late_pages_are_searchable_with_provenance(self) -> None:
        body = "\n".join(f"[Page {n}] " + "filler words about assays " * 100 for n in range(1, 60))
        path = self.pages("thesis.txt", body + "\n[Page 60] The macrocycle outlier appears here.\n")
        with MemoDB(self.ws) as db:
            db.refresh()
            hits = db.search("macrocycle outlier")
            self.assertEqual([h["id"] for h in hits], ["thesis:thesis/smith2026"])
            self.assertEqual((hits[0]["path"], hits[0]["line"], hits[0]["page"]), (path, 60, "Page 60"))
            self.assertIn("Page 60", hits[0]["snippet"])
            self.assertEqual(db.search("macrocycle outlier", kind="thesis")[0]["id"], "thesis:thesis/smith2026")
            self.assertEqual(db.search("macrocycle outlier", kind="decision"), [])
            # One document takes one result however many of its pages match
            self.assertEqual(len(db.search("filler assays")), 1)
            self.assertEqual(db.total_counts()[0], 1)

    def test_long_unbroken_line_is_split_without_loss(self) -> None:
        self.pages("notes.txt", "溶媒" * 30000 + "骨格分割" + "溶媒" * 3000)
        with MemoDB(self.ws) as db:
            db.refresh()
            self.assertEqual(len(db.search("骨格分割")), 1)
            sizes = [r[0] for r in db.connect("personal").execute("SELECT length(body) FROM pages")]
            self.assertLessEqual(max(sizes), parse_mod.PAGE_CHUNK_CHARS)

    def test_page_files_take_part_in_change_detection(self) -> None:
        with MemoDB(self.ws) as db:
            db.refresh()
            self.assertEqual(db.search("tautomer"), [])
            path = self.pages("a.txt", "[Page 1] tautomer rules\n")
            self.assertEqual(db.refresh()["updated"], 1)
            self.assertEqual(len(db.search("tautomer")), 1)
            atomic_write(path, "[Page 1] desalting rules\n")
            db.refresh()
            self.assertEqual(db.search("tautomer"), [])
            self.assertEqual(len(db.search("desalting")), 1)
            os.unlink(path)
            db.refresh()
            self.assertEqual(db.search("desalting"), [])
            conn = db.connect("personal")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM records_fts").fetchone()[0], 1)


class RefreshTests(IndexCase):
    def test_unchanged_refresh_restarts_the_throttle(self) -> None:
        with MemoDB(self.workspace()) as db:
            db.refresh()
            conn = db.connect("personal")
            conn.execute("UPDATE meta SET v = '1.0' WHERE k = 'last_sync'")
            conn.commit()
            db.refresh(min_interval_sec=30.0)
            with mock.patch.object(parse_mod, "discover_candidate_files", side_effect=AssertionError("walked")):
                db.refresh(min_interval_sec=30.0)

    def test_slow_refresher_keeps_rows_added_meanwhile(self) -> None:
        ws = self.workspace()
        dec = os.path.join(self.qsar, "DECISIONS.md")
        real = discover_candidate_files
        with MemoDB(ws) as slow, MemoDB(ws) as fast:
            slow.refresh()

            def stale_walk(*a, **k):
                found = real(*a, **k)
                atomic_write(dec, '# d\n\n## P\nD1 2026-12-20 · Use the scaffold split · "ok"\n')
                with mock.patch.object(parse_mod, "discover_candidate_files", real):
                    fast.refresh()
                atomic_write(os.path.join(self.prep, "AGENTS.md"), "# mol-prep\n\n## State\n- desalting\n")
                found.append((ws.personal, ws.personal.projects["mol-prep"], "track", os.path.join(self.prep, "AGENTS.md")))
                return found

            with mock.patch.object(parse_mod, "discover_candidate_files", stale_walk):
                slow.refresh()
            self.assertIsNotNone(slow.get_record("solubility-qsar:D1"))
            self.assertIsNotNone(slow.get_record("mol-prep:status"))

    def test_changed_excludes_invalidate_a_warm_index(self) -> None:
        self.write("work", "mol-prep", "AGENTS.md", text="# mol-prep\n\n## State\n- proprietary series\n")
        with MemoDB(self.workspace()) as db:
            db.refresh()
            self.assertEqual(len(db.search("proprietary")), 1)
        with MemoDB(self.workspace(excludes=[self.prep])) as db:
            db.refresh(min_interval_sec=30.0)
            self.assertEqual(db.search("proprietary"), [])

    def test_premises_of_a_cold_cache_with_a_space_filter(self) -> None:
        lab = self.vault("chem-lab", "mol-prep")
        atomic_write(os.path.join(lab, "mol-prep", "DECISIONS.md"), '# d\n\n## P\nD1 2026-12-20 · Strip salts · "ok"\n')
        self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-20 · Use the split · "ok"\n  - depends: chem-lab/mol-prep:D1\n'
            'D2 2026-12-21 · Use the scaler · "ok"\n  - depends: chem-lab/mol-prep:D9\n',
        )
        with MemoDB(self.workspace()) as db:
            db.refresh(space="personal")
            self.assertEqual([db.get_record(f"solubility-qsar:D{n}")["stale_premise"] for n in (1, 2)], [0, 1])

    def test_connection_follows_the_index_path_of_a_vault(self) -> None:
        ws = self.workspace()
        with MemoDB(ws) as db:
            db.refresh()
            old_path = ws.space_db_path("personal")
            new = self.write("work", "virtual-screen", "AGENTS.md", text="# v\n\n## State\n- docking grid\n")
            ws.personal.projects["virtual-screen"] = ProjectSpec("virtual-screen", "personal", os.path.dirname(new))
            new_path = ws.space_db_path("personal")
            self.assertNotEqual(new_path, old_path)
            db.refresh()
            self.assertEqual(len(db.search("docking grid")), 1)
            self.assertEqual(db.connect("personal").execute("PRAGMA database_list").fetchone()["file"], new_path)
            with contextlib.closing(sqlite3.connect(old_path)) as old:
                self.assertEqual(old.execute("SELECT COUNT(*) FROM records WHERE project = 'virtual-screen'").fetchone()[0], 0)

    def test_premises_follow_the_mounted_vaults(self) -> None:
        lab = self.vault("chem-lab", "mol-prep")
        atomic_write(os.path.join(lab, "mol-prep", "DECISIONS.md"), '# d\n\n## P\nD1 2026-12-20 · Strip salts · "ok"\n')
        self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-20 · Use the split · "ok"\n  - depends: chem-lab/mol-prep:D1\n',
        )
        # The mounted vaults are not part of the index file name: one personal index serves both configurations
        with MemoDB(self.workspace()) as db:
            db.refresh()
            self.assertEqual(db.get_record("solubility-qsar:D1")["stale_premise"], 0)
            db.refresh(space="personal")
            self.assertEqual(db.get_record("solubility-qsar:D1")["stale_premise"], 0)
        mounted = self.conf.pop("spaces")
        with MemoDB(self.workspace()) as db:
            db.refresh()
            self.assertEqual(db.get_record("solubility-qsar:D1")["stale_premise"], 1)
        with MemoDB(self.workspace(spaces=mounted)) as db:
            db.refresh()
            self.assertEqual(db.get_record("solubility-qsar:D1")["stale_premise"], 0)


class DuplicateTests(IndexCase):
    def test_same_relative_path_in_two_directories(self) -> None:
        self.write("k1", "README.md", text="# One\nECFP radius note\n")
        self.write("k2", "README.md", text="# Two\nD-MPNN depth note\n")
        self.write("s1", "paper", "split", "SUMMARY.md", text="# Paper one\nBemis frameworks\n")
        self.write("s2", "paper", "split", "SUMMARY.md", text="# Paper two\nMurcko frameworks\n")
        a = self.write("one", "TIPS.md", text="# Tips A\nsalt stripping order\n")
        b = self.write("two", "TIPS.md", text="# Tips B\nscaler leakage order\n")
        p = lambda n: os.path.join(self.base, n)  # noqa: E731
        ws = self.workspace(knowledge=[p("k1"), p("k2"), a, b], bookshelves=[p("s1"), p("s2")])
        with MemoDB(ws) as db:
            db.refresh()
            ids = [db.search(q)[0]["id"] for q in ("ECFP radius", "MPNN depth", "Bemis frameworks", "Murcko frameworks", "salt stripping", "scaler leakage")]
            self.assertEqual(len(set(ids)), 6)
            self.assertEqual(ids[0], "doc:README.md:lead")
            self.assertEqual(ids[2], "paper:paper/split")
            self.assertEqual(db.integrity_check()["duplicate_ids"], [])
            # The second document takes the plain ID once the first one is gone
            os.unlink(os.path.join(self.base, "k1", "README.md"))
            db.refresh()
            self.assertEqual(db.search("MPNN depth")[0]["id"], "doc:README.md:lead")

    def test_duplicate_decision_ids_are_reported_and_add_no_edges(self) -> None:
        dec = self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-01 · Keep salts · "a"\n'
            'D5 2026-12-20 · Use the scaffold split · "b"\n'
            'D5 2026-12-20 · Use the time split · "c"\n  - replaces: D1\n',
        )
        ws = self.workspace()
        with MemoDB(ws) as db:
            db.refresh()
            self.assertEqual(db.get_record("solubility-qsar:D1")["status"], "active")
            self.assertIn("scaffold", db.get_record("solubility-qsar:D5")["body"])
            dup = db.integrity_check()["duplicate_ids"]
            self.assertEqual(len(dup), 1)
            self.assertIn(f"{dec}:5", dup[0])
            self.assertIn(f"{dec}:6", dup[0])
        self.assertTrue(any("solubility-qsar:D5" in w and f"{dec}:6" in w for w in check_workspace(ws)["warnings"]))

    def test_shadowed_copy_returns_when_the_used_one_goes(self) -> None:
        dec = self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD5 2026-12-20 · Use the scaffold split · "b"\n')
        self.write("work", "solubility-qsar", "log", "decisions_replaced.md", text='# r\n\nD5 2026-12-19 · Use the time split · "c"\n')
        with MemoDB(self.workspace()) as db:
            db.refresh()
            self.assertEqual(db.get_record("solubility-qsar:D5")["status"], "active")
            self.assertEqual(len(db.integrity_check()["duplicate_ids"]), 1)
            atomic_write(dec, "# d\n\n## P\n")
            db.refresh()
            self.assertEqual(db.get_record("solubility-qsar:D5")["status"], "superseded")
            self.assertEqual(db.integrity_check()["duplicate_ids"], [])


    def test_open_work_sections_share_one_record(self) -> None:
        self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD1 2026-12-01 · Use scaffolds · "a"\n')
        self.write(
            "work", "solubility-qsar", "AGENTS.md",
            text="# q\n\n## Open work\n1. Recheck solubility-qsar:D1\n\n## State\n- running\n\n## Future work\n1. Macrocycle benchmark\n",
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            rec = db.get_record("solubility-qsar:todo")
            self.assertEqual((rec["line"], rec["end_line"]), (3, 10))
            self.assertIn("Recheck", rec["body"])
            self.assertEqual([h["id"] for h in db.search("macrocycle")], ["solubility-qsar:todo"])
            self.assertEqual([o["dst_id"] for o in db.refs_of("solubility-qsar:todo")["outgoing"]], ["solubility-qsar:D1"])
            self.assertEqual(db.integrity_check()["duplicate_ids"], [])

    def test_repeated_catalog_slug_keeps_the_first_row(self) -> None:
        self.write(
            "shelf", "CATALOG.tsv",
            text="id\ttitle\tdoi\nyang2019\tLearned representations\t10.1000/a\nyang2019\tSecond row\t10.1000/b\nshen2020\tOther\t10.1000/c\n",
        )
        with MemoDB(self.workspace(bookshelves=[os.path.join(self.base, "shelf")])) as db:
            db.refresh()
            self.assertEqual(db.get_record("paper:yang2019")["title"], "Learned representations")
            self.assertEqual([p["id"] for p in db.match_prompt_references("see 10.1000/a")], ["paper:yang2019"])
            self.assertEqual(db.match_prompt_references("see 10.1000/b"), [])
            self.assertEqual(len(db.integrity_check()["duplicate_ids"]), 1)

    def test_used_copy_does_not_depend_on_the_order_of_updates(self) -> None:
        dec = os.path.join(self.qsar, "DECISIONS.md")
        self.write("work", "solubility-qsar", "log", "decisions_replaced.md", text='# r\n\nD5 2026-12-19 · Use the time split · "c"\n')
        for name in ("a", "b"):
            self.write("k", f"{name}.md", text=f"---\nid: doc:tip\nkind: knowhow\n---\n# Tip {name}\n")
        ws = self.workspace(knowledge=[os.path.join(self.base, "k")])
        with MemoDB(ws) as db:
            db.refresh()
            atomic_write(dec, '# d\n\n## P\nD5 2026-12-20 · 〔保留〕 Use the scaffold split · "b"\n')
            atomic_write(os.path.join(self.base, "k", "a.md"), "---\nid: doc:tip\nkind: knowhow\n---\n# Tip a2\n")
            db.refresh()
            self.assertEqual(db.get_record("solubility-qsar:D5")["status"], "pending")
            self.assertEqual(db.get_record("doc:tip")["title"], "Tip a2")
            atomic_write(os.path.join(self.base, "k", "b.md"), "---\nid: doc:tip\nkind: knowhow\n---\n# Tip b2\n")
            db.refresh()
            self.assertEqual(db.get_record("doc:tip")["title"], "Tip a2")


class SearchTests(IndexCase):
    def test_exact_title_outranks_weak_decisions(self) -> None:
        rows = "\n".join(f'D{n} 2026-12-20 · Learned split number {n} of molecular data · "ok"' for n in range(1, 41))
        self.write("work", "solubility-qsar", "DECISIONS.md", text=f"# d\n\n## P\n{rows}\n")
        self.write("shelf", "paper", "yang2019", "SUMMARY.md", text="# Analyzing Learned Molecular Representations\nD-MPNN.\n")
        with MemoDB(self.workspace(bookshelves=[os.path.join(self.base, "shelf")])) as db:
            db.refresh()
            self.assertEqual(db.search("Analyzing Learned Molecular Representations")[0]["id"], "paper:paper/yang2019")

    def test_greek_letters_and_accents(self) -> None:
        self.assertIn("γ_lactam", units("γ-lactam"))
        self.write("k", "a.md", text="# A\nγ-lactam ring opening\n")
        self.write("k", "b.md", text="# B\nβ-lactam ring opening\n")
        self.write("k", "c.md", text="# C\nshift δ 7.26 ppm with ωB97X-D\n")
        self.write("k", "d.md", text="# D\nSchrödinger and Møller-Plesset\n")
        with MemoDB(self.workspace(knowledge=[os.path.join(self.base, "k")])) as db:
            db.refresh()
            first = lambda q: db.search(q)[0]["id"]  # noqa: E731
            self.assertEqual(first("γ-lactam"), "doc:a.md:lead")
            self.assertEqual(first("β-lactam"), "doc:b.md:lead")
            self.assertEqual([h["id"] for h in db.search("δ")], ["doc:c.md:lead"])
            self.assertEqual(first("B97X-D"), "doc:c.md:lead")
            for q in ("Schrodinger", "Schrödinger", "Moller", "Møller"):
                self.assertEqual([h["id"] for h in db.search(q)], ["doc:d.md:lead"], q)
        # Voiced kana keep their marks
        self.assertNotIn("カキ", units("ガギ"))

    def test_hiragana_terms_are_found_before_a_particle(self) -> None:
        self.write("k", "a.md", text="# A\n結晶の位置ずれを確認し、格子のひずみを測定する。\n")
        self.write("k", "b.md", text="# B\n解析ずみの試料をまとめる。応答が遅いので再測定する。\n")
        self.write("k", "c.md", text="# C\nスケーラの学習に使う骨格分割\n")
        with MemoDB(self.workspace(knowledge=[os.path.join(self.base, "k")])) as db:
            db.refresh()
            first = lambda q: [h["id"] for h in db.search(q)][:1]  # noqa: E731
            for q in ("ひずみ", "ずれ", "ひずみを", "ずれを", "位置ずれ", "格子のひずみ"):
                self.assertEqual(first(q), ["doc:a.md:lead"], q)
            self.assertEqual({h["id"] for h in db.search("ずみ")}, {"doc:a.md:lead", "doc:b.md:lead"})
            self.assertEqual(first("遅い"), ["doc:b.md:lead"])
            for q in ("スケーラ", "骨格", "骨"):
                self.assertEqual([h["id"] for h in db.search(q)], ["doc:c.md:lead"], q)
            self.assertEqual(db.search("の"), [])

    def test_one_letter_fragments_are_not_searched(self) -> None:
        for q in ("D-MPNN", "ωB97X-D"):
            self.assertNotIn('"d"', fts_query(q))
        self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD-20261220-bob-4c1e 2026-12-20 · Strip salts · "ok"\n')
        self.write("k", "a.md", text="# A\nD-MPNN depth\n")
        with MemoDB(self.workspace(knowledge=[os.path.join(self.base, "k")])) as db:
            db.refresh()
            self.assertEqual([h["id"] for h in db.search("D-MPNN")], ["doc:a.md:lead"])

    def test_hidden_rows_do_not_use_up_the_limit(self) -> None:
        rows = "\n".join(f'D{n} 2026-12-20 · scaffold scaffold {n} · "ok"' for n in range(1, 41))
        self.write("work", "mol-prep", "DECISIONS.md", text=f"# d\n\n## P\n{rows}\n")
        self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD1 2026-12-01 · A longer sentence that names the scaffold split once · "ok"\n')
        restricted = self.write("restricted.tsv", text=f"path\n{self.prep}\n")
        ws = self.workspace(restricted_lists=[restricted])
        with MemoDB(ws) as db:
            db.refresh()
            with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
                self.assertEqual([h["id"] for h in db.search("scaffold", limit=5)], ["solubility-qsar:D1"])
                self.assertEqual([h["id"] for h in db.search("", limit=5)], ["solubility-qsar:D1"])

    def test_single_file_database_honors_the_space_filter(self) -> None:
        lab = self.vault("chem-lab", "virtual-screen")
        atomic_write(os.path.join(lab, "virtual-screen", "DECISIONS.md"), '# d\n\n## P\nD1 2026-12-20 · Dock the library · "ok"\n')
        self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD4 2026-12-20 · PersonalOnly note · "ok"\n')
        with MemoDB(self.workspace(), db_path=os.path.join(self.base, "one.sqlite")) as db:
            db.refresh()
            self.assertEqual(len(db.search("PersonalOnly")), 1)
            self.assertEqual(db.search("PersonalOnly", space="chem-lab"), [])
            self.assertIsNone(db.get_record("solubility-qsar:D4", space="chem-lab"))


class DatabaseFileTests(IndexCase):
    def test_second_opener_keeps_a_database_under_initialization(self) -> None:
        path = os.path.join(self.base, "cache", "vault-x.sqlite")
        os.makedirs(os.path.dirname(path))
        half = sqlite3.connect(path)
        half.execute("PRAGMA journal_mode = WAL")
        half.execute("CREATE TABLE early(x)")
        half.commit()
        inode = os.stat(path).st_ino
        real_lock = locked_dir

        def creator_finishes_first(*a, **k):
            if half_open:
                half_open.clear()
                half.executescript(db_mod.SCHEMA_SQL)
                half.execute("INSERT INTO meta(k, v) VALUES ('schema_version', ?)", (db_mod.SCHEMA_VERSION,))
                half.execute("INSERT INTO meta(k, v) VALUES ('marker', 'kept')")
                half.commit()
            return real_lock(*a, **k)

        half_open = [True]
        with mock.patch.object(db_mod, "locked_dir", creator_finishes_first):
            conn = db_mod._open_single_vault_db(path)
        try:
            self.assertEqual(os.stat(path).st_ino, inode)
            self.assertEqual(conn.execute("SELECT v FROM meta WHERE k = 'marker'").fetchone()[0], "kept")
        finally:
            conn.close()
            half.close()

    def test_threads_of_one_process_share_the_first_build(self) -> None:
        self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD1 2026-12-01 · Use scaffolds · "a"\n')
        ws = self.workspace()
        errors: list[Exception] = []

        def run(start: threading.Barrier) -> None:
            try:
                start.wait()
                with MemoDB(ws) as db:
                    db.refresh()
                    if db.get_record("solubility-qsar:D1") is None:
                        raise AssertionError("record missing")
            except Exception as exc:
                errors.append(exc)

        for n in range(25):
            os.environ["LABMEMO_CACHE_DIR"] = os.path.join(self.cache, str(n))
            start = threading.Barrier(6)
            threads = [threading.Thread(target=run, args=(start,)) for _ in range(6)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
        self.assertEqual(errors, [])

    def test_index_files_are_private_under_a_common_umask(self) -> None:
        old = os.umask(0o022)
        try:
            os.makedirs(self.cache, mode=0o755)
            path = os.path.join(self.cache, "vault-x.sqlite")
            with contextlib.closing(db_mod._open_single_vault_db(path)) as conn:
                conn.execute("INSERT INTO meta(k, v) VALUES ('a', 'b')")
                conn.commit()
                modes = {sfx: oct(os.stat(path + sfx).st_mode & 0o777) for sfx in ("", "-wal", "-shm")}
        finally:
            os.umask(old)
        self.assertEqual(modes, {"": "0o600", "-wal": "0o600", "-shm": "0o600"})

    def test_busy_database_is_not_discarded(self) -> None:
        path = os.path.join(self.base, "cache", "vault-x.sqlite")
        db_mod._open_single_vault_db(path).close()
        inode = os.stat(path).st_ino
        busy = sqlite3.OperationalError("database is locked")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        with mock.patch.object(db_mod, "_schema_version", side_effect=busy), self.assertRaises(sqlite3.OperationalError):
            db_mod._open_single_vault_db(path)
        self.assertEqual(os.stat(path).st_ino, inode)

    def index_file(self, name: str, directory: str = "", days: int = 30) -> str:
        """A labmemo index file last used ``days`` ago."""
        path = os.path.join(directory or self.cache, name)
        db_mod._open_single_vault_db(path).close()
        self.age(path, days)
        return path

    def foreign_file(self, name: str, *statements: str, days: int = 30) -> str:
        """A SQLite file of another program, in WAL mode, last used ``days`` ago."""
        path = os.path.join(self.cache, name)
        os.makedirs(self.cache, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA journal_mode = WAL")
        for sql in statements or ("CREATE TABLE user_data(label TEXT)", "INSERT INTO user_data VALUES ('field notes')"):
            conn.execute(sql)
        conn.commit()
        conn.close()
        self.age(path, days)
        return path

    def age(self, path: str, days: int) -> None:
        stamp = time.time() - days * 86400
        for p in (path, path + "-wal", path + "-shm"):
            if os.path.exists(p):
                os.utime(p, (stamp, stamp))

    def test_prune_keeps_current_and_recently_used_files(self) -> None:
        ws = self.workspace()
        with MemoDB(ws) as db:
            db.refresh()
        current = ws.space_db_path("personal")
        self.age(current, 30)
        old = self.index_file("vault-chem-lab-0123456789-v2.sqlite")
        recent = self.index_file("vault-chem-lab-1123456789-v2.sqlite", days=1)
        in_use = self.index_file("vault-chem-lab-2123456789-v2.sqlite")
        atomic_write(in_use + "-wal", "")
        self.assertEqual(prune_stale_dbs(ws), [old])
        self.assertEqual([os.path.exists(p) for p in (current, old, recent, in_use)], [True, False, True, True])

    def test_prune_uses_the_configured_directory(self) -> None:
        own = os.path.join(self.base, "own-index")
        ws = self.workspace(index_dir=own)
        old = self.index_file("vault-personal-0123456789-v2.sqlite", own)
        self.assertEqual(prune_stale_dbs(ws), [old])

    def test_prune_removes_companions_and_v01_indexes(self) -> None:
        ws = self.workspace()
        old = self.index_file("vault-chem-lab-0123456789-v2.sqlite")
        for sfx in ("-wal", "-shm"):
            atomic_write(old + sfx, "")
        self.age(old, 30)
        v01 = self.foreign_file(
            "index-0a1b2c-v13.sqlite",
            "CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)",
            "CREATE TABLE src(path TEXT, label TEXT, sig TEXT)",
            "CREATE TABLE rec(n INTEGER PRIMARY KEY, id TEXT)",
            "CREATE TABLE term(u TEXT, n INTEGER)",
            "INSERT INTO meta VALUES ('version', '13 en')",
        )
        self.assertEqual(sorted(prune_stale_dbs(ws)), sorted([old, v01]))
        self.assertEqual([n for n in os.listdir(self.cache) if not n.endswith(".lock")], [])

    def test_prune_leaves_files_of_other_programs_untouched(self) -> None:
        ws = self.workspace()
        meta = ("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)", "INSERT INTO meta VALUES ('schema_version', '5')")
        for name, sql in (
            ("vault-survey.sqlite", ()),
            ("index-archive.sqlite", ()),
            ("index-results.sqlite", ()),
            # The exact name of an index with other content
            ("vault-survey-0123456789-v2.sqlite", ()),
            ("vault-assays-0123456789-v2.sqlite", meta),
            ("index-0a1b2c-v13.sqlite", meta),
        ):
            self.foreign_file(name, *sql)
        # Index content under other names, and a file that is no database
        self.index_file("vault-copy.sqlite")
        self.index_file("vault-personal-0123456789-v2.sqlite.bak.sqlite")
        text = os.path.join(self.cache, "vault-text-0123456789-v2.sqlite")
        atomic_write(text, "x" * 5000)
        self.age(text, 30)

        def snapshot() -> dict[str, tuple[bytes, int, int]]:
            out = {}
            for n in sorted(os.listdir(self.cache)):
                p = os.path.join(self.cache, n)
                with open(p, "rb") as fh:
                    out[n] = (fh.read(), os.stat(p).st_mtime_ns, os.stat(p).st_ino)
            return out

        before = snapshot()
        self.assertEqual(prune_stale_dbs(ws), [])
        self.assertEqual(snapshot(), before)

    def test_prune_does_not_follow_symbolic_links(self) -> None:
        ws = self.workspace()
        outside = os.path.join(self.base, "outside")
        target = self.index_file("vault-chem-lab-0123456789-v2.sqlite", outside)
        os.makedirs(self.cache, exist_ok=True)
        link = os.path.join(self.cache, "vault-chem-lab-0123456789-v2.sqlite")
        os.symlink(target, link)
        # An index whose companion is a link
        half = self.index_file("vault-chem-lab-1123456789-v2.sqlite")
        note = self.write("outside", "notes.txt", text="field notes")
        os.symlink(note, half + "-wal")
        self.age(note, 30)
        listing = sorted(os.listdir(outside))
        self.assertEqual(prune_stale_dbs(ws), [])
        self.assertTrue(os.path.islink(link) and os.path.islink(half + "-wal"))
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(16), b"SQLite format 3\x00")
        with open(note, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "field notes")
        self.assertEqual(sorted(os.listdir(outside)), listing)

    def test_prune_keeps_an_index_open_in_another_process(self) -> None:
        ws = self.workspace()
        path = self.index_file("vault-chem-lab-0123456789-v2.sqlite")
        code = (
            "import sqlite3, sys\n"
            "conn = sqlite3.connect(sys.argv[1])\n"
            "print(conn.execute('SELECT v FROM meta').fetchone()[0], flush=True)\n"
            "sys.stdin.read()\n"
            "print(conn.execute('SELECT COUNT(*) FROM records').fetchone()[0], flush=True)\n"
        )
        with subprocess.Popen(
            [sys.executable, "-c", code, path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as holder:
            self.assertEqual(holder.stdout.readline().strip(), db_mod.SCHEMA_VERSION)
            self.age(path, 30)
            self.assertEqual(prune_stale_dbs(ws), [])
            self.assertTrue(os.path.exists(path))
            out, _ = holder.communicate()
            self.assertEqual((out.strip(), holder.returncode), ("0", 0))
        self.age(path, 30)
        self.assertEqual(prune_stale_dbs(ws), [path])


class LogIdTests(IndexCase):
    def test_ids_survive_prepend_and_rotation(self) -> None:
        proj = ProjectSpec("solubility-qsar", "personal", self.qsar)
        entry = "## 2026-11-10 incident: Scaler leak\n- Rule: Fit on train only.\n- On: scripts/featurize.py\n"
        twin = "## 2026-11-10 Batch run\n- done\n"
        log = self.write("work", "solubility-qsar", "LOG.md", text=f"# Log\n\n{entry}\n{twin}\n{twin}")

        def ids(path: str) -> list[str]:
            return [r.id for r in parse_log_file("personal", proj, path, self.base).records]

        before = ids(log)
        self.assertEqual(len(set(before)), 3)
        atomic_write(log, f"# Log\n\n## 2026-12-25 New entry\n- x\n\n{entry}\n{twin}\n{twin}")
        self.assertEqual(ids(log)[1:], before)
        rotated = self.write("work", "solubility-qsar", "log", "2026-11.md", text=f"# 2026-11\n\n{entry}\n\n{twin}\n{twin}")
        self.assertEqual(ids(rotated), before)

    def test_rejection_ids_do_not_depend_on_order(self) -> None:
        first, second = "× 2026-12-20 · Random split · leaks\n", "× 2026-12-21 · Time split · no dates\n"
        p = self.write("work", "solubility-qsar", "DECISIONS.md", text=f"# d\n\n## Rejected\n{first}{second}")
        a = {r.title: r.id for r in parse_decisions_file("personal", "solubility-qsar", p).records}
        atomic_write(p, f"# d\n\n## Rejected\n{second}{first}")
        self.assertEqual({r.title: r.id for r in parse_decisions_file("personal", "solubility-qsar", p).records}, a)


class GraphAndRuleTests(IndexCase):
    def test_impact_follows_dependencies_only(self) -> None:
        self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD2 2026-12-01 · Base · "a"\nD3 2026-12-02 · Next · "a"\n  - depends: D2\n'
            'D4 2026-12-03 · Last · "a"\n  - depends: D3\nD5 2026-12-04 · Compare with D2 in passing · "a"\n',
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            refs = db.refs_of("solubility-qsar:D2")
            self.assertEqual([(r["id"], r["depth"]) for r in refs["active_impact"]], [("solubility-qsar:D3", 1), ("solubility-qsar:D4", 2)])
            self.assertIn("solubility-qsar:D5", [r["id"] for r in refs["incoming"]])

    def test_record_ids_ignore_letter_case_everywhere(self) -> None:
        self.write("work", "mol-prep", "DECISIONS.md", text='# d\n\n## P\nD2 2026-12-01 · Strip salts · "a"\n')
        self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-01 · Random split · "a"\n'
            'D5 2026-12-02 · Scaffold split · "a"\n  - replaces: d1\n  - depends: Mol-Prep:D2\n',
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            self.assertEqual(db.get_record("Solubility-QSAR:d1")["status"], "superseded")
            self.assertEqual(db.get_record("solubility-qsar:D5")["stale_premise"], 0)
            self.assertEqual([h["id"][-2:] for h in db.history_chain("solubility-qsar:d1")], ["D1", "D5"])
            self.assertEqual([r["id"] for r in db.refs_of("mol-prep:D2")["active_impact"]], ["solubility-qsar:D5"])
            self.assertEqual({o["dst_status"] for o in db.refs_of("solubility-qsar:D5")["outgoing"]}, {"superseded", "active"})

    def test_ids_that_differ_in_case_only(self) -> None:
        self.write("k", "Setup.md", text="# One\n\n## Install\nECFP radius\n\n## install\nD-MPNN depth\n")
        self.write("k", "setup.md", text="# Two\n\n## Install\nsalt stripping\n")
        with MemoDB(self.workspace(knowledge=[os.path.join(self.base, "k")])) as db:
            db.refresh()
            ids = {db.search(q)[0]["id"].lower() for q in ("ECFP radius", "MPNN depth", "salt stripping")}
            self.assertEqual(len(ids), 3)

    def test_check_leaves_out_records_hidden_from_the_caller(self) -> None:
        self.write(
            "work", "mol-prep", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-01 · Hidden · "a"\n  - depends: D9\nD1 2026-12-01 · Twin · "a"\n',
        )
        self.write("work", "mol-prep", "LOG.md", text="# L\n\n## 2026-12-24 incident: X\n- Rule: Rebuild.\n- On: gone.py\n")
        restricted = self.write("restricted.tsv", text=f"path\n{self.prep}\n")
        with MemoDB(self.workspace(restricted_lists=[restricted])) as db:
            db.refresh()
            self.assertEqual({k: len(v) for k, v in db.integrity_check().items()},
                             {"duplicate_ids": 1, "stale_premises": 1, "superseded_citations": 0, "broken_rule_paths": 1})
            with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
                self.assertEqual([x for v in db.integrity_check().values() for x in v], [])

    def test_assigned_visibility_rule_applies_to_every_caller(self) -> None:
        self.write("work", "mol-prep", "DECISIONS.md", text='# d\n\n## P\nD1 2026-12-01 · Base · "a"\nD2 2026-12-02 · Next · "a"\n  - replaces: D1\n')
        ws = self.workspace()
        with MemoDB(ws) as db:
            db.refresh()
            self.assertEqual(len(db.history_chain("mol-prep:D1")), 2)
            ws.is_hidden_for_caller = lambda path: path.startswith(self.prep)
            self.assertEqual(db.history_chain("mol-prep:D1"), [])
            self.assertEqual(db.search("Next"), [])

    def test_rules_stay_in_their_vault(self) -> None:
        for lab in ("chem-lab", "screen-lab"):
            root = self.vault(lab, "mol-prep")
            atomic_write(
                os.path.join(root, "mol-prep", "LOG.md"),
                f"# Log\n\n## 2026-12-24 incident: Build in {lab}\n- Rule: Rebuild from scratch in {lab}.\n- On: Makefile\n",
            )
        self.write("work", "mol-prep", "LOG.md", text="# Log\n\n## 2026-12-24 incident: Mine\n- Rule: Personal habit.\n- On: Makefile\n")
        with MemoDB(self.workspace()) as db:
            db.refresh()
            texts = lambda p: sorted(r["rule_text"] for r in db.rules_for_paths([p]))  # noqa: E731
            self.assertEqual(texts(os.path.join(self.base, "chem-lab", "mol-prep", "Makefile")), ["Rebuild from scratch in chem-lab."])
            # A personal working copy of a shared project receives the shared rules as well
            self.assertIn("Rebuild from scratch in chem-lab.", texts(os.path.join(self.prep, "Makefile")))
            self.assertIn("Personal habit.", texts(os.path.join(self.prep, "Makefile")))

    def test_rule_for_a_directory_created_later(self) -> None:
        self.write(
            "work", "mol-prep", "LOG.md",
            text="# L\n\n## 2026-12-24 incident: Raw\n- Rule: Never write below raw.\n- On: raw\n\n"
            "## 2026-12-23 incident: Out\n- Rule: Keep the runs.\n- On: runs/old\n",
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            texts = lambda *p: [r["rule_text"] for r in db.rules_for_paths([os.path.join(self.prep, *p)])]  # noqa: E731
            os.makedirs(os.path.join(self.prep, "raw"))
            scratch = os.path.join(self.base, "scratch")
            os.makedirs(scratch)
            os.makedirs(os.path.join(self.prep, "runs"))
            os.symlink(scratch, os.path.join(self.prep, "runs", "old"))
            self.assertEqual(texts("raw", "new_file.csv"), ["Never write below raw."])
            self.assertEqual(texts("raw"), ["Never write below raw."])
            # A directory that is a link to other storage
            self.assertEqual(texts("runs", "old", "a.csv"), ["Keep the runs."])
            self.assertEqual(texts("raw_old", "a.csv"), [])
            self.assertEqual(texts("runs", "new", "a.csv"), [])

    def test_code_marks_around_rule_targets(self) -> None:
        for name in ("Makefile", "scripts/featurize.py", "runs/a.csv"):
            self.write("work", "mol-prep", *name.split("/"), text="x\n")
        self.write(
            "work", "mol-prep", "LOG.md",
            text="# L\n\n## 2026-12-24 incident: Build\n- Rule: Rebuild from scratch.\n- On: `Makefile`, ``scripts/featurize.py``、`runs/`\n\n"
            "## 2026-12-23 incident: Habit\n- Rule: Ask first.\n- On: `none`\n",
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            for name in ("Makefile", "scripts/featurize.py", "runs/a.csv"):
                hits = db.rules_for_paths([os.path.join(self.prep, *name.split("/"))])
                self.assertEqual([r["rule_text"] for r in hits], ["Rebuild from scratch."], name)
            self.assertEqual(db.integrity_check()["broken_rule_paths"], [])

    def test_rule_note_carries_its_instruction_and_edge(self) -> None:
        self.write(
            "k", "rule-1.md",
            text="---\nid: doc:rule-1\nkind: rule\nproject: solubility-qsar\non: "
            + os.path.join(self.qsar, "scripts", "featurize.py")
            + "\n---\n\n# Scaler handling\n\nPass --scaler train-scaler.json on test sets.\n",
        )
        with MemoDB(self.workspace(knowledge=[os.path.join(self.base, "k")])) as db:
            db.refresh()
            rules = db.rules_for_paths([os.path.join(self.qsar, "scripts", "featurize.py")])
            self.assertEqual(len(rules), 1)
            self.assertIn("Pass --scaler train-scaler.json", rules[0]["rule_text"])
            out = db.refs_of("doc:rule-1")["outgoing"]
            self.assertEqual([(o["rel"], o["dst_id"]) for o in out], [("rule_on", "scripts/featurize.py")])

    def test_shared_rule_note_target_is_relative_to_the_vault(self) -> None:
        lab = self.vault("chem-lab", "mol-prep", knowledge=["knowledge"])
        atomic_write(
            os.path.join(lab, "knowledge", "rule-2.md"),
            "---\nid: doc:rule-2\nkind: rule\nproject: chem-lab/mol-prep\non: mol-prep/scripts/desalt.py\n---\n\n# Salts\n\nKeep zwitterions.\n",
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            rule = db.rules_for_paths([os.path.join(lab, "mol-prep", "scripts", "desalt.py")])[0]
            self.assertEqual((rule["project"], rule["rel_path"]), ("mol-prep", "scripts/desalt.py"))
            # A personal working copy of the project is covered as well
            self.assertEqual(len(db.rules_for_paths([os.path.join(self.prep, "scripts", "desalt.py")])), 1)

    def test_incident_target_in_another_project_of_the_vault(self) -> None:
        lab = self.vault("chem-lab", "mol-prep", "virtual-screen")
        atomic_write(
            os.path.join(lab, "mol-prep", "LOG.md"),
            "# L\n\n## 2026-12-24 incident: Wrong grid\n- Rule: Regenerate the grid.\n- On: ../virtual-screen/dock.py\n",
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            hits = db.rules_for_paths([os.path.join(lab, "virtual-screen", "dock.py")])
            self.assertEqual([r["rule_text"] for r in hits], ["Regenerate the grid."])


class SecretPatternTests(unittest.TestCase):
    def test_private_key_block_is_covered_whole(self) -> None:
        for kind in ("", "OPENSSH ", "ENCRYPTED ", "RSA "):
            begin, end = f"-----BEGIN {kind}PRIVATE" + " KEY-----", f"-----END {kind}PRIVATE" + " KEY-----"
            body = "b3BlbnNzaC1rZXktdjEAAAAA\nBG5vbmUAAAAEbm9uZQ=="
            for text in (f"use this\n{begin}\n{body}\n{end}\nplease", f"use this\n{begin}\n{body}"):
                self.assertIsNotNone(detect_secret(text))
                self.assertNotIn("b3BlbnNzaC1", redact_secrets(text))
                self.assertNotIn("BG5vbmUAAAAE", redact_secrets(text))
            self.assertTrue(redact_secrets(f"{begin}\n{body}\n{end}\nplease").endswith("please"))

    def test_quoted_keys_and_gitlab_tokens(self) -> None:
        value = "supersecret" + "value123456"
        for text in (f'{{"api_key": "{value}"}}', f"'password': '{value}'", f'"db_password" : "{value}"', "glpat-" + "aB3_" * 6):
            self.assertIsNotNone(detect_secret(text), text)
            self.assertNotIn(value, redact_secrets(text))
        for text in (
            "the password field is empty",
            'fill in the "password" field: see the wiki',
            '{"api_key": "<your-key-here>"}',
            '{"token": "${TOKEN}"}',
            '{"api_key": null, "password": "", "n_tokens": 4096}',
        ):
            self.assertIsNone(detect_secret(text), text)


class SceneAndDiscoveryTests(IndexCase):
    HEAD = "scene\tprompt_re\tcmd_re\tpath_globs\tscope\tsource\n"

    def test_scene_source_is_relative_to_the_table(self) -> None:
        rules = self.write("work", "RULES.md", text="# R\n\n## Splits\n- Use scaffolds.\n")
        scenes = self.write("work", "scenes.tsv", text=self.HEAD + "split\tscaffold\t\t\t*\tRULES.md#Splits\n")
        with MemoDB(self.workspace(scenes=[scenes])) as db:
            db.refresh()
            self.assertEqual([s["source_path"] for s in db.match_scenes(prompt="scaffold split")], [rules])

    def test_shared_scene_cannot_read_outside_its_vault(self) -> None:
        private = self.write("work", "private.md", text="# P\n\n## Splits\n- unpublished series\n")
        lab = self.vault("chem-lab", scenes=["scenes.tsv"])
        atomic_write(os.path.join(lab, "RULES.md"), "# R\n\n## Splits\n- Use scaffolds.\n")
        os.symlink(private, os.path.join(lab, "link.md"))
        atomic_write(
            os.path.join(lab, "scenes.tsv"),
            self.HEAD
            + f"abs\tscaffold\t\t\t*\t{private}#Splits\n"
            + "up\tscaffold\t\t\t*\t../work/private.md#Splits\n"
            + "link\tscaffold\t\t\t*\tlink.md#Splits\n"
            + "ok\tscaffold\t\t\t*\tRULES.md#Splits\n",
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            self.assertEqual([s["name"] for s in db.match_scenes(prompt="scaffold split")], ["ok"])
            # The containment holds at use as well
            os.unlink(os.path.join(lab, "RULES.md"))
            os.symlink(private, os.path.join(lab, "RULES.md"))
            self.assertEqual(db.match_scenes(prompt="scaffold split"), [])

    def test_links_into_other_vaults_are_not_indexed(self) -> None:
        nda = self.vault("nda-partner", "series-z", isolated=True)
        secret = os.path.join(nda, "series-z", "REPORT.md")
        atomic_write(secret, "# Z\nOMEGA99 result\n")
        lab = self.vault("chem-lab", "mol-prep", knowledge=["knowledge"])
        own = self.write("work", "private.md", text="# P\nALPHA11 draft\n")
        os.makedirs(os.path.join(lab, "knowledge"))
        os.symlink(own, os.path.join(lab, "knowledge", "own.md"))
        os.symlink(os.path.dirname(secret), os.path.join(self.qsar, "20261220_run"))
        item = os.path.join(self.base, "shelf", "paper", "x1")
        atomic_write(os.path.join(item, "SUMMARY.md"), "# X\nplain\n")
        os.makedirs(os.path.join(item, ".pages"))
        atomic_write(os.path.join(nda, "p.txt"), "OMEGA99 page\n")
        os.symlink(os.path.join(nda, "p.txt"), os.path.join(item, ".pages", "p.txt"))
        with MemoDB(self.workspace(bookshelves=[os.path.join(self.base, "shelf")])) as db:
            db.refresh()
            self.assertEqual(db.search("OMEGA99"), [])
            self.assertEqual(db.search("ALPHA11"), [])
            self.assertEqual(len(db.search("plain")), 1)

    def test_minimal_config_finds_what_it_wrote(self) -> None:
        ws = self.workspace()
        doc = self.write("raw", "assay-protocol.html", text="<p>UNIQUESHELF text</p>")
        with MemoDB(ws) as db:
            w = Writer(ws, db, today="2026-12-25")
            note = w.note("knowhow", "UNIQUENOTE tip", "Fit on train.")
            shelf = w.record_shelf(doc, doc_type="document")
        with MemoDB(load_workspace(self.cfg, cwd=self.qsar)) as db:
            db.refresh()
            self.assertEqual([h["id"] for h in db.search("UNIQUENOTE")], [note["id"]])
            self.assertEqual([h["id"] for h in db.search("UNIQUESHELF")], [shelf["id"]])

    def test_broken_shared_vault_stays_empty(self) -> None:
        lab = self.vault("chem-lab")
        atomic_write(os.path.join(lab, "knowledge", "a.md"), "# A\nUNIQUELAB\n")
        atomic_write(os.path.join(lab, ".labmemo", "config.json"), "{broken")
        with MemoDB(self.workspace()) as db:
            db.refresh()
            self.assertEqual(db.search("UNIQUELAB"), [])


if __name__ == "__main__":
    unittest.main()
