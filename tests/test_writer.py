"""The writer: decisions, rejections, retractions, done to-dos, LOG entries, incidents, the index, the track's 8 KB rule
and LOG.md's monthly move, written as the harness's bin/record and bin/logrotate.py write them, and safe with
concurrent writers.

Set MEMOTREE_HARNESS_BIN to a harness's bin/ (with record and logrotate.py) to also compare the output byte for byte."""

import argparse
import contextlib
import datetime
import fcntl
import io
import multiprocessing
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from research_mem import nightly, writer
from research_mem.core import Memory
from research_mem.writer import WriteError, Writer

HARNESS_BIN = os.environ.get("MEMOTREE_HARNESS_BIN", "")
SESSION = "sess-1234"
TRACK_PLAIN = """# plain — a test project　更新 2026-10-01
root · 決定は DECISIONS.md

## 目的と結論
Find out.

## 現状
- 2026-10-01：the first state.

## 今後の作業
1. Do the first thing.
   with a continuation line
2. Do the second thing.
3. Do the third thing.

## 本 project 固有の制約
なし。
"""


def today():
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%Y-%m-%d")
    except Exception:
        return (datetime.datetime.utcnow() + datetime.timedelta(hours=9)).strftime("%Y-%m-%d")


def make_tree(tmp):
    """A small harness (core and map) with the projects of the harness's own record tests."""
    h = os.path.join(tmp, "harness")
    os.makedirs(os.path.join(h, "desk"))
    rows = []
    for name, alias in (("plain", "Plain, pl"), ("dash", "dash"), ("topic", "topic"), ("nolog", "nolog"),
                        ("tools_dev", "tools, tools_dev")):
        d = os.path.join(tmp, name)
        os.makedirs(d)
        with open(os.path.join(d, "AGENTS.md"), "w", encoding="utf-8") as f:
            f.write(TRACK_PLAIN if name == "plain" else "# %s\n" % name)
        rows.append("%s\t%s\t%s\tx" % (name, alias, os.path.join(d, "AGENTS.md")))
    files = {
        "harness/AGENTS.md": "# core\n\n## 地図\n",
        "harness/desk/projects.tsv": "project\t別名\ttrack\t中身\n" + "\n".join(rows) + "\n",
        "tools_dev/DECISIONS.md": "# tools — 決定と却下\n\n## 決定\n- D1 2026-10-16 · a · 「x」\n",
        "plain/DECISIONS.md": "# plain — 決定と却下\n\n## 決定\nD3 2026-09-22 · 決定 · 三\nD7 2026-09-30 · 決定 · 七\n\n"
                              "## 却下\n× 2026-10-01 · 案 · 理由\n",
        "plain/LOG.md": "# plain LOG\n\n前の月の記録は `log/2026-09.md`。\n\n## 2026-10-10 前の項目\n- D9 2026-09-01 · 決定 · 移した行\n",
        "dash/DECISIONS.md": "# dash\n\n## 決定\n- D12 2026-10-12 · 決定 · 新\n- D10 2026-10-10 · 決定 · 旧\n",
        "topic/DECISIONS.md": "# topic\n\n## モデルと系\nD2 2026-09-02 · 決定 · 二\nD5 2026-09-05 · 決定 · 五\n\n"
                              "## MD の手順\nD4 2026-09-04 · 決定 · 四\n\n## 却下\n",
        "topic/LOG.md": "# topic LOG\n",
        "dash/LOG.md": "# dash LOG\n",
    }
    for rel, text in files.items():
        with open(os.path.join(tmp, rel), "w", encoding="utf-8") as f:
            f.write(text)
    os.chmod(os.path.join(tmp, "topic", "DECISIONS.md"), 0o600)
    return h


def config(tmp, **extra):
    return dict({"store": os.path.join(tmp, "_store"), "state_dir": os.path.join(tmp, "_state"),
                 "language": "ja", "sources": [{"type": "harness", "home": os.path.join(tmp, "harness")}]}, **extra)


def parser():
    p = argparse.ArgumentParser(prog="research-mem")
    sub = p.add_subparsers(dest="cmd", required=True)
    writer.register(sub)
    return p


def run_researchmem(tmp, args, cfg=None):
    """(rc, stdout, stderr) of `research-mem record …` / `research-mem rotate …` run in this process on tree tmp."""
    out, err = io.StringIO(), io.StringIO()
    env = {"CLAUDE_CODE_SESSION_ID": SESSION}
    with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.object(writer.Writer, "_related", return_value=([], [])):
        os.environ.pop("CODEX_THREAD_ID", None)
        rc = writer.run(Memory(cfg or config(tmp), "test"), parser().parse_args(args))
    return rc, out.getvalue(), err.getvalue()


def tree_text(root):
    """{relative path: text} of every file under root except the store and state of research-mem and the empty lock files
    (research-mem also locks the projects that share decision numbers, so it may leave one more)."""
    out = {}
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in ("_store", "_state"))
        for n in fns:
            if n == ".record.lock":
                continue
            p = os.path.join(dp, n)
            with open(p, encoding="utf-8", errors="replace") as f:
                out[os.path.relpath(p, root)] = f.read()
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="researchmem_wr_")
        make_tree(self.tmp)
        self.m = Memory(config(self.tmp), "test")
        self.w = Writer(self.m, related=False)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def text(self, *parts):
        with open(os.path.join(self.tmp, *parts), encoding="utf-8") as f:
            return f.read()


class Formats(Base):
    def test_a_name_of_two_projects_is_ambiguous_not_unknown(self):
        tsv = os.path.join(self.tmp, "harness", "desk", "projects.tsv")
        with open(tsv, encoding="utf-8") as f:
            text = f.read()
        with open(tsv, "w", encoding="utf-8") as f:
            f.write(text.replace("\tdash\t", "\tdash, pl\t"))
        w = Writer(Memory(config(self.tmp), "test"), related=False)
        with self.assertRaises(writer.WriteError) as c:
            w.project_dir("pl")
        self.assertIn("複数の project", str(c.exception))                     # Japanese: not "地図に無い"

    def test_decide_next_number_and_file_style(self):
        r = self.w.decide("pl", "新しい決定", "ユーザーの言葉")
        new = "D10 %s · 新しい決定 · 「ユーザーの言葉」" % today()           # D9 in LOG.md counts
        self.assertEqual(r["written"], [new])
        self.assertEqual(r["id"], "plain:D10")
        self.assertEqual(self.text("plain", "DECISIONS.md"),
                         "# plain — 決定と却下\n\n## 決定\nD3 2026-09-22 · 決定 · 三\nD7 2026-09-30 · 決定 · 七\n%s\n\n"
                         "## 却下\n× 2026-10-01 · 案 · 理由\n" % new)

    def test_decide_adds_a_line_to_the_keywords_table(self):
        first, second = os.path.join(self.tmp, "kw.tsv"), os.path.join(self.tmp, "kw2.tsv")
        with open(second, "w", encoding="utf-8") as f:
            f.write("dash:D1\told word")                                        # no newline at the end
        cfg = config(self.tmp, keywords=[first, second])
        w = Writer(Memory(cfg, "test"), related=False)
        r = w.decide("pl", "キーワードつきの決定", "言葉", keywords="汎関数, functional ,")
        self.assertEqual(self.text("kw.tsv"), "plain:D10\t汎関数, functional\n")   # the first table
        self.assertIn("plain:D10\t汎関数, functional", r["messages"][-1])
        r = w.decide("dash", "別の決定", "言葉", keywords="basis set")
        self.assertEqual(self.text("kw2.tsv"), "dash:D1\told word\n%s\tbasis set\n" % r["id"])   # the table with the project's lines
        rc, out, err = run_researchmem(self.tmp, ["record", "decide", "pl", "三つ目の決定", "言葉", "--keywords", "cutoff, 截断"], cfg)
        self.assertEqual((rc, err), (0, ""))
        self.assertTrue(self.text("kw.tsv").endswith("\tcutoff, 截断\n"))
        before = tree_text(self.tmp)
        with self.assertRaises(WriteError):
            self.w.decide("pl", "表の無い設定", "言葉", keywords="a")              # no table in the config
        with self.assertRaises(WriteError):
            w.decide("pl", "空のキーワード", "言葉", keywords=" , ")
        self.assertEqual(tree_text(self.tmp), before)                            # neither decision was written

    def test_a_title_keeps_a_pending_decision_pending(self):
        r = self.w.decide("pl", "〔保留〕B を試す", "言葉", title="B 案")
        self.assertEqual(r["written"], ["D10 %s · 〔保留〕【B 案】B を試す · 「言葉」" % today()])
        self.m.refresh()
        self.assertEqual(self.m.records["plain:D10"]["status"], "pending")

    def test_shared_numbers(self):
        with open(os.path.join(self.tmp, "dash", "AGENTS.md"), "w", encoding="utf-8") as f:
            f.write("# dash\nroot · 決定は DECISIONS.md（S・D の番号は plain と通し）\n")
        self.assertIn("D13 ", self.w.decide("pl", "通しの決定", "言葉")["written"][0])
        self.assertIn("D14 ", self.w.decide("dash", "次の決定", "言葉")["written"][0])
        self.assertIn("D6 ", self.w.decide("topic", "別の決定", "言葉", topic="モデルと系")["written"][0])

    def test_newest_first_dash_and_inner_quote(self):
        self.w.decide("dash", "決め", "質問への答え「A」")
        lines = self.text("dash", "DECISIONS.md").splitlines()
        self.assertEqual(lines[3], "- D13 %s · 決め · 「質問への答え「A」」" % today())

    def test_topic_display_and_mode(self):
        r = self.w.decide("topic", "六", "言葉", topic="モデルと系")
        self.assertEqual(r["shown"], ["同じ話題（## モデルと系）の今の決定 2 件（置き換えるなら --replaces D<n>）：",
                                      "  D5 2026-09-05 · 決定 · 五", "  D2 2026-09-02 · 決定 · 二"])
        self.assertEqual(os.stat(os.path.join(self.tmp, "topic", "DECISIONS.md")).st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(WriteError, "モデルと系"):
            self.w.decide("topic", "x", "y", topic="無い見出し")
        with self.assertRaisesRegex(WriteError, "--topic"):
            self.w.decide("topic", "x", "y")

    def test_replaces_corrects_retract(self):
        self.w.decide("topic", "四を改める", "言葉", topic="MD の手順", replaces="D4")
        self.assertIn("D6 %s · D4 を置き換え：四を改める · 「言葉」" % today(), self.text("topic", "DECISIONS.md"))
        self.assertEqual(self.text("topic", "log", "decisions_replaced.md"),
                         "# topic — 置き換えた決定（原文のまま、新しい順）\n\n## %s D6 で置き換え\nD4 2026-09-04 · 決定 · 四\n" % today())
        self.w.index("topic")
        self.w.decide("topic", "一部を訂正", "訂正する", topic="モデルと系", corrects=["D5"])
        t = self.text("topic", "DECISIONS.md")
        self.assertIn("- モデルと系：D2・D7（2 件）", t)
        self.assertIn("## %s D7 で訂正\nD5 2026-09-05 · 決定 · 五\n" % today(), self.text("topic", "log", "decisions_replaced.md"))
        self.w.retract("topic", "D7", "誤り")
        self.assertIn("- モデルと系：D2（1 件）", self.text("topic", "DECISIONS.md"))
        for bad in ("D3,D999", "D2,D2", "3", ""):
            with self.assertRaises(WriteError):
                self.w.retract("topic", bad, "理由")
        with self.assertRaises(WriteError):
            self.w.decide("pl", "新", "言葉", replaces="D7", corrects="D3")

    def test_reject_log_incident_session(self):
        self.w.reject("plain", "別案", "合わない")
        self.assertTrue(self.text("plain", "DECISIONS.md").endswith("## 却下\n× 2026-10-01 · 案 · 理由\n× %s · 別案 · 合わない\n" % today()))
        self.w.reject("dash", "別案", "理由")
        self.assertTrue(self.text("dash", "DECISIONS.md").endswith("## 却下\n- × %s · 別案 · 理由\n" % today()))
        self.w.log("plain", "区切りの題", ["変わったこと", "- 詳細は README"], session="Codex abc")
        self.assertEqual(self.text("plain", "LOG.md").splitlines()[4:8],
                         ["## %s 区切りの題" % today(), "- 変わったこと", "- 詳細は README", "- session：Codex abc"])
        r = self.w.log("plain", "長い", ["行%d" % i for i in range(6)], session="")
        self.assertIn("目安", r["warnings"][0])
        self.assertNotIn("session", "\n".join(r["written"]))
        self.w.incident("plain", "壊した", ["問題：x"], "rg 'x' を検索：0 file", session="", rule="x を確かめる",
                        on=["/srv/a", "/srv/b/c.sh", "/srv/a"])
        self.assertIn("## %s incident：壊した\n- 問題：x\n- 指示：x を確かめる\n- 対象：/srv/a、/srv/b/c.sh\n"
                      "- 影響先：rg 'x' を検索：0 file\n" % today(), self.text("plain", "LOG.md"))
        self.w.incident("plain", "incident 二つ目", ["問題：y"], "none", "検索の要らない誤記", session="", rule="y を読む", on="none")
        self.assertIn("## %s incident 二つ目\n- 問題：y\n- 指示：y を読む\n- 対象：なし\n- 影響先 なし（検索の要らない誤記）\n"
                      % today(), self.text("plain", "LOG.md"))
        for affects, reason in (("", None), ("none", None), ("方法だけ", None), ("：", None)):
            with self.assertRaises(WriteError):
                self.w.incident("plain", "t", ["l"], affects, reason, rule="r", on="none")
        for rule, on in (("", "none"), ("r", None), ("r", []), ("r", ["none", "/srv/a"])):
            with self.subTest(rule=rule, on=on), self.assertRaises(WriteError):     # the rule and the targets are required
                self.w.incident("plain", "t", ["l"], "none", "x", rule=rule, on=on)
        cwd = os.getcwd()
        try:
            os.chdir(self.tmp)
            self.w.incident("plain", "相対", ["問題：z"], "none", "x", session="", rule="z", on=["plain/run.sh"])
        finally:
            os.chdir(cwd)
        self.assertIn("- 対象：%s\n" % os.path.join(os.path.realpath(self.tmp), "plain", "run.sh"), self.text("plain", "LOG.md"))

    def test_done_moves_the_item_verbatim(self):
        r = self.w.done("plain", 1)
        self.assertEqual(r["written"], ["1. Do the first thing.", "   with a continuation line"])
        t = self.text("plain", "AGENTS.md")
        self.assertNotIn("first thing", t)
        self.assertIn("2. Do the second thing.", t)
        self.assertIn("## %s 完了：今後の作業 1\n1. Do the first thing.\n   with a continuation line\n\n## 2026-10-10" % today(),
                      self.text("plain", "LOG.md"))
        with self.assertRaises(WriteError):
            self.w.done("plain", 1)
        with self.assertRaises(WriteError):
            self.w.done("plain", "x")

    def test_index_and_dry_run(self):
        with self.assertRaisesRegex(WriteError, "話題の見出しが無い"):
            self.w.index("plain")
        r = self.w.index("topic", dry_run=True)
        self.assertIn("--dry-run", r["messages"][0])
        self.assertNotIn(writer.IDX_START, self.text("topic", "DECISIONS.md"))
        self.w.index("topic")
        self.assertIn("- モデルと系：D2・D5（2 件）\n- MD の手順：D4（1 件）\n- 却下：（無し）", self.text("topic", "DECISIONS.md"))

    def test_names_and_dirs(self):
        self.w.decide("tools", "h", "w")
        self.assertIn("- D2 %s · h · 「w」" % today(), self.text("tools_dev", "DECISIONS.md"))
        with self.assertRaisesRegex(WriteError, "地図に無い"):
            self.w.decide("nosuch", "a", "b")
        with self.assertRaisesRegex(WriteError, "LOG.md が無い"):
            self.w.log("nolog", "題", ["行"])
        sub = os.path.join(self.tmp, "plain", "20261101_work")
        os.makedirs(sub)
        self.w.decide(sub, "dir から", "言葉")                       # a dir inside the project: its root's files
        self.assertIn("dir から", self.text("plain", "DECISIONS.md"))
        with self.assertRaises(WriteError):
            self.w.decide(self.tmp, "外", "言葉")

    def test_hidden_files_are_not_written(self):
        w = Writer(Memory(config(self.tmp, exclude_paths=[os.path.join(self.tmp, "plain", "DECISIONS.md")]), "test"), related=False)
        before = self.text("plain", "DECISIONS.md")
        with self.assertRaisesRegex(WriteError, "隠した"):
            w.decide("plain", "x", "y")
        self.assertEqual(self.text("plain", "DECISIONS.md"), before)
        w.log("plain", "LOG は書ける", ["行"], session="")
        w = Writer(Memory(config(self.tmp, exclude_paths=[os.path.join(self.tmp, "plain")]), "test"), related=False)
        with self.assertRaisesRegex(WriteError, "地図に無い"):
            w.decide("plain", "x", "y")

    def test_worker_only_root_keeps_its_record_files_writable(self):
        os.makedirs(os.path.join(self.tmp, "harness", "hooks"))
        with open(os.path.join(self.tmp, "harness", "hooks", "zones.tsv"), "w") as f:
            f.write(os.path.join(self.tmp, "topic") + "\n")
        w = Writer(Memory(config(self.tmp), "test"), related=False)
        w.decide("topic", "六", "言葉", topic="モデルと系", replaces="D2")
        self.assertIn("D2 2026-09-02", self.text("topic", "log", "decisions_replaced.md"))

    def test_symlinked_log_stays_a_symlink(self):
        real = os.path.join(self.tmp, "elsewhere")
        os.makedirs(real)
        shutil.move(os.path.join(self.tmp, "plain", "LOG.md"), os.path.join(real, "LOG.md"))
        os.symlink(os.path.join(real, "LOG.md"), os.path.join(self.tmp, "plain", "LOG.md"))
        self.w.log("plain", "symlink", ["行"], session="")
        self.assertTrue(os.path.islink(os.path.join(self.tmp, "plain", "LOG.md")))
        self.assertIn("symlink", self.text("elsewhere", "LOG.md"))
        self.assertTrue(os.path.exists(os.path.join(real, ".record.lock")))
        self.assertFalse([n for n in os.listdir(real) if n.endswith(writer.TMP_SUFFIX)])

    def test_related_decisions_of_other_projects(self):
        with open(os.path.join(self.tmp, "dash", "DECISIONS.md"), "a", encoding="utf-8") as f:
            f.write("- D13 2026-10-13 · 角度拘束を SN2 型の転移に入れる · 「入れて」\n")
        w = Writer(Memory(config(self.tmp), "test"))
        r = w.decide("pl", "SN2 型の転移には角度拘束を入れる", "角度拘束を入れて")
        self.assertEqual([b["id"] for b in r["related"]], ["dash:D13"])
        self.assertEqual(r["related_lines"][0], writer.RELATED_HEAD)
        self.assertTrue(r["related_lines"][1].startswith("dash D13 %s:" % os.path.join(self.tmp, "dash", "DECISIONS.md")))
        self.assertLessEqual(len("\n".join(r["related_lines"])), writer.RELATED_MAX)
        self.assertEqual(w.reject("pl", "全く関係の無い案", "合わない")["related"], [])

    def test_cli_prints_as_record(self):
        rc, out, err = run_researchmem(self.tmp, ["record", "decide", "topic", "六", "言葉", "--topic", "モデルと系"])
        self.assertEqual(rc, 0, err)
        dec = os.path.join(self.tmp, "topic", "DECISIONS.md")
        self.assertEqual(out, "同じ話題（## モデルと系）の今の決定 2 件（置き換えるなら --replaces D<n>）：\n"
                              "  D5 2026-09-05 · 決定 · 五\n  D2 2026-09-02 · 決定 · 二\n"
                              "DECISIONS.md に足した行（%s）：\nD6 %s · 六 · 「言葉」\n" % (dec, today()))
        rc, out, err = run_researchmem(self.tmp, ["record", "decide", "topic", "x"])
        self.assertEqual(rc, 2)
        self.assertTrue(err.startswith("record: 使い方: record decide"))
        rc, out, err = run_researchmem(self.tmp, ["record", "log", "plain", "題", "行"])
        self.assertIn("- session：Claude %s" % SESSION, out)


class Track(Base):
    def test_only_specific_references_keep_old_state(self):
        for token in ("D12", "S2", "/work/alpha/run", "src/tool.py", "20261201_trial", "`custom_name`"):
            with self.subTest(token=token):
                self.assertTrue(writer.status_referenced("前回の%s。" % token, "1. %sを確認" % token))
        for token in ("project", "session", "2026-12-17", "12/17", "「一般語」", "[A1]", "README.md"):
            with self.subTest(token=token):
                self.assertFalse(writer.status_referenced("did " + token, "1. check " + token))
        for state, todo in (("D2", "D23"), ("S2", "XS2"), ("src/tool.py", "src/tool.py.bak"),
                            ("20261201_trial", "20261201_trial_old")):
            with self.subTest(state=state):
                self.assertFalse(writer.status_referenced(state, todo))
        self.assertTrue(writer.status_referenced("資料 /work/計算/結果", "1. /work/計算/結果 を読む"))

    def test_record_and_nightly_name_largest_remaining_sections(self):
        path = os.path.join(self.tmp, "plain", "AGENTS.md")
        states = "".join("- 2026-01-0%d：project %s\n" % (i, "x" * 50) for i in range(1, 6))
        text = ("# plain\n## 目的と結論\nshort\n## 現状\n" + states + "## 今後の作業\n1. project " +
                "a" * 3500 + "\n## 本 project 固有の制約\nS1 " + "字" * 2800 + "\n")
        writer.write(path, text)
        dry = self.w.prune_tracks(dry=True)["messages"]
        self.assertEqual(writer.read(path), text)
        rc, out, err = run_researchmem(self.tmp, ["record", "log", "plain", "題", "行"])
        self.assertEqual(rc, 0, err)
        self.assertNotIn("2026-01-01", writer.read(path))
        self.assertIn("2026-01-03", writer.read(path))
        self.assertIn("S1 " + "字" * 2800 + "\n", writer.read(path))
        excess = len(writer.read(path).encode()) - writer.TRACK_BYTES
        self.assertGreater(excess, 0)
        report = nightly.nightly(self.m, rotate=False, catalog=False, apply=True)
        rows = next(rows for name, rows, error in report if name == "track state")
        for messages in (dry, out.splitlines(), rows):
            with self.subTest(messages=messages):
                summary, = [row for row in messages if "8 KB" in row]
                self.assertIn("%d バイト超過" % excess, summary)
                self.assertIn("本 project 固有の制約 (%d バイト)" %
                              len(("## 本 project 固有の制約\nS1 " + "字" * 2800 + "\n").encode()), summary)
                self.assertIn("本 project 固有の制約", summary)
                self.assertIn("今後の作業", summary)
                self.assertLess(summary.index("本 project 固有の制約"), summary.index("今後の作業"))
                self.assertNotIn("目的と結論", summary)

    def test_largest_sections_in_an_anchored_track(self):
        lines = ["## plain\n", "### 現状\n", "old\n", "### 今後の作業\n", "字\n"]
        summary = writer.largest_sections(lines, self.m.words)
        self.assertIn("今後の作業 (%d バイト)" % len("".join(lines[3:]).encode()), summary)

    def test_exactly_8192_bytes_needs_no_further_move(self):
        path = os.path.join(self.tmp, "plain", "AGENTS.md")
        oldest = "- 2025-12-30：古い現状\n"
        rest = TRACK_PLAIN.replace("## 現状\n", "## 現状\n" + "".join(
            "- 2026-01-0%d：最近の現状\n" % i for i in range(1, 5)))
        rest += "x" * (writer.TRACK_BYTES - len(rest.encode()))
        writer.write(path, rest.replace("## 現状\n", "## 現状\n" + oldest))
        self.w.prune_tracks()
        self.assertEqual(writer.read(path), rest)
        self.assertIn(oldest, self.text("plain", "LOG.md"))
        self.assertEqual(self.w.prune_tracks()["messages"], [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "plain", "ARCHIVE.md")))

    def test_prune_keeps_references_hidden_in_archived_items_and_reuses_the_number(self):
        path = os.path.join(self.tmp, "plain", "AGENTS.md")
        archive = os.path.join(self.tmp, "plain", "ARCHIVE.md")
        task = "8. " + "詳細" * 100
        original = ("## A7 現状\n- 2026-01-01：前回。D123\n\n## A9 今後の作業\n8. D123 を再検討。\n"
                    "\n## A10 今後の作業\n" + task + "。〔A9〕を再開。\n")
        writer.write(archive, original)
        state = "- 2026-01-01：前回。〔A7〕\n"
        writer.write(path, "## 現状\n" + state + "".join("- 2026-02-0%d：作業\n" % i for i in range(1, 4)) +
                     "## 今後の作業\n" + task + "…〔A10〕\n## 本 project 固有の制約\nS1 " + "字" * 3000)
        self.w.prune_tracks()
        self.assertIn(state, writer.read(path))
        self.assertIn("8. " + "詳細" * 16 + "…〔A10〕\n", writer.read(path))
        self.assertEqual(writer.read(archive), original)
        again = self.w.prune_tracks()["messages"]
        self.assertEqual(len(again), 1)
        self.assertIn("8 KB", again[0])

    def test_anchored_track_preserves_surroundings_and_uses_records_dir(self):
        d = os.path.join(self.tmp, "plain")
        path = os.path.join(d, "README.md")
        prefix, suffix = "# notes\n" + "x" * 9000 + "\n", "## More\n### 目的と結論\n" + "y" * 9000
        original = "D1 を検証する。" + "仮説。" * 1100 + "\r\n"
        writer.write(path, prefix + "## Track\n### 目的と結論\n" + original + suffix)
        mp = os.path.join(self.tmp, "harness", "desk", "projects.tsv")
        writer.write(mp, writer.read(mp).replace(d + "/AGENTS.md", path + "#Track"))
        records = os.path.join(self.tmp, "records")
        self.m.config["records_dir"] = records
        self.w.prune_tracks()
        self.assertEqual(writer.read(path), prefix + "## Track\n### 目的と結論\nD1 を検証する。〔A1〕\r\n" + suffix)
        self.assertIn(original, writer.read(os.path.join(records, "plain", "ARCHIVE.md")))
        self.assertFalse(os.path.exists(os.path.join(d, "ARCHIVE.md")))
        self.assertEqual(self.w.prune_tracks()["messages"], [])

    def test_short_previews_keep_whole_ids_and_paths(self):
        for token in ("D123", "S123", "〔A123〕", "[A123]", "[label](details.md)", "`one two`", "/work/run/log.md"):
            with self.subTest(token=token):
                self.assertEqual(writer.preview("Read " + token + " for details", 7), "Read…")

    def big_track(self, old_ref=False):
        old = ["- 2026-01-%02d：古い現状の行 %d %s" % (i, i, "x" * 200) for i in range(1, 30)]
        old.append("- 2026-01-30：古いが開いた作業が指す 20260130_keep の行")
        new = ["- %s（10:%02d）：新しい行 %d %s" % (today(), 59 - i, i, "y" * 300) for i in range(20)]   # newest first
        text = TRACK_PLAIN.replace("- 2026-10-01：the first state.\n", "\n".join(old + new) + "\n")
        text = text.replace("3. Do the third thing.", "3. Do the third thing in 20260130_keep." + ("z" * 1600))
        with open(os.path.join(self.tmp, "plain", "AGENTS.md"), "w", encoding="utf-8") as f:
            f.write(text)
        return text

    def test_track_over_8kb_moves_old_status_lines(self):
        self.big_track()
        _, d = self.w.project_dir("plain")
        self.assertTrue(any(w.startswith("WARN record: 今後の作業 3 (") for w in self.w._warn_long_future(d)))
        r = self.w.log("plain", "書いた", ["行"], session="")
        t = self.text("plain", "AGENTS.md")
        self.assertLessEqual(len(t.encode()), writer.TRACK_BYTES)        # young lines go too, down to 8 KB
        self.assertIn("20260130_keep の行", t)                          # open work refers to it
        for i in range(writer.TRACK_KEEP):
            self.assertIn("新しい行 %d " % i, t)                        # the newest lines stay
        self.assertNotIn("古い現状の行 1 ", t)                          # the oldest go first
        log = self.text("plain", "LOG.md")
        self.assertIn("## %s track の現状を履歴へ移動\n- 2026-01-01：古い現状の行 1 " % today(), log)
        self.assertTrue(any(m.startswith("原文のまま") and "現状" in m for m in r["messages"]))

    def test_nightly_moves_the_state_of_every_track_over_8kb(self):
        self.big_track()
        dry = self.w.prune_tracks(dry=True)["messages"]
        self.assertTrue(any("LOG.md へ移せる" in m for m in dry))
        self.assertIn("古い現状の行 1 ", self.text("plain", "AGENTS.md"))   # nothing written without --apply
        self.assertTrue(any("原文のまま" in m for m in self.w.prune_tracks()["messages"]))
        self.assertLessEqual(len(self.text("plain", "AGENTS.md").encode()), writer.TRACK_BYTES)
        self.assertEqual(self.w.prune_tracks()["messages"], [])

    def test_a_status_line_with_its_time_in_brackets_is_dated(self):
        for line, day in (("- 2026-11-28（02:41）：書いた。", "2026-11-28"), ("- 2026-11-28 (02:41): wrote.", "2026-11-28"),
                          ("- 2026-12-15 12:52 登録した。", "2026-12-15"), ("- 2026-01-01：古い行", "2026-01-01")):
            with self.subTest(line=line):
                self.assertEqual(writer.status_date(line).isoformat(), day)
        self.assertIsNone(writer.status_date("- 「2026-11-28」の発言"))


class Rotate(Base):
    LOG = ("# demo LOG\n\n## 2026-10-05 十月の作業\n- 十月の行 A\n\n## 雑記\n- 日付の無い節の行\n\n"
           "## 2026-09-30 九月末の作業\n- 九月の行 B\n- 九月の行 C\n\n## 2026-09-28 九月の初め\n- 九月の行 D\n")

    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.tmp, "topic", "LOG.md")
        with open(self.log, "w", encoding="utf-8") as f:
            f.write(self.LOG)
        old = time.time() - 3600
        os.utime(self.log, (old, old))

    def test_moves_previous_months(self):
        r = self.w.rotate([self.log], month="2026-10")
        self.assertTrue(any("2 節を log/2026-09.md へ移動" in m for m in r["messages"]))
        self.assertTrue(any("日付の無い節" in m for m in r["messages"]))
        text = self.text("topic", "LOG.md")
        self.assertIn("前の月の記録は `log/2026-09.md`（どれも新しい順）。", text)
        self.assertNotIn("2026-09-30", text)
        past = self.text("topic", "log", "2026-09.md")
        self.assertTrue(past.startswith("# demo LOG（2026 年 9 月）"))
        self.assertLess(past.index("2026-09-30"), past.index("2026-09-28"))

    def test_rotation_checks_original_crlf_bytes(self):
        writer.write(self.log, self.LOG.replace("\n", "\r\n"))
        self.w.rotate([self.log], month="2026-10", min_age=0)
        self.assertNotIn("2026-09-30", self.text("topic", "LOG.md"))
        self.assertIn("2026-09-30", self.text("topic", "log", "2026-09.md"))

    def test_rotation_preserves_an_edit_after_the_month_file_moves(self):
        replace = os.replace

        def racing(tmp, path):
            replace(tmp, path)
            if path.endswith("2026-09.md"):
                with open(self.log, "a", encoding="utf-8") as f:
                    f.write("manual edit\n")

        with mock.patch.object(writer.os, "replace", side_effect=racing):
            writer._rotate_move(self.log, "2026-10", self.m.words)
        self.assertIn("manual edit", self.text("topic", "LOG.md"))

    def test_a_private_log_stays_private(self):
        os.chmod(self.log, 0o600)
        mask = os.umask(0o022)
        try:
            self.w.rotate([self.log], month="2026-10", min_age=0)
        finally:
            os.umask(mask)
        self.assertNotIn("2026-09-30", self.text("topic", "LOG.md"))
        for path in (self.log, os.path.join(self.tmp, "topic", "log", "2026-09.md")):
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600, path)

    def test_recent_file_waits_and_lock_is_respected(self):
        os.utime(self.log, None)
        self.assertIn("直近 600 秒以内", self.w.rotate([self.log], month="2026-10")["messages"][0])
        ready, release = multiprocessing.Event(), multiprocessing.Event()
        p = multiprocessing.Process(target=_hold_lock, args=(os.path.join(self.tmp, "topic"), ready, release))
        p.start()
        try:
            ready.wait(10)
            with mock.patch.object(writer, "ROTATE_LOCK_WAIT", 0.3):
                msgs = self.w.rotate([self.log], month="2026-10", min_age=0)["messages"]
            self.assertIn("record が書き込み中", msgs[0])
            self.assertIn("2026-09-30", self.text("topic", "LOG.md"))
        finally:
            release.set()
            p.join(10)


# --- concurrency --------------------------------------------------------------------------------------------

def _hold_lock(d, ready, release):
    with open(os.path.join(d, ".record.lock"), "a") as f:
        fcntl.lockf(f, fcntl.LOCK_EX)
        ready.set()
        release.wait(20)


def _decide_many(tmp, tag, n, q):
    try:
        w = Writer(Memory(config(tmp), "test"), related=False)
        for i in range(n):
            w.decide("plain", "決定 %s-%d" % (tag, i), "言葉")
        q.put(None)
    except Exception as e:                          # report to the parent
        q.put(repr(e))


def _log_many(tmp, tag, n, q):
    try:
        w = Writer(Memory(config(tmp), "test"), related=False)
        for i in range(n):
            w.log("plain", "項目 %s-%d" % (tag, i), ["行"], session="")
        q.put(None)
    except Exception as e:
        q.put(repr(e))


def _mimic_harness(tmp, n, q):
    """A writer that, like the harness's bin/record, takes .record.lock, reads, sleeps and appends to LOG.md."""
    try:
        d = os.path.join(tmp, "plain")
        for i in range(n):
            with open(os.path.join(d, ".record.lock"), "a") as lk:
                fcntl.lockf(lk, fcntl.LOCK_EX)
                p = os.path.join(d, "LOG.md")
                with open(p, encoding="utf-8") as f:
                    text = f.read()
                time.sleep(0.05)
                head, sep, rest = text.partition("\n## ")
                with open(p + ".mimic", "w", encoding="utf-8") as f:
                    f.write(head + "\n## 2026-11-27 mimic %d\n- 行\n" % i + sep + rest)
                os.replace(p + ".mimic", p)
        q.put(None)
    except Exception as e:
        q.put(repr(e))


class Concurrency(Base):
    def start(self, jobs):
        ctx = multiprocessing.get_context("fork")
        q = ctx.Queue()
        ps = [ctx.Process(target=fn, args=args + (q,)) for fn, args in jobs]
        for p in ps:
            p.start()
        errors = [q.get(timeout=120) for _ in ps]
        for p in ps:
            p.join(30)
        self.assertEqual([e for e in errors if e], [])

    def test_processes_lose_no_line_and_share_no_number(self):
        self.start([(_decide_many, (self.tmp, t, 8)) for t in "abcd"] +
                   [(_log_many, (self.tmp, "L", 8)), (_mimic_harness, (self.tmp, 8))])
        dec = self.text("plain", "DECISIONS.md")
        nums = re.findall(r"^D(\d+) \d{4}-\d{2}-\d{2} · 決定 [a-d]-\d", dec, re.M)
        self.assertEqual(len(nums), 32)
        self.assertEqual(len(set(nums)), 32)
        for t in "abcd":
            for i in range(8):
                self.assertIn("決定 %s-%d " % (t, i), dec)
        log = self.text("plain", "LOG.md")
        self.assertEqual(len(re.findall(r"^## \S+ 項目 L-\d$", log, re.M)), 8)
        self.assertEqual(len(re.findall(r"^## 2026-11-27 mimic \d$", log, re.M)), 8)
        self.assertFalse([n for n in os.listdir(os.path.join(self.tmp, "plain")) if n.endswith(writer.TMP_SUFFIX)])

    def test_threads_of_one_process(self):
        errors = []

        def many(tag):
            try:
                w = Writer(Memory(config(self.tmp), "test"), related=False)
                for i in range(10):
                    w.log("plain", "スレッド %s-%d" % (tag, i), ["行"], session="")
            except Exception as e:
                errors.append(e)

        ts = [threading.Thread(target=many, args=(t,)) for t in "xy"]
        for t in ts:
            t.start()
        for t in ts:
            t.join(60)
        self.assertEqual(errors, [])
        self.assertEqual(len(re.findall(r"^## \S+ スレッド [xy]-\d$", self.text("plain", "LOG.md"), re.M)), 20)

    def test_a_held_lock_refuses_after_the_wait(self):
        ctx = multiprocessing.get_context("fork")
        ready, release = ctx.Event(), ctx.Event()
        p = ctx.Process(target=_hold_lock, args=(os.path.join(self.tmp, "plain"), ready, release))
        p.start()
        try:
            ready.wait(10)
            before = self.text("plain", "DECISIONS.md")
            with mock.patch.object(writer, "LOCK_WAIT", 0.3), self.assertRaisesRegex(WriteError, "lock を持ったまま"):
                self.w.decide("plain", "待てない", "言葉")
            self.assertEqual(self.text("plain", "DECISIONS.md"), before)
        finally:
            release.set()
            p.join(10)

    def test_edit_during_multi_file_replace(self):
        first, last = [os.path.join(self.tmp, name) for name in ("first", "last")]
        writer.write(first, "old")
        writer.write(last, "old")
        replace = os.replace

        def racing(tmp, path):
            replace(tmp, path)
            if os.path.realpath(path) == os.path.realpath(first):   # write() resolves links (macOS: /var -> /private/var)
                with open(last, "w", encoding="utf-8") as f:
                    f.write("manual edit")

        with mock.patch.object(writer.os, "replace", side_effect=racing), self.assertRaises(writer.Changed):
            writer.replace_all([(first, "old", "new"), (last, "old", "new")])
        self.assertEqual(writer.read(last), "manual edit")
        self.assertEqual(writer.read(first), "old")  # a retry must not append the same text twice

    def test_a_change_between_read_and_replace_is_retried_once(self):
        real, calls = writer.replace_all, []

        def racing(writes):
            calls.append(1)
            if len(calls) == 1:                     # another session appends between our read and our replace
                with open(writes[-1][0], "a", encoding="utf-8") as f:
                    f.write("D50 2026-11-01 · 別の session · 「x」\n")
            return real(writes)

        with mock.patch.object(writer, "replace_all", racing):
            r = self.w.decide("plain", "後から", "言葉")
        dec = self.text("plain", "DECISIONS.md")
        self.assertIn("D50 2026-11-01 · 別の session", dec)
        self.assertIn("D51 %s · 後から" % today(), dec)               # numbered from the current files
        self.assertEqual(r["id"], "plain:D51")

        def always(writes):
            with open(writes[-1][0], "a", encoding="utf-8") as f:
                f.write("\n")
            return real(writes)

        before_log = self.text("plain", "LOG.md")
        with mock.patch.object(writer, "replace_all", always), self.assertRaisesRegex(WriteError, "2 回続けて"):
            self.w.log("plain", "書けない", ["行"], session="")
        self.assertNotIn("書けない", self.text("plain", "LOG.md"))
        self.assertTrue(self.text("plain", "LOG.md").startswith(before_log.rstrip("\n")))


# --- byte for byte against the harness's own tools (optional) --------------------------------------------------

OPS = [
    ["decide", "pl", "新しい決定", "ユーザーの言葉"],
    ["decide", "topic", "六", "言葉", "--topic", "モデルと系"],
    ["decide", "dash", "決め", "質問への答え「A」"],
    ["decide", "topic", "四を改める", "言葉", "--topic", "MD の手順", "--replaces", "D4"],
    ["index", "topic", "--dry-run"],
    ["index", "topic"],
    ["decide", "topic", "一部を訂正", "訂正する", "--topic", "モデルと系", "--corrects", "D5"],
    ["retract", "pl", "D3,D7", "根拠の誤り"],
    ["retract", "pl", "D3,D999", "理由"],
    ["reject", "plain", "別案", "合わない"],
    ["reject", "dash", "別案", "理由"],
    ["log", "plain", "区切りの題", "変わったこと", "- 詳細は README"],
    ["log", "plain", "長い"] + ["行%d" % i for i in range(6)],
    ["incident", "plain", "テストの失敗", "問題：a", "影響：b", "--affects", "rg 'x' を検索：0 file"],
    ["incident", "plain", "incident 二つ目", "問題：c", "--affects", "none", "検索の要らない誤記"],
    ["incident", "plain", "題", "行"],
    ["done", "plain", "2"],
    ["done", "plain", "9"],
    ["decide", "harness", "h", "w"],
    ["decide", "nosuch", "a", "b"],
    ["log", "nolog", "題", "行"],
    ["decide", "topic", "x", "y", "--topic", "無い見出し"],
    ["decide", "topic", "x", "y"],
    ["decide", "pl", "新", "言葉", "--corrects", "D3", "--replaces", "D7"],
    ["decide", "dash", "通し", "言葉"],
]


@unittest.skipUnless(HARNESS_BIN and os.path.isfile(os.path.join(HARNESS_BIN, "record")),
                     "set MEMOTREE_HARNESS_BIN to a harness's bin/ to compare with its record and logrotate.py")
class SameAsTheHarness(unittest.TestCase):
    def setUp(self):
        self.a = tempfile.mkdtemp(prefix="researchmem_hr_")              # the harness's tools write here
        self.b = tempfile.mkdtemp(prefix="researchmem_mt_")              # research-mem writes here
        for t in (self.a, self.b):
            make_tree(t)
            with open(os.path.join(t, "dash", "AGENTS.md"), "w", encoding="utf-8") as f:
                f.write("# dash\nroot · 決定は DECISIONS.md（S・D の番号は plain と通し）\n")

    def tearDown(self):
        shutil.rmtree(self.a, ignore_errors=True)
        shutil.rmtree(self.b, ignore_errors=True)

    def harness(self, tool, args):
        env = dict(os.environ, HARNESS_CORE=os.path.join(self.a, "harness", "AGENTS.md"), CLAUDE_CODE_SESSION_ID=SESSION)
        env.pop("CODEX_THREAD_ID", None)
        env.pop("HARNESS_PROJECTS", None)
        r = subprocess.run([sys.executable, "-B", os.path.join(HARNESS_BIN, tool)] + args, env=env,
                           capture_output=True, text=True)
        return r.returncode, r.stdout.replace(self.a, self.b), r.stderr.replace(self.a, self.b)

    def compare(self, a_args, b_args, tool="record"):
        ra = self.harness(tool, a_args)
        rb = run_researchmem(self.b, b_args)
        label = " ".join(b_args)
        self.assertEqual(ra[0] == 0, rb[0] == 0, "%s: exit %s vs %s (%s | %s)" % (label, ra[0], rb[0], ra[2], rb[2]))
        if ra[0] == 0:
            self.assertEqual(rb[1], ra[1], label)
            self.assertEqual(rb[2], ra[2], label)
        else:                                       # a refusal: the same first words of the reason
            self.assertEqual(rb[2].split("（")[0].split(":")[0], ra[2].split("（")[0].split(":")[0], label)
        ta, tb = tree_text(self.a), tree_text(self.b)
        self.assertEqual(sorted(ta), sorted(tb), label)
        for k in ta:
            self.assertEqual(tb[k].replace(self.b, "@"), ta[k].replace(self.a, "@"), "%s: %s" % (label, k))

    def test_every_operation(self):
        for op in OPS:
            self.compare(op, ["record"] + op)

    def test_track_rule(self):
        for t in (self.a, self.b):
            Track.big_track(type("X", (), {"tmp": t})())
        self.compare(["log", "plain", "書いた", "行"], ["record", "log", "plain", "書いた", "行"])

    def test_rotate(self):
        for t in (self.a, self.b):
            p = os.path.join(t, "topic", "LOG.md")
            with open(p, "w", encoding="utf-8") as f:
                f.write(Rotate.LOG)
            os.utime(p, (time.time() - 3600,) * 2)
        p = os.path.join(self.a, "topic", "LOG.md")
        ra = subprocess.run([sys.executable, "-B", os.path.join(HARNESS_BIN, "logrotate.py"), "--month", "2026-10", p],
                            capture_output=True, text=True)
        rb = run_researchmem(self.b, ["rotate", "--month", "2026-10", os.path.join(self.b, "topic", "LOG.md")])
        self.assertEqual(rb[1], ra.stdout.replace(self.a, self.b))
        ta, tb = tree_text(self.a), tree_text(self.b)
        self.assertEqual(sorted(ta), sorted(tb))
        for k in ta:
            self.assertEqual(tb[k].replace(self.b, "@"), ta[k].replace(self.a, "@"), k)

    def test_concurrent_with_the_harness(self):
        """research-mem's writer and the harness's bin/record, both deciding on one project at once."""
        ctx = multiprocessing.get_context("fork")
        q = ctx.Queue()
        procs = [ctx.Process(target=_decide_many, args=(self.b, t, 6, q)) for t in "ab"]
        for p in procs:
            p.start()
        env = dict(os.environ, HARNESS_CORE=os.path.join(self.b, "harness", "AGENTS.md"))
        hs = [subprocess.Popen([sys.executable, "-B", os.path.join(HARNESS_BIN, "record"), "decide", "plain",
                                "決定 h-%d" % i, "言葉"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
              for i in range(6)]
        self.assertEqual([h.wait(120) for h in hs], [0] * 6)
        self.assertEqual([q.get(timeout=120) for _ in procs], [None, None])
        for p in procs:
            p.join(30)
        with open(os.path.join(self.b, "plain", "DECISIONS.md"), encoding="utf-8") as f:
            dec = f.read()
        nums = re.findall(r"^D(\d+) \d{4}-\d{2}-\d{2} · 決定 [abh]-\d", dec, re.M)
        self.assertEqual(len(nums), 18)
        self.assertEqual(len(set(nums)), 18)


if __name__ == "__main__":
    unittest.main()
