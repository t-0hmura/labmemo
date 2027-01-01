"""Regression tests for all 14 real bugs and 6 small improvements from the 6-model v0.3.1 audit."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from labmemo.cli import _locate_skill_file, main
from labmemo.config import ConfigError, default_bundle_dir, load_config, save_config
from labmemo.hook import handle_hook
from labmemo.index import MemoIndex, _find_page_at
from labmemo.migrate import migrate_project
from labmemo.okf import (
    append_log,
    append_rule,
    init_bundle,
    init_project,
    parse_concept_file,
    parse_timestamp,
    regenerate_indexes,
    retract_concept,
    rotate_log,
    split_frontmatter,
    validate_bundle,
    verify_concept,
    write_concept,
)
from labmemo.shelf import add_shelf_item
from labmemo.text import ARXIV_RE, detect_secret
from tests.isolation import IsolatedTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]


def _cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = main(list(args))
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 1
    return rc, out.getvalue(), err.getvalue()


class TestV032AuditFixes(IsolatedTestCase):
    def test_01_shelf_duplicate_slug_readd_permissions_and_file_uri(self) -> None:
        old_umask = os.umask(0o022) if os.name != "nt" else None
        try:
            self.assertEqual(_cli("init")[0], 0)
            broot = default_bundle_dir()
            src1 = Path(self.base) / "doc1.txt"
            src1.write_text("[Page 1]\nOLD_UNIQUE_TOKEN alpha.\n", encoding="utf-8")
            if os.name != "nt":
                os.chmod(src1, 0o600)

            r1 = add_shelf_item(broot, topic="catalyst", title="Dup Doc", slug="dup-doc", file_path=src1)
            copied1 = Path(r1["copied_path"])
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(copied1.stat().st_mode) & 0o044, 0o044)

            retract_concept(broot, r1["concept_path"], "Replaced by revised edition")

            src2 = Path(self.base) / "doc2.txt"
            src2.write_text("[Page 1]\nNEW_EDITION_TOKEN beta.\n", encoding="utf-8")
            r2 = add_shelf_item(broot, topic="catalyst", title="Dup Doc", slug="dup-doc", file_path=src2)
            self.assertNotEqual(r1["concept_path"], r2["concept_path"])
            self.assertTrue(Path(r2["concept_path"]).name == "dup-doc-2.md")
            self.assertIn("OLD_UNIQUE_TOKEN", Path(r1["pages_path"]).read_text(encoding="utf-8"))
            self.assertIn("NEW_EDITION_TOKEN", Path(r2["pages_path"]).read_text(encoding="utf-8"))

            with MemoIndex(load_config()) as idx:
                idx.sync()
                hits = idx.search("NEW_EDITION_TOKEN", shelf_only=True)
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["abs_path"], r2["concept_path"])

            r_ext = add_shelf_item(broot, topic="catalyst", title="External Doc", file_path=src2, external_only=True)
            doc_ext = parse_concept_file("personal", broot, Path(r_ext["concept_path"]))
            self.assertIsNotNone(doc_ext)
            assert doc_ext is not None
            self.assertTrue(doc_ext.resource.startswith("file://"))
        finally:
            if old_umask is not None:
                os.umask(old_umask)

    def test_02_reserved_stems_index_and_log_never_clobbered(self) -> None:
        self.assertEqual(_cli("init")[0], 0)
        self.assertEqual(_cli("project", "add", "demo")[0], 0)
        broot = default_bundle_dir()

        p_idx = write_concept(broot, concept_type="Decision", title="Index", body="body", project="demo", topic="t1", slug="index")
        p_log = write_concept(broot, concept_type="Decision", title="Log", body="body", project="demo", topic="t1", slug="log")
        self.assertNotEqual(p_idx.name, "index.md")
        self.assertNotEqual(p_log.name, "log.md")

        r_idx = append_rule(broot, "Always check units", topic="index")
        r_log = append_rule(broot, "Always keep raw logs", topic="log")
        self.assertNotEqual(r_idx.name, "index.md")
        self.assertNotEqual(r_log.name, "log.md")

        sh = add_shelf_item(broot, topic="ref", title="Index", slug="index", summary="summary")
        self.assertNotEqual(Path(sh["concept_path"]).name, "index.md")

        v = validate_bundle(broot)
        self.assertEqual(v["errors"], [])

    def test_03_target_resolution_no_rglob_fallback_and_shelf_verify_scope(self) -> None:
        self.assertEqual(_cli("init")[0], 0)
        self.assertEqual(_cli("project", "add", "demo")[0], 0)
        broot = default_bundle_dir()

        p1 = write_concept(broot, concept_type="Decision", title="Alpha", body="body", project="demo", topic="right", slug="alpha")
        # Explicit wrong path with '/' must NOT fall back to rglob
        rc_ret, _, _ = _cli("record", "retract", "demo", "decisions/wrong/alpha.md", "reason")
        self.assertEqual(rc_ret, 2)
        rc_show, _, _ = _cli("show", "decisions/wrong/alpha.md")
        self.assertEqual(rc_show, 2)
        # Cannot retract or verify root index.md
        rc_idx, _, _ = _cli("record", "retract", "common", "index.md", "oops")
        self.assertEqual(rc_idx, 2)
        self.assertTrue((broot / "index.md").read_text(encoding="utf-8").startswith("---"))

        # verify accepts absolute filesystem path and <bundle>:<id> once basis is provided
        rc_v1, _, _ = _cli("verify", str(p1), "--quote", "Confirmed Alpha")
        self.assertEqual(rc_v1, 0)
        uid = f"personal:{p1.relative_to(broot).as_posix()[:-3]}"
        rc_v2, _, _ = _cli("verify", uid)
        self.assertEqual(rc_v2, 0)
        doc = parse_concept_file("personal", broot, p1)
        assert doc is not None
        self.assertEqual([v["by"] for v in doc.verified], ["agent/labmemo", "agent/labmemo"])

        # shelf verify rejects non-bookshelf concepts
        rc_sv, _, err_sv = _cli("shelf", "verify", str(p1))
        self.assertEqual(rc_sv, 2)
        self.assertIn("Not a bookshelf record", err_sv)

    def test_04_migrate_fixes(self) -> None:
        src = Path(self.base) / "legacy_proj"
        (src / "log").mkdir(parents=True)
        (src / "AGENTS.md").write_text(
            "# legacy_proj\n\n"
            "## 目的\n触媒反応の速度解析。\n\n"
            "## OpenMM 設定\nOpenMM 8.1 を使う。\n\n"
            "## 現状\n" + "\n".join(f"- status item {i}" for i in range(1, 9)) + "\n\n"
            "## 今後の作業\n- 実測データ比較\n\n"
            "## 本 project 固有の制約\n- S1 生データを上書きしない\nS2：298 K を固定する\n\n"
            "## 参照先\n" + "\n".join(f"- ref {i}" for i in range(1, 11)) + "\n",
            encoding="utf-8",
        )
        (src / "DECISIONS.md").write_text(
            "# Decisions\n\n## 条件\n"
            "D1 2026-12-01 Use 0.5 fs timestep with B3LYP-D3 baseline.\n"
            "D2 2026-12-02 D1の前提を引き継いで水溶媒にする。\n\n"
            "## 却下した案\n"
            "× 2026-12-03 エタノール溶媒 · 収率が低い\n",
            encoding="utf-8",
        )
        (src / "log" / "decisions_replaced.md").write_text(
            "# Replaced\n\n"
            "## 2026-12-02 replaced by D2\n"
            "D10 2026-11-20 Old solvent choice.\n\n"
            "## 2026-12-03 撤回\n"
            "D11 2026-11-21 Retracted note.\n\n"
            "## 2026-12-04 D2・D1 で置き換え\n"
            "D12 2026-11-22 Another replaced item.\n",
            encoding="utf-8",
        )
        (src / "LOG.md").write_text(
            "# Log\n\n"
            "## 2026-12-28 incident: 生データ破損\n- 対象: raw.csv\n- 指示: derived/ へ出力する\n\n"
            "## 2026-12-28 incident: 温度設定ミス\n- 対象: run.sh\n- 指示: 298 K を明示する\n\n"
            "## 2026-12-27 実験メモ\n- 1行目\n- 2行目の重要詳細 LONG_DETAIL_TOKEN\n",
            encoding="utf-8",
        )
        shelf = Path(self.base) / "legacy_shelf"
        item_dir = shelf / "kinetics" / "paper_a"
        (item_dir / ".pages").mkdir(parents=True)
        (item_dir / "SUMMARY.md").write_text("---\ntitle: Paper A\ncategory: 論文\n---\n# Paper A\nSummary.\n", encoding="utf-8")
        (item_dir / ".pages" / "page_1.txt").write_text("PAGE_ONE_CONTENT", encoding="utf-8")
        (item_dir / ".pages" / "page_2.txt").write_text("PAGE_TWO_CONTENT", encoding="utf-8")

        dest = Path(self.base) / "migrated_bundle"
        rep = migrate_project(src, dest, project_name="legacy_proj", bookshelf_dir=shelf, language="ja")
        self.assertEqual(rep["validation"]["errors"], [])
        self.assertEqual(rep["counts"]["incidents"], 2)
        self.assertEqual(rep["counts"]["rejected"], 1)
        self.assertEqual(rep["counts"]["constraints"], 2)

        # 2 Japanese same-day incidents must both exist as distinct files
        inc_files = list((dest / "projects" / "legacy_proj" / "incidents").glob("*.md"))
        inc_files = [p for p in inc_files if p.name != "index.md"]
        self.assertEqual(len(inc_files), 2)

        # Decimal title not split at 0.5, B3LYP-D3 not false dep, D1の前提 captured
        d1_files = list((dest / "projects" / "legacy_proj" / "decisions").rglob("d1-*.md"))
        d2_files = list((dest / "projects" / "legacy_proj" / "decisions").rglob("d2-*.md"))
        self.assertEqual(len(d1_files), 1)
        self.assertEqual(len(d2_files), 1)
        d1_doc = parse_concept_file("b", dest, d1_files[0])
        d2_doc = parse_concept_file("b", dest, d2_files[0])
        assert d1_doc and d2_doc
        self.assertIn("0.5 fs", d1_doc.title)
        self.assertEqual(d1_doc.depends, [])
        self.assertTrue(any(d.endswith(d1_files[0].name) for d in d2_doc.depends))

        # replaced by (EN) and で置き換え (JA) set superseded_by; 撤回 resets cur_replacer
        d10_doc = parse_concept_file("b", dest, next((dest / "projects" / "legacy_proj" / "decisions").rglob("d10-*.md")))
        d11_doc = parse_concept_file("b", dest, next((dest / "projects" / "legacy_proj" / "decisions").rglob("d11-*.md")))
        d12_doc = parse_concept_file("b", dest, next((dest / "projects" / "legacy_proj" / "decisions").rglob("d12-*.md")))
        assert d10_doc and d11_doc and d12_doc
        self.assertTrue(d10_doc.superseded_by.endswith(d2_files[0].name))
        self.assertEqual(d11_doc.superseded_by, "")
        self.assertTrue(d12_doc.superseded_by.endswith(d2_files[0].name))

        # OpenMM section NOT mistaken for open_work; all 10 refs preserved; >6 status searchable in 0000-00.md
        pidx = (dest / "projects" / "legacy_proj" / "index.md").read_text(encoding="utf-8")
        self.assertNotIn("OpenMM 8.1", pidx)
        self.assertIn("ref 10", pidx)
        arch_log = (dest / "projects" / "legacy_proj" / "log" / "0000-00.md").read_text(encoding="utf-8")
        self.assertIn("* **Status**: status item 8", arch_log)

        # Multi-line LOG.md preserved & all .pages/*.txt concatenated
        proj_log = (dest / "projects" / "legacy_proj" / "log.md").read_text(encoding="utf-8")
        self.assertIn("LONG_DETAIL_TOKEN", proj_log)
        pages_txt = (dest / "bookshelf" / "kinetics" / "paper-a" / "pages.txt").read_text(encoding="utf-8")
        self.assertIn("PAGE_ONE_CONTENT", pages_txt)
        self.assertIn("PAGE_TWO_CONTENT", pages_txt)

        # Re-running without --force refuses to overwrite; overlapping dest refused
        with self.assertRaises(ConfigError):
            migrate_project(src, dest, project_name="legacy_proj")
        with self.assertRaises(ConfigError):
            migrate_project(src, src / "nested", project_name="legacy_proj")

        # Next: guidance skips `bundle add` when dest is already registered
        self.assertEqual(_cli("bundle", "add", str(dest), "--name", "team")[0], 0)
        rc_m, out_m, _ = _cli("migrate", str(src), "--to", str(dest), "--project", "legacy_proj", "--force")
        self.assertEqual(rc_m, 0)
        self.assertNotIn("bundle add", out_m)
        self.assertIn("--bundle team", out_m)

    def test_05_manual_index_sections_and_md_bookshelf_attachment(self) -> None:
        broot = Path(self.base) / "b_manual"
        init_bundle(broot, language="en")
        init_project(broot, "proj1", language="en")

        # Add manual trailing section to root index.md and similar heading to project index.md
        root_idx = broot / "index.md"
        root_idx.write_text(root_idx.read_text(encoding="utf-8") + "\n# Team Contacts\n\n- Lab Wiki\n", encoding="utf-8")
        proj_idx = broot / "projects" / "proj1" / "index.md"
        proj_idx.write_text(
            proj_idx.read_text(encoding="utf-8") + "\n## Contents of Appendix\n\n- Keep me intact.\n",
            encoding="utf-8",
        )
        # Attach a .md file into bookshelf
        src_md = Path(self.base) / "protocol.md"
        src_md.write_text("# Raw Protocol\nStep 1: measure absorbance.\n", encoding="utf-8")
        add_shelf_item(broot, topic="protocols", title="UV Protocol", slug="uv-proto", file_path=src_md)

        regenerate_indexes(broot)
        self.assertIn("# Team Contacts", root_idx.read_text(encoding="utf-8"))
        self.assertIn("Lab Wiki", root_idx.read_text(encoding="utf-8"))
        self.assertIn("## Contents of Appendix", proj_idx.read_text(encoding="utf-8"))
        self.assertIn("Keep me intact.", proj_idx.read_text(encoding="utf-8"))
        self.assertFalse((broot / "bookshelf" / "protocols" / "uv-proto" / "index.md").exists())
        v = validate_bundle(broot)
        self.assertEqual(v["errors"], [])
        self.assertEqual(v["warnings"], [])

    def test_06_codex_hook_json_apply_patch_and_manifest(self) -> None:
        self.assertEqual(_cli("init")[0], 0)
        work = Path(self.base) / "work_codex"
        work.mkdir()
        self.assertEqual(_cli("project", "add", "cat", "--dir", str(work))[0], 0)
        self.assertEqual(
            _cli(
                "record", "incident", "cat", "Raw overwrite", "overwrote csv",
                "--on", "scripts/fit.py", "--rule", "Never pass --inplace on raw CSV",
            )[0],
            0,
        )

        # Codex SessionStart must return valid JSON hookSpecificOutput (never starting with '[')
        start_out = handle_hook("codex", {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(work)})
        parsed_start = json.loads(start_out)
        self.assertEqual(parsed_start["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("project: cat", parsed_start["hookSpecificOutput"]["additionalContext"])

        # Codex PreToolUse with apply_patch raw patch string extracts target path
        patch = "*** Begin Patch\n*** Update File: scripts/fit.py\n@@\n-a\n+b\n*** End Patch"
        pre_out = handle_hook(
            "codex",
            {"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "tool_input": patch, "cwd": str(work), "session_id": "cx1"},
        )
        parsed_pre = json.loads(pre_out)
        self.assertEqual(parsed_pre["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertIn("Never pass --inplace", parsed_pre["hookSpecificOutput"]["additionalContext"])

        # hooks/codex.json uses CLAUDE_PLUGIN_ROOT fallback, no PostToolUseFailure, additionalContextLimit=0 (untruncated)
        codex_json = json.loads((REPO_ROOT / "hooks" / "codex.json").read_text(encoding="utf-8"))
        self.assertNotIn("PostToolUseFailure", codex_json["hooks"])
        self.assertIn("${CLAUDE_PLUGIN_ROOT:-${PLUGIN_ROOT}}", codex_json["hooks"]["SessionStart"][0]["hooks"][0]["command"])
        for ev_name in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse"):
            self.assertEqual(codex_json["hooks"][ev_name][0]["hooks"][0]["additionalContextLimit"], 0)

    def test_07_antigravity_agy_hook_protocol(self) -> None:
        self.assertEqual(_cli("init")[0], 0)
        parent = Path(self.base) / "parent_agy"
        proj_dir = parent / "catalyst"
        proj_dir.mkdir(parents=True)
        self.assertEqual(_cli("project", "add", "catalyst", "--dir", str(proj_dir), "--alias", "cat-study")[0], 0)
        self.assertEqual(
            _cli("record", "incident", "catalyst", "Overwrite", "what", "--on", "run.py", "--rule", "Use derived/ output")[0],
            0,
        )

        # 1. SessionStart emits injectSteps JSON
        s_out = handle_hook("agy", {"hookEventName": "SessionStart", "conversationId": "c1", "rootConversationId": "c1", "cwd": str(parent)})
        s_obj = json.loads(s_out)
        self.assertIn("catalyst", s_obj["injectSteps"][0]["systemMessage"]["systemMessage"])

        # Subagent SessionStart emits empty string
        sub_out = handle_hook("agy", {"hookEventName": "SessionStart", "conversationId": "sub1", "rootConversationId": "c1", "cwd": str(parent)})
        self.assertEqual(sub_out, "")

        # 2. PreInvocation with invocationNum=0 surfaces project once; repeated notification is silent
        tx = Path(self.base) / "transcript.jsonl"
        tx.write_text(json.dumps({"type": "USER_INPUT", "step_index": 1, "created_at": "t1"}) + "\n", encoding="utf-8")
        p_out = handle_hook(
            "agy",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(parent),
                "transcriptPath": str(tx),
                "invocationNum": 0,
                "lastUserInput": "Check catalyst reaction kinetics",
            },
        )
        p_obj = json.loads(p_out)
        self.assertIn("project: catalyst", p_obj["injectSteps"][0]["systemMessage"]["systemMessage"])

        p_dup = handle_hook(
            "agy",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(parent),
                "transcriptPath": str(tx),
                "invocationNum": 0,
                "lastUserInput": "Check catalyst reaction kinetics",
            },
        )
        self.assertEqual(p_dup, "")

        # 3. PreToolUse queues warning (returns "") and next PreInvocation delivers it via injectSteps
        pre_out = handle_hook(
            "agy",
            {
                "hookEventName": "PreToolUse",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(parent),
                "toolCall": {"name": "edit_file", "args": {"Path": str(proj_dir / "run.py")}},
            },
        )
        self.assertEqual(pre_out, "")
        inv_after = handle_hook(
            "agy",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(parent),
                "transcriptPath": str(tx),
                "invocationNum": 1,
                "lastUserInput": "Check catalyst reaction kinetics",
            },
        )
        self.assertIn("Use derived/ output", json.loads(inv_after)["injectSteps"][0]["systemMessage"]["systemMessage"])

        # 4. CHECKPOINT in transcript triggers compact restoration of surfaced project without duplicate prompt replay
        with open(tx, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "CHECKPOINT", "step_index": 2, "created_at": "t2"}) + "\n")
        cmp_out = handle_hook(
            "agy",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(parent),
                "transcriptPath": str(tx),
                "invocationNum": 1,
            },
        )
        cmp_msg = json.loads(cmp_out)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("[labmemo] project: catalyst", cmp_msg)
        self.assertNotIn("user prompts before compaction", cmp_msg)

    def test_08_09_compaction_budget_22_projects_boundaries_and_pretool_scoping(self) -> None:
        self.assertEqual(_cli("init")[0], 0)
        parent = Path(self.base) / "ws"
        parent.mkdir()
        for i in range(1, 23):
            pdir = parent / f"proj-{i:02d}"
            pdir.mkdir()
            self.assertEqual(
                _cli("project", "add", f"proj-{i:02d}", "--dir", str(pdir), "--purpose", f"Long description for project {i} studying catalysis kinetics.")[0],
                0,
            )
        # All 22 projects must appear without '+N more'
        start_all = handle_hook("start", {"source": "startup", "cwd": str(parent), "session_id": "s22"})
        for i in range(1, 23):
            self.assertIn(f"proj-{i:02d}", start_all)
        self.assertNotIn("more (`labmemo map`)", start_all)

        # Boundary tests: p2r-mlmm vs p2r-mlmm-docs, alias 'md' vs README.md
        d1 = parent / "p2r-mlmm"
        d2 = parent / "p2r-mlmm-docs"
        d1.mkdir()
        d2.mkdir()
        self.assertEqual(_cli("project", "add", "p2r-mlmm", "--dir", str(d1), "--alias", "md")[0], 0)
        self.assertEqual(_cli("project", "add", "p2r-mlmm-docs", "--dir", str(d2))[0], 0)

        out_b1 = handle_hook("prompt", {"cwd": str(parent), "session_id": "sb1", "prompt": "Update p2r-mlmm-docs and README.md"})
        self.assertIn("project: p2r-mlmm-docs", out_b1)
        self.assertNotIn("project: p2r-mlmm (", out_b1)

        out_b2 = handle_hook("prompt", {"cwd": str(parent), "session_id": "sb2", "prompt": "Check p2r-mlmm."})
        self.assertIn("project: p2r-mlmm (", out_b2)

        # Compaction inside project dir restores active project without prompt replay and resets un-restored projects
        self.assertIn("project: p2r-mlmm-docs", handle_hook("prompt", {"cwd": str(d1), "session_id": "scmp", "prompt": "Also check p2r-mlmm-docs"}))
        self.assertEqual(handle_hook("prompt", {"cwd": str(d1), "session_id": "scmp", "prompt": "Check p2r-mlmm-docs again"}), "")
        cmp = handle_hook("start", {"source": "compact", "cwd": str(d1), "session_id": "scmp"})
        self.assertIn("[labmemo] project: p2r-mlmm (", cmp)
        self.assertNotIn("user prompts before compaction", cmp)
        # Re-mentioning p2r-mlmm-docs after project-dir compaction resurfaces it
        resurf = handle_hook("prompt", {"cwd": str(d1), "session_id": "scmp", "prompt": "Back to p2r-mlmm-docs"})
        self.assertIn("project: p2r-mlmm-docs", resurf)

        # Pretool: ignores Read, prioritizes target file's project, shared_only outside projects, ./ and **/ matching
        self.assertEqual(
            _cli("record", "incident", "p2r-mlmm-docs", "Docs inc", "w", "--on", "scripts/**/build.py", "--rule", "Docs rule ONLY")[0],
            0,
        )
        self.assertEqual(
            _cli("record", "incident", "common", "Shared inc", "w", "--on", "global.cfg", "--rule", "Shared global rule")[0],
            0,
        )
        self.assertEqual(
            handle_hook("pretool", {"cwd": str(d2), "session_id": "sp1", "tool_name": "Read", "tool_input": {"file_path": str(d2 / "scripts" / "build.py")}}),
            "",
        )
        # Working in d1, editing d2/scripts/build.py -> matches d2's incident via zero-depth /**/
        pre_cross = handle_hook(
            "pretool",
            {"cwd": str(d1), "session_id": "sp1", "tool_name": "Edit", "tool_input": {"file_path": str(d2 / "scripts" / "build.py")}},
        )
        self.assertIn("Docs rule ONLY", pre_cross)
        # Editing outside any project does NOT leak p2r-mlmm-docs incident
        other = Path(self.base) / "untracked"
        other.mkdir()
        self.assertEqual(
            handle_hook("pretool", {"cwd": str(other), "session_id": "sp2", "tool_name": "Edit", "tool_input": {"file_path": "./scripts/build.py"}}),
            "",
        )
        self.assertIn(
            "Shared global rule",
            handle_hook("pretool", {"cwd": str(other), "session_id": "sp2", "tool_name": "Edit", "tool_input": {"file_path": "./global.cfg"}}),
        )

    def test_10_11_secrets_fts5_okurigana_arxiv_and_search_order(self) -> None:
        # Secrets: PEM full block, non-false-positive sk-learn / SK-MEL-28, Japanese-adjacent key
        fake_sk = "sk-" + "proj-" + "1234567890abcdefghijklmno"
        fake_pem = "-----BEGIN RSA " + "PRIVATE KEY-----\nSECRET_BODY_DATA\n-----END RSA " + "PRIVATE KEY-----"
        fake_pem_prompt = "-----BEGIN RSA " + "PRIVATE KEY-----\nTOP_SECRET_LINE\n-----END RSA " + "PRIVATE KEY-----"
        fake_hf = "hf_" + "1234567890abcdefghijklmno"
        fake_gh = "ghp_" + "1234567890abcdefghijklmnop"
        self.assertIsNone(detect_secret("Use sk-learn-random-forest-model and SK-MEL-28-resistant-cell-line"))
        self.assertIsNotNone(detect_secret(f"キーは{fake_sk}です"))
        self.assertIsNotNone(detect_secret(fake_pem))

        self.assertEqual(_cli("init")[0], 0)
        self.assertEqual(_cli("project", "add", "chem")[0], 0)
        broot = default_bundle_dir()
        # PEM body must be redacted in prompt history
        handle_hook("prompt", {"cwd": str(broot), "session_id": "sec1", "prompt": fake_pem_prompt})
        cmp = handle_hook("start", {"source": "compact", "cwd": str(broot), "session_id": "sec1"})
        self.assertNotIn("TOP_SECRET_LINE", cmp)

        # retract with secret fails BEFORE mutating concept
        dec_p = write_concept(broot, concept_type="Decision", title="Safe Dec", body="水溶媒を使うことにする。scripts/featurize.py と model/x-1。DFT -2345.67891 Hartree, arXiv:2401.12345", project="chem")
        with self.assertRaises(ConfigError):
            retract_concept(broot, str(dec_p), f"leaked {fake_hf}", project="chem")
        self.assertEqual(parse_concept_file("personal", broot, dec_p).status, "stable")

        # shelf add with secret fails BEFORE writing any files
        src_f = Path(self.base) / "s.txt"
        src_f.write_text("hello", encoding="utf-8")
        with self.assertRaises(ConfigError):
            add_shelf_item(broot, topic="sec", title="Bad", summary=fake_gh, file_path=src_f)
        self.assertFalse((broot / "bookshelf" / "sec").exists())

        # arXiv regex does not match DFT energy -2345.67891
        self.assertEqual(ARXIV_RE.findall("E = -2345.67891 Hartree"), [])
        self.assertEqual(ARXIV_RE.findall("ref arXiv:2401.12345v2"), ["2401.12345v2"])

        # FTS5: Japanese okurigana prefix, sub-identifier, punctuation-only query, AND-before-OR log match, _find_page_at
        append_log(broot / "projects" / "chem" / "log.md", broot, "Note", "UNIQUE_LOG_ALPHA UNIQUE_LOG_BETA exact log hit")
        write_concept(broot, concept_type="Decision", title="Partial", body="UNIQUE_LOG_ALPHA only", project="chem")
        with MemoIndex(load_config()) as idx:
            idx.sync()
            self.assertTrue(idx.search("使う", project="chem"))
            self.assertTrue(idx.search("featurize.py", project="chem"))
            self.assertTrue(idx.search("x-1", project="chem"))
            self.assertEqual(idx.search("???"), [])
            both_hits = idx.search("UNIQUE_LOG_ALPHA UNIQUE_LOG_BETA", project="chem", limit=1)
            self.assertEqual(len(both_hits), 1)
            self.assertEqual(both_hits[0]["match_source"], "log")
        self.assertIsNone(_find_page_at("[Page 1] hello\n[Page 2] world", "MISSING_WORD"))

        # Japanese shelf topic matches in shelf search
        add_shelf_item(broot, topic="触媒", title="Catalyst Paper", summary="Kinetics study")
        rc_sh, out_sh, _ = _cli("shelf", "search", "Kinetics", "--topic", "触媒")
        self.assertEqual(rc_sh, 0)
        self.assertIn("Catalyst Paper", out_sh)

    def test_12_13_14_config_filters_timestamps_symlinks_wrapper_and_small_improvements(self) -> None:
        self.assertEqual(_cli("init", "--language", "ja")[0], 0)
        cfg = load_config()
        # Preserve custom cache_dir/state_dir in config.json across save_config
        raw_cfg = json.loads(cfg.config_path.read_text(encoding="utf-8"))
        raw_cfg["cache_dir"] = str(Path(self.base) / "custom_cache")
        raw_cfg["state_dir"] = str(Path(self.base) / "custom_state")
        cfg.config_path.write_text(json.dumps(raw_cfg), encoding="utf-8")

        pdir = Path(self.base) / "cat_work"
        pdir.mkdir()
        self.assertEqual(_cli("project", "add", "catalyst", "--dir", str(pdir))[0], 0)
        # Updating alias must preserve --dir and custom cache_dir/state_dir
        self.assertEqual(_cli("project", "add", "catalyst", "--alias", "cat")[0], 0)
        saved = json.loads(cfg.config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["cache_dir"], str(Path(self.base) / "custom_cache"))
        self.assertEqual(saved["state_dir"], str(Path(self.base) / "custom_state"))
        self.assertEqual(saved["projects"][0]["root"], str(pdir.resolve()))
        self.assertEqual(saved["projects"][0]["aliases"], ["cat"])

        # LABMEMO_USER overrides config.json user
        with mock.patch.dict(os.environ, {"LABMEMO_USER": "override_user"}):
            self.assertEqual(load_config().user, "override_user")

        # Readonly bundle cannot be bypassed via --bundle /abs/path
        ro_b = Path(self.base) / "ro_bundle"
        init_bundle(ro_b)
        init_project(ro_b, "ro_p")
        self.assertEqual(_cli("bundle", "add", str(ro_b), "--name", "ro", "--readonly")[0], 0)
        rc_ro, _, err_ro = _cli("record", "log", "ro_p", "Note", "blocked", "--bundle", str(ro_b))
        self.assertEqual(rc_ro, 2)
        self.assertIn("read-only", err_ro)

        # search -p supports alias and rejects unknown project
        self.assertEqual(_cli("record", "decide", "catalyst", "Water solvent", "--topic", "反応条件")[0], 0)
        rc_sa, out_sa, _ = _cli("search", "Water", "-p", "cat")
        self.assertEqual(rc_sa, 0)
        self.assertIn("Water solvent", out_sa)
        self.assertEqual(_cli("search", "Water", "-p", "nonexistent_proj")[0], 2)

        # Japanese --topic preserves human heading and existing JA bundle language survives EN config
        broot = default_bundle_dir()
        t_idx = next((broot / "projects" / "catalyst" / "decisions").glob("topic-*/index.md"))
        self.assertTrue(t_idx.read_text(encoding="utf-8").startswith("# 反応条件"))
        self.assertIn("# プロジェクト一覧", (broot / "index.md").read_text(encoding="utf-8"))

        # --supersedes pre-validation refuses double supersede without creating orphan file
        dec1 = next((broot / "projects" / "catalyst" / "decisions").rglob("water-solvent.md"))
        dec2 = write_concept(broot, concept_type="Decision", title="New Water", body="b", project="catalyst", supersedes=str(dec1))
        before_files = set((broot / "projects" / "catalyst" / "decisions").rglob("*.md"))
        with self.assertRaises(ConfigError):
            write_concept(broot, concept_type="Decision", title="Third Water", body="b", project="catalyst", supersedes=str(dec1))
        self.assertEqual(set((broot / "projects" / "catalyst" / "decisions").rglob("*.md")), before_files)

        # Invalid project names & invalid log dates rejected
        self.assertEqual(_cli("project", "add", "../escape")[0], 2)
        self.assertEqual(_cli("project", "add", "common")[0], 2)
        self.assertEqual(_cli("record", "log", "catalyst", "Note", "bad date", "--date", "2026-99-99")[0], 2)

        # Timestamps, empty frontmatter, symlink dir escape, missing root index.md
        self.assertIsNone(parse_timestamp("2026-02-30T00:00:00Z"))
        fm_e, body_e, err_e = split_frontmatter("---\n---\nhello\n")
        self.assertIsNone(err_e)
        self.assertEqual(fm_e, {})
        self.assertEqual(body_e, "hello\n")

        bad_b = Path(self.base) / "bad_bundle"
        bad_b.mkdir()
        outside = Path(self.base) / "outside_dir"
        outside.mkdir()
        sym_created = True
        try:
            os.symlink(outside, bad_b / "escape_dir")
        except OSError:
            if os.name != "nt":
                raise
            sym_created = False
        vb = validate_bundle(bad_b)
        self.assertTrue(any("root index.md is missing" in e for e in vb["errors"]))
        if sym_created:
            self.assertTrue(any("symlink escapes bundle root" in e for e in vb["errors"]))

        # Corrupted SQLite DB auto-rebuilds with 0600 permissions (POSIX)
        with MemoIndex(load_config()) as idx:
            db_p = idx.db_path
        db_p.write_text("CORRUPTED_NOT_SQLITE", encoding="utf-8")
        with MemoIndex(load_config()) as idx2:
            idx2.sync()
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(idx2.db_path.stat().st_mode), 0o600)

        # bin/labmemo symlink resolution & invalid hook flags exit 1 (never 0 or blocking 2)
        if os.name != "nt":
            link_bin = Path(self.base) / "labmemo-symlink"
            os.symlink(REPO_ROOT / "bin" / "labmemo", link_bin)
            env = dict(os.environ, LABMEMO_PYTHON=sys.executable)
            res_ver = subprocess.run([str(link_bin), "--version"], env=env, capture_output=True, text=True)
            self.assertEqual(res_ver.returncode, 0)
            from labmemo import __version__
            self.assertIn(f"labmemo {__version__}", res_ver.stdout)

            res_bad = subprocess.run([str(link_bin), "hook", "start", "--bogus"], env=env, capture_output=True, text=True)
            self.assertEqual(res_bad.returncode, 1)
        rc_bad_cli, _, _ = _cli("hook", "bad_event")
        self.assertEqual(rc_bad_cli, 1)

        # _locate_skill_file checks site.getuserbase()
        fake_ub = Path(self.base) / "userbase"
        fake_skill = fake_ub / "share" / "labmemo" / "skill" / "labmemo" / "SKILL.md"
        fake_skill.parent.mkdir(parents=True)
        fake_skill.write_text("# skill\n", encoding="utf-8")
        with mock.patch("labmemo.cli.site.getuserbase", return_value=str(fake_ub)):
            self.assertIsNotNone(_locate_skill_file())

    def test_symlink_dot_labmemo_discovery_deduplicates_and_syncs(self) -> None:
        """discover_bundle must resolve symlinked .labmemo so cwd=$HOME does not add a duplicate unresolved bundle."""
        real_b = Path(self.base) / "real_storage" / ".labmemo"
        init_bundle(real_b, language="en")
        asset = real_b / "bookshelf" / "demo" / "paper-1" / "pages.txt"
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_text("page 1 text\n", encoding="utf-8")
        note = real_b / "bookshelf" / "demo" / "paper-1.md"
        note.write_text(
            "---\ntype: Paper\ntitle: Demo Paper\ndescription: Demo Paper\n"
            "status: stable\nsources:\n- id: pages\n  resource: /bookshelf/demo/paper-1/pages.txt\n---\n# Demo\n",
            encoding="utf-8",
        )
        fake_home = Path(self.base) / "fake_home"
        fake_home.mkdir()
        try:
            os.symlink(real_b, fake_home / ".labmemo")
        except OSError:
            if os.name == "nt":
                self.skipTest("Directory symlink creation requires privilege on Windows")
            raise

        # Configure real_b explicitly, then load_config with cwd=fake_home where .labmemo is a symlink to real_b
        cfg_p = Path(self.base) / "sym_config.json"
        cfg_p.write_text(
            json.dumps({"bundles": [{"name": "personal", "path": str(real_b)}], "cache_dir": str(Path(self.base) / "sym_cache")}),
            encoding="utf-8",
        )
        cfg = load_config(config_path=cfg_p, cwd=fake_home)
        self.assertEqual(len(cfg.bundles), 1)
        self.assertEqual(cfg.bundles[0].path, real_b.resolve())
        with MemoIndex(cfg) as idx:
            idx.sync(force=True)
            hits = idx.search("Demo Paper")
            self.assertTrue(hits)

