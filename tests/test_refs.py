"""References: what points to a file, broken references, papers cited and used, the map, decisions, obsolete citations."""

import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from helpers import harness_copy
from research_mem import refs, sources
from research_mem.core import Memory

HARNESS_BIN = os.environ.get("MEMOTREE_HARNESS_BIN", "")     # a harness's bin/ to compare with (optional)


def write(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode, encoding="utf-8") as f:
        f.write(text)


class RefsTest(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.work = tempfile.mkdtemp(prefix="researchmem_w_")
        r, self.alpha, self.beta = self.root, os.path.join(self.root, "projects", "alpha"), os.path.join(self.root, "projects", "beta")
        kin = os.path.join(r, "bookshelf", "enzymes", "kinetics")
        # Lee cites Smith by DOI; Smith's ABSTRACT.md records where it was used
        write(os.path.join(kin, "Lee_2021_barriers", "ABSTRACT.md"),
              "\n## 注意・特筆すべき点\n- The rates come from Smith (doi:10.1000/example.1).\n", "a")
        write(os.path.join(kin, "Smith_2020_rates", "ABSTRACT.md"),
              "\n## project との関わり\n- alpha：the trial run (%s)\n" % os.path.join(self.alpha, "20261101_trial", "README.md"), "a")
        # the alpha track cites Smith by record name, a replaced decision (D1) and a retracted one (D4)
        write(os.path.join(self.alpha, "AGENTS.md"), "- 2026-01-12：kcat from Smith_2020_rates; the radius follows D1\n"
              "- 2026-01-13：the third replica of D4 is not run\n", "a")
        # a skill that links a knowledge file, a broken link, and an example link in code
        write(os.path.join(r, "skills", "jobs", "SKILL.md"),
              "\n## 参照\n- See [mdtool](../../knowledge/tools/mdtool.md) for the time step.\n"
              "- An old note: [gone](../../knowledge/tools/gone.md)\n- Write links as `[x](y.md)`.\n"
              "- Kinetics in the shelf: 10.1000/EXAMPLE.1.\n", "a")
        # a file the memory hides: it links mdtool and cites Smith, and must never show up
        write(os.path.join(r, "skills", "jobs", "references", "secret.md"),
              "# secret\n\n## x\nsee [mdtool](../../../knowledge/tools/mdtool.md) and 10.1000/example.1\n")
        # a malformed line under a topic of beta's decisions, and a LOG heading without a date
        write(os.path.join(self.beta, "DECISIONS.md"), "メモ：あとで決める\n", "a")
        write(os.path.join(self.beta, "LOG.md"), "# beta LOG\n\n## 未整理の話\n- x\n")
        self.cfg = {"store": os.path.join(self.work, "store"), "state_dir": os.path.join(self.work, "state"),
                    "language": "ja", "sources": [{"type": "harness", "home": r}],
                    "exclude_paths": [os.path.join(r, "skills", "jobs", "references", "secret.md")]}
        self.m = Memory(self.cfg, "test")
        self.m.refresh()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)


    def test_map_table_skips_comment_rows(self):
        d = tempfile.mkdtemp(prefix="researchmem_tbl_")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "projects.tsv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("project\ttrack\n# old\t/x/OLD.md\nalpha\t/x/AGENTS.md\n")
        self.assertEqual([r["project"] for r in refs._table(path)], ["alpha"])
    def test_pointing_to_by_name_alias_and_path(self):
        skill = os.path.join(self.root, "skills", "jobs", "SKILL.md")
        mdtool = os.path.join(self.root, "knowledge", "tools", "mdtool.md")
        for q in ("mdtool", "mdtool.md", "MDTool", "エムディーツール", mdtool):
            rows = refs.pointing_to(self.m, q)
            self.assertIn(skill, {x["source"].rsplit(":", 1)[0] for x in rows}, q)
            self.assertTrue(all(x["target"] == mdtool for x in rows), q)
        self.assertFalse([x for x in refs.pointing_to(self.m, "mdtool") if "secret" in x["source"]])
        self.assertFalse([x for x in refs.pointing_to(self.m, "mdtool") if x["source"].startswith(skill) and "`" in x["line"]])

    def test_pointing_to_a_shelf_record_and_directory(self):
        track = os.path.join(self.alpha, "AGENTS.md")
        rows = refs.pointing_to(self.m, "Smith_2020_rates")
        self.assertIn(track, {x["source"].rsplit(":", 1)[0] for x in rows})
        self.assertEqual(refs.pointing_to(self.m, "no_such_thing"), [])

    def test_check(self):
        out = refs.check(self.m)
        gone = os.path.join(self.root, "knowledge", "tools", "gone.md")
        self.assertTrue(any(x.startswith("存在しない path: ") and x.endswith(gone) for x in out), out)
        self.assertFalse([x for x in out if "secret" in x])
        self.assertTrue(any("形に合わない行（DECISIONS.md）\tメモ：あとで決める" in x for x in out), out)
        self.assertTrue(any("形に合わない行（LOG の日付の無い節）\t## 未整理の話" in x for x in out), out)
        self.assertFalse([x for x in out if "y.md" in x])          # the example in backticks

    def test_check_placement(self):
        write(os.path.join(self.root, "knowledge", "loose.md"), "# loose\n")
        write(os.path.join(self.root, "knowledge", "tools", "unlisted.md"), "# unlisted\n")
        os.makedirs(os.path.join(self.root, "bookshelf", "enzymes", "kinetics", "Pdf_only_2022"))
        write(os.path.join(self.root, "bookshelf", "enzymes", "kinetics", "Pdf_only_2022", "paper.pdf"), "%PDF")
        m = Memory(self.cfg, "test")
        m.refresh()
        out = refs.refs_check(m)
        self.assertTrue(any(x.startswith("区分の外にある知識の file") and x.endswith("loose.md") for x in out), out)
        self.assertTrue(any(x.startswith("INDEX に載っていない") and "unlisted.md" in x for x in out), out)
        self.assertTrue(any(x.startswith("ABSTRACT.md の無い record") and x.endswith("Pdf_only_2022") for x in out), out)

    def test_cites(self):
        lee = os.path.join(self.root, "bookshelf", "enzymes", "kinetics", "Lee_2021_barriers", "ABSTRACT.md")
        got = refs.cites(self.m, lee)
        self.assertEqual([(x["paper"], x["record"]) for x in got], [("10.1000/example.1", "enzymes/kinetics/Smith_2020_rates")])
        track = refs.cites(self.m, os.path.join(self.alpha, "AGENTS.md"))
        self.assertEqual({x["paper"] for x in track}, {"10.1000/example.1"})
        self.assertEqual(refs.cites(self.m, os.path.join(self.root, "skills", "jobs", "references", "secret.md")), [])

    def test_used_in(self):
        for q in ("10.1000/example.1", "https://doi.org/10.1000/EXAMPLE.1", "Smith_2020_rates", "enzymes/kinetics/Smith_2020_rates"):
            res = refs.used_in(self.m, q)
            sources = {x["source"].rsplit(":", 1)[0] for x in res["lines"]}
            self.assertIn(os.path.join(self.alpha, "AGENTS.md"), sources, q)
            self.assertIn(os.path.join(self.root, "skills", "jobs", "SKILL.md"), sources, q)
            self.assertIn(os.path.join(self.root, "bookshelf", "enzymes", "kinetics", "Lee_2021_barriers", "ABSTRACT.md"), sources)
            self.assertFalse([s for s in sources if "secret" in s])
            self.assertTrue(any("[project との関わり]" in x for x in res["usage"]), res["usage"])
            self.assertTrue(any("[使った数値・記述と出典]" in x for x in res["usage"]), res["usage"])
        self.assertEqual(refs.used_in(self.m, "nothing_like_it"), {})
        lee = refs.used_in(self.m, "arXiv:2101.00001")
        self.assertEqual(lee["paper"], "Lee_2021_barriers")

    def test_edges(self):
        lee = os.path.join(self.root, "bookshelf", "enzymes", "kinetics", "Lee_2021_barriers", "ABSTRACT.md")
        self.assertEqual([e[:3] for e in refs.edges(self.m, cites_path=lee)], [("Lee_2021_barriers", "cites", "10.1000/example.1")])
        es = refs.edges(self.m, used_in_paper="10.1000/example.1")
        self.assertIn(("10.1000/example.1", "used-in", os.path.join(self.alpha, "20261101_trial", "README.md")), [e[:3] for e in es])
        self.assertIn((os.path.join(self.alpha, "AGENTS.md"), "cites", "10.1000/example.1"), [e[:3] for e in es])

    def test_map_rows(self):
        rows = refs.map_rows(self.m)
        self.assertTrue(rows[0].startswith("- project alpha：別名 Alpha, al · track "))
        self.assertIn("· 分野 研究 · enzyme model", rows[0])
        know = [x for x in rows if x.startswith("- 知識 ")]
        self.assertEqual(know, ["- 知識 %s · MD の時間刻みや出力の間隔を決めるとき · 別名：MDTool, md-tool, エムディーツール"
                                % os.path.join(self.root, "knowledge", "tools", "mdtool.md")])
        self.assertIn("- 本棚 enzymes：酵素の速度論（%s）" % os.path.join(self.root, "bookshelf", "enzymes", "INDEX.md"), rows)
        self.assertEqual(refs.map_rows(self.m, ["md-tool の設定"]), know)
        self.assertEqual([x[:15] for x in refs.map_rows(self.m, ["al", "enzymes"])], ["- project alpha", "- 本棚 enzymes：酵素"])
        self.assertEqual(refs.map_rows(self.m, ["nothing"]), [])

    def test_decisions(self):
        res = refs.decisions(self.m, "Alpha")
        self.assertEqual(res["project"], "alpha")
        self.assertEqual([d["id"] for d in res["decisions"]], ["alpha:D2", "alpha:D3"])
        self.assertEqual(res["decisions"][0]["date"], "2026-01-06")
        d = res["decisions"][0]
        first = "%s\t%s\t有効\t%s\t%s" % (d["id"], d["date"], d["text"], d["source"])
        page = refs.decisions(self.m, "alpha", limit_chars=refs.PAGE + len(first))
        self.assertEqual(len(page["decisions"]), 1)
        self.assertEqual(page["next_offset"], 1)
        self.assertEqual([d["id"] for d in refs.decisions(self.m, "alpha", offset=1)["decisions"]], ["alpha:D3"])
        with open(os.path.join(self.alpha, "DECISIONS.md"), "a", encoding="utf-8") as f:
            f.write("D5 2026-01-20 · 〔保留〕 maybe later · 「あとで」\nD6 2026-01-21 · D2 を置き換え：use r2SCAN · 「r2SCAN で」\n")
        self.m.refresh()
        self.assertEqual([d["id"] for d in refs.decisions(self.m, "alpha")["decisions"]], ["alpha:D3", "alpha:D6"])

    def test_command_line_reads_only_record_files(self):
        """decisions, history and related on the command line read only the projects' record files (light()),
        map no record at all, and they print what the full read gives."""
        p = argparse.ArgumentParser()
        refs.register(p.add_subparsers(dest="cmd"))

        def cli(*argv, stdin=""):
            m, buf = Memory(self.cfg, "test"), io.StringIO()
            with redirect_stdout(buf), patch("sys.stdin", io.StringIO(stdin)):
                self.assertEqual(refs.run(m, p.parse_args(list(argv))), 0)
            return m, buf.getvalue().splitlines()

        m, rows = cli("decisions", "alpha")
        self.assertEqual(m.records, {})                           # the full Memory was never read
        self.assertEqual([r.split("\t")[0] for r in rows[1:]], [d["id"] for d in refs.decisions(self.m, "alpha")["decisions"]])
        with patch.object(sources, "decisions", wraps=sources.decisions) as dec_spy:
            cli("decisions", "alpha")
            self.assertEqual({c.args[0] for c in dec_spy.call_args_list}, {"alpha"})
        with patch.object(sources, "decisions", wraps=sources.decisions) as dec_spy:
            cli("history", "alpha", "D2")
            self.assertEqual({c.args[0] for c in dec_spy.call_args_list}, {"alpha"})
        m, rows = cli("map")
        self.assertEqual(m.records, {})
        self.assertEqual(rows, refs.map_rows(self.m, None))
        _, rows = cli("history", "alpha", "D2")
        self.assertEqual(len(rows), len(refs.history(self.m, "alpha", "D2")["nodes"]) +
                         len(refs.history(self.m, "alpha", "D2")["edges"]))
        lm = self.m.light()
        lm.refresh()
        self.assertFalse([r for r in lm.records.values() if r["kind"] in ("note", "paper", "knowledge", "skill")])
        self.assertTrue(lm.state_dir.endswith(os.path.join("state", "light")))
        _, rows = cli("related", self.beta, stdin="the radius of the cluster")
        if rows:
            self.assertEqual(rows[0], self.m.words.related_head)

    def test_obsolete(self):
        out = refs.obsolete(self.m)
        track = os.path.join(self.alpha, "AGENTS.md")
        d1 = [x for x in out if x.startswith(track + ":") and "alpha:D1 " in x]
        self.assertEqual(len(d1), 1, out)
        self.assertIn("alpha:D1 置換済み -> supersedes alpha:D3", d1[0])
        d4 = [x for x in out if "alpha:D4 " in x]
        self.assertTrue(d4 and "alpha:D4 撤回 -> retracts alpha:retract:2026-01-09:" in d4[0], out)
        cited = {k.split(" ")[0] for x in out for k in x.split("\t")[1].split("; ")}
        self.assertEqual(cited, {"alpha:D1", "alpha:D4"})

        # Scientific dispersion suffixes, dataset tags and doctoral year ranges are not decision citations.
        write(os.path.join(self.alpha, "AGENTS.md"),
              "- 2026-01-14：B3LYP-D3, DFT-D3(BJ), PBE0-D4 and D1/V1 cluster sampling; SPRING (D1–D3 在籍中)\n", "a")
        m2 = Memory(self.cfg, "test")
        m2.refresh()
        out2 = refs.obsolete(m2)
        self.assertEqual(out2, out)

    def test_history(self):
        res = refs.history(self.m, "alpha", "D3")
        self.assertEqual([(x["id"], x["state"]) for x in res["nodes"]], [("alpha:D1", "置換済み"), ("alpha:D3", "有効")])
        self.assertEqual(res["edges"], [{"date": "2026-01-08", "rel": "supersedes", "from": "alpha:D3", "to": "alpha:D1"}])
        self.assertEqual(refs.history(self.m, "alpha", "D1")["nodes"], res["nodes"])
        gone = refs.history(self.m, "alpha", "D4")
        self.assertEqual([x["state"] for x in gone["nodes"]], ["撤回", "撤回"])
        self.assertEqual(gone["edges"][0]["rel"], "retracts")
        with self.assertRaises(ValueError):
            refs.history(self.m, "alpha", "D99")

    def test_monthly_decision_history(self):
        path = os.path.join(self.alpha, "log", "2026-01.md")
        write(path, "## 2026-01-07 D2 で訂正\nD5 2026-01-04 · old value\n"
              "## 2026-01-06 D5 で置き換え\n- D6 2026-01-03 · first value\n"
              "## 2026-01-05 撤回：不要\nD7 2026-01-02 · discarded\n"
              "## 2026-01-04 notes\nD8 2026-01-01 · example\n"
              "## 2026-01-03 D2 で確認\nD9 2026-01-01 · another example\n")
        self.m.refresh()
        chain = self.m.read(["alpha:D6"], history=True)["records"]
        self.assertEqual([r["id"] for r in chain], ["alpha:D6"])
        self.assertEqual([r["id"] for r in chain[0]["history"]["chain"]], ["alpha:D6", "alpha:D5", "alpha:D2"])
        nodes = refs.history(self.m, "alpha", "D2")["nodes"]
        self.assertEqual({r["id"]: r["source"] for r in nodes}["alpha:D5"], path + ":2")
        self.assertEqual(self.m.records["alpha:D5"]["status"], "corrected")
        self.assertEqual(self.m.records["alpha:D7"]["status"], "retracted")
        self.assertEqual(self.m.read(["alpha:D8", "alpha:D9"])["records"], [])
        self.assertEqual([r for r in self.m.records.values() if r["source"]["path"] == path and r["kind"] == "log"],
                         sources.log("alpha", path))

    def test_monthly_history_in_records_dir(self):
        path = os.path.join(self.work, "alpha", "log", "2026-01.md")
        write(path, "## 2026-01-07 replaced by D2\nD1 2026-01-01 · old value\n")
        m = Memory(dict(self.cfg, records_dir=self.work, language="en"), "test").light()
        m.refresh()
        self.assertEqual(refs.history(m, "alpha", "D1")["nodes"][0]["source"], path + ":2")
        self.assertEqual(m.records["alpha:D1"]["links"], {"replaced_by": "alpha:D2"})

    def test_monthly_decisions_yield_to_both_decision_files(self):
        path = os.path.join(self.alpha, "log", "2026-01.md")
        write(path, "## 2026-01-07 D3 で訂正\nD1 2026-01-01 · copy\nD2 2026-01-01 · copy\nD5 2026-01-01 · original\n")
        self.m.refresh()
        self.assertFalse(any("duplicate id" in p for p in self.m.problems))
        for group in (self.m.records.values(), sources.project_records("alpha", self.alpha)):
            rows = [r for r in group if r["id"] in ("alpha:D1", "alpha:D2", "alpha:D5")]
            self.assertEqual(sorted(os.path.basename(r["source"]["path"]) for r in rows),
                             ["2026-01.md", "DECISIONS.md", "decisions_replaced.md"])

    def test_monthly_mixed_archive_uses_the_marked_successor(self):
        write(os.path.join(self.alpha, "DECISIONS.md"), "D8 2026-01-11 · D5 を訂正：new value · ok\n", "a")
        path = os.path.join(self.alpha, "log", "2026-01.md")
        write(path, "## 2026-01-18 DECISIONS.md から移した行（置き換え済み・済んだ一回きり）\n"
              "- D5 2026-01-10 · old value\n  - 移した理由：置き換え済み（D8）\n"
              "- D6 2026-01-10 · other note\n  - 移した理由：済んだ一回きり（D8）\n")
        self.m.refresh()
        result = self.m.read(["alpha:D5", "alpha:D6"], history=True)
        self.assertEqual(result["missing"], ["alpha:D6"])
        self.assertEqual(result["records"][0]["status"], "corrected")
        self.assertEqual(refs.history(self.m, "alpha", "D5")["edges"],
                         [{"date": "2026-01-11", "rel": "corrects", "from": "alpha:D8", "to": "alpha:D5"}])

    def test_related(self):
        head = "Related:"
        lines, ids = refs.related(self.m, self.beta, "the cluster radius of the model", head)
        self.assertEqual(ids, ["alpha:D3"])
        self.assertEqual(lines[0], head)
        self.assertTrue(lines[1].startswith("alpha D3 %s:" % os.path.join(self.alpha, "DECISIONS.md")), lines)
        self.assertLessEqual(len("\n".join(lines)), refs.RELATED_MAX)
        self.assertEqual(refs.related(self.m, self.alpha, "the cluster radius of the model", head), ([], []))
        self.assertEqual(refs.related(self.m, self.beta, "nothing in common at all", head), ([], []))

    def test_cli(self):
        p = argparse.ArgumentParser()
        sub = p.add_subparsers(dest="cmd")
        refs.register(sub)
        for argv, code, want in ((["refs", "mdtool"], 0, "\t" + os.path.join(self.root, "knowledge", "tools", "mdtool.md")),
                                 (["refs", "--used-in", "Smith_2020_rates"], 0, "## 引用している記録"),
                                 (["refs", "--edges", "--used-in", "Smith_2020_rates"], 0, "\tused-in\t"),
                                 (["map", "enzymes"], 0, "- 本棚 enzymes："),
                                 (["decisions", "alpha"], 0, "research-mem decisions alpha: 2 件、offset=0"),
                                 (["history", "alpha", "D3"], 0, "2026-01-08\tsupersedes\talpha:D3 -> alpha:D1"),
                                 (["history", "alpha", "3"], 2, ""),
                                 (["refs", "nothing_like_it"], 1, "")):
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(refs.run(self.m, p.parse_args(argv)), code, argv)
            self.assertIn(want, buf.getvalue(), argv)

    def test_compare_with_harness_refs(self):
        """Optional: the same answers as the harness's bin/refs on this fixture (paths compared after the harness's
        own form of its home is replaced by the fixture's)."""
        script = os.path.join(HARNESS_BIN, "refs")
        if not HARNESS_BIN or not os.path.isfile(script):
            self.skipTest("set MEMOTREE_HARNESS_BIN to a harness's bin/ to compare")
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "SHIELD_WORKER", "HARNESS_SUBAGENT")}
        env["HI_HARNESS"] = self.root
        os.remove(os.path.join(self.root, "skills", "jobs", "references", "secret.md"))     # bin/refs has no exclude_paths
        m = Memory(dict(self.cfg, exclude_paths=[]), "test")
        m.refresh()

        def theirs(*args):
            r = subprocess.run([sys.executable, script] + list(args), capture_output=True, text=True, env=env)
            with open(script, encoding="utf-8") as f:
                canon = re.search(r'^CANON = "([^"]+)"', f.read(), re.M).group(1)
            return [line.replace(canon, self.root) for line in r.stdout.splitlines()]

        self.assertTrue(theirs("mdtool") and theirs("--check"))
        mine = sorted("%s\t%s\t%s" % (x["source"].rsplit(":", 1)[0], x["source"].rsplit(":", 1)[1], x["target"])
                      for x in refs.pointing_to(m, "mdtool"))
        self.assertEqual(mine, sorted(theirs("mdtool")))
        lee = os.path.join(self.root, "bookshelf", "enzymes", "kinetics", "Lee_2021_barriers", "ABSTRACT.md")
        self.assertEqual(["%d\t%s\t%s\t%s" % (x["line"], x["paper"], x["record"], x["title"]) for x in refs.cites(m, lee)],
                         theirs("--cites", lee))
        self.assertEqual(sorted(refs.refs_check(m)), sorted(theirs("--check")))
        self.assertEqual(sorted("\t".join(map(str, e)) for e in refs.edges(m, used_in_paper="10.1000/example.1")),
                         sorted(theirs("--edges", "--used-in", "10.1000/example.1")))
        buf = io.StringIO()
        p = argparse.ArgumentParser()
        refs.register(p.add_subparsers(dest="cmd"))
        with redirect_stdout(buf):
            refs.run(m, p.parse_args(["refs", "--used-in", "Smith_2020_rates"]))
        self.assertEqual(buf.getvalue().splitlines(), theirs("--used-in", "Smith_2020_rates"))

    def test_compare_with_harness_kg(self):
        """Optional: kg map, decisions, check and check --obsolete give the same rows on this fixture (kg needs the
        harness's hooks/ and its bin/refs, copied into the fixture)."""
        hooks = os.environ.get("MEMOTREE_HARNESS_HOOKS", "")
        if not HARNESS_BIN or not hooks or not os.path.isfile(os.path.join(HARNESS_BIN, "kg")):
            self.skipTest("set MEMOTREE_HARNESS_BIN and MEMOTREE_HARNESS_HOOKS to a harness's bin/ and hooks/ to compare")
        os.remove(os.path.join(self.root, "skills", "jobs", "references", "secret.md"))     # kg has no exclude_paths
        m = Memory(dict(self.cfg, exclude_paths=[]), "test")
        m.refresh()
        os.makedirs(os.path.join(self.root, "bin"))
        for f in ("refs", "kg"):
            shutil.copy(os.path.join(HARNESS_BIN, f), os.path.join(self.root, "bin", f))
        shutil.copytree(hooks, os.path.join(self.root, "hooks"), ignore=shutil.ignore_patterns("__pycache__", "tests"))
        open(os.path.join(self.root, "hooks", "zones.tsv"), "w").close()
        state = os.path.join(self.root, "state")
        os.makedirs(state, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "SHIELD_WORKER", "HARNESS_SUBAGENT")}
        env.update(HI_HARNESS=self.root, HARNESS_KG=os.path.join(state, "kg.sqlite"), JOBWAIT_STATE=state,
                   HARNESS_CORE=os.path.join(self.root, "AGENTS.md"), HARNESS_ZONES=os.path.join(self.root, "hooks", "zones.tsv"),
                   HARNESS_PROJECTS=os.path.join(self.root, "desk", "projects.tsv"))
        with open(os.path.join(HARNESS_BIN, "refs"), encoding="utf-8") as f:
            canon = re.search(r'^CANON = "([^"]+)"', f.read(), re.M).group(1)

        def kg(*args):
            r = subprocess.run([sys.executable, os.path.join(self.root, "bin", "kg")] + list(args), capture_output=True,
                               text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            return [line.replace(canon, self.root) for line in r.stdout.splitlines()]

        self.assertEqual(refs.map_rows(m), kg("map"))
        self.assertEqual(refs.map_rows(m, ["al", "enzymes"]), kg("map", "al", "enzymes"))
        res = refs.decisions(m, "alpha")
        self.assertEqual(["%s\t%s\t有効\t%s\t%s" % (d["id"], d["date"], d["text"], d["source"]) for d in res["decisions"]],
                         kg("decisions", "alpha")[1:])
        self.assertEqual(refs.obsolete(m), kg("check", "--obsolete"))
        self.assertEqual(refs.format_check(m) + refs.obsolete(m), kg("check"))


if __name__ == "__main__":
    unittest.main()
