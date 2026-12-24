"""Tests for bookshelf text extraction from a real one-page PDF, with and without the optional ``pypdf``."""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from unittest import mock

from isolation import IsolatedTestCase
from labmemo.config import load_workspace
from labmemo.db import MemoDB
from labmemo.setup import init_workspace
from labmemo.shelf import extract_document_text
from labmemo.writer import Writer

PAGE_TEXT = "Bemis-Murcko scaffold split on aqueous solubility"


def _one_page_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (num, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


class PdfExtractionTests(IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.pdf = os.path.join(self.base, "delaney2004.pdf")
        with open(self.pdf, "wb") as fh:
            fh.write(_one_page_pdf(PAGE_TEXT))
        cfg = os.path.join(self.base, "personal", "config.json")
        init_workspace(config_path=cfg, user="alice")
        self.ws = load_workspace(cfg)

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "pypdf is not installed")
    def test_page_text_is_extracted_and_searchable(self) -> None:
        self.assertEqual(extract_document_text(self.pdf), f"[Page 1] {PAGE_TEXT}")
        with MemoDB(self.ws) as db:
            res = Writer(self.ws, db).record_shelf(self.pdf, doc_type="paper", title="ESOL")
            with open(res["extracted_text"], encoding="utf-8") as fh:
                self.assertIn(PAGE_TEXT, fh.read())
            self.assertIn(res["id"], [h["id"] for h in db.search("aqueous solubility", kind="paper")])

    def test_missing_backend_still_registers_the_summary(self) -> None:
        with mock.patch.dict(sys.modules, {"pypdf": None}):
            self.assertEqual(extract_document_text(self.pdf), "")
            with MemoDB(self.ws) as db:
                res = Writer(self.ws, db).record_shelf(self.pdf, doc_type="paper", title="ESOL", summary="Delaney set")
                self.assertIn(res["id"], [h["id"] for h in db.search("Delaney set", kind="paper")])


if __name__ == "__main__":
    unittest.main()
