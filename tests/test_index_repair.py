"""A damaged reference index is removed and made again from the records."""

import os
import shutil
import sqlite3
import tempfile
import unittest

from helpers import harness_copy
from research_mem.core import Memory
from research_mem.index import RefIndex, damaged


class IndexRepairTest(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_w_")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "index_dir": os.path.join(self.work, "index"), "language": "ja",
                    "sources": [{"type": "harness", "home": self.root}]}
        ix = self.index()
        self.assertTrue(ix.refresh())
        self.path = ix.path
        self.rows = self.count(ix)
        ix.close()
        self.assertTrue(self.rows)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def index(self):
        return RefIndex(Memory(self.cfg, "test"))

    def count(self, ix):
        return ix.db.execute("SELECT count(*) FROM rec").fetchone()[0]

    def break_file(self):
        with open(self.path, "r+b") as f:
            f.write(b"this is not a database" + os.urandom(4096))

    def test_damaged_tells_a_broken_file_from_a_busy_one(self):
        self.assertTrue(damaged(sqlite3.DatabaseError("database disk image is malformed")))
        self.assertTrue(damaged(sqlite3.DatabaseError("file is not a database")))
        self.assertFalse(damaged(sqlite3.OperationalError("database is locked")))

    def test_synchronous_is_normal(self):
        ix = self.index()
        self.assertTrue(ix.open())
        self.assertEqual(1, ix.db.execute("PRAGMA synchronous").fetchone()[0])
        self.assertEqual("wal", ix.db.execute("PRAGMA journal_mode").fetchone()[0])
        ix.close()

    def test_open_discards_a_damaged_file(self):
        self.break_file()
        ix = self.index()
        self.assertFalse(ix.open())                       # this call works without references
        self.assertFalse(os.path.exists(self.path))
        ix.close()

    def test_refresh_makes_a_damaged_index_again(self):
        self.break_file()
        ix = self.index()
        self.assertTrue(ix.refresh())
        self.assertEqual(self.rows, self.count(ix))
        ix.close()

    def test_refresh_makes_an_index_again_when_it_breaks_between_calls(self):
        ix = self.index()
        self.assertTrue(ix.open())
        self.break_file()                                 # damaged while this connection is open
        self.assertIsNotNone(ix.refresh(force=True))
        self.assertEqual(self.rows, self.count(ix))
        ix.close()


if __name__ == "__main__":
    unittest.main()
