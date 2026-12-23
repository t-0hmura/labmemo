"""Several people on one set of records: who recorded what, whose decision stands, where they disagree."""

import contextlib
import io
import json
import multiprocessing
import os
import re
import unittest
from unittest import mock

from labmemo import cli, hook, premises, users
from labmemo.core import Memory
from labmemo.writer import WriteError, Writer
from test_premises import Base

USERS = "# Users\n1. mori\n2. sato, ito\n3. kato\n\n## Topics\n- Figures: kato\n\nUnrecorded: sato\n"


def _write_many(cfg, config, name, n):
    os.environ["LABMEMO_USER"] = name
    w = Writer(Memory(cfg, config), related=False)
    for i in range(n):
        w.decide("atlas", "%s item %d" % (name, i), "said by %s %d" % (name, i), topic="Method")


class Several(Base):
    def setUp(self):
        super().setUp()
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ).start()
        os.environ.pop("LABMEMO_USER", None)
        v = self.v
        self.put("atlas", "DECISIONS.md", "# atlas\n\n## Method\n\n## Figures\n\n## %s\n" % v.rejected_heading)

    def as_user(self, name):
        os.environ["LABMEMO_USER"] = name
        return self.writer()

    def ranks(self, text=USERS):
        self.put("atlas", "USERS.md", text)

    def decide(self, name, text, words="yes", topic="Method", **kw):
        return self.as_user(name).decide("atlas", text, words, topic=topic, **kw)

    def report(self, name=None):
        if name:
            os.environ["LABMEMO_USER"] = name
        m = self.memory()
        m.refresh()
        return users.conflicts(m, "atlas")

    def active(self):
        return re.findall(r"(?m)^D\d+", self.text())


class Recorder(Several):
    def test_without_a_name_nothing_changes(self):
        self.writer().decide("atlas", "use alpha", "go", topic="Method")
        self.assertRegex(self.text(), r"(?m)^D1 \d{4}-\d\d-\d\d · use alpha · " + re.escape(self.v.quoted("go")) + "$")

    def test_every_kind_of_record_names_its_writer(self):
        w = self.as_user("sato")
        w.decide("atlas", "use alpha", "go", topic="Method", evidence="docs/a.md", reopen_when="b fails")
        w.reject("atlas", "use beta", "slow", reopen_when="faster")
        w.log("atlas", "ran it", ["done"])
        w.incident_minor("atlas", "typo")
        w.attempt("atlas", "run.py", "raise the limit", "failed")
        w.challenge("atlas", "D1", "it failed")
        w.resolve("atlas", "D1", "keep it")
        line = next(x for x in self.text().splitlines() if x.startswith("D1 "))
        marks = premises.Marks(line, self.v, line=True)
        self.assertEqual([marks.detail(x) for x in ("user", "evidence", "reopen")], ["sato", "docs/a.md", "b fails"])
        self.assertEqual(len(re.findall(r"\d{4}-\d\d-\d\d sato", line)), 2)
        self.assertFalse(marks.open())
        self.assertIn(self.v.detail_user, next(x for x in self.text().splitlines() if x.startswith("× ")))
        self.assertEqual(self.text(name="LOG.md").count(self.v.user_line % "sato"), 3)

    def test_the_configuration_names_the_writer_and_the_environment_wins(self):
        self.cfg["user"] = "ito"
        self.writer().decide("atlas", "a", "x", topic="Method")
        self.decide("sato", "b")
        self.assertEqual(sorted(users.owner(x, self.v) for x in self.text().splitlines() if x.startswith("D")), ["ito", "sato"])

    def test_an_unusable_name_is_refused(self):
        for name in ("a b", "a(b", "x:y", "a,b", "「a"):
            with self.assertRaises(WriteError):
                self.decide(name, "a")
        self.assertEqual(self.active(), [])

    def test_a_note_in_the_store_names_its_writer(self):
        os.environ["LABMEMO_USER"] = "sato"
        rid = self.memory().record("", "knowhow", "a fact", "the body")["id"]
        self.assertIn(self.v.user_line % "sato", self.memory().read([rid])["records"][0]["text"])

    def test_two_writers_at_once_lose_and_mix_nothing(self):
        ctx = multiprocessing.get_context("fork")
        ps = [ctx.Process(target=_write_many, args=(self.cfg, self.config, n, 8)) for n in ("sato", "ito", "kato")]
        for p in ps:
            p.start()
        for p in ps:
            p.join(60)
            self.assertEqual(p.exitcode, 0)
        rows = [x for x in self.text().splitlines() if x.startswith("D")]
        self.assertEqual(len(rows), 24)
        self.assertEqual(len({x.split()[0] for x in rows}), 24)
        for x in rows:
            self.assertIn("· %s item" % users.owner(x, self.v), x)


class Rank(Several):
    def test_a_lower_rank_objects_instead_of_changing(self):
        self.ranks()
        self.decide("mori", "use alpha")
        before = len(self.active())
        for act in (lambda w: w.decide("atlas", "use beta", "beta", topic="Method", replaces="D1"),
                    lambda w: w.decide("atlas", "use beta", "beta", topic="Method", corrects="D1"),
                    lambda w: w.retract("atlas", "D1", "not needed")):
            text = self.text()
            res = act(self.as_user("sato"))
            self.assertEqual(res["held"], ["D1"])
            self.assertEqual(len(self.active()), before)
            self.assertRegex(self.text(), r"\d{4}-\d\d-\d\d sato[:：]")
            self.assertNotEqual(self.text(), text)
            self.put("atlas", "DECISIONS.md", text)

    def test_a_lower_rank_cannot_settle_or_change_premises(self):
        self.ranks()
        self.decide("mori", "use alpha")
        self.decide("mori", "use gamma")
        self.as_user("kato").challenge("atlas", "D1", "it failed")
        text = self.text()
        with self.assertRaises(WriteError):
            self.as_user("sato").resolve("atlas", "D1", "keep")
        with self.assertRaises(WriteError):
            self.as_user("sato").premises("atlas", "D2", "none")
        self.assertEqual(self.text(), text)
        self.as_user("mori").resolve("atlas", "D1", "keep")
        self.assertEqual(self.report("mori")["yours"], [])

    def test_the_same_or_a_higher_rank_changes_it(self):
        self.ranks()
        self.decide("sato", "use alpha")
        self.assertNotIn("held", self.decide("ito", "use beta", replaces="D1"))
        self.assertNotIn("held", self.decide("mori", "use gamma", replaces="D2"))
        self.assertEqual(self.active(), ["D3"])

    def test_the_owner_of_a_topic_stands_above_everyone_on_it_alone(self):
        self.ranks()
        self.decide("kato", "draw in blue", topic="Figures")
        self.assertEqual(self.decide("mori", "draw in red", topic="Figures", replaces="D1")["held"], ["D1"])
        self.decide("mori", "use alpha")
        self.assertEqual(self.decide("kato", "use beta", replaces="D2")["held"], ["D2"])

    def test_decisions_without_a_recorder(self):
        self.writer().decide("atlas", "old choice", "x", topic="Method")
        self.ranks()
        self.assertEqual(self.decide("kato", "new", replaces="D1")["held"], ["D1"])
        self.ranks(USERS.replace("Unrecorded: sato\n", ""))
        self.put("atlas", "DECISIONS.md", re.sub(r" ?[\[〔](?:challenged|異議)[^\]〕]*[\]〕]", "", self.text()))
        self.assertEqual(self.decide("sato", "new", replaces="D1")["held"], ["D1"])   # the first rank's
        self.assertNotIn("held", self.decide("mori", "new", replaces="D1"))

    def test_a_writer_the_list_does_not_name_is_refused(self):
        self.ranks()
        for name in ("", "abe"):
            with self.assertRaises(WriteError):
                self.decide(name, "a")
        self.assertEqual(self.active(), [])

    def test_an_unreadable_list_stops_the_write(self):
        for text in ("", "# Users\n", "1. mori\n2. mori\n", "1. mori\n- Figures: abe\n", "1. mori\nwhat is this\n"):
            self.ranks(text)
            with self.assertRaises(WriteError):
                self.decide("mori", "a")

    def test_an_objection_that_is_open_already_keeps_the_first(self):
        self.ranks()
        self.decide("mori", "use alpha")
        self.decide("sato", "use beta", replaces="D1")
        text = self.text()
        self.assertTrue(self.decide("ito", "use gamma", replaces="D1")["warnings"])
        self.assertEqual(self.text(), text)

    def test_the_command_says_that_nothing_was_replaced(self):
        self.ranks()
        self.decide("mori", "use [alpha] · now")
        os.environ["LABMEMO_USER"] = "sato"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["--config", self.config, "record", "decide", "atlas", "use [beta]", "beta now", "--topic", "Method",
                             "--replaces", "D1"])
        self.assertEqual(code, 3)
        self.assertIn("mori", out.getvalue())
        self.assertIn("(beta)", self.text())


class Report(Several):
    def test_objections_go_to_the_one_who_may_settle_them(self):
        self.ranks()
        self.decide("sato", "use alpha")
        self.as_user("kato").challenge("atlas", "D1", "it failed")
        for name, key in (("mori", "yours"), ("sato", "yours"), ("ito", "yours"), ("kato", "others")):
            res = self.report(name)
            self.assertEqual([x["id"] for x in res[key]], ["atlas:D1"], name)
            self.assertEqual(users.waiting(self.memory(), "atlas"), int(key == "yours"), name)

    def test_the_session_starts_with_the_objections_to_settle(self):
        self.ranks()
        self.decide("mori", "use alpha")
        self.decide("sato", "use beta", replaces="D1")
        cwd = os.path.join(self.root, "atlas")
        for name, shown in (("mori", True), ("sato", False)):
            os.environ["LABMEMO_USER"] = name
            out = io.BytesIO()
            data = {"session_id": name, "hook_event_name": "UserPromptSubmit", "prompt": "atlas", "cwd": cwd}
            hook.main("claude", self.config, stdin=io.BytesIO(json.dumps(data).encode()), stdout=out)
            text = out.getvalue().decode()
            self.assertEqual("labmemo conflicts atlas" in text, shown, text)

    def test_decisions_of_two_people_on_one_subject(self):
        same = "store every trajectory frame in kelvin with the thermostat log"
        self.decide("sato", same)
        self.decide("sato", same + " again")
        self.decide("ito", "store every trajectory frame in celsius with the thermostat log")
        self.decide("ito", "paint the office door green")
        pairs = {(x["older"]["id"], x["newer"]["id"]) for x in self.report("sato")["similar"]}
        self.assertEqual(pairs, {("atlas:D1", "atlas:D3"), ("atlas:D2", "atlas:D3")})
        self.decide("ito", "store every trajectory frame in celsius with the thermostat log", replaces="D3", rests_on="D1, D2")
        self.assertEqual(self.report()["similar"], [])                       # it names the decisions it rests on

    def test_a_premise_of_another_person_that_changed(self):
        self.decide("sato", "use alpha")
        self.decide("ito", "plot alpha", rests_on="D1")
        self.decide("sato", "tune alpha", rests_on="D1")
        self.decide("sato", "use beta", replaces="D1")
        self.assertEqual([x["id"] for x in self.report("ito")["premises"]], ["atlas:D2"])

    def test_the_command_and_its_json(self):
        self.ranks()
        self.decide("mori", "use alpha")
        self.decide("sato", "use beta", replaces="D1")
        os.environ["LABMEMO_USER"] = "mori"
        for args in ([], ["--json"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["--config", self.config, "conflicts", "atlas", *args]), 0)
            self.assertIn("use beta", out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["yours"][0]["user"], "mori")


class RecorderJa(Recorder):
    language = "ja"


class RankJa(Rank):
    language = "ja"


class ReportJa(Report):
    language = "ja"


if __name__ == "__main__":
    unittest.main()
