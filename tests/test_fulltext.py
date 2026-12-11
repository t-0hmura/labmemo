"""Full text: the papers' page text, past sessions, CATALOG.tsv and the inbox check.

The comparisons with the harness's own tools run only when MEMOTREE_HARNESS_BIN names a harness bin/ directory.
"""

import argparse
import csv
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

from research_mem import fulltext, ledger
from research_mem.core import Memory

HARNESS_BIN = os.environ.get("MEMOTREE_HARNESS_BIN", "")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def make_pdf(path, lines):
    """A one-page PDF with lines [(font size, text)], top to bottom (Helvetica, ASCII only)."""
    y, ops = 720, []
    for size, text in lines:
        t = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append("BT /F1 %d Tf 72 %d Td (%s) Tj ET" % (size, y, t))
        y -= size + 14
    stream = "\n".join(ops).encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % x for x in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(out)


def has(module):
    try:
        __import__(module)
        return True
    except ImportError:
        return False


class Shelf(unittest.TestCase):
    """A harness with a shelf of three papers and their page text."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="researchmem_ft_")
        self.work = tempfile.mkdtemp(prefix="researchmem_w_")
        self.shelf = os.path.join(self.home, "bookshelf")
        self.pages = os.path.join(self.home, "state", "bookshelf_text", "pages")
        cat = ["path（生成：shelf_catalog.py）\t第一著者\t年\t題名\tDOI\tarXiv ID\t媒体\tdir 名"]
        papers = [
            ("enz/Smith_2020_nac", "Smith J", "2020", "Near attack conformations in enzymes", "10.1000/nac.1", "",
             ["The near attack conformation (NAC) explains rate enhancement.",
              "We define NAC by a distance below 3.2 Å and an in-line angle. Reagents were not used.",
              "The SN2-type methyl transfer needs the angle."],
             "# Smith 2020 nac\n\n**DOI**: 10.1000/nac.1\n\n## 要約\n近接攻撃配座の定義と速度の向上。\n"),
            ("enz/Lee_2021_salt", "Lee K", "2021", "Sodium chloride in crystals", "", "2101.00001",
             ["NaCl crystals and their lattice.", "Agents of change: an agent-based model of near‐attack states."],
             "# Lee 2021 salt\n\n## 要約\n塩の結晶。\n"),
            ("ml/Kim_2022_mlip", "Kim H", "2022", "Machine-learned potentials", "10.1000/mlip.2", "",
             ["Machine learned interatomic potentials such as UMA.", "near attack is not discussed here"],
             "# Kim 2022 mlip\n\n## 要約\n機械学習ポテンシャル。\n"),
        ]
        for rel, author, year, title, doi, arxiv, pages, abstract in papers:
            name = os.path.basename(rel)
            write(os.path.join(self.shelf, rel, "ABSTRACT.md"), abstract)
            write(os.path.join(self.pages, rel, name + ".pdf.txt"), "".join(p + "\n" for p in pages))
            cat.append("\t".join([rel, author, year, title, doi, arxiv, "pdf", name]))
        write(os.path.join(self.shelf, "CATALOG.tsv"), "\n".join(cat) + "\n")
        n = sum(len(p[6]) for p in papers)
        write(os.path.join(self.home, "state", "bookshelf_text", "manifest.json"),
              json.dumps({"text_pages": n, "avg_page_chars": 60.0, "pdfs": {}}))
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [{"type": "harness", "home": self.home}]}
        self.m = Memory(self.cfg, "test")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def ids(self, query, any_=False, cfg=None):
        m = Memory(cfg, "test") if cfg else self.m
        return [r["id"] for r in fulltext.papers(m, query, any_)["results"]]


class Terms(unittest.TestCase):
    def test_kinds(self):
        ts = fulltext.terms('"near attack" NAC https://doi.org/10.1000/NAC.1 arXiv:2101.00001v2 近接')
        self.assertEqual([t["kind"] for t in ts], ["phrase", "word", "doi", "arxiv", "word"])
        self.assertEqual(ts[2]["text"], "10.1000/nac.1")
        self.assertEqual(ts[3]["text"], "2101.00001")
        self.assertFalse(ts[1]["rx"].startswith("(?i)"))            # a capital makes the term case-sensitive
        self.assertTrue(ts[0]["rx"].startswith("(?i)"))
        self.assertEqual(fulltext.terms("   "), [])


class Papers(Shelf):
    def test_and_and_any(self):
        self.assertEqual(self.ids("angle NAC"), ["shelf:Smith_2020_nac"])
        self.assertEqual(set(self.ids("angle UMA", any_=True)), {"shelf:Smith_2020_nac", "shelf:Kim_2022_mlip"})
        self.assertEqual(self.ids("angle UMA"), [])

    def test_case_and_word_start(self):
        self.assertEqual(self.ids("NAC"), ["shelf:Smith_2020_nac"])          # not NaCl
        self.assertEqual(set(self.ids("nac")), {"shelf:Smith_2020_nac", "shelf:Lee_2021_salt"})
        hits = set(self.ids("agent"))                                           # agents, agent-based; not Reagents
        self.assertEqual(hits, {"shelf:Lee_2021_salt"})
        self.assertNotIn("shelf:Smith_2020_nac", set(self.ids("agents")))

    def test_phrase_and_dashes(self):
        self.assertEqual(set(self.ids('"near attack"')), {"shelf:Smith_2020_nac", "shelf:Lee_2021_salt", "shelf:Kim_2022_mlip"})
        self.assertEqual(self.ids("SN2–type"), ["shelf:Smith_2020_nac"])  # an en dash is a hyphen
        self.assertEqual(self.ids('"machine learned"'), ["shelf:Kim_2022_mlip"])

    def test_identifiers_first(self):
        r = fulltext.papers(self.m, "doi:10.1000/mlip.2", any_=True)["results"]
        self.assertEqual(r[0]["id"], "shelf:Kim_2022_mlip")
        self.assertTrue(r[0]["identifier_match"])
        self.assertEqual(fulltext.papers(self.m, "2101.00001")["results"][0]["arxiv"], "2101.00001")

    def test_japanese_in_abstract(self):
        r = fulltext.papers(self.m, "近接攻撃")["results"]
        self.assertEqual([x["id"] for x in r], ["shelf:Smith_2020_nac"])
        self.assertEqual(r[0]["metadata"][0]["kind"], "abstract")
        self.assertIsNone(r[0]["page"])

    def test_page_and_snippet(self):
        r = fulltext.papers(self.m, "in-line angle")["results"][0]
        self.assertEqual((r["page"], r["doi"]), (2, "10.1000/nac.1"))
        self.assertTrue(r["pdf"].endswith("enz/Smith_2020_nac/Smith_2020_nac.pdf"))
        self.assertIn("in-line angle", r["snippet"])
        self.assertEqual(set(r), {"id", "record", "name", "title", "doi", "arxiv", "pdf", "page", "snippet", "score",
                                  "identifier_match", "matched_terms", "pages", "metadata"})

    def test_hidden_paper(self):
        cfg = dict(self.cfg, exclude_paths=[os.path.join(self.shelf, "enz", "Smith_2020_nac")])
        self.assertEqual(self.ids("angle", cfg=cfg), [])
        self.assertNotIn("shelf:Smith_2020_nac", self.ids('"near attack"', cfg=cfg))

    def test_hidden_by_glob_and_zone(self):
        cfg = dict(self.cfg, exclude_paths=[os.path.join(self.shelf, "enz", "*_nac")])
        self.assertEqual(self.ids("angle", cfg=cfg), [])
        write(os.path.join(self.home, "hooks", "zones.tsv"), os.path.join(self.shelf, "ml") + "\n")
        self.assertEqual(self.ids("UMA"), [])
        self.assertEqual(self.ids("angle"), ["shelf:Smith_2020_nac"])

    def test_flagged_abstract(self):
        write(os.path.join(self.home, "state", "flagged.tsv"),
              "active\t%s\n" % os.path.join(self.shelf, "enz", "Smith_2020_nac", "ABSTRACT.md"))
        self.assertEqual(self.ids("近接攻撃"), [])
        self.assertEqual(self.ids("angle"), ["shelf:Smith_2020_nac"])        # its page text is not flagged

    def test_flagged_page_text(self):
        page = os.path.join(self.pages, "ml", "Kim_2022_mlip", "Kim_2022_mlip.pdf.txt")
        write(os.path.join(self.home, "state", "flagged.tsv"), "active\t%s\n" % page)
        self.assertEqual(self.ids("UMA"), [])
        write(os.path.join(self.home, "state", "flagged.tsv"), "cleared\t%s\n" % page)
        self.assertEqual(self.ids("UMA"), ["shelf:Kim_2022_mlip"])

    def test_without_page_text(self):
        shutil.rmtree(os.path.join(self.home, "state", "bookshelf_text"))
        r = fulltext.papers(self.m, "近接攻撃")
        self.assertEqual([x["id"] for x in r["results"]], ["shelf:Smith_2020_nac"])
        self.assertIn("頁の本文なし", r["note"])
        self.assertEqual(self.ids("UMA"), [])

    def test_bookshelf_source(self):
        cfg = dict(self.cfg, sources=[{"type": "bookshelf", "root": self.shelf,
                                       "pages": os.path.join(self.home, "state", "bookshelf_text")}])
        self.assertEqual(self.ids("UMA", cfg=cfg), ["shelf:Kim_2022_mlip"])

    def test_cli(self):
        p = argparse.ArgumentParser()
        sub = p.add_subparsers(dest="cmd")
        fulltext.register(sub)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(fulltext.run(self.m, p.parse_args(["papers", "angle", "NAC"])), 0)
            self.assertEqual(fulltext.run(self.m, p.parse_args(["papers", "nothinghere"])), 1)
            self.assertEqual(fulltext.run(self.m, p.parse_args(["papers"])), 2)
            self.assertEqual(fulltext.run(self.m, p.parse_args(["shelf", "check"])), 2)
        self.assertIn("Smith_2020_nac", out.getvalue())
        self.assertIn("p.2:", out.getvalue())

    @unittest.skipUnless(HARNESS_BIN and shutil.which("rg"), "set MEMOTREE_HARNESS_BIN (and have ripgrep) to compare")
    def test_same_as_bookshelf_search(self):
        tool = os.path.join(HARNESS_BIN, "bookshelf-search")
        env = dict(os.environ, HI_HARNESS=self.home)
        for q, any_ in [("angle NAC", False), ('"near attack"', False), ("nac agent", True), ("近接攻撃", False),
                        ("10.1000/mlip.2", True)]:
            r = subprocess.run([sys.executable, tool, "--json", "-n", "10"] + (["--any"] if any_ else []) + [q],
                               capture_output=True, text=True, env=env)
            theirs = [h["record"] for h in json.loads(r.stdout)["hits"]] if r.stdout.strip() else []
            ours = [os.path.relpath(h["record"], self.shelf) for h in fulltext.papers(self.m, q, any_)["results"]]
            self.assertEqual(ours, theirs, q)


class Update(Shelf):
    @unittest.skipUnless(has("pypdf"), "pypdf is not installed")
    def test_new_changed_and_gone(self):
        pdf = os.path.join(self.shelf, "new", "Park_2023_x", "Park_2023_x.pdf")
        make_pdf(pdf, [(24, "A study of widgets"), (12, "Widget kinetics on page one")])
        r = fulltext.update_pages(self.m, workers=1)["shelves"][0]
        self.assertEqual((r["pdfs"], r["extracted"]), (1, 1))
        text = read(os.path.join(self.pages, "new", "Park_2023_x", "Park_2023_x.pdf.txt"))
        self.assertIn("Widget kinetics", text)
        self.assertEqual(text.count("\n"), 1)
        self.assertEqual(fulltext.update_pages(self.m, workers=1)["shelves"][0]["extracted"], 0)
        man = json.loads(read(os.path.join(self.home, "state", "bookshelf_text", "manifest.json")))
        self.assertEqual(man["text_pages"], 1)
        write(os.path.join(self.home, "state", "flagged.tsv"), "active\t%s\n" % pdf)
        r = fulltext.update_pages(self.m, workers=1)["shelves"][0]
        self.assertEqual((r["extracted"], r["removed"]), (0, []))           # a hidden PDF: not read, its text kept
        self.assertTrue(os.path.exists(os.path.join(self.pages, "new", "Park_2023_x", "Park_2023_x.pdf.txt")))
        os.remove(os.path.join(self.home, "state", "flagged.tsv"))
        os.remove(pdf)
        r = fulltext.update_pages(self.m, workers=1)["shelves"][0]
        self.assertEqual(r["removed"], ["new/Park_2023_x/Park_2023_x.pdf"])
        self.assertFalse(os.path.exists(os.path.join(self.pages, "new", "Park_2023_x", "Park_2023_x.pdf.txt")))

    def test_without_pypdf(self):
        if has("pypdf"):
            self.skipTest("pypdf is installed")
        with self.assertRaises(fulltext.FulltextError):
            fulltext.update_pages(self.m)


class Catalog(Shelf):
    def test_rows(self):
        write(os.path.join(self.shelf, "enz", "Ono_2019_x", "ABSTRACT.md"),
              "# Ono 2019 x\n\n**Title**: Proton relays in kinases\n**Authors**: Ono, T.; Sato, K.\n**Year**: 2019\n"
              "**DOI**: [10.1000/relay.9](https://doi.org/10.1000/relay.9)\n\n## 要約\n10.9999/not.a.header.doi\n")
        write(os.path.join(self.shelf, "enz", "Ito_2018_y", "Ito_2018_y.bib"),
              "@article{ito, title={Tunnelling {in} enzymes}, author={Ito, A. and Abe, B.}, year={2018}, eprint={1801.01234}}\n")
        write(os.path.join(self.shelf, "enz", "Ito_2018_y", "Ito_2018_y.html"), "<html></html>")
        write(os.path.join(self.shelf, "enz", "Ito_2018_y", "ABSTRACT.md"), "## 要約\n本文だけ。\n")
        path = fulltext.catalog(self.m)
        rows = [l.split("\t") for l in read(path).splitlines()]
        self.assertEqual(rows[0], fulltext.CATALOG_COLS)
        by = {r[0]: r for r in rows[1:]}
        self.assertEqual(by["enz/Ono_2019_x"][1:7], ["Ono, T.", "2019", "Proton relays in kinases", "10.1000/relay.9", "", "none"])
        self.assertEqual(json.loads(by["enz/Ono_2019_x"][8]), {})
        self.assertEqual(by["enz/Ito_2018_y"][1:7], ["Ito, A.", "2018", "Tunnelling in enzymes", "", "1801.01234", "html"])
        self.assertIn("enz/Smith_2020_nac", by)
        self.assertFalse([f for f in os.listdir(self.shelf) if f.startswith(".CATALOG.")])

    @unittest.skipUnless(has("fitz"), "no PyMuPDF to make fixture PDFs")
    def test_catalog_identifiers_and_their_pdfs(self):
        paper = os.path.join(self.shelf, "enz", "Paper_2025")
        write(os.path.join(paper, "ABSTRACT.md"), "# Paper\n\nDOI: 10.1000/paper\n")
        make_pdf(os.path.join(paper, "Paper_2025.pdf"),
                 [(24, "Paper"), (12, "Preprint server: 10.1000/earlier"), (12, "DOI: 10.1000/paper"),
                  (12, "ARTICLES YOU MAY BE INTERESTED IN"),
                  (12, "DOI: 10.1000/related"), (12, "arXiv:2308.09639")])
        make_pdf(os.path.join(paper, "preprint.pdf"), [(24, "Preprint"), (12, "DOI: 10.1000/preprint")])
        make_pdf(os.path.join(paper, "correction.pdf"),
                 [(24, "Correction"), (12, "DOI: 10.1000/correction"), (12, "Corrected DOI: 10.1000/paper")])
        make_pdf(os.path.join(paper, "addendum.pdf"), [(24, "Addendum"), (12, "Original DOI: 10.1000/paper")])
        make_pdf(os.path.join(paper, "ancillary.pdf"),
                 [(24, "Supplementary Materials"), (12, "DOI: 10.1000/supplement")])
        si_only = os.path.join(self.shelf, "enz", "SI_only")
        write(os.path.join(si_only, "ABSTRACT.md"), "# Paywalled paper\n\nDOI: 10.1000/paywalled\n")
        make_pdf(os.path.join(si_only, "publisher_si_001.pdf"), [(24, "Table S1")])
        with open(fulltext.catalog(self.m), encoding="utf-8") as f:
            rows = {row[fulltext.CATALOG_COLS[0]]: row for row in csv.DictReader(f, delimiter="\t")}
        self.assertEqual(rows["enz/Paper_2025"]["DOI"].split(";"),
                         ["10.1000/paper", "10.1000/correction", "10.1000/preprint"])
        self.assertEqual(rows["enz/Paper_2025"]["arXiv ID"], "")
        self.assertEqual(json.loads(rows["enz/Paper_2025"]["PDF DOIs"]),
                         {"Paper_2025.pdf": "10.1000/paper", "correction.pdf": "10.1000/correction",
                          "preprint.pdf": "10.1000/preprint", "addendum.pdf": None, "ancillary.pdf": None})
        self.assertEqual(rows["enz/SI_only"]["DOI"], "10.1000/paywalled")
        self.assertEqual(rows["enz/SI_only"]["媒体"], "si")
        self.assertEqual(json.loads(rows["enz/SI_only"]["PDF DOIs"]), {"publisher_si_001.pdf": None})

    @unittest.skipUnless(has("fitz"), "no PyMuPDF to make fixture PDFs")
    def test_pdf_doi_version_and_nonidentifiers(self):
        cases = {
            "ChemRxiv": ("10.26434/chemrxiv-2025-abcd1", ["10.26434/chemrxiv-2025-abcd1/v2"]),
            "PNAS": ("10.1073/pnas.123456", ["10.1073/pnas.123456/-/DCSupplemental", "10.1073/pnas.123456"]),
            "ACM": ("10.1145/1234567.1234568", ["10.1145/nnnnnnn.nnnnnnn"]),
            "AnnualReviews": ("10.1146/annurev-biochem-061516-044432", ["10.1146/annurev-biochem-", "061516-044432"]),
        }
        for name, (doi, printed_dois) in cases.items():
            record = os.path.join(self.shelf, "enz", name)
            write(os.path.join(record, "ABSTRACT.md"), f"# {name}\n\nDOI: {doi}\n")
            make_pdf(os.path.join(record, f"{name}.pdf"), [(24, name)] + [(12, d) for d in printed_dois])
        with open(fulltext.catalog(self.m), encoding="utf-8") as f:
            rows = {row[fulltext.CATALOG_COLS[0]]: row for row in csv.DictReader(f, delimiter="\t")}
        for name, (doi, _) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(rows[f"enz/{name}"]["DOI"], doi)
                self.assertEqual(json.loads(rows[f"enz/{name}"]["PDF DOIs"]), {f"{name}.pdf": doi})

    def test_hidden_abstract_not_read(self):
        secret = os.path.join(self.shelf, "enz", "Ono_2019_x", "ABSTRACT.md")
        write(secret, "# Secret title\n\n**DOI**: 10.1000/secret.1\n")
        write(os.path.join(self.home, "state", "flagged.tsv"), "active\t%s\n" % secret)
        text = read(fulltext.catalog(self.m))
        self.assertNotIn("secret", text.lower())
        self.assertIn("enz/Ono_2019_x", text)

    @unittest.skipUnless(HARNESS_BIN and has("fitz"), "set MEMOTREE_HARNESS_BIN (and have PyMuPDF) to compare")
    def test_same_as_shelf_catalog(self):
        make_pdf(os.path.join(self.shelf, "enz", "Smith_2020_nac", "Smith_2020_nac.pdf"),
                 [(24, "Near attack conformations"), (12, "John Smith and Mary Jones"), (10, "doi: 10.1000/nac.1")])
        ours = read(fulltext.catalog(self.m))
        subprocess.run([sys.executable, os.path.join(HARNESS_BIN, "shelf_catalog.py"), self.shelf], check=True)
        self.assertEqual(ours, read(os.path.join(self.shelf, "CATALOG.tsv")))


class Inbox(Shelf):
    def test_same_bytes_count_as_held(self):
        make_pdf(os.path.join(self.shelf, "enz", "Smith_2020_nac", "Smith_2020_nac.pdf"), [(12, "held paper")])
        inbox = os.path.join(self.work, "inbox")
        os.makedirs(inbox)
        shutil.copy(os.path.join(self.shelf, "enz", "Smith_2020_nac", "Smith_2020_nac.pdf"), os.path.join(inbox, "a.pdf"))
        make_pdf(os.path.join(inbox, "b.pdf"), [(12, "something else entirely")])
        lines = fulltext.inbox_check(self.m, inbox)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith(os.path.join(inbox, "b.pdf")))

    @unittest.skipUnless(has("fitz") or has("pypdf"), "no PDF library")
    def test_doi_and_title(self):
        inbox = os.path.join(self.work, "inbox")
        make_pdf(os.path.join(inbox, "c.pdf"), [(24, "Unrelated title of a new paper"), (10, "doi:10.1000/nac.1")])
        make_pdf(os.path.join(inbox, "d.pdf"), [(24, "Another unrelated paper"), (10, "doi:10.1000/new.77")])
        lines = fulltext.inbox_check(self.m, inbox)
        self.assertEqual([os.path.basename(l.split("（")[0]) for l in lines], ["d.pdf"])
        self.assertIn("10.1000/new.77", lines[0])

    @unittest.skipUnless(HARNESS_BIN and has("fitz"), "set MEMOTREE_HARNESS_BIN (and have PyMuPDF) to compare")
    def test_same_as_bookshelf_check(self):
        inbox = os.path.join(self.work, "inbox")
        make_pdf(os.path.join(inbox, "c.pdf"), [(24, "Near attack conformations in enzymes"), (10, "x")])
        make_pdf(os.path.join(inbox, "d.pdf"), [(24, "Another unrelated paper"), (10, "doi:10.1000/new.77")])
        r = subprocess.run([sys.executable, os.path.join(HARNESS_BIN, "bookshelf_check.py"), inbox, self.shelf],
                           capture_output=True, text=True, check=True)
        self.assertEqual(fulltext.inbox_check(self.m, inbox), r.stdout.splitlines())


class Sessions(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="researchmem_s_")
        self.claude = os.path.join(self.work, "claude")
        self.codex = os.path.join(self.work, "codex")
        self.proj = os.path.join(self.work, "proj")
        self.secret = os.path.join(self.work, "secret")
        os.makedirs(self.proj)
        os.makedirs(self.secret)
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [], "sessions": {"claude": [self.claude], "codex": [self.codex]}}
        self.m = Memory(self.cfg, "test")

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def log(self, path, records, age=0):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
        t = time.time() - age
        os.utime(path, (t, t))

    def user(self, text, cwd=None, **extra):
        return dict({"type": "user", "cwd": cwd or self.proj, "message": {"role": "user", "content": text}}, **extra)

    def claude_logs(self):
        d = os.path.join(self.claude, "projects", "-proj")
        self.log(os.path.join(d, "aaaa.jsonl"), [
            self.user("<command-name>/clear</command-name>"),
            self.user("最初の依頼：角度拘束を入れて"),
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "UMA だけを話す"}]}},
            self.user([{"type": "tool_result", "content": "ignored"}],
                      toolUseResult={"questions": [], "answers": {"q": "推奨の案"}, "annotations": {"q": {"notes": "UMA でよい"}}}),
        ], age=100)
        self.log(os.path.join(d, "bbbb.jsonl"), [
            self.user("This session is being continued from a previous conversation"),
            self.user("要約", isCompactSummary=True),
            {"type": "attachment", "cwd": self.proj,
             "attachment": {"type": "queued_command", "prompt": "途中で打った mdflow の件", "origin": {"kind": "human"}}},
        ], age=50)
        self.log(os.path.join(d, "cccc.jsonl"), [self.user("秘密の作業", cwd=self.secret)], age=10)
        self.log(os.path.join(self.work, "copy", "projects", "-x", "aaaa.jsonl"), [self.user("写し")], age=0)

    def test_claude_list_and_query(self):
        self.claude_logs()
        rows = fulltext.sessions(self.m)
        self.assertEqual([os.path.basename(r["path"]) for r in rows], ["cccc.jsonl", "bbbb.jsonl", "aaaa.jsonl"])
        self.assertEqual(rows[2]["first_prompt"], "最初の依頼：角度拘束を入れて")
        self.assertEqual(rows[1]["first_prompt"], "途中で打った mdflow の件")
        self.assertEqual(rows[2]["resume"], "cd %s && claude --resume aaaa" % self.proj)
        hit = fulltext.sessions(self.m, "uma")                       # the answer's note, not the assistant's text
        self.assertEqual([os.path.basename(r["path"]) for r in hit], ["aaaa.jsonl"])
        self.assertIn("UMA でよい", hit[0]["matches"][0])
        self.assertEqual(fulltext.sessions(self.m, "要約"), [])         # a compaction summary is not the user's
        self.assertEqual(len(fulltext.sessions(self.m, limit=1)), 1)

    def test_hidden_cwd(self):
        self.claude_logs()
        m = Memory(dict(self.cfg, exclude_paths=[self.secret]), "test")
        self.assertNotIn("cccc.jsonl", [os.path.basename(r["path"]) for r in fulltext.sessions(m)])

    def test_cache_follows_the_log(self):
        self.claude_logs()
        self.assertEqual(fulltext.sessions(self.m, "追記した語"), [])
        cache_dir = os.path.join(self.work, "state", "sessions", "claude")
        self.assertEqual(len(os.listdir(cache_dir)), 3)
        p = os.path.join(self.claude, "projects", "-proj", "aaaa.jsonl")
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(self.user("追記した語"), ensure_ascii=False) + "\n")
        self.assertEqual([os.path.basename(r["path"]) for r in fulltext.sessions(self.m, "追記した語")], ["aaaa.jsonl"])

    def test_session_cache_redaction_and_policy_changes(self):
        token = "sk-" + "Synthetic0" * 3
        prompt = "普通の文 demo:private-value " + token
        path = os.path.join(self.claude, "projects", "-proj", "redact.jsonl")
        self.log(path, [self.user(prompt)])
        cache = fulltext._session_cache_path(self.m, path, False)
        off = Memory(dict(self.cfg, ledger={"redact": False}), "test")
        self.assertEqual(fulltext.sessions(off)[0]["first_prompt"], prompt)
        self.assertEqual(json.loads(read(cache))["texts"], [prompt])
        custom = Memory(dict(self.cfg, ledger={"redact_patterns": [r"demo:(?P<secret>[\w-]+)"]}), "test")
        expected = "普通の文 demo:[REDACTED] [REDACTED]"
        self.assertEqual(fulltext.sessions(custom)[0]["first_prompt"], expected)
        cached = json.loads(read(cache))
        self.assertEqual(cached["texts"], [expected])
        self.assertNotIn(token.encode().hex(), cached["tail"])
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(self.user("Follow-up " + token)) + "\n")
        self.assertEqual(fulltext.sessions(custom, "Follow-up")[0]["matches"], ["Follow-up [REDACTED]"])
        self.assertEqual(json.loads(read(cache))["texts"], [expected, "Follow-up [REDACTED]"])
        self.assertEqual(fulltext.sessions(self.m)[0]["first_prompt"], "普通の文 demo:private-value [REDACTED]")

    def test_archive_expired_preserves_files_and_skips_fresh_and_archived(self):
        path = os.path.join(self.claude, "projects", "-proj", "archived.jsonl")
        self.log(path, [self.user("past session")])
        fulltext.sessions(self.m)
        cache = fulltext._session_cache_path(self.m, path, False)
        cached = read(cache)
        active = os.path.join(self.m.state_dir, "hook", "expired.ledger.jsonl")
        fresh = os.path.join(self.m.state_dir, "hook", "fresh.ledger.jsonl")
        write(active, "past statement\n")
        write(fresh, "fresh statement\n")
        stamp = time.time() - 91 * 86400
        for original in (active, cache):
            os.utime(original, (stamp, stamp))
        mtimes = {original: os.stat(original).st_mtime_ns for original in (active, cache)}
        self.assertEqual(ledger.archive_expired(self.m), 0)
        off = Memory(dict(self.cfg, ledger={"keep_days": 0}), "test")
        self.assertEqual(ledger.archive_expired(off), 0)
        enabled = Memory(dict(self.cfg, ledger={"keep_days": 90}), "test")
        self.assertEqual(ledger.archive_expired(enabled), 2)
        archive = os.path.join(self.m.state_dir, "archive")
        for before, expected in ((active, "past statement\n"), (cache, cached)):
            after = os.path.join(archive, os.path.relpath(before, self.m.state_dir))
            self.assertFalse(os.path.exists(before))
            self.assertEqual(read(after), expected)
            self.assertEqual(os.stat(after).st_mtime_ns, mtimes[before])
        for root, _, _ in os.walk(archive):
            self.assertEqual(stat.S_IMODE(os.stat(root).st_mode), 0o700)
        self.assertEqual(read(fresh), "fresh statement\n")
        self.assertEqual(ledger.archive_expired(enabled), 0)
        write(active, "different contents\n")
        os.utime(active, (stamp, stamp))
        self.assertEqual(ledger.archive_expired(enabled), 0)
        self.assertEqual(read(active), "different contents\n")
        self.assertEqual(read(os.path.join(archive, "hook", os.path.basename(active))), "past statement\n")

    def test_archive_failed_publish_keeps_source_and_cleans_staging_file(self):
        path = os.path.join(self.m.state_dir, "hook", "expired.ledger.jsonl")
        write(path, "the original bytes")
        stamp = time.time() - 2 * 86400
        os.utime(path, (stamp, stamp))
        enabled = Memory(dict(self.cfg, ledger={"keep_days": 1}), "test")
        with mock.patch.object(ledger.os, "replace", side_effect=PermissionError("fixture failure")):
            with self.assertRaises(PermissionError):
                ledger.archive_expired(enabled)
        self.assertEqual(read(path), "the original bytes")
        self.assertEqual(os.listdir(os.path.join(self.m.state_dir, "archive", "hook")), [])

    def test_grown_and_rewritten_logs(self):
        p = os.path.join(self.claude, "projects", "-proj", "dddd.jsonl")
        self.log(p, [self.user("一行目")])
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(self.user("書きかけ"), ensure_ascii=False))          # no newline yet
        self.assertEqual(fulltext.sessions(self.m, "書きかけ"), [])
        with open(p, "a", encoding="utf-8") as f:
            f.write("\n" + json.dumps(self.user("二行目"), ensure_ascii=False) + "\n")
        self.assertEqual(len(fulltext.sessions(self.m, "書きかけ")), 1)           # read from where it stopped
        self.assertEqual(len(fulltext.sessions(self.m, "一行目")), 1)
        self.log(p, [self.user("書き直した行の方が長い内容")])                     # rewritten: read again
        self.assertEqual(fulltext.sessions(self.m, "一行目"), [])
        self.assertEqual(len(fulltext.sessions(self.m, "書き直した")), 1)

    def test_codex(self):
        reply = fulltext.REPLY + json.dumps([{"answer": "選んだ案"}]) + "</send_user_message_question_reply>"
        self.log(os.path.join(self.codex, "sessions", "2026", "11", "27", "rollout-x-1111.jsonl"), [
            {"type": "session_meta", "payload": {"cwd": self.proj}},
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": "# AGENTS.md instructions for x"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": "Codex への依頼"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": reply}]}},
            {"type": "response_item", "payload": {"type": "function_call_output",
                                                  "output": json.dumps({"answers": {"q1": {"answers": ["案 B", "user_note: 理由つき"]}}})}},
        ])
        rows = fulltext.sessions(self.m, codex=True)
        self.assertEqual(rows[0]["first_prompt"], "Codex への依頼")
        self.assertEqual(rows[0]["resume"], "codex resume rollout-x-1111")
        self.assertEqual(len(fulltext.sessions(self.m, "選んだ案", codex=True)), 1)
        self.assertEqual(len(fulltext.sessions(self.m, "理由つき", codex=True)), 1)

    @unittest.skipUnless(HARNESS_BIN, "set MEMOTREE_HARNESS_BIN to a harness's bin/ to compare")
    def test_same_as_sessions(self):
        home = os.path.join(self.work, "home")
        self.claude = os.path.join(home, ".claude")
        self.claude_logs()
        m = Memory(dict(self.cfg, sessions={"claude": [self.claude]}), "test")
        for q in (None, "uma", "mdflow"):
            r = subprocess.run([sys.executable, os.path.join(HARNESS_BIN, "sessions")] + (["-q", q] if q else []),
                               capture_output=True, text=True, env=dict(os.environ, HOME=home), check=True)
            theirs = [l.strip() for l in r.stdout.splitlines() if l.startswith("  /")]
            self.assertEqual([x["path"] for x in fulltext.sessions(m, q)], theirs, q)


if __name__ == "__main__":
    unittest.main()
