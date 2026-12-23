"""The rules of past incidents reach the first call even when there is no index yet."""

import os
import unittest

from labmemo.index import RefIndex
from test_premises import Base


class RulesWithoutIndex(Base):
    def setUp(self):
        super().setUp()
        self.file = os.path.join(self.root, "atlas", "run.py")
        self.other = os.path.join(self.root, "atlas", "other.py")
        for p in (self.file, self.other):
            open(p, "w").close()
        w = self.writer()
        w.incident("atlas", "wrong units", ["what happened"], affects="rg units%s none" % (":" if self.language == "en" else "："), rule="Write the unit.", on=[self.file])
        w.incident("atlas", "wrong folder", ["what happened"], affects="rg folder%s none" % (":" if self.language == "en" else "："), rule="Stay here.",
                   on=[os.path.dirname(self.file)])

    def test_the_file_rules_are_those_of_the_index(self):
        m = self.memory()
        m.config["index_dir"] = os.path.join(self.root, "none")
        ix = RefIndex(m)
        self.assertFalse(ix.open())
        got = ix.rules_at([self.file])
        self.assertEqual([r[0] for r in got], ["Write the unit."])
        self.assertEqual(ix.rules_at([self.other]), [])
        self.assertEqual(ix.rules_at([os.path.dirname(self.file)]), [])
        self.assertFalse(os.path.exists(ix.path))
        ix.refresh()
        self.addCleanup(ix.close)
        self.assertIn(got[0], ix.rules_at([self.file]))


class RulesWithoutIndexJa(RulesWithoutIndex):
    language = "ja"


if __name__ == "__main__":
    unittest.main()
