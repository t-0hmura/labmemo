"""Several processes writing at once: records and reviews stay whole."""

import multiprocessing
import os
import shutil
import tempfile
import unittest

from helpers import harness_copy
from research_mem.core import Memory
from research_mem.store import REVIEW_LINE, Store, locked_append

N, EACH = 6, 25


def _append(path, k):
    for i in range(EACH):
        locked_append(path, ("%d-%d " % (k, i)) + "x" * 3000 + "\n", "# head\n")


def _record(cfg, k):
    m = Memory(cfg, "test")
    for i in range(5):
        m.record("alpha", "knowhow", "tip %d-%d" % (k, i), "body %d-%d" % (k, i), key="tip-%d-%d" % (k, i))
        m.search("restraint")


def _review(root, rid, k):
    s = Store(root)
    for i in range(EACH):
        s.review(rid, "trial", "project", "r%d" % k, "note %d-%d" % (k, i))


class Concurrency(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_w_")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [{"type": "harness", "home": self.root}]}

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def run_all(self, target, args):
        ps = [multiprocessing.Process(target=target, args=args(k)) for k in range(N)]
        for p in ps:
            p.start()
        for p in ps:
            p.join(60)
            self.assertEqual(p.exitcode, 0)

    def test_locked_append_lines_stay_whole(self):
        path = os.path.join(self.work, "log.txt")
        self.run_all(_append, lambda k: (path, k))
        with open(path, encoding="utf-8") as f:
            lines = f.read().split("\n")
        self.assertEqual(lines[0], "# head")
        body = [l for l in lines[1:] if l]
        self.assertEqual(len(body), N * EACH)
        self.assertTrue(all(l.endswith("x" * 3000) and len(l.split(" ")) == 2 for l in body))

    def test_records_from_many_processes(self):
        self.run_all(_record, lambda k: (self.cfg, k))
        m = Memory(self.cfg, "test")
        m.refresh()
        tips = [r for r in m.records.values() if r.get("store")]
        self.assertEqual(len(tips), N * 5)
        self.assertEqual(m.problems, [])

    def test_reviews_from_many_processes(self):
        m = Memory(self.cfg, "test")
        rid = m.record("alpha", "rule", "a rule", "body")["id"]
        store = os.path.join(self.work, "store")
        self.run_all(_review, lambda k: (store, rid, k))
        with open(os.path.join(store, "reviews.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(text.count("# research-mem"), 1)       # one header, in the language of the process that wrote it
        self.assertEqual(len([l for l in text.split("\n") if REVIEW_LINE.match(l)]), N * EACH)


if __name__ == "__main__":
    unittest.main()
