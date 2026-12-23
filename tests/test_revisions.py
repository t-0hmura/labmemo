"""--if-revision: a write that rests on what was read is refused once those decisions changed."""

import contextlib
import io
import os
import unittest
from unittest import mock

from labmemo import cli, writer
from test_premises import Base


class Revisions(Base):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--config", self.config, *args])
        return code, out.getvalue(), err.getvalue()

    def record(self, *args):
        return self.run_cli("record", *args)

    def revision(self, rid):
        return self.memory().read([rid], full=True)["records"][0]["revision"]

    def setUp(self):
        super().setUp()
        self.assertEqual(self.record("decide", "atlas", "use method alpha", "go with alpha")[0], 0)
        self.rev = self.revision("atlas:D1")

    def edit(self, old, new, project="atlas", keep_time=False):
        path = os.path.join(self.root, project, "DECISIONS.md")
        st = os.stat(path)
        text = self.text(project)
        self.assertIn(old, text)
        self.put(project, "DECISIONS.md", text.replace(old, new))
        if keep_time:
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))

    def refused(self, *args):
        before = self.text(), self.text("borea")
        code, _, err = self.record(*args)
        self.assertEqual(code, 2, err)
        self.assertEqual((self.text(), self.text("borea")), before)
        return err

    def actions(self, spec):
        return [("decide", "atlas", "use method beta", "beta now", "--replaces", "D1", "--if-revision", spec),
                ("decide", "atlas", "use a finer grid", "finer", "--rests-on", "D1", "--if-revision", spec),
                ("challenge", "atlas", "D1", "alpha failed", "--if-revision", spec),
                ("retract", "atlas", "D1", "not needed", "--if-revision", spec)]

    def test_an_unchanged_decision_lets_every_action_through(self):
        original = self.text()
        for args in self.actions("D1=" + self.rev):
            self.put("atlas", "DECISIONS.md", original)
            code, _, err = self.record(*args)
            self.assertEqual(code, 0, (args, err))

    def test_an_edited_decision_stops_every_action_and_shows_the_current_text(self):
        self.edit("method alpha", "method gamma")
        for args in self.actions("D1=" + self.rev):
            err = self.refused(*args)
            self.assertIn("method gamma", err)
            self.assertIn(self.revision("atlas:D1"), err)

    def test_an_edit_that_keeps_length_and_time_is_seen(self):
        self.memory().refresh()
        self.edit("method alpha", "method gamma"[:12], keep_time=True)
        self.refused(*self.actions("D1=" + self.rev)[0])

    def test_a_replaced_or_retracted_decision_stops_the_write(self):
        self.assertEqual(self.record("decide", "atlas", "use method beta", "beta", "--replaces", "D1")[0], 0)
        err = self.refused("decide", "atlas", "use a finer grid", "finer", "--topic", self.v.decision_heading,
                           "--if-revision", "D1=" + self.rev)
        self.assertIn("D2", err)

    def test_a_decision_of_another_project(self):
        self.assertEqual(self.record("decide", "borea", "store in kelvin", "kelvin")[0], 0)
        spec = "D1=%s, borea:D1=%s" % (self.rev, self.revision("borea:D1"))
        args = ("decide", "atlas", "report in kelvin", "same", "--rests-on", "D1, borea:D1", "--if-revision", spec)
        self.edit("in kelvin", "in celsius", "borea")
        self.assertIn("in celsius", self.refused(*args))
        self.edit("in celsius", "in kelvin", "borea")
        self.assertEqual(self.record(*args)[0], 0)

    def test_an_edit_between_the_comparison_and_the_write_is_seen(self):
        real, done = writer.Writer._compare_revisions, []

        def compare(w, d):
            real(w, d)
            if not done:
                done.append(1)
                self.edit("method alpha", "method gamma")
        with mock.patch.object(writer.Writer, "_compare_revisions", compare):
            code, _, err = self.record(*self.actions("D1=" + self.rev)[0])
        self.assertEqual(code, 2)
        self.assertIn("method gamma", err)
        self.assertNotIn("method beta", self.text())

    def test_wrong_use_is_refused(self):
        for spec in ("D1", "D1=", "=" + self.rev, "D9=" + self.rev, "nowhere:D1=" + self.rev, "", "D1=a, D1=b"):
            self.refused("challenge", "atlas", "D1", "why", "--if-revision", spec)
        self.refused("challenge", "atlas", "D1", "why", "--if-revision")
        self.refused("log", "atlas", "title", "line", "--if-revision", "D1=" + self.rev)

    def test_without_project_writes_the_condition_is_refused_not_ignored(self):
        import json
        self.cfg["write_project_files"] = False
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f)
        self.refused("decide", "atlas", "x", "y", "--if-revision", "D1=" + self.rev)


class RevisionsJa(Revisions):
    language = "ja"


if __name__ == "__main__":
    unittest.main()
