"""Premises of decisions, the notice of what depends on a changed decision, conditions to reopen a rejection, and the
searches that matched nothing."""

import contextlib
import datetime
import io
import json
import os
import shlex
import shutil
import unittest
from unittest import mock

from helpers import workdir
from research_mem import cli, hook, misses, nightly, premises, refs, selector
from research_mem.core import Memory
from research_mem.index import RefIndex
from research_mem.words import EN, JA
from research_mem.writer import WriteError, Writer

TRACK = "# %s\n\n## %s\n%s\n\n## %s\n\n## %s\n\n## %s\n"


class Base(unittest.TestCase):
    language = "en"

    def setUp(self):
        self.root = workdir("researchmem_p_")
        self.v = JA if self.language == "ja" else EN
        sources = []
        for name in ("atlas", "borea"):
            d = os.path.join(self.root, name)
            os.makedirs(d)
            v = self.v
            self.put(name, "AGENTS.md", TRACK % (name, v.track_purpose, name, v.track_state, v.track_todo, v.track_constraints))
            self.put(name, "DECISIONS.md", "# %s\n\n## %s\n\n## %s\n" % (name, v.decision_heading, v.rejected_heading))
            self.put(name, "LOG.md", "# LOG\n")
            sources.append({"type": "project", "name": name, "root": d})
        self.cfg = {"store": os.path.join(self.root, "store"), "state_dir": os.path.join(self.root, "state"),
                    "language": self.language, "sources": sources}
        self.config = os.path.join(self.root, "config.json")
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def put(self, project, name, text):
        with open(os.path.join(self.root, project, name), "w", encoding="utf-8") as f:
            f.write(text)

    def text(self, project="atlas", name="DECISIONS.md"):
        with open(os.path.join(self.root, project, name), encoding="utf-8") as f:
            return f.read()

    def memory(self):
        return Memory(self.cfg, self.config)

    def writer(self):
        return Writer(self.memory(), related=False)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--config", self.config, *args])
        return code, out.getvalue(), err.getvalue()


class PremisesTest(Base):
    def decide(self, text, project="atlas", **k):
        return self.writer().decide(project, text, "do it", **k)

    def chain(self):
        """D1; D2 rests on D1; D3 cites D1; borea:D1 rests on atlas:D1."""
        self.decide("Use a 5 A cutoff")
        self.decide("Freeze atoms beyond the cutoff", rests_on="D1")
        self.decide("Keep the layers of D1 in the figures")
        self.decide("Copy the cutoff", project="borea", rests_on="atlas:D1")

    def test_the_mark_goes_before_the_users_words_and_reads_back(self):
        self.chain()
        self.assertIn(self.v.premise_mark % "D1" + " · " + self.v.quoted("do it"), self.text())
        self.assertIn(self.v.premise_mark % "atlas:D1", self.text("borea"))
        m = self.memory()
        m.refresh()
        self.assertEqual(premises.named(m.records["atlas:D2"]["text"], "atlas", self.v), ["atlas:D1"])
        self.assertEqual(premises.named(m.records["borea:D1"]["text"], "borea", self.v), ["atlas:D1"])

    def test_replacing_lists_what_rests_on_and_what_cites(self):
        self.chain()
        res = self.decide("Use a 6 A cutoff", replaces="D1")
        self.assertEqual([(x["id"], x["how"]) for x in res["dependents"]],
                         [("atlas:D2", "rests"), ("borea:D1", "rests"), ("atlas:D3", "cites")])
        self.assertTrue(any("atlas:D3" in x for x in res["messages"]))
        for line in ("Freeze atoms", "Keep the layers"):                 # nothing is retracted by itself
            self.assertIn(line, self.text())

    def test_correcting_and_retracting_list_them_too(self):
        self.chain()
        res = self.decide("Use a 7 A cutoff", corrects="D1")
        self.assertEqual(len(res["dependents"]), 3)
        self.decide("Take the cutoff from the paper", rests_on="D4")
        res = self.writer().retract("atlas", "D4", "wrong table")
        self.assertEqual([x["id"] for x in res["dependents"]], ["atlas:D5"])

    def test_no_dependents_no_message(self):
        self.decide("Use a 5 A cutoff")
        res = self.decide("Use a 6 A cutoff", replaces="D1")
        self.assertEqual(res["dependents"], [])
        self.assertEqual(len(res["messages"]), 2)

    def test_a_changed_premise_is_shown_until_it_is_renewed(self):
        self.chain()
        self.decide("Use a 6 A cutoff", replaces="D1")
        tag = self.v.premise_check.split("%s")[0]
        note = "D1 %s -> D4" % self.v.state_superseded
        code, out, _ = self.cli("decisions", "atlas")
        rows = {x.split("\t")[0]: x for x in out.splitlines()}
        self.assertEqual(code, 0)
        self.assertIn(tag + note, rows["atlas:D2"])
        self.assertNotIn(tag, rows["atlas:D3"])
        self.assertIn("atlas:D1 %s -> atlas:D4" % self.v.state_superseded, self.cli("decisions", "borea")[1])   # another project's
        self.assertIn(tag + note, self.cli("read", "atlas:D2")[1])
        self.assertIn(tag + note, self.cli("search", "freeze atoms")[1])
        self.assertEqual(json.loads(self.cli("search", "freeze atoms", "--json")[1])["results"][0]["check"], [note])
        m = self.memory()
        RefIndex(m).refresh()
        hk = hook.Hook(m, "claude")
        self.assertIn(tag, selector.record_ref(hk, selector.index(hk).get("atlas:D2")))
        before = self.text()
        code, out, err = self.cli("record", "premises", "atlas", "D2", "D4")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.text(), before.replace(self.v.premise_mark % "D1", self.v.premise_mark % "D4"))
        self.assertNotIn(tag, self.cli("decisions", "atlas")[1])
        self.assertNotIn(tag, selector.record_ref(hk, RefIndex(m).get("atlas:D2")))

    def test_premises_none_and_a_first_mark_keep_the_rest_of_the_line(self):
        self.decide("Use a 5 A cutoff")
        self.writer().decide("atlas", "Plot it", 'he said · "yes" and · more')
        plain = self.text()
        self.writer().premises("atlas", "D2", "D1")
        self.assertIn(self.v.premise_mark % "D1", self.text())
        self.writer().premises("atlas", "D2", "none")
        self.assertEqual(self.text(), plain)
        self.decide("Agent's pick")
        w = self.writer()
        w.decide("atlas", "Pick a color", by="agent")
        w.premises("atlas", "D4", "D1")
        self.assertIn(self.v.premise_mark % "D1" + " · " + self.v.agent_choice_marker, self.text())

    def test_only_an_active_decision_can_be_a_premise(self):
        self.chain()
        self.decide("Use a 6 A cutoff", replaces="D1")
        before = self.text()
        for bad in ("D1", "D99", "S1", "nowhere:D1", " "):
            with self.assertRaises(WriteError, msg=bad):
                self.decide("Something else", rests_on=bad)
        with self.assertRaises(WriteError):
            self.decide("Something else", replaces="D2", rests_on="D2")
        with self.assertRaises(WriteError):
            self.writer().premises("atlas", "D2", "D2")
        self.assertEqual(self.text(), before)

    def test_the_users_words_are_never_read_or_changed(self):
        self.decide("Use a 5 A cutoff")
        v = self.v
        said = 'keep%s and %s here' % (v.premise_mark % "D1", " · " + v.quoted("x"))
        self.writer().decide("atlas", "Plot D1 %s" % v.quoted("as is"), said)
        plain = self.text()
        m = self.memory()
        m.refresh()
        self.assertEqual(premises.named(m.records["atlas:D2"]["text"], "atlas", v), [])
        self.writer().premises("atlas", "D2", "D1")
        self.assertIn(v.quoted("as is") + v.premise_mark % "D1" + " · " + v.quoted(said), self.text())
        self.writer().premises("atlas", "D2", "none")
        self.assertEqual(self.text(), plain)
        self.writer().decide("atlas", "Label the axes", "D1 · OK")
        self.assertNotIn("atlas:D3", self.cli("dependents", "atlas", "D1")[1])

    def test_another_projects_premise_does_not_lend_its_name_to_the_next(self):
        self.decide("One", project="borea")
        self.decide("Two", project="borea")
        self.decide("One")
        self.decide("Two")
        self.decide("Both", rests_on="borea:D1, D2")
        self.assertNotIn("atlas:D3", self.cli("dependents", "borea", "D2")[1])
        self.assertIn("atlas:D3", self.cli("dependents", "atlas", "D2")[1])

    def test_the_hooks_reference_agrees_with_decisions(self):
        """A premise replaced only in a later line's text, and the last decision of another project retracted."""
        self.decide("Take the cutoff", project="borea")
        self.decide("Use a 5 A cutoff")
        self.decide("Freeze atoms", rests_on="D1")
        self.decide("Copy borea", rests_on="borea:D1")
        self.writer().retract("borea", "D1", "wrong")
        self.put("atlas", "DECISIONS.md", self.text().replace("## " + self.v.rejected_heading, "D9 2026-12-05 · %s · x\n\n## %s" % (
            self.v.change_line.format(ids="D1", action=self.v.replace_reference, text="6 A"), self.v.rejected_heading)))
        m = self.memory()
        RefIndex(m).refresh()
        hk = hook.Hook(m, "claude")
        tag = self.v.premise_check.split("%s")[0]
        rows = {x.split("\t")[0]: x for x in self.cli("decisions", "atlas")[1].splitlines()}
        for rid, marked in (("atlas:D2", True), ("atlas:D3", True), ("atlas:D9", False)):
            self.assertEqual(tag in rows[rid], marked, rid)
            self.assertEqual(tag in selector.record_ref(hk, selector.index(hk).get(rid)), marked, rid)

    def test_a_very_long_row_does_not_stop_the_pages(self):
        self.decide("Base")
        self.decide("On it", rests_on="D1")
        m = self.memory()
        m.refresh()
        self.assertEqual(refs.decisions(m, "atlas", limit_chars=refs.PAGE + 1)["next_offset"], 1)

    def test_an_option_without_its_value_is_refused(self):
        before = self.text()
        self.assertEqual(self.cli("record", "decide", "atlas", "decision", "--rests-on")[0], 2)
        self.assertEqual(self.text(), before)

    def test_a_shared_premise_is_not_a_shared_subject(self):
        self.decide("Base one")
        self.decide("Base two")
        self.decide("Lighting", rests_on="D1, D2")
        self.decide("Shipping", rests_on="D1, D2")
        rows = {n: r for n, r, _ in nightly.nightly(self.memory())}["same-subject decisions"]
        self.assertFalse([x for x in rows if "atlas:D3" in x], rows)

    def test_dependents_command(self):
        self.chain()
        code, out, _ = self.cli("dependents", "atlas", "D1")
        self.assertEqual([x.split("\t")[0] for x in out.splitlines()], ["atlas:D2", "borea:D1", "atlas:D3"])
        self.assertEqual(code, 0)
        self.assertIn(self.v.premise_none % "atlas:D3", self.cli("dependents", "atlas", "D3")[1])
        self.assertEqual(self.cli("dependents", "atlas", "D42")[0], 2)

    def test_nightly_lists_marked_ones_always_and_citations_for_a_week(self):
        self.chain()
        self.decide("Use a 6 A cutoff", replaces="D1")
        self.decide("Unlike D1, count the solvent")                      # made after the change: history
        m = self.memory()
        m.refresh()
        today = datetime.date.fromisoformat(m.records["atlas:D4"]["date"])
        ids = [x.split("\t")[0] for x in premises.nightly(m, today)]
        self.assertEqual(ids[:3], ["atlas:D2", "borea:D1", "atlas:D3"])
        later = premises.nightly(m, today + datetime.timedelta(days=30))
        self.assertEqual([x.split("\t")[0] for x in later[:2]], ["atlas:D2", "borea:D1"])
        self.assertEqual(len(later), 3)                                  # and the number of the older citations
        steps = {n: (rows, err) for n, rows, err in nightly.nightly(self.memory(), today=today)}
        self.assertEqual(steps["changed premises"][1], "")
        self.assertIn("atlas:D2", steps["changed premises"][0][0])

    def test_a_premise_replaced_only_in_a_later_lines_text_counts(self):
        self.chain()
        self.put("atlas", "DECISIONS.md", self.text().replace("## " + self.v.rejected_heading, "D9 2026-12-05 · %s · x\n\n## %s" % (
            self.v.change_line.format(ids="D1", action=self.v.replace_reference, text="6 A"), self.v.rejected_heading)))
        self.assertIn("-> D9", self.cli("decisions", "atlas")[1])


class PremisesJaTest(PremisesTest):
    language = "ja"


class RejectAndMissTest(Base):
    def test_a_rejection_keeps_the_condition_to_reopen_it(self):
        code, _, err = self.cli("record", "reject", "atlas", "Use a GPU", "none free", "--reopen-when", "a node opens")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("· Use a GPU · none free · " + self.v.reopen_when % "a node opens", self.text())
        self.assertIn("a node opens", self.cli("search", "GPU")[1])
        for bad in (["--reopen-when"], ["--reopen-when", " "]):
            self.assertEqual(self.cli("record", "reject", "atlas", "A", "B", *bad)[0], 2)

    def test_a_miss_is_logged_repeated_and_listed_until_a_record_answers(self):
        first = self.cli("search", "zeolite", "-p", "atlas")[1]
        self.assertNotIn("searched_before", first)
        self.assertIn("1", self.cli("search", "Zeolite", "-p", "atlas")[1].split("searched_before", 1)[1])
        m = self.memory()
        today = datetime.date.today()
        path = misses.path_of(m)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        m.refresh(search=True)
        self.assertIn("zeolite", misses.nightly(m, today)[0])
        self.writer().decide("atlas", "Pack the zeolite", "yes")
        m = self.memory()
        m.refresh(search=True)
        self.assertEqual(misses.nightly(m, today), [])
        misses.nightly(m, today + datetime.timedelta(days=60))
        self.assertEqual(len(misses.rows(m)), 2)                          # a report drops nothing
        misses.nightly(m, today + datetime.timedelta(days=60), apply=True)
        self.assertEqual(misses.rows(m), [])

    def log_misses(self, *queries, day=None):
        m = self.memory()
        for q in queries:
            misses.note(m, q, [], [], day or datetime.date.today())
        return m

    def test_a_key_over_several_lines_is_redacted(self):
        self.log_misses("-----BEGIN PRIVATE KEY-----\nMIIabcdef\nghijk\n-----END PRIVATE KEY-----")
        self.assertNotIn("MIIabcdef", json.dumps(misses.rows(self.memory())))

    def test_the_suggested_command_keeps_the_query_whole(self):
        q = 'nonsense "red" $HOME it\'s'
        line = misses.nightly(self.log_misses(q), datetime.date.today())[0]
        self.assertEqual(shlex.split(line[line.index("research-mem record keywords"):])[-1], q)

    def test_short_words_keep_the_case_that_search_tells_apart(self):
        self.log_misses("RDX", "rdx")
        self.writer().decide("atlas", "Dock RDX", "yes")
        rows = misses.nightly(self.memory(), datetime.date.today())
        self.assertEqual((len(rows), "rdx" in rows[0]), (1, True), rows)

    def test_answered_queries_do_not_hide_the_others(self):
        words = ["zeolite%d" % i for i in range(misses.LIMIT)]
        self.log_misses(*words, *words, "perovskite")
        self.writer().decide("atlas", "Pack " + " ".join(words), "yes")
        rows = misses.nightly(self.memory(), datetime.date.today())
        self.assertEqual(len(rows), 1)
        self.assertIn("perovskite", rows[0])

    def test_the_window_counts_today(self):
        today = datetime.date.today()
        m = self.log_misses("edge", day=today - datetime.timedelta(days=misses.KEEP_DAYS - 1))
        self.log_misses("gone", day=today - datetime.timedelta(days=misses.KEEP_DAYS))
        rows = misses.nightly(m, today)
        self.assertEqual(len(rows), 1)
        self.assertIn("edge", rows[0])

    def test_dropping_waits_for_a_search_and_keeps_an_unreadable_log(self):
        m = self.log_misses("zeolite")
        with mock.patch.object(misses, "open", side_effect=OSError, create=True), self.assertRaises(OSError):
            misses.nightly(m, datetime.date.today() + datetime.timedelta(days=60), apply=True)
        self.assertEqual(len(misses.rows(m)), 1)
        with mock.patch.object(misses, "local_lock", side_effect=OSError):
            misses.note(m, "other", [], [], datetime.date.today())        # a held lock never stops a search
        self.assertEqual(len(misses.rows(m)), 1)

    def test_a_miss_holds_no_credential_and_can_be_turned_off(self):
        self.cli("search", "ghp_" + "a1B2" * 8)
        with open(misses.path_of(self.memory()), encoding="utf-8") as f:
            self.assertNotIn("a1B2", f.read())
        os.unlink(misses.path_of(self.memory()))
        self.cfg["search"] = {"log_misses": False}
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f)
        self.cli("search", "zeolite")
        self.assertFalse(os.path.exists(misses.path_of(self.memory())))


if __name__ == "__main__":
    unittest.main()
