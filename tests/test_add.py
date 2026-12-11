"""Project registration and config initialization."""

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from research_mem.cli import main
from research_mem.core import Memory


class AddTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.home / "cfg" / "config.json"
        self.repo = self.home / "work" / "shop"
        self.repo.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "XDG_STATE_HOME": str(self.home / "state")},
                                     clear=True))

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = main(["--config", str(self.config), *args])
        return code, out.getvalue(), err.getvalue()

    def write_config(self, text):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(text, encoding="utf-8")

    def snapshot(self):
        return {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}

    def test_a_directory_with_notes_becomes_a_project(self):
        notes = "# shop\n\n- keep the cart small\n"
        (self.repo / "AGENTS.md").write_text(notes, encoding="utf-8")
        code, out, err = self.cli("add", str(self.repo))
        self.assertEqual(code, 0, err)
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(cfg["sources"], [{"type": "project", "name": "shop", "root": str(self.repo)}])
        self.assertNotIn("hook", cfg)                                          # the config `init` writes
        self.assertEqual((self.repo / "DECISIONS.md").read_text(encoding="utf-8"), "# shop — Decisions\n\n## Decisions\n")
        self.assertEqual((self.repo / "LOG.md").read_text(encoding="utf-8"), "# shop — Log\n")
        self.assertEqual((self.repo / "AGENTS.md").read_text(encoding="utf-8"), notes)
        self.assertNotIn("AGENTS.md", out)
        code, out, err = self.cli("record", "decide", "shop", "Ship on Fridays", "fine by me")
        self.assertEqual(code, 0, err)
        self.assertIn("D1 ", (self.repo / "DECISIONS.md").read_text(encoding="utf-8"))
        m = Memory(config_path=str(self.config))
        m.refresh()
        self.assertEqual(m.resolve("shop"), "shop")

    def test_add_creates_track_that_recall_reads(self):
        for language, headings, placeholder, wrote in (
            ("en", ["Purpose", "State", "To-do", "Constraints"],
             "Summarize the current state of the project.", "research-mem: wrote {}"),
            ("ja", ["目的と結論", "現状", "今後の作業", "本 project 固有の制約"],
             "プロジェクトの進捗を要約します。", "research-mem：{} を作成"),
        ):
            with self.subTest(language=language):
                self.config = self.home / language / "config.json"
                project = self.config.parent / "shop"
                project.mkdir(parents=True)
                track = project / "AGENTS.md"
                self.write_config(json.dumps({"language": language, "records_dir": "records"}))
                code, out, err = self.cli("add", str(project))
                self.assertEqual(code, 0, err)
                self.assertIn(wrote.format(track), out)
                blocks = track.read_text(encoding="utf-8").strip().split("\n\n")
                self.assertEqual(blocks[0], "# shop")
                self.assertEqual(blocks[1::2], [f"## {heading}" for heading in headings])
                self.assertEqual([len(block.splitlines()) for block in blocks[2::2]], [1] * 4)
                code, out, err = self.cli("recall", "shop")
                self.assertEqual((code, err), (0, ""))
                self.assertIn(f"## {headings[1]}\n{placeholder}", out)

    def test_init_force_preserves_registered_sources_and_settings(self):
        previous = {
            "language": "en",
            "sources": [{"type": "project", "name": name, "root": f"../work/{name}"}
                        for name in ("shop", "site")],
            "exclude_paths": ["../work/*/private"],
            "sessions": {"claude": ["../sessions"]},
        }
        original = json.dumps(previous)
        self.write_config(original)
        code, _, err = self.cli("init", "--language", "ja")
        self.assertEqual(code, 2)
        self.assertIn("use --force", err)
        self.assertEqual(self.config.read_text(encoding="utf-8"), original)
        code, out, err = self.cli("init", "--force", "--language", "ja")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("引き継いだ設定項目 sources, exclude_paths, sessions", out)   # in the language just chosen
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(cfg["language"], "ja")
        for key in ("sources", "exclude_paths", "sessions"):
            self.assertEqual(cfg[key], previous[key])

    def test_init_force_replaces_invalid_json(self):
        self.write_config("{")
        code, _, err = self.cli("init", "--force")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["sources"], [])

    def test_init_configures_keywords_for_search_check_and_hooks(self):
        for language, store, word, help_line, added, unchanged, unknown, no_table in (
            ("en", "~/.research-mem", "z", 'Usage: research-mem record keywords ID "word, word"',
             "Added keywords to shop:D1: z", "shop:D1 already has all the supplied keywords",
             "Unknown record ID shop:D99", 'Set "keywords" in the config'),
            ("ja", "store", "軌道共鳴", '使い方: research-mem record keywords ID "語, 語"',
             "shop:D1 にキーワードを追加しました（軌道共鳴）", "shop:D1 には指定のキーワードがすべて登録済みです",
             "記録 ID shop:D99 が見つかりません", '設定の "keywords" に'),
        ):
            with self.subTest(language=language):
                self.config = self.home / language / "config.json"
                project = self.home / language / "shop"
                project.mkdir(parents=True)
                (project / "AGENTS.md").write_text("# shop\n", encoding="utf-8")
                args = ("--store", store) if language == "ja" else ()
                self.assertEqual(self.cli("init", "--language", language, *args)[0], 0)
                cfg = json.loads(self.config.read_text(encoding="utf-8"))
                self.assertEqual(cfg["keywords"], f"{store}/keywords.tsv")
                table = self.config.parent / Path(cfg["keywords"]).expanduser()
                self.assertTrue(table.parent.is_dir())
                self.assertEqual(self.cli("add", str(project))[0], 0)
                self.assertEqual(self.cli("check")[0], 0)
                self.assertEqual(self.cli("hook", "codex", "--dry-run", "--prompt", word, "--cwd", str(project))[0], 0)
                self.assertEqual(self.cli("search", word)[0], 0)
                self.assertFalse(table.exists())

                code, _, err = self.cli("record", "decide", "shop", "Ship on Fridays", "--by", "agent",
                                        "--keywords", "x, y")
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(table.read_text(encoding="utf-8"), "shop:D1\tx, y\n")
                self.assertEqual(self.cli("record", "keywords", "--help"), (0, help_line + "\n", ""))
                self.assertEqual(self.cli("record", "keywords", "shop:D1", f"x, {word}, {word}"),
                                 (0, added + "\n", ""))
                self.assertEqual(self.cli("record", "keywords", "shop:D1", word.upper()), (0, unchanged + "\n", ""))
                code, out, err = self.cli("search", word, "--json")
                self.assertEqual((code, err), (0, ""))
                self.assertEqual([r["id"] for r in json.loads(out)["results"]], ["shop:D1"])
                self.assertEqual(self.cli("check")[0], 0)

                code, out, err = self.cli("record", "keywords", "shop:D99", word)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(unknown, err)
                self.assertEqual(self.cli("record", "keywords", "project:shop", word)[0], 0)          # a project's own
                self.assertIn("project:shop\t%s\n" % word, table.read_text(encoding="utf-8"))
                self.assertEqual(self.cli("record", "keywords", "project:nope", word)[0], 2)
                cfg = json.loads(self.config.read_text(encoding="utf-8"))
                del cfg["keywords"]
                self.write_config(json.dumps(cfg))
                code, out, err = self.cli("record", "keywords", "shop:D1", "another term")
                self.assertEqual((code, out), (2, ""))
                self.assertIn(no_table, err)
                self.assertEqual(table.read_text(encoding="utf-8"), f"shop:D1\tx, y, {word}\nproject:shop\t{word}\n")

    def test_the_config_keeps_its_lines_and_gains_one(self):
        other = self.home / "work" / "site"
        other.mkdir()
        old = ('{\n  "store": "~/.research-mem",\n  "language": "ja",\n  "sources": [\n'
               '    {"type": "project", "name": "site", "root": "%s", "aliases": ["web]"]},\n'
               '    {"type": "bookshelf", "root": "~/papers"}\n  ],\n  "exclude_paths": ["~/work/site/private"]\n}\n' % other)
        self.write_config(old)
        code, _, err = self.cli("add", str(self.repo), "--alias", "店", "--domain", "docs")
        self.assertEqual(code, 0, err)
        new = self.config.read_text(encoding="utf-8")
        line = '    {"type": "project", "name": "shop", "root": "%s", "aliases": ["店"], "domains": ["docs"]}' % self.repo
        self.assertEqual(new, old.replace('"~/papers"}\n', '"~/papers"},\n%s\n' % line))
        self.assertEqual((self.repo / "DECISIONS.md").read_text(encoding="utf-8"), "# shop — 決定\n\n## 決定\n")
        self.assertEqual((self.repo / "LOG.md").read_text(encoding="utf-8"), "# shop — LOG\n")

    def test_an_empty_list_and_a_config_without_one(self):
        for old in ('{\n  "store": "s",\n  "sources": []\n}\n', '{"store": "s", "sources": []}', '{"store": "s"}'):
            with self.subTest(old=old):
                self.write_config(old)
                code, _, err = self.cli("add", str(self.repo))
                self.assertEqual(code, 0, err)
                cfg = json.loads(self.config.read_text(encoding="utf-8"))
                self.assertEqual(cfg, {"store": "s", "sources": [{"type": "project", "name": "shop", "root": str(self.repo)}]})

    def test_a_second_run_changes_nothing(self):
        self.assertEqual(self.cli("add", str(self.repo))[0], 0)
        before = self.snapshot()
        code, out, _ = self.cli("add", str(self.repo), "--name", "other")
        self.assertEqual(code, 0)
        self.assertIn("already registered as shop", out)
        self.assertEqual(self.snapshot(), before)

    def test_files_that_exist_are_kept(self):
        (self.repo / "DECISIONS.md").write_text("my own notes\n", encoding="utf-8")
        code, out, err = self.cli("add", str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertEqual((self.repo / "DECISIONS.md").read_text(encoding="utf-8"), "my own notes\n")
        self.assertIn("kept %s" % (self.repo / "DECISIONS.md"), out)
        self.assertIn("wrote %s" % (self.repo / "AGENTS.md"), out)

    def test_the_working_directory_and_a_name(self):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        code, _, err = self.cli("add", "--name", "store-front")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["sources"][0]["name"], "store-front")
        self.assertTrue((self.repo / "LOG.md").read_text(encoding="utf-8").startswith("# store-front"))

    def test_refusals_write_nothing(self):
        other = self.home / "work" / "site"
        other.mkdir()
        self.write_config('{"store": "s", "sources": [{"type": "project", "name": "site", "root": "%s", "aliases": ["shop"]}]}'
                          % other)
        before = self.snapshot()
        for args, said in ((("add", str(self.repo)), "the name shop is taken"),
                           (("add", str(self.repo), "--name", "site"), "the name site is taken"),
                           (("add", str(self.repo), "--name", "a b"), "characters other than"),
                           (("add", str(self.home / "nowhere")), "is not a directory")):
            with self.subTest(args=args):
                code, _, err = self.cli(*args)
                self.assertEqual(code, 2)
                self.assertIn(said, err)
                self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
