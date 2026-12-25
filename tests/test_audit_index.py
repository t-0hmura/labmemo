"""Regression tests for parsing, discovery, the per-vault SQLite index, search and the reference graph."""

from __future__ import annotations

import contextlib
import hashlib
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
from labmemo.config import ConfigError, ProjectSpec, Workspace, atomic_write, load_workspace, locked_dir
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
            '[Scaffold split] [Pending] Use scaffolds · "hold it"': "pending",
            "【骨格分割】〔保留〕使う · 「保留で」": "pending",
            '[Scaffold split] [retracted 2026-12-21] Use scaffolds · "ok"': "retracted",
            '[Scaffold split] Use the [Pending] set · "ok"': "active",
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

    def test_a_mark_after_the_title_leaves_the_title(self) -> None:
        self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-01 · Random split · "a"\n'
            'D2 2026-12-02 · [Scaffold split] [Pending] Use scaffolds · "hold it"\n  - replaces: D1\n'
            "D3 2026-12-03 · 【骨格分割】〔保留〕骨格で分ける · 「保留で」\n",
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            recs = [db.get_record(f"solubility-qsar:D{n}") for n in (1, 2, 3)]
            self.assertEqual([r["status"] for r in recs], ["active", "pending", "pending"])
            self.assertEqual([r["title"] for r in recs[1:]], ["Scaffold split", "骨格分割"])
            self.assertTrue(recs[1]["body"].startswith("Use scaffolds") and recs[2]["body"].startswith("骨格で分ける"))

    def test_wrapped_entries_keep_every_line(self) -> None:
        self.write(
            "work", "solubility-qsar", "AGENTS.md",
            text="# q\n\n## Constraints\nS1 Do not submit to the GPU queue\n   unless the PI approved the run in writing.\n"
            "- S2: Never delete raw data\n  that has no checksum.\n- Use RDKit 2024.09\n  - except for the legacy fingerprints\n"
            "- 塩を除いてから\n  正規化する\n- Keep seeds\n\n## State\n- ok\n",
        )
        self.write(
            "work", "solubility-qsar", "LOG.md",
            text="# L\n\n## 2026-12-20 incident: Scaler\n- Problem: x\n- Rule: Pass --scaler on test sets;\n  never pass --fit.\n"
            "- On: scripts/featurize.py,\n  scripts/train.py\n\n"
            "## 2026-12-19 incident: Lists\n- Rule: Check the manifest\n- On:\n  - raw/\n  - runs\n",
        )
        self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text="# d\n\n## P\n\n## Rejected\n× 2026-12-20 · Random split · Shared scaffolds leak\n  analogs into the test set\n"
            "  - reopen_when: one series\n  - by: alice\n- Time split\n  has no dates\n  - by: bob\n",
        )
        with MemoDB(self.workspace()) as db:
            db.refresh()
            conn = db.connect("personal")
            rows = conn.execute("SELECT id, body, line, end_line FROM records WHERE kind = 'constraint' ORDER BY line").fetchall()
            self.assertEqual(
                [(r["id"].split(":")[1], r["body"], r["line"], r["end_line"]) for r in rows],
                [
                    ("S1", "Do not submit to the GPU queue unless the PI approved the run in writing.", 4, 5),
                    ("S2", "Never delete raw data that has no checksum.", 6, 7),
                    ("C1", "Use RDKit 2024.09 - except for the legacy fingerprints", 8, 9),
                    ("C2", "塩を除いてから正規化する", 10, 11),
                    ("C3", "Keep seeds", 12, 12),
                ],
            )
            for name in ("featurize.py", "train.py"):
                hits = db.rules_for_paths([os.path.join(self.qsar, "scripts", name)])
                self.assertEqual([r["rule_text"] for r in hits], ["Pass --scaler on test sets; never pass --fit."], name)
            for name in ("raw", "runs"):
                self.assertEqual(len(db.rules_for_paths([os.path.join(self.qsar, name, "a.csv")])), 1, name)
            rejected = conn.execute("SELECT title, body, author, reopen_when FROM records WHERE kind = 'rejection' ORDER BY line").fetchall()
            self.assertEqual(
                [tuple(r) for r in rejected],
                [
                    ("Random split", "Random split · Shared scaffolds leak analogs into the test set", "alice", "one series"),
                    ("Time split has no dates", "Time split has no dates", "bob", ""),
                ],
            )

    def test_id_lists_are_split_at_commas(self) -> None:
        def depends(value: str) -> list[str]:
            p = self.write("work", "solubility-qsar", "DECISIONS.md", text=f'# d\n\n## P\nD7 2026-12-20 · Use it · "a"\n  - depends: {value}\n')
            return [e.dst_id for e in parse_decisions_file("personal", "p", p).edges if e.rel == "depends"]

        self.assertEqual(depends("My Project:D1, R&D:D2、溶解度予測:D3"), ["My Project:D1", "R&D:D2", "溶解度予測:D3"])
        self.assertEqual(depends("D1 D2, mol-prep:D3 (see Table 2)"), ["p:D1", "p:D2", "mol-prep:D3"])
        self.assertEqual(depends("chem-lab/mol-prep:D-20261220-bob-4c1e"), ["chem-lab/mol-prep:D-20261220-bob-4c1e"])
        for text, want in (("see R&D:D3 and model-v2.0:S1", {"R&D:D3", "model-v2.0:S1"}), ("see 溶解度予測:D3", set()), ("詳細はmol-prep:D3", {"mol-prep:D3"})):
            self.assertEqual({e.dst_id for e in parse_mod.extract_text_edges("p:D9", text, "personal", "p")}, want, text)

    def test_archive_headings_of_labmemo_01(self) -> None:
        text = (
            "# p — Archived decisions (verbatim, newest first)\n\n"
            "## 2026-12-09 retracted: wrong assay\nD5 2026-12-01 · Use assay A · \"a\"\n- D6 2026-12-02 · Use assay B · \"b\"\n\n"
            "## 2026-12-08 撤回：条件の誤り\nD4 2026-12-01 · 〜 · 「はい」\n\n"
            "## 2026-12-07 corrected by D9\nD3 2026-12-01 · Use DMSO · \"c\"\n\n"
            "## 2026-12-06 D8 で置き換え\nD2 2026-12-01〜03 · Keep salts · \"d\"\n\n"
            "## 2026-12-05 retracted: no longer needed\nD1 2026-12-01 · Random split · \"e\"\n\n"
            "D7 2026-12-10 · Appended by 0.2 · \"f\"\n  - by: alice\n"
        )
        p = self.write("work", "solubility-qsar", "log", "decisions_replaced.md", text=text)
        recs = parse_decisions_file("personal", "p", p, archived_file=True).records
        self.assertEqual(
            {r.id: r.status for r in recs},
            {"p:D5": "retracted", "p:D6": "retracted", "p:D4": "retracted", "p:D3": "superseded", "p:D2": "superseded", "p:D1": "retracted", "p:D7": "superseded"},
        )
        self.assertEqual(next(r for r in recs if r.id == "p:D2").title, "Keep salts")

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

    def test_scientific_labels_are_not_record_ids(self) -> None:
        self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text='# d\n\n## P\nD1 2026-12-01 · Keep salts · "a"\nD2 2026-12-01 · Use DMSO stocks · "b"\nD3 2026-12-01 · Use scaffolds · "c"\n',
        )
        self.write("work", "solubility-qsar", "AGENTS.md", text="# q\n\n## Constraints\nS1 Fit on train only\nS2 Keep seeds\n")
        with MemoDB(self.workspace()) as db:
            db.refresh()
            for prompt in (
                "redraw Table S2", "see Tables S1 and S2", "Fig. S1 and Supplementary Figure S2", "表S1と図 S2 を直す", "Scheme S1", "補足図S2",
                "the S1 pocket", "S1' subsite", "S1 ポケットに入る", "S2 site of the protease", "subsite S1",
                "dopamine D2 receptor", "D1/D2 receptors", "D2受容体の作動薬", "cyclin D1", "サイクリン D1", "vitamin D2", "ビタミンD3",
                "excited S1 state", "S1→S2 への遷移", "S1 状態",
            ):
                self.assertEqual(db.match_prompt_references(prompt, current_project="solubility-qsar"), [], prompt)
            for prompt, ids in (
                ("does S1 allow this?", ["S1"]), ("compare D1 and D2", ["D1", "D2"]), ("S2 の制約を確認", ["S2"]),
                ("Table 2 follows D3", ["D3"]), ("Table 2, D3", ["D3"]), ("D2's reason", ["D2"]),
                ("the receptor D3 describes", ["D3"]), ("受容体 D2、リガンド D3 の作り方", ["D2", "D3"]),
            ):
                got = [p["id"].split(":")[1] for p in db.match_prompt_references(prompt, current_project="solubility-qsar")]
                self.assertEqual(got, ids, prompt)

    def test_an_id_after_a_colon_belongs_to_the_named_project(self) -> None:
        self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD3 2026-12-01 · Use scaffolds · "c"\n')
        names = {"溶解度予測": "a", "model-v2.0": "b", "R&D": "c", "My Project": "d", "mol-prep": "e"}
        for n, d in names.items():
            self.write("work", d, "DECISIONS.md", text=f'# d\n\n## P\nD3 2026-12-01 · Choice of {d} · "c"\n')
        projects = {"solubility-qsar": self.qsar, **{n: {"path": os.path.join(self.base, "work", d), "aliases": [f"{d}-alias"]} for n, d in names.items()}}
        with MemoDB(self.workspace(projects=projects)) as db:
            db.refresh()
            ids = lambda q: [p["id"] for p in db.match_prompt_references(q, current_project="solubility-qsar") if p["kind"] == "decision"]  # noqa: E731
            for n in names:
                self.assertEqual(ids(f"see {n}:D3"), [f"{n}:D3"], n)
            self.assertEqual(ids("詳細は溶解度予測:D3 と、詳細はmol-prep:D3"), ["溶解度予測:D3", "mol-prep:D3"])
            self.assertEqual(ids("see e-alias:D3"), ["mol-prep:D3"])
            for q in ("see unknown:D3", "see 別の課題:D3", "see xmol-prep:D3"):
                self.assertEqual(ids(q), [], q)
            self.assertEqual(ids("why D3"), ["solubility-qsar:D3"])

    def test_project_pointer_describes_the_project(self) -> None:
        d = lambda n: os.path.join(self.base, "work", n)  # noqa: E731
        for n, text in (
            ("p1", "# p1 — Standardized SMILES desalting\n"),
            ("p2", "# p2 - Virtual screening of kinases\n"),
            ("p3", "# p3\n\n## Purpose\n- Predict logS from structure\n- Second\n"),
            ("p4", "# p4\n\n## Purpose\n- Describe the project objective.\n"),
            ("p5-name", "# p5-name\n\n## State\n- running\n"),
        ):
            self.write("work", n, "AGENTS.md", text=text)
        with MemoDB(self.workspace(projects={n: d(n) for n in ("p1", "p2", "p3", "p4", "p5-name")})) as db:
            db.refresh()
            labels = {p["id"]: p["label"] for p in db.match_prompt_references("p1 p2 p3 p4 p5-name", limit=9)}
            self.assertEqual(
                labels,
                {"p1": "Standardized SMILES desalting", "p2": "Virtual screening of kinases", "p3": "Predict logS from structure", "p4": "p4", "p5-name": "p5-name"},
            )
        table = self.write("projects.tsv", text=f"project\tpath\tsummary\np1\t{d('p1')}\tFrom the table\n")
        with MemoDB(self.workspace(projects=table)) as db:
            db.refresh()
            self.assertEqual([p["label"] for p in db.match_prompt_references("p1")], ["From the table"])

    def test_doi_in_the_front_matter_of_an_entry(self) -> None:
        self.write("shelf", "paper", "yang", "SUMMARY.md", text="---\ndoi: https://doi.org/10.1021/acs.jcim.9b00237\narxiv: 1904.01561\n---\n\n# Learned Representations\nText\n")
        with MemoDB(self.workspace(bookshelves=[os.path.join(self.base, "shelf")])) as db:
            db.refresh()
            for q in ("see 10.1021/acs.jcim.9b00237", "see arXiv:1904.01561"):
                self.assertEqual([p["id"] for p in db.match_prompt_references(q)], ["paper:paper/yang"], q)
            cited = {o["dst_id"] for o in db.refs_of("paper:paper/yang")["outgoing"] if o["rel"] == "cites_doi"}
            self.assertEqual(cited, {"10.1021/acs.jcim.9b00237", "arxiv:1904.01561"})
            self.assertEqual([h["id"] for h in db.search("10.1021/acs.jcim.9b00237")], ["paper:paper/yang"])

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

    def test_an_entry_is_hidden_together_with_its_original(self) -> None:
        original = os.path.join(self.item, "thesis.pdf")
        atomic_write(original, "%PDF")
        outside = self.write("nas", "deck.pptx", text="PK")
        deck = os.path.join(self.base, "shelf", "slides", "deck")
        atomic_write(os.path.join(deck, "SUMMARY.md"), f"---\ntype: slides\nsource_path: {outside}\n---\n\n# Vole deck\nsummary words DOI 10.1000/deck\n")
        atomic_write(os.path.join(deck, ".pages", "deck.txt"), "[Slide 1] volepage barrier\n")
        self.pages("thesis.txt", "[Page 1] volepage transfer\n")
        self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD1 2026-12-01 · Cites 10.1000/deck · "a"\n')
        entries = ("thesis:thesis/smith2026", "slides:slides/deck")
        for hidden, gone in (
            (original, {entries[0]}), (self.item, {entries[0]}), (outside, {entries[1]}), (deck, {entries[1]}),
            (os.path.join(self.base, "shelf"), set(entries)), (os.path.join(self.base, "elsewhere"), set()),
        ):
            restricted = self.write("restricted.tsv", text=f"path\n{hidden}\n")
            ws = self.workspace(bookshelves=[os.path.join(self.base, "shelf")], restricted_lists=[restricted])
            with MemoDB(ws) as db, self.subTest(hidden=hidden):
                db.refresh()
                shown = lambda q: {h["id"] for h in db.search(q, kind="shelf")}  # noqa: E731
                self.assertEqual((shown("volepage"), shown("")), (set(entries), set(entries)))
                with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
                    left = set(entries) - gone
                    self.assertEqual((shown("volepage"), shown("")), (left, left))
                    self.assertEqual({e for e in entries if db.get_record(e)}, left)
                    named = {p["id"] for p in db.match_prompt_references("see smith2026 and 10.1000/deck")}
                    self.assertEqual(named, left)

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

    def test_keywords_find_their_record(self) -> None:
        self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD1 2026-12-01 · Use scaffolds · "a"\nD2 2026-12-02 · Use DMSO · "b"\n')
        table = self.write("kw.tsv", text="solubility-qsar:D1\tBemis, 骨格分割\nmol-prep:D9\tmissing\n")
        with MemoDB(self.workspace(keywords=[table])) as db:
            db.refresh()
            ids = lambda q: [h["id"] for h in db.search(q)]  # noqa: E731
            self.assertEqual((ids("bemis"), ids("骨格")), (["solubility-qsar:D1"], ["solubility-qsar:D1"]))
            atomic_write(table, "solubility-qsar:D2\tMurcko\n")
            db.refresh()
            self.assertEqual((ids("bemis"), ids("murcko")), ([], ["solubility-qsar:D2"]))
            # An edited decision keeps its words
            self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD2 2026-12-02 · Use DMSO stocks · "b"\n')
            db.refresh()
            self.assertEqual((ids("murcko"), ids("stocks")), (["solubility-qsar:D2"], ["solubility-qsar:D2"]))
            os.unlink(table)
            db.refresh()
            self.assertEqual(ids("murcko"), [])

    def test_words_of_a_hidden_keyword_table(self) -> None:
        self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD1 2026-12-01 · Use scaffolds · "a"\nD2 2026-12-02 · Use DMSO · "b"\n')
        common = self.write("kw.tsv", text="solubility-qsar:D1\tbemis, shared\n")
        secret = self.write("kw_restricted.tsv", text="solubility-qsar:D1\tkoalakey, koalaother, shared\nsolubility-qsar:D2\tkoalaonly, koalatwo\n")
        ws = self.workspace(keywords=[common, secret], restricted_lists=[self.write("restricted.tsv", text=f"path\n{secret}\n")])

        def output(*argv: str) -> str:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                cli_main(["--config", self.cfg, *argv])
            return out.getvalue() + err.getvalue()

        def ids(db: MemoDB, q: str) -> list[str]:
            return [h["id"][-2:] for h in db.search(q)]

        def pointers(db: MemoDB, prompt: str) -> list[str]:
            return [p["id"][-2:] for p in db.match_prompt_references(prompt)]

        with MemoDB(ws) as db:
            db.refresh()
            self.assertEqual((ids(db, "bemis"), ids(db, "koalakey"), ids(db, "koalaonly")), (["D1"], ["D1"], ["D2"]))
            self.assertEqual((pointers(db, "koalakey koalaother"), pointers(db, "bemis koalakey")), (["D1"], ["D1"]))
            with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
                self.assertEqual((ids(db, "bemis"), ids(db, "shared")), (["D1"], ["D1"]))
                for word in ("koalakey", "koalaonly"):
                    self.assertEqual(ids(db, word), [], word)
                self.assertEqual((pointers(db, "koalakey koalaother"), pointers(db, "bemis koalakey"), pointers(db, "bemis shared")), ([], [], ["D1"]))
        # No output prints the words of any table, whoever asks
        for env in ({}, {"LABMEMO_WORKER": "1"}):
            with mock.patch.dict(os.environ, env):
                for argv in (
                    ("search", "scaffolds", "--json"), ("search", "", "--json"), ("show", "solubility-qsar:D1", "--json", "--history", "--refs"),
                    ("show", "solubility-qsar", "--task", "scaffolds", "--json"), ("check", "--json"),
                    ("hook", "claude", "--dry-run", "--prompt", "koalakey koalaother", "--cwd", self.qsar),
                ):
                    self.assertNotIn("koalak", output(*argv).replace("koalakey koalaother", ""), (env, argv))

    def test_a_doi_query_needs_the_whole_doi(self) -> None:
        for name, text in {
            "a": "see https://doi.org/10.1021/acs.jcim.9b00237.",
            "b": "DOI:10.1021/acs.jcim.9b002371 and 10.1021/acs.jcim.9b00999",
            "c": "10.1016/S0022-2836(05)80360-2",
            "d": "acs jcim 1021 notes",
        }.items():
            self.write("k", f"{name}.md", text=f"# {name}\n{text}\n")
        with MemoDB(self.workspace(knowledge=[os.path.join(self.base, "k")])) as db:
            db.refresh()
            for query, want in (
                ("10.1021/acs.jcim.9b00237", ["doc:a.md:lead"]),
                ("https://doi.org/10.1021/ACS.JCIM.9b00237", ["doc:a.md:lead"]),
                ("doi: 10.1021/acs.jcim.9b00999", ["doc:b.md:lead"]),
                ("10.1016/S0022-2836(05)80360-2", ["doc:c.md:lead"]),
                ("10.1021/acs.biochem.6c00723", []),
            ):
                self.assertEqual([h["id"] for h in db.search(query)], want, query)
            self.assertGreater(len(db.search("jcim 1021 notes")), 1)

    def test_long_notes_are_searchable_to_the_end(self) -> None:
        filler = "\n".join(f"line {n} about assays and stocks" for n in range(1200))
        late = f"\n\n### Late part\n{filler}\nThe macrocycle outlier, see mol-prep:D7\n"
        self.write("work", "solubility-qsar", "20261201_run", "README.md", text=f"# Run\n{filler}{late}")
        self.write("k", "guide.md", text=f"# Guide\n\n## Setup\n{filler}{late}")
        self.write("k", "line.md", text="# One\n" + "溶媒" * 9000 + "互変異性体\n")
        with MemoDB(self.workspace(knowledge=[os.path.join(self.base, "k")])) as db:
            db.refresh()
            hits = db.search("macrocycle outlier")
            self.assertEqual({h["id"].split(":")[0] for h in hits}, {"solubility-qsar", "doc"})
            for h in hits:
                with open(h["path"], encoding="utf-8") as fh:
                    near = fh.read().split("\n")[h["line"] - 1 :]
                self.assertTrue(any("macrocycle" in ln for ln in near[:200]), h["id"])
                self.assertEqual(h["page"], "Late part")
                self.assertIn("mol-prep:D7", {o["dst_id"] for o in db.refs_of(h["id"])["outgoing"]})
                self.assertTrue(db.get_record(h["id"])["body"].endswith("…"))
            self.assertEqual([h["id"] for h in db.search("互変異性体")], ["doc:line.md:lead"])
            self.assertEqual(len(db.search("assays stocks", kind="note")), 1)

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

    @contextlib.contextmanager
    def read_only_sandbox(self):
        """No index directory can be written; the one that exists can be read."""

        def local_index_dir(ws, *, need_write: bool = True) -> str:
            if need_write:
                raise ConfigError("No private local directory for the index")
            return self.cache

        os.chmod(self.cache, 0o500)
        try:
            with mock.patch.object(Workspace, "local_index_dir", local_index_dir):
                yield
        finally:
            os.chmod(self.cache, 0o700)

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli_main(["--config", self.cfg, *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_read_commands_use_an_index_that_cannot_be_written(self) -> None:
        lab = self.vault("chem-lab", "virtual-screen")
        atomic_write(os.path.join(lab, "virtual-screen", "DECISIONS.md"), '# d\n\n## P\nD1 2026-12-01 · Dock the library · "a"\n')
        dec = self.write("work", "solubility-qsar", "DECISIONS.md", text='# d\n\n## P\nD1 2026-12-01 · Use scaffolds · "a"\n')
        for held in (False, True):
            ws = self.workspace()
            db = MemoDB(ws)
            db.refresh()
            if not held:
                db.close()
            before = sorted(os.listdir(self.cache))
            with self.read_only_sandbox(), self.subTest(held=held):
                atomic_write(dec, '# d\n\n## P\nD1 2026-12-01 · Use scaffolds · "a"\nD2 2026-12-02 · Newer · "b"\n')
                for argv, want in (
                    (("search", "scaffolds"), "solubility-qsar:D1"), (("search", "library"), "chem-lab/virtual-screen:D1"),
                    (("show", "solubility-qsar:D1"), "Use scaffolds"),
                    (("hook", "claude", "--dry-run", "--prompt", "see solubility-qsar:D1"), "Use scaffolds"),
                ):
                    rc, out, err = self.run_cli(*argv)
                    self.assertEqual((rc, want in out), (0, True), (argv, out, err))
                    self.assertEqual(len(err.strip().splitlines()), 1, err)
                    self.assertIn("may be out of date", err)
                self.assertEqual(sorted(os.listdir(self.cache)), before)
                # Commands that write keep the error
                rc, _, err = self.run_cli("record", "log", "solubility-qsar", "T", "x")
                self.assertNotEqual(rc, 0)
            db.close()
            atomic_write(dec, '# d\n\n## P\nD1 2026-12-01 · Use scaffolds · "a"\n')

    def test_without_an_index_the_error_stays_one_line(self) -> None:
        self.workspace()
        os.makedirs(self.cache)
        with self.read_only_sandbox():
            rc, out, err = self.run_cli("search", "scaffolds")
        self.assertEqual((rc != 0, out, len(err.strip().splitlines())), (True, "", 1))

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

    def test_headings_inside_code_fences_are_text(self) -> None:
        proj = ProjectSpec("solubility-qsar", "personal", self.qsar)
        entry = (
            "## 2026-11-10 incident: Log format\n- Problem: the sample below\n\n{f}markdown\n## 2026-11-01 Not an entry\n"
            "- Rule: Not a rule.\n- On: scripts/none.py\n{f}\n- Rule: Quote samples.\n- On: scripts/log.py\n"
        )
        for fence in ("```", "~~~", "````"):
            text = f"# Log\n\n## 2026-12-25 Today\n- x\n\n{entry.format(f=fence)}\n## 2026-11-09 Older\n- y\n"
            path = self.write("work", "solubility-qsar", "LOG.md", text=text)
            with self.subTest(fence=fence):
                pf = parse_log_file("personal", proj, path, self.base)
                self.assertEqual([r.title for r in pf.records], ["Today", "incident: Log format", "Older"])
                self.assertIn("Not an entry", pf.records[1].body)
                self.assertEqual((pf.records[1].line, pf.records[1].end_line), (6, 16))
                self.assertEqual([(r.rel_path, r.rule_text) for r in pf.rules], [("scripts/log.py", "Quote samples.")])
        # A fence that is never closed hides nothing
        self.write("work", "solubility-qsar", "LOG.md", text="# Log\n\n## 2026-12-25 One\n```\n\n## 2026-12-24 Two\n- y\n")
        self.assertEqual([r.title for r in parse_log_file("personal", proj, path, self.base).records], ["One", "Two"])
        # A colon may follow the date
        self.write("work", "solubility-qsar", "LOG.md", text="# Log\n\n## 2026-12-25：塩の除去\n- x\n\n## 2026-12-24: Split\n- y\n\n## 2026-12-23\n- z\n")
        self.assertEqual(
            [(r.date, r.title) for r in parse_log_file("personal", proj, path, self.base).records],
            [("2026-12-25", "塩の除去"), ("2026-12-24", "Split"), ("2026-12-23", "2026-12-23")],
        )
        # An undated section is an entry of its own, so the dated one above keeps its extent and ID
        text = text.replace("## 2026-11-09 Older", "## 2026-11-09：Older")
        undated = "\n## Notes\n- open questions about logP\n"
        self.write("work", "solubility-qsar", "LOG.md", text=text + undated)
        pf = parse_log_file("personal", proj, path, self.base)
        self.assertEqual([(r.title, r.date) for r in pf.records[2:]], [("Older", "2026-11-09"), ("Notes", "")])
        text += undated
        # `check --tidy` moves the entry to its month as the index reads it, so its ID stays
        self.write("work", "solubility-qsar", "LOG.md", text=text)
        before = {r.id for r in parse_log_file("personal", proj, path, self.base).records}
        self.assertTrue(check_workspace(self.workspace(), tidy=True)["ok"])
        month = os.path.join(self.qsar, "log", "2026-11.md")
        after = [r.id for p in (path, month) for r in parse_log_file("personal", proj, p, self.base).records]
        self.assertEqual((len(after), set(after)), (4, before))

    def test_ids_of_labmemo_01(self) -> None:
        """The ID is `log:<date>:<first 6 hex digits of SHA-256(title)>`; repeats are numbered from the bottom."""
        proj = ProjectSpec("solubility-qsar", "personal", self.qsar)
        h6 = lambda text: hashlib.sha256(text.encode("utf-8")).hexdigest()[:6]  # noqa: E731
        rows = [
            ("## 2026-11-12 Batch run", "Batch run", "third"),
            ("## 2026-11-12：塩の除去  ", "：塩の除去", "x"),
            ("## 2026-11-12 Batch run", "Batch run", "second"),
            ("## 2026-11-11", "", "no title"),
            ("## 2026-11-10 incident: Scaler leak", "incident: Scaler leak", "- Rule: Fit on train only.\n- On: scripts/fit.py"),
            ("## 2026-11-12 Batch run", "Batch run", "first"),
            ("## 2026-11-09〜11-10 Survey", "〜11-10 Survey", "y"),
        ]
        text = "# Log\n\n" + "\n\n".join(f"{head}\n{body}" for head, _, body in rows) + "\n"
        path = self.write("work", "solubility-qsar", "LOG.md", text=text)

        def ids(p: str = path) -> dict[str, str]:
            return {r.body.splitlines()[0]: r.id.split(":", 1)[1] for r in parse_log_file("personal", proj, p, self.base).records}

        want = {
            "third": f"log:2026-11-12:{h6('Batch run')}~3",
            "x": f"log:2026-11-12:{h6('：塩の除去')}",
            "second": f"log:2026-11-12:{h6('Batch run')}~2",
            "no title": f"log:2026-11-11:{h6('')}",
            "- Rule: Fit on train only.": f"log:2026-11-10:{h6('incident: Scaler leak')}",
            "first": f"log:2026-11-12:{h6('Batch run')}",
            "y": f"log:2026-11-09:{h6('〜11-10 Survey')}",
        }
        self.assertEqual(ids(), want)
        # Entries added above and edited bodies change no ID
        atomic_write(path, text.replace("# Log\n", "# Log\n\n## 2026-11-12 Batch run\nfourth\n").replace("\ny\n", "\ny\nedited\n"))
        self.assertEqual({k: v for k, v in ids().items() if k != "fourth"}, want)
        self.assertEqual(ids()["fourth"], f"log:2026-11-12:{h6('Batch run')}~4")
        # The entries keep their IDs in the monthly file
        atomic_write(path, text)
        self.assertTrue(check_workspace(self.workspace(), tidy=True)["ok"])
        self.assertEqual(ids(os.path.join(self.qsar, "log", "2026-11.md")), want)

    def test_an_id_shared_by_two_log_files(self) -> None:
        self.write("work", "solubility-qsar", "LOG.md", text="# Log\n\n## 2026-11-10 Batch run\n- late ECFP note\n\n## 2026-11-09 Copy\n- same\n")
        self.write("work", "solubility-qsar", "log", "2026-11.md", text="# 2026-11\n\n## 2026-11-10 Batch run\n- D-MPNN run\n\n## 2026-11-09 Copy\n- same\n")
        with MemoDB(self.workspace()) as db:
            db.refresh()
            listed = db.integrity_check()["duplicate_ids"]
            # A copy that an interrupted rotation left is no conflict; another text under the same date and title is
            self.assertEqual(len(listed), 1)
            self.assertIn("2026-11.md:3 is not indexed", listed[0])

    def test_rejection_ids_of_labmemo_01(self) -> None:
        h6 = lambda text: hashlib.sha256(text.encode("utf-8")).hexdigest()[:6]  # noqa: E731
        p = self.write(
            "work", "solubility-qsar", "DECISIONS.md",
            text="# d\n\n## Rejected\n× 2026-07-19 · Random split · leaks\n- × 2026-07-19〜22 · Time split · no dates\n× 2026-07-19 · Random split · leaks\n",
        )
        recs = parse_decisions_file("personal", "solubility-qsar", p).records
        self.assertEqual(
            [(r.id.split(":", 1)[1], r.date, r.title) for r in recs],
            [
                (f"x:2026-07-19:{h6('Random split · leaks')}", "2026-07-19", "Random split"),
                (f"x:2026-07-19:{h6('〜22 · Time split · no dates')}", "2026-07-19", "Time split"),
                (f"x:2026-07-19:{h6('Random split · leaks')}~2", "2026-07-19", "Random split"),
            ],
        )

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
        queries = ["ECFP radius", "MPNN depth"]
        if not os.path.exists(os.path.join(self.base, "k", "SETUP.MD")):
            # Two file names that differ in case only exist side by side on a case-sensitive filesystem
            self.write("k", "setup.md", text="# Two\n\n## Install\nsalt stripping\n")
            queries.append("salt stripping")
        with MemoDB(self.workspace(knowledge=[os.path.join(self.base, "k")])) as db:
            db.refresh()
            ids = {db.search(q)[0]["id"].lower() for q in queries}
            self.assertEqual(len(ids), len(queries))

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
                             {"undecodable_files": 0, "duplicate_ids": 1, "stale_premises": 1, "superseded_citations": 0, "broken_rule_paths": 1})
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

    def test_check_names_record_files_that_are_not_utf8(self) -> None:
        bad = os.path.join(self.qsar, "DECISIONS.md")
        with open(bad, "wb") as fh:
            fh.write('# 決定\n\n## 方針\nD1 2026-12-01 ・ 骨格分割を使う ・ 「はい」\n'.encode("shift_jis"))
        self.write("work", "mol-prep", "LOG.md", text="# L\n\n## 2026-12-24 Kept\n- a real \ufffd character\n")
        ws = self.workspace()
        with MemoDB(ws) as db:
            db.refresh()
            listed = db.integrity_check()["undecodable_files"]
            self.assertEqual(len(listed), 1)
            self.assertIn(bad, listed[0])
        self.assertTrue(any(bad in w and "UTF-8" in w for w in check_workspace(ws)["warnings"]))
        atomic_write(bad, "# d\n")
        with MemoDB(ws) as db:
            db.refresh()
            self.assertEqual(db.integrity_check()["undecodable_files"], [])

    def test_history_is_complete_and_ends_on_cycles(self) -> None:
        chain = "".join(f'D{n} 2026-12-01 · V{n} · "x"\n' + (f"  - replaces: D{n - 1}\n" if n > 1 else "") for n in range(1, 31))
        self.write("work", "solubility-qsar", "DECISIONS.md", text=f"# d\n\n## P\n{chain}")
        self.write("work", "mol-prep", "DECISIONS.md", text='# d\n\n## P\nD1 2026-12-01 · A · "x"\n  - replaces: D2\nD2 2026-12-02 · B · "x"\n  - replaces: D1\n')
        with MemoDB(self.workspace()) as db:
            db.refresh()
            for start in ("D1", "D15", "D30"):
                self.assertEqual([h["id"].split(":")[1] for h in db.history_chain(f"solubility-qsar:{start}")], [f"D{n}" for n in range(1, 31)], start)
            self.assertEqual(sorted(h["id"] for h in db.history_chain("mol-prep:D1")), ["mol-prep:D1", "mol-prep:D2"])

    def test_rule_target_reached_through_a_link(self) -> None:
        real = os.path.join(self.base, "scratch", "alice")
        os.makedirs(os.path.join(real, "q", "scripts"))
        os.makedirs(os.path.join(self.base, "store"))
        os.symlink(real, os.path.join(self.base, "scr"))
        root = os.path.join(self.base, "scr", "q")
        os.symlink(os.path.join(self.base, "store"), os.path.join(root, "data"))
        rel = lambda target: parse_mod.normalize_rule_target(target, root, self.base)[0]  # noqa: E731
        for target in (os.path.join(real, "q", "scripts", "f.py"), os.path.join(root, "scripts", "f.py"), "scripts/f.py"):
            self.assertEqual(rel(target), "scripts/f.py", target)
        self.assertEqual(rel(os.path.join(root, "data", "raw.csv")), "data/raw.csv")
        self.assertEqual(rel(os.path.join(real, "q")), "")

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

    def test_a_shortened_rule_text_shows_its_cut(self) -> None:
        for words, cut in ((60, False), (120, True)):
            self.write(
                "k", "rule-3.md",
                text=f"---\nid: doc:rule-3\nkind: rule\non: {self.qsar}/a.py\n---\n\n# Order\n\n" + "check " * words + "end\n",
            )
            with MemoDB(self.workspace(knowledge=[os.path.join(self.base, "k")])) as db:
                db.refresh()
                text = db.rules_for_paths([os.path.join(self.qsar, "a.py")])[0]["rule_text"]
                self.assertEqual((text.endswith("…"), text.endswith("end")), (cut, not cut))
                self.assertLessEqual(len(text), len("Order: ") + parse_mod.RULE_TEXT_CHARS)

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

    def test_more_credential_forms(self) -> None:
        value = "s3cretVal" + "ue1234567890"
        for name, text in {
            "PGPASSWORD": f"PGPASSWORD={value} psql",
            "clientSecret": f'"clientSecret": "{value}"',
            "accessToken": f"accessToken: {value}",
            "apiKey": f"const apiKey = '{value}'",
            "URL": f"postgres://alice:{value}@db.example.org/x",
            "JWT": "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0In0." + value,
            "Basic": "Authorization: Basic " + value + "==",
            "Slack webhook": "https://hooks.slack.com/" + "services/T000/B000/" + value,
            "npm": "npm_" + value + "abcdefgh",
            "PyPI": "pypi-" + "AgEIcHlwaS5vcmc" + value,
        }.items():
            with self.subTest(name=name):
                self.assertIsNotNone(detect_secret(text))
                self.assertNotIn(value, redact_secrets(f"before {text} after"))
        for text in (
            "postgres://user:<password>@localhost/db",
            "postgres://user:password@localhost/db",
            "https://user:${PASSWORD}@host/x",
            "see http://localhost:8080/@scope and git@github.com:lab/repo.git",
            "10.1021/jm9602928, 12:30:45@noon",
            "primaryKey: compound_id, maxTokens: 4096000000, sortKey = molecular_weight",
            "npm_config_registry and pypi-publish-action-release-v1",
            "the clientSecret field and the accessToken header",
            '{"clientSecret": "<your-secret>", "accessToken": "${TOKEN}"}',
        ):
            self.assertIsNone(detect_secret(text), text)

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
