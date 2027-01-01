"""Tests for v1.0.3: 10,000->8,000-char hysteresis buffer, `labmemo setup`, and `verified` semantics."""

from __future__ import annotations

import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from isolation import IsolatedTestCase

from labmemo.cli import main as cli_main
from labmemo.config import default_bundle_dir
from labmemo.hook import _measure_chars, handle_hook
from labmemo.okf import (
    OVERFLOW_TARGET_CHARS,
    OVERFLOW_TRIGGER_CHARS,
    append_rule,
    compute_trust_tier,
    init_project,
    parse_concept_file,
    validate_bundle,
    write_concept,
)


def _run_cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli_main(list(args))
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 1
    return rc, out.getvalue(), err.getvalue()


class TestV103SetupAndBuffer(IsolatedTestCase):
    def test_01_hook_hysteresis_buffer_keeps_9500_untouched_and_trims_over_10000_to_8000(self) -> None:
        proj_dir = Path(self.base) / "proj_hyst"
        proj_dir.mkdir(parents=True)
        self.assertEqual(_run_cli("init", "--language", "ja")[0], 0)
        self.assertEqual(_run_cli("project", "add", "hyst", "--dir", str(proj_dir))[0], 0)
        broot = default_bundle_dir()

        for i in range(5):
            append_rule(broot, f"不変の安全制約 {i}: 生データを絶対に上書きしないこと", project="hyst", verified_by="agent/labmemo", language="ja")
        write_concept(
            broot,
            concept_type="Conflict",
            title="溶媒条件の未解決衝突",
            body="Conflict details",
            project="hyst",
            status="draft",
            slug="solv-conf",
            language="ja",
        )
        write_concept(
            broot,
            concept_type="Decision",
            title="基準手法の採用",
            body="Decision body",
            project="hyst",
            topic="methods",
            slug="base-m",
            verified_by="agent/labmemo",
            language="ja",
        )

        # Case A: ~9,200 chars (> 8,000 target, <= 10,000 trigger) -> 100% untouched (2,000-char buffer works)
        pidx = broot / "projects" / "hyst" / "index.md"
        mid_lines = [f"- 進捗項目 {i:03d}: " + ("あ" * 68) for i in range(110)]
        pidx.write_text(
            "# hyst\n\n## 目的と結論\n\n触媒反応の検証。\n\n## 現在の状態\n\n"
            + "\n".join(mid_lines)
            + "\n\n## 目次\n\n* [制約](rules/constraints.md)\n",
            encoding="utf-8",
        )
        out_mid = handle_hook("start", {"cwd": str(proj_dir), "session_id": "h1", "source": "startup"})
        self.assertGreater(_measure_chars(out_mid), OVERFLOW_TARGET_CHARS)
        self.assertLessEqual(_measure_chars(out_mid), OVERFLOW_TRIGGER_CHARS)
        self.assertIn("進捗項目 109:", out_mid)
        self.assertNotIn("[labmemo note]", out_mid)
        # Priority order: conflicts -> constraints -> memory index -> overview
        self.assertLess(out_mid.index("## open conflicts"), out_mid.index("## constraints"))
        self.assertLess(out_mid.index("## constraints"), out_mid.index("## memory index"))
        self.assertLess(out_mid.index("## memory index"), out_mid.index("## overview"))

        # validate_bundle at ~9,200 chars emits 0 oversized_indexes warnings
        val_mid = validate_bundle(broot)
        self.assertEqual(val_mid["oversized_indexes"], [])

        # Case B: ~13,000 chars (> 10,000 trigger, including fenced code + non-BMP emoji) -> adjusted to <= 8,000 chars
        big_lines = [f"- 詳細履歴 {i:03d} 🧪: " + ("検証記録" * 18) for i in range(145)]
        pidx.write_text(
            "# hyst\n\n## 目的と結論\n\n触媒反応の検証。\n\n## 現在の状態\n\n"
            + "\n".join(big_lines[:40])
            + "\n```bash\npython run_sim.py --stage 1\n"
            + "\n".join(f"echo step_{i}_" + ("x" * 70) for i in range(90))
            + "\n```\n"
            + "\n".join(big_lines[40:])
            + "\n\n## 目次\n\n* [制約](rules/constraints.md)\n",
            encoding="utf-8",
        )
        out_big = handle_hook("start", {"cwd": str(proj_dir), "session_id": "h2", "source": "startup"})
        self.assertLessEqual(_measure_chars(out_big), OVERFLOW_TARGET_CHARS)
        self.assertLessEqual(len(out_big), OVERFLOW_TARGET_CHARS)
        # Every conflict, constraint, and memory index entry MUST remain intact
        self.assertIn("溶媒条件の未解決衝突", out_big)
        for i in range(5):
            self.assertIn(f"不変の安全制約 {i}: 生データを絶対に上書きしないこと", out_big)
        self.assertIn("methods(1)", out_big)
        self.assertIn("[labmemo note]", out_big)
        self.assertIn("labmemo status hyst", out_big)
        self.assertIn("compact `index.md`", out_big)
        # Fenced code block must be balanced (even count of ``` lines) and no mid-line ellipsis
        fence_lines = [ln for ln in out_big.splitlines() if ln.strip().startswith("```")]
        self.assertEqual(len(fence_lines) % 2, 0, out_big)
        for ln in out_big.splitlines():
            self.assertFalse(ln.endswith("…"), ln)

        # validate_bundle / `labmemo check` flags oversized index.md (> 10,000) as a warning (exit 0)
        val_big = validate_bundle(broot)
        self.assertEqual(val_big["errors"], [])
        self.assertEqual(len(val_big["oversized_indexes"]), 1)
        rc_chk, out_chk, _ = _run_cli("check", "-p", "hyst")
        self.assertEqual(rc_chk, 0)
        self.assertIn("compact to <= 8000 chars", out_chk)

    def test_02_multi_project_compaction_overflow_keeps_all_constraints_and_shares_overview_budget(self) -> None:
        parent = Path(self.base) / "ws"
        parent.mkdir()
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        broot = default_bundle_dir()
        for pname, n_lines in (("short_proj", 8), ("heavy_a", 95), ("heavy_b", 95)):
            init_project(broot, pname, purpose=f"Purpose of {pname}.", language="en")
            append_rule(broot, f"Critical invariant for {pname}", project=pname, verified_by="agent/labmemo", language="en")
            pidx = broot / "projects" / pname / "index.md"
            pidx.write_text(
                f"# {pname}\n\n## Purpose and Conclusion\n\nPurpose of {pname}.\n\n## Current State\n\n"
                + "\n".join(f"- {pname} state row {i:03d}: " + ("S" * 60) for i in range(n_lines))
                + "\n",
                encoding="utf-8",
            )

        sid = "multi-cmp"
        handle_hook("start", {"cwd": str(parent), "session_id": sid, "source": "startup"})
        handle_hook("prompt", {"cwd": str(parent), "session_id": sid, "prompt": "Compare short_proj, heavy_a, and heavy_b"})
        out_cmp = handle_hook("start", {"cwd": str(parent), "session_id": sid, "source": "compact"})
        self.assertLessEqual(_measure_chars(out_cmp), OVERFLOW_TARGET_CHARS)
        # All 3 projects' constraints AND short_proj's full overview survive water-filling
        for pname in ("short_proj", "heavy_a", "heavy_b"):
            self.assertIn(f"Critical invariant for {pname}", out_cmp)
        self.assertIn("short_proj state row 007:", out_cmp)
        self.assertIn("[labmemo note]", out_cmp)

    def test_03_setup_command_configures_all_clients_idempotently_and_respects_existing_rules(self) -> None:
        target_home = Path(self.base) / "setup_home"
        target_home.mkdir()

        # Dry-run writes nothing
        rc_dry, out_dry, _ = _run_cli("setup", "--client", "all", "--home", str(target_home), "--language", "ja", "--dry-run")
        self.assertEqual(rc_dry, 0)
        self.assertIn("[dry-run]", out_dry)
        self.assertFalse((target_home / ".claude" / "CLAUDE.md").exists())

        # Pre-populate existing user hook in Claude settings.json to verify non-destructive merge
        claude_dir = target_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "settings.json").write_text(
            json.dumps(
                {
                    "language": "japanese",
                    "hooks": {
                        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "my-guard"}]}]
                    },
                }
            ),
            encoding="utf-8",
        )
        (claude_dir / "CLAUDE.md").write_text("# My Personal Rules\n- Keep replies concise.\n", encoding="utf-8")

        # Run full setup for all 3 clients
        rc1, out1, err1 = _run_cli("setup", "--client", "all", "--home", str(target_home), "--language", "ja", "--json")
        self.assertEqual(rc1, 0, err1)
        rep1 = json.loads(out1)
        self.assertEqual(rep1["bundle"]["status"], "initialized")
        for cname in ("claude", "codex", "agy"):
            self.assertIn(rep1["clients"][cname]["skill"]["status"], ("linked", "copied"))
            self.assertEqual(rep1["clients"][cname]["hooks"]["status"], "updated")
            self.assertIn(rep1["clients"][cname]["prompt"]["status"], ("updated", "created"))

        # Verify preserved custom settings + added hooks + prompt blocks
        cl_settings = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(cl_settings["language"], "japanese")
        self.assertEqual(len(cl_settings["hooks"]["PreToolUse"]), 2)
        cx_hooks = json.loads((target_home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(cx_hooks["hooks"]["SessionStart"][0]["hooks"][0]["additionalContextLimit"], 0)
        agy_hooks = json.loads((target_home / ".gemini" / "config" / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("labmemo", agy_hooks)

        cl_md = (claude_dir / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("# My Personal Rules", cl_md)
        self.assertIn("<!-- labmemo:start -->", cl_md)
        self.assertIn("プロジェクト横断メモリ（`labmemo`）", cl_md)
        self.assertIn("<!-- labmemo:start -->", (target_home / ".codex" / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn("<!-- labmemo:start -->", (target_home / ".gemini" / "config" / "AGENTS.md").read_text(encoding="utf-8"))

        # Second run is 100% idempotent ("unchanged" everywhere)
        rc2, out2, _ = _run_cli("setup", "--client", "all", "--home", str(target_home), "--language", "ja", "--json")
        self.assertEqual(rc2, 0)
        rep2 = json.loads(out2)
        self.assertEqual(rep2["bundle"]["status"], "unchanged")
        for cname in ("claude", "codex", "agy"):
            self.assertEqual(rep2["clients"][cname]["skill"]["status"], "unchanged")
            self.assertEqual(rep2["clients"][cname]["hooks"]["status"], "unchanged")
            self.assertEqual(rep2["clients"][cname]["prompt"]["status"], "unchanged")
        self.assertEqual((claude_dir / "CLAUDE.md").read_text(encoding="utf-8").count("<!-- labmemo:start -->"), 1)

        # Windows symlink-unavailable fallback + `@~/shared/AGENTS.md` include detection
        alt_home = Path(self.base) / "win_sim_home"
        (alt_home / "shared").mkdir(parents=True)
        (alt_home / "shared" / "AGENTS.md").write_text("# Team rules\nUse labmemo for shared decisions.\n", encoding="utf-8")
        (alt_home / ".claude").mkdir(parents=True)
        (alt_home / ".claude" / "CLAUDE.md").write_text("@~/shared/AGENTS.md\n", encoding="utf-8")
        with mock.patch("pathlib.Path.symlink_to", side_effect=OSError("WinError 1314")):
            rc3, out3, _ = _run_cli("setup", "--client", "claude", "--home", str(alt_home), "--no-init", "--json")
        self.assertEqual(rc3, 0)
        rep3 = json.loads(out3)
        self.assertEqual(rep3["clients"]["claude"]["skill"]["status"], "copied")
        self.assertEqual(rep3["clients"]["claude"]["prompt"]["status"], "already_present")
        self.assertEqual((alt_home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8"), "@~/shared/AGENTS.md\n")

    def test_04_verified_records_dialogue_or_source_confirmation_without_fake_human_impersonation(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        self.assertEqual(_run_cli("project", "add", "cat")[0], 0)
        broot = default_bundle_dir()

        # Agent recording a user-dialogue-confirmed decision with --verified records agent/labmemo + trust_tier == "ai-confirmed"
        rc, out_d, _ = _run_cli(
            "record",
            "decide",
            "cat",
            "Use water at 298 K",
            "--quote",
            "Use water at 298 K",
            "--slug",
            "water-298",
            "--verified",
            "--json",
        )
        self.assertEqual(rc, 0)
        d_path = Path(json.loads(out_d)["path"])
        doc = parse_concept_file("personal", broot, d_path)
        self.assertEqual(doc.trust_tier, "ai-confirmed")
        self.assertEqual(doc.verified[0]["by"], "agent/labmemo")

        # Explicit human:<user> records evaluate to trust_tier == "human-reviewed"
        self.assertEqual(
            compute_trust_tier({"by": "agent/labmemo", "at": "2026-12-28T09:00:00Z"}, [{"by": "human:alice", "at": "2026-12-28T09:00:00Z"}]),
            "human-reviewed",
        )

        # Bookshelf source verification by agent sets trust_tier == "ai-confirmed"
        paper_md = Path(self.base) / "sample_paper.md"
        paper_md.write_text("# Sample Paper\nActivation barrier is 14.2 kcal/mol.\n", encoding="utf-8")
        rc_s, out_s, _ = _run_cli("shelf", "add", str(paper_md), "--topic", "kinetics", "--title", "Sample Paper", "--json")
        self.assertEqual(rc_s, 0)
        s_path = Path(json.loads(out_s)["concept_path"])
        self.assertEqual(parse_concept_file("personal", broot, s_path).trust_tier, "unverified")

        rc_sv, _, _ = _run_cli("shelf", "verify", str(s_path))
        self.assertEqual(rc_sv, 0)
        s_doc = parse_concept_file("personal", broot, s_path)
        self.assertEqual(s_doc.trust_tier, "ai-confirmed")
        self.assertEqual(s_doc.verified[0]["by"], "agent/labmemo")

        rc_uv, _, _ = _run_cli("verify", str(s_path), "--by", "user")
        self.assertEqual(rc_uv, 0)
        s_doc2 = parse_concept_file("personal", broot, s_path)
        self.assertTrue(any(ev["by"].startswith("human:") and ev["by"] != "human:user" for ev in s_doc2.verified))
        self.assertEqual(s_doc2.trust_tier, "human-reviewed")

        # Search output distinguishes `(stable, ai-confirmed)` from `(stable, human-reviewed)`
        rc_q, out_q, _ = _run_cli("search", "water 298 K")
        self.assertEqual(rc_q, 0)
        self.assertIn("(stable, ai-confirmed)", out_q)
        self.assertNotIn("human-reviewed", out_q)

        rc_qs, out_qs, _ = _run_cli("shelf", "search", "Activation barrier")
        self.assertEqual(rc_qs, 0)
        self.assertIn("(stable, human-reviewed)", out_qs)

    def test_05_windows_transient_mkdir_permission_error_retries_same_lock_without_split_brain(self) -> None:
        from labmemo.config import default_cache_dir, locked_bundle

        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        broot = default_bundle_dir()
        target_lock = broot / ".labmemo.lock.d"
        real_mkdir = os.mkdir
        calls = {"lock": 0}

        def flaky_ntfs_mkdir(path, *args, **kwargs):
            if Path(path) == target_lock:
                calls["lock"] += 1
                if calls["lock"] <= 2:
                    raise PermissionError(13, "Access is denied (simulated NTFS delete-pending)", str(path))
            return real_mkdir(path, *args, **kwargs)

        with mock.patch("labmemo.config.os.mkdir", side_effect=flaky_ntfs_mkdir):
            with locked_bundle(broot, timeout=2.0):
                self.assertTrue(target_lock.is_dir())
                fallback_locks = list(default_cache_dir().glob("bundle-lock-*.lock.d"))
                self.assertEqual(fallback_locks, [])
        self.assertGreaterEqual(calls["lock"], 3)
        self.assertFalse(target_lock.exists())

    def test_06_hook_error_log_records_sanitized_bounded_diagnostics_and_note_supports_verified_trials(self) -> None:
        import subprocess
        import sys
        from labmemo.config import default_config_path, default_state_dir
        from labmemo.hook import HOOK_ERROR_LOG_MAX_BYTES, _log_hook_error

        # 1. Corrupted config.json -> hook exits 0 with clean stdout/stderr and logs to <state_dir>/hook-errors.log
        cfg_p = default_config_path()
        cfg_p.parent.mkdir(parents=True, exist_ok=True)
        cfg_p.write_text("{broken json!!!", encoding="utf-8")

        repo_root = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONPATH=str(repo_root / "src"))
        proc = subprocess.run(
            [sys.executable, "-m", "labmemo", "hook", "start"],
            input="{}",
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, "")

        err_log = default_state_dir() / "hook-errors.log"
        self.assertTrue(err_log.is_file())
        if os.name != "nt":
            self.assertEqual(err_log.stat().st_mode & 0o777, 0o600)
        content = err_log.read_text(encoding="utf-8")
        self.assertIn("event=start", content)
        self.assertIn("ConfigError:", content)

        # 2. Secret strings are redacted and size stays <= 64 KiB on whole-line boundaries
        fake_tok = "sk-" + ("A" * 40)
        _log_hook_error(RuntimeError(f"leaked token {fake_tok}"), event="prompt", fmt="claude")
        after_sec = err_log.read_text(encoding="utf-8")
        self.assertNotIn(fake_tok, after_sec)
        self.assertIn("[redacted]", after_sec)

        big_chunk = ("2026-12-31T00:00:00Z event=start format=plain pid=1 RuntimeError: " + ("x" * 160) + " [hook.py:1:f]\n") * 400
        err_log.write_text(big_chunk, encoding="utf-8")
        _log_hook_error(ValueError("overflow rotation check"), event="pretool", fmt="codex")
        capped = err_log.read_bytes()
        self.assertLessEqual(len(capped), HOOK_ERROR_LOG_MAX_BYTES)
        capped_lines = capped.decode("utf-8").splitlines()
        self.assertTrue(capped_lines[0].startswith("2026-12-31T"))
        self.assertIn("ValueError: overflow rotation check", capped_lines[-1])

        # 3. Reset config, initialize project, and record a verified experimental trial summary note
        cfg_p.unlink()
        self.assertEqual(_run_cli("init", "--language", "ja")[0], 0)
        self.assertEqual(_run_cli("project", "add", "cat")[0], 0)
        rc_n, out_n, err_n = _run_cli(
            "record",
            "note",
            "cat",
            "溶媒比較試行 01 の結果まとめ",
            "298 K 水溶媒で収率 92%（エタノールは 64%）",
            "--topic",
            "runs",
            "--slug",
            "solvent-trial-01",
            "--details",
            "生データは runs/20261231_solvent/raw_uv.csv。エタノール条件では 312 nm に副生成物ピークを確認。",
            "--verified",
            "--json",
        )
        self.assertEqual(rc_n, 0, err_n)
        note_path = Path(json.loads(out_n)["path"])
        self.assertIn("projects/cat/notes/runs", note_path.as_posix())
        n_doc = parse_concept_file("personal", default_bundle_dir(), note_path)
        self.assertEqual(n_doc.trust_tier, "ai-confirmed")
        rc_sq, out_sq, _ = _run_cli("search", "副生成物ピーク", "-p", "cat")
        self.assertEqual(rc_sq, 0)
        self.assertIn("(stable, ai-confirmed)", out_sq)


if __name__ == "__main__":
    unittest.main()
