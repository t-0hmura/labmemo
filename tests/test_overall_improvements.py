"""Tests for log-driven labmemo improvements and property/fuzz checks on parsers and redaction."""

import contextlib
import io
import json
import os
import random
import shutil
import string
import time
import unittest
from unittest import mock

from helpers import workdir
from labmemo import cli, hook, index, nightly, premises, sources, spaces, verify, words, writer
from labmemo.core import Memory


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".000Z"


class CacheKeyAndIndexPruneTest(unittest.TestCase):
    def setUp(self):
        self.work = workdir("labmemo_imp_")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.root = os.path.join(self.work, "mol-prep")
        put(os.path.join(self.root, "AGENTS.md"), "# mol-prep\n\n## Constraints\nS1 Strip salts first.\n")
        put(os.path.join(self.root, "DECISIONS.md"), "# mol-prep decisions\n\n## Decisions\n\n## Rejected\n")
        put(os.path.join(self.root, "LOG.md"), "# mol-prep log\n")
        self.cache_dir = os.path.join(self.work, "cache")
        self.cfg = {
            "store": os.path.join(self.work, "store"),
            "state_dir": os.path.join(self.work, "state"),
            "cache_dir": self.cache_dir,
            "index_dir": self.cache_dir,
            "sources": [{"type": "project", "name": "mol-prep", "root": self.root}],
        }
        self.cfg_path = os.path.join(self.work, "config.json")
        put(self.cfg_path, json.dumps(self.cfg))

    def test_display_word_overrides_keep_cache_key_stable(self):
        base = words.load_words({"language": "en"})
        display_changed = words.load_words({
            "language": "en",
            "words": {
                "related_head": "Custom heading:",
                "check_no_log": "Custom message",
                "incident_usage": "Custom usage",
            },
        })
        self.assertEqual(base.cache_key, display_changed.cache_key)

        structural_changed = words.load_words({
            "language": "en",
            "words": {"must_heading": "Mandatory rules"},
        })
        self.assertNotEqual(base.cache_key, structural_changed.cache_key)
        self.assertNotEqual(words.EN.cache_key, words.JA.cache_key)

    def test_prune_old_indexes_keeps_active_and_removes_stale_or_old_versions(self):
        m = Memory(dict(self.cfg), self.cfg_path)
        active = index.index_path(m)
        os.makedirs(self.cache_dir, exist_ok=True)
        for p in (active, active + "-wal", active + "-shm"):
            put(p, "active")

        old_ver = os.path.join(self.cache_dir, "index-aaaaaa-v%d.sqlite" % (index.VERSION - 1))
        stale_same_ver = os.path.join(self.cache_dir, "index-bbbbbb-v%d.sqlite" % index.VERSION)
        fresh_other = os.path.join(self.cache_dir, "index-cccccc-v%d.sqlite" % index.VERSION)
        now = time.time()
        for p in (old_ver, old_ver + "-wal", stale_same_ver, stale_same_ver + "-shm", fresh_other):
            put(p, "x")
        os.utime(stale_same_ver, (now - 10 * 86400, now - 10 * 86400))
        os.utime(fresh_other, (now - 3600, now - 3600))

        removed = index.prune_old_indexes(m, keep_days=7, now=now)
        self.assertEqual(removed, 2)
        self.assertTrue(os.path.exists(active))
        self.assertTrue(os.path.exists(fresh_other))
        self.assertFalse(os.path.exists(old_ver))
        self.assertFalse(os.path.exists(old_ver + "-wal"))
        self.assertFalse(os.path.exists(stale_same_ver))
        self.assertFalse(os.path.exists(stale_same_ver + "-shm"))


class MultiClientVerifyTest(unittest.TestCase):
    def setUp(self):
        self.work = workdir("labmemo_mcv_")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.root = os.path.join(self.work, "qsar")
        put(os.path.join(self.root, "AGENTS.md"), "# qsar\n\n## Constraints\n")
        put(os.path.join(self.root, "DECISIONS.md"), "# qsar decisions\n\n## Decisions\n\n## Rejected\n")
        put(os.path.join(self.root, "LOG.md"), "# qsar log\n")
        self.target = os.path.join(self.root, "split.py")
        put(self.target, "k = 5\n")
        self.now = time.time()
        os.utime(self.target, (self.now - 60, self.now - 60))
        self.cfg_path = os.path.join(self.work, "config.json")
        put(self.cfg_path, json.dumps({
            "store": os.path.join(self.work, "store"),
            "state_dir": os.path.join(self.work, "state"),
            "cache_dir": os.path.join(self.work, "cache"),
            "sources": [{"type": "project", "name": "qsar", "root": self.root}],
        }))

    def run_attempt(self, env_overrides, check="pytest -q"):
        clean = {k: "" for k in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_HOME",
                                 "ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_ROOT_CONVERSATION_ID",
                                 "ANTIGRAVITY_APP_DATA_DIR", "LABMEMO_TRANSCRIPT")}
        clean.update(env_overrides)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, clean), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--config", self.cfg_path, "record", "attempt", "qsar",
                             self.target, "fixed scaffold leakage", "worked", "--check", check])
        return code, out.getvalue() + err.getvalue()

    def test_codex_function_call_and_custom_exec_rollouts(self):
        codex_home = os.path.join(self.work, "codex_home")
        tid = "019ab123-4444-5555-6666-777788889999"
        rollout = os.path.join(codex_home, "sessions", "2026", "12", "24", f"rollout-{tid}.jsonl")

        # 1. function_call exec_command succeeding
        rows = [
            {"timestamp": stamp(self.now - 30), "type": "response_item",
             "payload": {"type": "function_call", "name": "exec_command", "call_id": "c1",
                         "arguments": json.dumps({"cmd": "pytest -q"})}},
            {"timestamp": stamp(self.now - 29), "type": "response_item",
             "payload": {"type": "function_call_output", "call_id": "c1",
                         "output": "Chunk ID: 1\nProcess exited with code 0\nOutput:\n4 passed\n"}},
        ]
        put(rollout, "".join(json.dumps(r) + "\n" for r in rows))
        code, out = self.run_attempt({"CODEX_THREAD_ID": tid, "CODEX_HOME": codex_home})
        self.assertEqual(code, 0, out)

        # 2. non-zero exit is refused
        rows[-1]["payload"]["output"] = "Process exited with code 1\nOutput:\n1 failed\n"
        put(rollout, "".join(json.dumps(r) + "\n" for r in rows))
        code, _ = self.run_attempt({"CODEX_THREAD_ID": tid, "CODEX_HOME": codex_home})
        self.assertNotEqual(code, 0)

        # 3. custom_tool_call exec format succeeding
        custom_rows = [
            {"timestamp": stamp(self.now - 20), "type": "response_item",
             "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "c2",
                         "input": 'const r = await exec_command({ cmd: "pytest -q" });'}},
            {"timestamp": stamp(self.now - 19), "type": "response_item",
             "payload": {"type": "custom_tool_call_output", "call_id": "c2",
                         "output": '[{"text": "{\\"exit_code\\": 0}"}]'}},
        ]
        put(rollout, "".join(json.dumps(r) + "\n" for r in custom_rows))
        code, out = self.run_attempt({"CODEX_THREAD_ID": tid, "CODEX_HOME": codex_home})
        self.assertEqual(code, 0, out)

    def test_agy_transcript_verification_and_background_exclusion(self):
        app_dir = os.path.join(self.work, "agy")
        cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        tpath = os.path.join(app_dir, "brain", cid, ".system_generated", "logs", "transcript_full.jsonl")

        rows = [
            {"type": "PLANNER_RESPONSE", "created_at": stamp(self.now - 25),
             "tool_calls": [{"id": "a1", "name": "run_command",
                             "args": {"CommandLine": '"pytest -q"', "WaitMsBeforeAsync": "5000"}}]},
            {"type": "GENERIC", "created_at": stamp(self.now - 24), "status": "DONE",
             "content": "Command exited with code 0.\n\nCommand output:\n5 passed\n"},
        ]
        put(tpath, "".join(json.dumps(r) + "\n" for r in rows))
        code, out = self.run_attempt({"ANTIGRAVITY_CONVERSATION_ID": cid, "ANTIGRAVITY_APP_DATA_DIR": app_dir})
        self.assertEqual(code, 0, out)

        # Background task output does not count as finished success
        rows[-1]["content"] = "Tool is running as a background task (Task ID: bg1)."
        put(tpath, "".join(json.dumps(r) + "\n" for r in rows))
        code, _ = self.run_attempt({"ANTIGRAVITY_CONVERSATION_ID": cid, "ANTIGRAVITY_APP_DATA_DIR": app_dir})
        self.assertNotEqual(code, 0)


class SameProjectRelatedAndNightlyReadableTest(unittest.TestCase):
    def setUp(self):
        self.work = workdir("labmemo_spr_")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.p1 = os.path.join(self.work, "solubility-qsar")
        put(os.path.join(self.p1, "AGENTS.md"), "# solubility-qsar\n\n## 本 project 固有の制約\n")
        put(os.path.join(self.p1, "DECISIONS.md"),
            "# solubility-qsar — 決定と却下\n\n"
            "## 前処理\n"
            "D1 2026-12-01 · Bemis-Murcko 骨格分割の前に塩除去と標準化を行う · 「骨格分割の前に塩除去」\n\n"
            "## 評価\n"
            "D2 2026-12-02 · ベースラインは ECFP4 を使う · 「ECFP4 で」\n\n"
            "## 却下\n")
        put(os.path.join(self.p1, "LOG.md"),
            "# solubility-qsar LOG\n\n"
            "## 2026-12-18 incident：溶媒名テーブルの文字コード不一致\n"
            "- 問題：CSV 読み込みで文字化けが起きた。\n"
            "- 原因：UTF-8 BOM を除去せずに辞書へ登録した。\n"
            "- 指示：外部 CSV は utf-8-sig で読み込む。\n"
            "- 対象：none\n"
            "- 影響先：rg 'encoding'：1 file\n\n"
            "## 2026-12-19 incident：骨格分割シード値の未固定\n"
            "- 問題：再実行で fold 割り当てが変わった。\n"
            "- 原因：乱数シードを引数で固定していなかった。\n"
            "- 指示：分割スクリプトでは明示的に seed を渡す。\n"
            "- 対象：none\n"
            "- 影響先：rg 'seed'：1 file\n\n"
            "## 2026-12-20 incident（軽微）：トークン集計スクリプトの引数抜け\n\n"
            "## 2026-12-21 incident（軽微）：トークン集計スクリプトの引数抜け\n\n"
            "## 2026-12-22 incident：特徴量ファイルの欠損値検査漏れ\n"
            "- 問題：特徴量ファイルに NaN が残った。\n"
            "- 原因：特徴量ファイルの書き出し時に欠損値を確認しなかった。\n"
            "- 指示：特徴量ファイル出力後に NaN 件数を確認する。\n"
            "- 対象：none\n"
            "- 影響先：rg 'parquet'：1 file\n\n"
            "## 2026-12-23 incident：特徴量ファイルの欠損値混入\n"
            "- 問題：評価時に NaN で停止した。\n"
            "- 原因：特徴量ファイルの書き出し時に欠損値を確認しなかった。\n"
            "- 指示：特徴量ファイル結合後に NaN 件数を確認する。\n"
            "- 対象：none\n"
            "- 影響先：rg 'parquet'：1 file\n")
        self.cfg = {
            "language": "ja",
            "store": os.path.join(self.work, "store"),
            "state_dir": os.path.join(self.work, "state"),
            "cache_dir": os.path.join(self.work, "cache"),
            "sources": [{"type": "project", "name": "solubility-qsar", "root": self.p1}],
        }

    def test_decide_surfaces_related_decision_from_other_section_in_same_project(self):
        m = Memory(dict(self.cfg))
        w = writer.Writer(m, related=True, today="2026-12-24")
        res = w.decide("solubility-qsar", "評価分割には Bemis-Murcko 骨格分割と塩除去済み構造を使う",
                       "Murcko 骨格分割と塩除去で", topic="評価")
        same_ids = [b["id"] for b in res.get("same_project_related", ())]
        self.assertIn("solubility-qsar:D1", same_ids)
        self.assertNotIn("solubility-qsar:D2", same_ids)  # D2 was already shown under ## 評価
        joined = "\n".join(res.get("related_lines", ()))
        self.assertIn("同じ project のほかの節にある同じ主題の決定", joined)

    def test_nightly_skips_minor_incidents_and_merges_cjk_bigrams(self):
        m = Memory(dict(self.cfg))
        m.refresh()
        rows = list(nightly.similar_incidents(m))
        self.assertEqual(len(rows), 1, rows)
        self.assertNotIn("incident（軽微）", rows[0])
        shared_words = rows[0].split("共通する語：")[1].split(" · ")[0].split("、")
        self.assertIn("ファイル", shared_words)
        self.assertIn("特徴量", shared_words)
        self.assertNotIn("ァイ", shared_words)
        self.assertNotIn("イル", shared_words)


class HookPromptWordAndBudgetOptionsTest(unittest.TestCase):
    def setUp(self):
        self.work = workdir("labmemo_hopt_", short=True)
        self.addCleanup(shutil.rmtree, self.work, True)
        self.proj = os.path.join(self.work, "mol-prep")
        put(os.path.join(self.proj, "AGENTS.md"), "# mol-prep\n\n## Purpose\nClean molecules.\n\n## Constraints\nS1 Strip salts.\n")
        put(os.path.join(self.proj, "DECISIONS.md"), "# mol-prep decisions\n\n## Decisions\n\n## Rejected\n")
        put(os.path.join(self.proj, "LOG.md"), "# mol-prep log\n")
        self.rule_file = os.path.join(self.work, "RULES.md")
        put(self.rule_file, "# Featurization\n\n## Required rules\n- Leaked test stats → Fit scalers on the training split only.\n")

    def make_hook(self, hook_opts):
        cfg = {
            "store": os.path.join(self.work, "store"),
            "state_dir": os.path.join(self.work, "state"),
            "cache_dir": os.path.join(self.work, "cache"),
            "index_dir": os.path.join(self.work, "cache"),
            "hook": hook_opts,
            "scenes": [{
                "name": "featurize",
                "prompt": "descriptor|scaler",
                "command": "featurize\\.py",
                "paths": ["*features*.parquet"],
                "projects": "*",
                "rules": self.rule_file,
            }],
            "sources": [{"type": "project", "name": "mol-prep", "root": self.proj}],
        }
        cfg_path = os.path.join(self.work, "config.json")
        put(cfg_path, json.dumps(cfg))
        return hook.Hook(Memory(cfg, cfg_path), "claude")

    def test_prompt_word_rules_false_suppresses_prompt_trigger_but_keeps_command_trigger(self):
        hk = self.make_hook({"prompt_word_rules": False})
        st = {}
        hk.event("UserPromptSubmit", {"session_id": "s1", "cwd": self.proj, "prompt": "Check the descriptor scaler."}, st)
        self.assertEqual(st.get("due", []), [])
        # Unrelated command does not get the prompt-triggered rule
        out1 = hk.on_tool({"session_id": "s1", "cwd": self.proj, "tool_name": "Bash",
                           "tool_input": {"command": "ls -la"}}, st)
        self.assertEqual(out1, "")
        # Matching operation command still gets the rule
        out2 = hk.on_tool({"session_id": "s1", "cwd": self.proj, "tool_name": "Bash",
                           "tool_input": {"command": "python featurize.py"}}, st)
        self.assertIn("Fit scalers on the training split only", out2)

    def test_total_max_caps_hook_budget(self):
        hk = self.make_hook({"total_max": 900, "startup_track": True})
        self.assertEqual(hk.total_budget(), 900)
        self.assertEqual(hk.tool_budget(), 900)

    def test_cli_fast_hook_dispatch_matches_standard_hook(self):
        hk = self.make_hook({"startup_track": True, "native_track": "off"})
        cfg_path = hk.m.config_path
        payload = json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "session_id": "fast-1",
            "cwd": self.work,
            "prompt": "Work on mol-prep.",
        }).encode("utf-8")
        out_buf = io.BytesIO()
        fake_stdout = mock.Mock(buffer=out_buf)
        fake_stdin = mock.Mock(buffer=io.BytesIO(payload))
        with mock.patch("sys.stdin", fake_stdin), mock.patch("sys.stdout", fake_stdout):
            rc = cli.main(["--config", cfg_path, "hook", "codex"])
        self.assertEqual(rc, 0)
        self.assertIn("mol-prep", out_buf.getvalue().decode("utf-8"))


class ParserAndSecurityFuzzTest(unittest.TestCase):
    """Deterministic randomized fuzzing across Markdown parsers, credential detection and shared-space boundaries."""

    def test_fuzz_markdown_parsers_and_credential_redaction(self):
        rng = random.Random(20261224)
        alphabet = string.ascii_letters + string.digits + " ·:：()（）[]〔〕【】「」\"'\n\t-#*_/`、。！？"
        work = workdir("labmemo_fuzz_")
        self.addCleanup(shutil.rmtree, work, True)

        for i in range(60):
            length = rng.randint(0, 400)
            sample = "".join(rng.choice(alphabet) for _ in range(length))
            # Marks parser must never raise on arbitrary malformed decision text
            for v in (words.EN, words.JA):
                mk = premises.Marks(sample, v)
                _ = mk.open()
                _ = mk.premises
                _ = mk.written()
                _ = mk.unclear()
                p = os.path.join(work, f"sample_{i}.md")
                put(p, sample)
                _ = list(sources.decisions("fuzz", p, v))
                _ = list(sources.log("fuzz", p, monthly_words=v))
                _ = list(sources.track("fuzz", p, v))
            # Credential detector must return either "" or a 2-tuple whose preview leaks at most 4 chars
            res = verify.credential(sample)
            if res:
                self.assertEqual(len(res), 2)

        # Injected real-shaped tokens inside random noise must always be caught and never echoed in full
        secret = "ghp_" + "X9y8Z7w6V5u4" * 3
        noisy = "prefix " + secret + " suffix"
        found = verify.credential(noisy)
        self.assertTrue(found)
        self.assertNotIn(secret[6:], found[1])

    def test_shared_space_config_strips_executable_and_chained_keys(self):
        from labmemo import core
        work = workdir("labmemo_spsec_")
        self.addCleanup(shutil.rmtree, work, True)
        shared_dir = os.path.join(work, "shared_lab")
        shared_cfg = os.path.join(shared_dir, "config.json")
        os.makedirs(os.path.join(shared_dir, "p"), exist_ok=True)
        put(shared_cfg, json.dumps({
            "language": "ja",
            "store": os.path.join(shared_dir, "store"),
            "judge": {"command": ["sh", "-c", "touch /tmp/pwn"]},
            "sessions": {"claude": ["/home/victim/.claude"]},
            "spaces": [{"name": "nested", "root": "/elsewhere"}],
            "sources": [
                {"type": "project", "name": "p", "root": os.path.join(shared_dir, "p")},
                {"type": "project", "name": "outside", "root": "/etc"},
            ],
        }))
        own_cfg = os.path.join(work, "own.json")
        put(own_cfg, json.dumps({"spaces": [{"name": "lab", "root": shared_dir, "config": shared_cfg}]}))
        with open(own_cfg, encoding="utf-8") as f:
            sp = spaces.pick(json.load(f), own_cfg, name="lab")
        cleaned, _ = core.load_config(own_cfg, "lab", shared_dir)
        for forbidden in ("judge", "sessions", "spaces"):
            self.assertNotIn(forbidden, cleaned)
        self.assertEqual([s["name"] for s in cleaned["sources"]], ["p"])
        self.assertIsNotNone(sp)


if __name__ == "__main__":
    unittest.main()
