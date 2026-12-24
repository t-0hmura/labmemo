"""Tests for the checks of ``scripts/verify.py`` on inputs that must fail."""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from unittest import mock

from isolation import IsolatedTestCase

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_verify():
    spec = importlib.util.spec_from_file_location("verify", os.path.join(REPO_ROOT, "scripts", "verify.py"))
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "path", list(sys.path)):
        spec.loader.exec_module(module)
    return module


class VerifyScriptTests(IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.verify = _load_verify()
        self.tree = os.path.join(self.base, "tree")
        self.errors: list[str] = []

    def _write(self, rel: str, content: str) -> None:
        path = os.path.join(self.tree, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)

    def test_leak_scan_covers_workflows_scripts_and_private_patterns(self) -> None:
        self._write(".github/workflows/ci.yml", "run: ls /home/" + "someone/work\n")
        self._write("scripts/tool.py", "HOST = 'cluster-login-7'\n")
        self._write("docs/guide.md", "Example home: /home/alice/work\n")
        with mock.patch.dict(os.environ, LABMEMO_LEAK_PATTERNS="cluster-login\\d*\n"):
            self.assertEqual(self.verify.check_leaks(self.tree, self.errors), 1)
        self.assertEqual(len(self.errors), 2, self.errors)
        self.assertIn(".github/workflows/ci.yml", self.errors[0])
        self.assertTrue(self.errors[1].startswith("scripts/tool.py:1:"))
        self.assertNotIn("cluster-login", self.errors[1])

    def test_quick_start_without_join_is_reported(self) -> None:
        solo = "```bash\nlabmemo init\nlabmemo project add ~/work/solubility-qsar\n```\n"
        maintainer = (
            "```bash\nlabmemo init --shared /shared/chem-lab\n"
            "labmemo --space chem-lab project add /shared/chem-lab/mol-prep\n```\n"
        )
        member = "```bash\nlabmemo join /shared/chem-lab\n```\n"
        self._write("README.md", solo + maintainer + member)
        os.symlink(os.path.join(REPO_ROOT, "src"), os.path.join(self.tree, "src"))
        bin_dir = self.verify.write_launcher(os.path.join(self.base, "bin"))
        with mock.patch.object(self.verify, "QUICK_START_DOCS", ("README.md",)):
            self.verify.check_quick_starts(self.tree, self.base, bin_dir, self.errors)
        self.assertIn("Unknown space: 'chem-lab'", self.errors[0])

    def test_changed_client_profile_mode_is_reported(self) -> None:
        home = self.verify._new_home(os.path.join(self.base, "user"))
        env = self.verify._user_env(home, "/usr/bin")
        self.verify._run_command("chmod 664 ~/.claude/settings.json", "setup", env, [home], self.errors)
        self.assertEqual(len(self.errors), 1, self.errors)
        self.assertIn("from 0600 to 0664", self.errors[0])

    def test_pinned_readme_has_no_relative_target(self) -> None:
        text = (
            '[![License](https://example.org/b.svg)](LICENSE) [docs/guide.md](docs/guide.md#setup) <img src="docs/a.svg">'
            " [site](https://example.org/docs/guide.md)"
        )
        repo = "https://github.com/example/labmemo"
        pinned = self.verify.pin_readme_links(text, repo, "v0.2.0")
        self.assertEqual(self.verify._link_targets(pinned), [])
        self.assertIn(f"]({repo}/blob/v0.2.0/LICENSE)", pinned)
        self.assertIn(f"[docs/guide.md]({repo}/blob/v0.2.0/docs/guide.md#setup)", pinned)
        self.assertIn('src="https://raw.githubusercontent.com/example/labmemo/v0.2.0/docs/a.svg"', pinned)
        self.assertTrue(pinned.endswith("[site](https://example.org/docs/guide.md)"))


if __name__ == "__main__":
    unittest.main()
