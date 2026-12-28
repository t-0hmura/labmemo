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
        self.assertEqual(dry["counts"]["bookshelf"]["verified"], 1)
        self.assertEqual(dry["counts"]["bookshelf"]["unverified"], 1)

        rep = migrate_project(src, dest, project_name="demo", bookshelf_dir=shelf, knowledge_dir=know, user="tohmura")
        self.assertEqual(before_src, _dir_digest(src))  # strictly read-only
        self.assertEqual(rep["validation"]["errors"], [])
        self.assertEqual(rep["validation"]["warnings"], [])
        self.assertTrue((dest / "projects" / "demo" / "log" / "2026-11.md").is_file())

        cfg = load_config()
        cfg.bundles = [BundleConfig(name="migrated", path=dest)]
        # Verify legacy S-numbers are preserved as HTML comments in constraints.md but stripped in hook output,
        # and original Japanese topic headings are preserved in decisions/index.md and hook Level-1 index.
        c_raw = (dest / "projects" / "demo" / "rules" / "constraints.md").read_text(encoding="utf-8")
        self.assertIn("<!-- legacy: S1 -->", c_raw)
        self.assertNotIn("**S1**", c_raw)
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
