"""research-mem visualize: the page's data for the three views (all projects, a project's timeline, the map of the
references between projects and of the files the records name), the self-contained HTML and the switch between English
and Japanese."""

import contextlib
import datetime
import io
import json
import os
import re
import shutil
import tempfile
import unittest

from research_mem import cli, visualize
from research_mem.core import Memory
from research_mem.i18n import set_language

TODAY = datetime.date(2026, 12, 6)

ALPHA_AGENTS = """# alpha

## State
- 2026-12-05: the parser runs on the sample.

## To-do
1. Check the parser on the full set.
2. Write the guide.

## Constraints
S1 Keep the sample input read only (2026-11-20).
"""

ALPHA_DECISIONS = """# alpha — Decisions

## Decisions
D1 2026-11-10 · Parse with the standard library · "No new dependencies"
D2 2026-12-04 · Write the guide in English first · (agent's choice)

## Rejected
× 2026-12-01 · Use a YAML parser · it adds a dependency
"""

ALPHA_LOG = """# alpha — Log

## 2026-12-06 attempt (failed): src/app.py: read the file in one pass
session: test

## 2026-12-05 incident: the parser dropped the last line of src/app.py
- Problem: The last line of /data2/elsewhere/data was lost; see 10.1021/acs.jctc.5b00001 and </script><b>x</b>.
- Fix: Read to the end.

## 2026-12-05 incident (minor): ran the tests without the path, and ran them again

## 2026-12-03 Done: To-do 3
3. Draft the parser in src/app.py.

## 2026-12-02 attempt (worked): docs/guide.md: split the guide by topic

## 2026-11-15 Checked the sample
- The sample has 12 rows.
"""

BETA_DECISIONS = """# beta — Decisions

## Decisions
D1 2026-10-01 · Keep one config file · "One place to look"
"""

GAMMA_AGENTS = """# gamma

## 現状
- 2026-12-01：試料を読んだ。

## 今後の作業
1. 試料を全部読む。

## 本 project 固有の制約
S1 試料は読むだけにする（2026-11-01）。
"""

GAMMA_DECISIONS = """# gamma — 決定

## 決定
D1 2026-11-30 · 標準ライブラリだけで読む · 「依存を増やさない」
"""

GAMMA_LOG = """# gamma — LOG

## 2026-12-02 incident：読み込みで src/read.py の最後の行が落ちた
- 問題：最後の行が落ちた。

## 2026-12-01 完了：今後の作業 2
2. 試料の形を調べる。
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def page_data(html):
    return json.loads(re.search(r"var D = (\{.*?\});\nvar T", html, re.S).group(1))


class VisualizeTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="researchmem_viz_")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.addCleanup(set_language, "en")
        alpha, beta, gamma = (os.path.join(self.work, n) for n in ("alpha", "beta", "gamma"))
        write(os.path.join(alpha, "AGENTS.md"), ALPHA_AGENTS)
        write(os.path.join(alpha, "DECISIONS.md"), ALPHA_DECISIONS)
        write(os.path.join(alpha, "LOG.md"), ALPHA_LOG)
        write(os.path.join(beta, "AGENTS.md"), "# beta\n")
        write(os.path.join(beta, "DECISIONS.md"), BETA_DECISIONS)
        write(os.path.join(gamma, "AGENTS.md"), GAMMA_AGENTS)
        write(os.path.join(gamma, "DECISIONS.md"), GAMMA_DECISIONS)
        write(os.path.join(gamma, "LOG.md"), GAMMA_LOG)
        self.en = self.config("en", [("alpha", alpha), ("beta", beta)])
        self.ja = self.config("ja", [("gamma", gamma)])

    def config(self, language, projects, name=None):
        name = name or language
        cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state-" + name),
               "language": language, "sources": [{"type": "project", "name": n, "root": r} for n, r in projects]}
        path = os.path.join(self.work, name + ".json")
        write(path, json.dumps(cfg))
        return path

    def build(self, path, project=None):
        with open(path, encoding="utf-8") as f:
            return visualize.build(Memory(json.load(f), path), project, today=TODAY)

    def test_all_projects_view(self):
        d = self.build(self.en)
        self.assertEqual([p["name"] for p in d["projects"]], ["alpha", "beta"])
        self.assertEqual(d["start"], {"view": "projects", "project": "alpha"})     # the latest entry is alpha's
        alpha = d["projects"][0]
        self.assertEqual(alpha["counts"], {"decisions": 2, "rejections": 1, "constraints": 1, "log": 2, "incidents": 2,
                                           "attempts": 2, "todos": 2, "recent": 10})
        self.assertEqual(alpha["last"], "2026-12-06")
        self.assertEqual(sum(alpha["weeks"]), 10)
        self.assertEqual(alpha["weeks"][-1], 7)                      # 2026-11-30 .. 2026-12-06
        self.assertEqual(d["months"]["labels"][-1], "Dec")
        self.assertEqual(d["months"]["values"][-3:], [1, 3, 7])       # Oct: beta's D1; Nov: D1, S1, the check
        beta = d["projects"][1]
        self.assertEqual((beta["counts"]["decisions"], beta["last"]), (1, "2026-10-01"))
        self.assertEqual(beta["weeks"][32 - 1 - 66 // 7], 1)          # 66 days before 2026-12-06
        self.assertEqual(sum(beta["weeks"]), 1)
        self.assertEqual(d["band_axis"][-1], [27, "Nov"])           # the week of 2026-11-02 .. 11-08 starts November

    def test_timeline_view(self):
        alpha = self.build(self.en, "alpha")["projects"][0]
        entries = alpha["entries"]
        self.assertEqual([e["d"] for e in entries], sorted((e["d"] for e in entries), reverse=True))
        self.assertEqual([e["k"] for e in entries],
                         ["attempt", "incident", "minor", "decision", "done", "attempt", "rejection", "constraint", "log", "decision"])
        first = entries[0]
        self.assertEqual((first["o"], first["t"], first["x"], first["src"]), ("failed", "read the file in one pass", "src/app.py", "LOG.md:3"))
        incident = entries[1]
        self.assertEqual(incident["t"], "the parser dropped the last line of src/app.py")
        self.assertTrue(incident["x"].startswith("Problem: The last line"))
        done = entries[4]
        self.assertEqual(done["t"], "Draft the parser in src/app.py.")
        d2 = entries[3]
        self.assertEqual((d2["n"], d2["src"]), ("D2", "DECISIONS.md:5"))
        self.assertEqual(entries[7]["n"], "S1")
        self.assertNotIn("s", d2)

    def test_file_map_view(self):
        files = {f["p"]: f for f in self.build(self.en)["projects"][0]["files"]}
        self.assertEqual(sorted(files), ["docs/guide.md", "src/app.py"])      # no directory, no DOI
        app = files["src/app.py"]
        self.assertEqual(app["c"], {"failed": 1, "incident": 1, "log": 1})
        self.assertEqual((app["dir"], app["name"], len(app["e"]), app["rank"], app["hot"]), ("src", "app.py", 3, 203, False))
        self.assertEqual(files["docs/guide.md"]["c"], {"worked": 1})

    def test_references_between_projects(self):
        delta, epsilon = os.path.join(self.work, "delta"), os.path.join(self.work, "epsilon")
        write(os.path.join(delta, "AGENTS.md"), "# delta\n")
        write(os.path.join(delta, "LOG.md"), "# delta — Log\n\n## 2026-12-04 Checked the table\n"
              "- Follows epsilon D1 and epsilon:D1, reads %s/data/table.tsv and /shared/common.md.\n" % epsilon)
        write(os.path.join(epsilon, "AGENTS.md"), "# epsilon\n")
        write(os.path.join(epsilon, "DECISIONS.md"), "# epsilon — Decisions\n\n## Decisions\nD1 2026-11-01 · Keep the table · \"x\"\n")
        write(os.path.join(epsilon, "LOG.md"), "# epsilon — Log\n\n## 2026-12-03 Read /shared/common.md\n- Done.\n")
        d = self.build(self.config("en", [("delta", delta), ("epsilon", epsilon)], "de"))
        self.assertEqual(d["links"], [["delta", "epsilon", 1, 1]])            # one decision cited, one file named
        dp = d["projects"][0]
        self.assertEqual(dp["xr"], [[0, "epsilon", "d", "D1"], [0, "epsilon", "f", "data/table.tsv"]])
        table = [f for f in dp["files"] if f.get("o")][0]
        self.assertEqual((table["o"], table["op"]), ("epsilon", "data/table.tsv"))
        self.assertEqual(d["shared"], [{"p": "/shared/common.md", "by": ["delta", "epsilon"]}])
        common = [f for f in dp["files"] if f["p"] == "/shared/common.md"][0]
        self.assertEqual(common["sh"], ["epsilon"])
        self.assertEqual(self.build(self.en)["links"], [])

    def test_paths_taken_from_japanese_prose(self):
        tidy = visualize._tidy
        self.assertEqual(tidy("詳細は20261004_tsirc/README.mdにある"), "20261004_tsirc/README.md")
        self.assertEqual(tidy("20260929_lys_contacts/にanalyze_contacts.py"), "20260929_lys_contacts/analyze_contacts.py")
        self.assertIsNone(tidy("10/2の最終display_check.jsonは"))                # prose runs through it
        self.assertEqual(tidy("資料/まとめ.pdf"), "資料/まとめ.pdf")               # a name written in Japanese stays
        self.assertEqual(tidy("~/notes/a.md"), "~/notes/a.md")
        key = visualize._file_key
        self.assertEqual(key("詳細は/srv/x/README.md", []), "/srv/x/README.md")
        self.assertEqual(key("/srv/x/table.tsvに記録", []), "/srv/x/table.tsv")
        self.assertEqual(key("受領原本は.archive/a.docx", []), ".archive/a.docx")
        self.assertIsNone(key("1.05/2.10", []))                                  # numbers, not a file

    def test_page_is_self_contained_and_escaped(self):
        html = visualize.render(self.build(self.en))
        self.assertNotIn("<script src", html)
        self.assertNotIn("<link", html)
        self.assertNotIn("</script><b>", html)
        self.assertIn("Copyright (c) 2026 projectmem contributors", html)
        self.assertIn('<html lang="en">', html)
        self.assertEqual(page_data(html)["projects"][0]["name"], "alpha")

    def test_english_and_japanese(self):
        en, ja = self.build(self.en), self.build(self.ja)
        self.assertEqual((en["words"]["viz_nav_files"], ja["words"]["viz_nav_files"]), ("Map", "地図"))
        self.assertEqual(ja["words"]["outcomes"]["failed"], "失敗")
        self.assertEqual(ja["months"]["labels"][-1], "12月")
        self.assertEqual(set(en["words"]), set(ja["words"]))
        gamma = ja["projects"][0]
        self.assertEqual((gamma["counts"]["todos"], gamma["counts"]["constraints"], gamma["counts"]["log"]), (1, 1, 1))
        self.assertEqual([e["k"] for e in gamma["entries"]], ["incident", "done", "decision", "constraint"])
        self.assertEqual(gamma["entries"][0]["t"], "読み込みで src/read.py の最後の行が落ちた")
        self.assertEqual(gamma["entries"][1]["t"], "試料の形を調べる。")
        self.assertEqual([f["p"] for f in gamma["files"]], ["src/read.py"])
        self.assertIn('<html lang="ja">', visualize.render(ja))
        self.assertIn("<title>research-mem の記録</title>", visualize.render(ja))

    def test_command(self):
        out = os.path.join(self.work, "out", "page.html")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["--config", self.en, "visualize", "-o", out, "-p", "beta"]), 0)
        self.assertIn("wrote %s (1 projects)" % out, buf.getvalue())
        with open(out, encoding="utf-8") as f:
            d = page_data(f.read())
        self.assertEqual(d["start"], {"view": "timeline", "project": "beta"})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["--config", self.en, "visualize", "-o", out, "-p", "nowhere"]), 2)
        self.assertIn("unknown project", err.getvalue())

    def test_command_in_japanese(self):
        out = os.path.join(self.work, "page_ja.html")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["--config", self.ja, "visualize", "-o", out]), 0)
        self.assertIn("を作成（project 1 件）", buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit):
            cli.main(["--config", self.ja, "visualize", "--help"])
        self.assertIn("この project のみ（頁は時系列から表示）", buf.getvalue())
        self.assertIn("書き出した file を web browser で表示", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
