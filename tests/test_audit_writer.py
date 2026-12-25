"""Regression tests for record writing: decisions, retraction, logs, notes, keywords, and `check --tidy`."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from labmemo import writer as writer_mod
from labmemo.cli import main
from labmemo.config import ConfigError, atomic_write, load_workspace
from labmemo.db import MemoDB
from labmemo.hook import SessionState
from labmemo.setup import check_workspace, init_workspace, mount_shared_space, register_project_in_config
from labmemo.writer import WriteError, Writer, scaffold_project_files, tidy_workspace

TODAY = "2026-12-25"
FAKE_CREDENTIAL = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2"


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _write_bytes(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _fail_write_to(basename: str):
    """Patch ``atomic_write`` in the writer so that writing a file called ``basename`` fails."""

    def fake(path: str, content: str, **kw: object) -> None:
        if os.path.basename(path) == basename:
            raise OSError(28, "No space left on device", path)
        atomic_write(path, content, **kw)

    return mock.patch.object(writer_mod, "atomic_write", fake)


class WriterTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = os.path.realpath(self._tmp.name)
        self.cfg = os.path.join(self.base, "personal", "config.json")
        env = {
            "LABMEMO_CACHE_DIR": os.path.join(self.base, "cache"),
            "LABMEMO_CONFIG": self.cfg,
            "XDG_STATE_HOME": os.path.join(self.base, "state"),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.lab = os.path.join(self.base, "chem-lab")
        self.nda = os.path.join(self.base, "nda-vault")
        init_workspace(config_path=self.cfg, user="alice")
        init_workspace(shared_dir=self.lab)
        init_workspace(shared_dir=self.nda, isolated=True)
        ws = load_workspace(self.cfg)
        mount_shared_space(ws, "chem-lab", self.lab, apply=True)
        mount_shared_space(ws, "nda-vault", self.nda, isolated=True, apply=True)
        ws = load_workspace(self.cfg)
        self.qsar = os.path.join(self.base, "work", "solubility-qsar")
        self.screen = os.path.join(self.base, "work", "virtual-screen")
        self.prep = os.path.join(self.lab, "mol-prep")
        register_project_in_config(ws.personal, "solubility-qsar", self.qsar)
        register_project_in_config(ws.personal, "virtual-screen", self.screen)
        register_project_in_config(ws.shared_spaces["chem-lab"], "mol-prep", self.prep)
        self.ws = load_workspace(self.cfg)
        self.db = MemoDB(self.ws)
        self.addCleanup(self.db.close)
        self.w = Writer(self.ws, self.db, today=TODAY)

    def decisions(self, root: str) -> str:
        return _read(os.path.join(root, "DECISIONS.md"))

    def archive(self, root: str) -> str:
        path = os.path.join(root, "log", "decisions_replaced.md")
        return _read(path) if os.path.isfile(path) else ""

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(list(argv))
        return rc, out.getvalue(), err.getvalue()


class ArchiveOrderTests(WriterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.w.decide("solubility-qsar", "Use a random split", "random first", title="Random split")
        self.w.decide("solubility-qsar", "Use ECFP4 features", "ecfp4", title="ECFP4")

    def test_failed_archive_write_leaves_the_active_decision(self) -> None:
        before = self.decisions(self.qsar)
        with _fail_write_to("decisions_replaced.md"):
            with self.assertRaises(OSError):
                self.w.retract("solubility-qsar", "D2", "Superseded by D-MPNN")
            with self.assertRaises(OSError):
                self.w.decide("solubility-qsar", "Use a scaffold split", "scaffold", replaces=["D1"])
        self.assertEqual(self.decisions(self.qsar), before)
        nxt = self.w.decide("solubility-qsar", "Strip salts first", "strip")
        self.assertEqual(nxt["id"], "solubility-qsar:D3")

    def test_unusable_log_directory_is_refused_before_any_write(self) -> None:
        before = self.decisions(self.qsar)
        log_path = os.path.join(self.qsar, "log")
        atomic_write(log_path, "output of a docking run\n")
        with self.assertRaisesRegex(WriteError, "log"):
            self.w.decide("solubility-qsar", "Use a scaffold split", "scaffold", replaces=["D1"])
        with self.assertRaisesRegex(WriteError, "log"):
            self.w.retract("solubility-qsar", "D1", "No longer used")
        self.assertEqual(self.decisions(self.qsar), before)
        self.assertEqual(_read(log_path), "output of a docking run\n")

    def test_retry_after_failed_active_write_archives_once(self) -> None:
        with _fail_write_to("DECISIONS.md"):
            with self.assertRaises(OSError):
                self.w.decide("solubility-qsar", "Use a scaffold split", "scaffold", replaces=["D1"])
            with self.assertRaises(OSError):
                self.w.retract("solubility-qsar", "D2", "First reason")
        self.assertIn("Use a random split", self.decisions(self.qsar))
        self.assertIn("Use ECFP4 features", self.decisions(self.qsar))

        res = self.w.decide("solubility-qsar", "Use a scaffold split", "scaffold", replaces=["D1"])
        self.assertEqual(res["id"], "solubility-qsar:D3")
        self.w.retract("solubility-qsar", "D2", "Second reason")
        archive = self.archive(self.qsar)
        self.assertEqual(archive.count("Use a random split"), 1)
        self.assertEqual(archive.count("Use ECFP4 features"), 1)
        self.assertIn("[retracted 2026-12-25: Second reason]", archive)
        self.assertNotIn("First reason", archive)
        self.assertEqual(archive.count("  - status: retracted"), 1)
        active = self.decisions(self.qsar)
        self.assertNotIn("Use a random split", active)
        self.assertNotIn("Use ECFP4 features", active)


class QualifiedIdTests(WriterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.w.decide("solubility-qsar", "Use a random split", "random first")
        self.w.decide("virtual-screen", "Dock with rigid receptors", "rigid")
        self.shared_id = self.w.decide("chem-lab/mol-prep", "Strip salts", "strip", sequential_id=True)["id"]
        self.assertEqual(self.shared_id, "chem-lab/mol-prep:D1")

    def test_ids_of_other_projects_and_vaults_are_refused(self) -> None:
        before = self.decisions(self.qsar)
        for foreign in ("virtual-screen:D1", "chem-lab/mol-prep:D1", "chem-lab/solubility-qsar:D1"):
            with self.subTest(foreign=foreign):
                with self.assertRaisesRegex(WriteError, re.escape(foreign)):
                    self.w.decide("solubility-qsar", "Use a scaffold split", "scaffold", replaces=[foreign])
                with self.assertRaisesRegex(WriteError, re.escape(foreign)):
                    self.w.decide("solubility-qsar", "Use a scaffold split", "scaffold", corrects=[foreign])
                with self.assertRaisesRegex(WriteError, re.escape(foreign)):
                    self.w.retract("solubility-qsar", foreign, "Wrong project")
        self.assertEqual(self.decisions(self.qsar), before)
        self.assertEqual(self.archive(self.qsar), "")

    def test_own_qualified_ids_are_accepted(self) -> None:
        res = self.w.decide("solubility-qsar", "Use a scaffold split", "scaffold", replaces=["solubility-qsar:D1"])
        self.assertIn("  - replaces: D1\n", res["entry"] + "\n")
        self.assertEqual(self.db.get_record("solubility-qsar:D1")["status"], "superseded")
        self.w.retract("solubility-qsar", "personal/solubility-qsar:D2", "Not needed")
        self.assertEqual(self.db.get_record("solubility-qsar:D2")["status"], "retracted")
        self.w.retract("chem-lab/mol-prep", "chem-lab/mol-prep:D1", "Not needed")
        self.assertEqual(self.db.get_record("chem-lab/mol-prep:D1")["status"], "retracted")

    def test_ids_match_without_regard_to_case(self) -> None:
        w = self.w
        w.decide("solubility-qsar", "Use ECFP4 features", "ecfp4")
        res = w.decide("solubility-qsar", "Use a scaffold split", "scaffold", replaces=["d1"], corrects=["Solubility-QSAR:d2"])
        self.assertIn("  - replaces: D1\n  - corrects: D2\n", res["entry"])
        self.assertEqual(w.retract("solubility-qsar", "d3", "No longer used")["id"], "solubility-qsar:D3")
        shared = w.decide("chem-lab/mol-prep", "Neutralize after stripping", "neutralize", author_override="Bob")["id"]
        self.assertIn("-Bob-", shared)
        self.assertEqual(w.retract("chem-lab/mol-prep", shared.lower(), "No longer used")["id"], shared)
        for rid in ("solubility-qsar:D1", "solubility-qsar:D2", "solubility-qsar:D3", shared):
            self.assertNotEqual(self.db.get_record(rid)["status"], "active")

    def test_same_vault_dependency_is_written_without_the_mount_name(self) -> None:
        res = self.w.decide("chem-lab/mol-prep", "Neutralize after stripping", "neutralize", depends=[self.shared_id])
        self.assertIn("  - depends: mol-prep:D1\n", res["entry"] + "\n")

        other_cfg = os.path.join(self.base, "bob", "config.json")
        init_workspace(config_path=other_cfg, user="bob")
        mount_shared_space(load_workspace(other_cfg), "chemlab-vault", self.lab, apply=True)
        res2 = check_workspace(load_workspace(other_cfg))
        self.assertEqual([x for x in res2["warnings"] if "mol-prep" in x], [])

    def test_bare_project_name_selects_only_the_active_vault(self) -> None:
        before = self.decisions(self.prep)
        for call in (
            lambda: self.w.decide("mol-prep", "Keep counterions", "keep"),
            lambda: self.w.log("mol-prep", "Salt stripping", ["done"]),
            lambda: self.w.retract("mol-prep", "D1", "No"),
        ):
            with self.assertRaisesRegex(ConfigError, "chem-lab"):
                call()
        self.assertEqual(self.decisions(self.prep), before)
        ok = self.w.decide("mol-prep", "Keep counterions", "keep", space="chem-lab")
        self.assertTrue(ok["id"].startswith("chem-lab/mol-prep:D-"))


class EncodingTests(WriterTestBase):
    SJIS = "# 溶解度\n\n## 2026-12-01 塩の除去\n- 対イオンを除去\n".encode("cp932")

    def assert_refused_unchanged(self, path: str, call) -> None:
        _write_bytes(path, self.SJIS)
        with self.assertRaisesRegex(WriteError, "UTF-8"):
            call()
        self.assertEqual(_read_bytes(path), self.SJIS)

    def test_non_utf8_files_are_refused_unchanged(self) -> None:
        w = self.w
        w.decide("solubility-qsar", "Use a random split", "random first")
        dec, log = os.path.join(self.qsar, "DECISIONS.md"), os.path.join(self.qsar, "LOG.md")
        good_log = _read_bytes(log)
        self.assert_refused_unchanged(log, lambda: w.log("solubility-qsar", "Salt stripping", ["done"]))
        track = os.path.join(self.qsar, "AGENTS.md")
        track_before = _read_bytes(track)
        self.assert_refused_unchanged(log, lambda: w.done("solubility-qsar", 1))
        self.assertEqual(_read_bytes(track), track_before)
        _write_bytes(log, good_log)

        self.assert_refused_unchanged(track, lambda: w.done("solubility-qsar", 1))
        good_dec = _read_bytes(dec)
        arch = os.path.join(self.qsar, "log", "decisions_replaced.md")
        self.assert_refused_unchanged(arch, lambda: w.retract("solubility-qsar", "D1", "No"))
        self.assert_refused_unchanged(arch, lambda: w.decide("solubility-qsar", "Scaffold", "ok", replaces=["D1"]))
        self.assertEqual(_read_bytes(dec), good_dec)
        self.assert_refused_unchanged(dec, lambda: w.decide("solubility-qsar", "Scaffold", "ok"))
        self.assert_refused_unchanged(dec, lambda: w.reject("solubility-qsar", "Random split", "Leaks"))

    def test_non_utf8_keyword_table_is_left_unchanged(self) -> None:
        table = os.path.join(self.ws.personal.default_knowledge_dir, "keywords.tsv")
        _write_bytes(table, "solubility-qsar:D9\t塩\n".encode("cp932"))
        before = _read_bytes(table)
        res = self.w.decide("solubility-qsar", "Use a random split", "random", keywords=["split"])
        self.assertEqual(res["id"], "solubility-qsar:D1")
        self.assertTrue(any("UTF-8" in x for x in res["write_warnings"]))
        self.assertEqual(_read_bytes(table), before)

    def test_tidy_skips_a_non_utf8_log(self) -> None:
        log = os.path.join(self.qsar, "LOG.md")
        _write_bytes(log, self.SJIS)
        res = tidy_workspace(self.ws, self.db, today="2027-01-02")
        self.assertEqual(_read_bytes(log), self.SJIS)
        self.assertFalse(os.path.exists(os.path.join(self.qsar, "log", "2026-12.md")))
        self.assertTrue(any("solubility-qsar" in s and "UTF-8" in s for s in res["skipped"]))


class LineEndTests(WriterTestBase):
    """Only a newline ends a line of a record file, and CRLF files keep their line ends."""

    SEPARATORS = "\u2028\u2029\x85\x0b\x0c\x1c"

    def put(self, fn: str, text: str, eol: str = "\n") -> str:
        path = os.path.join(self.qsar, fn)
        _write_bytes(path, text.replace("\n", eol).encode())
        return path

    def assert_only_added(self, path: str, before: bytes, added: str, eol: str = "\n") -> None:
        block = f"{added}\n".replace("\n", eol).encode()
        after = _read_bytes(path)
        self.assertEqual(after.count(block), 1, after)
        self.assertEqual(after.replace(block, b"", 1), before)

    def test_rewrites_change_only_the_intended_lines(self) -> None:
        w, name = self.w, "solubility-qsar"
        for eol in ("\n", "\r\n"):
            for sep in self.SEPARATORS:
                with self.subTest(eol=eol, sep=sep):
                    kept = f'D1 2026-12-01 · Report RMSE{sep}and MAE · "both{sep}please"\n  - evidence: Table{sep}1'
                    moved = f'D2 2026-12-02 · Split{sep}at random · "random"\n  - by: alice'
                    head = "# solubility-qsar\n\n## Decisions\n"
                    dec = self.put("DECISIONS.md", f"{head}{kept}\n{moved}\n\n## Rejected\n", eol)
                    arch = self.put("log/decisions_replaced.md", f"# Replaced\n\nD0 2026-11-01 · Old{sep}plan · \"x\"\n", eol)
                    before, arch_before = _read_bytes(dec), _read_bytes(arch)
                    self.assert_only_added(dec, before, w.decide(name, "Use ECFP4", "ecfp4")["entry"], eol)
                    _write_bytes(dec, before)
                    self.assert_only_added(dec, before, w.reject(name, "Leave-one-out", "Too slow")["entry"], eol)
                    _write_bytes(dec, before)

                    res = w.decide(name, "Use a scaffold split", "scaffold", replaces=["D2"])
                    without = before.replace(f"{moved}\n".replace("\n", eol).encode(), b"")
                    self.assert_only_added(dec, without, res["entry"], eol)
                    self.assert_only_added(arch, arch_before, f"\n{moved}", eol)
                    w.retract(name, "D1", "Not needed")
                    text = kept.replace('please"', 'please" [retracted 2026-12-25: Not needed]')
                    self.assertIn(f"{text}\n  - status: retracted\n".replace("\n", eol).encode(), _read_bytes(arch))

    def test_logs_status_files_and_keywords_keep_their_lines(self) -> None:
        w, name = self.w, "solubility-qsar"
        for eol in ("\n", "\r\n"):
            for sep in self.SEPARATORS:
                with self.subTest(eol=eol, sep=sep):
                    new = f"## 2026-12-01 Salt{sep}list\n- 1204{sep}salts\n"
                    old = f"## 2026-11-10 Plate{sep}map\n- shifted{sep}rows\n"
                    log = self.put("LOG.md", f"# Log\n\n{new}\n{old}", eol)
                    month = self.put("log/2026-11.md", f"# 2026-11\n\n## 2026-11-02 Pool{sep}size\n- 96\n", eol)
                    track = self.put("AGENTS.md", f"# Q\n\n## State\n- ok{sep}so far\n\n## Open work\n1. Dock\n2. Plot{sep}it\n", eol)
                    before, month_before, track_before = _read_bytes(log), _read_bytes(month), _read_bytes(track)
                    self.assert_only_added(log, before, w.log(name, "Docking", ["done"])["entry"] + "\n", eol)
                    w.done(name, 1)
                    self.assertEqual(_read_bytes(track), track_before.replace(f"1. Dock{eol}".encode(), b""))
                    _write_bytes(log, before)
                    tidy_workspace(self.ws, self.db, today=TODAY)
                    self.assertEqual(_read_bytes(log), f"# Log\n\n{new}".replace("\n", eol).encode())
                    self.assertEqual(_read_bytes(month), month_before + f"\n{old}".replace("\n", eol).encode())
        table = os.path.join(self.ws.personal.default_knowledge_dir, "keywords.tsv")
        _write_bytes(table, "solubility-qsar:D9\tsalt\u2028list\r\n".encode())
        w.decide(name, "Use ECFP4", "ecfp4", keywords=["ecfp4"])
        self.assertTrue(_read_bytes(table).startswith("solubility-qsar:D9\tsalt\u2028list\r\n".encode()))

    def test_mixed_line_ends_stay_as_they_are(self) -> None:
        dec = self.put("DECISIONS.md", "")
        before = b'# Q\r\n\n## Decisions\r\nD1 2026-12-01 \xc2\xb7 Split \xc2\xb7 "a"\r\n  - by: alice\n\n## Rejected\r\n'
        _write_bytes(dec, before)
        entry = self.w.decide("solubility-qsar", "Use ECFP4", "ecfp4")["entry"]
        self.assertIn(b"D2 2026-12-25", _read_bytes(dec))
        self.assertEqual(_read_bytes(dec).replace(f"{entry}\n".encode(), b"").rstrip(), before.rstrip())


class DistributedIdTests(WriterTestBase):
    def test_colliding_suffixes_get_distinct_ids(self) -> None:
        with mock.patch.object(writer_mod.time, "time_ns", return_value=1):
            first = self.w.decide("chem-lab/mol-prep", "Strip salts", "strip")["id"]
            second = self.w.decide("chem-lab/mol-prep", "Strip salts", "strip again")["id"]
            self.assertNotEqual(first, second)
            self.w.retract("chem-lab/mol-prep", first, "Duplicate")
            third = self.w.decide("chem-lab/mol-prep", "Strip salts", "strip a third time")["id"]
        self.assertEqual(len({first, second, third}), 3)
        for rid in (first, second, third):
            self.assertRegex(rid, r"^chem-lab/mol-prep:D-20261225-alice-[0-9a-f]{4}$")
            self.assertIsNotNone(self.db.get_record(rid))


    def test_recorders_that_differ_in_case_get_distinct_ids(self) -> None:
        with mock.patch.object(writer_mod, "short_hash", side_effect=["ab12", "ab12", "cd34"]):
            first = self.w.decide("chem-lab/mol-prep", "Strip salts", "strip", author_override="Bob")["id"]
            second = self.w.decide("chem-lab/mol-prep", "Keep zwitterions", "keep", author_override="bob")["id"]
        self.assertEqual((first[-8:], second[-8:]), ("Bob-ab12", "bob-cd34"))


class NoteTests(WriterTestBase):
    def test_same_title_and_body_for_two_projects_make_two_notes(self) -> None:
        a = self.w.note("knowhow", "Salt stripping", "Strip before splitting.", project="solubility-qsar")
        b = self.w.note("knowhow", "Salt stripping", "Strip before splitting.", project="virtual-screen")
        self.assertNotEqual(a["path"], b["path"])
        self.assertIn("project: solubility-qsar\n", _read(a["path"]))
        self.assertIn("project: virtual-screen\n", _read(b["path"]))
        again = self.w.note("knowhow", "Salt stripping", "Strip before splitting.", project="solubility-qsar")
        self.assertEqual(again["path"], a["path"])

    def test_edited_note_is_not_overwritten(self) -> None:
        a = self.w.note("knowhow", "Salt stripping", "Strip before splitting.")
        edited = _read(a["path"]) + "\nKeep zwitterions.\n"
        atomic_write(a["path"], edited)
        b = self.w.note("knowhow", "Salt stripping", "Strip before splitting.")
        self.assertNotEqual(a["path"], b["path"])
        self.assertEqual(_read(a["path"]), edited)

    def test_rule_target_is_resolved_against_the_project(self) -> None:
        for proj, root, space in (
            ("solubility-qsar", self.qsar, None),
            ("mol-prep", self.prep, "chem-lab"),
        ):
            with self.subTest(project=proj):
                target = os.path.join(root, "scripts", "featurize.py")
                atomic_write(target, "print('featurize')\n")
                self.w.note(
                    "rule", f"Scaler rule for {proj}", "Never fit on test data.", project=proj,
                    on="scripts/featurize.py", space=space,
                )
                hits = self.db.rules_for_paths([target])
                self.assertEqual([h["project"] for h in hits], [proj])
        self.assertEqual(self.db.integrity_check()["broken_rule_paths"], [])

    def test_rule_target_without_project_is_resolved_against_the_cwd(self) -> None:
        script = os.path.join(self.screen, "scripts", "dock.py")
        os.makedirs(os.path.dirname(script))
        atomic_write(script, "print('dock')\n")
        old = os.getcwd()
        os.chdir(self.screen)
        self.addCleanup(os.chdir, old)
        self.w.note("rule", "Docking box", "Reuse the box file.", on="scripts/dock.py")
        self.assertEqual(len(self.db.rules_for_paths([script])), 1)

    def test_shared_rule_target_is_stored_relative_to_the_vault(self) -> None:
        note = self.w.note("rule", "Salt list", "Do not edit.", project="chem-lab/mol-prep", on="salts/", space="chem-lab")
        text = _read(note["path"])
        self.assertIn("on: mol-prep/salts/\n", text)
        self.assertNotIn(self.base, text)

    def test_unknown_project_with_a_target_is_refused(self) -> None:
        with self.assertRaisesRegex(WriteError, "mol-perp"):
            self.w.note("rule", "Salt list", "Do not edit.", project="mol-perp", on="salts/")

    def test_note_from_an_isolated_vault_stays_there(self) -> None:
        ws = load_workspace(self.cfg, space="nda-vault")
        with MemoDB(ws) as db:
            w = Writer(ws, db, today=TODAY)
            kdir = ws.personal.default_knowledge_dir
            before = sorted(os.listdir(kdir)) if os.path.isdir(kdir) else []
            with self.assertRaises(ConfigError):
                w.note("knowhow", "Lead series", "Confidential.", space="personal")
            self.assertEqual(sorted(os.listdir(kdir)) if os.path.isdir(kdir) else [], before)

    def test_incident_keeps_the_slash_of_a_planned_directory(self) -> None:
        os.makedirs(os.path.join(self.lab, "assay"))
        for project, root in (("solubility-qsar", self.qsar), ("chem-lab/mol-prep", self.prep)):
            targets = ["raw/", os.path.join(root, "plates") + "/", "scripts/train.py"]
            if root == self.prep:
                targets.append("../assay/")
            inc = self.w.incident(project, "Raw data edited", ["Problem: rows lost"], rule="Never write there.", on=targets)
            stored = "raw/, plates/, scripts/train.py" + (", ../assay/" if root == self.prep else "")
            self.assertIn(f"- On: {stored}\n", inc["entry"] + "\n")
            for below in ("raw/new_file.csv", "plates/p1/a.csv"):
                with self.subTest(project=project, below=below):
                    hits = self.db.rules_for_paths([os.path.join(root, below)], space="all")
                    self.assertEqual([h["rule_text"] for h in hits], ["Never write there."])

    def test_target_below_a_linked_directory_is_stored_as_the_project_sees_it(self) -> None:
        for project, root, space in (("solubility-qsar", self.qsar, None), ("mol-prep", self.prep, "chem-lab")):
            scratch = os.path.join(self.base, "scratch", project)
            for link, place in (("scripts", "scripts"), (os.path.join("data", "raw"), "raw")):
                os.makedirs(os.path.join(scratch, place))
                os.makedirs(os.path.dirname(os.path.join(root, link)), exist_ok=True)
                os.symlink(os.path.join(scratch, place), os.path.join(root, link))
                stored = f"{link}/f.py"
                for n, typed in enumerate((stored, os.path.join(root, stored), os.path.join(scratch, place, "f.py"))):
                    with self.subTest(project=project, typed=typed):
                        rule = f"Rule {n} for {stored}."
                        inc = self.w.incident(project, "Overwritten", ["Problem: lost"], rule=rule, on=[typed], space=space)
                        self.assertIn(f"- On: {stored}\n", inc["entry"] + "\n")
                        hits = self.db.rules_for_paths([os.path.join(root, stored)], space="all")
                        self.assertIn(rule, [h["rule_text"] for h in hits])
        note = self.w.note("rule", "Script rule", "Keep it.", project="mol-prep", on="scripts/f.py", space="chem-lab")
        self.assertIn("on: mol-prep/scripts/f.py\n", _read(note["path"]))

        # A path that no link of the project leads to stays as typed
        for typed in (os.path.join(self.base, "scratch", "other.py"), os.path.join(self.base, "personal", "RULES.md")):
            with self.subTest(typed=typed):
                inc = self.w.incident("solubility-qsar", "Overwritten", ["Problem: lost"], rule="Keep it.", on=[typed])
                self.assertIn(f"- On: {typed}\n", inc["entry"] + "\n")

    def test_incident_target_in_another_project_of_the_vault_round_trips(self) -> None:
        target = os.path.join(self.lab, "assay", "plates.csv")
        os.makedirs(os.path.dirname(target))
        atomic_write(target, "plate\n")
        inc = self.w.incident("chem-lab/mol-prep", "Plate map edited", ["Problem: rows shifted"],
                              rule="Do not edit plate maps.", on=[target])
        self.assertNotIn(self.base, inc["entry"])
        self.assertEqual([h["rule_text"] for h in self.db.rules_for_paths([target])], ["Do not edit plate maps."])


class SharedCheckTests(WriterTestBase):
    def test_every_written_field_is_checked(self) -> None:
        w = self.w
        before = self.decisions(self.prep)
        for field, value in (
            ("topic", FAKE_CREDENTIAL),
            ("keywords", ["salt", FAKE_CREDENTIAL]),
            ("title", FAKE_CREDENTIAL),
            ("evidence", FAKE_CREDENTIAL),
            ("reopen_when", FAKE_CREDENTIAL),
            ("author_override", FAKE_CREDENTIAL),
            ("promoted_from", FAKE_CREDENTIAL),
            ("topic", f"{self.qsar}/data"),
            ("keywords", [f"{self.qsar}/data"]),
        ):
            with self.subTest(field=field, value=value):
                with self.assertRaises((ConfigError, WriteError)):
                    w.decide("chem-lab/mol-prep", "Strip salts", "strip", **{field: value})
        self.assertEqual(self.decisions(self.prep), before)
        for kw in ({"project": FAKE_CREDENTIAL}, {"project": f"{self.qsar}x"}, {"on": f"{self.qsar}/data.csv"}):
            with self.subTest(note=kw):
                with self.assertRaises((ConfigError, WriteError)):
                    w.note("knowhow", "Salt stripping", "Strip first.", space="chem-lab", **kw)
        with self.assertRaises(ConfigError):
            w.decide("solubility-qsar", "Use a random split", "random", topic=FAKE_CREDENTIAL)

    def test_topic_with_a_line_break_stays_one_heading(self) -> None:
        self.w.decide("solubility-qsar", "Use a random split", "random", topic="Splits\n## Rejected")
        self.assertIn("## Splits ## Rejected\n", self.decisions(self.qsar))


class TitleTests(WriterTestBase):
    def test_titles_with_brackets_round_trip(self) -> None:
        for title in ("[2+2] cycloaddition filter", "SMARTS [OH] rule", "Plain title", "塩【対イオン】の除去"):
            with self.subTest(title=title):
                res = self.w.decide("virtual-screen", "Drop matching products", "drop them", title=title)
                rec = self.db.get_record(res["id"])
                self.assertEqual(rec["title"], title)
                self.assertTrue(rec["body"].startswith("Drop matching products"), rec["body"])

    def test_title_with_both_bracket_kinds_is_not_truncated(self) -> None:
        res = self.w.decide("virtual-screen", "Drop matching products", "drop", title="【rule】 [OH] SMARTS")
        rec = self.db.get_record(res["id"])
        self.assertTrue(rec["title"].endswith("SMARTS"), rec["title"])
        self.assertTrue(rec["body"].startswith("Drop matching products"), rec["body"])


class CommitReportTests(WriterTestBase):
    def test_threads_do_not_lose_decisions(self) -> None:
        self.db.refresh()  # the index files exist before the threads open them

        def slow_write(path: str, content: str, **kw: object) -> None:
            time.sleep(0.02)
            atomic_write(path, content, **kw)

        errors: list[BaseException] = []

        def work(k: int) -> None:
            try:
                ws = load_workspace(self.cfg)
                with MemoDB(ws) as db:
                    for i in range(4):
                        Writer(ws, db, today=TODAY).decide("solubility-qsar", f"Decision {k}-{i}", "ok")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(writer_mod, "atomic_write", slow_write):
            threads = [threading.Thread(target=work, args=(k,)) for k in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(errors, [])
        ids = re.findall(r"(?m)^(D\d+) ", self.decisions(self.qsar))
        self.assertEqual(sorted(ids, key=lambda x: int(x[1:])), [f"D{n}" for n in range(1, 13)])

    def test_committed_id_is_returned_when_keywords_or_index_fail(self) -> None:
        with mock.patch.object(Writer, "_append_keywords", side_effect=OSError("disk full")):
            res = self.w.decide("solubility-qsar", "Use a random split", "random", keywords=["split", "random"])
        self.assertEqual(res["id"], "solubility-qsar:D1")
        self.assertTrue(any("disk full" in x for x in res["write_warnings"]))

        with mock.patch.object(MemoDB, "refresh", side_effect=sqlite3.OperationalError("database is locked")):
            for call in (
                lambda: self.w.decide("solubility-qsar", "Use ECFP4 features", "ecfp4"),
                lambda: self.w.retract("solubility-qsar", "D1", "No"),
                lambda: self.w.reject("solubility-qsar", "Leave-one-out", "Too slow"),
                lambda: self.w.log("solubility-qsar", "Salt stripping", ["done"]),
                lambda: self.w.done("solubility-qsar", 1),
                lambda: self.w.note("knowhow", "Salt stripping", "Strip first."),
            ):
                self.assertTrue(any("database is locked" in x for x in call()["write_warnings"]))
        self.assertIn("D2 2026-12-25", self.decisions(self.qsar))

    def test_cli_prints_the_id_and_the_warning(self) -> None:
        with mock.patch.object(MemoDB, "refresh", side_effect=sqlite3.OperationalError("database is locked")):
            rc, out, err = self.run_cli("record", "decide", "solubility-qsar", "Use a random split", "random", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["id"], "solubility-qsar:D1")
        self.assertIn("database is locked", err)

    def test_result_has_no_warning_key_when_all_steps_succeed(self) -> None:
        self.assertNotIn("write_warnings", self.w.decide("solubility-qsar", "Use a random split", "random"))

    def test_scaffold_does_not_overwrite_a_file_created_meanwhile(self) -> None:
        proj = self.ws.personal.projects["solubility-qsar"]
        dec = os.path.join(self.qsar, "DECISIONS.md")
        os.unlink(dec)
        real_lock = writer_mod.locked_dir

        @contextlib.contextmanager
        def lock_after_other_writer(directory: str, *a: object, **kw: object):
            atomic_write(dec, "D1 2026-12-25 · Use a random split · \"random\"\n")
            with real_lock(directory, *a, **kw) as p:
                yield p

        with mock.patch.object(writer_mod, "locked_dir", lock_after_other_writer):
            scaffold_project_files(proj)
        self.assertIn("Use a random split", _read(dec))


class ForeignLinkTests(WriterTestBase):
    """Record paths that are links into another vault: nothing is read from there, written there, or moved."""

    OLD_LOG = "# Log\n\n## 2026-10-12 Plate layout\n- Shifted rows\n\n## 2026-11-10 Salt stripping\n- 1204 salts\n"

    def setUp(self) -> None:
        super().setUp()
        self.lead = os.path.join(self.nda, "lead-opt")
        register_project_in_config(self.ws.shared_spaces["nda-vault"], "lead-opt", self.lead)
        atomic_write(os.path.join(self.lead, "LOG.md"), "# Log\n\n## 2026-10-02 Confidential series\n- Series Z9\n")
        atomic_write(os.path.join(self.lead, "DECISIONS.md"), "D1 2026-10-02 · Keep series Z9 · \"keep\"\n")
        os.makedirs(os.path.join(self.nda, "knowledge"), exist_ok=True)
        self.ws = load_workspace(self.cfg)
        self.w = Writer(self.ws, self.db, today=TODAY)

    @staticmethod
    def tree(root: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for d, dirs, files in os.walk(root):
            out.update({os.path.join(d, x): "dir" for x in dirs})
            out.update({os.path.join(d, x): _read(os.path.join(d, x)) for x in files if not os.path.islink(os.path.join(d, x))})
        return out

    def link(self, path: str, target: str) -> None:
        if os.path.islink(path) or os.path.isfile(path):
            os.unlink(path)
        elif os.path.isdir(path):
            os.rename(path, f"{path}-before")
        os.symlink(target, path)

    @contextlib.contextmanager
    def unchanged(self, *roots: str):
        """The trees below ``roots`` are the same after the block, apart from the project's own lock file."""
        before = [self.tree(r) for r in roots]
        yield
        for root, old in zip(roots, before):
            new = {k: v for k, v in self.tree(root).items() if k in old or os.path.basename(k) != ".record.lock" or root == self.nda}
            self.assertEqual(new, old)

    def assert_skipped(self, project: str) -> None:
        res = tidy_workspace(self.ws, self.db, today=TODAY, space="all")
        self.assertEqual([s for s in res["skipped"] if f"'{project}'" in s], res["skipped"])
        self.assertEqual(len(res["skipped"]), 1)
        self.assertEqual((res["rotated_logs"], res["trimmed_tracks"]), ([], []))

    def test_tidy_does_not_copy_a_foreign_log(self) -> None:
        self.link(os.path.join(self.prep, "LOG.md"), os.path.join(self.lead, "LOG.md"))
        with self.unchanged(self.nda, self.prep):
            self.assert_skipped("chem-lab/mol-prep")
            with self.assertRaisesRegex(WriteError, "LOG.md"):
                self.w.log("chem-lab/mol-prep", "Salt stripping", ["done"])
            with self.assertRaisesRegex(WriteError, "LOG.md"):
                self.w.done("chem-lab/mol-prep", 1)

    def test_log_directory_in_another_vault_receives_nothing(self) -> None:
        self.w.decide("chem-lab/mol-prep", "Strip salts", "strip", sequential_id=True)
        atomic_write(os.path.join(self.prep, "LOG.md"), self.OLD_LOG)
        for target in (os.path.join(self.nda, "knowledge"), os.path.join(self.nda, "not-yet-there")):
            with self.subTest(target=target):
                self.link(os.path.join(self.prep, "log"), target)
                with self.unchanged(self.nda, self.prep):
                    self.assert_skipped("chem-lab/mol-prep")
                    with self.assertRaisesRegex(WriteError, "log"):
                        self.w.decide("chem-lab/mol-prep", "Keep salts", "keep", replaces=["D1"])
                    with self.assertRaisesRegex(WriteError, "log"):
                        self.w.retract("chem-lab/mol-prep", "D1", "No")

    def test_personal_records_do_not_reach_a_mounted_vault(self) -> None:
        w, name = self.w, "solubility-qsar"
        for vault_proj in (self.lead, self.prep):
            for fn, calls in (
                ("DECISIONS.md", (
                    lambda: w.decide(name, "Use a random split", "random"),
                    lambda: w.reject(name, "Leave-one-out", "Too slow"),
                    lambda: w.retract(name, "D1", "No"),
                )),
                ("LOG.md", (lambda: w.log(name, "Salt stripping", ["done"]), lambda: w.done(name, 1))),
                ("AGENTS.md", (lambda: w.done(name, 1),)),
            ):
                path = os.path.join(self.qsar, fn)
                own = _read(path)
                self.link(path, os.path.join(vault_proj, fn))
                for call in calls:
                    with self.subTest(file=fn, vault=vault_proj), self.unchanged(self.nda, self.lab, self.qsar):
                        with self.assertRaisesRegex(WriteError, fn):
                            call()
                os.unlink(path)
                atomic_write(path, own)

    def test_one_foreign_file_stops_every_step_of_tidy(self) -> None:
        atomic_write(os.path.join(self.qsar, "LOG.md"), self.OLD_LOG)
        self.link(os.path.join(self.qsar, "AGENTS.md"), os.path.join(self.lead, "AGENTS.md"))
        with self.unchanged(self.nda, self.qsar):
            self.assert_skipped("solubility-qsar")

    def test_one_foreign_month_file_stops_the_rotation(self) -> None:
        atomic_write(os.path.join(self.prep, "LOG.md"), self.OLD_LOG)
        os.makedirs(os.path.join(self.prep, "log"))
        self.link(os.path.join(self.prep, "log", "2026-11.md"), os.path.join(self.lead, "LOG.md"))
        with self.unchanged(self.nda, self.prep):
            self.assert_skipped("chem-lab/mol-prep")

    def test_link_between_directories_of_a_shared_vault_is_refused_before_archiving(self) -> None:
        other = os.path.join(self.lab, "assay-log.md")
        atomic_write(other, self.OLD_LOG)
        self.link(os.path.join(self.prep, "LOG.md"), other)
        with self.unchanged(self.lab):
            self.assert_skipped("chem-lab/mol-prep")

    def test_project_directory_in_another_vault_gets_no_lock_file(self) -> None:
        self.link(self.prep, self.lead)
        with self.unchanged(self.nda):
            self.assert_skipped("chem-lab/mol-prep")
            with self.assertRaises(WriteError):
                self.w.decide("chem-lab/mol-prep", "Strip salts", "strip")

    def test_note_directory_in_another_vault_receives_nothing(self) -> None:
        kdir = os.path.join(self.lab, "knowledge")
        for target in (os.path.join(self.nda, "knowledge"), os.path.join(self.nda, "not-yet-there")):
            with self.subTest(target=target):
                self.link(kdir, target)
                self.ws = load_workspace(self.cfg)
                w = Writer(self.ws, self.db, today=TODAY)
                with self.unchanged(self.nda, self.prep):
                    with self.assertRaisesRegex(WriteError, "knowledge"):
                        w.note("knowhow", "Salt stripping", "Strip first.", space="chem-lab")
                    with self.assertRaisesRegex(WriteError, "knowledge"):
                        w.decide("chem-lab/mol-prep", "Strip salts", "strip", keywords=["salt", "counterion"])

    def test_note_file_in_another_vault_is_not_read_or_written(self) -> None:
        note = self.w.note("knowhow", "Salt stripping", "Strip first.", space="chem-lab")["path"]
        self.link(note, os.path.join(self.nda, "knowledge", "note.md"))
        with self.unchanged(self.nda), self.assertRaisesRegex(WriteError, "knowledge"):
            self.w.note("knowhow", "Salt stripping", "Strip first.", space="chem-lab")

    def test_new_project_leaves_a_dangling_link_alone(self) -> None:
        target = os.path.join(self.lead, "LOG-new.md")
        self.link(os.path.join(self.qsar, "LOG.md"), target)
        with self.unchanged(self.nda):
            scaffold_project_files(self.ws.personal.projects["solubility-qsar"])

    def test_links_inside_the_personal_area_still_work(self) -> None:
        notes = os.path.join(self.base, "notes")
        os.makedirs(notes)
        for fn in ("DECISIONS.md", "LOG.md"):
            self.link(os.path.join(self.qsar, fn), os.path.join(notes, fn))
        os.symlink(notes, os.path.join(self.qsar, "log"))
        self.w.decide("solubility-qsar", "Use a random split", "random")
        self.w.decide("solubility-qsar", "Use a scaffold split", "scaffold", replaces=["D1"])
        self.w.log("solubility-qsar", "Salt stripping", ["done"])
        self.assertIn("scaffold split", _read(os.path.join(notes, "DECISIONS.md")))
        self.assertIn("random split", _read(os.path.join(notes, "decisions_replaced.md")))
        self.assertIn("Salt stripping", _read(os.path.join(notes, "LOG.md")))

    def test_personal_project_kept_inside_a_shared_vault_is_not_written(self) -> None:
        root = os.path.join(self.lab, "alice", "virtual-screen-2")
        register_project_in_config(self.ws.personal, "virtual-screen-2", root)
        before = self.decisions(root)
        ws = load_workspace(self.cfg)
        self.assertNotIn("virtual-screen-2", ws.personal.projects)
        w = Writer(ws, self.db, today=TODAY)
        with self.assertRaises(ConfigError):
            w.decide("virtual-screen-2", "Dock with rigid receptors", "rigid", space="personal")
        self.assertEqual(self.decisions(root), before)


class HeldEntryTests(WriterTestBase):
    HELD = (
        {"summary": "[Pending] Use a scaffold split"},
        {"summary": "[on hold 2026-12-25 waiting for assay data] Use a scaffold split"},
        {"summary": "〔保留〕Use a scaffold split"},
        {"summary": "【保留】Use a scaffold split"},
        {"summary": "Use a scaffold split · [on hold]"},
        {"summary": "replaces D9: [Pending] Use a scaffold split"},
        {"summary": "[Retracted] Use a scaffold split"},
    )
    TITLED = (
        {"title": "Scaffold split", "summary": "[Pending] Use a scaffold split"},
        {"title": "Scaffold split", "summary": "〔保留〕Use a scaffold split"},
        {"title": "SMARTS [OH] filter", "summary": "[On hold] Use the filter"},
        {"title": "骨格分割", "summary": "〔保留〕骨格で分割する"},
    )

    def test_a_held_entry_replaces_and_corrects_nothing(self) -> None:
        self.w.decide("solubility-qsar", "Use a random split", "random")
        before = self.decisions(self.qsar)
        for held in (*self.HELD, *self.TITLED):
            for field in ("replaces", "corrects"):
                with self.subTest(held=held, field=field), self.assertRaisesRegex(WriteError, "without `--replaces`"):
                    self.w.decide("solubility-qsar", quote="hold it for now", **held, **{field: ["D1"]})
        self.assertEqual(self.decisions(self.qsar), before)
        self.assertEqual(self.archive(self.qsar), "")
        self.assertEqual(self.db.get_record("solubility-qsar:D1")["status"], "active")

    def test_unmarked_entries_are_recorded_as_active(self) -> None:
        for case in (
            {"title": "Pending assays", "summary": "Use a scaffold split"},
            {"title": "保留中の化合物", "summary": "Keep them in the pool"},
            {"summary": "Keep pending compounds in the pool"},
            {"summary": "Use the split [Pending] in the plan"},
            {"summary": "Drop [2+2] products"},
        ):
            for quote in ("the user said 〔保留〕", "[Pending]"):
                with self.subTest(case=case, quote=quote):
                    res = self.w.decide("solubility-qsar", quote=quote, **case)
                    self.assertEqual(self.db.get_record(res["id"])["status"], "active")
        for case in self.HELD:
            with self.subTest(case=case):
                res = self.w.decide("solubility-qsar", quote="hold it", **case)
                self.assertNotEqual(self.db.get_record(res["id"])["status"], "active")

    def test_a_status_word_is_no_title(self) -> None:
        before = self.decisions(self.qsar)
        for title in (
            "Corrected", "Replaced", "superseded", "PENDING", "On hold", "on-hold", "Retracted",
            "Pending 2026-12-25 waiting for assay data", "保留", "撤回", "訂正", "置き換え", "置換済み",
        ):
            with self.subTest(title=title), self.assertRaisesRegex(WriteError, "status word"):
                self.w.decide("solubility-qsar", "Use a scaffold split", "scaffold", title=title)
        self.assertEqual(self.decisions(self.qsar), before)


class RecordOptionTests(WriterTestBase):
    def test_an_agent_choice_with_a_quote_stays_marked(self) -> None:
        res = self.w.decide("solubility-qsar", "Use a scaffold split", "smaller leak", by_agent=True)
        self.assertIn('Use a scaffold split · (agent) "smaller leak"', res["entry"])
        self.assertEqual(
            writer_mod._split_attribution(self.db.get_record(res["id"])["body"]),
            ('Use a scaffold split "smaller leak"', "", True),
        )

    def test_a_minor_incident_refuses_a_rule_and_targets(self) -> None:
        log = os.path.join(self.qsar, "LOG.md")
        before = _read(log)
        for kw in ({"rule": "Never fit on test data."}, {"on": ["scripts/train.py"]}):
            with self.subTest(kw=kw), self.assertRaisesRegex(WriteError, "`--minor`"):
                self.w.incident("solubility-qsar", "Scaler refit", [], minor=True, **kw)
        self.assertEqual(_read(log), before)
        self.w.incident("solubility-qsar", "Scaler refit", [], minor=True, on=["none"])
        self.assertIn("incident (minor): Scaler refit", _read(log))

    def test_topic_matches_a_whole_heading(self) -> None:
        dec = os.path.join(self.qsar, "DECISIONS.md")
        atomic_write(dec, "# Q\n\n## Metadata handling\n\n## Splits\n\n## Rejected\n")
        self.w.decide("solubility-qsar", "Use the 2026 assay set", "2026 set", topic="data")
        self.w.decide("solubility-qsar", "Use a scaffold split", "scaffold", topic="splits")
        sections = {x.split("\n", 1)[0]: x for x in _read(dec).split("\n## ")[1:]}
        self.assertEqual(list(sections), ["Metadata handling", "Splits", "data", "Rejected"])
        self.assertIn("2026 assay set", sections["data"])
        self.assertIn("scaffold split", sections["Splits"])

    def test_a_missing_premise_is_named(self) -> None:
        self.w.decide("solubility-qsar", "Use a random split", "random")
        self.w.decide("virtual-screen", "Dock with rigid receptors", "rigid")
        shared = self.w.decide("chem-lab/mol-prep", "Strip salts", "strip")["id"]
        res = self.w.decide(
            "solubility-qsar", "Use ECFP4 features", "ecfp4",
            depends=["d1", "virtual-screen:D1", shared, "D77", shared.removeprefix("chem-lab/")],
        )
        self.assertEqual(self.db.get_record(res["id"])["status"], "active")
        self.assertEqual(len(res["write_warnings"]), 2)
        self.assertIn("solubility-qsar:D77", res["write_warnings"][0])
        self.assertIn(f"premise {shared.removeprefix('chem-lab/')} was", res["write_warnings"][1])
        own = self.w.decide("chem-lab/mol-prep", "Neutralize", "neutralize", depends=[shared, "mol-prep:D88"])
        self.assertEqual(len(own["write_warnings"]), 1)
        self.assertIn("chem-lab/mol-prep:D88", own["write_warnings"][0])


class TidyTests(WriterTestBase):
    OLD_LOG = "# Log\n\n## 2026-11-10 Salt stripping\n- Stripped 1204 salts\n"

    def put_old_log(self, root: str) -> str:
        path = os.path.join(root, "LOG.md")
        atomic_write(path, self.OLD_LOG)
        return path

    def big_track(self, bullets: list[str], todo: str = "1. Next milestone") -> str:
        path = os.path.join(self.qsar, "AGENTS.md")
        body = "\n".join(bullets)
        atomic_write(path, f"# solubility-qsar\n\n## State\n{body}\n\n## Open work\n{todo}\n\n## Constraints\n")
        self.assertGreater(os.path.getsize(path), 8192)
        return path

    def test_tidy_changes_only_the_selected_vaults(self) -> None:
        lead = os.path.join(self.nda, "lead-opt")
        register_project_in_config(self.ws.shared_spaces["nda-vault"], "lead-opt", lead)
        roots = {"personal": self.qsar, "chem-lab": self.prep, "nda-vault": lead}
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        for cwd, option, tidied in (
            (self.qsar, (), {"personal"}),
            (self.base, (), {"personal"}),
            (self.prep, (), {"chem-lab"}),
            (lead, (), {"nda-vault"}),
            (self.qsar, ("--space", "personal"), {"personal"}),
            (self.qsar, ("--space", "chem-lab"), {"chem-lab"}),
            (self.qsar, ("--space", "all"), {"personal", "chem-lab"}),
        ):
            with self.subTest(cwd=os.path.relpath(cwd, self.base), option=option):
                logs = {name: self.put_old_log(root) for name, root in roots.items()}
                os.chdir(cwd)
                rc, out, _ = self.run_cli(*option, "check", "--tidy", "--json")
                self.assertEqual(rc, 0)
                self.assertEqual({name for name, path in logs.items() if _read(path) != self.OLD_LOG}, tidied)
                self.assertEqual(len(json.loads(out)["tidy"]["rotated_logs"]), len(tidied))

    def test_check_without_a_scope_still_reads_every_visible_vault(self) -> None:
        self.w.decide("chem-lab/mol-prep", "Strip salts", "strip")
        for tidy in (False, True):
            with self.subTest(tidy=tidy):
                res = check_workspace(self.ws, tidy=tidy)
                self.assertEqual(set(res["vault_dbs"]), {"personal", "chem-lab"})
                self.assertEqual(res["records"], self.db.total_counts()[0])

    def test_one_failing_project_does_not_stop_the_rest(self) -> None:
        first, second = self.put_old_log(self.qsar), self.put_old_log(self.screen)
        atomic_write(os.path.join(self.qsar, "log"), "output of a docking run\n")
        res = check_workspace(self.ws, tidy=True)
        self.assertEqual(_read(first), self.OLD_LOG)
        self.assertNotIn("Salt stripping", _read(second))
        self.assertTrue(os.path.isfile(os.path.join(self.screen, "log", "2026-11.md")))
        self.assertTrue(any("solubility-qsar" in x and "tidy" in x for x in res["warnings"]))

    def test_oldest_state_is_archived_in_both_orders(self) -> None:
        for order in ("ascending", "descending"):
            with self.subTest(order=order):
                days = [f"2026-{m:02d}-{d:02d}" for m in range(1, 13) for d in (5, 15, 25)]
                bullets = [f"- {d}: Evaluated batch {d} (" + "x" * 260 + ")" for d in days]
                path = self.big_track(bullets if order == "ascending" else bullets[::-1])
                tidy_workspace(self.ws, self.db, today=TODAY)
                kept = re.findall(r"(?m)^- (2026-\d\d-\d\d):", _read(path))
                self.assertLess(len(kept), len(days))
                self.assertEqual(sorted(kept), days[-len(kept):])

    def test_undated_state_is_archived_after_dated_state(self) -> None:
        bullets = [f"- 2026-{m:02d}-01: Batch {m} (" + "x" * 900 + ")" for m in range(1, 11)]
        path = self.big_track([*bullets, "- **Best model**: D-MPNN, RMSE 0.48"])
        tidy_workspace(self.ws, self.db, today=TODAY)
        self.assertIn("- **Best model**: D-MPNN, RMSE 0.48", _read(path))
        self.assertNotIn("- 2026-01-01:", _read(path))

    def test_state_referenced_by_a_distributed_id_is_kept(self) -> None:
        did = "D-20260105-alice-ab12"
        bullets = [f"- 2026-{m:02d}-15: Batch {m} (" + "x" * 900 + ")" for m in range(10, 0, -1)]
        bullets.append(f"- 2026-01-05: Split follows {did}.")
        cite = f"1. Re-evaluate {did} on new data"
        for todo in (cite, f"1. Next milestone\n\n## Future work\n{cite}"):
            with self.subTest(todo=todo):
                path = self.big_track(bullets, todo=todo)
                tidy_workspace(self.ws, self.db, today=TODAY)
                self.assertIn(bullets[-1], _read(path))
                self.assertLessEqual(os.path.getsize(path), 8192)

    def test_only_whole_reference_tokens_protect_state(self) -> None:
        for cited, todo in (
            ("D1", "1. Re-evaluate D10 on new data"),
            ("D3", "1. Compare DFT-D3 with DFT-D4 energies"),
            ("D-20260105-alice-ab12", "1. Re-evaluate D-20260105-alice-ab123"),
        ):
            with self.subTest(cited=cited, todo=todo):
                bullets = [f"- 2026-{m:02d}-15: Batch {m} (" + "x" * 900 + ")" for m in range(10, 0, -1)]
                bullets.append(f"- 2026-01-05: Split follows {cited}.")
                path = self.big_track(bullets, todo=todo)
                tidy_workspace(self.ws, self.db, today=TODAY)
                self.assertNotIn(bullets[-1], _read(path))
                self.assertIn(f"Split follows {cited}.", _read(os.path.join(self.qsar, "LOG.md")))

    def test_only_labmemo_session_files_are_pruned(self) -> None:
        sess = os.path.join(self.ws.state_dir, "sessions")
        os.makedirs(sess, exist_ok=True)
        flat = json.dumps({"shown_projects": [], "shown_rules": [], "shown_scenes": [], "prompts": [], "agy_queue": []})
        written: list[str] = []
        for client in ("claude", "codex"):
            state = SessionState(self.ws, client, "s1", "")
            with state.locked() as bucket:
                bucket["prompts"].append("strip the salts")
                state.save()
            written.append(os.path.basename(state.path))
        idle, live = written
        gone, fresh = (f"agy-s1-{k * 12}.json" for k in "cd")
        day = 86400
        files = {  # name: (content, or None for a file the hook wrote; age in days; kept)
            "old-session.json": (flat, 40, False),
            "new-session.json": (flat, 1, True),
            idle: (None, 40, False),
            f".{idle}.lock": (None, 90, False),
            live: (None, 1, True),
            f".{live}.lock": (None, 90, True),
            f".{gone}.lock": ("", 40, False),
            f".{fresh}.lock": ("", 1, True),
            ".session.lock": ("", 40, True),
            ".other-tool.json.lock": ("", 40, True),
            "notes.txt": ("kept by the user", 40, True),
            "other-tool.json": ('{"buckets": {}}', 40, True),
            "broken.json": ("{", 40, True),
        }
        for fn, (txt, age, _) in files.items():
            if txt is not None:
                atomic_write(os.path.join(sess, fn), txt)
            os.utime(os.path.join(sess, fn), (time.time() - age * day,) * 2)
        res = tidy_workspace(self.ws, self.db, today=TODAY)
        self.assertEqual(set(os.listdir(sess)), {fn for fn, (_, _, kept) in files.items() if kept})
        self.assertEqual({os.path.basename(p) for p in res["pruned_sessions"]}, {"old-session.json", idle})

    def test_rotation_retry_does_not_duplicate_entries(self) -> None:
        log = self.put_old_log(self.qsar)
        with _fail_write_to("LOG.md"):
            tidy_workspace(self.ws, self.db, today=TODAY)
        self.assertEqual(_read(log), self.OLD_LOG)
        tidy_workspace(self.ws, self.db, today=TODAY)
        self.assertNotIn("Salt stripping", _read(log))
        self.assertEqual(_read(os.path.join(self.qsar, "log", "2026-11.md")).count("Stripped 1204 salts"), 1)

    def test_trim_retry_does_not_duplicate_entries(self) -> None:
        path = self.big_track([f"- 2026-{m:02d}-01: Batch {m} (" + "x" * 900 + ")" for m in range(1, 13)])
        with _fail_write_to("AGENTS.md"):
            tidy_workspace(self.ws, self.db, today=TODAY)
        tidy_workspace(self.ws, self.db, today=TODAY)
        self.assertNotIn("2026-01-01: Batch 1 ", _read(path))
        self.assertEqual(_read(os.path.join(self.qsar, "LOG.md")).count("2026-01-01: Batch 1 "), 1)

    def test_done_retry_does_not_duplicate_the_log_entry(self) -> None:
        with _fail_write_to("AGENTS.md"):
            with self.assertRaises(OSError):
                self.w.done("solubility-qsar", 1)
        self.w.done("solubility-qsar", 1)
        self.assertEqual(_read(os.path.join(self.qsar, "LOG.md")).count("Define initial milestones"), 1)

    def test_done_covers_every_open_work_section_and_refuses_an_ambiguous_number(self) -> None:
        track, log = os.path.join(self.qsar, "AGENTS.md"), os.path.join(self.qsar, "LOG.md")
        atomic_write(
            track,
            "# solubility-qsar\n\n## Open work\n1. Strip salts\n2. Split by scaffold\n\n## State\n- ok\n\n"
            "## Future work\n1. Train a D-MPNN\n3. Dock the hits\n   with rigid receptors\n",
        )
        before = (_read(track), _read(log))
        with self.assertRaisesRegex(WriteError, r"line 4: 1\. Strip salts.*line 11: 1\. Train a D-MPNN"):
            self.w.done("solubility-qsar", 1)
        self.assertEqual((_read(track), _read(log)), before)
        self.assertEqual(self.w.done("solubility-qsar", 3)["moved"], ["3. Dock the hits", "with rigid receptors"])
        self.assertEqual(self.w.done("solubility-qsar", 2)["moved"], ["2. Split by scaffold"])
        self.assertIn("1. Strip salts\n\n## State", _read(track))
        self.assertTrue(_read(track).endswith("## Future work\n1. Train a D-MPNN\n"))

    def test_done_counts_top_level_items_only(self) -> None:
        track = os.path.join(self.qsar, "AGENTS.md")
        item1 = "1. Strip salts\n   1. List counterions\n   2. Run the script\n   3. Compare\n"
        head = "# solubility-qsar\n\n## Open work\n"
        atomic_write(track, f"{head}{item1}2. Split by scaffold\n4. Plot\n")
        with self.assertRaisesRegex(WriteError, "#3 not found"):
            self.w.done("solubility-qsar", 3)
        self.assertEqual(self.w.done("solubility-qsar", 2)["moved"], ["2. Split by scaffold"])
        self.assertEqual(_read(track), f"{head}{item1}4. Plot\n")
        self.assertEqual(len(self.w.done("solubility-qsar", 1)["moved"]), 4)
        self.assertEqual(_read(track), f"{head}4. Plot\n")

    def test_rotation_moves_only_dated_entries_with_their_text(self) -> None:
        old = "## 2026-11-10 Salt list\n- see\n```\n## 2026-10-01 copied heading\n## Plain heading\n```\n- 1204 salts\n"
        older = "## 2026-10-02 Plate map\n~~~text\n```\n## 2026-09-01 quoted\n~~~\n- shifted rows\n"
        notes, new = "## Permanent notes\n- Plate reader: room 3\n", "## 2026-12-20 Docking\n- done\n"
        log = os.path.join(self.qsar, "LOG.md")
        atomic_write(log, f"# Log\n\n{new}\n{old}\n{notes}\n{older}")
        tidy_workspace(self.ws, self.db, today=TODAY)
        self.assertEqual(_read(log), f"# Log\n\n{new}\n{notes}")
        logs = os.path.join(self.qsar, "log")
        self.assertEqual(sorted(os.listdir(logs)), ["2026-10.md", "2026-11.md"])
        self.assertEqual(_read(os.path.join(logs, "2026-11.md")), f"# 2026-11\n\n{old}")
        self.assertEqual(_read(os.path.join(logs, "2026-10.md")), f"# 2026-10\n\n{older}")

    def test_rotation_and_the_parser_see_the_same_entries(self) -> None:
        def entries() -> set[tuple[str, str, str]]:
            self.db.refresh()
            rows = self.db.search("", project="solubility-qsar", kind="log", limit=20)
            return {(r["id"], r["title"], r["body"]) for r in rows}

        log = os.path.join(self.qsar, "LOG.md")
        new, colon = "## 2026-12-20：Docking\n- done\n", "## 2026-11-12：Salt list\n- 1204 salts\n"
        old = "## 2026-11-10: Plate map\n```\n## 2026-11-01：quoted\n```\n- shifted rows\n"
        atomic_write(log, f"# Log\n\n{new}\n{colon}\n{old}")
        before = entries()
        self.assertEqual({title for _, title, _ in before}, {"Docking", "Salt list", "Plate map"})
        tidy_workspace(self.ws, self.db, today=TODAY)
        self.assertEqual(_read(log), f"# Log\n\n{new}")
        self.assertEqual(_read(os.path.join(self.qsar, "log", "2026-11.md")), f"# 2026-11\n\n{colon}\n{old}")
        self.assertEqual(entries(), before)

    def test_a_new_log_entry_goes_below_a_fenced_example(self) -> None:
        log = os.path.join(self.qsar, "LOG.md")
        head = "# Log\n\n```\n## 2026-01-01 title\n- line\n```\n"
        atomic_write(log, f"{head}\n## 2026-12-20 Docking\n- done\n")
        entry = self.w.log("solubility-qsar", "Salt list", ["1204 salts"])["entry"]
        self.assertEqual(_read(log), f"{head}\n{entry}\n\n## 2026-12-20 Docking\n- done\n")
        self.assertEqual([r["title"] for r in self.db.search("1204 salts", kind="log")], ["Salt list"])

    def test_an_unclosed_fence_does_not_hide_later_entries(self) -> None:
        log = os.path.join(self.qsar, "LOG.md")
        atomic_write(log, "# Log\n\n## 2026-11-10 Salt list\n```\n- 1204 salts\n\n## 2026-12-20 Docking\n- done\n")
        tidy_workspace(self.ws, self.db, today=TODAY)
        self.assertEqual(_read(log), "# Log\n\n## 2026-12-20 Docking\n- done\n")

    def test_done_keeps_an_item_that_extends_a_logged_one(self) -> None:
        track = os.path.join(self.qsar, "AGENTS.md")
        for item in ("1. Strip salts from set A", "1. Strip salts"):
            atomic_write(track, f"# solubility-qsar\n\n## State\n- ok\n\n## Open work\n{item}\n")
            self.w.done("solubility-qsar", 1)
        logged = _read(os.path.join(self.qsar, "LOG.md")).splitlines()
        self.assertIn("- 1. Strip salts from set A", logged)
        self.assertIn("- 1. Strip salts", logged)


if __name__ == "__main__":
    unittest.main()
