"""Unit tests for the minimal read-only hook (O(1) Level-1 index, parent-dir start, first-mention prompt, once-per-session pretool) and CLI."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path

from labmemo.cli import main
from labmemo.config import load_config
from labmemo.hook import handle_hook
from tests.isolation import IsolatedTestCase


def _run_cli(*args: str) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(list(args))
    return rc, buf.getvalue()


class TestHookAndCli(IsolatedTestCase):
    def test_cli_end_to_end_and_minimal_hooks(self) -> None:
        work_dir = Path(self.base) / "work" / "catalyst-study"
        work_dir.mkdir(parents=True)

        rc, _ = _run_cli("init", "--language", "ja")
        self.assertEqual(rc, 0)
        rc, _ = _run_cli("project", "add", "catalyst-study", "--dir", str(work_dir), "--purpose", "Reaction FES MD")
        self.assertEqual(rc, 0)
        rc, _ = _run_cli("record", "rule", "catalyst-study", "MLIP は UMA-S-1.2・fp32 で実行する", "--label", "MLIP 精度", "--quote", "UMA-S-1.2 の fp32 に固定", "--verified")
        self.assertEqual(rc, 0)
        rc, _ = _run_cli(
            "record", "incident", "catalyst-study", "CUDA 衝突", "pip CUDA と衝突",
            "--on", "environment*.yml",
            "--rule", "conda 側の CUDA を使い import torch を単独確認する",
            "--error", "GLIBCXX_3.4.30",
        )
        self.assertEqual(rc, 0)
        rc, _ = _run_cli("record", "decide", "catalyst-study", "静電埋め込みを既定にする", "静電埋め込みで", "--topic", "qmmm", "--title", "QM/MM 静電埋め込み")
        self.assertEqual(rc, 0)
        rc, _ = _run_cli("record", "log", "catalyst-study", "Done", "toy model 検証を完了")
        self.assertEqual(rc, 0)

        # 1. start hook (startup in project dir): overview + constraints + O(1) Level-1 memory index, NO prompt history
        out_start = handle_hook("start", {"source": "startup", "session_id": "s1", "cwd": str(work_dir)})
        self.assertIn("## overview", out_start)
        self.assertIn("Reaction FES MD", out_start)
        self.assertIn("UMA-S-1.2", out_start)
        self.assertIn("index.md", out_start)
        self.assertIn("## memory index", out_start)
        self.assertIn("qmmm(1)", out_start)
        self.assertNotIn("QM/MM 静電埋め込み", out_start)
        self.assertNotIn("user prompts before compaction", out_start)

        # 2. prompt hook when project already shown: stdout MUST be empty (0 chars) and NO turns/ prompt log is stored
        out_p1 = handle_hook("prompt", {"session_id": "s1", "cwd": str(work_dir), "prompt": "catalyst-study の静電埋め込みの勾配を確認して"})
        out_p2 = handle_hook("prompt", {"session_id": "s1", "cwd": str(work_dir), "prompt": "key sk-ant-1234567890abcdefghijklmno を使わない"})
        self.assertEqual(out_p1, "")
        self.assertEqual(out_p2, "")
        self.assertFalse((load_config(cwd=str(work_dir)).state_dir / "turns").exists())

        # 3. start hook (compact): overview + constraints + index in full, without duplicate prompt replay
        out_compact = handle_hook("start", {"source": "compact", "session_id": "s1", "cwd": str(work_dir)})
        self.assertIn("UMA-S-1.2", out_compact)
        self.assertNotIn("user prompts before compaction", out_compact)
        self.assertNotIn("sk-ant-", out_compact)

        # Claude JSON wrapper format
        out_claude = handle_hook(
            "claude",
            {"hook_event_name": "SessionStart", "source": "compact", "session_id": "s1", "cwd": str(work_dir)},
        )
        parsed = json.loads(out_claude)
        self.assertEqual(parsed["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("UMA-S-1.2", parsed["hookSpecificOutput"]["additionalContext"])

        # 4. pretool hook: matches file_path only, once per session per incident, NEVER parses Bash command strings
        out_pre_hit = handle_hook("pretool", {"session_id": "s1", "cwd": str(work_dir), "tool_input": {"file_path": str(work_dir / "environment-gpu.yml")}})
        self.assertIn("import torch", out_pre_hit)
        # Second edit in the same session suppresses duplicate warning
        out_pre_dup = handle_hook("pretool", {"session_id": "s1", "cwd": str(work_dir), "tool_input": {"file_path": str(work_dir / "environment-gpu.yml")}})
        self.assertEqual(out_pre_dup, "")
        # Compaction resets shown_incidents so post-compaction edits warn again
        handle_hook("start", {"source": "compact", "session_id": "s1", "cwd": str(work_dir)})
        out_pre_after_compact = handle_hook("pretool", {"session_id": "s1", "cwd": str(work_dir), "tool_input": {"file_path": str(work_dir / "environment-gpu.yml")}})
        self.assertIn("import torch", out_pre_after_compact)

        out_pre_miss = handle_hook("pretool", {"session_id": "s1", "cwd": str(work_dir), "tool_input": {"file_path": str(work_dir / "README.md")}})
        self.assertEqual(out_pre_miss, "")
        out_pre_bash = handle_hook("pretool", {"session_id": "s1", "cwd": str(work_dir), "tool_input": {"command": "cat environment-gpu.yml"}})
        self.assertEqual(out_pre_bash, "")

        # 5. posttool hook: matches error substring only on failure, <= 400 chars
        out_post_ok = handle_hook("posttool", {"cwd": str(work_dir), "tool_response": {"exit_code": 0, "stdout": "GLIBCXX_3.4.30"}})
        self.assertEqual(out_post_ok, "")
        out_post_err = handle_hook(
            "posttool",
            {"cwd": str(work_dir), "tool_response": {"exit_code": 1, "stderr": "ImportError: GLIBCXX_3.4.30 not found"}},
        )
        self.assertIn("import torch", out_post_err)

        # 6. CLI recall commands (map, status, search, show, for-path, check)
        rc, out_map = _run_cli("map")
        self.assertEqual(rc, 0)
        self.assertIn("catalyst-study", out_map)
        rc, out_st = _run_cli("status", "catalyst-study")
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

    def test_parent_dir_start_lists_all_projects_and_prompt_surfaces_project_once(self) -> None:
        parent = Path(self.base) / "workspace"
        parent.mkdir()
        self.assertEqual(_run_cli("init", "--language", "ja")[0], 0)
        self.assertEqual(_run_cli("record", "rule", "common", "投入前にキューと実行時間を確認する")[0], 0)
        self.assertEqual(_run_cli("record", "note", "common", "HPC PBS tips", "Use select=1:ngpus=1")[0], 0)
        self.assertEqual(_run_cli("shelf", "add", "--topic", "path-sampling", "--title", "Best 2005", "--summary", "Committor")[0], 0)

        # Register 18 projects (realistic multi-project lab workspace) and verify ALL appear without truncation
        for i in range(1, 19):
            pdir = parent / f"proj{i:02d}"
            pdir.mkdir()
            aliases = ["--alias", "CatStudy"] if i == 1 else []
            self.assertEqual(_run_cli("project", "add", f"proj{i:02d}", "--dir", str(pdir), "--purpose", f"Study topic {i}", *aliases)[0], 0)
        self.assertEqual(_run_cli("record", "rule", "proj01", "MLIP は fp32 で固定する")[0], 0)
        self.assertEqual(_run_cli("record", "decide", "proj01", "Swarm string を使う", "--topic", "sampling", "--title", "String method")[0], 0)
        self.assertEqual(_run_cli("record", "incident", "proj01", "Config break", "Broken yaml", "--on", "system.yaml", "--rule", "Check yaml keys")[0], 0)

        # Start from parent directory (not inside any project)
        start_out = handle_hook("start", {"source": "startup", "session_id": "parent-s1", "cwd": str(parent)})
        self.assertIn("[labmemo] shared bundle", start_out)
        self.assertIn("投入前にキューと実行時間を確認する", start_out)
        self.assertIn("HPC PBS tips", start_out)
        self.assertIn("path-sampling(1)", start_out)
        for i in range(1, 19):
            self.assertIn(f"- proj{i:02d}", start_out)
        self.assertNotIn("more (`labmemo map`)", start_out)

        # Unrelated prompt -> strictly 0 chars
        self.assertEqual(handle_hook("prompt", {"session_id": "parent-s1", "cwd": str(parent), "prompt": "今日の進捗を確認して"}), "")

        # First mention by alias ("CatStudy") -> emits proj01 overview + constraints + Level-1 index once
        first_hit = handle_hook("prompt", {"session_id": "parent-s1", "cwd": str(parent), "prompt": "CatStudy の初期経路を決めたい"})
        self.assertIn("[labmemo] project: proj01", first_hit)
        self.assertIn("Study topic 1", first_hit)
        self.assertIn("MLIP は fp32 で固定する", first_hit)
        self.assertIn("sampling(1)", first_hit)
        self.assertNotIn("String method", first_hit)

        # Second mention of same project in the same session -> strictly 0 chars
        self.assertEqual(handle_hook("prompt", {"session_id": "parent-s1", "cwd": str(parent), "prompt": "proj01 のパラメータも確認して"}), "")

        # Editing file under proj01 from parent cwd still resolves proj01 incident once
        pre1 = handle_hook("pretool", {"session_id": "parent-s1", "cwd": str(parent), "tool_input": {"file_path": str(parent / "proj01" / "system.yaml")}})
        self.assertIn("Check yaml keys", pre1)
        pre2 = handle_hook("pretool", {"session_id": "parent-s1", "cwd": str(parent), "tool_input": {"file_path": str(parent / "proj01" / "system.yaml")}})
        self.assertEqual(pre2, "")

        # Compaction from parent cwd restores previously surfaced proj01 without duplicate prompt replay
        compact_out = handle_hook("start", {"source": "compact", "session_id": "parent-s1", "cwd": str(parent)})
        self.assertIn("[labmemo] project: proj01", compact_out)
        self.assertIn("MLIP は fp32 で固定する", compact_out)
        self.assertNotIn("user prompts before compaction", compact_out)

    def test_full_bundle_records_emitted_without_truncation_and_legacy_turns_cleaned(self) -> None:
        work_dir = Path(self.base) / "work" / "bigrules"
        work_dir.mkdir(parents=True)
        _run_cli("init")
        _run_cli("project", "add", "bigrules", "--dir", str(work_dir))
        for i in range(25):
            _run_cli("record", "rule", "bigrules", f"Invariant rule number {i} with full detail preserved end-to-end " + ("x" * 60))
        cfg = load_config(cwd=str(work_dir))
        legacy_turns = cfg.state_dir / "turns"
        legacy_turns.mkdir(parents=True, exist_ok=True)
        (legacy_turns / "big.jsonl").write_text('{"ts":"12/30 10:00","prompt":"old prompt"}\n', encoding="utf-8")
        (legacy_turns / "big.lock").write_text("", encoding="utf-8")
        for i in range(20):
            handle_hook("prompt", {"session_id": "big", "cwd": str(work_dir), "prompt": f"User prompt #{i}: " + ("word " * 80)})
        s_out = handle_hook("start", {"source": "startup", "session_id": "big", "cwd": str(work_dir)})
        self.assertFalse(legacy_turns.exists())
        c_out = handle_hook("start", {"source": "compact", "session_id": "big", "cwd": str(work_dir)})
        for i in range(25):
            self.assertIn(f"Invariant rule number {i} with full detail preserved end-to-end " + ("x" * 60), s_out)
            self.assertIn(f"Invariant rule number {i} with full detail preserved end-to-end " + ("x" * 60), c_out)
        self.assertNotIn("more (run `labmemo status bigrules`)", s_out)
        self.assertNotIn("user prompts before compaction", c_out)
        self.assertFalse(legacy_turns.exists())
        # Empty project (no decisions/notes/incidents and only placeholder index.md) omits overview and memory index cleanly
        self.assertNotIn("## overview", s_out)
        self.assertNotIn("## memory index", s_out)

    def test_memory_index_excludes_deprecated_and_counts_rejected_separately(self) -> None:
        w1 = Path(self.base) / "work" / "proj1"
        w1.mkdir(parents=True)
        self.assertEqual(_run_cli("init")[0], 0)
        self.assertEqual(_run_cli("project", "add", "proj1", "--dir", str(w1), "--purpose", "Main catalytic study")[0], 0)
        self.assertEqual(_run_cli("record", "decide", "proj1", "Dec 1", "--topic", "eval", "--title", "Eval one")[0], 0)
        self.assertEqual(_run_cli("record", "decide", "proj1", "Dec 2", "--topic", "eval", "--title", "Eval two")[0], 0)
        self.assertEqual(_run_cli("record", "decide", "proj1", "Dec 3", "--topic", "model", "--title", "Old model", "--slug", "m1")[0], 0)
        self.assertEqual(_run_cli("record", "retract", "proj1", "projects/proj1/decisions/model/m1.md", "obsolete")[0], 0)
        self.assertEqual(_run_cli("record", "reject", "proj1", "Bad idea", "Not viable")[0], 0)
        self.assertEqual(_run_cli("record", "note", "proj1", "Local protocol", "Steps for runs")[0], 0)

        out = handle_hook("start", {"source": "startup", "cwd": str(w1)})
        self.assertIn("## overview", out)
        self.assertIn("Main catalytic study", out)
        self.assertIn("## memory index", out)
        self.assertIn("decisions (2): eval(2)", out)
        self.assertNotIn("model(", out)
        self.assertIn("rejected (1):", out)
        self.assertIn("notes: Local protocol", out)
        self.assertNotIn("Eval one", out)
        self.assertNotIn("Eval two", out)

    def test_shared_bundle_conflict_record_hook_and_resolve(self) -> None:
        parent = Path(self.base) / "work"
        w1 = parent / "teamproj"
        w1.mkdir(parents=True)
        self.assertEqual(_run_cli("init")[0], 0)
        self.assertEqual(_run_cli("project", "add", "teamproj", "--dir", str(w1), "--purpose", "Team catalysis")[0], 0)
        rc, dec_out = _run_cli(
            "record", "decide", "teamproj", "Use water at 298 K", "Water at 298 K",
            "--topic", "conditions", "--title", "Solvent choice", "--slug", "solvent", "--json",
        )
        self.assertEqual(rc, 0)
        dec_path = json.loads(dec_out)["path"]

        rc, cf_out = _run_cli(
            "record", "conflict", "teamproj",
            "Solvent policy conflict",
            "Conflicting updates on solvent policy",
            "--ours", "Water at 298 K",
            "--theirs", "Ethanol at 310 K",
            "--target", "projects/teamproj/decisions/conditions/solvent.md",
            "--json",
        )
        self.assertEqual(rc, 0)
        cf_path = json.loads(cf_out)["path"]
        self.assertTrue(Path(cf_path).is_file())

        # CLI status, map, and check surface the open conflict
        rc, st_out = _run_cli("status", "teamproj")
        self.assertEqual(rc, 0)
        self.assertIn("Open conflicts", st_out)
        self.assertIn("Solvent policy conflict", st_out)

        rc, map_out = _run_cli("map")
        self.assertEqual(rc, 0)
        self.assertIn("conflicts=1", map_out)

        rc, chk_out = _run_cli("check")
        self.assertEqual(rc, 0)
        self.assertIn("CONFLICT:", chk_out)
        self.assertIn("Solvent policy conflict", chk_out)

        # Hook surfaces open conflict in project start, parent start, and first project mention
        p_start = handle_hook("start", {"source": "startup", "session_id": "cf-p1", "cwd": str(w1)})
        self.assertIn("## open conflicts", p_start)
        self.assertIn("Solvent policy conflict", p_start)

        shared_start = handle_hook("start", {"source": "startup", "session_id": "cf-s1", "cwd": str(parent)})
        self.assertIn("## open conflicts", shared_start)
        self.assertIn("[teamproj] Solvent policy conflict", shared_start)

        prompt_hit = handle_hook("prompt", {"session_id": "cf-s1", "cwd": str(parent), "prompt": "Check teamproj conflict"})
        self.assertIn("## open conflicts", prompt_hit)
        self.assertIn("Solvent policy conflict", prompt_hit)

        # Resolve conflict -> disappears from status, map, check, and hooks
        rc, res_out = _run_cli(
            "record", "resolve", "teamproj", cf_path,
            "Agreed to use water at 298 K",
            "--merged-into", dec_path,
        )
        self.assertEqual(rc, 0)
        self.assertIn("Resolved conflict", res_out)

        rc, st_after = _run_cli("status", "teamproj")
        self.assertEqual(rc, 0)
        self.assertNotIn("# Open conflicts", st_after)
        self.assertIn("(conflicts/index.md) - 0 active", st_after)

        rc, map_after = _run_cli("map")
        self.assertEqual(rc, 0)
        self.assertNotIn("conflicts=", map_after)

        rc, chk_after = _run_cli("check")
        self.assertEqual(rc, 0)
        self.assertNotIn("CONFLICT:", chk_after)

        p_after = handle_hook("start", {"source": "startup", "session_id": "cf-p2", "cwd": str(w1)})
        self.assertNotIn("## open conflicts", p_after)
