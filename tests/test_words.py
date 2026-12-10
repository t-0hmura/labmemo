"""Read, write, check and recall records using the English vocabulary."""

import contextlib
import datetime
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research_mem import checks, cli, core, hook, refs, writer
from research_mem.core import Memory
from research_mem.text import units

from helpers import FIXTURES


class EnglishRecords(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.root = self.work / "atlas"
        shutil.copytree(Path(FIXTURES) / "english", self.root)
        self.config = {
            "store": str(self.work / "store"),
            "state_dir": str(self.work / "state"),
            "sources": [{"type": "project", "name": "atlas", "root": str(self.root)}],
        }
        self.m = Memory(self.config)
        self.writer = writer.Writer(self.m, related=False, today="2026-11-28")

    def read_file(self, name):
        return (self.root / name).read_text(encoding="utf-8")

    def test_default_reads_track_and_current_decisions(self):
        self.m.refresh()
        self.assertEqual(self.m.words.language, "en")
        self.assertEqual(self.m.records["atlas:S1"]["text"], "Keep the previous build for one day.")
        self.assertEqual(self.m.records["atlas:track:To-do"]["kind"], "todo")
        self.assertEqual(self.m.records["atlas:track:State"]["kind"], "state")
        self.assertEqual(self.m.records["atlas:D4"]["title"], "Decisions")
        self.assertEqual([r["title"] for r in self.m.records.values() if r["kind"] == "rejection"], ["Rejected"])
        self.assertEqual([r["id"] for r in refs.decisions(self.m, "atlas")["decisions"]], ["atlas:D4", "atlas:D5"])
        self.assertFalse(refs.format_check(self.m))

    def test_reads_archive_and_decision_history(self):
        self.m.refresh()
        for number, state, links in [
            (1, "superseded", {"replaced_by": "atlas:D4"}),
            (2, "corrected", {"replaced_by": "atlas:D5"}),
            (3, "retracted", {}),
        ]:
            with self.subTest(number=number):
                rid = f"atlas:D{number}"
                self.assertEqual(self.m.records[rid]["status"], state)
                self.assertEqual(self.m.records[rid]["links"], links)
                result = refs.history(self.m, "atlas", f"D{number}")
                self.assertEqual(next(n["state"] for n in result["nodes"] if n["id"] == rid), state)
        self.assertEqual(refs.history(self.m, "atlas", "D2")["edges"], [
            {"date": "2026-11-27", "rel": "corrects", "from": "atlas:D5", "to": "atlas:D2"}
        ])

    def test_reads_log_and_incident(self):
        self.m.refresh()
        records = {r["title"]: r for r in self.m.records.values() if r["kind"] in ("log", "incident")}
        self.assertEqual(records["Verified staging"]["kind"], "log")
        incident = records["incident: Stale catalog"]
        self.assertEqual(incident["kind"], "incident")
        self.assertIn("- Affects: Search in staging: it was current.", incident["text"])
        self.assertFalse(checks.records(self.m, datetime.date(2026, 11, 28))[:-1])
        self.assertIn("No incident review is recorded", checks.records(self.m, datetime.date(2026, 11, 28))[-1])

    def test_decide_replace_and_correct(self):
        result = self.writer.decide("atlas", "Keep two builds", "Restore either build", replaces="D4,D5")
        self.assertEqual(result["written"], [
            'D7 2026-11-28 · replaces D4, D5: Keep two builds · "Restore either build"'
        ])
        self.assertIn("## 2026-11-28 replaced by D7\n", self.read_file("log/decisions_replaced.md"))
        self.writer.decide("atlas", "Keep three builds", "Restore any build", corrects="D7")
        self.assertIn("## 2026-11-28 corrected by D8\n", self.read_file("log/decisions_replaced.md"))
        self.m.refresh()
        self.assertEqual(self.m.records["atlas:D7"]["status"], "corrected")
        self.assertEqual(self.m.records["atlas:D8"]["title"], "Decisions")
        self.assertEqual(self.m.records["atlas:D5"]["links"], {"replaced_by": "atlas:D7"})

    def test_reject_and_retract(self):
        result = self.writer.reject("atlas", "Remove staging", "Needed for testing")
        self.assertEqual(result["written"], ["× 2026-11-28 · Remove staging · Needed for testing"])
        self.assertIn("- Rejected: × 2 rejected\n", self.read_file("DECISIONS.md"))
        self.writer.retract("atlas", "D5", "Staging is moving")
        self.assertIn("## 2026-11-28 retracted: Staging is moving\n", self.read_file("log/decisions_replaced.md"))
        self.m.refresh()
        self.assertEqual(self.m.records["atlas:D5"]["status"], "retracted")
        self.assertTrue(any(r["text"] == "Remove staging · Needed for testing" for r in self.m.records.values()))

    def test_done_moves_the_exact_item(self):
        self.writer.done("atlas", 1)
        self.assertNotIn("Verify the backup", self.read_file("AGENTS.md"))
        self.assertIn("2. Check the catalog.", self.read_file("AGENTS.md"))
        self.assertIn("## 2026-11-28 Done: To-do 1\n1. Verify the backup.\n   Keep the verification receipt.\n",
                      self.read_file("LOG.md"))
        self.m.refresh()
        self.assertTrue(any(r["title"] == "Done: To-do 1" and r["kind"] == "log" for r in self.m.records.values()))

    def test_log_and_incident_round_trip(self):
        self.writer.log("atlas", "Verified backup", ["Backup can be restored."], session="test")
        self.writer.incident("atlas", "Missing file", ["Problem: A file was missing.", "Impact: The backup stalled.",
                             "Cause: The path changed.", "Fix: Restored the path."], "Checked staging: same issue",
                             rule="Check the backup path before a run.", on=["/srv/backup", "/srv/backup.conf"])
        self.writer.incident("atlas", "Local failure", ["Problem: Local file was unreadable."], "none", "Local only",
                             rule="Read the file before using it.", on="none")
        log = self.read_file("LOG.md")
        self.assertIn("## 2026-11-28 Verified backup\n- Backup can be restored.\n- session: test\n", log)
        self.assertIn("- Affects: Checked staging: same issue\n", log)
        self.assertIn("- Affects: none (Local only)\n", log)
        self.assertIn("- Rule: Check the backup path before a run.\n- On: /srv/backup, /srv/backup.conf\n", log)
        self.assertIn("- Rule: Read the file before using it.\n- On: none\n", log)
        self.m.refresh()
        titles = {r["title"]: r["kind"] for r in self.m.records.values() if r["kind"] in ("log", "incident")}
        self.assertEqual(titles["Verified backup"], "log")
        self.assertEqual(titles["incident: Missing file"], "incident")
        self.assertEqual(titles["incident: Local failure"], "incident")
        self.assertTrue(all("has no Affects line" not in line for line in checks.records(self.m, datetime.date(2026, 11, 28))))

    def test_hook_shows_english_state_lookup_and_scene(self):
        config = dict(self.config, scenes=[{"name": "deploy", "prompt": "deploy", "rules": str(self.root / "DEPLOY.md")}])
        hk, state = hook.Hook(Memory(config), "codex"), {}
        out = hk.event("UserPromptSubmit", {"prompt": "deploy atlas", "cwd": str(self.work)}, state)
        self.assertIn("research-mem: state of project atlas", out)
        self.assertIn("## Constraints\nS1 Keep the previous build for one day.", out)
        self.assertIn("2 active decisions. List: `research-mem search", out)
        self.assertNotIn("Automate deployment", out)
        out = hk.on_tool({"tool_name": "exec_command", "tool_input": {"cmd": "ls"}, "cwd": str(self.work)}, state)
        self.assertIn('the \\"Required rules\\" section', out)                  # the prompt's scene, with the next call
        self.assertIn(" Check the staging endpoint before deploying.", out)

    def test_english_prompt_that_asks_what_was_decided_shows_the_state_again(self):
        h = hook.Hook(Memory(self.config), "codex")
        state = {}
        head = "research-mem: state of project atlas"
        self.assertIn(head, h.event("UserPromptSubmit", {"prompt": "atlas", "cwd": str(self.work)}, state))
        self.assertNotIn(head, h.event("UserPromptSubmit", {"prompt": "atlas again", "cwd": str(self.work)}, state))
        self.assertIn(head, h.event("UserPromptSubmit", {"prompt": "atlas: what did we decide?", "cwd": str(self.work)}, state))

    def test_overrides_and_legacy_hook_names_are_isolated(self):
        cfg = dict(self.config, words={"track_constraints": "Rules", "track_todo": "Queue", "hook_bhead": "Custom: %s"})
        track = self.root / "AGENTS.md"
        track.write_text(self.read_file("AGENTS.md").replace("Constraints", "Rules").replace("To-do", "Queue"), encoding="utf-8")
        custom = Memory(cfg)
        ja = Memory(dict(self.config, language="ja"))
        cfg["words"]["track_constraints"] = "Changed after loading"
        custom.refresh()
        self.m.refresh()
        self.assertIn("atlas:S1", custom.records)
        self.assertNotIn("atlas:S1", self.m.records)
        self.assertEqual(custom.records["atlas:track:Queue"]["kind"], "todo")
        with patch.object(hook, "BHEAD", "Harness: %s"):                      # the worker's brief
            self.assertIn("Custom:", hook.Hook(custom, "codex").base(str(self.root)))
            self.assertIn("Harness:", hook.Hook(ja, "codex").base(str(self.root)))
            self.assertIn("research-mem: decision lookup and constraints of", hook.Hook(self.m, "codex").base(str(self.root)))
        writer.Writer(custom, today="2026-11-28").done("atlas", 1)
        self.assertIn("Done: Queue 1", self.read_file("LOG.md"))
        self.assertIn("角度", units("角度拘束"))

    def test_cli_uses_config_for_output_and_rejects_bad_vocabulary(self):
        conf = self.work / "config.json"
        conf.write_text(json.dumps(self.config), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["--config", str(conf), "decisions", "atlas"]), 0)
        self.assertIn("2 entries, offset=0", out.getvalue())
        with self.assertRaisesRegex(ValueError, "language"):
            Memory(dict(self.config, language="zz"))
        with self.assertRaisesRegex(ValueError, "unknown words key"):
            Memory(dict(self.config, words={"unknown": "value"}))

    def test_the_language_reaches_the_help_the_messages_and_the_stop_check(self):
        for language, words in (("en", ("usage:", "search records", "unknown project")),
                                ("ja", ("使い方:", "記録を検索", "未知の project"))):
            conf = self.work / ("config-%s.json" % language)
            conf.write_text(json.dumps(dict(self.config, language=language)), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
                cli.main(["--config", str(conf), "--help"])
            with contextlib.redirect_stdout(io.StringIO()) as err, contextlib.redirect_stderr(err):
                cli.main(["--config", str(conf), "search", "x", "-p", "nowhere"])
            text = out.getvalue() + err.getvalue()
            for word in words:
                self.assertIn(word, text)
        transcript = self.work / "t.jsonl"
        transcript.write_text("".join(json.dumps(r) + "\n" for r in (
            {"type": "user", "message": {"content": "fix it"}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "I was wrong about the cutoff."}]}})),
            encoding="utf-8")
        self.assertIn("i was wrong", hook.incident_reason({"transcript_path": str(transcript)}, Memory(self.config).words))

    def test_init_writes_the_chosen_language(self):
        for args, language in (([], "en"), (["--language", "ja"], "ja")):
            conf = self.work / ("init-%s.json" % language)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["--config", str(conf), "init", "--store", str(self.work / "s")] + args), 0)
            self.assertEqual(json.loads(conf.read_text(encoding="utf-8"))["language"], language)

    def test_cli_records_agent_and_user_decisions(self):
        conf = self.work / "config.json"
        conf.write_text(json.dumps(self.config), encoding="utf-8")

        def record(*args):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return cli.main(["--config", str(conf), "record", "decide", "atlas", *args])

        self.assertEqual(record("Keep private staging logs", "--by", "agent"), 0)
        self.assertEqual(record("Compress archived builds", "unused quotation", "--by=agent"), 0)
        self.assertEqual(record("Snapshot the database", "Snapshot nightly", "--by", "user"), 0)
        before = self.read_file("DECISIONS.md")
        self.assertIn("· Keep private staging logs · (agent's choice)", before)
        self.assertIn("· Compress archived builds · (agent's choice)", before)
        self.assertNotIn("unused quotation", before)
        self.assertIn('· Snapshot the database · "Snapshot nightly"', before)
        for args in [("--by", "owner"), ("--by=owner",), ("--by",), ("--by", "user")]:
            with self.subTest(args=args):
                self.assertEqual(record("Some other decision", *args), 2)
        self.assertEqual(self.read_file("DECISIONS.md"), before)

        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["--config", str(conf), "decisions", "atlas"]), 0)
        agent_row, = [line for line in out.getvalue().splitlines() if "Keep private staging logs" in line]
        self.assertIn("[agent's choice]", agent_row)
        user_row, = [line for line in out.getvalue().splitlines() if "Snapshot the database" in line]
        self.assertNotIn("[agent's choice]", user_row)

    def test_custom_index_and_incident_labels_round_trip(self):
        cfg = dict(self.config, words={"index_start": "<!-- Start summary -->", "index_end": "<!-- End summary -->",
                                       "affects_label": "Follow-up", "incident_fix": "Resolution"})
        memory = Memory(cfg)
        w = writer.Writer(memory, today="2026-11-28")
        path = self.root / "DECISIONS.md"
        path.write_text(self.read_file("DECISIONS.md").replace("<!-- Index: generated by record. -->", "<!-- Start summary -->")
                        .replace("<!-- End of index -->", "<!-- End summary -->"), encoding="utf-8")
        w.reject("atlas", "Drop backups", "They are required")
        self.assertIn("<!-- Start summary -->\n- Decisions: D4 (1)", self.read_file("DECISIONS.md"))
        w.incident("atlas", "Missing file", ["Fix: Recovered the file."], "none", "Local only", rule="Check it.", on="none")
        self.assertIn("- Resolution: Recovered the file.\n- Rule: Check it.\n- On: none\n- Follow-up: none (Local only)",
                      self.read_file("LOG.md"))
        issues = checks.records(memory, datetime.date(2026, 11, 28))
        self.assertFalse(any("has no Affects line" in line and line.endswith(":3") for line in issues))

    def test_disk_cache_does_not_reuse_a_different_vocabulary(self):
        with patch.object(core, "BIG", 1):
            self.m.refresh()
            self.assertIn("atlas:S1", self.m.records)
            ja = Memory(dict(self.config, language="ja"))
            ja.refresh()
            self.assertNotIn("atlas:S1", ja.records)
            again = Memory(self.config)
            again.refresh()
            self.assertIn("atlas:S1", again.records)
