"""Regression tests for operational reliability fixes:
1. NFS-safe atomic mkdir bundle lock with bounded timeout and stale lock recovery.
2. Single-lock acquisition per write operation (no double-lock gap before append_log).
3. Local-timezone dates for human-facing logs/rules while keeping UTC RFC3339 frontmatter.
4. Stripping client <task-notification> / <system-reminder> XML from prompt hooks and compaction restore.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import socket
import time
import unittest
from pathlib import Path
from unittest import mock

from labmemo import config as cfg_mod
from labmemo import okf as okf_mod
from labmemo.config import ConfigError, load_config, locked_bundle
from labmemo.hook import build_prompt_context, build_start_context
from labmemo.okf import (
    append_log,
    append_rule,
    format_conflict_body,
    format_decision_body,
    init_bundle,
    init_project,
    resolve_conflict,
    retract_concept,
    write_concept,
)
from tests.isolation import IsolatedTestCase


class TestOperationalReliabilityFixes(IsolatedTestCase):
    def _make_bundle(self) -> Path:
        b = Path(self.base) / "bundle"
        init_bundle(b, title="Ops Test", language="en")
        init_project(b, "alpha", language="en")
        return b

    def test_locked_bundle_timeout_when_held_by_alive_owner(self) -> None:
        b = self._make_bundle()
        lock_dir = b / ".labmemo.lock.d"
        lock_dir.mkdir()
        (lock_dir / "owner.json").write_text(
            json.dumps({"host": socket.gethostname(), "pid": os.getpid(), "token": "foreign", "acquired_at": time.time()}),
            encoding="utf-8",
        )
        t0 = time.monotonic()
        with self.assertRaises(ConfigError) as ctx:
            with locked_bundle(b, timeout=0.25, stale_seconds=0.1):
                pass
        elapsed = time.monotonic() - t0
        self.assertGreaterEqual(elapsed, 0.2)
        self.assertLess(elapsed, 2.0)
        self.assertIn("Timed out", str(ctx.exception))
        # Must NOT have reaped an alive same-host owner even though stale_seconds=0.1
        self.assertTrue(lock_dir.is_dir())

    def test_locked_bundle_reaps_dead_same_host_owner(self) -> None:
        b = self._make_bundle()
        lock_dir = b / ".labmemo.lock.d"
        lock_dir.mkdir()
        (lock_dir / "owner.json").write_text(
            json.dumps({"host": socket.gethostname(), "pid": 99999999, "token": "dead", "acquired_at": time.time() - 30}),
            encoding="utf-8",
        )
        old = time.time() - 5.0
        os.utime(lock_dir, (old, old))
        with mock.patch.object(cfg_mod, "_pid_alive", return_value=False):
            with locked_bundle(b, timeout=1.0, stale_seconds=300.0):
                self.assertTrue(lock_dir.is_dir())
                owner = json.loads((lock_dir / "owner.json").read_text(encoding="utf-8"))
                self.assertEqual(owner["pid"], os.getpid())
        self.assertFalse(lock_dir.exists())

    def test_locked_bundle_reaps_expired_foreign_host_owner(self) -> None:
        b = self._make_bundle()
        lock_dir = b / ".labmemo.lock.d"
        lock_dir.mkdir()
        (lock_dir / "owner.json").write_text(
            json.dumps({"host": "other-host.invalid", "pid": 12345, "token": "other", "acquired_at": time.time() - 600}),
            encoding="utf-8",
        )
        old = time.time() - 10.0
        os.utime(lock_dir, (old, old))
        with locked_bundle(b, timeout=1.0, stale_seconds=1.0):
            owner = json.loads((lock_dir / "owner.json").read_text(encoding="utf-8"))
            self.assertEqual(owner["host"], socket.gethostname())
        self.assertFalse(lock_dir.exists())

    def test_locked_bundle_parallel_writes_no_loss(self) -> None:
        b = self._make_bundle()
        log_p = b / "projects" / "alpha" / "log.md"

        # Run real multi-process contention against the same bundle lock
        import subprocess
        import sys

        script = (
            "import sys; from pathlib import Path; "
            "from labmemo.okf import append_log; "
            "b = Path(sys.argv[1]); i = int(sys.argv[2]); "
            "append_log(b / 'projects' / 'alpha' / 'log.md', b, 'Note', f'mp-entry-{i:02d}')"
        )
        env = dict(os.environ, PYTHONPATH=str(Path(cfg_mod.__file__).resolve().parents[1]))
        procs = [
            subprocess.Popen([sys.executable, "-c", script, str(b), str(i)], env=env)
            for i in range(12)
        ]
        rcs = [p.wait(timeout=30) for p in procs]
        self.assertEqual(rcs, [0] * 12)
        text = log_p.read_text(encoding="utf-8")
        for i in range(12):
            self.assertIn(f"mp-entry-{i:02d}", text)
        self.assertFalse((b / ".labmemo.lock.d").exists())

    def test_single_lock_per_record_operation(self) -> None:
        b = self._make_bundle()
        real_mkdir = os.mkdir
        lock_acquires = 0

        def counting_mkdir(path, *args, **kwargs):
            nonlocal lock_acquires
            if Path(path).name == ".labmemo.lock.d":
                lock_acquires += 1
            return real_mkdir(path, *args, **kwargs)

        with mock.patch("labmemo.config.os.mkdir", side_effect=counting_mkdir):
            lock_acquires = 0
            append_rule(b, "Use deterministic seeds", project="alpha", label="Seeds")
            self.assertEqual(lock_acquires, 1)

            lock_acquires = 0
            dec = write_concept(
                b,
                concept_type="Decision",
                title="Use water solvent",
                body=format_decision_body("Use water solvent"),
                project="alpha",
                topic="conditions",
            )
            self.assertEqual(lock_acquires, 1)

            lock_acquires = 0
            conf = write_concept(
                b,
                concept_type="Conflict",
                title="Solvent conflict",
                body=format_conflict_body("Conflicting solvent", ours="Water", theirs="Ethanol"),
                project="alpha",
            )
            self.assertEqual(lock_acquires, 1)

            lock_acquires = 0
            resolve_conflict(b, str(conf.relative_to(b)), "Agreed on water", merged_into=str(dec.relative_to(b)), project="alpha")
            self.assertEqual(lock_acquires, 1)

            lock_acquires = 0
            retract_concept(b, str(dec.relative_to(b)), "No longer needed", project="alpha")
            self.assertEqual(lock_acquires, 1)

    def test_local_today_used_for_logs_and_rules_while_frontmatter_stays_utc(self) -> None:
        b = self._make_bundle()
        # Simulate JST 2026-12-29 01:00 (UTC 2026-12-28 16:00)
        with (
            mock.patch("labmemo.okf.local_today", return_value="2026-12-29"),
            mock.patch("labmemo.okf.utc_today", return_value="2026-12-28"),
            mock.patch("labmemo.okf.utc_now_iso", return_value="2026-12-28T16:00:00Z"),
        ):
            rule_p = append_rule(b, "Check local date", project="alpha", label="TZ")
            dec_p = write_concept(
                b,
                concept_type="Decision",
                title="Timezone check",
                body=format_decision_body("Timezone check"),
                project="alpha",
                topic="tz",
            )
        self.assertIn("(2026-12-29)", rule_p.read_text(encoding="utf-8"))
        self.assertIn("2026-12-28T16:00:00Z", dec_p.read_text(encoding="utf-8"))
        log_txt = (b / "projects" / "alpha" / "log.md").read_text(encoding="utf-8")
        self.assertIn("## 2026-12-29", log_txt)

    def test_hook_strips_task_notifications_on_record_match_and_read(self) -> None:
        b = Path(self.home) / ".labmemo"
        init_bundle(b, title="Hook Test", language="en")
        init_project(b, "alpha", language="en")
        cfg = load_config(cwd=str(self.base))
        sid = "sess-notif-test"

        # 1. Pure <task-notification> mentioning project name must NOT trigger mention hook or create turns/
        notif = (
            "<task-notification>\n"
            "<task-id>b123</task-id>\n"
            "<status>completed</status>\n"
            "<summary>Background job for alpha finished</summary>\n"
            "</task-notification>"
        )
        out = build_prompt_context({"session_id": sid, "cwd": str(self.base), "prompt": notif}, cwd=str(self.base))
        self.assertEqual(out, "")
        self.assertFalse((cfg.state_dir / "turns").exists())

        # 2. Mixed notification + real user text still matches project mention without writing turns/
        mixed = f"{notif}\nPlease check alpha results now."
        out2 = build_prompt_context({"session_id": sid, "cwd": str(self.base), "prompt": mixed}, cwd=str(self.base))
        self.assertIn("[labmemo] project: alpha", out2)
        self.assertFalse((cfg.state_dir / "turns").exists())

        # 3. Pre-existing legacy turns/ directory (or symlink) is cleaned on start without traversing symlinks
        legacy_dir = cfg.state_dir / "turns"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / f"{sid}.jsonl").write_text('{"ts":"12/29 03:00","prompt":"legacy"}\n', encoding="utf-8")
        build_start_context({"session_id": sid, "cwd": str(self.base), "source": "startup"}, cwd=str(self.base))
        self.assertFalse(legacy_dir.exists())

        outside_dir = Path(self.base) / "keep_outside"
        outside_dir.mkdir()
        keep_file = outside_dir / "precious.txt"
        keep_file.write_text("do not delete\n", encoding="utf-8")
        try:
            os.symlink(outside_dir, legacy_dir)
        except OSError:
            return
        build_start_context({"session_id": sid, "cwd": str(self.base), "source": "startup"}, cwd=str(self.base))
        self.assertFalse(legacy_dir.is_symlink())
        self.assertTrue(keep_file.is_file())


class TestLocalTodayFunction(unittest.TestCase):
    def test_local_today_respects_local_timezone_across_utc_midnight(self) -> None:
        real_datetime = dt.datetime
        jst = dt.timezone(dt.timedelta(hours=9))
        fake_utc_now = real_datetime(2026, 12, 28, 16, 5, 0, tzinfo=dt.timezone.utc)

        class _FakeDateTime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is None:
                    return cls(2026, 12, 29, 1, 5, 0)
                converted = fake_utc_now.astimezone(tz)
                return cls(
                    converted.year,
                    converted.month,
                    converted.day,
                    converted.hour,
                    converted.minute,
                    converted.second,
                    converted.microsecond,
                    tzinfo=converted.tzinfo,
                )

            def astimezone(self, tz=None):
                target = jst if tz is None else tz
                base = real_datetime(
                    self.year,
                    self.month,
                    self.day,
                    self.hour,
                    self.minute,
                    self.second,
                    self.microsecond,
                    tzinfo=self.tzinfo or jst,
                )
                return base.astimezone(target)

        with mock.patch("labmemo.okf.dt.datetime", _FakeDateTime):
            self.assertEqual(okf_mod.utc_today(), "2026-12-28")
            self.assertEqual(okf_mod.local_today(), "2026-12-29")
            self.assertEqual(okf_mod.utc_now_iso(), "2026-12-28T16:05:00Z")
