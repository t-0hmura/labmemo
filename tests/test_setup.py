import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from research_mem import setup
from research_mem.cli import main


USER_HOOK = {"matcher": "Read", "hooks": [{"type": "command", "command": "user-hook"}]}


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.claude = self.home / "claude override"
        self.codex = self.home / "codex override"
        self.config = self.home / "memo tree.json"
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "PATH": str(self.bin),
                                                  "CLAUDE_CONFIG_DIR": str(self.claude),
                                                  "CODEX_HOME": str(self.codex)}, clear=True))

    def snapshot(self):
        return {p.relative_to(self.home): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                for p in [self.home, *self.home.rglob("*")]}

    def run_cli(self, *args):
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            code = main(["setup", *args])
        self.assertEqual(code, 0, stderr.getvalue())
        return stdout.getvalue()

    def seed(self, path):
        path.parent.mkdir(parents=True)
        raw = json.dumps({"hooks": {"PreToolUse": [USER_HOOK]}, "description": "keep me"})
        path.write_text(raw, encoding="utf-8")
        return raw

    def test_manual_hooks_match_setup_in_both_languages(self):
        docs = Path(__file__).resolve().parents[1] / "docs"
        for filename in ("setup.md", "setup.ja.md"):
            text = (docs / filename).read_text(encoding="utf-8")
            examples = [json.loads(block.split("```", 1)[0]) for block in text.split("```json\n")[1:]]
            for client in ("claude", "codex", "agy"):
                with self.subTest(filename=filename, client=client):
                    command = "research-mem hook " + client
                    expected = (setup._agy_hooks(filename, None, command) if client == "agy" else
                                setup._hooks(filename, None, client, command))
                    self.assertIn(json.loads(expected), examples)

    def test_setup_preview_prints_apply_command_and_exits_zero(self):
        self.config.write_text('{"language": "ja"}', encoding="utf-8")
        before = self.snapshot()
        for client in ("claude", "codex", "agy"):
            with self.subTest(client=client):
                self.assertEqual(self.run_cli(client).splitlines()[-1],
                                 f"No changes applied. To apply them, run research-mem setup {client} --apply")
                self.assertEqual(self.run_cli(client, "--config", str(self.config)).splitlines()[-1],
                                 f"変更は未適用です。適用するには research-mem setup {client} --apply"
                                 f" --config '{self.config}' を実行してください。")
        self.assertEqual(self.snapshot(), before)

    def test_codex_plan_and_two_applies_keep_user_settings(self):
        hooks = self.codex / "hooks.json"
        hooks_original = self.seed(hooks)
        config = self.codex / "config.toml"
        toml_original = '# keep this comment\nmodel = "example"\n[features]\nfast_mode = true\n[mcp_servers.custom]\ncommand = "custom"\n'
        config.write_text(toml_original, encoding="utf-8")
        args = ("codex", "--config", str(self.config))
        before = self.snapshot()
        plan = self.run_cli(*args)
        self.assertEqual(self.snapshot(), before)
        self.assertIn(str(hooks), plan)
        self.assertIn(str(config), plan)
        self.run_cli(*args, "--apply")
        config_text = config.read_text(encoding="utf-8")
        config_data = tomllib.loads(config_text)
        self.assertIn("# keep this comment", config_text)
        self.assertEqual(config_data["features"], {"fast_mode": True, "hooks": True})
        self.assertEqual(config_data["mcp_servers"], {"custom": {"command": "custom"}})    # no MCP server is added
        data = json.loads(hooks.read_text(encoding="utf-8"))
        self.assertEqual(data["description"], "keep me")
        self.assertEqual(data["hooks"]["PreToolUse"][0], USER_HOOK)
        self.assertEqual(set(data["hooks"]), {"PreToolUse", "SessionStart", "UserPromptSubmit"})
        self.assertEqual(data["hooks"]["PreToolUse"][1]["matcher"], "Bash|exec_command|apply_patch")
        for event in ("SessionStart", "UserPromptSubmit"):      # Codex shortens context over its default limit
            self.assertEqual(data["hooks"][event][0]["hooks"][0]["additionalContextLimit"], 8000)
        self.assertNotIn("additionalContextLimit", data["hooks"]["PreToolUse"][1]["hooks"][0])
        self.assertIn("--config '" + str(self.config) + "' hook codex", data["hooks"]["PreToolUse"][1]["hooks"][0]["command"])
        self.assertEqual(hooks.with_suffix(".json.bak").read_text(encoding="utf-8"), hooks_original)
        self.assertEqual(config.with_suffix(".toml.bak").read_text(encoding="utf-8"), toml_original)
        self.assertIn("# research-mem", (self.codex / "skills/research-mem/SKILL.md").read_text(encoding="utf-8"))
        applied = self.snapshot()
        self.run_cli(*args, "--apply")
        self.assertEqual(self.snapshot(), applied)

    def test_claude_two_applies_register_once_and_keep_user_hook(self):
        settings = self.claude / "settings.json"
        original = self.seed(settings)
        mcp = self.claude / ".claude.json"
        mcp_original = '{"mcpServers":{"custom":{"command":"custom"},"research-mem":{"command":"old"}}}'
        mcp.write_text(mcp_original, encoding="utf-8")
        args = ("claude", "--config", str(self.config), "--apply")
        self.assertIn("claude mcp remove --scope user research-mem", self.run_cli(*args))      # an earlier setup's server
        self.assertEqual(mcp.read_text(encoding="utf-8"), mcp_original)                    # is named, not touched
        data = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(data["hooks"]["PreToolUse"][0], USER_HOOK)
        self.assertEqual(set(data["hooks"]), {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                                              "PostToolUseFailure", "PreCompact", "Stop"})
        self.assertEqual(data["hooks"]["PostToolUseFailure"][0]["matcher"], data["hooks"]["PreToolUse"][-1]["matcher"])
        self.assertNotIn("AskUserQuestion", data["hooks"]["PreToolUse"][1]["matcher"])   # a question is seen after it
        self.assertEqual(data["hooks"]["PostToolUse"][0]["matcher"], "AskUserQuestion")
        self.assertEqual(settings.with_suffix(".json.bak").read_text(encoding="utf-8"), original)
        self.assertTrue((self.claude / "skills/research-mem/SKILL.md").is_file())
        applied = self.snapshot()
        self.run_cli(*args)
        self.assertEqual(self.snapshot(), applied)

    def test_an_earlier_setups_matcher_is_updated_in_place(self):
        settings = self.claude / "settings.json"
        self.run_cli("claude", "--config", str(self.config), "--apply")
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["hooks"]["PreToolUse"][0]["matcher"] = "Bash|Read|Edit|Write|NotebookEdit|Agent"
        settings.write_text(json.dumps(data), encoding="utf-8")
        self.run_cli("claude", "--config", str(self.config), "--apply")
        data = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(len(data["hooks"]["PreToolUse"]), 1)
        self.assertIn("WebFetch", data["hooks"]["PreToolUse"][0]["matcher"])

    def test_default_client_directories_and_missing_claude(self):
        del os.environ["CLAUDE_CONFIG_DIR"]
        del os.environ["CODEX_HOME"]
        before = self.snapshot()
        self.assertIn("hook entries", self.run_cli("claude"))
        self.assertEqual(self.snapshot(), before)
        self.run_cli("claude", "--apply")
        self.run_cli("codex", "--apply")
        self.assertTrue((self.home / ".claude/settings.json").is_file())
        self.assertFalse((self.home / ".claude.json").exists())
        self.assertTrue((self.home / ".codex/config.toml").is_file())

    def test_codex_context_limit_is_added_to_an_earlier_setup_and_a_user_value_is_kept(self):
        args = ("codex", "--config", str(self.config))
        self.run_cli(*args, "--apply")
        hooks = self.codex / "hooks.json"
        data = json.loads(hooks.read_text(encoding="utf-8"))
        del data["hooks"]["SessionStart"][0]["hooks"][0]["additionalContextLimit"]      # written by an earlier version
        data["hooks"]["UserPromptSubmit"][0]["hooks"][0]["additionalContextLimit"] = 3000
        hooks.write_text(json.dumps(data), encoding="utf-8")
        self.run_cli(*args, "--apply")
        data = json.loads(hooks.read_text(encoding="utf-8"))
        self.assertEqual(len(data["hooks"]["SessionStart"]), 1)
        self.assertEqual(data["hooks"]["SessionStart"][0]["hooks"][0]["additionalContextLimit"], 8000)
        self.assertEqual(data["hooks"]["UserPromptSubmit"][0]["hooks"][0]["additionalContextLimit"], 3000)
        applied = self.snapshot()
        self.run_cli(*args, "--apply")
        self.assertEqual(self.snapshot(), applied)

    def test_codex_can_enable_hooks_in_inline_or_dotted_config(self):
        self.codex.mkdir()
        config = self.codex / "config.toml"
        for original in ('features = { fast_mode = true }\nmcp_servers = { custom = { command = "custom" } }',
                         "features.hooks = false\nfeatures.fast_mode = true"):
            with self.subTest(original=original):
                config.write_text(original, encoding="utf-8")
                self.run_cli("codex", "--apply")
                data = tomllib.loads(config.read_text(encoding="utf-8"))
                self.assertEqual(data["features"], {"fast_mode": True, "hooks": True})
                self.assertNotIn("research-mem", data.get("mcp_servers", {}))
                if "custom" in original:
                    self.assertEqual(data["mcp_servers"]["custom"], {"command": "custom"})
