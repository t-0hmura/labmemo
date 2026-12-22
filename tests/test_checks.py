"""Project layout checks and the additional checks shared with the harness tools."""

import datetime
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from helpers import harness_copy, workdir
from research_mem import checks, hook
from research_mem.cli import main
from research_mem.core import Memory
from research_mem.writer import Writer

HARNESS_BIN = os.environ.get("MEMOTREE_HARNESS_BIN", "")     # a harness's bin/ to compare with (optional)


class ProjectLayoutChecks(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.enterContext(patch.dict(os.environ, HOME=str(self.root)))
        self.website = self.root / "website"
        self.thesis = self.root / "thesis"
        self.website.mkdir()
        self.thesis.mkdir()
        self.config_path = self.root / "config.json"
        self.config = {"store": "store", "state_dir": "state",
                       "sources": [{"type": "project", "root": name, "name": name}
                                   for name in ("website", "thesis")]}

    def check(self, *args):
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out:
            status = main(["--config", str(self.config_path), "check", "--json", *args])
        return status, json.loads(out.getvalue())["problems"]

    def test_missing_config_reports_path_and_init_without_creating_it(self):
        with patch.dict(os.environ, RESEARCH_MEM_CONFIG=str(self.config_path)):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["check"]), 1)
            self.assertIn("missing config file", out.getvalue())
            self.assertIn("research-mem init", out.getvalue())
            self.assertNotIn("no problems", out.getvalue())
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--config", str(self.config_path), "check", "--records", "--json"]), 1)
        report = json.loads(out.getvalue())
        self.assertEqual(report["config"], str(self.config_path))
        self.assertIn(str(self.config_path), report["problems"][0])
        self.assertFalse(self.config_path.exists())

    def test_empty_config_suggests_add_in_the_configured_language(self):
        for language in ("en", "ja"):
            self.config = {"language": language, "sources": []}
            status, problems = self.check()
            self.assertEqual(status, 1)
            self.assertIn("research-mem add DIR", problems[0])
            self.assertNotIn("research-mem init", problems[0])

    def test_existing_notes_find_missing_files_and_wrong_heading(self):
        (self.thesis / "CLAUDE.md").write_text("# Thesis notes\n", encoding="utf-8")
        track = self.website / "AGENTS.md"
        track.write_text("## Current state\nMoved the theme.\n## Constraints\n- Keep drafts private.\n",
                         encoding="utf-8")
        decisions = self.website / "DECISIONS.md"
        decisions.write_text("# Website\n\n# Decisions\nD1 2026-11-10 · Use Hugo\n", encoding="utf-8")
        expected = [
            *(f"Missing project file: {self.thesis / name}"
              for name in ("AGENTS.md", "DECISIONS.md", "LOG.md")),
            f'Expected a "## Decisions" section in {decisions}:3',
            f"Missing project file: {self.website / 'LOG.md'}",
        ]
        self.assertEqual(self.check(), (1, expected))
        unnumbered = f"{track}:4\tMalformed line (Constraints)\t- Keep drafts private."
        self.assertEqual(self.check("--records"), (1, expected + [unnumbered]))

    def test_claude_files_without_an_agents_import(self):
        self.config["exclude_paths"] = ["thesis"]
        (self.website / "AGENTS.md").write_text("# Website\n", encoding="utf-8")
        (self.website / "DECISIONS.md").write_text("## Decisions\n", encoding="utf-8")
        (self.website / "LOG.md").touch()
        for name in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"):
            with self.subTest(name=name):
                claude = self.website / name
                claude.parent.mkdir(exist_ok=True)
                claude.write_text("# Claude instructions\n", encoding="utf-8")
                status, problems = self.check()
                self.assertEqual(status, 1)
                self.assertEqual(len(problems), 1)
                self.assertIn(str(claude), problems[0])
                self.assertIn("@AGENTS.md import", problems[0])
        claude.write_text("# Claude instructions\n@AGENTS.md\n", encoding="utf-8")
        self.assertEqual(self.check(), (0, []))

    def test_codex_configured_byte_limit(self):
        self.config["exclude_paths"] = ["thesis"]
        (self.website / "DECISIONS.md").write_text("## Decisions\n", encoding="utf-8")
        (self.website / "LOG.md").touch()
        track = self.website / "AGENTS.md"
        conf = self.root / ".codex" / "config.toml"
        conf.parent.mkdir()
        conf.write_text("project_doc_max_bytes = 65_536\n", encoding="utf-8")
        track.write_bytes(b"x" * 65536)
        self.assertEqual(self.check(), (0, []))
        conf.write_text("project_doc_max_bytes = 30001\n", encoding="utf-8")
        self.assertIn("30001", self.check()[1][0])
        conf.write_text("[other]\nproject_doc_max_bytes = 65536\n", encoding="utf-8")
        self.assertIn("32 KiB", self.check()[1][0])
        conf.write_text("project_doc_max_bytes = invalid\n", encoding="utf-8")
        status, problems = self.check()
        self.assertEqual(status, 1)
        self.assertIn("config.toml", problems[0])
        self.assertNotIn("32 KiB", str(problems))

    def test_track_size_reports_each_client_limit_independently(self):
        self.config["exclude_paths"] = ["thesis"]
        (self.website / "DECISIONS.md").write_text("## Decisions\n", encoding="utf-8")
        (self.website / "LOG.md").touch()
        track = self.website / "AGENTS.md"
        for text, expected in [
            ("# Website\n" + "x\n" * 198 + "x" * 32362, []),
            ("x\n" * 201, ["201 lines", "200 lines"]),
            ("字" * 10923, ["32769 bytes", "32 KiB"]),
            ("x\n" * 200 + "字" * 10923, ["201 lines", "200 lines", "33169 bytes", "32 KiB"]),
        ]:
            with self.subTest(expected=expected):
                track.write_text(text, encoding="utf-8")
                status, problems = self.check()
                self.assertEqual(status, int(bool(expected)))
                self.assertEqual(len(problems), len(expected) // 2)
                for value, problem in zip(expected[::2], problems):
                    self.assertIn(value, problem)
                for value, problem in zip(expected[1::2], problems):
                    self.assertIn(value, problem)

    def test_japanese_harness_accepts_the_writers_topic_headings_and_constraint_notes(self):
        harness = harness_copy()
        self.addCleanup(shutil.rmtree, harness)
        alpha = Path(harness) / "projects" / "alpha"
        track = alpha / "AGENTS.md"
        note = "以前の記録も参照。"
        text = track.read_text(encoding="utf-8").replace("\n\n## 参照先", f"\n{note}\n\n## 参照先", 1)
        track.write_text(text, encoding="utf-8")
        self.config.update(language="ja", sources=[{"type": "harness", "home": harness, "exclude_projects": ["beta"]}])

        memory = Memory(self.config, str(self.config_path))
        result = Writer(memory, related=False).decide("alpha", "追加の決定", "この方針で進める", topic="計算")
        self.assertIn("追加の決定", result["written"][0])
        self.assertEqual(self.check(), (0, []))
        status, problems = self.check("--records")
        self.assertEqual(status, 1)
        line = text.splitlines().index(note) + 1
        self.assertIn(f"{track}:{line}\t形に合わない行（本 project 固有の制約）\t{note}", problems)

    def test_a_plain_constraints_heading_reaches_the_hook_and_the_records(self):
        harness = harness_copy()
        self.addCleanup(shutil.rmtree, harness, True)
        track = Path(harness) / "projects" / "alpha" / "AGENTS.md"
        track.write_text(track.read_text(encoding="utf-8").replace("## 本 project 固有の制約", "## 制約", 1),
                         encoding="utf-8")
        self.config.update(language="ja", sources=[{"type": "harness", "home": harness}])
        memory = Memory(self.config, str(self.config_path))
        out = hook.Hook(memory, "claude").event("UserPromptSubmit", {"prompt": "alpha の続き", "cwd": harness}, {})
        self.assertIn("## 制約\nS1 Use an angle restraint", out)
        memory.refresh()
        self.assertIn("alpha:S1", memory.records)

    def test_configured_headings_numbered_constraints_and_hidden_files(self):
        self.config.update(words={"decision_heading": "Choices", "track_constraints": "Ground rules"},
                           exclude_paths=["thesis", "website/LOG.md"])
        (self.website / "DECISIONS.md").write_text("# Website\n\n## Choices for the site\n", encoding="utf-8")
        track = self.website / "AGENTS.md"
        track.write_text("## Ground rules\n* S1 Keep drafts private.\n  This includes screenshots.\n"
                         "## Current state\nSee LOG.md:12.\n", encoding="utf-8")
        self.assertEqual(self.check(), (0, []))
        status, problems = self.check("--records")
        self.assertEqual(status, 1)
        self.assertTrue(any(f"{track}:5" in problem for problem in problems), problems)


class Checks(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = workdir("researchmem_w_")
        self.alpha = os.path.join(self.root, "projects", "alpha")
        self.today = checks.jst_today()
        with open(os.path.join(self.root, "AGENTS.md"), "a", encoding="utf-8") as f:
            f.write("\n## 記録\n- 決定は必ずその場で記録する（とても大事な約束です）\n")
        with open(os.path.join(self.alpha, "AGENTS.md"), "a", encoding="utf-8") as f:
            f.write("\nS3 記録の規則（「決定は必ずその場で記録する（とても大事な約束です）」）\n- 経緯は LOG.md:12 にある\n")
        with open(os.path.join(self.alpha, "LOG.md"), "a", encoding="utf-8") as f:
            f.write("\n## %s incident：試験の取り違え\n- 問題：x\n" % self.today.isoformat())
        with open(os.path.join(self.root, "projects", "beta", "DECISIONS.md"), "w", encoding="utf-8") as f:
            f.write("# beta — 決定と却下\n\n## 決定\n" + "".join("D%d 2026-01-01 · %s\n" % (100 + i, "長い決定の本文" * 30) for i in range(80)))
        self.m = Memory({"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                         "language": "ja", "sources": [{"type": "harness", "home": self.root}]}, "test")
        self.m.refresh()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def test_each_problem(self):
        out = checks.records(self.m, self.today)
        text = "\n".join(out)
        self.assertIn("LOG を行番号で指している（節の見出しで指す）: %s:" % os.path.join(self.alpha, "AGENTS.md"), text)
        self.assertIn("project の現状の S3 の言葉が常時ルールにもある（重複の候補）", text)
        self.assertIn("DECISIONS.md が", text)
        self.assertIn("incident に影響先の行が無い（14 日以内）: %s:" % os.path.join(self.alpha, "LOG.md"), text)
        self.assertIn("incident の総ざらいの記録が無い。その後の incident は 2 件（alpha 2 件）", text)

    def test_same_as_the_harness_tool(self):
        script = os.path.join(HARNESS_BIN, "records_check.py")
        if not HARNESS_BIN or not os.path.isfile(script):
            self.skipTest("set MEMOTREE_HARNESS_BIN to a harness's bin/ to compare")
        r = subprocess.run([sys.executable, script, os.path.join(self.root, "AGENTS.md")], capture_output=True, text=True,
                           env=dict(os.environ, HARNESS_SHELF=os.path.join(self.root, "bookshelf")), timeout=60)
        ours = [l for l in checks.records(self.m, self.today) if "総ざらい" not in l]
        self.assertEqual(sorted(ours), sorted(l for l in r.stdout.splitlines() if l))

    def test_sweep_after_a_review(self):
        with open(os.path.join(self.alpha, "LOG.md"), "a", encoding="utf-8") as f:
            f.write("\n## %s incident の総ざらい\n- 済み\n" % (self.today - datetime.timedelta(days=1)).isoformat())
        self.assertEqual(checks.sweep_due([self.alpha], self.today), "")
        self.assertIn("から 8 日たった", checks.sweep_due([self.alpha], self.today + datetime.timedelta(days=7)))

    def test_hidden_files_are_not_read(self):
        m = Memory(dict(self.m.config, exclude_paths=[self.alpha]), "test")
        self.assertFalse([l for l in checks.records(m, self.today) if self.alpha in l])

    def test_incidents_ignores_reviews_mentions_and_cross_project_pointers(self):
        log = os.path.join(self.root, "projects", "beta", "LOG.md")
        day = self.today.isoformat()
        with open(log, "w", encoding="utf-8") as f:
            f.write(
                f"# beta LOG\n\n"
                f"## {day} incident の総ざらい（59 の原則）\n- 済み\n\n"
                f"## {day} Stop hook の incident の催促の縮小\n- D735 を反映\n\n"
                f"## {day} incident の参照：別 project の失敗（alpha）\n- alpha の LOG を参照\n\n"
                f"## {day} alpha の incident：英語での記載\n- 全文は /path/to/alpha/LOG.md の同じ題の節。\n\n"
                f"## {day} incident：本当に影響先の無い失敗\n- 問題：y\n"
            )
        out = []
        checks.incidents(log, self.today, out, v=self.m.words)
        self.assertEqual(len(out), 1, out)
        self.assertTrue(out[0].endswith(":15"), out)


if __name__ == "__main__":
    unittest.main()
