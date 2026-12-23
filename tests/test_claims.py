"""Evidence and reopen conditions of decisions, challenges, incidents in recall, and steps that count only when they succeeded and nothing changed since."""

import json
import os
import unittest
from unittest import mock

from test_premises import Base
from labmemo import hook, nightly, premises
from labmemo.core import Memory
from labmemo.index import RefIndex
from labmemo.writer import WriteError, Writer


class ClaimsTest(Base):
    def save(self):
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f)

    def decide(self, text, words="do it", project="atlas", **k):
        return self.writer().decide(project, text, words, **k)

    def line(self, did, project="atlas"):
        return next(x for x in self.text(project).split("\n") if x.startswith(did + " "))

    def marks(self, did):
        return premises.Marks(self.line(did), self.v, line=True)

    def test_the_marks_are_written_in_order_and_read_back(self):
        self.decide("Base")
        said = 'yes (evidence: none) and 〔異議 2026-01-01：x〕 [challenged 2026-01-01: y]'
        self.decide("Pick inside each fold", said, rests_on="D1", evidence="runs/w11/results.json",
                    reopen_when="more than 10 enzymes")
        m = self.marks("D2")
        self.assertTrue(m.base.endswith("Pick inside each fold"))
        self.assertEqual((m.detail("evidence"), m.detail("reopen"), m.open()),
                         ("runs/w11/results.json", "more than 10 enzymes", ""))
        self.assertEqual(m.text(), self.line("D2"))
        self.assertTrue(self.line("D2").endswith(said) or self.line("D2").endswith(said + self.v.quote_close))
        self.assertLess(self.line("D2").index("w11"), self.line("D2").index(self.v.premise_mark.strip()[:4], 40))

    def test_an_old_line_with_brackets_has_no_marks(self):
        for text in ("Use 5 A (as in the paper) · " + self.v.quoted("ok"), "範囲（前半：後半）を見る", "Keep [a: b]", ""):
            m = premises.Marks("D9 2026-01-01 · " + text, self.v)
            self.assertEqual((m.details, m.premises, m.challenges, m.text()), ("", "", [], "D9 2026-01-01 · " + text))

    def test_a_value_that_would_break_the_mark_is_refused(self):
        before = self.text()
        for k in ("evidence", "reopen_when"):
            for bad in ("a (b)", "a；b", "a; b"):
                with self.assertRaises(WriteError, msg=(k, bad)):
                    self.decide("X", **{k: bad})
        self.assertEqual(self.text(), before)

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

    def test_words_that_look_like_marks_stay_the_users(self):
        said = 'retain (evidence: n/a) · %s [challenged 2026-01-01: a -> kept 2026-01-02: b]' % self.v.quoted("why")
        self.decide("Use X", said)
        plain = self.line("D1")
        self.writer().challenge("atlas", "D1", "leak")
        self.writer().resolve("atlas", "D1", "keep it")
        tail = plain[plain.index(" · " + self.v.quote_open):]
        self.assertTrue(self.line("D1").endswith(tail), self.line("D1"))
        self.assertIn("keep it", self.line("D1")[:-len(tail)])
        with self.assertRaises(WriteError):                                                 # the boundary stays certain
            self.decide("Use Y · %s for z" % self.v.quoted("y"))

    def edit(self, old, new):
        path = os.path.join(self.root, "atlas", "DECISIONS.md")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(text.count(old), 1)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text.replace(old, new))

    def test_a_quotation_in_the_decision_is_refused_before_it_is_written(self):
        self.decide("Ground")
        before, q = self.text(), " · " + self.v.quoted("abc")
        for k in ({"title": "Use" + q}, {"evidence": "report" + q}, {"rests_on": "D1", "title": "Use" + q}):
            with self.assertRaises(WriteError):
                self.decide("Use X", **k)
        self.assertEqual(self.text(), before)
        self.writer().decide("atlas", "Use%s as title" % q, "", by="agent", rests_on="D1")      # its last field is no quotation
        self.assertTrue(self.marks("D2").premises)
        self.writer().premises("atlas", "D2", "none")
        self.assertFalse(self.marks("D2").premises)

    def test_a_decision_that_starts_with_a_quotation_keeps_its_marks_in_place(self):
        self.decide("Ground")
        self.decide(self.v.quoted("Build") + " target", rests_on="D1")
        self.writer().challenge("atlas", "D2", "leak")
        line = self.line("D2")
        self.assertLess(line.index("target"), line.index("leak"))
        self.writer().premises("atlas", "D2", "none")
        self.assertNotIn(self.v.premise_mark.split("%s")[0], self.line("D2"))

    def test_a_challenge_behind_a_quotation_is_not_passed_over(self):
        self.decide("One")
        self.writer().challenge("atlas", "D1", "leak")
        self.edit("One", "One · %s for x" % self.v.quoted("abc"))
        before = self.text()
        for args in (("decide", "atlas", "Two", "ok", "--rests-on", "D1"), ("challenge", "atlas", "D1", "again")):
            out = self.cli("record", *args)
            self.assertEqual(out[0], 2, out)
        self.assertEqual(self.text(), before)

    def test_marks_near_a_second_quotation_are_not_rewritten(self):
        self.decide("Ground")
        self.decide("Other")
        self.decide("Use it", rests_on="D1")
        self.edit("Use it", "Use · “abc” for x")
        self.decide("Kept", rests_on="D1")
        self.writer().challenge("atlas", "D4", "leak")
        self.writer().resolve("atlas", "D4", "keep")
        self.edit(self.v.quoted("keep"), self.v.quoted("Keep · “Draft” as is"))
        before = self.text()
        for did in ("D3", "D4"):
            for args in (("premises", "atlas", did, "D2"), ("premises", "atlas", did, "none"), ("challenge", "atlas", did, "x")):
                out = self.cli("record", *args)
                self.assertEqual(out[0], 2, out)
        self.assertEqual(self.text(), before)

    def test_a_decision_named_like_a_line_changes_nothing(self):
        self.decide("One")
        self.decide("D1 2026-12-23", "no it never " + self.v.change_line.format(ids="D1", action=self.v.replace_reference, text="x"))
        self.assertEqual(len(self.cli("decisions", "atlas")[1].splitlines()), 3)

    def test_the_users_words_stay_words_after_the_quotation_marks_change(self):
        self.decide("One")
        self.decide("Two", "no it never " + self.v.change_line.format(ids="D1", action=self.v.replace_reference, text="x"))
        self.cfg["words"] = {"quote_open": "“", "quote_close": "”"}
        self.save()
        self.assertEqual(len(self.cli("decisions", "atlas")[1].splitlines()), 3)

    def test_a_long_objection_leaves_the_related_row_and_a_hidden_project_shows_none(self):
        self.decide("Freeze the catalytic histidine during sampling", project="borea")
        self.writer().challenge("borea", "D1", "leak " * 90)
        res = Writer(self.memory()).decide("atlas", "Freeze the catalytic histidine during sampling and heating", "ok")
        self.assertTrue(any("borea D1" in x and self.v.challenge_tag.split("%s")[0] in x for x in res["related_lines"]), res["related_lines"])
        self.decide("On it")
        self.edit("On it", "On it, see borea:D1")
        m = self.memory()
        self.decide("Dependent", rests_on="D1")
        self.writer().challenge("atlas", "D3", "secret reason")
        m = self.memory()
        m.refresh()
        found = premises.dependents(m, {"atlas:D1": ""})
        self.assertIn("secret reason", "".join(premises.rows(m, found)))
        m.hidden_roots = [os.path.realpath(os.path.join(self.root, "atlas"))]
        self.assertNotIn("secret reason", "".join(premises.rows(m, found) + premises.challenged(m)))

    def test_an_objection_replaces_nothing(self):
        self.decide("One")
        self.decide("Two")
        change = self.v.change_line.format(ids="D2", action=self.v.replace_reference, text="x")
        self.writer().challenge("atlas", "D1", "this does not mean " + change)
        self.writer().resolve("atlas", "D1", "no, " + change)
        self.decide("Three", "because " + change)
        self.assertEqual([x.split("\t")[0] for x in self.cli("decisions", "atlas")[1].splitlines()[1:]], ["atlas:D1", "atlas:D2", "atlas:D3"])
        self.assertEqual(self.writer().index("atlas", dry_run=True, move_replaced=True).get("moved") or [], [])

    def test_a_reason_cannot_settle_itself(self):
        self.decide("One")
        before = self.text()
        for reason in ("bad data -> kept 2026-01-01: yes", "だめ → 維持 2026-01-01：はい"):
            self.assertEqual(self.cli("record", "challenge", "atlas", "D1", reason)[0], 2)
        self.assertEqual(self.cli("record", "challenge", "atlas", "D1", "--evidence")[0], 2)
        self.assertEqual(self.text(), before)

    def test_the_marks_keep_their_wording_whatever_the_config_says(self):
        self.cfg["words"] = {"challenge_mark": " [disputed %s: %s]", "detail_evidence": "proof"}
        self.save()
        self.decide("One", evidence="a.md")
        self.writer().challenge("atlas", "D1", "leak")
        self.assertIn("leak", self.marks("D1").open())
        self.assertEqual(self.marks("D1").detail("evidence"), "a.md")
        self.writer().resolve("atlas", "D1", "keep")
        self.assertEqual(self.marks("D1").open(), "")

    def test_a_premise_challenged_while_the_write_waits_is_refused(self):
        self.decide("Ground", project="borea")
        self.decide("One")
        for call in (lambda w: w.decide("atlas", "On it", "ok", rests_on="borea:D1"), lambda w: w.premises("atlas", "D1", "borea:D1")):
            w, before, run = self.writer(), self.text(), Writer._run

            def late(me, d, fn, **k):
                if me is w:
                    self.assertIn(os.path.join(self.root, "borea"), k["also"])               # its project is locked too
                    self.writer().challenge("borea", "D1", "leak")
                return run(me, d, fn, **k)
            with mock.patch.object(Writer, "_run", late), self.assertRaises(WriteError):
                call(w)
            self.assertEqual(self.text(), before)
            self.writer().resolve("borea", "D1", "keep")

    def test_every_list_of_decisions_carries_the_objection(self):
        self.decide("Freeze the catalytic histidine during sampling " + "at every step " * 20)
        self.decide("Second", rests_on="D1")
        self.decide("Freeze the catalytic histidine during sampling", project="borea")
        self.writer().challenge("atlas", "D1", "leak")
        self.writer().challenge("atlas", "D2", "also")
        tag = self.v.challenge_tag.split("%s")[0]
        self.assertIn(tag, self.cli("dependents", "atlas", "D1")[1])
        self.assertIn(tag, self.cli("history", "atlas", "D1")[1])
        out = self.cli("record", "decide", "atlas", "Third", "ok")[1]
        self.assertEqual(out.count(tag), 2, out)
        res = Writer(self.memory()).decide("borea", "Freeze the catalytic histidine during sampling and heating", "ok")
        self.assertTrue(any(tag in x for x in res["related_lines"]) or not res["related_lines"], res["related_lines"])
        self.assertTrue(all("challenge" in r for r in res["related"] if r["id"] == "atlas:D1"))
        m = self.memory()
        self.assertFalse([x for x in dict((n, r) for n, r, _ in nightly.nightly(m))["shared across projects"] if "atlas:D1" in x])

    def test_only_an_active_decision_can_be_challenged(self):
        self.decide(self.v.hold_marker + " tentative")
        self.assertEqual(self.cli("record", "challenge", "atlas", "D1", "x")[0], 2)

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
        self.cfg["scenes"] = [{"name": "submit", "operation": r"^Bash .*submit ", "step": r"stop:^(?:Bash|exec_command) .*check\.sh ",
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

    def test_a_scene_can_hold_its_first_call_and_a_held_call_is_no_step(self):
        rules = self.cfg["scenes"][0]["rules"]
        self.cfg["scenes"].append({"name": "publish", "operation": r"^Bash .*publish ", "step": "hold", "projects": "*", "rules": rules})
        self.cfg["scenes"].append({"name": "check", "operation": r"^Bash .*check\.sh ", "step": "hold", "projects": "*", "rules": rules})
        RefIndex(Memory(self.cfg, self.config)).refresh()
        self.assertTrue(self.send("PreToolUse", command="publish a"))
        self.assertFalse(self.send("PreToolUse", command="publish a"))
        self.assertTrue(self.send("PreToolUse", command="check.sh v15.md"))                 # held: it did not run
        self.assertTrue(self.submit())
        self.assertFalse(self.send("PreToolUse", command="check.sh v15.md"))
        self.assertFalse(self.submit())

    def test_every_form_of_a_file_name_takes_the_check_back(self):
        many = " ".join("a%03d.md" % i for i in range(300))
        for tool, command, name in (("Bash", "check.sh README v15.md", "README"), ("Bash", 'check.sh "my draft.md" v15.md', "my draft.md"),
                                    ("Bash", 'check.sh "a=b.md" v15.md', "a=b.md"), ("Bash", "check.sh --in=v15.md", "v15.md"),
                                    ("Bash", "check.sh %s v15.md" % many, "v15.md"), ("Bash", "bash -lc 'check.sh v15.md'", "v15.md"), ("Bash", "bash -ce 'check.sh v15.md'", "v15.md"),
                                    ("Bash", 'r="$(check.sh v15.md)"', "v15.md"), ("Bash", "r=`check.sh v15.md`", "v15.md"),
                                    ("Bash", "check.sh $'v15.md'", "v15.md"),
                                    ("Bash", "bash -c 'check.sh \"my draft.md\"'", "my draft.md"), ("Bash", "check.sh a=b.md # don't publish yet", "a=b.md"),
                                    ("Bash", "check.sh my\\ draft.md", "my draft.md"), ("Bash", "check.sh v1\\\n5.md", "v15.md"), ("Bash", "check.sh 'Alice'\\''s.md'", "Alice's.md"),
                                    ("Bash", "check.sh " + "x" * 30000, "v15.md"), ("exec_command", ["check.sh", "Alice's.md"], "Alice's.md"),
                                    ("exec_command", ["check.sh", "v1(5).md"], "v1(5).md"), ("exec_command", None, "v15.md")):
            i = {"command": command} if command else {"cmd": "check.sh v15.md"}
            self.send("PreToolUse", name=tool, **i)
            self.assertFalse(self.submit(), command)
            self.send("PreToolUse", name=tool, **i)
            if len(str(command)) < 20000:
                self.send("PreToolUse", name="Edit", file_path=os.path.join(self.root, "other.md"), old_string="a", new_string="b")
                self.assertFalse(self.submit(), command)
            self.send("PreToolUse", name="Edit", file_path=os.path.join(self.root, name), old_string="a", new_string="b")
            self.assertTrue(self.submit(), command)

    def test_a_check_kept_by_an_older_version_is_asked_for_again(self):
        self.send("PreToolUse", command="check.sh v15.md")
        path = os.path.join(self.root, "state", "hook", "s.json")
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        state["steps"] = {k: x[:2] for k, x in state["steps"].items()}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)
        self.assertTrue(self.submit())

    def test_the_latest_check_counts_by_whole_names_and_any_editing_tool(self):
        self.send("PreToolUse", command="check.sh a.md")
        self.send("PreToolUse", command="check.sh v15.md")
        self.send("PostToolUseFailure", command="check.sh v15.md")
        self.assertTrue(self.submit())
        self.send("PreToolUse", command="check.sh v15.md.bak")
        self.send("PreToolUse", name="Edit", file_path=os.path.join(self.root, "v15.md"), old_string="a", new_string="b")
        self.assertFalse(self.submit())                                                     # another file's check
        self.send("PreToolUse", command="check.sh " + "x" * 3000 + " v15.md")
        self.send("PreToolUse", name="apply_patch", patch="*** Begin Patch\n*** Update File: v15.md\n@@\n-a\n+b\n*** End Patch")
        self.assertTrue(self.submit())


if __name__ == "__main__":
    unittest.main()
