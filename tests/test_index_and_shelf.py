"""Unit tests for SQLite FTS5 indexing (including log.md safety net), graphs, and bookshelf extraction."""

from __future__ import annotations

import zipfile
from pathlib import Path

from labmemo.config import BundleConfig, load_config, save_config
from labmemo.index import MemoIndex
from labmemo.okf import append_log, init_bundle, init_project, verify_concept, write_concept
from labmemo.shelf import add_shelf_item
from tests.isolation import IsolatedTestCase


def _make_sample_pptx(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Bemis-Murcko scaffold split</a:t></a:r></a:p>"
            "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
        )
        zf.writestr(
            "ppt/notesSlides/notesSlide1.xml",
            '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Speaker note: RMSE 0.61 logS</a:t></a:r></a:p>"
            "</p:txBody></p:sp></p:spTree></p:cSld></p:notes>",
        )


def _make_sample_docx(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Electrostatic embedding with omega-B97M-V/def2-SVP</w:t></w:r></w:p></w:body></w:document>",
        )


def _make_sample_xlsx(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "xl/sharedStrings.xml",
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>Barrier</t></si><si><t>Claisen</t></si></sst>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row><c t="s"><v>0</v></c><c t="s"><v>1</v></c><c><v>15.2</v></c></row></sheetData></worksheet>',
        )


class TestIndexAndShelf(IsolatedTestCase):
    def test_bilingual_fts_and_log_safety_net(self) -> None:
        root = init_bundle(Path(self.base) / "mem", language="ja")
        init_project(root, "catalyst-study", language="ja")
        write_concept(
            root,
            concept_type="Decision",
            title="QM/MM 静電埋め込み",
            description="gpu4pyscf の QM/MM は静電埋め込みを既定にする",
            body="# 決定\n\nωB97M-V/def2-SVP で静電埋め込み Ewald 和を使う。",
            project="catalyst-study",
            topic="qmmm",
        )
        # Single-shot note written ONLY to log.md must still be found by search (zero-loss safety net)
        append_log(root / "projects" / "catalyst-study" / "log.md", root, "Note", "glibc 2.28 で qm-cuda12 へ切り替えた")

        cfg = load_config()
        cfg.bundles = [BundleConfig(name="mem", path=root)]
        save_config(cfg)

        with MemoIndex(cfg) as idx:
            idx.sync()
            hits_ja = idx.search("静電埋め込み")
            self.assertTrue(any("QM/MM" in h["title"] for h in hits_ja))
            hits_chem = idx.search("def2-SVP")
            self.assertEqual(len(hits_chem), 1)
            hits_log = idx.search("qm-cuda12")
            self.assertTrue(any(h["match_source"] == "log" and "glibc 2.28" in h["snippet"] for h in hits_log))

    def test_shelf_office_html_custom_type_and_verify(self) -> None:
        root = init_bundle(Path(self.base) / "mem")
        pptx = Path(self.base) / "seminar.pptx"
        docx = Path(self.base) / "grant.docx"
        xlsx = Path(self.base) / "barriers.xlsx"
        html = Path(self.base) / "report.html"
        _make_sample_pptx(pptx)
        _make_sample_docx(docx)
        _make_sample_xlsx(xlsx)
        html.write_text("<html><head><style>.x{}</style></head><body><p>CO<sub>2</sub> capture yield 94%</p></body></html>", encoding="utf-8")

        r_pptx = add_shelf_item(root, topic="qsar", shelf_type="slides", file_path=pptx, title="QSAR Talk", summary="Scaffold talk")
        r_docx = add_shelf_item(root, topic="funding", shelf_type="grant", file_path=docx, title="Grant Draft", external_only=True)
        r_xlsx = add_shelf_item(root, topic="enzyme", shelf_type="document", file_path=xlsx, title="Barrier Table")
        r_html = add_shelf_item(root, topic="catalysis", shelf_type="document", file_path=html, title="CO2 Report")

        self.assertFalse(r_pptx["verified"])
        self.assertIsNone(r_docx["copied_path"])
        self.assertTrue(Path(r_pptx["pages_path"]).is_file())
        self.assertIn("RMSE 0.61", Path(r_pptx["pages_path"]).read_text(encoding="utf-8"))
        self.assertIn("CO2 capture yield", Path(r_html["pages_path"]).read_text(encoding="utf-8"))
        self.assertIn("15.2", Path(r_xlsx["pages_path"]).read_text(encoding="utf-8"))

        cfg = load_config()
        cfg.bundles = [BundleConfig(name="mem", path=root)]
        with MemoIndex(cfg) as idx:
            idx.sync()
            # Full-text search hits extracted slide notes and custom category `grant`
            h1 = idx.search("RMSE 0.61", shelf_only=True)
            self.assertEqual(len(h1), 1)
            self.assertEqual(h1[0]["page"], 1)
            self.assertEqual(h1[0]["trust_tier"], "unverified")

            h2 = idx.search("omega-B97M-V", shelf_only=True, types=["grant"])
            self.assertEqual(len(h2), 1)

        verify_concept(root, r_pptx["concept_path"], "alice")
        with MemoIndex(cfg) as idx:
            idx.sync()
            doc = idx.get_concept(r_pptx["concept_path"])
            self.assertEqual(doc["trust_tier"], "human-reviewed")

    def test_broken_premise_detection_and_path_rules(self) -> None:
        root = init_bundle(Path(self.base) / "mem")
        d_base = write_concept(root, concept_type="Decision", title="Base method", body="Old base.", project="p1", topic="m")
        d_dep = write_concept(
            root,
            concept_type="Decision",
            title="Downstream choice",
            body="Depends on base.",
            project="p1",
            topic="m",
            depends=["/" + d_base.relative_to(root).as_posix()],
        )
        write_concept(
            root,
            concept_type="Decision",
            title="New base method",
            body="Replaced base.",
            project="p1",
            topic="m",
            supersedes=str(d_base.relative_to(root)),
        )
        write_concept(
            root,
            concept_type="Incident",
            title="CUDA clash",
            body="# What Happened\n\nClash.",
            project="p1",
            on_paths=["environment*.yml"],
            rule="Use conda CUDA runtime and verify import torch.",
            error_substr="GLIBCXX_3.4.30",
        )
        cfg = load_config()
        cfg.bundles = [BundleConfig(name="mem", path=root)]
        with MemoIndex(cfg) as idx:
            idx.sync()
            broken = idx.broken_premises()
            self.assertEqual(len(broken), 1)
            self.assertEqual(broken[0]["dependent_uid"], f"mem:{d_dep.relative_to(root).as_posix()[:-3]}")

            by_path = idx.rules_for_path("/work/proj/environment-cuda.yml")
            self.assertEqual(len(by_path), 1)
            by_err = idx.rules_for_path("", error_text="ImportError: version `GLIBCXX_3.4.30' not found")
            self.assertEqual(len(by_err), 1)

            # Targeted incident sync updates/removes incidents without purging decisions
            inc_file = next(p for p in (root / "projects" / "p1" / "incidents").glob("*.md") if p.name != "index.md")
            inc_file.unlink()
            res = idx.sync_incidents(projects={"p1"})
            self.assertEqual(res["removed"], 1)
            self.assertEqual(idx.rules_for_path("/work/proj/environment-cuda.yml"), [])
            self.assertEqual(len(idx.broken_premises()), 1)

    def test_shelf_pdf_with_and_without_pypdf(self) -> None:
        from unittest import mock
        from labmemo.shelf import NO_PYPDF, extract_document_text

        root = init_bundle(Path(self.base) / "mem")
        pdf_path = Path(self.base) / "minimal.pdf"
        # Build a valid 1-page PDF with exact xref byte offsets
        objs = [
            b"1 0 obj\n<</Type/Catalog/Pages 2 0 R>>\nendobj\n",
            b"2 0 obj\n<</Type/Pages/Count 1/Kids[3 0 R]>>\nendobj\n",
            b"3 0 obj\n<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>\nendobj\n",
            b"4 0 obj\n<</Length 44>>\nstream\nBT /F1 12 Tf 10 100 Td (CommittorTest42) Tj ET\nendstream\nendobj\n",
            b"5 0 obj\n<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>\nendobj\n",
        ]
        buf = bytearray(b"%PDF-1.4\n")
        offs = []
        for o in objs:
            offs.append(len(buf))
            buf.extend(o)
        xref_pos = len(buf)
        buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
        for off in offs:
            buf.extend(f"{off:010d} 00000 n \n".encode())
        buf.extend(f"trailer\n<</Size {len(objs) + 1}/Root 1 0 R>>\nstartxref\n{xref_pos}\n%%EOF\n".encode())
        pdf_path.write_bytes(bytes(buf))

        # Graceful fallback when pypdf is absent
        warns: list[str] = []
        with mock.patch("labmemo.shelf._extract_pdf", side_effect=ImportError("no pypdf")):
            txt = extract_document_text(pdf_path, warns)
        self.assertEqual(txt, "")
        self.assertTrue(any(NO_PYPDF in w for w in warns))

        # Real pypdf extraction when installed
        try:
            import pypdf  # noqa: F401
        except ImportError:
            return
        res = add_shelf_item(root, topic="committor", shelf_type="paper", file_path=pdf_path, title="Minimal PDF")
        self.assertIsNotNone(res["pages_path"])
        self.assertIn("CommittorTest42", Path(res["pages_path"]).read_text(encoding="utf-8"))

