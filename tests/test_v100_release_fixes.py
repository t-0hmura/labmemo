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

    def test_v101_remaining_audit_fixes_locking_boundaries_and_scoping(self) -> None:
        import concurrent.futures
        import datetime as dt
        import socket
        import time
        from unittest import mock

        from labmemo.cli import CLI_DESCRIPTION
        from labmemo.config import (
            ConfigError,
            _is_stale_lock_dir,
            _reap_lock_dir,
            _write_lock_owner,
            load_config,
        )
        from labmemo.hook import handle_hook
        from labmemo.index import MemoIndex
        from labmemo.migrate import migrate_project
        from labmemo.okf import append_rule, init_bundle, init_project, parse_concept_file, validate_bundle, write_concept
        from labmemo.shelf import add_shelf_item

        home_p = Path(self.home)
        bundle_dir = home_p / ".labmemo"
        self.assertEqual(_run_cli("init", str(bundle_dir), "--language", "en")[0], 0)
        self.assertEqual(_run_cli("project", "add", "alpha")[0], 0)
        self.assertEqual(_run_cli("project", "add", "beta")[0], 0)

        # A1: stale-lock reap with changed owner/snapshot must NOT remove active replacement lock
        lock_root = Path(self.base) / "lock_race_test"
        lock_root.mkdir()
        lock_dir = lock_root / ".labmemo.lock.d"
        lock_dir.mkdir()
        _write_lock_owner(lock_dir, {"host": "other-host", "pid": 999999, "token": "old-tok", "acquired_at": 1.0})
        old_t = time.time() - 600.0
        os.utime(lock_dir, (old_t, old_t))
        stale, _, old_snap = _is_stale_lock_dir(lock_dir, my_host=socket.gethostname(), stale_seconds=10.0)
        self.assertTrue(stale)
        # Simulate another worker reaping and acquiring a fresh lock
        (lock_dir / "owner.json").unlink()
        lock_dir.rmdir()
        lock_dir.mkdir()
        _write_lock_owner(lock_dir, {"host": socket.gethostname(), "pid": os.getpid(), "token": "new-tok", "acquired_at": time.time()})
        self.assertFalse(_reap_lock_dir(lock_dir, old_snap, my_host=socket.gethostname(), stale_seconds=10.0))
        self.assertTrue(lock_dir.is_dir())
        (lock_dir / "owner.json").unlink()
        lock_dir.rmdir()

        # A2: internal symlink pointing outside bundle is blocked before mkdir/write/status read
        outside = Path(self.base) / "outside_escape"
        outside.mkdir()
        sym_ok = True
        try:
            (bundle_dir / "projects" / "evilproj").symlink_to(outside)
        except OSError:
            if os.name != "nt":
                raise
            sym_ok = False
        if sym_ok:
            with self.assertRaises(ConfigError):
                init_project(bundle_dir, "evilproj")
            self.assertFalse((outside / "rules").exists())
            (outside / "index.md").write_text("# escaped\n", encoding="utf-8")
            rc_st, _, err_st = _run_cli("status", "evilproj")
            self.assertNotEqual(rc_st, 0)
            self.assertIn("outside bundle root", err_st.lower())
            (bundle_dir / "projects" / "evilproj").unlink()

            (bundle_dir / "bookshelf" / "eviltopic").symlink_to(outside)
            with self.assertRaises(ConfigError):
                add_shelf_item(bundle_dir, topic="eviltopic", title="Bad Paper", summary="Nope")
            self.assertFalse((outside / "bad-paper.md").exists())
            (bundle_dir / "bookshelf" / "eviltopic").unlink()

        # A6: resolve / retract / --supersedes reject cross-project explicit paths
        self.assertEqual(
            _run_cli("record", "decide", "alpha", "Alpha choice", "--topic", "cond", "--slug", "alpha-c")[0], 0
        )
        rc_sup, _, err_sup = _run_cli(
            "record", "decide", "beta", "Beta choice", "--topic", "cond", "--slug", "beta-c",
            "--supersedes", "projects/alpha/decisions/cond/alpha-c.md",
        )
        self.assertNotEqual(rc_sup, 0)
        self.assertIn("does not belong to project", err_sup)
        rc_ret, _, err_ret = _run_cli("record", "retract", "beta", "projects/alpha/decisions/cond/alpha-c.md", "wrong")
        self.assertNotEqual(rc_ret, 0)
        self.assertIn("does not belong to project", err_ret)
        self.assertEqual(
            _run_cli(
                "record", "conflict", "alpha", "Alpha cf", "desc", "--ours", "A", "--theirs", "B", "--slug", "alpha-cf"
            )[0],
            0,
        )
        rc_res, _, err_res = _run_cli("record", "resolve", "beta", "projects/alpha/conflicts/alpha-cf.md", "wrong")
        self.assertNotEqual(rc_res, 0)
        self.assertIn("does not belong to project", err_res)

        # A7: auto-discovered bundle with same folder name as registered bundle gets unique alias
        b1 = Path(self.base) / "dir1" / "shared"
        b2 = Path(self.base) / "dir2" / "shared"
        init_bundle(b1)
        init_bundle(b2)
        write_concept(b1, concept_type="Note", title="First bundle note", body="alpha_token_111", slug="n1")
        write_concept(b2, concept_type="Note", title="Second bundle note", body="beta_token_222", slug="n2")
        self.assertEqual(_run_cli("bundle", "add", str(b1), "--name", "shared")[0], 0)
        cfg_dup = load_config(cwd=b2)
        names = [b.name for b in cfg_dup.bundles]
        self.assertEqual(len(names), len(set(names)))
        with MemoIndex(cfg_dup) as idx:
            idx.sync()
            self.assertTrue(idx.search("alpha_token_111"))
            self.assertTrue(idx.search("beta_token_222"))

        # A8: concurrent config updates across processes preserve all projects
        import subprocess
        import sys

        repo_src = str(Path(__file__).resolve().parents[1] / "src")
        sub_env = dict(os.environ, PYTHONPATH=repo_src)

        def _add_proj(i: int) -> int:
            res = subprocess.run(
                [sys.executable, "-m", "labmemo", "project", "add", f"conc-{i}"],
                env=sub_env,
                capture_output=True,
                text=True,
            )
            return res.returncode

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            rcs = list(ex.map(_add_proj, range(6)))
        self.assertEqual(rcs, [0] * 6)
        cfg_after = load_config()
        reg_names = {p.name for p in cfg_after.projects}
        for i in range(6):
            self.assertIn(f"conc-{i}", reg_names)

        # A9: case-variant extension collision (.md and .MD) does not crash sync and warns on case-sensitive FS
        (bundle_dir / "notes" / "caseclash.md").write_text("---\ntype: Note\ntitle: Lower\n---\nlower\n", encoding="utf-8")
        (bundle_dir / "notes" / "caseclash.MD").write_text("---\ntype: Note\ntitle: Upper\n---\nupper\n", encoding="utf-8")
        clash_files = [p for p in (bundle_dir / "notes").iterdir() if p.stem.lower() == "caseclash"]
        with MemoIndex(load_config()) as idx:
            idx.sync()
        val_clash = validate_bundle(bundle_dir)
        if len(clash_files) == 2:
            self.assertTrue(any("case-insensitive stem" in w for w in val_clash["warnings"]))
            (bundle_dir / "notes" / "caseclash.MD").unlink()

        # A10 & A11: same-named project across two bundles stays isolated in hooks; outside-project edit matches shared only
        tb = Path(self.base) / "team_bundle"
        init_bundle(tb)
        self.assertEqual(_run_cli("bundle", "add", str(tb), "--name", "team")[0], 0)
        parent_w = Path(self.base) / "multi_w"
        p_pers = parent_w / "pers_core"
        p_team = parent_w / "team_core"
        p_ext = parent_w / "outside_work"
        p_pers.mkdir(parents=True)
        p_team.mkdir(parents=True)
        p_ext.mkdir(parents=True)
        self.assertEqual(_run_cli("project", "add", "core", "--bundle", "personal", "--dir", str(p_pers), "--alias", "PersCore")[0], 0)
        self.assertEqual(_run_cli("project", "add", "core", "--bundle", "team", "--dir", str(p_team), "--alias", "TeamCore")[0], 0)
        self.assertEqual(_run_cli("record", "rule", "core", "--bundle", "personal", "Personal core rule XYZ")[0], 0)
        self.assertEqual(_run_cli("record", "rule", "core", "--bundle", "team", "Team core rule ZZZ")[0], 0)
        self.assertEqual(
            _run_cli(
                "record", "incident", "core", "--bundle", "personal", "Pers err", "w",
                "--on", "target.py", "--rule", "Personal target rule", "--error", "ERR_SHARED_SIG",
            )[0],
            0,
        )
        self.assertEqual(
            _run_cli(
                "record", "incident", "core", "--bundle", "team", "Team err", "w",
                "--on", "target.py", "--rule", "Team target rule", "--error", "ERR_SHARED_SIG",
            )[0],
            0,
        )
        self.assertEqual(
            _run_cli(
                "record", "incident", "common", "--bundle", "personal", "Shared err", "w",
                "--on", "global_only.py", "--rule", "Shared global guard",
            )[0],
            0,
        )

        # First mention PersCore, then TeamCore -> both surface cleanly without suppressing each other
        h1 = handle_hook("prompt", {"session_id": "s-multi", "cwd": str(parent_w), "prompt": "Check PersCore"})
        self.assertIn("Personal core rule XYZ", h1)
        h2 = handle_hook("prompt", {"session_id": "s-multi", "cwd": str(parent_w), "prompt": "Check TeamCore"})
        self.assertIn("Team core rule ZZZ", h2)
        # Compaction restores both distinct bundles
        hc = handle_hook("start", {"source": "compact", "session_id": "s-multi", "cwd": str(parent_w)})
        self.assertIn("Personal core rule XYZ", hc)
        self.assertIn("Team core rule ZZZ", hc)
        # PostToolUse inside team_core matches team incident, not personal incident
        hp_team = handle_hook("posttool", {"session_id": "s-team", "cwd": str(p_team), "error": "ERR_SHARED_SIG"})
        self.assertIn("Team target rule", hp_team)
        self.assertNotIn("Personal target rule", hp_team)
        # A11: editing a file outside any project while cwd is inside pers_core does NOT trigger pers_core incident
        pre_out = handle_hook(
            "pretool",
            {"session_id": "s-ext", "cwd": str(p_pers), "tool_name": "Edit", "tool_input": {"file_path": str(p_ext / "target.py")}},
        )
        self.assertEqual(pre_out, "")
        pre_sh = handle_hook(
            "pretool",
            {"session_id": "s-ext", "cwd": str(p_pers), "tool_name": "Edit", "tool_input": {"file_path": str(p_ext / "global_only.py")}},
        )
        self.assertIn("Shared global guard", pre_sh)

        # A13: nested bookshelf topic colliding with existing item asset folder is rejected
        add_shelf_item(bundle_dir, topic="chem", title="Paper One", summary="Base paper", slug="paper-one")
        with self.assertRaises(ConfigError):
            add_shelf_item(bundle_dir, topic="chem/paper-one", title="Sub Item", summary="Should fail")

        # A15: rollback new concept and superseded record if append_log raises
        d_orig = write_concept(bundle_dir, concept_type="Decision", title="Orig Dec", body="body", project="alpha", topic="roll", slug="orig")
        orig_text = d_orig.read_text(encoding="utf-8")
        with mock.patch("labmemo.okf.append_log", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                write_concept(
                    bundle_dir, concept_type="Decision", title="New Dec", body="body2",
                    project="alpha", topic="roll", slug="new-dec", supersedes=str(d_orig),
                )
        self.assertFalse((bundle_dir / "projects" / "alpha" / "decisions" / "roll" / "new-dec.md").exists())
        self.assertEqual(d_orig.read_text(encoding="utf-8"), orig_text)

        # A16: same-second unverified rule append downgrades trust_tier to unverified
        fixed_ts = "2026-12-29T12:00:00Z"
        with mock.patch("labmemo.okf.utc_now_iso", return_value=fixed_ts):
            rpath = append_rule(bundle_dir, "Verified first rule", project="alpha", verified_by="alice")
            doc_v = parse_concept_file("personal", bundle_dir, rpath)
            self.assertEqual(doc_v.trust_tier, "human-reviewed")
            append_rule(bundle_dir, "Unverified second rule same second", project="alpha", verified_by="")
            doc_u = parse_concept_file("personal", bundle_dir, rpath)
            self.assertEqual(doc_u.trust_tier, "unverified")

        # A17: is_stale is evaluated dynamically at query time even without file edit
        future_iso = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        st_path = write_concept(
            bundle_dir, concept_type="Note", title="Expiring note", body="stale_dynamic_token",
            stale_after=future_iso, slug="exp-note",
        )
        with MemoIndex(load_config()) as idx:
            idx.sync()
            h_fresh = idx.search("stale_dynamic_token")
            self.assertEqual(h_fresh[0]["is_stale"], 0)
            with mock.patch("labmemo.index.compute_is_stale", return_value=True):
                h_expired = idx.search("stale_dynamic_token")
                self.assertEqual(h_expired[0]["is_stale"], 1)
                g_expired = idx.get_concept(str(st_path))
                self.assertEqual(g_expired["is_stale"], 1)

        # C1: Codex PostToolUse returns hookEventName="PostToolUse" on string tool_response and ignores exit_code=0
        repo_root = Path(__file__).resolve().parents[1]
        codex_hooks = json.loads((repo_root / "hooks" / "codex.json").read_text(encoding="utf-8"))
        self.assertIn("PostToolUse", codex_hooks["hooks"])
        self.assertEqual(codex_hooks["hooks"]["PostToolUse"][0]["matcher"], "Bash")
        self.assertEqual(codex_hooks["hooks"]["PostToolUse"][0]["hooks"][0]["additionalContextLimit"], 0)
        cx_post = handle_hook(
            "codex",
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "tool_response": "RuntimeError: ERR_SHARED_SIG occurred",
                "cwd": str(p_team),
            },
        )
        cx_obj = json.loads(cx_post)
        self.assertEqual(cx_obj["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("Team target rule", cx_obj["hookSpecificOutput"]["additionalContext"])
        cx_ok = handle_hook(
            "codex",
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Bash",
                "exit_code": 0,
                "tool_response": "RuntimeError: ERR_SHARED_SIG occurred",
                "cwd": str(p_team),
            },
        )
        self.assertEqual(cx_ok, "")

        # C2: CLI_DESCRIPTION matches plugin manifest description
        plugin_desc = json.loads((repo_root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["description"]
        self.assertEqual(CLI_DESCRIPTION, plugin_desc)

        # Title BM25 weight outranks body-only match (UNINDEXED uid column gets weight 0.0)
        write_concept(
            bundle_dir,
            concept_type="Note",
            project="alpha",
            title="General setup",
            description="Routine configuration note",
            body="Unrelated text with targetkwbm25 once in body.",
            slug="body-only",
        )
        write_concept(
            bundle_dir,
            concept_type="Note",
            project="alpha",
            title="targetkwbm25 policy",
            description="Routine configuration note",
            body="General notes about configuration.",
            slug="title-hit",
        )
        with MemoIndex(load_config()) as idx:
            idx.sync()
            hits = idx.search("targetkwbm25", project="alpha", include_logs=False)
            self.assertGreaterEqual(len(hits), 2)
            self.assertIn("title-hit", hits[0]["rel_path"])

        # C6: migrate_project(..., reindex=False) performs zero implicit index regenerations
        leg_src = Path(self.base) / "leg_noreindex"
        leg_src.mkdir()
        (leg_src / "AGENTS.md").write_text("# nrp\n\n## 目的と結論\nNo reindex test.\n", encoding="utf-8")
        leg_dst = Path(self.base) / "leg_dst_nr"
        with mock.patch("labmemo.okf.regenerate_indexes") as m_okf_reg, mock.patch("labmemo.migrate.regenerate_indexes") as m_mig_reg:
            migrate_project(leg_src, leg_dst, project_name="nrp", reindex=False)
            self.assertEqual(m_okf_reg.call_count, 0)
            self.assertEqual(m_mig_reg.call_count, 0)

