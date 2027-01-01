"""Regression tests for labmemo v1.0.6:
1. Two-tier verified/unverified model for AI-agent memory with mandatory verifiable basis on --verified and no --by user impersonation.
2. Bookshelf `shelf add --no-pages` option preserving summary/metadata without writing pages.txt (while default preserves pages.txt).
3. Term-frequency (TF) preservation in FTS5 indexing and page-level bookshelf pages.txt ranking.
"""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from pathlib import Path

from labmemo.cli import main as cli_main
from labmemo.config import default_bundle_dir, load_config
from labmemo.index import MemoIndex
from labmemo.okf import parse_concept_file
from tests.isolation import IsolatedTestCase


def _run_cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli_main(list(args))
    return rc, out.getvalue(), err.getvalue()


class TestV106TrustSearchAndShelf(IsolatedTestCase):
    def test_01_verified_requires_verifiable_basis_and_rejects_user_impersonation(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        self.assertEqual(_run_cli("project", "add", "alpha")[0], 0)

        # 1. record decide --verified without --quote or --evidence must fail
        rc_d_bad, _, err_d_bad = _run_cli(
            "record", "decide", "alpha", "Use water solvent at 298 K", "--slug", "no-basis", "--verified"
        )
        self.assertNotEqual(rc_d_bad, 0)
        self.assertIn("--quote", err_d_bad)
        self.assertIn("--evidence", err_d_bad)

        # With --quote (user instruction or question answer) -> succeeds as verified
        rc_d_q, out_d_q, _ = _run_cli(
            "record",
            "decide",
            "alpha",
            "Use water solvent at 298 K",
            "--quote",
            "A1: Use water at 298 K",
            "--slug",
            "with-quote",
            "--verified",
            "--json",
        )
        self.assertEqual(rc_d_q, 0)
        doc_q = parse_concept_file("personal", default_bundle_dir(), Path(json.loads(out_d_q)["path"]))
        self.assertEqual(doc_q.trust_tier, "verified")
        self.assertEqual(doc_q.verified[0]["by"], "agent/labmemo")
        self.assertEqual(doc_q.quote, "A1: Use water at 298 K")

        # With --evidence -> succeeds as verified
        rc_d_ev, out_d_ev, _ = _run_cli(
            "record",
            "decide",
            "alpha",
            "Set timestep to 2 fs",
            "--evidence",
            "runs/dt_check/summary.csv (drift < 0.01 kcal/mol/ns)",
            "--slug",
            "with-evidence",
            "--verified",
            "--json",
        )
        self.assertEqual(rc_d_ev, 0)
        doc_ev = parse_concept_file("personal", default_bundle_dir(), Path(json.loads(out_d_ev)["path"]))
        self.assertEqual(doc_ev.trust_tier, "verified")

        # 2. record rule --verified without --quote must fail; with --quote succeeds
        rc_r_bad, _, err_r_bad = _run_cli("record", "rule", "alpha", "Keep raw CSVs immutable", "--verified")
        self.assertNotEqual(rc_r_bad, 0)
        self.assertIn("--quote", err_r_bad)

        rc_r_ok, _, _ = _run_cli(
            "record", "rule", "alpha", "Keep raw CSVs immutable", "--quote", "Never overwrite raw CSVs", "--verified"
        )
        self.assertEqual(rc_r_ok, 0)

        # 3. record note --verified without --details or --quote must fail; with --details succeeds
        rc_n_bad, _, err_n_bad = _run_cli("record", "note", "alpha", "Trial 1", "92% yield", "--verified")
        self.assertNotEqual(rc_n_bad, 0)
        self.assertIn("--details", err_n_bad)

        rc_n_ok, _, _ = _run_cli(
            "record", "note", "alpha", "Trial 1", "92% yield", "--details", "runs/t1/uv.csv", "--verified"
        )
        self.assertEqual(rc_n_ok, 0)

        # 4. shelf add --verified without file or --doi must fail; with --doi succeeds
        rc_s_bad, _, err_s_bad = _run_cli(
            "shelf", "add", "--topic", "kinetics", "--title", "Unanchored title", "--summary", "No source", "--verified"
        )
        self.assertNotEqual(rc_s_bad, 0)
        self.assertIn("--doi", err_s_bad)

        rc_s_ok, _, _ = _run_cli(
            "shelf",
            "add",
            "--doi",
            "10.1073/pnas.0408098102",
            "--topic",
            "kinetics",
            "--title",
            "Best & Hummer 2005",
            "--summary",
            "Reaction coordinate p(TP|r)",
            "--verified",
        )
        self.assertEqual(rc_s_ok, 0)

    def test_02_shelf_add_no_pages_skips_pages_txt_while_default_preserves_it(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        src_doc = Path(self.base) / "confidential_paper.md"
        src_doc.write_text("# Paper\nUniqueBodyToken7749 appears inside full text.\n", encoding="utf-8")

        # Default --external-only keeps pages.txt for team/local full-text search
        rc1, out1, _ = _run_cli(
            "shelf",
            "add",
            str(src_doc),
            "--topic",
            "papers",
            "--title",
            "With Pages",
            "--summary",
            "Summary only",
            "--external-only",
            "--json",
        )
        self.assertEqual(rc1, 0)
        res1 = json.loads(out1)
        self.assertIsNotNone(res1["pages_path"])
        self.assertTrue(Path(res1["pages_path"]).is_file())

        # --external-only --no-pages omits pages.txt altogether
        rc2, out2, _ = _run_cli(
            "shelf",
            "add",
            str(src_doc),
            "--topic",
            "papers",
            "--title",
            "Without Pages",
            "--summary",
            "Clean summary for shared Git",
            "--external-only",
            "--no-pages",
            "--slug",
            "without-pages",
            "--json",
        )
        self.assertEqual(rc2, 0)
        res2 = json.loads(out2)
        self.assertIsNone(res2["pages_path"])
        self.assertEqual(res2["extracted_chars"], 0)
        self.assertFalse((default_bundle_dir() / "bookshelf" / "papers" / "without-pages" / "pages.txt").exists())

    def test_03_term_frequency_and_page_level_bookshelf_ranking(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "ja")[0], 0)
        self.assertEqual(_run_cli("project", "add", "sim")[0], 0)

        # Document mentioning keyword 50 times in a longer body must outrank a shorter note mentioning it once
        filler_en = " ".join(f"backgroundword{i}" for i in range(180))
        many_mentions = ("committor_flux " * 50) + filler_en
        once_mention = "committor_flux brief passing remark."

        self.assertEqual(
            _run_cli(
                "record", "note", "sim", " General memo A", "Routine note", "--details", once_mention, "--slug", "once-en"
            )[0],
            0,
        )
        self.assertEqual(
            _run_cli(
                "record", "note", "sim", "General memo B", "Routine note", "--details", many_mentions, "--slug", "many-en"
            )[0],
            0,
        )

        # Same check for Japanese bigram tokens
        filler_ja = "。".join(f"一般的な背景記述の文章番号{i}です" for i in range(80))
        many_ja = ("遷移状態探索の収束条件を検証した。" * 35) + filler_ja
        once_ja = "遷移状態に一度だけ触れた短いメモ。"
        self.assertEqual(
            _run_cli("record", "note", "sim", "作業控え甲", "通常メモ", "--details", once_ja, "--slug", "once-ja")[0], 0
        )
        self.assertEqual(
            _run_cli("record", "note", "sim", "作業控え乙", "通常メモ", "--details", many_ja, "--slug", "many-ja")[0], 0
        )

        # Multi-page bookshelf pages.txt: 20-page paper where page 14 discusses target keyword 25 times
        # vs 1-page note mentioning it once, plus page 1 having a single passing mention in table of contents
        broot = default_bundle_dir()
        p_short = Path(self.base) / "short_doc.txt"
        p_short.write_text("[Page 1] Brief mention of microkinetic_DescriptorX in passing.\n", encoding="utf-8")
        self.assertEqual(
            _run_cli("shelf", "add", str(p_short), "--topic", "cat", "--title", "Short Doc", "--summary", "Overview", "--slug", "short-doc")[0],
            0,
        )

        pages_lines = []
        for pno in range(1, 21):
            if pno == 1:
                pages_lines.append("[Page 1] Table of contents: section 4 introduces microkinetic_DescriptorX.")
            elif pno == 14:
                pages_lines.append(
                    "[Page 14] Detailed derivation: " + ("microkinetic_DescriptorX governs turnover frequency. " * 25)
                )
            else:
                pages_lines.append(f"[Page {pno}] " + " ".join(f"unrelatedpage{pno}word{k}" for k in range(120)))
        p_deep = Path(self.base) / "deep_paper.txt"
        p_deep.write_text("\n".join(pages_lines) + "\n", encoding="utf-8")
        self.assertEqual(
            _run_cli("shelf", "add", str(p_deep), "--topic", "cat", "--title", "Deep Paper", "--summary", "Overview", "--slug", "deep-paper")[0],
            0,
        )

        with MemoIndex(load_config()) as idx:
            idx.sync()
            hits_en = idx.search("committor_flux", project="sim", include_logs=False)
            self.assertGreaterEqual(len(hits_en), 2)
            self.assertIn("many-en", hits_en[0]["rel_path"])

            hits_ja = idx.search("遷移状態", project="sim", include_logs=False)
            self.assertGreaterEqual(len(hits_ja), 2)
            self.assertIn("many-ja", hits_ja[0]["rel_path"])

            shelf_hits = idx.search("microkinetic_DescriptorX", shelf_only=True, include_logs=False)
            self.assertGreaterEqual(len(shelf_hits), 2)
            self.assertIn("deep-paper", shelf_hits[0]["uid"])
            self.assertEqual(shelf_hits[0]["page"], 14)


if __name__ == "__main__":
    unittest.main()
