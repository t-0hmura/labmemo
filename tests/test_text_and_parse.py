"""Unit & fuzz tests for text tokenization, secret detection, and bilingual Markdown/TSV parsing."""

from __future__ import annotations

import os
import random
import string
import tempfile
import unittest

from isolation import IsolatedTestCase
from labmemo.config import ProjectSpec
from labmemo.parse import (
    extract_text_edges,
    parse_catalog_tsv,
    parse_decisions_file,
    parse_keywords_tsv,
    parse_knowledge_markdown,
    parse_log_file,
    parse_paper_abstract,
    parse_scenes_tsv,
    parse_track_file,
)
from labmemo.text import detect_secret, fts_query, fts_tokens, snippet, units


class TextAndSecretTests(IsolatedTestCase):
    def test_bilingual_scientific_units(self) -> None:
        toks = units("Evaluate D-MPNN on mol-prep:D3 (10.1021/jm9602928) 骨格分割と塩除去は遅い")
        self.assertIn("d_mpnn", toks)
        self.assertIn("mol", toks)
        self.assertIn("prep", toks)
        self.assertIn("d3", toks)
        self.assertIn("jm9602928", toks)
        # 2-character Kanji technical compounds MUST appear as tokens
        self.assertIn("骨格", toks)
        self.assertIn("分割", toks)
        self.assertIn("除去", toks)
        self.assertIn("塩", toks)
        self.assertIn("遅い", toks)
        q = fts_query("骨格分割 D-MPNN")
        self.assertIn('"骨格"', q)
        self.assertIn('"d_mpnn"', q)
        self.assertTrue(fts_tokens("溶媒効果"))

    def test_secret_detection_and_placeholders(self) -> None:
        self.assertIsNotNone(detect_secret("Use key sk-proj-abcdefghijklmnopqrstuvwxyz123456"))
        self.assertIsNotNone(detect_secret("token hf_abcdefghijklmnopqrstuvwxyz1234"))
        self.assertIsNotNone(detect_secret("ghp_abcdefghijklmnopqrstuvwxyz123456"))
        self.assertIsNotNone(detect_secret("AKIAIOSFODNN7EXAMPLE"))
        self.assertIsNotNone(detect_secret("API_KEY=supersecretvalue987654"))
        # Placeholders in docs/examples must NOT be flagged
        self.assertIsNone(detect_secret("API_KEY=<your-key-here>"))
        self.assertIsNone(detect_secret("AUTH_TOKEN=${AUTH_TOKEN}"))
        self.assertIsNone(detect_secret("Standard Bemis-Murcko scaffold split (RMSE 0.61 logS)"))

    def test_snippet_centering(self) -> None:
        long_txt = ("alpha " * 40) + "Bemis-Murcko scaffold leak check " + ("omega " * 40)
        sn = snippet(long_txt, "Bemis-Murcko", max_chars=80)
        self.assertIn("Bemis-Murcko", sn)
        self.assertLessEqual(len(sn), 85)


class ParserTests(IsolatedTestCase):
    def test_scientific_false_positive_edge_filtering(self) -> None:
        text = (
            "Optimize with B3LYP-D3(BJ) and DFT-D3 dispersion on vitamin D3; "
            "D3在籍の学生も参照。Actual citations: D12, chem-lab/mol-prep:D2, "
            "DOI 10.1021/jm9602928, and arXiv:2206.07697."
        )
        edges = extract_text_edges("solubility-qsar:D15", text, "personal", "solubility-qsar")
        targets = {(e.rel, e.dst_id) for e in edges}
        self.assertIn(("mentions", "solubility-qsar:D12"), targets)
        self.assertIn(("mentions", "chem-lab/mol-prep:D2"), targets)
        self.assertIn(("cites_doi", "10.1021/jm9602928"), targets)
        self.assertIn(("cites_doi", "arxiv:2206.07697"), targets)
        # Must NOT misread DFT-D3 / D3(BJ) / vitamin D3 / D3在籍 as decision solubility-qsar:D3
        self.assertNotIn(("mentions", "solubility-qsar:D3"), targets)

    def test_v02_indented_and_v01_legacy_decisions(self) -> None:
        sample = """# solubility-qsar — Decisions

## Protocol
D1 2026-12-20 · Initial random split · "try random split"
D2 2026-12-22 · D1 を置き換え：【骨格分割】Bemis-Murcko 骨格分割を使う（前提：chem-lab/mol-prep:D1）（根拠：Table 1; 再検討条件：単一骨格のみ） · 「骨格分割にして」
D-20261225-alice-9f1a 2026-12-25 · [pH 7.4 desalting] Use ωB97M-D3(BJ)/def2-TZVPD single points · "Use D3(BJ)"
  - replaces: D2
  - depends: chem-lab/mol-prep:D2
  - evidence: Table 2 (RMSE 0.48 vs 0.61 logS; 10.1021/jm9602928; parentheses (a)(b) allowed!)
  - reopen_when: evaluating charged macrocycles (MW > 1000; zwitterions)
  - by: alice

## Rejected
× 2026-12-25 · Random 80/20 split · Shared scaffolds leak analogs
  - reopen_when: single series interpolation
"""
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "DECISIONS.md")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(sample)
            pf = parse_decisions_file("personal", "solubility-qsar", p)
            by_id = {r.id: r for r in pf.records}
            self.assertIn("solubility-qsar:D1", by_id)
            self.assertIn("solubility-qsar:D2", by_id)
            git_rec = by_id["solubility-qsar:D-20261225-alice-9f1a"]
            self.assertEqual(git_rec.title, "pH 7.4 desalting")
            self.assertEqual(git_rec.author, "alice")
            self.assertIn("(a)(b) allowed!", git_rec.evidence)
            self.assertIn("MW > 1000; zwitterions", git_rec.reopen_when)

            edge_set = {(e.src_id, e.rel, e.dst_id) for e in pf.edges}
            self.assertIn(("solubility-qsar:D2", "replaces", "solubility-qsar:D1"), edge_set)
            self.assertIn(
                ("solubility-qsar:D-20261225-alice-9f1a", "replaces", "solubility-qsar:D2"),
                edge_set,
            )
            self.assertIn(
                ("solubility-qsar:D-20261225-alice-9f1a", "depends", "chem-lab/mol-prep:D2"),
                edge_set,
            )
            rejs = [r for r in pf.records if r.kind == "rejection"]
            self.assertEqual(len(rejs), 1)
            self.assertEqual(rejs[0].reopen_when, "single series interpolation")

    def test_track_log_bookshelf_keywords_scenes_parsers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proot = os.path.join(td, "mol-prep")
            os.makedirs(os.path.join(proot, "scripts"))
            with open(os.path.join(proot, "AGENTS.md"), "w", encoding="utf-8") as fh:
                fh.write(
                    "# mol-prep\n\n## 目的と結論\n- 標準化パイプライン\n\n"
                    "## 現状\n- 2026-12-25: 塩除去完了\n\n## 今後の作業\n1. 互変異性体の正規化\n\n"
                    "## 本 project 固有の制約\nS1 テストセットでスケーラを学習しない\n"
                )
            with open(os.path.join(proot, "LOG.md"), "w", encoding="utf-8") as fh:
                fh.write(
                    "# mol-prep LOG\n\n## 2026-12-25 incident：スケーラ上書き\n"
                    "- 問題：--fit を誤用\n- 指示：テスト時は --scaler を渡す\n- 対象：scripts/featurize.py\n"
                )
            pspec = ProjectSpec("mol-prep", "chem-lab", proot, aliases=("desalt",))
            pf_tr = parse_track_file("chem-lab", pspec, os.path.join(proot, "AGENTS.md"))
            kinds = {r.kind for r in pf_tr.records}
            self.assertEqual(kinds, {"constraint", "todo", "status"})

            pf_lg = parse_log_file("chem-lab", pspec, os.path.join(proot, "LOG.md"), td)
            self.assertEqual(len(pf_lg.rules), 1)
            self.assertEqual(pf_lg.rules[0].rel_path, "scripts/featurize.py")

            # Paper + catalog + keywords + scenes + knowledge
            pdir = os.path.join(td, "papers", "bemis1996")
            os.makedirs(pdir)
            with open(os.path.join(pdir, "ABSTRACT.md"), "w", encoding="utf-8") as fh:
                fh.write("# Molecular Frameworks\nDOI: 10.1021/jm9602928\n")
            pf_pp = parse_paper_abstract("chem-lab", os.path.join(pdir, "ABSTRACT.md"), os.path.join(td, "papers"))
            self.assertEqual(pf_pp.records[0].id, "chem-lab/paper:bemis1996")

            cat_p = os.path.join(td, "papers", "CATALOG.tsv")
            with open(cat_p, "w", encoding="utf-8") as fh:
                fh.write("id\ttitle\tdoi\tpath\nother2020\tOther Paper\t10.1000/xyz1\tother/paper.pdf\n")
            pf_cat = parse_catalog_tsv("chem-lab", cat_p)
            self.assertEqual(len(pf_cat.records), 1)

            kw_p = os.path.join(td, "keywords.tsv")
            with open(kw_p, "w", encoding="utf-8") as fh:
                fh.write("mol-prep:D1\ttautomer, desalting\n")
            pf_kw = parse_keywords_tsv("chem-lab", kw_p)
            self.assertEqual(len(pf_kw.keywords), 2)

            sc_p = os.path.join(td, "scenes.tsv")
            with open(sc_p, "w", encoding="utf-8") as fh:
                fh.write("scene\tprompt\tcmd\tpaths\tscope\tsource\nsplit\tscaffold\t\t*.py\t*\tRULES.md#Split\n")
            pf_sc = parse_scenes_tsv("chem-lab", sc_p, td)
            self.assertEqual(len(pf_sc.scenes), 1)

            kn_p = os.path.join(td, "note.md")
            with open(kn_p, "w", encoding="utf-8") as fh:
                fh.write("---\nid: doc:n1\nkind: knowhow\ndate: 2026-12-25\n---\n# Scaler tip\nFit on train only.\n")
            pf_kn = parse_knowledge_markdown("personal", kn_p, td, td)
            self.assertEqual(pf_kn.records[0].kind, "knowhow")

    def test_fuzz_parsers_never_crash(self) -> None:
        rng = random.Random(42)
        alphabet = string.printable + "骨格分割決定却下【】（）・：×\u0000"
        with tempfile.TemporaryDirectory() as td:
            pspec = ProjectSpec("fuzz", "personal", td)
            for idx in range(40):
                blob = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 600)))
                fp = os.path.join(td, f"fuzz_{idx}.md")
                with open(fp, "w", encoding="utf-8", errors="replace") as fh:
                    fh.write(blob)
                parse_track_file("personal", pspec, fp)
                parse_decisions_file("personal", "fuzz", fp)
                parse_log_file("personal", pspec, fp, td)
                parse_knowledge_markdown("personal", fp, td, td)


if __name__ == "__main__":
    unittest.main()
