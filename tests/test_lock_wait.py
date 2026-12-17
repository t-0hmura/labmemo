import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from research_mem import hook, store
from research_mem.store import locked_append

HOLD = """
import fcntl, sys, time
f = open(sys.argv[1], "a")
fcntl.lockf(f, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(30)
"""

HOLD_FLOCK = """
import fcntl, sys, time
f = open(sys.argv[1], "a")
fcntl.flock(f, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(30)
"""


class LockWait(unittest.TestCase):
    def test_default_lock_wait_retries_nonblocking_and_times_out(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "data")
            for operation, call in (("lockf", lambda: locked_append(path, "text")),
                                    ("flock", lambda: store.local_lock(path))):
                with (self.subTest(operation=operation),
                      mock.patch.object(store.fcntl, operation, side_effect=BlockingIOError(errno.EAGAIN, "busy")) as lock,
                      mock.patch.object(store.time, "monotonic", side_effect=[0, 0.01, 1000]),
                      mock.patch.object(store.time, "sleep")):
                    with self.assertRaises(TimeoutError):
                        call()
                    self.assertEqual(lock.call_count, 2)
                    self.assertTrue(lock.call_args.args[1] & store.fcntl.LOCK_NB)

    def test_bounded_wait_gives_up_while_another_process_holds_the_lock(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "usage.jsonl")
            holder = subprocess.Popen([sys.executable, "-c", HOLD, os.path.join(d, ".usage.jsonl.lock")],
                                      stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(holder.stdout.readline().strip(), "held")
                start = time.monotonic()
                with self.assertRaises(TimeoutError):
                    locked_append(path, "x\n", wait=0.3)
                self.assertLess(time.monotonic() - start, 5)
                self.assertFalse(os.path.exists(path) and os.path.getsize(path))
            finally:
                holder.kill()
                holder.wait()
            locked_append(path, "y\n", wait=0.3)
            with open(path) as f:
                self.assertEqual(f.read(), "y\n")

    def test_scene_log_write_does_not_wait_forever_for_a_held_lock(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "scene_log.tsv")
            open(path, "w").close()
            holder = subprocess.Popen([sys.executable, "-c", HOLD_FLOCK, path], stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(holder.stdout.readline().strip(), "held")
                fake = SimpleNamespace(_pending_log=(path, ["row\n"]))
                start = time.monotonic()
                hook.Hook.flush_log(fake, detach=False)
                self.assertLess(time.monotonic() - start, 5)
            finally:
                holder.kill()
                holder.wait()
            with open(path, encoding="utf-8") as f:
                self.assertTrue(f.read().endswith("row\n"))

    @unittest.skipUnless(hasattr(os, "fork"), "requires POSIX fork")
    def test_detached_writers_are_capped_and_reuse_slots_after_exit(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "scene_log.tsv")
            read_fd, write_fd = os.pipe()
            children = []
            fork = os.fork

            def track_fork():
                pid = fork()
                if pid:
                    children.append(pid)
                return pid

            def launch():                                   # a child waits in the index refresh until released
                hook.Hook.flush_log(SimpleNamespace(_pending_log=(path, ["row\n"]), layers=True, want_refresh=True))

            try:
                with (mock.patch.object(hook, "private_local_dir", return_value=Path(d)),
                      mock.patch.object(hook, "MAX_LOG_WRITERS", 2), mock.patch.object(hook.os, "fork", track_fork),
                      mock.patch.object(hook.selector, "index", lambda hk: os.read(read_fd, 1))):
                    for _ in range(6):
                        launch()
                    self.assertEqual(len(children), 2)
                    os.write(write_fd, b"xx")
                    for pid in children:
                        os.waitpid(pid, 0)
                    children.clear()
                    launch()
                    self.assertEqual(len(children), 1)
            finally:
                os.write(write_fd, b"x" * len(children))
                for pid in children:
                    os.waitpid(pid, 0)
                os.close(write_fd)
                os.close(read_fd)


if __name__ == "__main__":
    unittest.main()
