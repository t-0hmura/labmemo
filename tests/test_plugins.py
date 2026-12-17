import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import tomllib
import unittest

from research_mem import __version__
from research_mem.setup import WHEEL_SKILL, plugin_hooks


REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_HOOKS = {"claude": ("hooks/hooks.json", "CLAUDE_PLUGIN_ROOT"),
                "codex": ("hooks/codex.json", "PLUGIN_ROOT")}


class PluginTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = {"HOME": str(self.home), "PATH": str(self.bin)}
        self.launcher = REPO_ROOT / "bin/research-mem"

    def launch(self, command, *, input="", env=None):
        return subprocess.run(command, cwd=self.home, env=self.env if env is None else env,
                              input=input, text=True, capture_output=True, timeout=10)

    def test_plugin_manifests_and_marketplace(self):
        for client, (hooks, _) in PLUGIN_HOOKS.items():
            with self.subTest(client=client):
                manifest = json.loads((REPO_ROOT / f".{client}-plugin/plugin.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["name"], "research-mem")
                self.assertEqual(manifest["version"], __version__)
                self.assertTrue(manifest["description"])
                skills = REPO_ROOT / manifest.get("skills", "skills")
                self.assertTrue((skills / "research-mem/SKILL.md").is_file())
                self.assertEqual(manifest.get("hooks", "./hooks/hooks.json"), "./" + hooks)

        marketplace = json.loads((REPO_ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(marketplace["name"], "research-mem")
        self.assertTrue(marketplace["owner"]["name"])
        entry, = marketplace["plugins"]
        self.assertEqual(entry["name"], "research-mem")
        self.assertEqual((REPO_ROOT / entry["source"]).resolve(), REPO_ROOT)
        codex = json.loads((REPO_ROOT / ".agents/plugins/marketplace.json").read_text(encoding="utf-8"))
        entry, = codex["plugins"]
        self.assertEqual((codex["name"], entry["name"]), ("research-mem", "research-mem"))
        self.assertEqual((REPO_ROOT / entry["source"]["path"]).resolve(), REPO_ROOT)
        self.assertEqual(set(entry["policy"]), {"installation", "authentication"})
        self.assertTrue(entry["category"])

    def test_package_version_matches_cli(self):
        project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(project["project"]["version"], __version__)

    def test_wheel_data_uses_the_bundled_skill(self):
        project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        data_files = project["tool"]["setuptools"]["data-files"]
        self.assertEqual(data_files[str(Path(WHEEL_SKILL).parent)], ["skills/research-mem/SKILL.md"])

    def test_bundled_hooks_match_setup_and_resolve_to_the_launcher(self):
        for client, (file, variable) in PLUGIN_HOOKS.items():
            with self.subTest(client=client):
                raw = (REPO_ROOT / file).read_bytes()
                self.assertEqual(raw, plugin_hooks(client))
                for groups in json.loads(raw)["hooks"].values():
                    for group in groups:
                        for handler in group["hooks"]:
                            exe, *args = shlex.split(handler["command"])
                            self.assertEqual(args, ["hook", client])
                            resolved = Path(exe.replace("${" + variable + "}", str(REPO_ROOT)))
                            self.assertEqual(resolved, self.launcher)
                            self.assertTrue(resolved.is_file())
                            self.assertTrue(os.access(resolved, os.X_OK))

    def test_launcher_finds_a_suitable_python_and_runs_without_an_install(self):
        older = self.bin / "python3.13"
        older.write_text("#!/bin/sh\nprintf 'too old\\n'\nexit 1\n", encoding="utf-8")
        older.chmod(0o755)
        (self.bin / "python3").symlink_to(sys.executable)
        version = self.launch([str(self.launcher), "--version"])
        self.assertEqual((version.returncode, version.stdout, version.stderr), (0, f"research-mem {__version__}\n", ""))

    def test_launcher_without_python_is_silent_for_hooks_and_explains_for_cli(self):
        self.env["PATH"] = ""
        hook = self.launch([str(self.launcher), "hook", "claude"], input="{}")
        self.assertEqual((hook.returncode, hook.stdout, hook.stderr), (0, "", ""))
        cli = self.launch([str(self.launcher), "--version"])
        self.assertNotEqual(cli.returncode, 0)
        self.assertEqual(cli.stdout, "")
        self.assertEqual(cli.stderr, "research-mem: Python 3.11 or later was not found. Put it on PATH or set RESEARCH_MEM_PYTHON to its path.\n")
        named = self.launch([str(self.launcher), "--version"], env=dict(self.env, RESEARCH_MEM_PYTHON=sys.executable))
        self.assertEqual((named.returncode, named.stdout), (0, f"research-mem {__version__}\n"))

    def test_bundled_hooks_without_config_are_silent_and_write_nothing(self):
        (self.bin / "python3.11").symlink_to(sys.executable)
        plugin_link = self.home / "plugin with spaces"
        plugin_link.symlink_to(REPO_ROOT, target_is_directory=True)
        for file, variable in PLUGIN_HOOKS.values():
            command = json.loads((REPO_ROOT / file).read_bytes())["hooks"]["SessionStart"][0]["hooks"][0]["command"]
            env = dict(self.env, **{variable: str(plugin_link)})
            with self.subTest(file=file):
                result = self.launch(["/bin/sh", "-c", command], env=env,
                                     input='{"hook_event_name":"SessionStart","source":"startup"}')
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
                self.assertEqual(set(self.home.iterdir()), {self.bin, plugin_link})

    def test_launcher_passes_configured_hooks_through(self):
        (self.bin / "python3.11").symlink_to(sys.executable)
        rules = self.home / "rules.md"
        rules.write_text("## Compact Instructions\nRetain the project constraints.\n", encoding="utf-8")
        config = self.home / "plugin config.json"
        config.write_text(json.dumps({"core_rules": str(rules)}), encoding="utf-8")
        env = dict(self.env, RESEARCH_MEM_CONFIG="~/plugin config.json")
        hook = self.launch([str(self.launcher), "hook", "claude"], env=env,
                           input='{"hook_event_name":"PreCompact"}')
        self.assertEqual(hook.returncode, 0, hook.stderr)
        self.assertIn("Retain the project constraints.", hook.stdout)
