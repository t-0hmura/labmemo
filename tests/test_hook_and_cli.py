"""Unit tests for the minimal read-only hook (4 events, strict char budgets, zero blocking) and CLI."""

from __future__ import annotations

import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path

from labmemo.cli import main
from labmemo.hook import (
    MAX_COMPACT_TOTAL_CHARS,
    MAX_POSTTOOL_CHARS,
    MAX_PRETOOL_CHARS,
    MAX_START_RULES_CHARS,
    handle_hook,
)
from tests.isolation import IsolatedTestCase


def _run_cli(*args: str) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(list(args))
    return rc, buf.getvalue()


class TestHookAndCli(IsolatedTestCase):
    def test_cli_end_to_end_and_minimal_hooks(self) -> None:
        work_dir = Path(self.base) / "work" / "fescape"
        work_dir.mkdir(parents=True)

        rc, _ = _run_cli("init", "--language", "ja")
        self.assertEqual(rc, 0)
        rc, _ = _run_cli("project", "add", "fescape", "--dir", str(work_dir), "--purpose", "Reaction FES MD")
        self.assertEqual(rc, 0)
        rc, _ = _run_cli("record", "rule", "fescape", "MLIP は UMA-S-1.2・fp32 で実行する", "--label", "MLIP 精度", "--verified")
        self.assertEqual(rc, 0)
        rc, _ = _run_cli(
            "record", "incident", "fescape", "CUDA 衝突", "pip CUDA と衝突",
            "--on", "environment*.yml",
            "--rule", "conda 側の CUDA を使い import torch を単独確認する",
            "--error", "GLIBCXX_3.4.30",
        )
        self.assertEqual(rc, 0)
        rc, _ = _run_cli("record", "decide", "fescape", "静電埋め込みを既定にする", "静電埋め込みで", "--topic", "qmmm", "--title", "QM/MM 静電埋め込み")
        self.assertEqual(rc, 0)
        rc, _ = _run_cli("record", "log", "fescape", "Done", "toy model 検証を完了")
        self.assertEqual(rc, 0)

        # 1. prompt hook: stdout MUST be empty (0 chars), secret redacted in state log
        out_p1 = handle_hook("prompt", {"session_id": "s1", "cwd": str(work_dir), "prompt": "静電埋め込みの勾配を確認して"})
        out_p2 = handle_hook("prompt", {"session_id": "s1", "cwd": str(work_dir), "prompt": "key sk-ant-1234567890abcdefghijklmno を使わない"})
        self.assertEqual(out_p1, "")
        self.assertEqual(out_p2, "")

        # 2. start hook (startup): constraints + index.md path only, <= 1200 chars, NO prompt history
        out_start = handle_hook("start", {"source": "startup", "session_id": "s1", "cwd": str(work_dir)})
        self.assertIn("UMA-S-1.2", out_start)
        self.assertIn("index.md", out_start)
        self.assertNotIn("user prompts before compaction", out_start)
        self.assertLessEqual(len(out_start), MAX_START_RULES_CHARS)

        # 3. start hook (compact): constraints + user prompt verbatim (redacted), <= 2800 chars
        out_compact = handle_hook("start", {"source": "compact", "session_id": "s1", "cwd": str(work_dir)})
        self.assertIn("UMA-S-1.2", out_compact)
        self.assertIn("静電埋め込みの勾配を確認して", out_compact)
        self.assertIn("[REDACTED]", out_compact)
        self.assertNotIn("sk-ant-", out_compact)
        self.assertLessEqual(len(out_compact), MAX_COMPACT_TOTAL_CHARS)

        # Claude JSON wrapper format
        out_claude = handle_hook(
            "claude",
            {"hook_event_name": "SessionStart", "source": "compact", "session_id": "s1", "cwd": str(work_dir)},
        )
        parsed = json.loads(out_claude)
        self.assertEqual(parsed["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("UMA-S-1.2", parsed["hookSpecificOutput"]["additionalContext"])

        # 4. pretool hook: matches file_path only, NEVER parses Bash command strings, <= 500 chars
        out_pre_hit = handle_hook("pretool", {"cwd": str(work_dir), "tool_input": {"file_path": str(work_dir / "environment-gpu.yml")}})
        self.assertIn("import torch", out_pre_hit)
        self.assertLessEqual(len(out_pre_hit), MAX_PRETOOL_CHARS)
        out_pre_miss = handle_hook("pretool", {"cwd": str(work_dir), "tool_input": {"file_path": str(work_dir / "README.md")}})
        self.assertEqual(out_pre_miss, "")
        out_pre_bash = handle_hook("pretool", {"cwd": str(work_dir), "tool_input": {"command": "cat environment-gpu.yml"}})
        self.assertEqual(out_pre_bash, "")

        # 5. posttool hook: matches error substring only on failure, <= 400 chars
        out_post_ok = handle_hook("posttool", {"cwd": str(work_dir), "tool_response": {"exit_code": 0, "stdout": "GLIBCXX_3.4.30"}})
        self.assertEqual(out_post_ok, "")
        out_post_err = handle_hook(
            "posttool",
            {"cwd": str(work_dir), "tool_response": {"exit_code": 1, "stderr": "ImportError: GLIBCXX_3.4.30 not found"}},
        )
        self.assertIn("import torch", out_post_err)
        self.assertLessEqual(len(out_post_err), MAX_POSTTOOL_CHARS)

        # 6. CLI recall commands (map, status, search, show, for-path, check)
        rc, out_map = _run_cli("map")
        self.assertEqual(rc, 0)
        self.assertIn("fescape", out_map)
        rc, out_st = _run_cli("status", "fescape")
        self.assertEqual(rc, 0)
        self.assertIn("UMA-S-1.2", out_st)
        rc, out_srch = _run_cli("search", "静電埋め込み")
        self.assertEqual(rc, 0)
        self.assertIn("QM/MM 静電埋め込み", out_srch)
        rc, out_fp = _run_cli("for-path", "environment-gpu.yml")
        self.assertEqual(rc, 0)
        self.assertIn("import torch", out_fp)
        rc, out_chk = _run_cli("check", "--json")
        self.assertEqual(rc, 0)
        chk_data = json.loads(out_chk)
        self.assertEqual(chk_data["bundles"][0]["validation"]["errors"], [])

    def test_char_budget_enforcement_on_large_inputs(self) -> None:
        work_dir = Path(self.base) / "work" / "bigrules"
        work_dir.mkdir(parents=True)
        _run_cli("init")
        _run_cli("project", "add", "bigrules", "--dir", str(work_dir))
        for i in range(25):
            _run_cli("record", "rule", "bigrules", f"Invariant rule number {i} with enough detail to exceed budget quickly " + ("x" * 60))
        for i in range(20):
            handle_hook("prompt", {"session_id": "big", "cwd": str(work_dir), "prompt": f"User prompt #{i}: " + ("word " * 80)})
        s_out = handle_hook("start", {"source": "startup", "session_id": "big", "cwd": str(work_dir)})
        c_out = handle_hook("start", {"source": "compact", "session_id": "big", "cwd": str(work_dir)})
        self.assertLessEqual(len(s_out), MAX_START_RULES_CHARS)
        self.assertLessEqual(len(c_out), MAX_COMPACT_TOTAL_CHARS)
        self.assertIn("more (run `labmemo status bigrules`)", s_out)
