"""Unit tests for non-destructive migration from legacy labmemo format to OKF v0.3."""

from __future__ import annotations

import hashlib
from pathlib import Path

from labmemo.config import BundleConfig, load_config
from labmemo.index import MemoIndex
from labmemo.migrate import migrate_project
from labmemo.okf import validate_bundle
from tests.isolation import IsolatedTestCase


def _dir_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


class TestMigrate(IsolatedTestCase):
    def test_migrate_legacy_project_non_destructively(self) -> None:
        src = Path(self.base) / "legacy_proj"
        (src / "log").mkdir(parents=True)
        (src / "AGENTS.md").write_text(
            "# demo — Demo enzyme study\n\n## 目的と結論\nStudy reverse prenylation.\n\n"
            "## 現状\n- 2026-12-20: Accepted in Biochemistry.\n\n"
            "## 今後の作業\n1. Archive final figures.\n\n"
            "## 本 project 固有の制約\nS1 All figures use Arial 600dpi.\nS2 Never edit received manuscript.\n\n"
            "## 参照先（正本）\n- manuscript/paper.docx\n",
            encoding="utf-8",
        )
        (src / "DECISIONS.md").write_text(
            "# demo — 決定と却下\n\n## 計算条件\n"
            "D1 2026-10-01 · 【初期条件】QM 基底は def2-SVP を使う · 「def2-SVPで」\n"
            "D3 2026-11-05 · D2 を置き換え：【最終条件】D1 の基底で 40 ns スナップショットを使う · 「40 ns の最後で」\n\n"
            "## 却下\n"
            "× 2026-10-02 · ランダム分割案 · リークするため\n",
            encoding="utf-8",
        )
        (src / "log" / "decisions_replaced.md").write_text(
            "# demo — 置き換えた決定\n\n## 2026-11-05 D3 で置き換え\n"
            "D2 2026-10-10 · 旧スナップショット条件 · 「いったん 10 ns で」\n",
            encoding="utf-8",
        )
        (src / "LOG.md").write_text(
            "# demo 作業履歴\n\n## 2026-12-20 incident：設定ファイル上書き\n"
            "- build.yml を壊した\n- 指示：build.yml 編集前にバックアップを取る\n- 対象：build.yml\n\n"
            "## 2026-12-19 incident（軽微）：タイプミスで即再実行\n\n"
            "## 2026-11-10 完了：図表作成\n- 図 1 を確認済み\n",
            encoding="utf-8",
        )
        shelf = Path(self.base) / "legacy_shelf"
        (shelf / "enzymes" / "best2005").mkdir(parents=True)
        (shelf / "enzymes" / "best2005" / "ABSTRACT.md").write_text("# Best 2005\nCommittor analysis.\n", encoding="utf-8")
        (shelf / "enzymes" / "best2005" / "pages.txt").write_text("[Page 2] p(TP|q) = 2 piA piB\n", encoding="utf-8")
        (shelf / "enzymes" / "unread2025").mkdir(parents=True)
        (shelf / "enzymes" / "unread2025" / "ABSTRACT.md").write_text("# Unread 2025\n未読（アブストのみ）\n", encoding="utf-8")

        know = Path(self.base) / "legacy_know"
        (know / "mlip").mkdir(parents=True)
        (know / "mlip" / "uma.md").write_text("# UMA notes\nUse fp32 for MD.\n", encoding="utf-8")

        before_src = _dir_digest(src)
        dest = Path(self.base) / "out_bundle"

        dry = migrate_project(src, dest, project_name="demo", bookshelf_dir=shelf, knowledge_dir=know, dry_run=True)
        self.assertFalse(dest.exists())
        self.assertEqual(dry["counts"]["active_decisions"], 2)
        self.assertEqual(dry["counts"]["replaced_decisions"], 1)
        self.assertEqual(dry["counts"]["rejected"], 1)
        self.assertEqual(dry["counts"]["constraints"], 2)
        self.assertEqual(dry["counts"]["incidents"], 1)
        self.assertEqual(dry["counts"]["bookshelf"]["verified"], 0)
        self.assertEqual(dry["counts"]["bookshelf"]["unverified"], 2)

        rep = migrate_project(src, dest, project_name="demo", bookshelf_dir=shelf, knowledge_dir=know, user="alice")
        self.assertEqual(before_src, _dir_digest(src))  # strictly read-only
        self.assertEqual(rep["validation"]["errors"], [])
        self.assertEqual(rep["validation"]["warnings"], [])
        self.assertTrue((dest / "projects" / "demo" / "log" / "2026-11.md").is_file())

        cfg = load_config()
        cfg.bundles = [BundleConfig(name="migrated", path=dest)]
        # Verify legacy S-numbers are preserved as HTML comments in constraints.md but stripped in hook output,
        # migrated records start unverified until human review,
        # and original Japanese topic headings are preserved in decisions/index.md and hook Level-1 index.
        c_raw = (dest / "projects" / "demo" / "rules" / "constraints.md").read_text(encoding="utf-8")
        self.assertIn("<!-- legacy: S1 -->", c_raw)
        self.assertNotIn("**S1**", c_raw)
        self.assertNotIn("verified:", c_raw)
        dec_idx = (dest / "projects" / "demo" / "decisions" / "index.md").read_text(encoding="utf-8")
        self.assertIn("[計算条件](", dec_idx)

        from labmemo.hook import _build_project_context
        ctx = _build_project_context(cfg, cfg.bundles[0], "demo")
        self.assertIn("All figures use Arial 600dpi.", ctx)
        self.assertNotIn("legacy: S1", ctx)
        self.assertNotIn("S1", ctx)
        self.assertIn("計算条件(2)", ctx)

        with MemoIndex(cfg) as idx:
            idx.sync()
            self.assertTrue(idx.search("2 piA piB", shelf_only=True))
            self.assertTrue(idx.search("タイプミス"))  # minor incident kept in log.md is searchable
            rules = idx.rules_for_path("build.yml")
            self.assertEqual(len(rules), 1)
            self.assertIn("バックアップ", rules[0]["rule"])
            self.assertEqual(validate_bundle(dest)["errors"], [])

    def test_migrate_bullet_decisions_external_pages_nested_shelf_and_link_remap(self) -> None:
        src = Path(self.base) / "bullet_proj"
        (src / "log").mkdir(parents=True)
        (src / "AGENTS.md").write_text("# bproj\n\n## 目的と結論\nCheck bullet format.\n", encoding="utf-8")
        (src / "DECISIONS.md").write_text(
            "# bproj\n\n## 設計\n"
            "- D10 2026-10-01 · 【箇条書き決定】詳細は [ext](docs/guide.md) を参照 · 「箇条書きで」\n"
            "- × 2026-10-02 · 却下案 A · 遅いため\n",
            encoding="utf-8",
        )
        (src / "log" / "decisions_replaced.md").write_text(
            "# bproj\n\n## 2026-10-01 D10 で置き換え\n"
            "- D9 2026-09-20 · 旧案 · 「旧案で」\n"
            "× 2026-09-21 · 置換側却下案 · 重複のため\n",
            encoding="utf-8",
        )
        shelf = Path(self.base) / "shelf3"
        item_d = shelf / "enzyme-kin" / "phosphoryl_transfer" / "Admiraal_1999"
        item_d.mkdir(parents=True)
        (item_d / "ABSTRACT.md").write_text(
            "# Catalysis of Phosphoryl Transfer\n\n"
            "- **DOI / URL**: [10.1021/ja990903w](https://doi.org/10.1021/ja990903w)\n"
            "- PDF: [Admiraal_1999.pdf](Admiraal_1999.pdf)\n\n"
            "## 要約\nAmine nucleophile study.\n",
            encoding="utf-8",
        )
        (item_d / "Admiraal_1999.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        ext_pages = Path(self.base) / "ext_pages"
        p_sub = ext_pages / "enzyme-kin" / "phosphoryl_transfer" / "Admiraal_1999"
        p_sub.mkdir(parents=True)
        (p_sub / "Admiraal_1999.pdf.txt").write_text(
            "First page fluoride capture kinetics.\nSecond page imidazole phosphate.\n",
            encoding="utf-8",
        )

        know = Path(self.base) / "know2"
        (know / "mlip").mkdir(parents=True)
        (know / "mlip" / "orb_mace.md").write_text("# ORB and MACE\nDetails.\n", encoding="utf-8")
        (know / "mlip" / "uma.md").write_text("# UMA\nCompare with [ORB/MACE](orb_mace.md).\n", encoding="utf-8")

        dest = Path(self.base) / "out_b2"
        rep = migrate_project(
            src,
            dest,
            project_name="bproj",
            bookshelf_dir=shelf,
            pages_dir=ext_pages,
            knowledge_dir=know,
            copy_assets=False,
            user="alice",
        )
        self.assertEqual(rep["counts"]["active_decisions"], 1)
        self.assertEqual(rep["counts"]["replaced_decisions"], 1)
        self.assertEqual(rep["counts"]["rejected"], 2)
        self.assertEqual(rep["counts"]["bookshelf"]["items"], 1)
        self.assertEqual(rep["counts"]["bookshelf"]["pages"], 1)
        self.assertEqual(rep["validation"]["errors"], [])
        self.assertEqual(rep["validation"]["warnings"], [])

        shelf_md = dest / "bookshelf" / "enzyme-kin" / "phosphoryl-transfer" / "admiraal-1999.md"
        self.assertTrue(shelf_md.is_file())
        s_txt = shelf_md.read_text(encoding="utf-8")
        self.assertIn("https://doi.org/10.1021/ja990903w", s_txt)
        self.assertIn("file://", s_txt)
        pages_out = (dest / "bookshelf" / "enzyme-kin" / "phosphoryl-transfer" / "admiraal-1999" / "pages.txt").read_text(encoding="utf-8")
        self.assertIn("[Page 1] First page fluoride capture kinetics.", pages_out)
        self.assertIn("[Page 2] Second page imidazole phosphate.", pages_out)

        uma_txt = (dest / "notes" / "mlip" / "uma.md").read_text(encoding="utf-8")
        self.assertIn("[ORB/MACE](orb-mace.md)", uma_txt)

        cfg = load_config()
        cfg.bundles = [BundleConfig(name="mig", path=dest)]
        with MemoIndex(cfg) as idx:
            idx.sync()
            self.assertTrue(idx.search("imidazole phosphate", shelf_only=True, topic="enzyme-kin"))
            self.assertTrue(idx.search("imidazole phosphate", shelf_only=True, topic="enzyme-kin/phosphoryl-transfer"))
            self.assertFalse(idx.search("imidazole phosphate", shelf_only=True, topic="other"))

    def test_extract_quote_preserves_body_and_title_with_leading_quotes(self) -> None:
        from labmemo.migrate import _extract_quote

        # Leading multiple quotes followed by decision body
        t1, b1, q1 = _extract_quote(
            "· 決定 · D116を置き換え。「前段の指摘」「次の指摘」。要点1は新表現とし、並びを拘束→無拘束へ統一する。"
        )
        self.assertTrue(t1)
        self.assertIn("要点1は新表現", b1)
        self.assertIn("前段の指摘", q1)

        # Quote-led colon definition with trailing quote
        t2, b2, q2 = _extract_quote(
            "· 「実行と結果の 2 欄に統一（推奨）」：execution_status と scientific_status に分ける。「重複欄を整理する」"
        )
        self.assertTrue(t2)
        self.assertIn("execution_status", b2)
        self.assertIn("重複欄を整理する", q2)

        # Standard trailing attribution after middle dot
        t3, b3, q3 = _extract_quote(
            "· 【計算条件】PBE0/def2-TZVP を採用する · 「PBE0 で統一しよう」"
        )
        self.assertEqual(t3, "計算条件")
        self.assertEqual(b3, "PBE0/def2-TZVP を採用する")
        self.assertEqual(q3, "「PBE0 で統一しよう」")
