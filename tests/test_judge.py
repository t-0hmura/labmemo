"""The lightweight model's drafts and checks (judge.py): rule drafts and their approval, the approved cases, relations
between decisions, incident groups and stale records. The model is a stand-in script that answers from a JSON table."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from helpers import harness_copy
from research_mem import cli, judge, nightly
from research_mem.core import Memory
from research_mem.writer import Writer

FAKE = r'''
import json, sys
prompt = sys.stdin.read()
table = json.load(open(sys.argv[1], encoding="utf-8"))
for key, answer in table:
    if key in prompt:
        print("Here is my answer:\n" + json.dumps(answer, ensure_ascii=False))
        break
'''


def write(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode, encoding="utf-8") as f:
        f.write(text)


class JudgeTest(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_j_")
        self.alpha = os.path.join(self.root, "projects", "alpha")
        self.script = os.path.join(self.alpha, "20261101_trial", "run_irc.sh")
        write(self.script, "#!/bin/sh\n")
        self.table = os.path.join(self.work, "answers.json")
        fake = os.path.join(self.work, "fake.py")
        write(fake, FAKE)
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "index_dir": os.path.join(self.work, "index"), "language": "ja",
                    "sources": [{"type": "harness", "home": self.root}],
                    "judge": {"command": [sys.executable, fake, self.table], "timeout": 30}}
        self.cfg_path = os.path.join(self.work, "config.json")
        write(self.cfg_path, json.dumps(self.cfg))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def answers(self, *rows):
        write(self.table, json.dumps(rows, ensure_ascii=False))

    def memory(self):
        m = Memory(self.cfg, self.cfg_path)
        m.refresh()
        return m

    def cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--config", self.cfg_path] + list(args))
        return rc, buf.getvalue()

    def add_incident(self, title, body):
        log = os.path.join(self.alpha, "LOG.md")
        with open(log, encoding="utf-8") as f:
            seen = f.read()
        k = seen.index("\n## ") + 1
        write(log, seen[:k] + "## 2026-01-20 incident：%s\n%s\n\n" % (title, body) + seen[k:])

    def test_the_first_json_object_of_an_answer_is_read(self):
        self.assertEqual(judge.first_json('ok {"a": 1} {"b": 2}'), {"a": 1})
        self.assertEqual(judge.first_json('{bad {"a": [1, {"b": 2}]}'), {"a": [1, {"b": 2}]})
        self.assertIsNone(judge.first_json("none"))

    def test_a_draft_needs_its_evidence_in_the_incident_and_an_existing_target_then_a_person_approves_it(self):
        self.add_incident("walltime の不足", "- 問題：%s を walltime 1 h で流して切れた。\n- 対処：IRC は walltime を 2 倍にする。" % self.script)
        self.add_incident("引数の誤り", "- 問題：%s に引数を渡し忘れた。" % self.script)
        self.answers(["walltime の不足", {"abstain": False, "rule": "この script を流す前に walltime を 2 倍にする。",
                                       "on": [self.script, "/nowhere/x.sh"], "errors": ["walltime exceeded"],
                                       "evidence": "IRC は walltime を 2 倍にする。"}],
                     ["引数の誤り", {"abstain": False, "rule": "引数を確かめる。", "on": [self.script],
                                   "evidence": "引数は必ず 3 つ渡す。"}])                       # not in the incident
        lines = judge.draft_rules(self.memory())
        self.assertEqual(lines[0].split("\n")[:3], ["1. %s" % lines[0].split("\n")[0][3:],
                                                     "   指示：この script を流す前に walltime を 2 倍にする。",
                                                     "   対象：%s" % self.script])
        self.assertEqual(lines[-1], "下書きなし：evidence not in the incident 1")
        rc, out = self.cli("judge", "approve", "1")
        self.assertEqual(rc, 0, out)
        with open(os.path.join(self.alpha, "LOG.md"), encoding="utf-8") as f:
            log = f.read()
        self.assertIn("- 対処：IRC は walltime を 2 倍にする。\n- 指示：この script を流す前に walltime を 2 倍にする。\n- 対象：%s\n"
                      % self.script, log)
        self.assertNotIn("エラー文", log)                                   # an excerpt not in the incident is dropped
        self.assertEqual(judge.approved_cases(self.memory()), [])           # the approved rule reaches its target
        rid = json.loads(open(os.path.join(self.work, "state", "judge", "cases.jsonl")).readline())["id"]
        Writer(self.memory()).incident_rule("alpha", rid, "別の指示にした。", [self.script])
        self.assertEqual(judge.approved_cases(self.memory()), ["- %s：承認した指示が %s に出ない" % (rid, self.script)])
        os.remove(self.script)
        self.assertEqual(judge.approved_cases(self.memory()), ["- %s：対象 %s が無い" % (rid, self.script)])
        self.assertEqual(self.cli("judge", "approve", "9")[0], 2)

    def test_an_abstention_or_no_answer_drafts_nothing(self):
        self.add_incident("一度の誤記", "- 問題：%s の 1 行を誤記した。" % self.script)
        self.answers(["一度の誤記", {"abstain": True}])
        self.assertEqual(judge.draft_rules(self.memory()), ["下書きなし：abstained 1"])
        self.answers()
        self.assertEqual(judge.draft_rules(self.memory()), ["下書きなし：no answer 1"])
        self.cfg.pop("judge")
        write(self.cfg_path, json.dumps(self.cfg))
        self.assertEqual(self.cli("judge", "rules")[0], 2)                  # not configured

    def test_a_relation_is_listed_only_with_its_evidence_and_unrelated_pairs_are_not(self):
        m = self.memory()
        pairs = [(dict(id="alpha:D1", date="2026-01-01", text="the cluster radius is 5 Å"),
                  dict(id="alpha:D3", date="2026-01-08", text="the cluster radius is 6 Å from now"))]
        with mock.patch.object(nightly, "subject_pairs", lambda _m: pairs):
            self.answers(["alpha:D3", {"relation": "supersedes", "confidence": 0.9, "evidence": "radius is 6 Å"}])
            self.assertEqual(judge.relations(m), ["- alpha:D1 と alpha:D3：新しい方が古い方を置き換える可能性（確度 0.90）。"
                                                  "`research-mem read alpha:D1 alpha:D3` で確認"])
            self.answers(["alpha:D3", {"relation": "supersedes", "confidence": 0.9, "evidence": "radius is 7 Å"}])
            self.assertIn("関係が不明", judge.relations(m)[0])                # evidence not in B: uncertain
            self.answers(["alpha:D3", {"relation": "unrelated"}])
            self.assertEqual(judge.relations(m), [])

    def test_a_group_with_a_shared_cause_is_shown_as_the_diff_of_its_rule_lines_and_approved_on_their_targets(self):
        m = self.memory()
        w = Writer(m)
        w.incident("alpha", "README の誤記", ["問題：x"], "none", "誤記", session="", rule="前の指示。", on=[self.script])
        m = self.memory()
        group = sorted((r for r in m.records.values() if r["kind"] == "incident"), key=lambda r: r["id"])
        with mock.patch.object(nightly, "incident_record_groups", lambda _m: [group]):
            ids = [r["id"] for r in group]
            self.answers(["Do they share one cause", {"kind": "shared_cause", "supporting": ids + ["x:none"],
                                                      "rule": "渡す前に check.py scan を流す。"}])
            lines = judge.incident_groups(m)
            self.assertEqual(lines[0], "1. 原因が共通の incident %d 件。指示の行の変更案：" % len(ids))
            self.assertIn("  - 指示：前の指示。", lines)
            self.assertIn("  + 指示：渡す前に check.py scan を流す。  (%s)" % ids[0], lines)
            out = judge.approve(m, 1)
            self.assertTrue(any("--on PATH" in x for x in out))              # the one without targets waits for --on
            self.assertTrue(any("渡す前に check.py scan を流す。" in x for x in out))

    def test_records_on_a_file_changed_by_three_commits_since_or_a_missing_target_are_stale(self):
        repo = os.path.join(self.work, "repo")
        os.makedirs(repo)
        git = lambda *a, **env: subprocess.run(["git", "-C", repo] + list(a), check=True, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL, env=dict(os.environ, **env))
        git("init", "-q")
        f = os.path.join(repo, "model.py")
        for i, day in enumerate(["2026-01-01", "2026-02-01", "2026-02-02", "2026-02-03"]):
            write(f, "x = %d\n" % i)
            stamp = day + "T12:00:00"
            git("add", "model.py")
            git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "c%d" % i,
                GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
        write(os.path.join(self.alpha, "DECISIONS.md"), "D9 2026-01-15 · model.py は %s に置く · 「そこに」\n" % f, "a")
        gone = os.path.join(self.alpha, "20261101_trial", "gone.sh")
        Writer(self.memory()).incident("alpha", "消えた script", ["問題：x"], "none", "誤記", session="",
                                       rule="流す前に確かめる。", on=[gone])
        lines = judge.stale_records(self.memory())
        self.assertIn("- alpha:D9：%s は 3 回の commit で変更（2026-01-15 以降）" % f, lines)
        self.assertTrue(any(x.endswith("対象 %s が無い" % gone) for x in lines), lines)
        self.assertFalse(any("D2" in x for x in lines))

    def test_nightly_runs_the_model_steps_only_when_a_model_is_set(self):
        self.answers()
        names = [s[0] for s in nightly.nightly(self.memory(), rotate=False, catalog=False)]
        self.assertEqual(names[-5:], ["approved cases", "stale records", "rule drafts", "relations", "incident groups"])
        self.cfg.pop("judge")
        names = [s[0] for s in nightly.nightly(Memory(self.cfg, self.cfg_path), rotate=False, catalog=False)]
        self.assertEqual(names[-2:], ["approved cases", "stale records"])


if __name__ == "__main__":
    unittest.main()
