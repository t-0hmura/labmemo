"""Attempts on files (record attempt), the failures the index keeps per file, precheck and the warning before a tool call."""

import contextlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from helpers import harness_copy, workdir
from labmemo import CONSOLE_SCRIPT, cli, hook, selector, sources
from labmemo.core import Memory
from labmemo.index import RefIndex
from labmemo.writer import Writer


def write(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode, encoding="utf-8") as f:
        f.write(text)


class AttemptsTest(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = workdir("researchmem_w_")
        self.alpha = os.path.join(self.root, "projects", "alpha")
        self.script = os.path.join(self.alpha, "20261101_trial", "run_irc.sh")
        write(self.script, "#!/bin/sh\n")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "index_dir": os.path.join(self.work, "index"), "language": "ja",
                    "sources": [{"type": "harness", "home": self.root}]}
        self.cfg_path = os.path.join(self.work, "config.json")
        write(self.cfg_path, json.dumps(self.cfg))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def memory(self):
        return Memory(self.cfg, self.cfg_path)

    def attempt(self, path, what, outcome):
        return Writer(self.memory()).attempt("alpha", path, what, outcome, session="")

    def index(self):
        ix = RefIndex(self.memory())
        ix.refresh()
        return ix

    def tool(self, name, session="s1", agent=None, cwd=None, **kw):
        h = {"hook_event_name": "PreToolUse", "session_id": session, "cwd": cwd or self.work, "tool_name": name,
             "tool_input": kw}
        if agent:
            h["agent_id"] = agent
        out = hook.Hook(self.memory(), "claude").run(h)
        got = json.loads(out)["hookSpecificOutput"] if out else {}
        self.held = got.get("permissionDecision") == "deny"
        return got.get("permissionDecisionReason") or got.get("additionalContext", "")

    def cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--config", self.cfg_path] + list(args))
        return rc, buf.getvalue()

    def test_record_immediately_updates_hook_and_search(self):
        self.cfg["keywords"] = [os.path.join(self.work, "keywords.tsv")]
        write(self.cfg["keywords"][0], "")
        write(self.cfg_path, json.dumps(self.cfg))
        self.index().close()
        memory = self.memory()
        self.assertEqual(memory.search("sunrisequartz")["total"], 0)
        rc, output = self.cli("record", "decide", "alpha", "sunrisequartz orbitzebra", "yes",
                              "--topic", "計算", "--keywords", "sunrisequartz, orbitzebra")
        self.assertEqual(rc, 0, output)
        rid = memory.search("sunrisequartz")["results"][0]["id"]
        prompt = dict(hook_event_name="UserPromptSubmit", session_id="fresh", cwd=self.alpha,
                      prompt="sunrisequartz orbitzebra")
        with self.subTest(record="decision"):
            self.assertIn(rid.split(":")[-1], hook.Hook(self.memory(), "claude").run(prompt))
        rc, output = self.cli("record", "incident", "alpha", "missing", "problem", "--rule", "Lemonrule",
                              "--on", self.script, "--affects", "none", "typo")
        self.assertEqual(rc, 0, output)
        self.assertEqual(memory.search("Lemonrule")["results"][0]["kind"], "incident")
        self.assertIn("Lemonrule", self.tool("Edit", file_path=self.script, new_string="x"))

    def test_an_attempt_is_one_log_heading_read_back_as_an_attempt_on_its_file(self):
        res = self.attempt(self.script, "maxcycles を 200 にした", "failed")
        self.assertEqual(res["written"], ["## %s 試行（失敗）：%s：maxcycles を 200 にした" % (res["written"][0][3:13], self.script)])
        recs = [r for r in sources.log("alpha", os.path.join(self.alpha, "LOG.md")) if r["kind"] == "attempt"]
        self.assertEqual([(r["outcome"], r["files"]) for r in recs], [("failed", [self.script])])
        for bad in (("", "x", "failed"), (self.script, "", "failed"), (self.script, "x", "maybe")):
            with self.assertRaises(Exception):
                self.attempt(*bad)

    def test_an_english_title_and_a_relative_path_are_read_too(self):
        self.assertEqual(sources.attempt("attempt (partial): /a/b.py: raised the cutoff"),
                         ("partial", "/a/b.py", "raised the cutoff"))
        cwd = os.getcwd()
        try:
            os.chdir(os.path.dirname(self.script))
            res = self.attempt("run_irc.sh", "x", "worked")
        finally:
            os.chdir(cwd)
        self.assertIn(self.script, res["written"][0])

    def test_failures_hold_attempts_and_incidents_that_name_the_file_newest_first(self):
        self.attempt(self.script, "maxcycles を 200 にした", "failed")
        self.attempt(self.script, "初期構造を IRC の端にした", "worked")
        write(os.path.join(self.alpha, "LOG.md"), "\n## 2026-01-12 incident：IRC が回らなかった\n"
              "- 問題：20261101_trial/run_irc.sh の walltime が短かった。\n", "a")
        write(os.path.join(self.alpha, "LOG.md"), "\n## 2026-01-11 IRC の手順\n- 20261101_trial/run_irc.sh で流す。\n", "a")
        rows = self.index().failures(self.script)
        self.assertEqual([(k, o) for _, k, o, *_ in rows], [("attempt", "worked"), ("attempt", "failed"), ("incident", "")])
        self.assertEqual(self.index().failures(os.path.join(self.alpha, "other.sh")), [])
        beta = os.path.join(self.root, "projects", "beta", "20261101_trial", "run_irc.sh")   # the same relative path
        self.assertEqual(self.index().failures(beta), [])                                       # in another project
        self.assertEqual([r[1] for r in self.index().failures("/elsewhere/20261101_trial/run_irc.sh")], ["incident"])
        self.assertEqual(rows[2][4], "IRC が回らなかった")                                      # without the prefix

    def test_the_hook_says_a_files_failures_once_per_context_in_one_line(self):
        self.attempt(self.script, "maxcycles を 200 にした", "failed")
        self.attempt(self.script, "trust radius を半分にした", "partial")
        self.index()
        text = self.tool("Edit", file_path=self.script, old_string="a", new_string="b")
        lines = [x for x in text.split("\n") if x.startswith("- " + self.script)]
        self.assertEqual(len(lines), 1)
        self.assertIn("失敗 1・一部成功 1", lines[0])
        self.assertIn("trust radius を半分にした", lines[0])           # the newest first
        self.assertNotIn(self.script, self.tool("Write", file_path=self.script, content="x"))   # once per context
        self.assertIn(self.script, self.tool("Edit", agent="a1", file_path=self.script))       # a subagent's own
        self.assertIn(self.script, self.tool("Bash", session="s2", command="qsub run_irc.sh",
                                             cwd=os.path.dirname(self.script)))                # a command runs it

    def test_changed_attempt_text_renews_warning_with_same_id(self):
        self.attempt(self.script, "original", "failed")
        ix = self.index()
        rid = ix.failures(self.script)[0][5]
        self.assertIn("original", self.tool("Edit", file_path=self.script))
        with ix.db:
            ix.db.execute("UPDATE fail SET title=? WHERE id=?", ("corrected", rid))
        self.assertIn("corrected", self.tool("Edit", file_path=self.script))
        self.assertNotIn("corrected", self.tool("Edit", file_path=self.script))

    def test_the_failure_line_comes_again_after_a_compaction_or_a_new_record(self):
        self.attempt(self.script, "maxcycles を 200 にした", "failed")
        self.index()
        self.assertIn("失敗 1", self.tool("Edit", file_path=self.script))
        self.assertNotIn(self.script, self.tool("Edit", file_path=self.script))                # shown in this context
        hook.Hook(self.memory(), "claude").run({"hook_event_name": "SessionStart", "session_id": "s1",
                                                "cwd": self.work, "source": "compact"})
        self.assertIn("失敗 1", self.tool("Edit", file_path=self.script))                       # a new context
        self.attempt(self.script, "trust radius を半分にした", "failed")
        self.index()
        self.assertIn("失敗 2", self.tool("Edit", file_path=self.script))                       # what it says changed

    def test_the_hook_checks_written_files_and_executed_scripts(self):
        self.attempt(self.script, "walltime が短かった", "failed")
        self.index()
        cwd = os.path.dirname(self.script)
        line = "- " + self.script + "：失敗 1"
        commands = ("grep -n x run_irc.sh", "ls -l run_irc.sh", "tail run_irc.sh", "cat run_irc.sh",
                    "sed -n '1p' run_irc.sh", "git log -- run_irc.sh", "cat <run_irc.sh",
                    "cp run_irc.sh other.sh", "mv run_irc.sh other.sh", "ln -s run_irc.sh other.sh",
                    "install run_irc.sh other.sh", "touch -r run_irc.sh other.sh", "python -c 'pass' run_irc.sh",
                    "sh -lc 'exit' run_irc.sh", "sed -i -f run_irc.sh other.sh", "echo '>' run_irc.sh",
                    "cat <<'END'\nrm run_irc.sh\nEND")
        for command in commands:
            with self.subTest(command=command):
                self.assertNotIn(line, self.tool("Bash", cwd=cwd, command=command))
        commands = ("> run_irc.sh", "echo x>>run_irc.sh", "printf x | tee -a run_irc.sh",
                    "sed -i '1d' run_irc.sh", "sed -ni -e '1p' run_irc.sh", "rm -- run_irc.sh",
                    "mv from.sh run_irc.sh", "cp -d from.sh run_irc.sh", "ln -s from.sh run_irc.sh",
                    "install -m 755 from.sh run_irc.sh", "truncate -s 0 run_irc.sh", "touch run_irc.sh",
                    "python run_irc.sh", "python3 -B run_irc.sh", "python3 -X dev run_irc.sh",
                    "bash run_irc.sh", "sh run_irc.sh", "zsh run_irc.sh", "perl run_irc.sh",
                    "Rscript run_irc.sh", "node run_irc.sh", "./run_irc.sh",
                    "qsub -N test -o report.log run_irc.sh", "sbatch --time 01:00:00 run_irc.sh",
                    "bsub -q batch run_irc.sh", "timeout -k 1s 5s ./run_irc.sh", self.script,
                    "cat <<'END'\nAn unmatched ' in the body\nEND\nprintf '' > run_irc.sh",
                    "apply_patch <<'PATCH'\n*** Begin Patch\n*** Delete File: run_irc.sh\n*** End Patch\nPATCH")
        for i, command in enumerate(commands):
            with self.subTest(command=command):
                self.assertIn(line, self.tool("Bash", session="run-%d" % i, cwd=cwd, command=command))
        self.assertIn(line, self.tool("Bash", cwd=self.alpha, command="cd 20261101_trial && ./run_irc.sh"))

    def test_a_labmemo_call_gets_no_failure_line_of_its_own(self):
        console = os.path.join(self.alpha, "bin", CONSOLE_SCRIPT)
        write(console, "#!/bin/sh\n")
        self.attempt(console, "the tool's own upkeep", "failed")
        self.attempt(self.script, "the tool's own upkeep", "failed")
        self.index()
        cwd = os.path.dirname(self.script)
        script, tool = "- " + self.script + "：失敗 1", "- " + console + "："
        self.assertIn(tool, self.tool("Edit", session="edit", file_path=console))      # a write to it still counts
        for i, command in enumerate((
                "labmemo record --help", console + " record --help", "env LANG=C %s record --help" % console,
                "python %s record --help" % console, "cd .. && bin/labmemo record --help",
                "python -m labmemo record --help", "PYTHONPATH=src python3 -m labmemo read alpha:D1",
                '%s record attempt alpha run_irc.sh "x" failed' % console)):
            with self.subTest(command=command):
                text = self.tool("Bash", session="own-%d" % i, cwd=cwd, command=command)
                self.assertNotIn(tool, text)
                self.assertNotIn(script, text)                                          # an argument does not count
        for i, command in enumerate((
                "labmemo read X && python run_irc.sh", "%s read X; ./run_irc.sh" % console,
                "labmemo read X | python run_irc.sh", "python -m labmemo read X\nbash run_irc.sh",
                '%s record attempt alpha run_irc.sh "x" failed && ./run_irc.sh' % console)):
            with self.subTest(command=command):
                text = self.tool("Bash", session="rest-%d" % i, cwd=cwd, command=command)
                self.assertIn(script, text)                                             # the rest of the line counts
                self.assertNotIn(tool, text)

    def test_paths_are_taken_from_write_inputs_and_patches(self):
        self.attempt(self.script, "failed before", "failed")
        self.index()
        cwd = os.path.dirname(self.script)
        delete = "*** Begin Patch\n*** Delete File: run_irc.sh\n*** End Patch"
        move = "*** Begin Patch\n*** Update File: old.sh\n*** Move to: run_irc.sh\n*** End Patch"
        calls = (("Write", {"file_path": self.script}), ("Edit", {"file_path": self.script}),
                 ("MultiEdit", {"file_path": self.script}), ("NotebookEdit", {"notebook_path": self.script}),
                 ("apply_patch", {"patch": delete}), ("apply_patch", {"input": move}))
        for i, (name, data) in enumerate(calls):
            with self.subTest(name=name, data=data):
                self.assertIn("- " + self.script + "：失敗 1",
                              self.tool(name, session="write-%d" % i, cwd=cwd, **data))
        event = {"hook_event_name": "PreToolUse", "session_id": "raw-patch", "cwd": cwd,
                 "tool_name": "apply_patch", "tool_input": delete}
        self.assertIn("- " + self.script + "：失敗 1", hook.Hook(self.memory(), "codex").run(event))
        self.assertNotIn("過去の失敗", self.tool("Read", cwd=cwd, file_path=self.script,
                                               description="*** Delete File: run_irc.sh"))

    def test_directories_and_device_paths_do_not_get_failure_lines(self):
        directory = os.path.dirname(self.script)
        log = os.path.join(self.alpha, "LOG.md")
        missing = os.path.join(directory, "missing")
        self.attempt(missing, "failed before", "failed")
        write(log, "\n## 2026-01-12 incident：these paths have records\n"
              "- 問題：%s /dev/null /proc/self/status\n" % directory, "a")
        ix = self.index()
        for path in (directory, "/dev/null", "/proc/self/status"):
            with self.subTest(path=path):
                self.assertTrue(ix.failures(path))
                self.assertNotIn("過去の失敗", self.tool("Bash", command="> " + path))
        self.assertTrue(ix.failures(missing))
        self.assertNotIn("過去の失敗", self.tool("Bash", command="touch " + missing + "/"))

    def test_shell_paths_keep_quoted_spaces_and_use_the_tool_workdir(self):
        script = os.path.join(os.path.dirname(self.script), "run test.py")
        self.attempt(script, "failed before", "failed")
        self.index()
        for command in ('python "run test.py"', ["python", "run test.py"]):
            with self.subTest(command=command):
                self.assertIn("- " + script + "：失敗 1", self.tool("Bash", session=str(command),
                              command=command, workdir=os.path.dirname(script)))

    def test_a_file_with_only_worked_attempts_gets_no_warning(self):
        self.attempt(self.script, "初期構造を IRC の端にした", "worked")
        self.index()
        self.assertNotIn(self.script, self.tool("Edit", file_path=self.script, old_string="a", new_string="b"))

    def test_precheck_reports_locked_index(self):
        ix = self.index()
        db = sqlite3.connect(ix.path)
        self.addCleanup(db.close)
        db.execute("BEGIN IMMEDIATE")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            rc, out = self.cli("precheck", self.script, "--json")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertIn("precheck", err.getvalue())

    def test_precheck_retries_unreadable_log_and_preserves_cached_rows(self):
        self.attempt(self.script, "first", "failed")
        ix = self.index()
        self.attempt(self.script, "second", "failed")
        log = os.path.join(self.alpha, "LOG.md")
        real_open = open

        def fail_log(path, *args, **kwargs):
            if str(path) == log:
                raise OSError("I/O error")
            return real_open(path, *args, **kwargs)

        for count in (1, 2):  # changed and then unchanged (cached) source
            with mock.patch("builtins.open", fail_log), contextlib.redirect_stderr(io.StringIO()) as err:
                rc, out = self.cli("precheck", self.script)
            self.assertNotEqual(rc, 0)
            self.assertEqual(out, "")
            self.assertIn("precheck", err.getvalue())
            self.assertEqual(len(ix.failures(self.script)), count)
            rc, out = self.cli("precheck", self.script)
            self.assertEqual(rc, 0)
            self.assertIn("second", out)

    def test_precheck_lists_every_attempt_and_search_finds_attempts_by_kind(self):
        self.attempt(self.script, "maxcycles を 200 にした", "failed")
        rc, out = self.cli("precheck", self.script, os.path.join(self.alpha, "none.sh"))
        self.assertEqual(rc, 0)
        self.assertIn("失敗：maxcycles を 200 にした", out)
        self.assertIn("none.sh：失敗・incident の記録なし", out)
        rc, out = self.cli("search", "maxcycles", "-k", "attempt", "--json")
        self.assertEqual([r["kind"] for r in json.loads(out)["results"]], ["attempt"])


    # --- the rules of past incidents --------------------------------------------------------------------
    def incident(self, title, rule, on):
        return Writer(self.memory()).incident("alpha", title, ["問題：x"], "none", "検索の要らない誤記", session="",
                                             rule=rule, on=on)

    def test_a_rule_comes_with_a_write_or_run_of_its_target_once_per_context_and_not_with_a_read(self):
        self.incident("IRC の walltime", "この script を流す前に walltime を 2 倍にする。", [self.script])
        self.index()
        cwd = os.path.dirname(os.path.dirname(self.script))
        reads = (("Read", {"file_path": self.script}), ("Grep", {"pattern": "x", "path": self.script}),
                 ("Bash", {"command": "cat 20261101_trial/run_irc.sh | grep -n walltime"}),
                 ("Bash", {"command": "git -C 20261101_trial log -- run_irc.sh; ls -la 20261101_trial"}),
                 ("exec_command", {"cmd": "head 20261101_trial/run_irc.sh"}))
        for i, (name, data) in enumerate(reads):
            with self.subTest(name=name, data=data):
                self.assertNotIn("walltime を 2 倍", self.tool(name, session="q%d" % i, cwd=cwd, **data))
        for command in ("sort -o out.txt a.txt", "find . -name x -delete", "git checkout run_irc.sh", "python - <<'EOF'\nx\nEOF"):
            with self.subTest(command=command):                            # these write or run
                self.assertFalse(selector.reads_only("Bash", {"command": command}, command, cwd))
        calls = (("Edit", {"file_path": self.script}), ("Bash", {"command": "qsub 20261101_trial/run_irc.sh"}),
                 ("Bash", {"command": "sed -i s/1/2/ 20261101_trial/run_irc.sh"}),
                 ("exec_command", {"cmd": "bash 20261101_trial/run_irc.sh"}))
        for i, (name, data) in enumerate(calls):
            with self.subTest(name=name, data=data):
                text = self.tool(name, session="r%d" % i, cwd=cwd, **data)
                self.assertIn("この file・dir での指示", text)
                self.assertIn("- この script を流す前に walltime を 2 倍にする。（%s · alpha:log:" % self.script, text)
                self.assertNotIn("incident 1", text)                       # the rule, not a failure count
                self.assertNotIn("walltime を 2 倍", self.tool(name, session="r%d" % i, cwd=cwd, **data))   # once
        hook.Hook(self.memory(), "claude").run({"hook_event_name": "SessionStart", "session_id": "r0",
                                                "cwd": cwd, "source": "compact"})
        self.assertIn("walltime を 2 倍", self.tool("Edit", session="r0", cwd=cwd, file_path=self.script))

    def test_the_first_call_on_a_file_with_a_rule_waits_once(self):
        for i in range(8):
            self.incident("失敗 %d" % i, "規則 %d を守る。" % i, [self.script])
        self.incident("dir の失敗", "dir の規則を守る。", [os.path.dirname(self.script)])
        self.index()
        self.assertIn("この操作はまだ実行していない", self.tool("Edit", file_path=self.script))
        self.assertTrue(self.held)
        self.assertIn("を守る。", self.tool("Edit", file_path=self.script))   # what did not fit comes along, not as a second wait
        self.assertFalse(self.held)
        self.tool("Edit", file_path=self.script, agent="a1")                  # a subagent has its own context
        self.assertTrue(self.held)
        self.tool("Read", session="s2", file_path=self.script)
        self.assertFalse(self.held)
        self.assertIn("dir の規則", self.tool("Edit", session="s3", file_path=os.path.join(os.path.dirname(self.script), "new.py")))
        self.assertFalse(self.held)                                           # a directory's rule comes with the call
        self.cfg["hook"] = {"layers": {"hold": False}}
        self.assertIn("を守る。", self.tool("Edit", session="s4", file_path=self.script))
        self.assertFalse(self.held)

    def test_only_precheck_gathers_sibling_rules_in_a_dated_directory(self):
        trial = os.path.dirname(self.script)
        other = os.path.join(trial, "other.py")
        write(other, "x\n")
        self.incident("dir の README", "この dir の README を書く前に track を読む。", [trial])
        self.incident("script の引数", "この script の引数は必ず絶対 path で渡す。", [self.script])
        self.index()
        text = self.tool("Edit", session="d1", cwd=self.work, file_path=other)
        self.assertIn("track を読む", text)                                # the directory above it
        self.assertNotIn("絶対 path で渡す", text)
        self.assertIn("絶対 path で渡す", self.cli("precheck", other)[1])
        self.assertNotIn("track を読む", self.tool("Bash", session="d2", cwd=trial, command="ls"))   # it only reads
        text = self.tool("Bash", session="d3", cwd=trial, command="make")
        self.assertIn("track を読む", text)                                # the working directory
        self.assertNotIn("絶対 path で渡す", text)
        text = self.tool("Edit", session="d4", cwd=trial, file_path=self.script)
        self.assertLess(text.index("絶対 path で渡す"), text.index("track を読む"))

    def test_the_rules_of_the_working_directory_come_only_with_a_command_that_acts_on_it(self):
        trial = os.path.dirname(self.script)
        self.incident("dir の失敗", "dir の規則を守る。", [trial])
        self.index()
        away = os.path.join(self.work, "count.py")
        write(away, "x\n")
        quiet = ("python %s" % away, "export A=1; python3 %s | tail -3" % away, "cat > %s <<'E'\nx\nE\npython %s" % (away, away),
                 "cd %s && ls" % self.work, "cd %s && make" % self.work, "labmemo decisions alpha", "git -C %s push" % self.work,
                 "for i in 1 2; do labmemo decisions alpha --offset $i | cut -c1-9; done", "n=$(grep -c x run_irc.sh); echo $n",
                 "git status -sb; git log -3", "git tag | tail -4", "git stash list", "python - <<'E'\nprint(2 > 1)\nE", "python - <<'E'\nprint(1)\nE", "python -c 'print(1)'", "unknown-tool --help")
        for i, command in enumerate(quiet):
            with self.subTest(command=command):
                self.assertNotIn("dir の規則", self.tool("Bash", session="u%d" % i, cwd=trial, command=command))
        self.assertNotIn("dir の規則", self.tool("Edit", session="u", cwd=trial, file_path=away))
        loud = ((trial, "make"), (trial, "git push origin main"), (trial, "PYTHONPATH=src python -m unittest"),
                (trial, "python - <<'E'\nopen('a', 'w').write('x')\nE"), (trial, "for i in 1 2; do make $i; done"),
                (trial, "git commit -am x"), (trial, "git tag v1"), (trial, "git stash"), (trial, "pytest -q"), (trial, "python run_irc.sh"), (trial, "ls; make | tail -3"),
                (self.work, "cd %s && make" % trial), (self.work, "git -C %s push" % trial))
        for i, (cwd, command) in enumerate(loud):
            with self.subTest(command=command):
                self.assertIn("dir の規則", self.tool("Bash", session="l%d" % i, cwd=cwd, command=command))

    def test_overflow_precheck_reaches_every_omitted_target(self):
        import shlex

        files = [os.path.join(self.alpha, "file%d" % i) for i in range(7)]
        for i, path in enumerate(files):
            self.incident("対象 %d" % i, "対象 %d を確認する。" % i, [path])
        self.index()
        text = self.tool("Bash", command="tee " + shlex.join(files))
        targets = shlex.split(text.split("labmemo precheck ")[1].splitlines()[0])
        self.assertEqual(len(targets), 2)
        out = self.cli("precheck", *targets)[1]
        for i in range(7):
            self.assertIn("対象 %d を確認する。" % i, text + out)

    def test_a_rule_for_a_directory_of_several_projects_stays_there_and_one_without_a_rule_is_not_shown(self):
        projects = os.path.dirname(self.alpha)
        self.incident("全体の grep", "この dir を . から再帰で grep しない。", [projects])
        write(os.path.join(self.alpha, "LOG.md"), "\n## 2026-01-12 incident：指示の無い記録\n- 問題：%s\n" % self.script, "a")
        self.index()
        text = self.tool("Edit", session="s1", cwd=self.work, file_path=self.script)
        self.assertNotIn("再帰で grep", text)                               # not below a directory of several projects
        self.assertNotIn("指示の無い記録", text)
        self.assertNotIn("incident 1", text)
        self.assertIn("再帰で grep", self.tool("Bash", session="s2", cwd=projects, command="make"))

    def test_rules_that_do_not_fit_are_counted_with_the_command_that_lists_them(self):
        for i in range(8):
            self.incident("規則 %d" % i, "この script では手順 %d を守る。" % i, [self.script])
        self.index()
        text = self.tool("Edit", cwd=self.work, file_path=self.script)
        self.assertEqual(text.count("を守る。"), 5)
        self.assertIn("- ほか 3 件：labmemo precheck %s" % self.script, text)
        rc, out = self.cli("precheck", self.script)
        self.assertEqual(out.count("指示：この script では手順"), 8)
        rc, out = self.cli("precheck", "--json", self.script)
        self.assertEqual(sum(r["kind"] == "rule" for r in json.loads(out)[self.script]), 8)

    def failed(self, error, session="f1", interrupt=False, **tool_input):
        h = {"hook_event_name": "PostToolUseFailure", "session_id": session, "cwd": self.work, "tool_name": "Bash",
             "tool_input": tool_input, "error": error, "is_interrupt": interrupt}
        out = hook.Hook(self.memory(), "claude").run(h)
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    def test_a_failed_call_gets_the_rules_its_error_or_its_paths_call_up_once_per_context(self):
        Writer(self.memory()).incident("alpha", "権限の誤り", ["問題：x"], "none", "x", session="", rule="共有の dir には書かない。",
                                       on="none", errors=["Permission  Denied"])
        self.incident("IRC の walltime", "この script を流す前に walltime を 2 倍にする。", [self.script])
        self.index()
        text = self.failed("Exit code 1\nbash: /srv/out: permission denied", command="touch /srv/out")
        self.assertIn("この失敗に合う指示", text)
        self.assertIn("- 共有の dir には書かない。（permission denied · alpha:log:", text)
        self.assertNotIn("walltime", text)
        self.assertEqual(self.failed("permission denied", command="touch /srv/out"), "")          # once per context
        self.assertEqual(self.failed("permission denied", session="f2", interrupt=True), "")
        self.assertIn("walltime を 2 倍", self.tool("Bash", session="f3", command="qsub " + self.script))
        self.assertIn("walltime を 2 倍", self.failed("Exit code 1\nqsub: walltime exceeded", session="f3",
                                                      command="qsub " + self.script))      # once more after the call
        self.assertNotIn("walltime を 2 倍", self.failed("Exit code 2\n%s: line 3: syntax error" % self.script, session="f4",
                                                         command="make"))                 # a path only the error names
        hook.Hook(self.memory(), "claude").run({"hook_event_name": "SessionStart", "session_id": "f1",
                                                "cwd": self.work, "source": "compact"})
        self.assertIn("共有の dir には書かない", self.failed("Permission denied", command="touch /srv/out"))

    def test_record_incident_takes_the_rule_and_the_targets_on_the_command_line(self):
        rc = cli.main(["--config", self.cfg_path, "record", "incident", "alpha", "引数の誤り", "問題：x",
                       "--rule", "この script の引数を確かめる。", "--on", self.script, "--on", os.path.dirname(self.script),
                       "--affects", "none", "検索の要らない誤記"])
        self.assertEqual(rc, 0)
        with open(os.path.join(self.alpha, "LOG.md"), encoding="utf-8") as f:
            log = f.read()
        self.assertIn("- 指示：この script の引数を確かめる。\n- 対象：%s、%s\n" % (self.script, os.path.dirname(self.script)), log)
        for args in (["--affects", "none", "x"], ["--rule", "r", "--affects", "none", "x"],
                     ["--on", "none", "--affects", "none", "x"],
                     ["--rule", "r", "--on", "none", "--error", "short", "--affects", "none", "x"]):
            with self.subTest(args=args):
                self.assertEqual(cli.main(["--config", self.cfg_path, "record", "incident", "alpha", "題", "行"] + args), 2)


    def test_record_rule_gives_an_incident_already_recorded_its_rule_in_place(self):
        log = os.path.join(self.alpha, "LOG.md")
        with open(log, encoding="utf-8") as f:
            seen = f.read()
        k = seen.index("\n## ") + 1
        old = ("## 2026-01-20 incident：古い失敗\n- 問題：x\n- 指示：前の指示\n- 対象：none\n- 影響先：none（誤記）\n"
               "- session：a\n\n")
        write(log, seen[:k] + old + seen[k:])
        m = self.memory()
        m.refresh()
        rid = next(r["id"] for r in m.records.values() if r["title"].endswith("古い失敗"))
        rc, out = self.cli("record", "rule", "alpha", rid, "--rule", "流す前に walltime を確かめる。", "--on", self.script,
                           "--error", "walltime exceeded")
        self.assertEqual(rc, 0, out)
        with open(log, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("## 2026-01-20 incident：古い失敗\n- 問題：x\n- 指示：流す前に walltime を確かめる。\n- 対象：%s\n"
                      "- エラー文：walltime exceeded\n- 影響先：none（誤記）\n- session：a\n" % self.script, text)
        self.assertNotIn("前の指示", text)
        self.assertEqual(text[:k] + text[text.index("\n## ", k) + 1:], seen)          # the other entries stay
        self.index()
        self.assertIn("流す前に walltime を確かめる。", self.tool("Edit", file_path=self.script))
        for args in (["alpha", rid, "--on", self.script], ["alpha", rid, "--rule", "r"], ["alpha", "--rule", "r", "--on", "x"],
                     ["alpha", "alpha:log:2026-01-01:000000", "--rule", "r", "--on", "x"]):
            with self.subTest(args=args):
                self.assertEqual(self.cli("record", "rule", *args)[0], 2)

if __name__ == "__main__":
    unittest.main()
