"""Tests for domain-neutral prompt blocks, SKILL.md terminology guidance, and `shelf add` default type=document."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

from isolation import IsolatedTestCase

from labmemo.cli import CLI_DESCRIPTION, main as cli_main
from labmemo.config import default_bundle_dir
from labmemo.okf import parse_concept_file
from labmemo.setup import render_prompt_block
from labmemo.shelf import add_shelf_item, normalize_shelf_type


def _run_cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli_main(list(args))
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 1
    return rc, out.getvalue(), err.getvalue()


class TestDomainNeutralDefaults(IsolatedTestCase):
    def test_01_setup_prompt_blocks_and_skill_are_domain_neutral(self) -> None:
        ja_block = render_prompt_block("ja")
        en_block = render_prompt_block("en")

        # Must not hardcode research-only terms into every session's global CLAUDE.md / AGENTS.md
        for forbidden_ja in ("研究計画", "文献を確認"):
            self.assertNotIn(forbidden_ja, ja_block)
        for forbidden_en in ("research plans", "recall cross-project records and literature"):
            self.assertNotIn(forbidden_en, en_block)

        self.assertIn("過去の決定・資料を確認する前に", ja_block)
        self.assertIn("計画・手順・作業や試行結果のまとめ", ja_block)
        self.assertIn("recall cross-project records and documents", en_block)
        self.assertIn("plans, procedures, and work or trial summaries", en_block)

        # CLI description and bundled SKILL.md cover research, development, and operational/administrative work
        self.assertIn("research, development, business, administrative, and operational projects", CLI_DESCRIPTION)
        rc_sp, out_sp, _ = _run_cli("skill-path")
        self.assertEqual(rc_sp, 0)
        skill_text = Path(out_sp.strip()).read_text(encoding="utf-8")
        self.assertNotIn("shared cross-project research memory", skill_text)
        self.assertIn('never call non-research work a "research project"', skill_text)
        self.assertIn("default `--type` is `document`", skill_text)

    def test_02_shelf_add_defaults_to_document_while_explicit_paper_remains_paper(self) -> None:
        self.assertEqual(normalize_shelf_type(""), "Document")
        self.assertEqual(_run_cli("init", "--language", "ja")[0], 0)
        broot = default_bundle_dir()

        office_doc = Path(self.base) / "expense_manual.md"
        office_doc.write_text("# 経費精算マニュアル\n月末営業日までに提出する。\n", encoding="utf-8")

        # CLI default without --type -> Document
        rc_add, out_add, err_add = _run_cli(
            "shelf", "add", str(office_doc), "--topic", "backoffice", "--title", "経費精算マニュアル", "--slug", "expense-manual", "--json"
        )
        self.assertEqual(rc_add, 0, err_add)
        c_path = Path(json.loads(out_add)["concept_path"])
        c_doc = parse_concept_file("personal", broot, c_path)
        self.assertEqual(c_doc.type, "Document")

        # Python API default without shelf_type -> Document
        api_res = add_shelf_item(broot, topic="ops", title="Onboarding Checklist", summary="New-hire steps", slug="onboarding")
        api_doc = parse_concept_file("personal", broot, Path(api_res["concept_path"]))
        self.assertEqual(api_doc.type, "Document")

        # Explicit --type paper -> Paper
        rc_p, out_p, _ = _run_cli(
            "shelf", "add", str(office_doc), "--topic", "lit", "--type", "paper", "--title", "Sample Paper", "--slug", "sample-paper", "--json"
        )
        self.assertEqual(rc_p, 0)
        p_doc = parse_concept_file("personal", broot, Path(json.loads(out_p)["concept_path"]))
        self.assertEqual(p_doc.type, "Paper")
