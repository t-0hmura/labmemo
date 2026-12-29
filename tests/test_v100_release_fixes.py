"""Regression tests for v1.0.0 CLI ergonomics and non-ASCII slug stability."""

from __future__ import annotations

import io
import json
import re
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from labmemo.cli import main
from labmemo.text import slugify
from tests.isolation import IsolatedTestCase


def _run_cli(*args: str) -> tuple[int, str, str]:
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        rc = main(list(args))
    return rc, out_buf.getvalue(), err_buf.getvalue()


class TestV100ReleaseFixes(IsolatedTestCase):
    def test_record_decide_accepts_quote_flag_and_positional(self) -> None:
        self.assertEqual(_run_cli("init")[0], 0)
        self.assertEqual(_run_cli("project", "add", "alpha")[0], 0)

        rc, out1, _ = _run_cli(
            "record",
            "decide",
            "alpha",
            "Use water solvent at 298 K",
            "--quote",
            "Run in water at 298 K",
            "--topic",
            "conditions",
            "--slug",
            "solvent-flag",
            "--json",
        )
        self.assertEqual(rc, 0)
        p1 = Path(json.loads(out1)["path"])
        txt1 = p1.read_text(encoding="utf-8")
        self.assertIn("Run in water at 298 K", txt1)

        rc, out2, _ = _run_cli(
            "record",
            "decide",
            "alpha",
            "Use 298 K baseline",
            "Keep 298 K baseline",
            "--topic",
            "conditions",
            "--slug",
            "temp-pos",
            "--json",
        )
        self.assertEqual(rc, 0)
        p2 = Path(json.loads(out2)["path"])
        self.assertIn("Keep 298 K baseline", p2.read_text(encoding="utf-8"))

        rc_bad, _, err_bad = _run_cli(
            "record",
            "decide",
            "alpha",
            "Conflict quote test",
            "Positional quote",
            "--quote",
            "Different flag quote",
        )
        self.assertEqual(rc_bad, 2)
        self.assertIn("Specify quote either positionally or via --quote", err_bad)

    def test_slug_flag_supported_across_all_concept_record_subcommands(self) -> None:
        self.assertEqual(_run_cli("init")[0], 0)
        self.assertEqual(_run_cli("project", "add", "alpha")[0], 0)

        rc, out_rej, _ = _run_cli(
            "record", "reject", "alpha", "高温条件 350 K", "触媒が失活する", "--slug", "high-temp-350k", "--json"
        )
        self.assertEqual(rc, 0)
        self.assertEqual(Path(json.loads(out_rej)["path"]).name, "high-temp-350k.md")

        rc, out_inc, _ = _run_cli(
            "record", "incident", "alpha", "解析スクリプトの誤判定", "旧出力を参照した", "--slug", "parser-stale-read", "--json"
        )
        self.assertEqual(rc, 0)
        self.assertEqual(Path(json.loads(out_inc)["path"]).name, "parser-stale-read.md")

        rc, out_note, _ = _run_cli(
            "record", "note", "common", "計算環境メモ", "GPU キュー設定の要点", "--slug", "gpu-queue-notes", "--json"
        )
        self.assertEqual(rc, 0)
        self.assertEqual(Path(json.loads(out_note)["path"]).name, "gpu-queue-notes.md")

        rc, out_cf, _ = _run_cli(
            "record", "conflict", "alpha", "溶媒方針の不一致", "温度条件が競合",
            "--ours", "298 K", "--theirs", "310 K", "--slug", "solvent-temp-conflict", "--json",
        )
        self.assertEqual(rc, 0)
        self.assertEqual(Path(json.loads(out_cf)["path"]).name, "solvent-temp-conflict.md")

    def test_non_ascii_titles_avoid_degenerate_numeric_or_generic_slugs(self) -> None:
        # Pure ASCII titles and explicit slugs stay identical
        self.assertEqual(slugify("Measure reaction rates in water at 298 K"), "measure-reaction-rates-in-water-at-298-k")
        self.assertEqual(slugify("m1"), "m1")
        self.assertEqual(slugify("2026-12-29"), "2026-12-29")

        # Non-ASCII title with only a lone digit must NOT collapse to "2"
        s_num = slugify("検証手順 2", fallback="decision")
        self.assertRegex(s_num, r"^decision-[0-9a-f]{6}$")

        # Non-ASCII titles containing one short ASCII word get a deterministic hash suffix and stay distinct
        s_a = slugify("Codex レビューでの誤判定と確認不足", fallback="incident")
        s_b = slugify("Codex 実行時の環境変数漏れ", fallback="incident")
        self.assertRegex(s_a, r"^codex-[0-9a-f]{6}$")
        self.assertRegex(s_b, r"^codex-[0-9a-f]{6}$")
        self.assertNotEqual(s_a, s_b)

    def test_posttool_surfaces_incident_for_mentioned_project_from_parent_dir(self) -> None:
        from labmemo.hook import handle_hook

        parent = Path(self.base) / "work"
        proj_dir = parent / "catalyst-study"
        proj_dir.mkdir(parents=True)
        self.assertEqual(_run_cli("init")[0], 0)
        self.assertEqual(_run_cli("project", "add", "catalyst-study", "--dir", str(proj_dir), "--alias", "CatStudy")[0], 0)
        self.assertEqual(
            _run_cli(
                "record",
                "incident",
                "catalyst-study",
                "Raw CSV overwrite",
                "Passed --inplace on raw_uv.csv",
                "--slug",
                "raw-csv-overwrite",
                "--rule",
                "Never pass --inplace on raw/.",
                "--error",
                "raw overwrite",
            )[0],
            0,
        )

        # Before mentioning the project from parent dir, project-specific error rules do not fire
        before = handle_hook("posttool", {"session_id": "p-post", "cwd": str(parent), "error": "ValueError: raw overwrite"})
        self.assertEqual(before, "")

        # After mentioning CatStudy from parent dir, PostToolUse matches the surfaced project's incident rule
        hit_prompt = handle_hook("prompt", {"session_id": "p-post", "cwd": str(parent), "prompt": "Check CatStudy scripts"})
        self.assertIn("[labmemo] project: catalyst-study", hit_prompt)
        after = handle_hook("posttool", {"session_id": "p-post", "cwd": str(parent), "error": "ValueError: raw overwrite"})
        self.assertIn("Never pass --inplace on raw/.", after)

