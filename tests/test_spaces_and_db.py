"""Tests for personal/shared spaces, config security, SQLite FTS5 + graph edges, and relative rule matching."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest

from labmemo.config import atomic_write, load_workspace
from labmemo.db import MemoDB
from labmemo.setup import check_workspace, init_workspace, mount_shared_space, register_project_in_config


class SpaceAndSQLiteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.old_env = {k: os.environ.get(k) for k in ("LABMEMO_CONFIG", "LABMEMO_CACHE_DIR", "LABMEMO_WORKER")}
        self.cache_dir = os.path.join(self.base, "local_cache")
        os.environ["LABMEMO_CACHE_DIR"] = self.cache_dir

    def tearDown(self) -> None:
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_shared_permissions_and_forbidden_keys(self) -> None:
        shared_root = os.path.join(self.base, "chem-lab")
        init_workspace(shared_dir=shared_root, language="ja")
        st_mode = stat.S_IMODE(os.stat(os.path.join(shared_root, "skills")).st_mode)
        self.assertTrue(st_mode & 0o020)  # group writable
        inbox_mode = stat.S_IMODE(os.stat(os.path.join(shared_root, "inbox")).st_mode)
        self.assertTrue(inbox_mode & stat.S_ISVTX)  # sticky 03775 inbox/

        # Inject forbidden and escaping keys into shared config and ensure they are stripped/ignored
        sh_cfg = os.path.join(shared_root, ".labmemo", "config.json")
        with open(sh_cfg, encoding="utf-8") as fh:
            d = json.load(fh)
        d["judge"] = {"command": ["evil"]}
        d["user"] = "spoofed"
        d["bookshelves"] = ["papers", "/etc", "../../outside"]
        atomic_write(sh_cfg, json.dumps(d), shared=True)

        p_cfg = os.path.join(self.base, "personal", "config.json")
        init_workspace(config_path=p_cfg, user="alice")
        ws0 = load_workspace(p_cfg)
        mount_shared_space(ws0, "chem-lab", shared_root, apply=True)

        ws = load_workspace(p_cfg)
        self.assertEqual(ws.user, "alice")
        self.assertTrue(any("judge" in w for w in ws.warnings))
        self.assertTrue(any("/etc" in w for w in ws.warnings))
        self.assertTrue(any("outside" in w for w in ws.warnings))
        self.assertEqual(
            ws.shared_spaces["chem-lab"].bookshelves,
            [os.path.join(shared_root, "papers"), os.path.join(shared_root, "bookshelf")],
        )

    def test_incremental_sync_fts_graph_and_relative_rules(self) -> None:
        shared_root = os.path.join(self.base, "chem-lab")
        p_cfg = os.path.join(self.base, "personal", "config.json")
        init_workspace(config_path=p_cfg, user="alice")
        init_workspace(shared_dir=shared_root)
        ws0 = load_workspace(p_cfg)
        mount_shared_space(ws0, "chem-lab", shared_root, apply=True)

        ws = load_workspace(p_cfg)
        sh_proj_dir = os.path.join(shared_root, "mol-prep")
        register_project_in_config(ws.shared_spaces["chem-lab"], "mol-prep", sh_proj_dir, aliases=["desalt"])

        p_proj_dir = os.path.join(self.base, "work", "solubility-qsar")
        register_project_in_config(ws.personal, "solubility-qsar", p_proj_dir, aliases=["qsar"])

        # Populate shared decision, paper, and project-relative incident rule
        atomic_write(
            os.path.join(sh_proj_dir, "DECISIONS.md"),
            "# mol-prep — Decisions\n\n## Protocol\n"
            'D1 2026-12-20 · [Old salt rule] Keep counterions · "keep salts"\n'
            'D2 2026-12-24 · [Desalt SMILES] Strip counterions before canonicalization · "strip salts"\n'
            "  - replaces: D1\n",
            shared=True,
        )
        os.makedirs(os.path.join(sh_proj_dir, "scripts"), exist_ok=True)
        feat_script = os.path.join(sh_proj_dir, "scripts", "featurize.py")
        atomic_write(feat_script, "# script\n", shared=True)
        atomic_write(
            os.path.join(sh_proj_dir, "LOG.md"),
            "# mol-prep — Log\n\n## 2026-12-24 incident: Scaler leak\n"
            "- Rule: Never pass --fit on test sets.\n- On: scripts/featurize.py\n",
            shared=True,
        )
        paper_dir = os.path.join(shared_root, "bookshelf", "bemis1996")
        os.makedirs(paper_dir, exist_ok=True)
        atomic_write(
            os.path.join(paper_dir, "ABSTRACT.md"),
            "# Bemis-Murcko Molecular Frameworks\nDOI: 10.1021/jm9602928\n骨格分割の原典。\n",
            shared=True,
        )

        # Personal decision depending on superseded D1 vs active D2
        atomic_write(
            os.path.join(p_proj_dir, "DECISIONS.md"),
            "# solubility-qsar — Decisions\n\n## Splits\n"
            'D1 2026-12-25 · [Stale split] Split raw salts · "raw"\n'
            "  - depends: chem-lab/mol-prep:D1\n"
            'D2 2026-12-25 · [Scaffold split] Bemis-Murcko 骨格分割で評価する · "scaffold"\n'
            "  - depends: chem-lab/mol-prep:D2\n",
        )

        ws = load_workspace(p_cfg)
        with MemoDB(ws) as db:
            stats1 = db.refresh()
            self.assertGreater(stats1["added"], 0)
            # Second refresh with no file edits does zero reparsing
            stats2 = db.refresh()
            self.assertEqual(stats2, {"added": 0, "updated": 0, "removed": 0})

            # Active vs superseded status & stale_premise propagation
            old_sh = db.get_record("chem-lab/mol-prep:D1")
            new_sh = db.get_record("chem-lab/mol-prep:D2")
            self.assertEqual(old_sh["status"], "superseded")
            self.assertEqual(new_sh["status"], "active")

            p_d1 = db.get_record("solubility-qsar:D1")
            p_d2 = db.get_record("solubility-qsar:D2")
            self.assertEqual(p_d1["stale_premise"], 1)
            self.assertEqual(p_d2["stale_premise"], 0)

            # Japanese 2-char FTS5 search + English DOI search across personal + shared
            ja_hits = db.search("骨格")
            self.assertTrue(any(h["id"] == "solubility-qsar:D2" for h in ja_hits))
            self.assertTrue(any(h["id"] == "chem-lab/paper:bemis1996" for h in ja_hits))

            # Superseded records are excluded from default active search
            salt_hits = db.search("counterions")
            self.assertEqual([h["id"] for h in salt_hits], ["chem-lab/mol-prep:D2"])

            # Lineage and reverse dependencies
            hist = db.history_chain("chem-lab/mol-prep:D1")
            self.assertEqual([h["id"] for h in hist], ["chem-lab/mol-prep:D1", "chem-lab/mol-prep:D2"])
            refs = db.refs_of("chem-lab/mol-prep:D2")
            self.assertEqual([r["id"] for r in refs["active_impact"]], ["solubility-qsar:D2"])

            # Project-relative rule match works even on a separate clone path of `mol-prep`!
            clone_dir = os.path.join(self.base, "clones", "mol-prep")
            os.makedirs(os.path.join(clone_dir, "scripts"))
            clone_feat = os.path.join(clone_dir, "scripts", "featurize.py")
            atomic_write(clone_feat, "# cloned\n")
            register_project_in_config(ws.personal, "mol-prep", clone_dir)

        ws2 = load_workspace(p_cfg)
        with MemoDB(ws2) as db2:
            db2.refresh()
            matched_rules = db2.rules_for_paths([clone_feat])
            self.assertEqual(len(matched_rules), 1)
            self.assertIn("Never pass --fit", matched_rules[0]["rule_text"])

            # Corruption self-healing: overwrite SQLite file with garbage and reconnect
            db_file = db2.path
        with open(db_file, "wb") as fh:
            fh.write(b"NOT A VALID SQLITE DATABASE")
        chk = check_workspace(ws2)
        self.assertTrue(chk["ok"])
        self.assertGreater(chk["records"], 5)

    def test_personal_excludes_and_worker_restriction(self) -> None:
        p_dir = os.path.join(self.base, "secret-proj")
        os.makedirs(p_dir)
        atomic_write(os.path.join(p_dir, "AGENTS.md"), "# secret-proj\n\n## State\n- Top secret compound X99\n")
        restr_tsv = os.path.join(self.base, "restricted.tsv")
        atomic_write(restr_tsv, f"path\n{p_dir}\n")

        p_cfg = os.path.join(self.base, "config.json")
        atomic_write(
            p_cfg,
            json.dumps(
                {
                    "user": "alice",
                    "projects": {"secret-proj": p_dir},
                    "restricted_lists": [restr_tsv],
                }
            ),
        )
        ws_main = load_workspace(p_cfg)
        with MemoDB(ws_main) as db:
            db.refresh()
            self.assertEqual(len(db.search("X99")), 1)

        os.environ["LABMEMO_WORKER"] = "1"
        ws_worker = load_workspace(p_cfg)
        with MemoDB(ws_worker) as db_w:
            self.assertEqual(len(db_w.search("X99")), 0)

    def test_solo_personal_workspace_needs_zero_clearance_config(self) -> None:
        solo_cfg = os.path.join(self.base, "solo", "config.json")
        init_workspace(config_path=solo_cfg, user="solo-researcher")
        with open(solo_cfg, encoding="utf-8") as fh:
            raw_cfg = json.load(fh)
        # Solo configuration has zero clearance / shared-vault boilerplate keys
        self.assertNotIn("isolated", raw_cfg)
        self.assertNotIn("spaces", raw_cfg)

        ws = load_workspace(solo_cfg)
        self.assertEqual(ws.active_space, "personal")
        self.assertEqual(ws.shared_spaces, {})
        solo_proj = os.path.join(self.base, "solo_work", "qsar-solo")
        register_project_in_config(ws.personal, "qsar-solo", solo_proj)
        ws = load_workspace(solo_cfg)
        with MemoDB(ws) as db:
            db.refresh()
            # Exactly one local SQLite file created for solo user
            sqlite_files = [f for f in os.listdir(self.cache_dir) if f.endswith(".sqlite")]
            self.assertEqual(len(sqlite_files), 1)
            chk = check_workspace(ws)
            self.assertTrue(chk["ok"])
            self.assertEqual(len(chk["vault_dbs"]), 1)

    def test_per_vault_sqlite_files_and_3_tier_clearance_isolation(self) -> None:
        p_cfg = os.path.join(self.base, "personal", "config.json")
        lab_root = os.path.join(self.base, "chem-lab")
        nda_root = os.path.join(self.base, "nda-partner")

        init_workspace(config_path=p_cfg, user="alice")
        init_workspace(shared_dir=lab_root)
        init_workspace(shared_dir=nda_root, isolated=True)

        ws0 = load_workspace(p_cfg)
        mount_shared_space(ws0, "chem-lab", lab_root, apply=True)
        mount_shared_space(ws0, "nda-partner", nda_root, isolated=True, apply=True)

        ws1 = load_workspace(p_cfg)
        p_proj = os.path.join(self.base, "work", "personal-notes")
        lab_proj = os.path.join(lab_root, "mol-prep")
        nda_proj = os.path.join(nda_root, "series-z")
        register_project_in_config(ws1.personal, "personal-notes", p_proj)
        register_project_in_config(ws1.shared_spaces["chem-lab"], "mol-prep", lab_proj)
        register_project_in_config(ws1.shared_spaces["nda-partner"], "series-z", nda_proj)

        atomic_write(os.path.join(p_proj, "DECISIONS.md"), '# personal-notes\n\n## Gen\nD1 2026-12-25 · Personal draft ALPHA11 · "a"\n')
        atomic_write(os.path.join(lab_proj, "DECISIONS.md"), '# mol-prep\n\n## Gen\nD1 2026-12-25 · Shared lab rule BETA22 · "b"\n', shared=True)
        atomic_write(os.path.join(nda_proj, "DECISIONS.md"), '# series-z\n\n## Gen\nD1 2026-12-25 · Confidential NDA compound OMEGA99 · "c"\n', shared=True)

        # Verify distinct physical SQLite files per vault
        ws_p = load_workspace(p_cfg)
        db_paths = {sp: ws_p.space_db_path(sp) for sp in ("personal", "chem-lab", "nda-partner")}
        self.assertEqual(len(set(db_paths.values())), 3)

        # Tier 1: Personal session sees personal + non-isolated shared (`chem-lab`), NEVER `nda-partner`
        with MemoDB(ws_p) as db_p:
            db_p.refresh()
            self.assertEqual(len(db_p.search("ALPHA11")), 1)
            self.assertEqual(len(db_p.search("BETA22")), 1)
            self.assertEqual(len(db_p.search("OMEGA99")), 0)
            self.assertEqual(len(db_p.search("OMEGA99", space="all")), 0)
            self.assertTrue(os.path.isfile(db_paths["personal"]))
            self.assertTrue(os.path.isfile(db_paths["chem-lab"]))
            self.assertFalse(os.path.exists(db_paths["nda-partner"]))  # NDA DB not even opened!

        # Tier 2: Shared lab session sees ONLY `chem-lab` (personal drafts do not leak in)
        ws_lab = load_workspace(p_cfg, space="chem-lab")
        with MemoDB(ws_lab) as db_l:
            db_l.refresh()
            self.assertEqual(len(db_l.search("BETA22")), 1)
            self.assertEqual(len(db_l.search("ALPHA11")), 0)
            self.assertEqual(len(db_l.search("OMEGA99")), 0)

        # Tier 3: Isolated NDA session sees ONLY `nda-partner` and blocks cross-vault queries
        ws_nda = load_workspace(p_cfg, space="nda-partner")
        with MemoDB(ws_nda) as db_n:
            db_n.refresh()
            self.assertTrue(os.path.isfile(db_paths["nda-partner"]))
            self.assertEqual(len(db_n.search("OMEGA99")), 1)
            self.assertEqual(len(db_n.search("ALPHA11")), 0)
            self.assertEqual(len(db_n.search("BETA22")), 0)
            self.assertEqual(len(db_n.search("BETA22", space="all")), 0)


if __name__ == "__main__":
    unittest.main()
