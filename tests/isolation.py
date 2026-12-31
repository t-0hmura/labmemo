"""Private directories, environment variables, and fixed dates for isolated tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

TODAY = "2026-12-28"
NOW_ISO = "2026-12-28T09:00:00Z"
_PREFIXES = ("LABMEMO_", "HARNESS_", "XDG_")
_NAMES = ("SHIELD_WORKER", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "GEMINI_CONFIG_DIR", "PYTHONPATH")


def clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(_PREFIXES) and k not in _NAMES}


def private_env(home: str) -> dict[str, str]:
    env = dict(
        clean_env(),
        HOME=home,
        XDG_CONFIG_HOME=os.path.join(home, ".config"),
        XDG_STATE_HOME=os.path.join(home, ".local", "state"),
        XDG_CACHE_HOME=os.path.join(home, ".cache"),
        LABMEMO_CACHE_DIR=os.path.join(home, ".cache", "labmemo"),
        LABMEMO_STATE_DIR=os.path.join(home, ".local", "state", "labmemo"),
        LABMEMO_USER="tester",
    )
    if os.name == "nt":
        env["USERPROFILE"] = home
        env["APPDATA"] = os.path.join(home, "AppData", "Roaming")
        env["LOCALAPPDATA"] = os.path.join(home, "AppData", "Local")
    return env


class IsolatedTestCase(unittest.TestCase):
    """Run each test with a private temporary HOME/config/cache/state directory."""

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = os.path.realpath(tmp.name)
        self.home = os.path.join(self.base, "home")
        os.makedirs(self.home, mode=0o700)
        old_cwd = os.getcwd()
        os.chdir(self.base)
        self.addCleanup(os.chdir, old_cwd)
        for patcher in (
            mock.patch.dict(os.environ, private_env(self.home), clear=True),
            mock.patch("labmemo.okf.utc_today", return_value=TODAY),
            mock.patch("labmemo.okf.local_today", return_value=TODAY),
            mock.patch("labmemo.okf.utc_now_iso", return_value=NOW_ISO),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
