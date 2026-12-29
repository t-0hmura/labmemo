"""Regression tests for v1.0.0 CLI ergonomics and non-ASCII slug stability."""

from __future__ import annotations

import io
import json
import os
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

    def test_v101_audit_bugfixes(self) -> None:
        from labmemo.config import ConfigError, load_config
        from labmemo.index import MemoIndex

        home_p = Path(self.home)
        bundle_dir = home_p / ".labmemo"
        # 1. check --reindex --tidy without --apply must NOT move logs
        self.assertEqual(_run_cli("init", str(bundle_dir), "--language", "en")[0], 0)
        self.assertEqual(_run_cli("project", "add", "demo")[0], 0)
        self.assertEqual(_run_cli("record", "log", "demo", "Done", "Old entry", "--date", "2024-01-15")[0], 0)
        rc, out, err = _run_cli("check", "--reindex", "--tidy")
        self.assertEqual(rc, 0, err)
        self.assertIn("Would archive (pass --apply)", out)
        self.assertFalse((bundle_dir / "projects" / "demo" / "log" / "2024-01.md").exists())

        # 2. init refuses to modify a bundle registered as --readonly
        ro_dir = home_p / "ro_bundle"
        self.assertEqual(_run_cli("init", str(ro_dir), "--no-register")[0], 0)
        self.assertEqual(_run_cli("bundle", "add", str(ro_dir), "--name", "ro", "--readonly")[0], 0)
        rc_ro, _, err_ro = _run_cli("init", str(ro_dir), "--no-register")
        self.assertNotEqual(rc_ro, 0)
        self.assertIn("read-only", err_ro.lower())

        # 3. record resolve rejects non-Conflict targets and self-referential --merged-into
        rc_d, _, _ = _run_cli("record", "decide", "demo", "Use water", "--topic", "cond", "--slug", "use-water")
        self.assertEqual(rc_d, 0)
        rc_bad, _, err_bad = _run_cli("record", "resolve", "demo", "projects/demo/decisions/cond/use-water.md", "Nope")
        self.assertNotEqual(rc_bad, 0)
        self.assertIn("not 'Conflict'", err_bad)

        rc_cf, _, _ = _run_cli(
            "record", "conflict", "demo", "Solvent conflict", "Two options",
            "--ours", "Water", "--theirs", "Ethanol", "--slug", "solv-cf",
        )
        self.assertEqual(rc_cf, 0)
        rc_self, _, err_self = _run_cli(
            "record", "resolve", "demo", "projects/demo/conflicts/solv-cf.md", "Agreed",
            "--merged-into", "projects/demo/conflicts/solv-cf.md",
        )
        self.assertNotEqual(rc_self, 0)
        self.assertIn("itself", err_self)

        # 4. shelf add with a source named pages.txt preserves original copy separately from extracted pages.txt
        src_pages = home_p / "pages.txt"
        src_pages.write_text("  Original   spacing  \n\nline2\n", encoding="utf-8")
        rc_sh, _, err_sh = _run_cli("shelf", "add", str(src_pages), "--topic", "notes", "--slug", "pages-item")
        self.assertEqual(rc_sh, 0, err_sh)
        asset_dir = bundle_dir / "bookshelf" / "notes" / "pages-item"
        self.assertTrue((asset_dir / "source_pages.txt").is_file())
        self.assertEqual((asset_dir / "source_pages.txt").read_text(encoding="utf-8"), "  Original   spacing  \n\nline2\n")
        self.assertTrue((asset_dir / "pages.txt").is_file())

        # 5. Uppercase .MD file deletion and recreation does not cause IntegrityError in MemoIndex
        up_md = bundle_dir / "notes" / "UPPER.MD"
        up_md.write_text("---\ntype: Note\ntitle: Upper Note\n---\n\nhello\n", encoding="utf-8")
        cfg = load_config()
        with MemoIndex(cfg) as idx:
            idx.sync()
            up_md.unlink()
            idx.sync()
            up_md.write_text("---\ntype: Note\ntitle: Upper Note 2\n---\n\nhello again\n", encoding="utf-8")
            idx.sync()

        # 6. slugify caps single long unspaced tokens within max_len
        long_slug = slugify("a" * 200, max_len=48)
        self.assertLessEqual(len(long_slug), 48)

        # 7. config.json with null bundles/projects raises ConfigError instead of TypeError
        bad_cfg = home_p / "bad_config.json"
        bad_cfg.write_text('{"bundles": null, "projects": []}', encoding="utf-8")
        old_cfg = os.environ.get("LABMEMO_CONFIG")
        os.environ["LABMEMO_CONFIG"] = str(bad_cfg)
        try:
            with self.assertRaises(ConfigError):
                load_config()
        finally:
            if old_cfg is None:
                os.environ.pop("LABMEMO_CONFIG", None)
            else:
                os.environ["LABMEMO_CONFIG"] = old_cfg

