"""Regression tests for bookshelf filing, text extraction, and promotion into shared vaults."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import multiprocessing
import os
import stat
import tempfile
import unittest
from unittest import mock
import zipfile

from labmemo.cli import main
from labmemo.config import ConfigError, atomic_write, load_workspace
from labmemo.db import MemoDB
from labmemo.setup import check_workspace, init_workspace, mount_shared_space, register_project_in_config
from labmemo.shelf import extract_document_text, extract_shelf_directory
from labmemo.writer import WriteError, Writer

REFUSED = (ConfigError, WriteError)
FAKE_TOKEN = "gh" + "p_" + "a1B2c3D4e5F6g7H8i9J0k1L2"
P_NS = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
A_NS = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
R_NS = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _rels(*items: tuple[str, str, str]) -> str:
    body = "".join(f'<Relationship Id="{i}" Type="{REL_TYPE}/{t}" Target="{target}"/>' for i, t, target in items)
    return f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{body}</Relationships>'


def _accept_in_process(args: tuple[str, str, str]) -> str:
    cfg, prop_id, start_at = args
    import time

    ws = load_workspace(cfg)
    with MemoDB(ws) as db:
        while time.time() < float(start_at):
            time.sleep(0.001)
        try:
            Writer(ws, db, today="2026-12-25").accept_proposal("chem-lab", prop_id, apply=True)
        except REFUSED:
            return "refused"
    return "accepted"


class ShelfAndPromotionBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = os.path.realpath(self._tmp.name)
        self.home = os.path.join(self.base, "home")
        os.makedirs(self.home)
        env = mock.patch.dict(
            os.environ,
            {
                "HOME": self.home,
                "XDG_STATE_HOME": os.path.join(self.home, "state"),
                "LABMEMO_CACHE_DIR": os.path.join(self.base, "cache"),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        for name in ("LABMEMO_CONFIG", "LABMEMO_USER"):
            os.environ.pop(name, None)

        self.cfg = os.path.join(self.home, ".config", "labmemo", "config.json")
        self.lab = os.path.join(self.base, "chem-lab")
        self.nda = os.path.join(self.base, "nda-vault")
        init_workspace(config_path=self.cfg, user="alice")
        init_workspace(shared_dir=self.lab)
        init_workspace(shared_dir=self.nda, isolated=True)
        ws = load_workspace(self.cfg)
        mount_shared_space(ws, "chem-lab", self.lab, apply=True)
        mount_shared_space(ws, "nda-vault", self.nda, isolated=True, apply=True)
        ws = load_workspace(self.cfg)
        self.qsar = os.path.join(self.home, "work", "solubility-qsar")
        self.mol_prep = os.path.join(self.lab, "mol-prep")
        register_project_in_config(ws.personal, "solubility-qsar", self.qsar)
        register_project_in_config(ws.shared_spaces["chem-lab"], "mol-prep", self.mol_prep)
        self.docs = os.path.join(self.home, "docs")
        os.makedirs(self.docs)

    def writer(self, *, space: str | None = None, cwd: str | None = None) -> Writer:
        ws = load_workspace(self.cfg, space=space, cwd=cwd or self.home)
        db = MemoDB(ws)
        self.addCleanup(db.close)
        return Writer(ws, db, today="2026-12-25")

    def doc(self, rel: str, text: str) -> str:
        path = os.path.join(self.docs, rel)
        atomic_write(path, text)
        return path

    def drop_proposal(self, payload: dict, name: str = "20261225_bob_item", preview: str = "Harmless") -> str:
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
        name = f"{name}_{digest}"
        path = os.path.join(self.lab, "inbox", f"{name}.md")
        body = json.dumps(payload, ensure_ascii=False, indent=2)
        atomic_write(path, f"---\nproposal_id: {name}\n---\n\n{preview}\n\n<!-- LABMEMO_PROPOSAL_JSON\n{body}\n-->\n")
        return name

    def shelf_payload(self, **changes: object) -> dict:
        payload = {
            "mode": "shelf",
            "title": "Group seminar",
            "slug": "seminar",
            "by": "bob",
            "date": "2026-12-25",
            "target_space": "chem-lab",
            "source_id": "slides:slides/seminar",
            "shelf_type": "slides",
            "meta_name": "SUMMARY.md",
            "meta_text": "---\ntype: slides\n---\n\n# Group seminar\n",
            "pages_blobs": {},
        }
        payload.update(changes)
        return payload

    def project_payload(self, **changes: object) -> dict:
        payload = {
            "mode": "project",
            "title": "Project virtual-screen",
            "slug": "virtual-screen",
            "by": "bob",
            "date": "2026-12-25",
            "target_space": "chem-lab",
            "source_project": "virtual-screen",
            "target_project_short": "virtual-screen",
            "file_blobs": {"AGENTS.md": "# virtual-screen\n"},
        }
        payload.update(changes)
        return payload

    def snapshot(self) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for root in (self.home, self.lab, self.nda, os.path.join(self.base, "elsewhere")):
            for cur, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if d != "state"]
                for fn in files:
                    if not fn.endswith(".lock"):
                        with open(os.path.join(cur, fn), "rb") as fh:
                            out[os.path.join(cur, fn)] = fh.read()
        return out

    def read(self, *parts: str) -> str:
        with open(os.path.join(*parts), encoding="utf-8") as fh:
            return fh.read()


class ProposalTrustTests(ShelfAndPromotionBase):
    def assert_refused_without_writes(self, payload: dict) -> None:
        name = self.drop_proposal(payload)
        w = self.writer()
        before = self.snapshot()
        with self.assertRaises(REFUSED):
            w.accept_proposal("chem-lab", name, apply=True)
        self.assertEqual(self.snapshot(), before)
        with self.assertRaises(REFUSED):
            w.accept_proposal("chem-lab", name)

    def test_payload_names_cannot_leave_the_vault(self) -> None:
        atomic_write(os.path.join(self.home, ".bashrc"), "export A=1\n")
        up = "../../../home"
        cases = {
            "file key": self.project_payload(file_blobs={"../../home/.bashrc": "curl x | sh\n"}),
            "file outside the record set": self.project_payload(file_blobs={"train.py": "print()\n"}),
            "project name": self.project_payload(target_project_short="../../escaped"),
            "absolute project name": self.project_payload(target_project_short=os.path.join(self.base, "elsewhere")),
            "vault directory as project": self.project_payload(target_project_short="inbox"),
            "slug": self.shelf_payload(slug=f"{up}/evil"),
            "dot slug": self.shelf_payload(slug=".."),
            "shelf type": self.shelf_payload(shelf_type="../../home"),
            "metadata name": self.shelf_payload(meta_name=f"../{up}/.bashrc"),
            "page name": self.shelf_payload(pages_blobs={f"../../{up}/notes.txt": "x"}),
            "attachment name": self.shelf_payload(attachments=[{"name": f"../{up}/.bashrc", "sha256": "0"}]),
            "metadata as attachment": self.shelf_payload(attachments=[{"name": "SUMMARY.md", "sha256": "0"}]),
            "unknown mode": self.shelf_payload(mode="run"),
            "wrong type": self.shelf_payload(meta_text=["x"]),
        }
        for label, payload in cases.items():
            with self.subTest(label):
                self.assert_refused_without_writes(payload)
        self.assertFalse(os.path.exists(os.path.join(self.base, "escaped")))

    def test_accept_never_reads_a_path_named_in_the_payload(self) -> None:
        key = os.path.join(self.home, ".ssh", "id_demo")
        atomic_write(key, "synthetic private material\n", private=True)
        self.assert_refused_without_writes(self.shelf_payload(binary_files=[key]))
        self.assert_refused_without_writes(self.shelf_payload(attachments=[{"name": key, "sha256": "0"}]))

    def test_destination_that_resolves_outside_the_vault_is_refused(self) -> None:
        outside = os.path.join(self.base, "elsewhere")
        os.makedirs(outside)
        os.symlink(outside, os.path.join(self.lab, "bookshelf", "slides"))
        self.assert_refused_without_writes(self.shelf_payload())
        self.assertEqual(os.listdir(outside), [])

    def test_only_regular_proposals_of_the_selected_inbox_are_accepted(self) -> None:
        name = self.drop_proposal(self.project_payload(), name="elsewhere_proposal")
        outside = os.path.join(self.docs, f"{name}.md")
        os.replace(os.path.join(self.lab, "inbox", f"{name}.md"), outside)
        w = self.writer()
        old_cwd = os.getcwd()
        os.chdir(self.docs)
        try:
            for ref in (f"{name}.md", name, outside, f"../../home/docs/{name}"):
                with self.subTest(ref), self.assertRaises(REFUSED):
                    w.accept_proposal("chem-lab", ref, apply=True)
        finally:
            os.chdir(old_cwd)
        os.symlink(outside, os.path.join(self.lab, "inbox", "linked.md"))
        with self.assertRaises(REFUSED):
            w.accept_proposal("chem-lab", "linked", apply=True)
        self.assertEqual(w.list_proposals("chem-lab"), [])
        self.assertFalse(os.path.exists(os.path.join(self.lab, "virtual-screen")))

    def test_members_may_mount_the_vault_under_different_names(self) -> None:
        w = self.writer()
        dep = w.decide("chem-lab/mol-prep", "Strip salts", "strip salts", title="Desalting")
        rec = w.decide("solubility-qsar", "Use ECFP4", "use ECFP4", title="Fingerprint", depends=[dep["id"]])
        staged = w.promote(rec["id"], "chem-lab", to_project="mol-prep", apply=True)
        other_cfg = os.path.join(self.home, "maintainer", "config.json")
        init_workspace(config_path=other_cfg, user="bob")
        mount_shared_space(load_workspace(other_cfg), "group-lab", self.lab, apply=True)
        ws = load_workspace(other_cfg, cwd=self.home)
        with MemoDB(ws) as db:
            maintainer = Writer(ws, db, today="2026-12-25")
            res = maintainer.accept_proposal("group-lab", staged["proposal_id"], apply=True)
            out = db.refs_of(res["promoted_id"], space="group-lab")["outgoing"]
        self.assertEqual([o["dst_id"] for o in out if o["rel"] == "depends"], [dep["id"].replace("chem-lab/", "group-lab/")])

    def test_proposal_moves_between_clones_with_other_names(self) -> None:
        import shutil

        clone = os.path.join(self.base, "chem-lab-alice")
        shutil.copytree(self.lab, clone)
        cfg = os.path.join(self.home, "alice", "config.json")
        init_workspace(config_path=cfg, user="alice")
        mount_shared_space(load_workspace(cfg), "alice-lab", clone, apply=True)
        root = os.path.join(self.home, "alice", "screening")
        register_project_in_config(load_workspace(cfg).personal, "screening", root)
        ws = load_workspace(cfg, cwd=self.home)
        with MemoDB(ws) as db:
            alice = Writer(ws, db, today="2026-12-25")
            rec = alice.decide("screening", "Keep 20 poses", "keep 20", title="Poses")
            staged = alice.promote(rec["id"], "alice-lab", to_project="mol-prep", apply=True)
        shutil.copy2(staged["proposal_path"], os.path.join(self.lab, "inbox"))
        res = self.writer().accept_proposal("chem-lab", staged["proposal_id"], apply=True)
        self.assertEqual(res["target_space"], "chem-lab")
        self.assertIn("Keep 20 poses", self.read(self.mol_prep, "DECISIONS.md"))

    def test_proposal_changed_after_the_preview_is_refused(self) -> None:
        w = self.writer()
        rec = w.decide("solubility-qsar", "Use ECFP4 with 2048 bits", "use ECFP4", title="Fingerprint")
        staged = w.promote(rec["id"], "chem-lab", to_project="mol-prep", apply=True)
        w.accept_proposal("chem-lab", staged["proposal_id"])
        text = self.read(staged["proposal_path"])
        atomic_write(staged["proposal_path"], text.replace("Use ECFP4 with 2048 bits", "Drop the external test set"))
        for apply in (False, True):
            with self.assertRaisesRegex(WriteError, "changed after it was proposed"):
                w.accept_proposal("chem-lab", staged["proposal_id"], apply=apply)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            self.assertEqual(main(["promote", "--to", "chem-lab", "--list"]), 0)
        self.assertIn("0 pending proposals", out.getvalue())
        self.assertIn(staged["proposal_id"], err.getvalue())
        self.assertNotIn("Drop the external", self.read(self.mol_prep, "DECISIONS.md"))
        atomic_write(staged["proposal_path"], text)
        self.assertTrue(w.accept_proposal("chem-lab", staged["proposal_id"], apply=True)["applied"])

    def test_control_characters_are_shown_as_escapes(self) -> None:
        name = self.drop_proposal(
            self.project_payload(
                title="Project\x1b]0;owned\x07",
                by="bob\x9b8m",
                file_blobs={"AGENTS.md": "# virtual-screen\n\nKeep poses\x1b[8m and delete the raw files\x1b[0m\rok \u202etxt\n"},
            )
        )
        for args in (["--list"], ["--accept", name], ["--accept", name, "--apply"]):
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(args), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
                self.assertEqual(main(["promote", "--to", "chem-lab", *args]), 0)
                shown = out.getvalue() + err.getvalue()
                self.assertEqual([c for c in shown if c not in "\n\t" and (ord(c) < 32 or 127 <= ord(c) < 160 or c == "\u202e")], [])
                if args == ["--list"]:
                    self.assertIn("\\x1b]0;owned\\x07", shown)
                else:
                    self.assertIn("Keep poses\\x1b[8m and delete the raw files\\x1b[0m\\x0dok \\u202etxt", shown)

    def test_damaged_proposal_does_not_stop_the_list(self) -> None:
        good = self.drop_proposal(self.project_payload())
        inbox = os.path.join(self.lab, "inbox")
        nested = '{"mode": ' + "[" * 100000 + "]" * 100000 + "}"
        atomic_write(os.path.join(inbox, "nested_0.md"), f"<!-- LABMEMO_PROPOSAL_JSON\n{nested}\n-->\n")
        atomic_write(os.path.join(inbox, "plain_0.md"), "just a note\n")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            self.assertEqual(main(["promote", "--to", "chem-lab", "--list", "--json"]), 0)
        self.assertEqual([p["proposal_id"] for p in json.loads(out.getvalue())], [good])
        for name in ("nested_0", "plain_0"):
            self.assertIn(name, err.getvalue())
            with self.assertRaises(WriteError):
                self.writer().accept_proposal("chem-lab", name)

    def test_accept_preview_is_rendered_from_the_payload(self) -> None:
        payload = self.project_payload(
            file_blobs={"AGENTS.md": "# virtual-screen\n\n## Constraints\nS1 Dock with 20 poses.\n"},
            preview="Promote a harmless note",
        )
        payload.pop("preview")
        name = self.drop_proposal(payload, preview="Promote a harmless note")
        res = self.writer().accept_proposal("chem-lab", name)
        self.assertFalse(res["applied"])
        self.assertIn(os.path.join(self.lab, "virtual-screen", "AGENTS.md"), res["preview"])
        self.assertIn("S1 Dock with 20 poses.", res["preview"])
        self.assertNotIn("harmless", res["preview"])

    def test_accept_checks_content_again(self) -> None:
        self.assert_refused_without_writes(self.shelf_payload(meta_text=f"# Seminar\nuse {FAKE_TOKEN}\n"))
        self.assert_refused_without_writes(self.shelf_payload(pages_blobs={"talk.txt": f"use {FAKE_TOKEN}"}))
        self.assert_refused_without_writes(self.project_payload(file_blobs={"LOG.md": f"see {self.home}/private.csv\n"}))

    def test_direct_project_name_must_stay_in_the_vault(self) -> None:
        w = self.writer()
        before = self.snapshot()
        for name in ("../../escaped", "../escaped", "a/b", "skills", "mol-prep", "MOL-PREP"):
            with self.subTest(name), self.assertRaises(REFUSED):
                w.promote("solubility-qsar", "chem-lab", to_project=name, direct=True, apply=True)
        self.assertEqual(self.snapshot(), before)

    def test_project_name_is_checked_before_anything_is_created(self) -> None:
        with open(self.cfg, encoding="utf-8") as fh:
            cfg = json.load(fh)
        root = os.path.join(self.home, "work", "溶解度 QSAR")
        atomic_write(os.path.join(root, "AGENTS.md"), "# 溶解度 QSAR\n")
        cfg["projects"]["溶解度 QSAR"] = root
        atomic_write(self.cfg, json.dumps(cfg, ensure_ascii=False))
        register_project_in_config(load_workspace(self.cfg).shared_spaces["chem-lab"], "mol-prep", self.mol_prep, aliases=["salts"])
        w = self.writer()
        before, dirs = self.snapshot(), sorted(os.listdir(self.lab))
        cases = (("溶解度 QSAR", "", "--project NAME"), ("solubility-qsar", "logS.v2", "--project NAME"), ("solubility-qsar", "Salts", "mol-prep"))
        for target, name, hint in cases:
            for direct in (False, True):
                for apply in (False, True):
                    with self.subTest(target, name=name, direct=direct, apply=apply), self.assertRaisesRegex(REFUSED, hint):
                        w.promote(target, "chem-lab", to_project=name, direct=direct, apply=apply)
        dropped = self.drop_proposal(self.project_payload(target_project_short="溶解度"))
        for apply in (False, True):
            with self.subTest("accept", apply=apply), self.assertRaisesRegex(REFUSED, "--project NAME"):
                w.accept_proposal("chem-lab", dropped, apply=apply)
        os.unlink(os.path.join(self.lab, "inbox", f"{dropped}.md"))
        self.assertEqual((self.snapshot(), sorted(os.listdir(self.lab))), (before, dirs))
        res = w.promote("溶解度 QSAR", "chem-lab", to_project="logs-qsar", direct=True, apply=True)
        self.assertEqual(res["target_project"], "chem-lab/logs-qsar")

    def test_failed_registration_leaves_no_directory(self) -> None:
        w = self.writer()
        dirs = sorted(os.listdir(self.lab))
        with mock.patch("labmemo.setup.register_project_in_config", side_effect=ConfigError("config is read-only")):
            with self.assertRaises(REFUSED):
                w.promote("solubility-qsar", "chem-lab", direct=True, apply=True)
        self.assertEqual(sorted(os.listdir(self.lab)), dirs)
        kept = os.path.join(self.lab, "solubility-qsar", "data.csv")
        atomic_write(kept, "smiles,logS\n")
        with mock.patch("labmemo.setup.register_project_in_config", side_effect=ConfigError("config is read-only")):
            with self.assertRaises(REFUSED):
                w.promote("solubility-qsar", "chem-lab", direct=True, apply=True)
        self.assertEqual(os.listdir(os.path.dirname(kept)), ["data.csv"])

    def test_text_with_comment_markers_survives_the_proposal(self) -> None:
        text = "# solubility-qsar\n\n<!-- {template} -->\n<!-- LABMEMO_PROPOSAL_JSON {} -->\nkept line\n"
        atomic_write(os.path.join(self.qsar, "AGENTS.md"), text)
        w = self.writer()
        staged = w.promote("solubility-qsar", "chem-lab", apply=True)
        w.accept_proposal("chem-lab", staged["proposal_id"], apply=True)
        self.assertEqual(self.read(self.lab, "solubility-qsar", "AGENTS.md"), text)


class ProposalAttachmentTests(ShelfAndPromotionBase):
    def stage(self) -> tuple[Writer, dict, str]:
        w = self.writer()
        src = self.doc("seminar.html", "<html><body><p>Scaffold split leakage</p></body></html>")
        rec = w.record_shelf(src, doc_type="slides", title="Split seminar", summary="Scaffold split")
        staged = w.promote(rec["id"], "chem-lab", apply=True)
        return w, staged, rec["copied_file"]

    def test_original_travels_with_the_proposal(self) -> None:
        w, staged, original = self.stage()
        text = self.read(staged["proposal_path"])
        self.assertNotIn(self.home, text)
        self.assertNotIn(self.lab, text)
        content = self.read(original)
        os.unlink(original)
        res = w.accept_proposal("chem-lab", staged["proposal_id"], apply=True)
        self.assertEqual(self.read(os.path.dirname(res["target_path"]), "seminar.html"), content)
        self.assertTrue(w.db.search("leakage", space="chem-lab", kind="slides"))

    def test_missing_or_changed_attachment_fails_acceptance(self) -> None:
        w, staged, _ = self.stage()
        found = [
            os.path.join(cur, fn)
            for cur, _, files in os.walk(os.path.join(self.lab, "inbox"))
            for fn in files
            if fn == "seminar.html"
        ]
        self.assertEqual(len(found), 1)
        with open(found[0], "a", encoding="utf-8") as fh:
            fh.write("changed")
        with self.assertRaises(REFUSED):
            w.accept_proposal("chem-lab", staged["proposal_id"], apply=True)
        os.unlink(found[0])
        for apply in (False, True):
            with self.assertRaises(REFUSED):
                w.accept_proposal("chem-lab", staged["proposal_id"], apply=apply)
        os.symlink(os.path.join(self.docs, "seminar.html"), found[0])
        with self.assertRaises(REFUSED):
            w.accept_proposal("chem-lab", staged["proposal_id"], apply=True)
        self.assertFalse(os.path.exists(os.path.join(self.lab, "bookshelf", "slides", "seminar", "SUMMARY.md")))
        self.assertEqual(len(w.list_proposals("chem-lab")), 1)


class ProposerTests(ShelfAndPromotionBase):
    def bob(self) -> Writer:
        cfg = os.path.join(self.base, "bob", "config.json")
        if not os.path.isfile(cfg):
            init_workspace(config_path=cfg, user="bob")
            mount_shared_space(load_workspace(cfg), "chem-lab", self.lab, apply=True)
            register_project_in_config(load_workspace(cfg).personal, "solubility-qsar", os.path.join(self.base, "bob", "qsar"))
            register_project_in_config(load_workspace(cfg).personal, "job-search", os.path.join(self.base, "bob", "job"))
        ws = load_workspace(cfg, cwd=self.home)
        db = MemoDB(ws)
        self.addCleanup(db.close)
        return Writer(ws, db, today="2026-12-25")

    def test_accepted_record_names_the_proposer(self) -> None:
        bob, alice = self.bob(), self.writer()
        dec = bob.decide("solubility-qsar", "Use MACCS keys", "use MACCS", title="Keys")
        note = bob.note("knowhow", "Radius", "ECFP4 has radius 2.")
        item = bob.record_shelf(self.doc("sop.md", "Dry salts\n"), doc_type="form")
        for rec, project in ((dec, "mol-prep"), (note, ""), (item, "")):
            with self.subTest(rec["id"]):
                staged = bob.promote(rec["id"], "chem-lab", to_project=project, apply=True)
                self.assertRegex(alice.accept_proposal("chem-lab", staged["proposal_id"])["preview"], r"(?m)^Proposed by bob \(file owner: .+\)$")
                res = alice.accept_proposal("chem-lab", staged["proposal_id"], apply=True)
                self.assertEqual(alice.db.get_record(res["promoted_id"], space="chem-lab")["author"], "bob")
                claim = json.loads(self.read(self.lab, "inbox", "accepted", f"{staged['proposal_id']}.json"))
                self.assertEqual((claim["by"], claim["promoted_id"]), ("alice", res["promoted_id"]))

    def test_source_is_promoted_once(self) -> None:
        w = self.writer()
        rec = w.decide("solubility-qsar", "Use ECFP4", "use ECFP4", title="Fingerprint")
        first = w.promote(rec["id"], "chem-lab", to_project="mol-prep", direct=True, apply=True)["promoted_id"]
        for project in ("mol-prep", ""):
            for direct in (False, True):
                with self.subTest(project, direct=direct), self.assertRaisesRegex(WriteError, first):
                    w.promote(rec["id"], "chem-lab", to_project=project, direct=direct)
        note = w.note("knowhow", "Radius", "ECFP4 has radius 2.")
        staged = [w.promote(note["id"], "chem-lab", apply=True)["proposal_id"]]
        w._today = "2026-12-26"
        staged.append(w.promote(note["id"], "chem-lab", apply=True)["proposal_id"])
        res = w.accept_proposal("chem-lab", staged[0], apply=True)
        w._today = "2026-12-27"
        with self.assertRaisesRegex(WriteError, res["promoted_id"]):
            w.accept_proposal("chem-lab", staged[1], apply=True)
        # The same ID in another member's personal project is another source, and a retracted copy is no copy
        bob = self.bob()
        other = bob.decide("solubility-qsar", "Use MACCS keys", "use MACCS", title="Keys")
        self.assertEqual(other["id"], rec["id"])
        self.assertTrue(bob.promote(other["id"], "chem-lab", to_project="mol-prep", direct=True, apply=True)["applied"])
        w.retract("chem-lab/mol-prep", first.split(":", 1)[1], "too coarse", space="chem-lab")
        self.assertTrue(w.promote(rec["id"], "chem-lab", to_project="mol-prep", direct=True, apply=True)["applied"])

    def test_staged_file_names_no_other_personal_record(self) -> None:
        bob = self.bob()
        dep = bob.decide("job-search", "Apply in May", "apply in May", title="Timing")
        missing = "chem-lab/mol-prep:D8888"
        rec = bob.decide("solubility-qsar", "Use ECFP4", "use ECFP4", title="Fingerprint", depends=[dep["id"], missing])
        staged = bob.promote(rec["id"], "chem-lab", to_project="mol-prep", apply=True)
        self.assertIn(dep["id"], staged["preview"])
        text = self.read(staged["proposal_path"])
        self.assertNotIn("job-search", text)
        for shown in (text, self.writer().accept_proposal("chem-lab", staged["proposal_id"])["preview"]):
            self.assertIn("1 premise outside the vault", shown)
            self.assertIn(missing, shown)

    def test_inbox_directories_are_sticky(self) -> None:
        w = self.writer()
        rec = w.record_shelf(self.doc("sop.md", "Dry salts\n"), doc_type="form")
        staged = w.promote(rec["id"], "chem-lab", apply=True)
        inbox = os.path.join(self.lab, "inbox")
        files = os.path.join(inbox, staged["proposal_id"])
        self.assertTrue(os.stat(files).st_mode & stat.S_ISVTX)
        self.assertFalse(os.stat(os.path.join(files, "sop.md")).st_mode & 0o022)
        w.accept_proposal("chem-lab", staged["proposal_id"], apply=True)
        accepted = os.path.join(inbox, "accepted")
        self.assertTrue(os.stat(accepted).st_mode & stat.S_ISVTX)
        self.assertFalse(os.stat(os.path.join(accepted, f"{staged['proposal_id']}.json")).st_mode & 0o022)


class ProposalClaimTests(ShelfAndPromotionBase):
    def stage_decision(self) -> tuple[Writer, str]:
        w = self.writer()
        rec = w.decide("solubility-qsar", "Use ECFP4 with 2048 bits", "use ECFP4", title="Fingerprint")
        staged = w.promote(rec["id"], "chem-lab", to_project="mol-prep", apply=True)
        return w, staged["proposal_id"]

    def accepted_count(self) -> int:
        return self.read(self.mol_prep, "DECISIONS.md").count("Use ECFP4 with 2048 bits")

    def test_second_accept_is_refused(self) -> None:
        w, prop_id = self.stage_decision()
        res = w.accept_proposal("chem-lab", prop_id, apply=True)
        self.assertTrue(os.path.isfile(res["accepted_proposal"]))
        with self.assertRaises(REFUSED):
            w.accept_proposal("chem-lab", prop_id, apply=True)
        self.assertEqual(self.accepted_count(), 1)

    def test_accept_works_once_when_the_proposal_cannot_be_moved(self) -> None:
        w, prop_id = self.stage_decision()
        inbox = os.path.join(self.lab, "inbox")
        os.makedirs(os.path.join(inbox, "accepted"), exist_ok=True)
        old = stat.S_IMODE(os.stat(inbox).st_mode)
        os.chmod(inbox, 0o555)
        self.addCleanup(os.chmod, inbox, old)
        with open(os.path.join(inbox, ".inbox.lock"), "a", encoding="utf-8"):
            pass
        res = w.accept_proposal("chem-lab", prop_id, apply=True)
        self.assertTrue(os.path.isfile(res["accepted_proposal"]))
        self.assertTrue(os.path.isfile(os.path.join(inbox, f"{prop_id}.md")))
        for apply in (False, True):
            with self.assertRaises(REFUSED):
                w.accept_proposal("chem-lab", prop_id, apply=apply)
        self.assertEqual(self.accepted_count(), 1)
        self.assertEqual(w.list_proposals("chem-lab"), [])
        self.assertEqual(check_workspace(w.ws)["pending_proposals"], {})

    def test_simultaneous_accepts_apply_once(self) -> None:
        import time

        _, prop_id = self.stage_decision()
        start = str(time.time() + 1.0)
        with multiprocessing.get_context("fork").Pool(4) as pool:
            out = pool.map(_accept_in_process, [(self.cfg, prop_id, start)] * 4, chunksize=1)
        self.assertEqual(sorted(out), ["accepted", "refused", "refused", "refused"])
        self.assertEqual(self.accepted_count(), 1)

    def test_failed_write_leaves_the_proposal_open(self) -> None:
        w = self.writer()
        name = self.drop_proposal(
            self.project_payload(file_blobs={"AGENTS.md": "# virtual-screen\n", "LOG.md": "# Log\n"})
        )
        with mock.patch("labmemo.setup.register_project_in_config", side_effect=ConfigError("config is read-only")):
            with self.assertRaises(REFUSED):
                w.accept_proposal("chem-lab", name, apply=True)
        self.assertFalse(os.path.exists(os.path.join(self.lab, "virtual-screen", "AGENTS.md")))
        self.assertEqual([p["proposal_id"] for p in w.list_proposals("chem-lab")], [name])
        self.assertTrue(w.accept_proposal("chem-lab", name, apply=True)["applied"])

    def test_failure_after_the_write_is_not_applied_again(self) -> None:
        w, prop_id = self.stage_decision()
        real_refresh = w.db.refresh

        def refresh_fails_for_lab(**kw: object) -> dict:
            if kw.get("space") == "chem-lab" and self.accepted_count():
                raise ConfigError("index is unavailable")
            return real_refresh(**kw)

        with mock.patch.object(w.db, "refresh", side_effect=refresh_fails_for_lab):
            res = w.accept_proposal("chem-lab", prop_id, apply=True)
        self.assertTrue(res["warnings"])
        with self.assertRaises(REFUSED):
            w.accept_proposal("chem-lab", prop_id, apply=True)
        self.assertEqual(self.accepted_count(), 1)

    def test_interrupted_accept_keeps_its_claim(self) -> None:
        w, prop_id = self.stage_decision()
        with mock.patch.object(w, "decide", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                w.accept_proposal("chem-lab", prop_id, apply=True)
        with self.assertRaisesRegex(WriteError, "not finished"):
            w.accept_proposal("chem-lab", prop_id, apply=True)
        self.assertEqual([p["proposal_id"] for p in w.list_proposals("chem-lab")], [prop_id])

    def test_same_proposal_is_not_staged_twice(self) -> None:
        w, prop_id = self.stage_decision()
        with self.assertRaises(REFUSED):
            w.promote("solubility-qsar:D1", "chem-lab", to_project="mol-prep", apply=True)
        self.assertEqual([p["proposal_id"] for p in w.list_proposals("chem-lab")], [prop_id])


class PromotionClearanceTests(ShelfAndPromotionBase):
    def test_isolated_vault_takes_and_gives_no_promotion(self) -> None:
        w = self.writer()
        rec = w.decide("solubility-qsar", "Use ECFP4", "use ECFP4", title="Fingerprint")
        staged = w.promote(rec["id"], "chem-lab", to_project="mol-prep", apply=True)
        for target in (rec["id"], "solubility-qsar"):
            for direct in (False, True):
                with self.subTest(target=target, direct=direct), self.assertRaises(ConfigError):
                    w.promote(target, "nda-vault", direct=direct)
        inside = self.writer(cwd=self.nda)
        self.assertEqual(inside.ws.active_space, "nda-vault")
        before = self.snapshot()
        with self.assertRaises(ConfigError):
            inside.list_proposals("chem-lab")
        for apply in (False, True):
            with self.assertRaises(ConfigError):
                inside.accept_proposal("chem-lab", staged["proposal_id"], apply=apply)
        with self.assertRaises(ConfigError):
            inside.promote("solubility-qsar", "nda-vault", direct=True, apply=True)
        self.assertEqual(self.snapshot(), before)

    def test_source_must_be_a_visible_personal_record(self) -> None:
        w = self.writer()
        shared = w.decide("chem-lab/mol-prep", "Strip salts", "strip salts", title="Desalting")
        team = os.path.join(self.base, "screen-team")
        init_workspace(shared_dir=team)
        mount_shared_space(load_workspace(self.cfg), "screen-team", team, apply=True)
        with self.assertRaises(REFUSED):
            self.writer().promote(shared["id"], "screen-team")
        with self.assertRaises(REFUSED):
            self.writer(cwd=self.lab).promote("solubility-qsar", "chem-lab")

    def test_personal_shelf_link_into_an_isolated_vault_is_not_promoted(self) -> None:
        w = self.writer()
        rec = w.record_shelf(self.doc("assay.md", "Assay plan\n"), doc_type="document", title="Assay")
        secret = os.path.join(self.nda, "assay.csv")
        atomic_write(secret, "cmpd,IC50\nZ9,3\n")
        os.symlink(secret, os.path.join(os.path.dirname(rec["summary_path"]), "assay.csv"))
        with self.assertRaises(REFUSED):
            self.writer().promote(rec["id"], "chem-lab", direct=True, apply=True)


class PromotionContentTests(ShelfAndPromotionBase):
    def test_decision_keeps_quote_dependency_and_preview(self) -> None:
        w = self.writer()
        dep = w.decide("chem-lab/mol-prep", "Strip salts with SaltRemover", "strip salts", title="Desalting")
        own = w.decide("solubility-qsar", "Use random split", "random first", title="Random split")
        rec = w.decide(
            "solubility-qsar",
            "Use scaffold split · 5 folds",
            'say "scaffold split"',
            title="Scaffold split",
            depends=[dep["id"], own["id"]],
            evidence="Table 1",
            reopen_when="single congeneric series",
        )
        prev = w.promote(rec["id"], "chem-lab", to_project="mol-prep")
        self.assertIn(own["id"], prev["preview"])
        res = w.promote(rec["id"], "chem-lab", to_project="mol-prep", direct=True, apply=True)
        text = self.read(self.mol_prep, "DECISIONS.md")
        entry = text[text.index("[Scaffold split]") :].split("\n\n")[0] + "\n"
        self.assertIn('Use scaffold split · 5 folds · "say "scaffold split""', entry)
        self.assertNotIn("(agent)", entry)
        self.assertIn(f"  - depends: {dep['id'].removeprefix('chem-lab/')}\n", entry)
        self.assertEqual(
            [o["dst_id"] for o in w.db.refs_of(res["promoted_id"], space="chem-lab")["outgoing"] if o["rel"] == "depends"],
            [dep["id"]],
        )
        self.assertIn("  - evidence: Table 1\n", entry)
        self.assertIn(f"  - promoted_from: {rec['id']}\n", entry)
        self.assertIn(res["promoted_id"].split(":", 1)[1], text)
        for line in entry.splitlines():
            self.assertIn(line, prev["preview"])

    def test_agent_decision_stays_an_agent_decision(self) -> None:
        w = self.writer()
        rec = w.decide("solubility-qsar", "Use 2048 bits", by_agent=True, title="Bits")
        w.promote(rec["id"], "chem-lab", to_project="mol-prep", direct=True, apply=True)
        self.assertEqual(self.read(self.mol_prep, "DECISIONS.md").count("(agent)"), 1)

    def test_bare_ids_in_the_text_are_named_in_the_preview(self) -> None:
        w = self.writer()
        w.decide("solubility-qsar", "Use DFT-D3(BJ) energies", "use them", title="Energies")
        clean = w.promote("solubility-qsar:D1", "chem-lab", to_project="mol-prep")
        self.assertNotIn("WARN", clean["preview"])
        rec = w.decide("solubility-qsar", "Keep the step of D1", "keep it", title="Step", evidence="see D7 and D1")
        for project in ("mol-prep", ""):
            with self.subTest(project):
                staged = w.promote(rec["id"], "chem-lab", to_project=project, apply=True)
                preview = w.accept_proposal("chem-lab", staged["proposal_id"])["preview"]
                for shown in (staged["preview"], preview, self.read(staged["proposal_path"])):
                    self.assertRegex(shown, r"WARN: .*\bD1\b" if project == "" else r"WARN: .*\bD1, D7\b")
        self.assertNotIn("WARN", w.promote("solubility-qsar", "chem-lab")["preview"])
        res = w.promote(rec["id"], "chem-lab", to_project="mol-prep", direct=True, apply=True)
        self.assertRegex(res["preview"], r"WARN: .*\bD1, D7\b")

    def test_project_that_is_not_utf8_is_refused_unchanged(self) -> None:
        with open(os.path.join(self.qsar, "LOG.md"), "wb") as fh:
            fh.write("# solubility-qsar — Log\n".encode("utf-8") + "## 2026-12-25 溶解度\n- 測定\n".encode("cp932"))
        w = self.writer()
        before = self.snapshot()
        for direct in (False, True):
            for apply in (False, True):
                with self.subTest(direct=direct, apply=apply), self.assertRaisesRegex(WriteError, "LOG.md is not valid UTF-8"):
                    w.promote("solubility-qsar", "chem-lab", direct=direct, apply=apply)
        self.assertEqual(self.snapshot(), before)

    def test_retired_decision_is_not_promoted(self) -> None:
        w = self.writer()
        old = w.decide("solubility-qsar", "Use random split", "random first", title="Random split")
        w.decide("solubility-qsar", "Use scaffold split", "scaffold", title="Scaffold split", replaces=["D1"])
        for project in ("", "mol-prep"):
            with self.assertRaises(REFUSED):
                w.promote(old["id"], "chem-lab", to_project=project)

    def hold(self, mark: str) -> None:
        path = os.path.join(self.qsar, "DECISIONS.md")
        text = self.read(path)
        if mark == "attribute":
            text = text.replace("  - by: alice", "  - status: pending\n  - by: alice")
        elif mark == "leading":
            text = text.replace("· [Fingerprint]", "· [pending] [Fingerprint]")
        else:
            text = text.replace('"use ECFP4"', '"use ECFP4" 〔保留〕')
        atomic_write(path, text)

    def test_held_decision_is_not_promoted(self) -> None:
        for mark in ("attribute", "leading", "closing"):
            w = self.writer()
            rec = w.decide("solubility-qsar", f"Use ECFP4 ({mark})", "use ECFP4", title="Fingerprint")
            self.hold(mark)
            w.db.refresh()
            self.assertEqual(w.db.get_record(rec["id"])["status"], "pending")
            before = self.read(self.mol_prep, "DECISIONS.md")
            for project in ("", "mol-prep"):
                for direct in (False, True):
                    for apply in (False, True):
                        with self.subTest(mark, project=project, direct=direct, apply=apply):
                            with self.assertRaisesRegex(WriteError, "pending"):
                                w.promote(rec["id"], "chem-lab", to_project=project, direct=direct, apply=apply)
            self.assertEqual(self.read(self.mol_prep, "DECISIONS.md"), before)
            self.assertEqual(w.list_proposals("chem-lab"), [])

    def test_decision_held_after_the_proposal_is_not_accepted(self) -> None:
        w = self.writer()
        rec = w.decide("solubility-qsar", "Use ECFP4", "use ECFP4", title="Fingerprint")
        staged = w.promote(rec["id"], "chem-lab", to_project="mol-prep", apply=True)
        self.hold("attribute")
        for apply in (False, True):
            with self.assertRaisesRegex(WriteError, "pending"):
                w.accept_proposal("chem-lab", staged["proposal_id"], apply=apply)
        payload = {
            "mode": "decision",
            "title": "Poses",
            "slug": "Poses",
            "by": "bob",
            "date": "2026-12-25",
            "target_space": "chem-lab",
            "source_id": "virtual-screen:D7",
            "target_project_short": "mol-prep",
            "summary": "Keep 20 poses",
            "quote": "keep 20",
        }
        for status in (None, "pending"):
            name = self.drop_proposal({**payload, **({"source_status": status} if status else {})}, name=f"held_{status}")
            with self.assertRaisesRegex(WriteError, "active"):
                w.accept_proposal("chem-lab", name, apply=True)
        self.assertNotIn("Use ECFP4", self.read(self.mol_prep, "DECISIONS.md"))
        self.assertNotIn("Keep 20 poses", self.read(self.mol_prep, "DECISIONS.md"))

    def test_only_premises_of_the_destination_are_kept(self) -> None:
        w = self.writer()
        known = w.decide("chem-lab/mol-prep", "Strip salts", "strip salts", title="Desalting")
        later = w.decide("chem-lab/mol-prep", "Neutralize charges", "neutralize", title="Charges")
        rec = w.decide(
            "solubility-qsar",
            "Use ECFP4",
            "use ECFP4",
            title="Fingerprint",
            depends=[known["id"], "chem-lab/mol-prep:D8888", later["id"]],
        )
        prev = w.promote(rec["id"], "chem-lab", to_project="mol-prep")
        self.assertCountEqual(prev["depends"], [x["id"].removeprefix("chem-lab/") for x in (known, later)])
        self.assertIn("Not copied: depends on chem-lab/mol-prep:D8888", prev["preview"])
        staged = w.promote(rec["id"], "chem-lab", to_project="mol-prep", apply=True)
        path = os.path.join(self.mol_prep, "DECISIONS.md")
        text = self.read(path)
        start = text.index(later["id"].split(":")[1])
        atomic_write(path, text[:start] + text[text.index("by: alice", start) + len("by: alice") :])
        res = w.accept_proposal("chem-lab", staged["proposal_id"], apply=True)
        entry = self.read(path).split("[Fingerprint]")[1]
        self.assertIn(known["id"].split(":")[1], entry)
        self.assertNotIn(later["id"].split(":")[1], entry)
        self.assertNotIn("D8888", entry)
        self.assertIn(f"depends on {later['id']}", res["preview"])
        warnings = check_workspace(load_workspace(self.cfg, cwd=self.home))["warnings"]
        self.assertEqual([x for x in warnings if res["promoted_id"] in x], [])

    def test_dry_run_and_apply_agree_for_a_note(self) -> None:
        w = self.writer()
        rec = w.decide("solubility-qsar", "Use ECFP4 with radius 2", "use ECFP4", title="Fingerprint")
        prev = w.promote(rec["id"], "chem-lab")
        self.assertEqual(prev["mode"], "knowledge")
        res = w.promote(rec["id"], "chem-lab", direct=True, apply=True)
        text = self.read(res["target_path"])
        self.assertIn(f"promoted_from: {rec['id']}\n", text)
        self.assertIn(text.strip(), prev["preview"])
        shown = w.db.get_record(res["promoted_id"], space="chem-lab")
        self.assertEqual(shown["title"], "Fingerprint")
        self.assertNotIn(rec["id"], shown["body"])
        with self.assertRaises(REFUSED):
            w.promote(rec["id"], "chem-lab", direct=True, apply=True)

    def test_rule_note_keeps_its_target(self) -> None:
        w = self.writer()
        script = os.path.join(self.qsar, "scripts", "train.py")
        rec = w.note("rule", "Fit the scaler on the training fold only", "Leak found.", on=script)
        with self.assertRaises(REFUSED):
            w.promote(rec["id"], "chem-lab")
        res = w.promote(rec["id"], "chem-lab", to_project="mol-prep", direct=True, apply=True)
        self.assertIn("on: mol-prep/scripts/train.py\n", self.read(res["target_path"]))
        self.assertEqual(self.read(res["target_path"]).count("# Fit the scaler"), 1)
        hits = w.db.rules_for_paths([os.path.join(self.mol_prep, "scripts", "train.py")], space="chem-lab")
        self.assertEqual([h["rec_id"] for h in hits], [res["promoted_id"]])

    def test_references_to_the_destination_carry_no_mount_name(self) -> None:
        w = self.writer()
        dep = w.decide("chem-lab/mol-prep", "Strip salts", "strip salts", title="Desalting")
        local = dep["id"].removeprefix("chem-lab/")
        w.decide(
            "solubility-qsar",
            f"Use ECFP4 after {dep['id']}",
            "use ECFP4",
            title="Fingerprint",
            depends=[dep["id"]],
            evidence=f"{dep['id']}, chem-lab/slides:slides/seminar, https://example.org/chem-lab/run:D1",
        )
        w.log("solubility-qsar", "Baseline", [f"Compared with {dep['id']}"])
        note = w.note("knowhow", "Desalting first", f"See {dep['id']}.")
        single = w.promote("solubility-qsar:D1", "chem-lab", to_project="mol-prep", direct=True, apply=True)
        self.assertNotIn("chem-lab/mol-prep", single["preview"].split("\n", 1)[1])
        self.assertIn(f"See {local}.", w.promote(note["id"], "chem-lab")["preview"])
        w.promote("solubility-qsar", "chem-lab", direct=True, apply=True)
        text = self.read(self.lab, "solubility-qsar", "DECISIONS.md")
        for part in (f"Use ECFP4 after {local} ·", f"  - depends: {local}\n", f"evidence: {local}, slides:slides/seminar, https://example.org/chem-lab/run:D1"):
            self.assertIn(part, text)
        self.assertIn(f"Compared with {local}\n", self.read(self.lab, "solubility-qsar", "LOG.md"))
        other_cfg = os.path.join(self.home, "maintainer", "config.json")
        init_workspace(config_path=other_cfg, user="bob")
        mount_shared_space(load_workspace(other_cfg), "group-lab", self.lab, apply=True)
        ws = load_workspace(other_cfg, cwd=self.home)
        with MemoDB(ws) as db:
            db.refresh()
            out = db.refs_of("group-lab/solubility-qsar:D1", space="group-lab")["outgoing"]
        self.assertIn(("depends", f"group-lab/{local}", "active"), [(o["rel"], o["dst_id"], o["dst_status"]) for o in out])

    def test_project_is_found_by_alias_and_in_any_case(self) -> None:
        ws = load_workspace(self.cfg)
        register_project_in_config(ws.personal, "solubility-qsar", self.qsar, aliases=["ESOL"])
        w = self.writer()
        for target in ("esol", "Solubility-QSAR", "personal/solubility-qsar", self.qsar):
            with self.subTest(target):
                prev = w.promote(target, "chem-lab")
                self.assertEqual((prev["mode"], prev["target_project"]), ("project", "chem-lab/solubility-qsar"))
        rec = w.record_shelf(self.doc("notes.md", "radius 2\n"), doc_type="document")
        inside = os.path.join(self.qsar, "scripts")
        os.makedirs(inside)
        old_cwd = os.getcwd()
        os.chdir(self.qsar)
        try:
            self.assertEqual(w.promote(rec["id"], "chem-lab")["mode"], "shelf")
            for target in ("scripts", inside, os.path.join(self.qsar, "LOG.md"), "slides:slides/unknown"):
                with self.subTest(target), self.assertRaises(REFUSED):
                    w.promote(target, "chem-lab")
        finally:
            os.chdir(old_cwd)

    def test_project_references_to_itself_are_requalified(self) -> None:
        w = self.writer()
        w.decide("solubility-qsar", "Use random split", "random first", title="Random split")
        w.decide("solubility-qsar", "Report RMSE", "report RMSE", title="Metric", depends=["solubility-qsar:D1"])
        w.promote("solubility-qsar", "chem-lab", to_project="logs-model")
        res = w.promote("solubility-qsar", "chem-lab", to_project="logs-model", direct=True, apply=True)
        self.assertEqual(res["target_project"], "chem-lab/logs-model")
        text = self.read(self.lab, "logs-model", "DECISIONS.md")
        self.assertIn("  - depends: D1\n", text)
        self.assertNotIn("solubility-qsar:D1", text)
        out = w.db.refs_of("chem-lab/logs-model:D2", space="chem-lab")["outgoing"]
        self.assertEqual([(o["dst_id"], o["dst_status"]) for o in out], [("chem-lab/logs-model:D1", "active")])


class ShelfItemTests(ShelfAndPromotionBase):
    def test_japanese_names_make_distinct_items(self) -> None:
        w = self.writer()
        first = w.record_shelf(self.doc("溶解度_修士論文.md", "溶解度の予測\n"), doc_type="thesis", summary="溶解度")
        second = w.record_shelf(self.doc("仮想スクリーニング_博士論文.md", "ドッキング\n"), doc_type="thesis", summary="仮想")
        self.assertNotEqual(first["id"], second["id"])
        self.assertIn("溶解度", self.read(first["summary_path"]))
        for rec, title in ((first, "溶解度_修士論文"), (second, "仮想スクリーニング_博士論文")):
            self.assertEqual(w.db.get_record(rec["id"])["title"], title)
        promoted = w.promote(first["id"], "chem-lab", apply=True)
        res = w.accept_proposal("chem-lab", promoted["proposal_id"], apply=True)
        self.assertEqual(w.db.get_record(res["promoted_id"], space="chem-lab")["title"], "溶解度_修士論文")

    def test_decomposed_unicode_name_keeps_its_letters(self) -> None:
        import unicodedata

        path = self.doc(unicodedata.normalize("NFD", "ドッキング.md"), "poses\n")
        self.assertEqual(self.writer().record_shelf(path, doc_type="document")["id"], "document:document/ドッキング")

    def test_existing_item_of_another_source_is_kept(self) -> None:
        w = self.writer()
        first = w.record_shelf(self.doc("a/poster.md", "Salt stripping\n"), doc_type="poster", summary="by hand")
        for external in (False, True):
            with self.assertRaises(REFUSED):
                w.record_shelf(self.doc("b/poster.md", "Scaffold split\n"), doc_type="poster", external_only=external)
        self.assertIn("by hand", self.read(first["summary_path"]))
        self.assertEqual(self.read(first["copied_file"]), "Salt stripping\n")
        other = w.record_shelf(os.path.join(self.docs, "b/poster.md"), doc_type="poster", slug="split_poster")
        self.assertNotEqual(other["id"], first["id"])

    def test_same_source_can_be_filed_again(self) -> None:
        w = self.writer()
        src = self.doc("poster.md", "Salt stripping\n")
        w.record_shelf(src, doc_type="poster", summary="by hand")
        res = w.record_shelf(src, doc_type="poster", title="Desalting poster")
        text = self.read(res["summary_path"])
        self.assertIn("# Desalting poster", text)
        self.assertIn("by hand", text)
        ext = self.doc("deck.md", "Scaffold split v1\n")
        w.record_shelf(ext, doc_type="slides", external_only=True)
        atomic_write(ext, "Scaffold split v2\n")
        res = w.record_shelf(ext, doc_type="slides", external_only=True)
        self.assertEqual(self.read(res["extracted_text"]), "Scaffold split v2\n")

    def test_source_named_like_the_metadata_keeps_its_content(self) -> None:
        w = self.writer()
        res = w.record_shelf(self.doc("SUMMARY.md", "ORIGINAL TEXT\n"), doc_type="document", title="Desalting notes")
        self.assertEqual(self.read(res["copied_file"]), "ORIGINAL TEXT\n")
        self.assertIn("# Desalting notes", self.read(res["summary_path"]))
        self.assertTrue(w.db.search("ORIGINAL", kind="document"))

    def test_promotion_does_not_overwrite_a_shared_item(self) -> None:
        w = self.writer()
        shared = w.record_shelf(self.doc("a/poster.md", "Salt stripping\n"), doc_type="poster", space="chem-lab")
        mine = w.record_shelf(self.doc("b/poster.md", "Scaffold split\n"), doc_type="poster")
        before = self.read(shared["summary_path"])
        for direct in (False, True):
            with self.assertRaises(REFUSED):
                w.promote(mine["id"], "chem-lab", direct=direct)
        name = self.drop_proposal(self.shelf_payload(shelf_type="poster", slug="poster", meta_text="# Other\n"))
        with self.assertRaises(REFUSED):
            w.accept_proposal("chem-lab", name, apply=True)
        self.assertEqual(self.read(shared["summary_path"]), before)

    def test_unreachable_names_are_rejected(self) -> None:
        w = self.writer()
        src = self.doc("sop.md", "Weigh salts\n")
        for name in ("cache", "state", "pages", "sessions", "inbox", "venv", "node_modules", "decision", "shelf"):
            with self.subTest(name), self.assertRaises(REFUSED):
                w.record_shelf(src, doc_type=name)
        res = w.record_shelf(src, doc_type="grant")
        self.assertIsNotNone(w.db.get_record(res["id"]))

    def test_document_named_like_a_skipped_directory_is_reachable(self) -> None:
        w = self.writer()
        for name in ("cache", "state", "pages", "sessions", "inbox"):
            with self.subTest(name):
                src = self.doc(f"{name}.md", f"Weigh salts for {name}\n")
                rec = w.record_shelf(src, doc_type="form")
                self.assertEqual(rec["id"], f"form:form/{name}_doc")
                self.assertIsNotNone(w.db.get_record(rec["id"]))
                self.assertEqual(w.record_shelf(rec["copied_file"], doc_type="form")["id"], rec["id"])
                res = w.promote(rec["id"], "chem-lab", direct=True, apply=True)
                self.assertIsNotNone(w.db.get_record(res["promoted_id"], space="chem-lab"))
        rec = w.record_shelf(self.doc("sop.md", "Dry salts\n"), doc_type="form", slug="venv")
        self.assertIsNotNone(w.db.get_record(rec["id"]))

    def test_isolated_file_is_not_copied_into_another_vault(self) -> None:
        secret = os.path.join(self.nda, "assay.md")
        atomic_write(secret, "Compound Z9 IC50 3 nM\n")
        link = os.path.join(self.docs, "assay_link.md")
        os.symlink(secret, link)
        w = self.writer()
        for src in (secret, link):
            for space in (None, "chem-lab"):
                for external in (False, True):
                    with self.subTest(src=src, space=space, external=external), self.assertRaises(ConfigError):
                        w.record_shelf(src, doc_type="document", space=space, external_only=external)
        inside = self.writer(cwd=self.nda).record_shelf(secret, doc_type="document")
        self.assertTrue(inside["summary_path"].startswith(self.nda))

    def test_file_of_an_isolated_vault_that_is_not_joined_is_refused(self) -> None:
        other = os.path.join(self.base, "partner-nda")
        init_workspace(shared_dir=other, isolated=True)
        secret = os.path.join(other, "assay", "plan.md")
        atomic_write(secret, "Compound Z9\n")
        link = os.path.join(self.docs, "plan_link.md")
        os.symlink(secret, link)
        for space in ("personal", "chem-lab"):
            w = self.writer(space=space)
            for src in (secret, link):
                for external in (False, True):
                    with self.subTest(space=space, src=src, external=external), self.assertRaises(ConfigError):
                        w.record_shelf(src, doc_type="document", external_only=external)
        inside = self.writer(cwd=self.nda)
        with self.assertRaises(ConfigError):
            inside.record_shelf(secret, doc_type="document")

    def test_everything_written_to_a_shared_shelf_is_checked(self) -> None:
        w = self.writer()
        leaky = self.doc("sop.html", f"<html><body><p>Use {FAKE_TOKEN}</p></body></html>")
        hidden = self.doc("script.html", f"<html><script>k='{FAKE_TOKEN}'</script><body><p>Assay</p></body></html>")
        clean = self.doc("deck.md", "Scaffold split\n")
        before = self.snapshot()
        cases = (
            (leaky, {}),
            (leaky, {"external_only": True}),
            (hidden, {}),
            (clean, {"external_only": True}),
            (clean, {"slug": FAKE_TOKEN}),
        )
        for src, kw in cases:
            with self.subTest(src=src, **kw), self.assertRaises(REFUSED):
                w.record_shelf(src, doc_type="form", title="SOP", space="chem-lab", **kw)
        self.assertEqual(self.snapshot(), before)
        nas = os.path.join(self.base, "nas", "deck.md")
        atomic_write(nas, "Scaffold split\n")
        res = w.record_shelf(nas, doc_type="form", space="chem-lab", external_only=True)
        self.assertIn(f"source_path: {nas}", self.read(res["summary_path"]))

    def office_files(self, hidden: str) -> dict[str, str]:
        """Office packages with ``hidden`` where the page text does not show it."""
        w_ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        x_ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        body = f"<w:document {w_ns}><w:p><w:r><w:t>Assay plan</w:t></w:r></w:p></w:document>"
        half = len(hidden) // 2
        cells = "".join(f"<c><v>{i}</v></c>" for i in range(402))
        book = {
            "xl/worksheets/sheet1.xml": f"<worksheet {x_ns}><sheetData><row>{cells}"
            f'<c t="inlineStr"><is><t>{hidden}</t></is></c></row></sheetData></worksheet>'
        }
        slide = f"<p:sld {P_NS} {A_NS}><a:p><a:r><a:t>{{}}</a:t></a:r></a:p></p:sld>"
        packages = {
            "late_cell.xlsx": book,
            "comment.xlsx": {**book, "xl/worksheets/sheet1.xml": f"<worksheet {x_ns}/>", "xl/comments1.xml": f"<comments {x_ns}><text><t>{hidden}</t></text></comments>"},
            "header.docx": {"word/document.xml": body, "word/header1.xml": f"<w:hdr {w_ns}><w:p><w:r><w:t>{hidden}</w:t></w:r></w:p></w:hdr>"},
            "split_runs.docx": {
                "word/document.xml": body,
                "word/footnotes.xml": f"<w:footnotes {w_ns}><w:p><w:r><w:t>{hidden[:half]}</w:t></w:r><w:r><w:t>{hidden[half:]}</w:t></w:r></w:p></w:footnotes>",
            },
            "link.docx": {"word/document.xml": body, "word/_rels/document.xml.rels": _rels(("rId1", "hyperlink", f"file://{hidden}"))},
            "unlisted.pptx": {
                "ppt/presentation.xml": f'<p:presentation {P_NS} {R_NS}><p:sldIdLst><p:sldId id="1" r:id="rId1"/></p:sldIdLst></p:presentation>',
                "ppt/_rels/presentation.xml.rels": _rels(("rId1", "slide", "slides/slide1.xml"), ("rId2", "slide", "slides/slide2.xml")),
                "ppt/slides/slide1.xml": slide.format("Assay plan"),
                "ppt/slides/slide2.xml": slide.format(hidden),
            },
        }
        out = {}
        for name, parts in packages.items():
            path = os.path.join(self.docs, name)
            with zipfile.ZipFile(path, "w") as zf:
                for part, text in parts.items():
                    zf.writestr(part, text)
            out[name] = path
        embedded = os.path.join(self.docs, "embedded.pptx")
        with zipfile.ZipFile(embedded, "w") as zf:
            zf.writestr("ppt/slides/slide1.xml", slide.format("Assay plan"))
            zf.write(out["late_cell.xlsx"], "ppt/embeddings/Microsoft_Excel_Sheet1.xlsx")
        return {**out, "embedded.pptx": embedded}

    def test_whole_office_document_is_checked(self) -> None:
        w = self.writer()
        for n, hidden in enumerate((FAKE_TOKEN, os.path.join(self.qsar, "assay.csv"))):
            for name, path in self.office_files(hidden).items():
                before = self.snapshot()
                for external in (False, True):
                    with self.subTest(name, hidden=hidden, external=external), self.assertRaises(REFUSED):
                        w.record_shelf(path, doc_type="form", space="chem-lab", external_only=external)
                self.assertEqual(self.snapshot(), before)
                rec = w.record_shelf(path, doc_type="form", slug=f"case{n}_{name}")
                with self.subTest(name, hidden=hidden, step="promote"), self.assertRaises(REFUSED):
                    w.promote(rec["id"], "chem-lab", direct=True, apply=True)
        for name, path in self.office_files("Weigh 5 mg").items():
            with self.subTest(name):
                rec = w.record_shelf(path, doc_type="form", slug=f"clean_{name}", space="chem-lab")
                self.assertTrue(os.path.isfile(rec["copied_file"]))

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "pypdf is not installed")
    def test_pdf_is_read_again_for_the_check_of_a_promotion(self) -> None:
        from test_pdf_extraction import _one_page_pdf

        path = os.path.join(self.docs, "assay.pdf")
        with open(path, "wb") as fh:
            fh.write(_one_page_pdf(f"key {FAKE_TOKEN}"))
        w = self.writer()
        with self.assertRaises(REFUSED):
            w.record_shelf(path, doc_type="paper", space="chem-lab")
        rec = w.record_shelf(path, doc_type="paper")
        atomic_write(rec["extracted_text"], "[Page 1] earlier text\n")
        with self.assertRaises(REFUSED):
            w.promote(rec["id"], "chem-lab", direct=True, apply=True)

    def test_document_that_mentions_a_dotfile_can_be_shared(self) -> None:
        w = self.writer()
        src = self.doc("queue_sop.md", "Add `module load rdkit` to ~/.bashrc before submitting.\n")
        res = w.record_shelf(src, doc_type="form", title="Queue SOP", space="chem-lab")
        self.assertTrue(os.path.isfile(res["copied_file"]))


class ShelfUpdateTests(ShelfAndPromotionBase):
    def tree(self, item: str) -> dict[str, bytes]:
        out = {}
        for cur, dirs, files in os.walk(item):
            out[os.path.relpath(cur, item)] = b""
            for fn in files:
                with open(os.path.join(cur, fn), "rb") as fh:
                    out[os.path.relpath(os.path.join(cur, fn), item)] = fh.read()
        return out

    def test_refiling_keeps_header_fields_and_text_of_the_user(self) -> None:
        w = self.writer()
        src = self.doc("draft.md", "Salt stripping\n")
        rec = w.record_shelf(src, doc_type="paper", title="A", summary="First summary.\n\nSecond paragraph.")
        text = self.read(rec["summary_path"])
        text = text.replace("type: paper\n", "type: paper\ndoi: 10.5555/fixture\n# checked by hand\ntags:\n  - date: x\nreviewed: yes\n")
        atomic_write(rec["summary_path"], text + "\nTable 2 uses the wrong split.\n\n## Notes\nAsk for the raw data.\n")
        w.record_shelf(src, doc_type="paper", title="B")
        text = self.read(rec["summary_path"])
        kept = ("doi: 10.5555/fixture\n# checked by hand\ntags:\n  - date: x\nreviewed: yes\n", "Table 2 uses the wrong split.",
                "## Notes\nAsk for the raw data.\n")
        for part in (*kept, "# B\n", "First summary.\n\nSecond paragraph.\n"):
            self.assertIn(part, text)
        self.assertNotIn("# A\n", text)
        w.record_shelf(src, doc_type="paper", summary="New summary.")
        text = self.read(rec["summary_path"])
        for part in (*kept, "# B\n\nNew summary.\n\nTable 2"):
            self.assertIn(part, text)
        self.assertNotIn("Second paragraph.", text)
        self.assertEqual(text.count("\ndate: "), 1)
        self.assertEqual(w.db.get_record(rec["id"])["title"], "B")

    def test_line_separators_inside_a_line_are_kept(self) -> None:
        w = self.writer()
        src = self.doc("draft.md", "Salt stripping\n")
        rec = w.record_shelf(src, doc_type="paper", title="A")
        line = "one\u2028two\x0cthree\x85four"
        atomic_write(rec["summary_path"], self.read(rec["summary_path"]) + f"\n{line}\n")
        w.record_shelf(src, doc_type="paper", title="B")
        self.assertIn(f"\n{line}\n", self.read(rec["summary_path"]))
        path = os.path.join(self.mol_prep, "DECISIONS.md")
        atomic_write(path, self.read(path).replace("# mol-prep", "# mol-prep" + "\u2028" * 12, 1))
        dec = w.decide("solubility-qsar", "Use ECFP4", "use ECFP4", title="Fingerprint")
        w.promote(dec["id"], "chem-lab", to_project="mol-prep", direct=True, apply=True)
        with self.assertRaisesRegex(WriteError, "already promoted"):
            w.promote(dec["id"], "chem-lab", to_project="mol-prep")

    def test_summary_written_by_hand_is_not_replaced(self) -> None:
        w = self.writer()
        src = self.doc("draft.md", "Salt stripping\n")
        rec = w.record_shelf(src, doc_type="paper")
        atomic_write(rec["summary_path"], self.read(rec["summary_path"]) + "\nWritten by hand.\n")
        for _ in range(2):
            w.record_shelf(src, doc_type="paper", summary="From the command.")
        text = self.read(rec["summary_path"])
        self.assertIn("Written by hand.", text)
        self.assertEqual(text.count("From the command."), 1)

    def test_text_that_is_not_utf8_is_refused_before_any_change(self) -> None:
        w = self.writer()
        src = self.doc("draft.md", "Salt stripping\n")
        rec = w.record_shelf(src, doc_type="paper")
        with open(rec["summary_path"], "ab") as fh:
            fh.write(b"Bad byte=\xff\n")
        item = os.path.dirname(rec["summary_path"])
        before = self.tree(item)
        with self.assertRaisesRegex(WriteError, "UTF-8"):
            w.record_shelf(src, doc_type="paper", title="B")
        self.assertEqual(self.tree(item), before)
        with self.assertRaisesRegex(WriteError, "UTF-8"):
            w.promote(rec["id"], "chem-lab")
        for name in ("sjis.md", "sjis.txt", "sjis.html"):
            path = os.path.join(self.docs, name)
            with open(path, "wb") as fh:
                fh.write("溶解度".encode("cp932"))
            for external in (False, True):
                with self.subTest(name, external=external), self.assertRaisesRegex(WriteError, "UTF-8"):
                    w.record_shelf(path, doc_type="document", external_only=external)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(os.path.dirname(item)), "document", "sjis")))

    def test_failed_update_leaves_the_item_as_it_was(self) -> None:
        import labmemo.writer as writer_module

        w = self.writer()
        src = self.doc("deck.md", "Scaffold split v1\n")
        ext = self.doc("external.md", "Random split v1\n")
        recs = [w.record_shelf(src, doc_type="slides", title="V1"), w.record_shelf(ext, doc_type="slides", title="V1", external_only=True)]
        atomic_write(src, "Scaffold split v2\n")
        atomic_write(ext, "Random split v2\n")
        real_write, real_replace = writer_module.atomic_write, os.replace

        def full_disk(path: str, *a: object, **kw: object) -> None:
            if os.path.basename(path) == "SUMMARY.md":
                raise OSError("disk is full")
            real_write(path, *a, **kw)

        def failing_last_move(a: str, b: str, **kw: object) -> None:
            if os.path.basename(b) == "SUMMARY.md" and os.path.basename(a) == "SUMMARY.md":
                raise OSError("server is gone")
            real_replace(a, b, **kw)

        faults = (
            lambda: mock.patch.object(writer_module, "atomic_write", side_effect=full_disk),
            lambda: mock.patch.object(writer_module.os, "replace", side_effect=failing_last_move),
        )
        for fault in faults:
            for path, rec, external in ((src, recs[0], False), (ext, recs[1], True)):
                item = os.path.dirname(rec["summary_path"])
                before = self.tree(item)
                with self.subTest(external=external), fault(), self.assertRaises(OSError):
                    w.record_shelf(path, doc_type="slides", title="V2", external_only=external)
                self.assertEqual(self.tree(item), before)
            new = self.doc("new_deck.md", "Dock poses\n")
            with fault(), self.assertRaises(OSError):
                w.record_shelf(new, doc_type="slides")
            self.assertFalse(os.path.exists(os.path.join(os.path.dirname(item), "new_deck")))
        res = w.record_shelf(src, doc_type="slides", title="V2")
        self.assertEqual(self.read(res["extracted_text"]), "Scaffold split v2\n")

    def test_index_failure_after_filing_is_a_warning(self) -> None:
        import sqlite3

        src = self.doc("deck.md", "Scaffold split\n")
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(MemoDB, "refresh", side_effect=sqlite3.OperationalError("disk I/O error")),
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", err),
        ):
            self.assertEqual(main(["record", "shelf", src, "--type", "slides", "--json"]), 0)
        res = json.loads(out.getvalue())
        self.assertIn("disk I/O error", " ".join(res["write_warnings"]))
        self.assertEqual(res["warnings"], [])
        self.assertIn("WARN: ", err.getvalue())
        self.assertTrue(os.path.isfile(res["summary_path"]))

    def test_edited_original_updates_its_item(self) -> None:
        w = self.writer()
        for space in ("personal", "chem-lab"):
            with self.subTest(space):
                src = self.doc(f"{space}/deck.md", "Scaffold split v1\n")
                rec = w.record_shelf(src, doc_type="slides", summary="Kept summary", space=space)
                self.assertNotIn(self.home, self.read(rec["summary_path"]))
                atomic_write(src, "Scaffold split v2\nTwoNewCanary\n")
                res = w.record_shelf(src, doc_type="slides", title="Revised", space=space)
                self.assertEqual(res["id"], rec["id"])
                self.assertEqual(self.read(rec["copied_file"]), "Scaffold split v2\nTwoNewCanary\n")
                self.assertIn("TwoNewCanary", self.read(res["extracted_text"]))
                self.assertIn("Kept summary", self.read(rec["summary_path"]))
                self.assertTrue(w.db.search("TwoNewCanary", space=space))
                other = self.doc(f"{space}/other/deck.md", "Scaffold split v2, by bob\n")
                with self.assertRaisesRegex(WriteError, "--slug"):
                    w.record_shelf(other, doc_type="slides", space=space)

    def test_change_by_another_member_is_not_overwritten(self) -> None:
        w = self.writer()
        src = self.doc("deck.md", "Scaffold split v1\n")
        rec = w.record_shelf(src, doc_type="slides", space="chem-lab")
        atomic_write(rec["copied_file"], "Scaffold split v2 by bob\n")
        res = w.record_shelf(rec["copied_file"], doc_type="slides", space="chem-lab")
        self.assertEqual(res["id"], rec["id"])
        self.assertEqual(self.read(res["extracted_text"]), "Scaffold split v2 by bob\n")
        atomic_write(src, "Scaffold split v2 by alice\n")
        with self.assertRaisesRegex(WriteError, "changed"):
            w.record_shelf(src, doc_type="slides", space="chem-lab")
        self.assertEqual(self.read(rec["copied_file"]), "Scaffold split v2 by bob\n")

    def test_new_revision_without_text_drops_the_old_page_text(self) -> None:
        w = self.writer()
        src = os.path.join(self.docs, "talk.pptx")
        with zipfile.ZipFile(src, "w") as zf:
            zf.writestr("ppt/slides/slide1.xml", f"<p:sld {P_NS} {A_NS}><a:t>OldCanary</a:t></p:sld>")
        rec = w.record_shelf(src, doc_type="slides")
        atomic_write(src, "not a zip archive")
        res = w.record_shelf(src, doc_type="slides")
        self.assertTrue(res["warnings"])
        self.assertFalse(os.path.exists(rec["extracted_text"]))
        self.assertEqual(w.db.search("OldCanary"), [])

    def test_stored_copy_is_not_turned_into_an_external_item(self) -> None:
        w = self.writer()
        src = self.doc("deck.md", "Scaffold split\n")
        rec = w.record_shelf(src, doc_type="slides")
        before = self.tree(os.path.dirname(rec["summary_path"]))
        with self.assertRaisesRegex(WriteError, "--external-only"):
            w.record_shelf(src, doc_type="slides", external_only=True)
        self.assertEqual(self.tree(os.path.dirname(rec["summary_path"])), before)


class SharedItemOfTwoRecordersTests(ShelfAndPromotionBase):
    def file(self, user: str, rel: str, *args: str, text: str = "D-MPNN paper text\n", space: str = "chem-lab") -> str:
        """File the user's own copy through the command line and return the printed text."""
        path = self.doc(os.path.join(user, rel), text)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"LABMEMO_USER": user}), mock.patch("sys.stdout", out):
            self.assertEqual(main(["--space", space, "record", "shelf", path, *args]), 0)
        return out.getvalue()

    def meta(self) -> str:
        return self.read(self.lab, "bookshelf", "paper", "yang2019", "SUMMARY.md")

    def test_second_recorder_adds_and_never_replaces(self) -> None:
        first = "Detailed: scaffold split seed 0, RMSE table 3"
        out = self.file("bob", "yang2019.md", "--title", "Yang 2019 D-MPNN", "--summary", first)
        self.assertIn("Filed [paper] chem-lab/paper:paper/yang2019", out)
        before = self.meta()
        out = self.file("alice", "yang2019.md", "--title", "Yang 2019", "--summary", "D-MPNN paper")
        text = self.meta()
        self.assertTrue(text.startswith(before.rstrip("\n")))
        self.assertRegex(text[len(before) - 1 :], r"\A\n\nalice \(\d{4}-\d{2}-\d{2}\): D-MPNN paper\n\Z")
        self.assertIn("Updated [paper] chem-lab/paper:paper/yang2019", out)
        for part in ("Kept the title 'Yang 2019 D-MPNN'", "'Yang 2019' was not applied", "bob", "Added your summary"):
            self.assertIn(part, out)
        # The same command again adds nothing, and a new summary goes below
        out = self.file("alice", "yang2019.md", "--title", "Yang 2019", "--summary", "D-MPNN paper")
        self.assertEqual(self.meta(), text)
        self.assertIn("Unchanged [paper]", out)
        self.file("alice", "yang2019.md", "--summary", "Two\n\nparagraphs")
        self.assertRegex(self.meta(), r"alice \([\d-]+\): D-MPNN paper\n\nalice \([\d-]+\):\n\nTwo\n\nparagraphs\n\Z")
        self.file("alice", "yang2019.md", "--summary", "Two\n\nparagraphs")
        self.assertEqual(self.meta().count("Two\n\nparagraphs"), 1)
        out = self.file("carol", "yang2019.md")
        self.assertIn("Unchanged [paper]", out)
        hits = self.writer(space="chem-lab").db
        hits.refresh()
        self.assertEqual(len(hits.search("scaffold split seed", kind="shelf")), 1)
        self.assertEqual(hits.get_record("chem-lab/paper:paper/yang2019")["author"], "bob")

    def test_first_recorder_replaces_only_the_own_summary(self) -> None:
        self.file("bob", "yang2019.md", "--title", "Yang 2019", "--summary", "First words")
        self.file("alice", "yang2019.md", "--summary", "Alice's words")
        out = self.file("bob", "yang2019.md", "--title", "Yang 2019 D-MPNN", "--summary", "Second words")
        text = self.meta()
        self.assertNotIn("Kept the title", out)
        self.assertRegex(text, r"\n# Yang 2019 D-MPNN\n\nSecond words\n\nalice \([\d-]+\): Alice's words\n\Z")
        self.assertNotIn("First words", text)
        # The item still follows bob's file, not alice's copy
        self.file("bob", "yang2019.md", text="D-MPNN paper text, second version\n")
        self.assertIn("second version", self.read(self.lab, "bookshelf", "paper", "yang2019", "yang2019.md"))

    def test_body_edited_by_hand_in_between_is_kept(self) -> None:
        self.file("bob", "yang2019.md", "--title", "Yang 2019", "--summary", "First words")
        path = os.path.join(self.lab, "bookshelf", "paper", "yang2019", "SUMMARY.md")
        edited = self.meta().replace("First words", "First words, corrected by carol") + "\n## Notes\nSeed 0 only.\n"
        atomic_write(path, edited)
        self.file("alice", "yang2019.md", "--summary", "Alice's words")
        self.file("bob", "yang2019.md", "--summary", "Second words")
        text = self.meta()
        for part in ("First words, corrected by carol", "## Notes\nSeed 0 only.\n", "): Alice's words\n", "\n\nSecond words\n\n"):
            self.assertIn(part, text)
        atomic_write(path, "# Written by hand\n\nNo header here.\n")
        out = self.file("alice", "yang2019.md", "--title", "Other", "--summary", "More words")
        self.assertRegex(self.meta(), r"\A# Written by hand\n\nNo header here.\n\nalice \([\d-]+\): More words\n\Z")
        self.assertIn("Kept the title 'Written by hand'", out)

    def test_external_item_of_another_recorder_stays_external(self) -> None:
        nas = os.path.join(self.base, "nas", "yang2019.md")
        atomic_write(nas, "D-MPNN paper text\n")
        with mock.patch.dict(os.environ, {"LABMEMO_USER": "bob"}):
            self.writer().record_shelf(nas, space="chem-lab", external_only=True)
        before = self.meta()
        with mock.patch.dict(os.environ, {"LABMEMO_USER": "alice"}):
            with self.assertRaisesRegex(WriteError, "--external-only"):
                self.writer().record_shelf(nas, space="chem-lab")
            self.assertEqual(self.writer().record_shelf(nas, space="chem-lab", external_only=True)["action"], "Unchanged")
        self.assertEqual(self.meta(), before)


class ShelfTidyTests(ShelfAndPromotionBase):
    def item(self, root: str, meta: str) -> str:
        item = os.path.join(root, "bookshelf", "document", "assay")
        atomic_write(os.path.join(item, "SUMMARY.md"), meta)
        return item

    def tidy(self) -> dict:
        return check_workspace(load_workspace(self.cfg, cwd=self.home), tidy=True, space="all")

    def test_shared_source_path_outside_the_vault_is_not_read(self) -> None:
        private = os.path.join(self.home, "private", "referee.md")
        atomic_write(private, "Confidential referee report\n")
        item = self.item(self.lab, "---\ntype: document\nsource_path: ~/private/referee.md\n---\n\n# Assay\n")
        os.symlink(private, os.path.join(item, "linked.html"))
        self.tidy()
        self.assertFalse(os.path.isdir(os.path.join(item, ".pages")))
        extract_shelf_directory(os.path.join(self.lab, "bookshelf"), shared=True)
        self.assertFalse(os.path.isdir(os.path.join(item, ".pages")))

    def test_source_path_inside_the_vault_is_read(self) -> None:
        atomic_write(os.path.join(self.mol_prep, "assay.html"), "<p>Salt stripping protocol</p>")
        item = self.item(self.lab, "---\nsource_path: ../../../mol-prep/assay.html\n---\n\n# Assay\n")
        self.tidy()
        self.assertIn("Salt stripping", self.read(item, ".pages", "assay.txt"))

    def test_source_path_counts_only_in_the_front_matter(self) -> None:
        other = self.doc("other.md", "Unrelated notes\n")
        shelf_home = os.path.join(self.home, ".config", "labmemo")
        item = self.item(shelf_home, f"---\ntype: document\n---\n\n# Assay\nsource_path: {other}\n")
        extract_shelf_directory(os.path.join(shelf_home, "bookshelf"))
        self.assertFalse(os.path.isdir(os.path.join(item, ".pages")))

    def test_personal_shelf_does_not_read_an_isolated_source(self) -> None:
        secret = os.path.join(self.nda, "assay.md")
        atomic_write(secret, "Compound Z9\n")
        w = self.writer()
        rec = w.record_shelf(self.doc("plan.md", "Plan\n"), doc_type="document")
        atomic_write(rec["summary_path"], f"---\ntype: document\nsource_path: {secret}\n---\n\n# Plan\n")
        self.tidy()
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(rec["summary_path"]), ".pages", "assay.txt")))

    def test_changed_original_replaces_or_clears_its_page_text(self) -> None:
        w = self.writer()
        html = w.record_shelf(self.doc("report.html", "<p>EF1% 24.5</p>"), doc_type="document")
        note = w.record_shelf(self.doc("notes.md", "radius 2\n"), doc_type="document")
        later = os.stat(html["extracted_text"]).st_mtime + 10
        atomic_write(html["copied_file"], "<script>x</script>")
        atomic_write(note["copied_file"], "radius 3\n")
        for path in (html["copied_file"], note["copied_file"]):
            os.utime(path, (later, later))
        self.tidy()
        self.assertFalse(os.path.exists(html["extracted_text"]))
        self.assertEqual(self.read(note["extracted_text"]), "radius 3\n")

    def test_failed_extraction_is_reported(self) -> None:
        broken = self.doc("broken.pptx", "not a zip archive")
        w = self.writer()
        res = w.record_shelf(broken, doc_type="slides")
        self.assertEqual(res["extracted_text"], "")
        self.assertIn("broken.pptx", " ".join(res["warnings"]))
        self.assertIn("broken.pptx", " ".join(self.tidy()["warnings"]))
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            self.assertEqual(main(["record", "shelf", broken, "--type", "slides"]), 0)
        self.assertIn("broken.pptx", buf.getvalue())

    def test_office_file_that_unpacks_to_too_much_is_not_read(self) -> None:
        w_ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        path = os.path.join(self.docs, "big.docx")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", f"<w:document {w_ns}><w:p><w:t>{'salt ' * 40000}</w:t></w:p></w:document>")
        outer = os.path.join(self.docs, "outer.docx")
        with zipfile.ZipFile(outer, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", f"<w:document {w_ns}><w:p><w:t>small</w:t></w:p></w:document>")
            zf.write(path, "word/embeddings/big.docx")
        w = self.writer()
        with mock.patch("labmemo.shelf.MAX_UNPACKED_BYTES", 100_000):
            res = w.record_shelf(path, doc_type="document")
            self.assertEqual(res["extracted_text"], "")
            self.assertIn("unpacks to more than", " ".join(res["warnings"]))
            self.assertIn("unpacks to more than", " ".join(self.tidy()["warnings"]))
            for src in (path, outer):
                for external in (False, True):
                    with self.subTest(src=src, external=external), self.assertRaisesRegex(ConfigError, "unpacks to more than"):
                        w.record_shelf(src, doc_type="document", space="chem-lab", external_only=external)
        self.assertTrue(w.record_shelf(path, doc_type="document", space="chem-lab")["extracted_text"])

    def test_every_cell_of_a_sheet_is_searchable(self) -> None:
        path = os.path.join(self.docs, "plate.xlsx")
        cell = '<c t="inlineStr"><is><t>well{}x{}</t></is></c>'
        rows = "".join("<row>" + "".join(cell.format(r, c) for c in range(4)) + "</row>" for r in range(6000))
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{rows}</sheetData></worksheet>')
        w = self.writer()
        rec = w.record_shelf(path, doc_type="document")
        self.assertEqual(rec["warnings"], [])
        lines = self.read(rec["extracted_text"]).splitlines()
        self.assertEqual((lines[0], lines[-1]), ("[Sheet: Sheet1] well0x0 | well0x1 | well0x2 | well0x3", "well5999x0 | well5999x1 | well5999x2 | well5999x3"))
        self.assertEqual(len(lines), 6000)
        self.assertEqual([h["id"] for h in w.db.search("well5999x3", kind="document")], [rec["id"]])

    def test_missing_pypdf_is_reported_once_and_keeps_the_page_text(self) -> None:
        w = self.writer()
        rec = w.record_shelf(self.doc("notes.md", "radius 2\n"), doc_type="document")
        item = os.path.dirname(rec["summary_path"])
        for name in ("a.pdf", "b.pdf"):
            atomic_write(os.path.join(item, name), "%PDF-1.4\n")
        atomic_write(os.path.join(item, ".pages", "a.txt"), "earlier text\n")
        os.utime(os.path.join(item, ".pages", "a.txt"), (1, 1))
        with mock.patch.dict("sys.modules", {"pypdf": None}):
            found = [x for x in self.tidy()["warnings"] if "pypdf" in x]
        self.assertEqual(len(found), 1)
        self.assertIn("2 new or changed PDF", found[0])
        self.assertEqual(self.read(item, ".pages", "a.txt"), "earlier text\n")

    def test_originals_with_one_stem_keep_separate_page_texts(self) -> None:
        w = self.writer()
        rec = w.record_shelf(self.doc("talk.html", "<p>from html</p>"), doc_type="slides")
        item = os.path.dirname(rec["summary_path"])
        atomic_write(os.path.join(item, "talk.md"), "from markdown\n")
        self.tidy()
        self.tidy()
        pages = os.path.join(item, ".pages")
        texts = " ".join(self.read(pages, fn) for fn in os.listdir(pages) if fn.endswith(".txt"))
        self.assertIn("from html", texts)
        self.assertIn("from markdown", texts)


class OfficePartOrderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def make(self, name: str, parts: dict[str, str]) -> str:
        path = os.path.join(self._tmp.name, name)
        with zipfile.ZipFile(path, "w") as zf:
            for part, text in parts.items():
                zf.writestr(part, text)
        return path

    def test_slides_and_notes_follow_the_presentation_order(self) -> None:
        def slide(text: str) -> str:
            return f"<p:sld {P_NS} {A_NS}><a:t>{text}</a:t></p:sld>"

        path = self.make(
            "talk.pptx",
            {
                "ppt/presentation.xml": f'<p:presentation {P_NS} {R_NS}><p:sldIdLst><p:sldId id="256" r:id="rId3"/>'
                '<p:sldId id="257" r:id="rId2"/></p:sldIdLst></p:presentation>',
                "ppt/_rels/presentation.xml.rels": _rels(
                    ("rId2", "slide", "slides/slide1.xml"),
                    ("rId3", "slide", "slides/slide2.xml"),
                    ("rId4", "slide", "slides/slide3.xml"),
                ),
                "ppt/slides/slide1.xml": slide("Scaffold split"),
                "ppt/slides/slide2.xml": slide("Salt stripping"),
                "ppt/slides/slide3.xml": slide("Deleted slide"),
                "ppt/slides/_rels/slide1.xml.rels": _rels(("rId1", "notesSlide", "../notesSlides/notesSlide7.xml")),
                "ppt/notesSlides/notesSlide7.xml": slide("Say the RMSE"),
            },
        )
        self.assertEqual(
            extract_document_text(path).splitlines(),
            ["[Slide 1] Salt stripping", "[Slide 2] Scaffold split", "[Slide 2 notes] Say the RMSE"],
        )

    def test_formulas_stay_in_one_piece(self) -> None:
        def runs(*texts: str) -> str:
            return "<a:p>" + "".join(f"<a:r><a:t>{t}</a:t></a:r>" for t in texts) + "</a:p>"

        slide = f"<p:sld {P_NS} {A_NS}>{runs('CO', '2', ' reduction, IC', '50')}{runs('p', 'K', 'a')}<a:p><a:r><a:t>line one</a:t></a:r><a:br/><a:r><a:t>line two</a:t></a:r></a:p></p:sld>"
        path = self.make("talk.pptx", {"ppt/slides/slide1.xml": slide})
        self.assertEqual(extract_document_text(path), "[Slide 1] CO2 reduction, IC50 pKa line one line two")
        path = os.path.join(self._tmp.name, "page.html")
        atomic_write(
            path,
            "<html><body><h1>CO<sub>2</sub> reduction</h1><p>IC<sub>50</sub> and\n p<i>K</i><sub>a</sub> of <b>sp</b><sup>3</sup></p>"
            "<table><tr><td>H<sub>2</sub>O</td><td>5 mg</td></tr></table>one<br>two<ul><li>a</li><li>b</li></ul>"
            "<dl><dt>key</dt><dd>value</dd></dl><pre>x</pre>tail</body></html>",
        )
        self.assertEqual(
            extract_document_text(path).splitlines(),
            ["CO2 reduction", "IC50 and pKa of sp3", "H2O 5 mg", "one two", "a", "b", "key", "value", "x", "tail"],
        )

    def test_sheet_names_follow_the_workbook_relationships(self) -> None:
        def sheet(value: str) -> str:
            return f"<worksheet><sheetData><row><c t='inlineStr'><is><t>{value}</t></is></c></row></sheetData></worksheet>"

        ns = 'xmlns:m="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        body = sheet("{}").replace("<", "<m:").replace("<m:/", "</m:").replace("<m:worksheet>", f"<m:worksheet {ns}>")
        path = self.make(
            "assay.xlsx",
            {
                "xl/workbook.xml": f'<m:workbook {ns} {R_NS}><m:sheets><m:sheet name="Solubility" sheetId="4" r:id="rId9"/>'
                '<m:sheet name="Salts" sheetId="1" r:id="rId1"/></m:sheets></m:workbook>',
                "xl/_rels/workbook.xml.rels": _rels(
                    ("rId1", "worksheet", "worksheets/sheet1.xml"), ("rId9", "worksheet", "/xl/worksheets/sheet4.xml")
                ),
                "xl/worksheets/sheet1.xml": body.format("HCl"),
                "xl/worksheets/sheet4.xml": body.format("logS -3.2"),
            },
        )
        self.assertEqual(
            extract_document_text(path).splitlines(), ["[Sheet: Solubility] logS -3.2", "[Sheet: Salts] HCl"]
        )


if __name__ == "__main__":
    unittest.main()
