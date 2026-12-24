"""Tests for atomic Markdown Writer, 2-mode `inbox/` & `--direct` promote, 5-type bookshelf, and concurrency."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import os
import tempfile
import unittest
import zipfile

from labmemo.config import ConfigError, atomic_write, load_workspace
from labmemo.db import MemoDB
from labmemo.setup import check_workspace, init_workspace, mount_shared_space, register_project_in_config
from labmemo.writer import Writer


def _parallel_decide_worker(args: tuple[str, str, int]) -> str:
    cfg_path, cache_dir, idx = args
    os.environ["LABMEMO_CACHE_DIR"] = cache_dir
    ws = load_workspace(cfg_path)
    with MemoDB(ws) as db:
        w = Writer(ws, db, today="2026-12-25")
        res = w.decide("solubility-qsar", f"Parallel decision item {idx}", f"approve {idx}", title=f"Item {idx}")
        return res["id"]


def _make_sample_pptx(path: str) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<a:t>Bemis-Murcko Seminar Overview</a:t><a:t>RMSE 0.48 logS</a:t></p:sld>",
        )
        zf.writestr(
            "ppt/notesSlides/notesSlide1.xml",
            '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<a:t>Emphasize counterion stripping before split</a:t></p:notes>",
        )


def _make_sample_docx(path: str) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Doctoral Thesis Chapter 3: Aqueous Solubility QSAR</w:t></w:r></w:p></w:body>"
            "</w:document>",
        )


def _make_sample_xlsx(path: str) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheets><sheet name="ReagentSOP" sheetId="1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>DMSO stock 10 mM</t></si><si><t>Store at -20C</t></si></sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row></sheetData></worksheet>',
        )


class WriterAndPromoteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.cache_dir = os.path.join(self.base, "cache")
        self.old_cache = os.environ.get("LABMEMO_CACHE_DIR")
        os.environ["LABMEMO_CACHE_DIR"] = self.cache_dir

        self.shared_root = os.path.join(self.base, "chem-lab")
        self.nda_root = os.path.join(self.base, "nda-vault")
        self.p_cfg = os.path.join(self.base, "personal", "config.json")
        init_workspace(config_path=self.p_cfg, user="alice")
        init_workspace(shared_dir=self.shared_root)
        init_workspace(shared_dir=self.nda_root, isolated=True)
        ws0 = load_workspace(self.p_cfg)
        mount_shared_space(ws0, "chem-lab", self.shared_root, apply=True)
        mount_shared_space(ws0, "nda-vault", self.nda_root, isolated=True, apply=True)

        ws1 = load_workspace(self.p_cfg)
        self.p_proj = os.path.join(self.base, "work", "solubility-qsar")
        self.sh_proj = os.path.join(self.shared_root, "mol-prep")
        self.nda_proj = os.path.join(self.nda_root, "secret-lead")
        register_project_in_config(ws1.personal, "solubility-qsar", self.p_proj)
        register_project_in_config(ws1.shared_spaces["chem-lab"], "mol-prep", self.sh_proj)
        register_project_in_config(ws1.shared_spaces["nda-vault"], "secret-lead", self.nda_proj)
        self.ws = load_workspace(self.p_cfg)

    def tearDown(self) -> None:
        if self.old_cache is None:
            os.environ.pop("LABMEMO_CACHE_DIR", None)
        else:
            os.environ["LABMEMO_CACHE_DIR"] = self.old_cache
        self._tmp.cleanup()

    def test_distributed_shared_ids_and_two_mode_promote_workflow(self) -> None:
        with MemoDB(self.ws) as db:
            w = Writer(self.ws, db, today="2026-12-25")
            # Shared decision defaults to collision-free distributed Git ID (`D-YYYYMMDD-user-hash`)
            r_sh = w.decide("chem-lab/mol-prep", "Strip salts with RDKit SaltRemover", "strip salts", title="Desalting")
            self.assertRegex(r_sh["id"], r"^chem-lab/mol-prep:D-20261225-alice-[0-9a-f]{4}$")

            # Personal decision defaults to sequential D1, D2 and CAN depend on shared decision freely
            w.decide("solubility-qsar", "Use random split first", "start with random", title="Random split")
            r_p2 = w.decide(
                "solubility-qsar",
                f"Evaluate on Bemis-Murcko scaffolds (see {self.p_proj}/20261225_bench/README.md)",
                "switch to scaffold split",
                title="Scaffold split",
                replaces=["D1"],
                depends=[r_sh["id"]],
                evidence="Table 1 (random 0.48 vs scaffold 0.61; 10.1021/jm9602928)",
            )
            self.assertEqual(r_p2["id"], "solubility-qsar:D2")
            self.assertTrue(os.path.isfile(os.path.join(self.p_proj, "log", "decisions_replaced.md")))

            # Shared write MUST reject secrets, private paths, and unpromoted personal IDs
            with self.assertRaises(ConfigError):
                w.decide("chem-lab/mol-prep", "Leak key sk-proj-abcdefghijklmnopqrstuvwxyz12345", "no")
            with self.assertRaises(ConfigError):
                w.decide("chem-lab/mol-prep", f"Cite private path {self.p_proj}/secret.csv", "no")
            with self.assertRaises(ConfigError):
                w.decide("chem-lab/mol-prep", "Depend on solubility-qsar:D2 directly", "no")

            # Mode 1 (Default): Proposal staged in `<shared_root>/inbox/` (`03775`) + maintainer `--accept`
            prev = w.promote("solubility-qsar:D2", "chem-lab", to_project="mol-prep", apply=False)
            self.assertFalse(prev["applied"])
            self.assertEqual(prev["delivery"], "proposal")
            self.assertNotIn(self.p_proj, prev["preview"])
            self.assertIn("20261225_bench/README.md", prev["preview"])

            staged = w.promote("solubility-qsar:D2", "chem-lab", to_project="mol-prep", apply=True)
            self.assertTrue(staged["applied"])
            self.assertTrue(os.path.isfile(staged["proposal_path"]))
            pending = w.list_proposals("chem-lab")
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["proposal_id"], staged["proposal_id"])

            chk = check_workspace(self.ws)
            self.assertEqual(chk["pending_proposals"], {"chem-lab": 1})

            accepted = w.accept_proposal("chem-lab", staged["proposal_id"], apply=True)
            self.assertTrue(accepted["applied"])
            self.assertRegex(accepted["promoted_id"], r"^chem-lab/mol-prep:D-20261225-alice-[0-9a-f]{4}$")
            self.assertEqual(len(w.list_proposals("chem-lab")), 0)
            self.assertTrue(os.path.isfile(accepted["accepted_proposal"]))

            # Incident stores project-relative path; done moves open-work #1; note writes into personal vault
            script_abs = os.path.join(self.p_proj, "scripts", "train.py")
            os.makedirs(os.path.dirname(script_abs), exist_ok=True)
            atomic_write(script_abs, "print('ok')\n")
            inc = w.incident(
                "solubility-qsar",
                "Scaler fit on test fold",
                ["Problem: data leak"],
                rule="Fit scaler on train fold only.",
                on=[script_abs],
            )
            self.assertIn("On: scripts/train.py", inc["entry"])
            self.assertNotIn(self.p_proj, inc["entry"])

            w.done("solubility-qsar", 1)
            note = w.note("knowhow", "Morgan radius choice", "ECFP4 matches radius=2.")
            self.assertTrue(os.path.isfile(note["path"]))
            self.assertTrue(note["path"].startswith(self.base))

            # Mode 2 (`--direct`): Directly promote entire personal project into shared vault
            proj_prom = w.promote("solubility-qsar", "chem-lab", direct=True, apply=True)
            self.assertTrue(os.path.isfile(os.path.join(self.shared_root, "solubility-qsar", "DECISIONS.md")))
            self.assertEqual(proj_prom["target_project"], "chem-lab/solubility-qsar")

        # Isolated NDA vault MUST refuse promotion out to `chem-lab`
        ws_nda = load_workspace(self.p_cfg, space="nda-vault")
        with MemoDB(ws_nda) as db_n:
            w_n = Writer(ws_nda, db_n, today="2026-12-25")
            r_nda = w_n.decide("nda-vault/secret-lead", "Confidential scaffold Z9", "keep under NDA")
            with self.assertRaises(ConfigError):
                w_n.promote(r_nda["id"], "chem-lab", to_project="mol-prep", direct=True, apply=True)

    def test_5_type_bookshelf_extraction_external_only_and_promotion(self) -> None:
        docs_dir = os.path.join(self.base, "raw_docs")
        os.makedirs(docs_dir)
        pptx_p = os.path.join(docs_dir, "group_seminar_2026.pptx")
        docx_p = os.path.join(docs_dir, "ohmura_phd_thesis.docx")
        xlsx_p = os.path.join(docs_dir, "assay_sop.xlsx")
        html_p = os.path.join(docs_dir, "q4_screening_report.html")

        _make_sample_pptx(pptx_p)
        _make_sample_docx(docx_p)
        _make_sample_xlsx(xlsx_p)
        atomic_write(
            html_p,
            "<html><head><script>var secret='ignore_me';</script></head>"
            "<body><h1>Virtual Screening Benchmark Report</h1><p>Hit enrichment EF1% reached 24.5x.</p></body></html>",
        )

        with MemoDB(self.ws) as db:
            w = Writer(self.ws, db, today="2026-12-25")
            r_sl = w.record_shelf(pptx_p, doc_type="slides", title="Weekly QSAR Seminar", summary="Scaffold split slides")
            r_po = w.record_shelf(pptx_p, doc_type="poster", slug="icbbs_poster", title="ICBBS A0 Poster", summary="A0 vertical poster")
            r_th = w.record_shelf(
                docx_p,
                doc_type="thesis",
                title="PhD Thesis on Solubility",
                external_only=True,
            )
            r_ad = w.record_shelf(xlsx_p, doc_type="admin", title="DMSO Assay SOP", space="chem-lab")
            r_doc = w.record_shelf(html_p, doc_type="document", title="Q4 Screening Short Report")
            # User-defined arbitrary custom category (e.g. `grant` for KAKENHI / fellowship application)
            grant_md = os.path.join(docs_dir, "kakenhi_dc2.md")
            atomic_write(grant_md, "# JSPS DC2 Fellowship Proposal\nAim: scaffold-generalizable logS prediction.\n")
            r_gr = w.record_shelf(grant_md, doc_type="grant", title="JSPS DC2 Application")

            self.assertTrue(os.path.isfile(r_sl["extracted_text"]))
            self.assertEqual(r_th["copied_file"], "")  # heavy binary kept external!
            self.assertTrue(os.path.isfile(r_th["extracted_text"]))

            # Verify all 6 standard categories + custom `grant` category via exact `-k` AND umbrella `-k shelf`
            self.assertTrue(any(h["id"] == r_sl["id"] for h in db.search("counterion stripping", kind="slides")))
            self.assertTrue(any(h["id"] == r_po["id"] for h in db.search("ICBBS", kind="poster")))
            self.assertTrue(any(h["id"] == r_th["id"] for h in db.search("Doctoral Thesis Chapter", kind="thesis")))
            self.assertTrue(any(h["id"] == r_ad["id"] for h in db.search("ReagentSOP DMSO", kind="admin")))
            self.assertTrue(any(h["id"] == r_doc["id"] for h in db.search("enrichment 24.5x", kind="document")))
            self.assertTrue(any(h["id"] == r_gr["id"] for h in db.search("JSPS DC2", kind="grant")))
            self.assertTrue(any(h["id"] == r_gr["id"] for h in db.search("JSPS DC2", kind="shelf")))
            self.assertEqual(len(db.search("ignore_me", kind="shelf")), 0)

            # Promote both standard `slides` and custom `grant` bookshelf items to shared lab bookshelf
            prom_sl = w.promote(r_sl["id"], "chem-lab", direct=True, apply=True)
            self.assertTrue(prom_sl["promoted_id"].startswith("chem-lab/slides:"))
            self.assertTrue(os.path.isfile(prom_sl["target_path"]))
            self.assertTrue(
                any(h["id"] == prom_sl["promoted_id"] for h in db.search("Seminar Overview", space="chem-lab", kind="slides"))
            )
            prom_gr = w.promote(r_gr["id"], "chem-lab", direct=True, apply=True)
            self.assertTrue(prom_gr["promoted_id"].startswith("chem-lab/grant:"))
            self.assertTrue(
                any(h["id"] == prom_gr["promoted_id"] for h in db.search("JSPS DC2", space="chem-lab", kind="grant"))
            )

    def test_tidy_rotates_logs_and_trims_8kb_track(self) -> None:
        atomic_write(
            os.path.join(self.p_proj, "LOG.md"),
            "# solubility-qsar — Log\n\n## 2026-12-25 Today entry\n- Kept in main log\n\n"
            "## 2026-11-10 November entry\n- Should rotate to log/2026-11.md\n",
        )
        big_bullets = "\n".join(
            f"- 2026-11-{10 + (i % 19):02d}: Completed batch evaluation run {i} (" + ("x" * 160) + ")"
            for i in range(60)
        )
        atomic_write(
            os.path.join(self.p_proj, "AGENTS.md"),
            f"# solubility-qsar\n\n## Purpose\n- Solubility QSAR\n\n## State\n{big_bullets}\n\n"
            "## Open work\n1. Next milestone\n\n## Constraints\nS1 Keep splits clean.\n",
        )
        self.assertGreater(os.path.getsize(os.path.join(self.p_proj, "AGENTS.md")), 8192)

        res = check_workspace(self.ws, tidy=True)
        self.assertTrue(res["ok"])
        nov_log = os.path.join(self.p_proj, "log", "2026-11.md")
        self.assertTrue(os.path.isfile(nov_log))
        with open(nov_log, encoding="utf-8") as fh:
            self.assertIn("## 2026-11-10 November entry", fh.read())
        with open(os.path.join(self.p_proj, "LOG.md"), encoding="utf-8") as fh:
            self.assertNotIn("## 2026-11-10 November entry", fh.read())
        self.assertLessEqual(os.path.getsize(os.path.join(self.p_proj, "AGENTS.md")), 8192)

    def test_parallel_multiprocess_locking(self) -> None:
        tasks = [(self.p_cfg, self.cache_dir, i) for i in range(8)]
        with ProcessPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(_parallel_decide_worker, tasks))
        self.assertEqual(len(set(ids)), 8)
        ws_after = load_workspace(self.p_cfg)
        with MemoDB(ws_after) as db:
            db.refresh()
            decs = db.search("", project="solubility-qsar", kind="decision", limit=20)
            self.assertEqual(len(decs), 8)


if __name__ == "__main__":
    unittest.main()
