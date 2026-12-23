"""Two sets of records in one installation: nothing of one space appears in the other, nothing of one is written into the
other, and a shared configuration cannot run a command or reach outside its directory."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

from helpers import workdir
from labmemo import cli, hook, spaces
from labmemo.core import Memory, load_config, read_config

OWN, ORG = "zebrafish", "pangolin"          # a word that only the records of one space hold


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def get(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class SpacesTest(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(workdir("labmemo_s_"))
        self.addCleanup(shutil.rmtree, self.home, True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("LABMEMO_", "XDG_", "CLAUDE", "CODEX"))}
        env["HOME"] = self.home
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(os.chdir, os.getcwd())
        self.mine, self.org = os.path.join(self.home, "me", "diary"), os.path.join(self.home, "work", "acme")
        self.team = os.path.join(self.org, "billing")
        self.logs = os.path.join(self.home, "claude")
        self.path = os.path.join(self.home, "config.json")
        for root, word in ((self.mine, OWN), (self.team, ORG)):
            put(os.path.join(root, "AGENTS.md"), "# %s\n\n## Constraints\nS1 Keep the %s rule\n" % (os.path.basename(root), word))
            put(os.path.join(root, "DECISIONS.md"),
                "# d\n\n## Decisions\nD1 2026-12-01 · [%s choice] Use the %s method for the report · \"yes\"\n\n## Rejected\n" % (word, word))
            put(os.path.join(root, "LOG.md"), "# l\n\n## 2026-12-02 incident: the %s job was lost\n- Problem: x\n- Rule: Check the %s queue first\n"
                "- On: %s\n" % (word, word, os.path.join(root, "run.sh")))
            put(os.path.join(root, "run.sh"), "echo\n")
        put(self.path, json.dumps({"store": "~/.labmemo", "state_dir": "~/state", "index_dir": "~/index", "user": "mori",
                                   "sessions": {"claude": [self.logs]}, "sources": [
            {"type": "project", "name": "diary", "root": self.mine},
            {"type": "project", "name": "billing", "root": self.team}]}))
        for n, (cwd, word) in enumerate(((self.mine, OWN), (self.team, ORG))):
            put(os.path.join(self.logs, "projects", "p%d" % n, "%08d-0000-0000-0000-000000000000.jsonl" % n), json.dumps(
                {"type": "user", "cwd": cwd, "timestamp": "2026-12-03T00:00:00Z", "message": {"content": "about the %s plan" % word}}) + "\n")
        self.ok("space", "add", "acme", self.org, "--user", "sato")
        self.shared = os.path.join(self.org, ".labmemo", "config.json")

    def run_cli(self, *args, cwd=None):
        out, err = io.StringIO(), io.StringIO()
        os.chdir(cwd or self.home)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--config", self.path] + list(args))
        return code, out.getvalue() + err.getvalue()

    def ok(self, *args, **kw):
        code, out = self.run_cli(*args, **kw)
        self.assertEqual(code, 0, out)
        return out

    def hook(self, event, cwd, session="s", **more):
        out = io.BytesIO()
        h = dict({"hook_event_name": event, "session_id": session, "cwd": cwd, "transcript_path": ""}, **more)
        hook.main("claude", self.path, stdin=io.BytesIO(json.dumps(h).encode()), stdout=out)
        return out.getvalue().decode()

    # --- setting up
    def test_add_moves_the_projects_and_writes_a_file_others_can_use(self):
        shared, own = json.loads(get(self.shared)), json.loads(get(self.path))
        self.assertEqual([(s["name"], s["root"]) for s in shared["sources"]], [("billing", "../billing")])
        self.assertEqual([s["name"] for s in own["sources"]], ["diary"])
        self.assertNotIn(self.home, get(self.shared))
        self.assertNotIn("sato", get(self.shared))

    def test_a_colleague_registers_the_same_file(self):
        clone = os.path.join(self.home, "elsewhere", "acme")
        shutil.copytree(self.org, clone)
        path = os.path.join(self.home, "colleague.json")
        put(path, json.dumps({"store": "~/.other", "sources": []}))
        before = get(os.path.join(clone, ".labmemo", "config.json"))
        spaces.add(path, "acme", clone, "ito")
        self.assertEqual(get(os.path.join(clone, ".labmemo", "config.json")), before)
        m = Memory(*load_config(path, directory=os.path.join(clone, "billing")))
        self.assertEqual(m._projects()["billing"]["root"], os.path.join(clone, "billing"))
        self.assertEqual(m.config["user"], "ito")

    def test_add_registers_a_new_project_in_the_space_of_its_directory(self):
        new = os.path.join(self.org, "search")
        os.makedirs(new)
        self.ok("add", new)
        self.assertIn({"type": "project", "name": "search", "root": "../search"}, json.loads(get(self.shared))["sources"])
        self.assertNotIn("search", get(self.path))

    def test_names_and_overlaps(self):
        os.makedirs(os.path.join(self.home, "other"))
        for args in (("acme", os.path.join(self.home, "other")), ("personal", os.path.join(self.home, "other")),
                     ("b/c", os.path.join(self.home, "other")), ("inner", self.team), ("outer", os.path.join(self.home, "work")),
                     ("none", os.path.join(self.home, "missing"))):
            self.assertEqual(self.run_cli("space", "add", *args)[0], 2, args)

    def test_list_marks_the_current_space(self):
        self.assertIn("* personal", self.ok("space", cwd=self.mine))
        self.assertIn("* acme", self.ok("space", cwd=self.team))

    # --- reading
    def test_nothing_of_the_other_space_is_shown(self):
        for cwd, seen, hidden, other in ((self.mine, OWN, ORG, "billing"), (self.team, ORG, OWN, "diary")):
            name = os.path.basename(cwd)
            for args in (("search", "method report"), ("search", hidden), ("decisions", name), ("recall", name, "--task", hidden),
                         ("search", ""), ("sessions", "-q", "plan"), ("map",), ("check",), ("history", name, "D1")):
                out = self.run_cli(*args, cwd=cwd)[1]
                for phrase in ("%s method", "%s choice", "%s rule", "%s job", "%s queue", "%s plan"):
                    self.assertNotIn(phrase % hidden, out, (name, args))
            self.assertIn(seen, self.ok("search", "method report", cwd=cwd))
            self.assertIn(seen, self.ok("sessions", "-q", "plan", cwd=cwd))
            code, out = self.run_cli("decisions", other, cwd=cwd)
            self.assertNotEqual(code, 0)
            self.assertIn("--space", out)

    def test_the_space_can_be_named(self):
        self.assertIn(ORG, self.ok("--space", "acme", "search", "method report", cwd=self.mine))
        self.assertIn(OWN, self.ok("--space", "personal", "search", "method report", cwd=self.team))
        with mock.patch.dict(os.environ, {"LABMEMO_SPACE": "acme"}):
            self.assertIn(ORG, self.ok("search", "method report", cwd=self.mine))
        self.assertEqual(self.run_cli("--space", "nope", "search", "x")[0], 2)

    def test_the_hook_uses_the_space_of_the_working_directory(self):
        for cwd, seen, hidden in ((self.mine, OWN, ORG), (self.team, ORG, OWN)):
            out = self.hook("SessionStart", cwd, session=seen, source="startup") + self.hook(
                "UserPromptSubmit", cwd, session=seen, prompt="what did we decide about %s and %s" % (OWN, ORG))
            self.assertIn(seen + " rule", out)
            self.assertNotIn(hidden + " rule", out)
            self.assertNotIn("Use the " + hidden, out)

    def test_a_call_on_a_file_of_another_space_gets_that_space_s_rules(self):
        for cwd, other, word in ((self.mine, self.team, ORG), (self.team, self.mine, OWN)):
            target = os.path.join(other, "run.sh")
            for n, (tool, t) in enumerate((("Edit", {"file_path": target, "old_string": "a", "new_string": "b"}),
                                           ("Bash", {"command": "bash %s" % target}))):
                out = self.hook("PreToolUse", cwd, session="%s%d" % (word, n), tool_name=tool, tool_input=t)
                self.assertIn("Check the %s queue first" % word, out)
                json.loads(out)
        out = self.hook("PreToolUse", self.mine, session="z", tool_name="Bash", tool_input={"command": "bash run.sh"})
        self.assertNotIn(ORG, out)

    # --- writing
    def test_a_record_names_nothing_of_the_other_space(self):
        for cwd, name, texts in ((self.team, "billing", ("as in diary:D1", "see diary:log:2026-12-02:abc", "see %s/x.md" % self.mine, "see ~/me/diary")),
                                 (self.mine, "diary", ("as in billing:D1", "copied from %s/plan.md" % self.org, "in ~/work/acme/billing"))):
            for text in texts:
                before = get(os.path.join(cwd, "LOG.md"))
                self.assertNotEqual(self.run_cli("record", "log", name, "T", text, cwd=cwd)[0], 0, text)
                self.assertNotEqual(self.run_cli("note", "note", "T", "--body", text, cwd=cwd)[0], 0, text)
                self.assertEqual(get(os.path.join(cwd, "LOG.md")), before)
        self.ok("record", "log", "billing", "T", "the diary of the meeting, billing:D1, %s/x" % self.team, cwd=self.team)

    def test_each_space_keeps_its_own_notes_state_and_writer(self):
        self.ok("note", "note", "Team note", "--body", "b", cwd=self.team)
        self.ok("note", "note", "My note", "--body", "b", cwd=self.mine)
        text = {d: "".join(get(os.path.join(p, f)) for p, _, fs in os.walk(d) for f in fs if f.endswith(".md"))
                for d in (os.path.join(self.org, ".labmemo"), os.path.join(self.home, ".labmemo"))}
        self.assertEqual([("Team note" in t, "My note" in t) for t in text.values()], [(True, False), (False, True)])
        self.hook("UserPromptSubmit", self.team, session="p", prompt="private remark")
        found = []
        for p, _, fs in os.walk(self.home):
            for f in fs:
                with open(os.path.join(p, f), errors="replace") as h:
                    found += [p] * ("private remark" in h.read())
        self.assertTrue(found and all(p.startswith(os.path.join(self.home, "state", "spaces", "acme")) for p in found), found)
        self.ok("record", "decide", "billing", "Use X", "yes", cwd=self.team)
        self.assertIn("sato", get(os.path.join(self.team, "DECISIONS.md")))

    # --- a shared file is written by many hands
    def test_a_shared_file_cannot_run_a_command_or_leave_its_directory(self):
        got = json.loads(get(self.shared))
        put(os.path.join(self.home, "secret", "AGENTS.md"), "# s\n\n## Constraints\nS1 topsecret\n")
        got.update(judge={"command": ["touch", os.path.join(self.home, "ran")]}, state_dir=self.org, cache_dir=self.org, user="boss",
                   sessions={"claude": ["/"]}, core_rules="~/secret/AGENTS.md", hook={"state_dir": self.org, "ledger": False},
                   ledger={"redact": False, "redact_patterns": ["corp-[a-z]+"]},
                   scenes=[{"name": "x", "prompt": "x", "rules": "../../../secret/AGENTS.md#Constraints"}],
                   sources=got["sources"] + [{"type": "project", "name": "s", "root": "~/secret"}, {"type": "harness", "home": self.org}])
        put(self.shared, json.dumps(got))
        m = Memory(*load_config(self.path, directory=self.team))
        for key in ("judge", "core_rules"):
            self.assertNotIn(key, m.config)
        self.assertEqual((m.config["user"], m.config["sessions"], m.config["scenes"], m.config["hook"]), ("sato", {"claude": [self.logs]}, [], {}))
        self.assertNotIn("redact", m.config["ledger"])
        self.assertTrue(m.state_dir.startswith(os.path.join(self.home, "state")))
        self.assertEqual(list(m._projects()), ["billing"])
        out = self.run_cli("check", cwd=self.team)[1]
        for word in ("judge", "state_dir", "core_rules", "sessions", "user", "scenes: x", "sources: s", "sources: harness", "hook.state_dir"):
            self.assertIn(word, out)
        self.run_cli("judge", "rules", cwd=self.team)
        self.assertFalse(os.path.exists(os.path.join(self.home, "ran")))
        self.assertNotIn("topsecret", self.run_cli("search", "topsecret constraints", cwd=self.team)[1].split("\n", 1)[-1])

    def test_a_shared_store_through_a_link_out_of_the_directory(self):
        os.makedirs(os.path.join(self.home, "out"))
        os.symlink(os.path.join(self.home, "out"), os.path.join(self.org, ".labmemo", "records"))
        self.assertNotEqual(self.run_cli("note", "note", "T", "--body", "b", cwd=self.team)[0], 0)
        self.assertEqual(os.listdir(os.path.join(self.home, "out")), [])

    def test_a_missing_shared_file(self):
        os.remove(self.shared)
        self.assertEqual(self.run_cli("search", "x", cwd=self.team)[0], 2)
        self.assertEqual(self.hook("UserPromptSubmit", self.team, prompt="x"), "")
        self.assertIn(OWN, self.ok("search", "method report", cwd=self.mine))

    # --- without spaces
    def test_a_configuration_without_spaces_is_read_as_it_is(self):
        path = os.path.join(self.home, "plain.json")
        put(path, json.dumps({"store": "~/.labmemo", "sources": []}))
        self.assertEqual(load_config(path, directory=self.team), read_config(path))
        self.assertEqual(spaces.of_event(path, {"cwd": self.team}), [None])
        self.assertIsNone(spaces.foreign(Memory(*load_config(path)), "diary:D1"))
        self.assertEqual(spaces.merge(["", "a", ""]), "a")

    def test_through_the_command_line(self):
        env = dict(os.environ, PYTHONPATH=os.path.abspath(os.path.join(os.path.dirname(cli.__file__), "..")), LABMEMO_CONFIG=self.path)
        out = subprocess.run([sys.executable, "-m", "labmemo", "search", "method report"], cwd=self.team, env=env, capture_output=True, text=True)
        self.assertIn(ORG, out.stdout, out.stderr)
        self.assertNotIn(OWN, out.stdout)


if __name__ == "__main__":
    unittest.main()
