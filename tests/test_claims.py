"""Evidence, scope and reopen conditions of decisions, the decisions of the same scope shown before a new one, challenges,
incidents in recall, and steps that count only when they succeeded and nothing changed since."""

import json
import os
import unittest

from test_premises import Base
from labmemo import hook, premises, refs, selector
from labmemo.core import Memory
from labmemo.index import RefIndex
from labmemo.writer import SCOPE_SHOWN, WriteError


class ClaimsTest(Base):
    def setUp(self):
        super().setUp()
        self.cfg["scopes"] = os.path.join(self.root, "store", "scopes.tsv")
        self.save()

    def save(self):
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f)

    def decide(self, text, words="do it", project="atlas", **k):
        return self.writer().decide(project, text, words, **k)

    def line(self, did, project="atlas"):
        return next(x for x in self.text(project).split("\n") if x.startswith(did + " "))

    def marks(self, did):
        return premises.Marks(self.line(did), self.v)

    def test_the_marks_are_written_in_order_and_read_back(self):
        self.decide("Base")
        said = 'yes (scope: none) and 〔異議 2026-01-01：x〕 [challenged 2026-01-01: y]'
        self.decide("Pick inside each fold", said, rests_on="D1", evidence="runs/w11/results.json", scope="evaluation, method",
                    reopen_when="more than 10 enzymes")
        m = self.marks("D2")
        self.assertTrue(m.base.endswith("Pick inside each fold"))
        self.assertEqual((m.detail("evidence"), m.scopes(), m.detail("reopen"), m.open()),
                         ("runs/w11/results.json", {"evaluation", "method"}, "more than 10 enzymes", ""))
        self.assertEqual(m.text(), self.line("D2"))
        self.assertTrue(self.line("D2").endswith(said) or self.line("D2").endswith(said + self.v.quote_close))
        self.assertLess(self.line("D2").index("w11"), self.line("D2").index(self.v.premise_mark.strip()[:4], 40))

    def test_an_old_line_with_brackets_has_no_marks(self):
        for text in ("Use 5 A (as in the paper) · " + self.v.quoted("ok"), "範囲（前半：後半）を見る", "Keep [a: b]", ""):
            m = premises.Marks("D9 2026-01-01 · " + text, self.v)
            self.assertEqual((m.details, m.premises, m.challenges, m.text()), ("", "", [], "D9 2026-01-01 · " + text))

    def test_a_value_that_would_break_the_mark_is_refused(self):
        before = self.text()
        for k in ("evidence", "scope", "reopen_when"):
            for bad in ("a (b)", "a；b", "a; b"):
                with self.assertRaises(WriteError, msg=(k, bad)):
                    self.decide("X", **{k: bad})
        self.assertEqual(self.text(), before)

    def test_decisions_of_the_same_scope_come_before_the_new_one_is_written(self):
        self.decide("Choose the descriptor without the held-out enzyme", scope="evaluation")
        self.decide("Draw in teal", scope="figures")
        before = self.text()
        args = ("record", "decide", "atlas", "Main method: per-atom features", "ok", "--scope", "evaluation")
        code, out, err = self.cli(*args)
        self.assertEqual(code, 2)
        self.assertIn("Choose the descriptor without the held-out enzyme", err)
        self.assertNotIn("teal", err)
        self.assertEqual(self.text(), before)
        self.assertEqual(self.cli(*args, "--checked")[0], 0)
        self.assertEqual(self.cli("record", "decide", "atlas", "No scope", "ok")[0], 2)          # the project uses scopes
        self.assertEqual(self.cli("record", "decide", "atlas", "No scope", "ok", "--scope", "none")[0], 0)
        self.assertEqual(self.cli("record", "decide", "borea", "No scope", "ok")[0], 0)          # this one does not
        out = self.cli("decisions", "atlas", "--scope", "evaluation")[1]
        self.assertEqual([x.split("\t")[0] for x in out.splitlines()[1:]], ["atlas:D1", "atlas:D3"])

    def test_a_replacement_is_shown_the_others_of_its_scope(self):
        self.decide("One", scope="evaluation")
        self.decide("Two", scope="evaluation", checked=True)
        code, out, err = self.cli("record", "decide", "atlas", "Three", "ok", "--scope", "evaluation", "--replaces", "D1")
        self.assertEqual(code, 0, err)
        self.assertIn("Two", out)

    def test_the_table_gives_old_decisions_a_scope_without_touching_their_lines(self):
        self.decide("Old one")
        before = self.text()
        self.assertEqual(self.cli("record", "scope", "atlas:D1", "evaluation, method")[0], 0)
        self.assertEqual(self.cli("record", "scope", "atlas:D1", "evaluation")[0], 0)             # set again, not added
        self.assertEqual(self.text(), before)
        m = self.memory()
        m.refresh()
        self.assertEqual([s for _, s in premises.scoped(m, "atlas")], [{"evaluation"}])
        self.assertIn("Old one", self.cli("record", "decide", "atlas", "New", "ok", "--scope", "evaluation")[2])
        self.assertEqual(self.cli("record", "scope", "atlas:D9", "evaluation")[0], 2)

    def test_a_long_scope_shows_the_newest_and_says_how_to_list_the_rest(self):
        for i in range(SCOPE_SHOWN + 2):
            self.decide("Rule %d" % i, scope="evaluation", checked=True)
        with self.assertRaises(WriteError) as e:
            self.decide("Next", scope="evaluation")
        self.assertIn("Rule %d" % (SCOPE_SHOWN + 1), str(e.exception))
        self.assertNotIn("Rule 1 ", str(e.exception))
        self.assertIn("labmemo decisions atlas --scope evaluation", str(e.exception))

    def test_a_challenged_decision_says_so_everywhere_until_the_user_decides(self):
        self.decide("Use per-atom features")
        self.decide("Report 3.15", rests_on="D1")
        plain = self.text()
        code, out, err = self.cli("record", "challenge", "atlas", "D1", "chosen on the evaluation seeds", "--evidence", "w11/results.json")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("atlas:D2", out)                                                      # what stands on it
        tag = self.v.challenge_tag.split("%s")[0]
        self.assertIn(tag, self.cli("decisions", "atlas")[1].splitlines()[1])
        self.assertNotIn(tag, self.cli("decisions", "atlas")[1].splitlines()[2])
        self.assertIn(tag, self.cli("read", "atlas:D1")[1])
        self.assertIn(tag, self.cli("search", "per-atom features")[1])
        self.assertIn("evaluation seeds", json.loads(self.cli("read", "atlas:D1", "--json")[1])["records"][0]["challenge"])
        self.assertIn(tag, self.cli("recall", "atlas", "--task", "per-atom features")[1])
        m = self.memory()
        m.refresh()
        self.assertEqual(len(premises.challenged(m)), 1)
        with self.assertRaises(WriteError):
            self.decide("Build on it", rests_on="D1")
        self.assertEqual(self.cli("record", "challenge", "atlas", "D1", "again")[0], 2)         # one open at a time
        self.assertEqual(self.cli("record", "resolve", "atlas", "D1")[0], 2)                     # not without the user's words
        self.assertEqual(self.cli("record", "resolve", "atlas", "D1", "keep it, exploratory only")[0], 0)
        self.assertNotIn(tag, self.cli("decisions", "atlas")[1])
        self.assertIn("evaluation seeds", self.line("D1"))                                  # the objection stays on record
        self.assertIn("keep it, exploratory only", self.line("D1"))
        self.assertEqual(premises.strip(self.line("D1"), self.v), premises.strip(plain.split("\n")[3], self.v))
        self.decide("Build on it", rests_on="D1")
        self.assertEqual(self.cli("record", "challenge", "atlas", "D1", "a new reason")[0], 0)   # and a later one can open
        self.assertIn(tag, self.cli("decisions", "atlas")[1])
        self.assertEqual(self.cli("record", "resolve", "atlas", "D2", "x")[0], 2)

    def test_a_challenged_decision_can_be_replaced(self):
        self.decide("Use per-atom features")
        self.writer().challenge("atlas", "D1", "leak")
        self.decide("Use mean features", replaces="D1")
        self.assertNotIn("per-atom", self.text())
        self.assertIn("leak", self.text(name=os.path.join("log", "decisions_replaced.md")))

    def test_recall_finds_incidents(self):
        self.writer().log("atlas", "incident: Reported a value used for selection as held-out", ["Cause: the seeds were reused"], incident=True)
        self.assertIn("held-out", self.cli("recall", "atlas", "--task", "report the held-out value of the selection")[1])


class ClaimsJaTest(ClaimsTest):
    language = "ja"


class StepTest(Base):
    def setUp(self):
        super().setUp()
        rules = os.path.join(self.root, "RULES.md")
        with open(rules, "w", encoding="utf-8") as f:
            f.write("# rules\n\n## %s\n- Check the draft first.\n" % self.v.must_heading)
        self.cfg["scenes"] = [{"name": "submit", "operation": r"^Bash .*submit ", "step": r"stop:^Bash .*check\.sh ",
                               "projects": "*", "rules": rules}]
        RefIndex(Memory(self.cfg, self.config)).refresh()

    def send(self, event, name="Bash", **t):
        out = hook.Hook(Memory(self.cfg, self.config), "claude").run(
            {"hook_event_name": event, "session_id": "s", "cwd": self.root, "tool_name": name, "tool_input": t, "error": "Exit code 1"})
        return "deny" in (out or "")

    def submit(self):
        return self.send("PreToolUse", command="submit v15.md")

    def test_a_check_counts_until_it_fails_or_the_file_changes(self):
        check = {"command": "check.sh v15.md"}
        self.assertTrue(self.submit())
        self.send("PreToolUse", **check)
        self.assertFalse(self.submit())
        self.send("PreToolUse", name="Edit", file_path=os.path.join(self.root, "other.md"), old_string="a", new_string="b")
        self.assertFalse(self.submit())
        self.send("PreToolUse", name="Edit", file_path=os.path.join(self.root, "v15.md"), old_string="a", new_string="b")
        self.assertTrue(self.submit())                                                      # edited after the check
        self.send("PreToolUse", **check)
        self.send("PostToolUseFailure", **check)
        self.assertTrue(self.submit())                                                      # the check failed
        self.send("PreToolUse", **check)
        self.send("PostToolUseFailure", command="ls nothing")
        self.assertFalse(self.submit())                                                     # another call's failure


if __name__ == "__main__":
    unittest.main()
