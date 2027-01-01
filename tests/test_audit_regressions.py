"""Regression tests covering all usability audit findings (M1-M9, Med 1-7, Minor 1-4)."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from labmemo.cli import main
from labmemo.config import load_config, locked_bundle
from labmemo.hook import handle_hook
from labmemo.okf import init_bundle, parse_concept_file, regenerate_indexes, validate_bundle
from tests.isolation import IsolatedTestCase


def _cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = main(list(args))
    return rc, out.getvalue(), err.getvalue()


class TestAuditRegressions(IsolatedTestCase):
    def test_m1_skill_path_and_init_hint(self) -> None:
        rc, out, _ = _cli("skill-path")
        self.assertEqual(rc, 0)
        skill_file = Path(out.strip())
        self.assertTrue(skill_file.is_file())
        self.assertEqual(skill_file.name, "SKILL.md")

        rc_i, out_i, _ = _cli("init")
        self.assertEqual(rc_i, 0)
        self.assertIn("Skill file:", out_i)

    def test_m2_shared_permissions_gitignore_gitattributes_and_lock_fallback(self) -> None:
        old_umask = os.umask(0o022) if os.name != "nt" else None
        try:
            shared = Path(self.base) / "shared-mem"
            rc, _, _ = _cli("init", str(shared), "--title", "Shared Lab", "--no-register")
            self.assertEqual(rc, 0)
            if os.name != "nt":
                idx_mode = stat.S_IMODE((shared / "index.md").stat().st_mode)
                self.assertEqual(idx_mode & 0o044, 0o044)
            self.assertTrue((shared / ".gitignore").is_file())
            gi_txt = (shared / ".gitignore").read_text(encoding="utf-8")
            self.assertIn(".labmemo.lock", gi_txt)
            self.assertIn(".labmemo.lock.d/", gi_txt)
            self.assertIn(".obsidian/", gi_txt)
            self.assertTrue((shared / ".gitattributes").is_file())
            self.assertIn("merge=union", (shared / ".gitattributes").read_text(encoding="utf-8"))

            # config.json remains 0600 on POSIX
            rc_p, _, _ = _cli("init")
            self.assertEqual(rc_p, 0)
            if os.name != "nt":
                cfg_mode = stat.S_IMODE(load_config().config_path.stat().st_mode)
                self.assertEqual(cfg_mode, 0o600)

                # Readonly bundle directory triggers cache lock fallback rather than crashing
                os.chmod(shared, 0o555)
                try:
                    with locked_bundle(shared):
                        pass
                finally:
                    os.chmod(shared, 0o755)
            else:
                with locked_bundle(shared):
                    pass
        finally:
            if old_umask is not None:
                os.umask(old_umask)

    def test_m3_m4_readonly_bundle_binding_and_cross_bundle_shared_rules(self) -> None:
        shared = Path(self.base) / "shared-chem"
        alice_dir = Path(self.base) / "alice_work" / "team-proj"
        bob_dir = Path(self.base) / "bob_work" / "team-proj"
        my_dir = Path(self.base) / "bob_work" / "my-proj"
        for d in (alice_dir, bob_dir, my_dir):
            d.mkdir(parents=True)

        # Maintainer sets up shared bundle with a project and shared rule
        self.assertEqual(_cli("init", str(shared), "--name", "chem-lab")[0], 0)
        self.assertEqual(_cli("project", "add", "team-proj", "--dir", str(alice_dir), "--bundle", "chem-lab")[0], 0)
        self.assertEqual(_cli("record", "rule", "common", "Never commit raw clinical CSVs", "--label", "Clinical", "--bundle", "chem-lab")[0], 0)
        # Personal local path must NOT be leaked into shared index.md
        idx_text = (shared / "projects" / "team-proj" / "index.md").read_text(encoding="utf-8")
        self.assertNotIn(str(alice_dir), idx_text)

        # Remount shared as --readonly alongside personal bundle
        self.assertEqual(_cli("bundle", "remove", "chem-lab")[0], 0)
        self.assertEqual(_cli("init")[0], 0)
        self.assertEqual(_cli("bundle", "add", str(shared), "--name", "chem-lab", "--readonly")[0], 0)

        # M3: binding an EXISTING shared project works on --readonly bundle
        rc, out, _ = _cli("project", "add", "team-proj", "--dir", str(bob_dir), "--bundle", "chem-lab")
        self.assertEqual(rc, 0)
        self.assertIn("Bound existing", out)
        # Creating a NEW project on --readonly bundle still fails
        rc_new, _, err_new = _cli("project", "add", "brand-new", "--bundle", "chem-lab")
        self.assertEqual(rc_new, 2)
        self.assertIn("read-only", err_new)

        # M4: personal project hook start still surfaces shared rules from chem-lab bundle
        self.assertEqual(_cli("project", "add", "my-proj", "--dir", str(my_dir))[0], 0)
        self.assertEqual(_cli("record", "rule", "my-proj", "Use seed 42", "--label", "Seed")[0], 0)
        start_out = handle_hook("start", {"source": "startup", "cwd": str(my_dir)})
        self.assertIn("Use seed 42", start_out)
        self.assertIn("Never commit raw clinical CSVs", start_out)

    def test_m5_minor4_shelf_page_numbers_topic_dedup_and_retracted(self) -> None:
        self.assertEqual(_cli("init")[0], 0)
        self.assertEqual(_cli("project", "add", "qsar")[0], 0)
        doc_txt = Path(self.base) / "best2005.txt"
        doc_txt.write_text(
            "[Page 1]\n" + ("alpha beta gamma " * 40) + "\nNEAR_END_OF_PAGE1_TOKEN\n"
            "[Page 2]\nCommittor distribution validation PAGE2_ONLY_TOKEN.\n",
            encoding="utf-8",
        )
        rc, out, _ = _cli(
            "shelf", "add", str(doc_txt), "--topic", "Path Sampling", "--type", "paper",
            "--title", "Best & Hummer 2005", "--summary", "Committor test with PAGE2_ONLY_TOKEN summary.",
        )
        self.assertEqual(rc, 0)

        # Page 1 tail token MUST report p.1 (not p.2) and appear once (no duplicate from original .txt)
        rc1, out1, _ = _cli("shelf", "search", "NEAR_END_OF_PAGE1_TOKEN", "--json")
        self.assertEqual(rc1, 0)
        hits1 = json.loads(out1)
        self.assertEqual(len(hits1), 1)
        self.assertEqual(hits1[0]["page"], 1)

        # Topic with space & uppercase matches slugified folder
        rc2, out2, _ = _cli("shelf", "search", "PAGE2_ONLY_TOKEN", "--topic", "Path Sampling", "--json")
        self.assertEqual(rc2, 0)
        hits2 = json.loads(out2)
        self.assertEqual(len(hits2), 1)
        # Minor 4: concept hit merged with asset page number
        self.assertEqual(hits2[0]["page"], 2)

        # Retracted bookshelf item does not reappear in active shelf search
        rc_r, _, _ = _cli("record", "retract", "common", "bookshelf/path-sampling/best-hummer-2005.md", "Wrong version")
        self.assertEqual(rc_r, 0)
        rc3, out3, _ = _cli("shelf", "search", "NEAR_END_OF_PAGE1_TOKEN", "--json")
        self.assertEqual(rc3, 0)
        self.assertEqual(json.loads(out3), [])

    def test_m6_m7_m8_med1_med2_med7_records_trust_depends_supersedes_and_ghost_guard(self) -> None:
        self.assertEqual(_cli("init")[0], 0)
        self.assertEqual(_cli("project", "add", "qsar")[0], 0)

        # M8: typo project fails without creating ghost directory
        rc_typo, _, err_typo = _cli("record", "decide", "qasr-typo", "Should fail")
        self.assertEqual(rc_typo, 2)
        self.assertIn("does not exist", err_typo)
        bundle = load_config().bundles[0].path
        self.assertFalse((bundle / "projects" / "qasr-typo").exists())

        # M7: quote without --verified defaults to agent / unverified
        rc_d1, out_d1, _ = _cli(
            "record", "decide", "qsar",
            "Use Bemis-Murcko scaffold split rather than random split for test evaluation.",
            "Evaluate on Bemis-Murcko scaffolds.",
            "--topic", "eval", "--title", "Scaffold split", "--slug", "split-policy",
        )
        self.assertEqual(rc_d1, 0)
        d1_path = Path(out_d1.split("Recorded decision:", 1)[1].strip().splitlines()[0])
        doc1 = parse_concept_file("personal", bundle, d1_path)
        self.assertEqual(doc1.trust_tier, "unverified")
        self.assertEqual(doc1.generated["by"], "agent/labmemo")
        # Med 1: description defaults to decision body, not title
        self.assertIn("rather than random split", doc1.description)

        # M7: generic labmemo verify with human actor promotes concept to human-reviewed
        rc_v, _, _ = _cli("verify", str(d1_path.relative_to(bundle)), "--by", "alice")
        self.assertEqual(rc_v, 0)
        self.assertEqual(parse_concept_file("personal", bundle, d1_path).trust_tier, "human-reviewed")

        # M6: --depends without leading '/' is normalized and passes check with 0 warnings
        rc_d2, _, _ = _cli(
            "record", "decide", "qsar", "Train GNN on scaffold split",
            "--topic", "model", "--title", "GNN model",
            "--depends", "projects/qsar/decisions/eval/split-policy.md",
        )
        self.assertEqual(rc_d2, 0)
        chk = validate_bundle(bundle)
        self.assertEqual(chk["errors"], [])
        self.assertEqual(chk["warnings"], [])

        # M6: --supersedes into a DIFFERENT topic with the SAME slug still warns dependent records
        rc_d3, out_d3, _ = _cli(
            "record", "decide", "qsar", "Switch to temporal split",
            "--topic", "eval-v2", "--title", "Temporal split", "--slug", "split-policy",
            "--supersedes", "projects/qsar/decisions/eval/split-policy.md", "--json",
        )
        self.assertEqual(rc_d3, 0)
        data_d3 = json.loads(out_d3)
        self.assertTrue(any("gnn-model" in u for u in data_d3["impacted"]))

        # Med 1: search does not duplicate auto-linked log lines or surface deprecated decision log lines
        rc_s, out_s, _ = _cli("search", "Scaffold split", "--json")
        self.assertEqual(rc_s, 0)
        hits_s = json.loads(out_s)
        self.assertFalse(any(h["match_source"] == "log" and "split-policy.md" in h["description"] for h in hits_s))

        # Med 7: record reject --quote
        rc_rj, out_rj, _ = _cli(
            "record", "reject", "qsar", "Random 80/20 split", "Leaks analogs",
            "--quote", "Skip random split",
        )
        self.assertEqual(rc_rj, 0)
        rj_path = Path(out_rj.split("Recorded rejection:", 1)[1].strip())
        self.assertEqual(parse_concept_file("personal", bundle, rj_path).quote, "Skip random split")

        # M8: retract common does not create projects/common/
        self.assertEqual(_cli("record", "note", "common", "Shared tip", "Tip summary")[0], 0)
        rc_rc, _, _ = _cli("record", "retract", "common", "notes/shared-tip.md", "Obsolete")
        self.assertEqual(rc_rc, 0)
        self.assertFalse((bundle / "projects" / "common").exists())

        # Med 7: custom section after ## Contents in projects/<name>/index.md is preserved
        pidx = bundle / "projects" / "qsar" / "index.md"
        pidx.write_text(pidx.read_text(encoding="utf-8") + "\n## Custom Notes\n\nKeep this section.\n", encoding="utf-8")
        regenerate_indexes(bundle)
        self.assertIn("## Custom Notes", pidx.read_text(encoding="utf-8"))
        self.assertIn("Keep this section.", pidx.read_text(encoding="utf-8"))

        # Med 2: --bundle option on record decide distinguishes same-named projects across bundles
        b2 = Path(self.base) / "team-bundle"
        self.assertEqual(_cli("init", str(b2), "--name", "team")[0], 0)
        self.assertEqual(_cli("project", "add", "qsar", "--bundle", "team")[0], 0)
        rc_b2, out_b2, _ = _cli("record", "decide", "qsar", "Team-specific decision", "--bundle", "team")
        self.assertEqual(rc_b2, 0)
        self.assertIn(str(b2.resolve()), out_b2)

    def test_m9_minor1_minor2_hook_scoping_validation_and_session_isolation(self) -> None:
        wa = Path(self.base) / "work" / "proj-a"
        wb = Path(self.base) / "work" / "proj-b"
        wa.mkdir(parents=True)
        wb.mkdir(parents=True)
        self.assertEqual(_cli("init")[0], 0)
        self.assertEqual(_cli("project", "add", "proj-a", "--dir", str(wa))[0], 0)
        self.assertEqual(_cli("project", "add", "proj-b", "--dir", str(wb))[0], 0)
        self.assertEqual(
            _cli("record", "incident", "proj-a", "Only r.py", "r.py broke", "--on", "r.py", "--rule", "Check r.py")[0],
            0,
        )
        # M9: must NOT match featurizer.py (substring) or unrelated proj-b
        self.assertEqual(handle_hook("pretool", {"cwd": str(wb), "tool_input": {"file_path": str(wb / "featurizer.py")}}), "")
        self.assertEqual(handle_hook("pretool", {"cwd": str(wb), "tool_input": {"file_path": str(wb / "r.py")}}), "")
        self.assertIn("Check r.py", handle_hook("pretool", {"cwd": str(wa), "tool_input": {"file_path": str(wa / "scripts" / "r.py")}}))

        # Minor 1: session state without session_id is isolated per cwd hash
        ws_a = Path(self.base) / "ws_a"
        ws_b = Path(self.base) / "ws_b"
        ws_a.mkdir()
        ws_b.mkdir()
        self.assertIn("project: proj-a", handle_hook("prompt", {"cwd": str(ws_a), "prompt": "Inspect proj-a"}))
        self.assertIn("project: proj-b", handle_hook("prompt", {"cwd": str(ws_b), "prompt": "Inspect proj-b"}))
        out_a = handle_hook("start", {"source": "compact", "cwd": str(ws_a)})
        out_b = handle_hook("start", {"source": "compact", "cwd": str(ws_b)})
        self.assertIn("[labmemo] project: proj-a", out_a)
        self.assertNotIn("[labmemo] project: proj-b", out_a)
        self.assertIn("[labmemo] project: proj-b", out_b)
        self.assertNotIn("[labmemo] project: proj-a", out_b)

        # M9: invalid hook event exits non-zero (via __main__ and bin/labmemo)
        repo_root = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONPATH=str(repo_root / "src"), LABMEMO_PYTHON=sys.executable)
        bad = subprocess.run([sys.executable, "-m", "labmemo", "hook", "compact"], env=env, capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertTrue(bad.stderr.strip())
        if os.name != "nt":
            bin_ver = subprocess.run([str(repo_root / "bin" / "labmemo"), "--version"], env=env, capture_output=True, text=True)
            self.assertEqual(bin_ver.returncode, 0)
            self.assertIn("labmemo ", bin_ver.stdout)

    def test_med3_med5_med6_check_bundle_path_migrate_en_status_and_show_log_line(self) -> None:
        # Med 3: unregistered bundle check --bundle <path> detects broken premises, missing okf_version, broken sources
        unreg = Path(self.base) / "unreg-bundle"
        self.assertEqual(_cli("init", str(unreg), "--no-register")[0], 0)
        self.assertEqual(_cli("project", "add", "p1", "--bundle", str(unreg))[0], 0)
        # Re-remove from config so it is genuinely unregistered
        _cli("bundle", "remove", unreg.name)
        _cli("project", "remove", "p1")
        # Create base + dependent + supersede directly via bundle path
        self.assertEqual(_cli("record", "decide", "p1", "Base", "--bundle", str(unreg), "--slug", "base", "--topic", "t")[0], 0)
        self.assertEqual(
            _cli("record", "decide", "p1", "Dep", "--bundle", str(unreg), "--slug", "dep", "--topic", "t", "--depends", "projects/p1/decisions/t/base.md")[0],
            0,
        )
        self.assertEqual(
            _cli("record", "decide", "p1", "NewBase", "--bundle", str(unreg), "--slug", "newbase", "--topic", "t", "--supersedes", "projects/p1/decisions/t/base.md")[0],
            0,
        )
        rc_chk, out_chk, _ = _cli("check", "--bundle", str(unreg), "--json")
        self.assertEqual(rc_chk, 0)
        self.assertEqual(len(json.loads(out_chk)["broken_premises"]), 1)

        # Missing okf_version in root index.md is an error
        ridx = unreg / "index.md"
        ridx.write_text("---\ntitle: No version\n---\n\n# Projects\n", encoding="utf-8")
        self.assertTrue(any("okf_version" in e for e in validate_bundle(unreg)["errors"]))

        # Med 6: status strips YAML from constraints & includes them in JSON; show handles log.md:line; incident hint
        self.assertEqual(_cli("init")[0], 0)
        self.assertEqual(_cli("project", "add", "demo")[0], 0)
        self.assertEqual(_cli("record", "rule", "demo", "Keep deterministic seed")[0], 0)
        rc_inc, out_inc, _ = _cli("record", "incident", "demo", "No matcher", "Something happened", "--rule", "Do X")
        self.assertEqual(rc_inc, 0)
        self.assertIn("Hint:", out_inc)

        rc_st, out_st, _ = _cli("status", "demo")
        self.assertEqual(rc_st, 0)
        self.assertNotIn("type: Rule", out_st)
        self.assertIn("Keep deterministic seed", out_st)
        rc_stj, out_stj, _ = _cli("status", "demo", "--json")
        self.assertEqual(rc_stj, 0)
        st_data = json.loads(out_stj)
        self.assertIn("Keep deterministic seed", st_data["constraints"])
        self.assertIn("# demo", st_data["index_text"])

        rc_lg, _, _ = _cli("record", "log", "demo", "Note", "UNIQUE_LOG_SHOW_TOKEN")
        self.assertEqual(rc_lg, 0)
        log_hits = json.loads(_cli("search", "UNIQUE_LOG_SHOW_TOKEN", "--json")[1])
        self.assertTrue(log_hits)
        rc_sh, out_sh, _ = _cli("show", log_hits[0]["abs_path"])
        self.assertEqual(rc_sh, 0)
        self.assertIn("UNIQUE_LOG_SHOW_TOKEN", out_sh)

        # Med 5: migrate --language en --register uses English headings & registers project
        leg = Path(self.base) / "legacy_en"
        leg.mkdir()
        (leg / "AGENTS.md").write_text("# leg\n\n## Purpose\nRun MD.\n\n## 本 project 固有の制約\nS1 Use fp32.\n", encoding="utf-8")
        mig_dest = Path(self.base) / "mig_en_bundle"
        rc_m, _, _ = _cli("migrate", str(leg), "--to", str(mig_dest), "--project", "leg-en", "--language", "en", "--register")
        self.assertEqual(rc_m, 0)
        pidx_en = (mig_dest / "projects" / "leg-en" / "index.md").read_text(encoding="utf-8")
        self.assertIn("## Purpose and Conclusion", pidx_en)
        self.assertNotIn("## 目的と結論", pidx_en)
        c_en = (mig_dest / "projects" / "leg-en" / "rules" / "constraints.md").read_text(encoding="utf-8")
        self.assertIn("leg-en project constraints", c_en)
        self.assertTrue(any(p.name == "leg-en" for p in load_config().projects))
