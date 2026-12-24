"""Private directories, environment variables and date for the test suite and ``scripts/verify.py``."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

TODAY = "2026-12-25"
_PREFIXES = ("LABMEMO_", "HARNESS_", "XDG_")
_NAMES = ("SHIELD_WORKER", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "GEMINI_CONFIG_DIR", "PYTHONPATH")


def clean_env() -> dict[str, str]:
    """Return the inherited environment without the variables that redirect labmemo or a client profile."""
    return {k: v for k, v in os.environ.items() if not k.startswith(_PREFIXES) and k not in _NAMES}


def private_env(home: str) -> dict[str, str]:
    """Return ``clean_env()`` with the home, state, cache and client-profile directories under ``home``."""
    return dict(
        clean_env(),
        HOME=home,
        XDG_CONFIG_HOME=os.path.join(home, ".config"),
        XDG_STATE_HOME=os.path.join(home, ".local", "state"),
        XDG_CACHE_HOME=os.path.join(home, ".cache"),
        LABMEMO_CACHE_DIR=os.path.join(home, ".cache", "labmemo"),
        CLAUDE_CONFIG_DIR=os.path.join(home, ".claude"),
        CODEX_HOME=os.path.join(home, ".codex"),
        GEMINI_CONFIG_DIR=os.path.join(home, ".gemini", "config"),
    )


class IsolatedTestCase(unittest.TestCase):
    """Give each test a temporary directory (``self.base``), a private environment and the date ``TODAY``."""

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = tmp.name
        home = os.path.join(self.base, "home")
        os.makedirs(home, mode=0o700)
        for patcher in (
            mock.patch.dict(os.environ, private_env(home), clear=True),
            mock.patch("labmemo.writer.today_iso", return_value=TODAY),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
