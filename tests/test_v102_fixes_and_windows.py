"""Regression tests for post-v1.0.1 runtime fixes (8 portable issues) and cross-platform Windows support."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from isolation import IsolatedTestCase

from labmemo.__main__ import _fast_main
from labmemo.cli import _locate_skill_file, main as cli_main
from labmemo.config import (
    _pid_alive,
    acquire_flock,
    default_bundle_dir,
    default_cache_dir,
    load_config,
    release_flock,
)
from labmemo.hook import (
    MAX_COMPACT_PROMPTS_CHARS,
    MAX_COMPACT_SINGLE_PROMPT_CHARS,
    _parse_project_overview,
    handle_hook,
)
from labmemo.index import MemoIndex
from labmemo.okf import (
    append_rule,
    extract_project_one_liner,
    init_bundle,
    init_project,
    parse_concept_file,
    regenerate_indexes,
    resolve_okf_path,
    resolve_target_concept,
    retract_concept,
    write_concept,
)
from labmemo.shelf import add_shelf_item

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli_main(list(args))
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 1
    return rc, out.getvalue(), err.getvalue()


class TestV102FixesAndWindows(IsolatedTestCase):
    def test_01_incremental_regenerate_indexes_skips_unrelated_projects_and_matches_full(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        broot = default_bundle_dir()
        for pname in ("alpha", "beta", "gamma"):
            init_project(broot, pname, purpose=f"Goal of {pname}.", language="en")
            for i in range(4):
                write_concept(
                    broot,
                    concept_type="Decision",
                    title=f"{pname} choice {i}",
                    body=f"Body {pname} {i}",
                    project=pname,
                    topic="methods",
                    slug=f"{pname}-c-{i}",
                    language="en",
                )
        write_concept(
            broot,
            concept_type="Note",
            title="Shared protocol",
            body="Shared note body",
            slug="shared-proto",
            language="en",
        )

        # Adding a decision in alpha must NOT parse files in beta, gamma, or shared notes
        parsed_paths: list[str] = []
        orig_parse = parse_concept_file

        def _spy(bname: str, root: Path, path: Path):
            parsed_paths.append(path.relative_to(root).as_posix())
            return orig_parse(bname, root, path)

        with mock.patch("labmemo.okf.parse_concept_file", side_effect=_spy):
            new_dec = write_concept(
                broot,
                concept_type="Decision",
                title="Alpha incremental decision",
                body="Incremental body",
                project="alpha",
                topic="methods",
                slug="alpha-inc",
                language="en",
            )
            append_rule(broot, "Always keep alpha raw inputs immutable", project="alpha", language="en")
            retract_concept(broot, str(new_dec), "Superseded test", project="alpha", language="en")

        self.assertTrue(any(p.startswith("projects/alpha/") for p in parsed_paths))
        self.assertFalse(any(p.startswith("projects/beta/") for p in parsed_paths), parsed_paths)
        self.assertFalse(any(p.startswith("projects/gamma/") for p in parsed_paths), parsed_paths)
        self.assertFalse(any(p.startswith("notes/") for p in parsed_paths), parsed_paths)

        # Snapshot all generated index.md files after incremental updates
        idx_files = sorted(p for p in broot.rglob("index.md"))
        before_full = {p.relative_to(broot).as_posix(): p.read_text(encoding="utf-8") for p in idx_files}

        # Full regenerate_indexes must produce byte-for-byte identical outputs (0 files changed)
        changed = regenerate_indexes(broot, language="en")
        after_full = {p.relative_to(broot).as_posix(): p.read_text(encoding="utf-8") for p in sorted(broot.rglob("index.md"))}
        self.assertEqual(before_full, after_full)
        self.assertEqual(changed, 0)

        # Adding a shared note updates only notes/ + root index.md, skipping all projects/
        parsed_paths.clear()
        with mock.patch("labmemo.okf.parse_concept_file", side_effect=_spy):
            write_concept(
                broot,
                concept_type="Note",
                title="Second shared note",
                body="Second shared note body",
                slug="shared-proto-2",
                language="en",
            )
        self.assertTrue(any(p.startswith("notes/") for p in parsed_paths))
        self.assertFalse(any(p.startswith("projects/") for p in parsed_paths), parsed_paths)
        before_shared_full = {
            p.relative_to(broot).as_posix(): p.read_text(encoding="utf-8") for p in sorted(broot.rglob("index.md"))
        }
        self.assertEqual(regenerate_indexes(broot, language="en"), 0)
        after_shared_full = {
            p.relative_to(broot).as_posix(): p.read_text(encoding="utf-8") for p in sorted(broot.rglob("index.md"))
        }
        self.assertEqual(before_shared_full, after_shared_full)

    def test_02_posttool_ignores_antigravity_non_error_read_and_zero_exit_shell(self) -> None:
        proj_dir = Path(self.base) / "work_alpha"
        proj_dir.mkdir(parents=True)
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        self.assertEqual(_run_cli("project", "add", "alpha", "--dir", str(proj_dir))[0], 0)
        broot = default_bundle_dir()
        write_concept(
            broot,
            concept_type="Incident",
            title="Flock timeout rule",
            body="Never hang without lock timeout",
            project="alpha",
            rule="Always bound file lock waits",
            error_substr="locked-bundle-flock",
            verified_by="alice",
        )

        # Antigravity PostToolUse on read_file returning normal file content mentioning error_substr must NOT fire
        out_read = handle_hook(
            "agy",
            {
                "hookEventName": "PostToolUse",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(proj_dir),
                "toolCall": {"name": "read_file", "args": {"Path": str(proj_dir / "notes.md")}},
                "result": "Showing lines 1-5: reference to locked-bundle-flock in docs",
            },
        )
        self.assertEqual(out_read, "")
        # Drain PreInvocation queue -> must be empty
        pre_after_read = handle_hook(
            "agy",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(proj_dir),
                "invocationNum": 1,
            },
        )
        self.assertEqual(pre_after_read, "")

        # Antigravity PostToolUse on run_command with exit code 0 must NOT fire
        handle_hook(
            "agy",
            {
                "hookEventName": "PostToolUse",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(proj_dir),
                "toolCall": {"name": "run_command", "args": {"CommandLine": "rg locked-bundle-flock"}},
                "result": "Command exited with code 0\n\nCommand output:\nlocked-bundle-flock\n",
            },
        )
        pre_after_ok = handle_hook(
            "agy",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(proj_dir),
                "invocationNum": 2,
            },
        )
        self.assertEqual(pre_after_ok, "")

        # Antigravity PostToolUse on run_command with non-zero exit code MUST fire and queue warning
        handle_hook(
            "agy",
            {
                "hookEventName": "PostToolUse",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(proj_dir),
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python script.py"}},
                "result": "Command exited with code 1\n\nRuntimeError: locked-bundle-flock failed\n",
            },
        )
        pre_after_err = handle_hook(
            "agy",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "c1",
                "rootConversationId": "c1",
                "cwd": str(proj_dir),
                "invocationNum": 3,
            },
        )
        self.assertIn("Always bound file lock waits", pre_after_err)

        # Explicit isError flag on any tool must also fire
        handle_hook(
            "agy",
            {
                "hookEventName": "PostToolUse",
                "conversationId": "c2",
                "rootConversationId": "c2",
                "cwd": str(proj_dir),
                "toolCall": {"name": "read_file", "args": {}},
                "isError": True,
                "result": "failed to read locked-bundle-flock",
            },
        )
        pre_after_explicit = handle_hook(
            "agy",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "c2",
                "rootConversationId": "c2",
                "cwd": str(proj_dir),
                "invocationNum": 1,
            },
        )
        self.assertIn("Always bound file lock waits", pre_after_explicit)

    def test_03_prompt_mention_ignores_code_paths_urls_and_labmemo_cli(self) -> None:
        parent = Path(self.base) / "workspace"
        p_lab = parent / "labmemo"
        p_alpha = parent / "alpha"
        for d in (p_lab, p_alpha):
            d.mkdir(parents=True)
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        self.assertEqual(_run_cli("project", "add", "labmemo", "--dir", str(p_lab))[0], 0)
        self.assertEqual(_run_cli("project", "add", "alpha", "--dir", str(p_alpha))[0], 0)

        # None of these should trigger the `labmemo` project context
        non_mentions = [
            "Run `labmemo check --project alpha` and report status.",
            "Check labmemo status and labmemo search results.",
            "Open https://github.com/example/labmemo/issues/1 please.",
            "Read /work/user/labmemo/repo/README.md and C:\\work\\labmemo\\src\\cli.py.",
            "```bash\nlabmemo record log alpha Done 'test'\n```",
        ]
        for i, text in enumerate(non_mentions):
            out = handle_hook("prompt", {"cwd": str(parent), "session_id": f"nm-{i}", "prompt": text})
            self.assertNotIn("project: labmemo", out, f"False positive on: {text}")

        # Genuine mention (plain text or standalone backticked project name) MUST trigger
        out_real = handle_hook("prompt", {"cwd": str(parent), "session_id": "real-1", "prompt": "Let us review labmemo architecture."})
        self.assertIn("project: labmemo", out_real)
        out_code_name = handle_hook("prompt", {"cwd": str(parent), "session_id": "real-2", "prompt": "Check `alpha` status next."})
        self.assertIn("project: alpha", out_code_name)

    def test_04_bold_markdown_bullets_preserved_in_overview_and_one_liner(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        broot = default_bundle_dir()
        init_project(broot, "boldproj", language="en")
        pidx = broot / "projects" / "boldproj" / "index.md"
        pidx.write_text(
            "# boldproj\n\n"
            "## Purpose and Conclusion\n\n"
            "- **Primary goal**: Measure catalyst turnover cleanly.\n\n"
            "## Current State\n\n"
            "- **Stage 2 ready**: Completed baseline at [Report](https://example.org/very/long/path/to/report/details/page.html).\n\n"
            "## Open Work\n\n"
            "* **Next step**: Inspect https://example.org/runs/20261230/long_artifact_identifier_string/output.html carefully.\n",
            encoding="utf-8",
        )
        one = extract_project_one_liner(pidx)
        self.assertEqual(one, "**Primary goal**: Measure catalyst turnover cleanly.")

        ov = "\n".join(_parse_project_overview(pidx, bundle_root=broot))
        self.assertIn("## Purpose and Conclusion", ov)
        self.assertIn("**Primary goal**: Measure catalyst turnover cleanly.", ov)
        self.assertIn("## Current State", ov)
        self.assertIn("[Report](https://example.org/very/long/path/to/report/details/page.html)", ov)
        self.assertIn("## Open Work", ov)
        self.assertIn("https://example.org/runs/20261230/long_artifact_identifier_string/output.html", ov)
        self.assertNotIn("## Contents", ov)

    def test_05_broken_pipe_exits_quietly_with_zero(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        with contextlib.redirect_stdout(io.StringIO()), mock.patch("builtins.print", side_effect=BrokenPipeError):
            rc = cli_main(["map"])
            self.assertEqual(rc, 0)
            rc_fast = _fast_main(["map"])
            self.assertEqual(rc_fast, 0)

        # Subprocess real pipe test: close reader immediately on POSIX/Windows
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT / "src"))
        proc = subprocess.Popen(
            [sys.executable, "-m", "labmemo", "check"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        assert proc.stdout is not None and proc.stderr is not None
        proc.stdout.close()
        stderr_bytes = proc.stderr.read()
        proc.stderr.close()
        rc_sub = proc.wait(timeout=15)
        self.assertEqual(rc_sub, 0, stderr_bytes.decode("utf-8", "replace"))
        self.assertNotIn(b"BrokenPipeError", stderr_bytes)

    def test_06_check_project_filter_and_quiet_warnings(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        self.assertEqual(_run_cli("project", "add", "alpha")[0], 0)
        self.assertEqual(_run_cli("project", "add", "beta")[0], 0)
        broot = default_bundle_dir()

        # Put a warning in beta (broken link) and a clean decision + warning in alpha
        (broot / "projects" / "beta" / "notes").mkdir(parents=True, exist_ok=True)
        (broot / "projects" / "beta" / "notes" / "broken.md").write_text(
            "---\ntype: Note\ntitle: Beta broken\ndescription: Beta broken\nstatus: stable\n---\nSee [missing](missing.md).\n",
            encoding="utf-8",
        )
        (broot / "projects" / "alpha" / "notes").mkdir(parents=True, exist_ok=True)
        (broot / "projects" / "alpha" / "notes" / "warn_a.md").write_text(
            "---\ntype: Note\ntitle: Alpha warn\ndescription: Alpha warn\nstatus: stable\n---\nSee [missing](gone.md).\n",
            encoding="utf-8",
        )
        # Put a broken premise in beta only
        self.assertEqual(_run_cli("record", "decide", "beta", "B1", "--topic", "t", "--slug", "b1")[0], 0)
        self.assertEqual(
            _run_cli("record", "decide", "beta", "B2", "--topic", "t", "--slug", "b2", "--depends", "projects/beta/decisions/t/b1.md")[0],
            0,
        )
        self.assertEqual(
            _run_cli("record", "decide", "beta", "B1new", "--topic", "t", "--slug", "b1new", "--supersedes", "projects/beta/decisions/t/b1.md")[0],
            0,
        )

        # check -p alpha must show alpha only (no beta warnings, no beta broken premise)
        rc_a, out_a, _ = _run_cli("check", "-p", "alpha")
        self.assertEqual(rc_a, 0)
        self.assertIn("[personal/alpha]", out_a)
        self.assertIn("WARN:", out_a)
        self.assertIn("projects/alpha/notes/warn_a.md", out_a)
        self.assertNotIn("projects/beta/", out_a)
        self.assertNotIn("PREMISE:", out_a)

        # --quiet-warnings suppresses WARN lines while preserving summary counts and JSON warnings
        rc_q, out_q, _ = _run_cli("check", "-p", "alpha", "--quiet-warnings")
        self.assertEqual(rc_q, 0)
        self.assertIn("warnings=1", out_q)
        self.assertNotIn("WARN:", out_q)

        rc_qj, out_qj, _ = _run_cli("check", "-p", "alpha", "-q", "--json")
        self.assertEqual(rc_qj, 0)
        payload = json.loads(out_qj)
        self.assertEqual(payload["bundles"][0]["project"], "alpha")
        self.assertEqual(len(payload["bundles"][0]["validation"]["warnings"]), 1)
        self.assertEqual(payload["broken_premises"], [])

    def test_07_compaction_caps_prompt_log_while_restoring_all_surfaced_projects_in_full(self) -> None:
        parent = Path(self.base) / "multi_ws"
        parent.mkdir()
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        proj_names = ("proj_one", "proj_two", "proj_three", "proj_four")
        for pname in proj_names:
            self.assertEqual(_run_cli("project", "add", pname, "--purpose", f"Purpose for {pname}")[0], 0)
            self.assertEqual(_run_cli("record", "rule", pname, f"Invariant rule for {pname}", "--verified")[0], 0)

        sid = "cmp-4"
        handle_hook("start", {"cwd": str(parent), "session_id": sid, "source": "startup"})
        # Mention all 4 projects in a single turn or across turns, with long prompt text
        for i, pname in enumerate(proj_names):
            long_prompt = f"Work on {pname} now. " + ("detail_token_" + str(i) + " ") * 40
            hit = handle_hook("prompt", {"cwd": str(parent), "session_id": sid, "prompt": long_prompt})
            self.assertIn(f"project: {pname}", hit)

        out = handle_hook("start", {"cwd": str(parent), "session_id": sid, "source": "compact"})
        # All 4 surfaced projects restored in full on compaction from parent dir
        for pname in proj_names:
            self.assertIn(f"project: {pname}", out)
            self.assertIn(f"Invariant rule for {pname}", out)
        # Prompt section stays within MAX_COMPACT_PROMPTS_CHARS and caps each prompt line
        self.assertIn("## user prompts before compaction", out)
        prompt_sec = out.split("## user prompts before compaction\n", 1)[1]
        self.assertLessEqual(len(prompt_sec), MAX_COMPACT_PROMPTS_CHARS + 32)
        prompt_lines = [ln for ln in prompt_sec.splitlines() if ln.strip()]
        self.assertGreaterEqual(len(prompt_lines), 3)
        for ln in prompt_lines:
            # Timestamp prefix "[MM/DD HH:MM] " is <= 15 chars
            self.assertLessEqual(len(ln), MAX_COMPACT_SINGLE_PROMPT_CHARS + 20)

    def test_08_exact_doi_search_prioritizes_doi_edge_without_fts_noise(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        broot = default_bundle_dir()
        add_shelf_item(
            broot,
            topic="kinetics",
            title="Best & Hummer 2005",
            summary="Transition path probability study.",
            doi="10.1073/pnas.0408098102",
        )
        # Create noisy records containing overlapping digits / tokens like 10, 1073, pnas
        add_shelf_item(
            broot,
            topic="kinetics",
            title="Unrelated PNAS 10 1073 note",
            summary="Mentions PNAS volume 10 and sample 1073 but different DOI 10.1073/pnas.9999999999.",
            doi="10.1073/pnas.9999999999",
        )
        write_concept(
            broot,
            concept_type="Note",
            title="PNAS 1073 bench log",
            body="Sample 10 of 1073 from PNAS benchmark.",
            slug="pnas-noise",
        )

        with MemoIndex(load_config()) as idx:
            idx.sync()
            for q in ("10.1073/pnas.0408098102", "doi:10.1073/pnas.0408098102", "https://doi.org/10.1073/PNAS.0408098102"):
                hits = idx.search(q)
                self.assertEqual(len(hits), 1, f"Expected exact DOI match only for {q!r}, got {hits}")
                self.assertEqual(hits[0]["title"], "Best & Hummer 2005")
                self.assertEqual(hits[0]["match_source"], "doi")

                shelf_hits = idx.search(q, shelf_only=True)
                self.assertEqual(len(shelf_hits), 1)
                self.assertEqual(shelf_hits[0]["title"], "Best & Hummer 2005")

    def test_09_cross_platform_locks_pid_alive_and_windows_paths(self) -> None:
        # Cross-platform acquire_flock / release_flock
        lock_file = Path(self.base) / "flock.test"
        with open(lock_file, "a+b") as fh1:
            self.assertTrue(acquire_flock(fh1.fileno(), timeout=1.0))
            try:
                with open(lock_file, "a+b") as fh2:
                    self.assertFalse(acquire_flock(fh2.fileno(), timeout=0.05))
            finally:
                release_flock(fh1.fileno())
        with open(lock_file, "a+b") as fh3:
            self.assertTrue(acquire_flock(fh3.fileno(), timeout=1.0))
            release_flock(fh3.fileno())

        # Cross-platform _pid_alive
        self.assertTrue(_pid_alive(os.getpid()))
        self.assertFalse(_pid_alive(0))
        self.assertFalse(_pid_alive(-1))
        self.assertFalse(_pid_alive(999_999_99))

        # Windows drive-letter path must NOT be misclassified as a URI scheme
        broot = init_bundle(Path(self.base) / "winb")
        init_project(broot, "winp")
        dec = write_concept(
            broot,
            concept_type="Decision",
            title="Win path check",
            body="Body",
            project="winp",
            topic="paths",
            slug="win-dec",
        )
        _, kind_uri = resolve_okf_path(broot, dec, "https://example.org/doc")
        self.assertEqual(kind_uri, "uri")
        _, kind_drive = resolve_okf_path(broot, dec, "C:\\outside\\file.md")
        self.assertNotEqual(kind_drive, "uri")

        # Backslash relative path resolves cleanly via resolve_target_concept
        found = resolve_target_concept(broot, "projects\\winp\\decisions\\paths\\win-dec.md")
        self.assertEqual(found.resolve(), dec.resolve())

        # _locate_skill_file checks nt_user scheme as well
        fake_nt = Path(self.base) / "nt_user_base"
        fake_skill = fake_nt / "share" / "labmemo" / "skill" / "labmemo" / "SKILL.md"
        fake_skill.parent.mkdir(parents=True)
        fake_skill.write_text("# skill\n", encoding="utf-8")

        def _fake_get_path(name: str, scheme: str = "") -> str:
            if name == "data" and scheme == "nt_user":
                return str(fake_nt)
            return str(Path(self.base) / "missing_dir")

        with (
            mock.patch("labmemo.cli.sysconfig.get_path", side_effect=_fake_get_path),
            mock.patch("labmemo.cli.site.getuserbase", return_value=str(Path(self.base) / "missing_ub")),
        ):
            self.assertIsNotNone(_locate_skill_file())

        # default_cache_dir falls back cleanly when os.getuid is absent (Windows)
        with mock.patch.dict(os.environ, {"LABMEMO_CACHE_DIR": "", "LABMEMO_USER": "alice_win"}, clear=False):
            os.environ.pop("LABMEMO_CACHE_DIR", None)
            orig_getuid = getattr(os, "getuid", None)
            if orig_getuid is not None:
                delattr(os, "getuid")
                try:
                    cdir = default_cache_dir()
                    self.assertIn("labmemo-okf-alice_win", str(cdir))
                finally:
                    os.getuid = orig_getuid  # type: ignore[attr-defined]
            else:
                cdir = default_cache_dir()
                self.assertIn("labmemo-okf-alice_win", str(cdir))

    def test_10_discover_bundle_stops_at_home_and_respects_labmemo_home(self) -> None:
        # 1. With ~/.labmemo present and no config.json yet, running inside ~/work/study
        # must load ~/.labmemo as 'personal' (not auto-discovered under the directory name 'home').
        home_bundle = init_bundle(Path(self.home) / ".labmemo", language="en")
        study_dir = Path(self.home) / "work" / "study"
        study_dir.mkdir(parents=True)
        cfg_default = load_config(cwd=study_dir)
        self.assertEqual(len(cfg_default.bundles), 1)
        self.assertEqual(cfg_default.bundles[0].name, "personal")
        self.assertEqual(cfg_default.bundles[0].path, home_bundle.resolve())

        # 2. When LABMEMO_HOME points elsewhere (with no config.json), cwd inside ~/work/study
        # must NOT auto-discover ~/.labmemo ahead of or alongside LABMEMO_HOME.
        override_bundle = init_bundle(Path(self.base) / "override_bundle", language="en")
        with mock.patch.dict(os.environ, {"LABMEMO_HOME": str(override_bundle)}, clear=False):
            cfg_override = load_config(cwd=study_dir)
            self.assertEqual([b.path for b in cfg_override.bundles], [override_bundle.resolve()])

        # 3. A genuine project-local ~/work/study/.labmemo IS still discovered below $HOME.
        local_dot = init_bundle(study_dir / ".labmemo", language="en")
        sub_dir = study_dir / "src"
        sub_dir.mkdir()
        cfg_local = load_config(cwd=sub_dir)
        self.assertEqual(cfg_local.bundles[0].path, local_dot.resolve())
        self.assertEqual(cfg_local.bundles[0].name, "study")

    def test_11_compaction_hook_keeps_guidance_lines_and_backticks_intact(self) -> None:
        parent = Path(self.base) / "tight_ws"
        parent.mkdir()
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        for pname in ("alpha_study", "beta_study", "gamma_study"):
            self.assertEqual(
                _run_cli("project", "add", pname, "--purpose", f"Long purpose description for {pname} " * 5)[0],
                0,
            )
            for r_i in range(6):
                self.assertEqual(
                    _run_cli("record", "rule", pname, f"Constraint {r_i} for {pname}: keep raw inputs immutable and checked", "--verified")[0],
                    0,
                )
            for t_i in range(5):
                self.assertEqual(
                    _run_cli("record", "decide", pname, f"Decision {t_i}", "--topic", f"topic-name-{t_i}", "--slug", f"d-{t_i}")[0],
                    0,
                )
            self.assertEqual(
                _run_cli("record", "reject", pname, "Rejected approach", "Too slow", "--slug", "rej-1")[0],
                0,
            )

        sid = "tight-cmp"
        handle_hook("start", {"cwd": str(parent), "session_id": sid, "source": "startup"})
        for pname in ("alpha_study", "beta_study", "gamma_study"):
            handle_hook("prompt", {"cwd": str(parent), "session_id": sid, "prompt": f"Inspect {pname} details. " + ("word " * 50)})

        out = handle_hook("start", {"cwd": str(parent), "session_id": sid, "source": "compact"})
        bundle_part = out.split("## user prompts before compaction\n", 1)[0]
        for pname in ("alpha_study", "beta_study", "gamma_study"):
            for r_i in range(6):
                self.assertIn(f"Constraint {r_i} for {pname}: keep raw inputs immutable and checked", bundle_part)
            for t_i in range(5):
                self.assertIn(f"topic-name-{t_i}(1)", bundle_part)
        for ln in bundle_part.splitlines():
            self.assertFalse(ln.endswith("…"), f"Bundle record line was truncated: {ln!r}")
            self.assertEqual(ln.count("`") % 2, 0, f"Unclosed backtick in hook line: {ln!r}")

    def test_12_hook_untruncated_bundle_records_and_shared_bundle_assigned_scoping(self) -> None:
        parent = Path(self.base) / "team_workspace"
        my_team_dir = parent / "assigned_study"
        my_pers_dir = parent / "personal_study"
        for d in (parent, my_team_dir, my_pers_dir):
            d.mkdir(parents=True, exist_ok=True)

        # 1. Personal bundle with a bound project + a directly created personal project (no config.json binding)
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        pers_root = default_bundle_dir()
        long_pers_purpose = (
            "Develop a cross-project reaction free-energy workflow with umbrella sampling and committor checks across 18 enzyme systems."
        )
        self.assertEqual(
            _run_cli("project", "add", "personal_study", "--dir", str(my_pers_dir), "--purpose", long_pers_purpose)[0],
            0,
        )
        init_project(pers_root, "personal_obs", purpose="Obsidian-created personal project.", language="en")

        # Write rich multi-section hand-written index.md, 8 decision topics, 6 notes, 5 incidents, 5 open conflicts
        pidx = pers_root / "projects" / "personal_study" / "index.md"
        pidx.write_text(
            "# personal_study\n\n"
            f"## Purpose and Conclusion\n\n- {long_pers_purpose}\n\n"
            "## Current State\n\n"
            + "".join(f"- Stage {i} verified with full metrics and https://example.org/long/path/stage-{i}/report.html\n" for i in range(1, 6))
            + "\n## Open Work\n\n### Priority Queue\n\n"
            + "".join(f"- Open task {i}: complete validation batch {i}\n" for i in range(1, 6))
            + "\n```bash\n# shell comment inside code fence must stay intact\npython run.py --stage all\n```\n"
            + "\n## Sources and Links\n\n- Primary repo: `/work/personal_study/repo`\n\n"
            "## Contents\n\n* [Constraints](rules/constraints.md) - 0 items\n",
            encoding="utf-8",
        )
        for i in range(8):
            write_concept(
                pers_root,
                concept_type="Decision",
                title=f"Dec {i}",
                body="Decision body",
                project="personal_study",
                topic=f"dec-topic-{i:02d}",
                slug=f"dec-{i}",
            )
        for i in range(6):
            write_concept(
                pers_root,
                concept_type="Note",
                title=f"Protocol note {i}",
                body="Note body",
                project="personal_study",
                slug=f"pnote-{i}",
            )
        for i in range(5):
            write_concept(
                pers_root,
                concept_type="Conflict",
                title=f"Conflict item {i} with a descriptive seventy-plus-character conflict heading text",
                body="Conflict body",
                project="personal_study",
                status="draft",
                slug=f"conf-{i}",
            )
            write_concept(
                pers_root,
                concept_type="Incident",
                title=f"Incident {i}",
                body="Incident body",
                project="personal_study",
                on_paths=["critical.yaml"],
                rule=f"Critical prevention rule {i} with full guidance text " + ("R" * 90),
                error_substr="CRITICAL_SHARED_ERR_TOKEN",
                verified_by="alice",
                slug=f"inc-{i}",
            )

        # Verify project-dir start, pretool (all 5 rules), and posttool (all 5 rules) emit everything untruncated
        p_start = handle_hook("start", {"cwd": str(my_pers_dir), "session_id": "unlim-p", "source": "startup"})
        self.assertIn("Stage 5 verified with full metrics and https://example.org/long/path/stage-5/report.html", p_start)
        self.assertIn("### Priority Queue", p_start)
        self.assertIn("Open task 5: complete validation batch 5", p_start)
        self.assertIn("# shell comment inside code fence must stay intact", p_start)
        self.assertIn("## Sources and Links", p_start)
        self.assertNotIn("## Contents", p_start)
        for i in range(8):
            self.assertIn(f"dec-topic-{i:02d}(1)", p_start)
        for i in range(6):
            self.assertIn(f"Protocol note {i}", p_start)
        for i in range(5):
            self.assertIn(f"Conflict item {i} with a descriptive seventy-plus-character conflict heading text", p_start)

        pre_all = handle_hook(
            "pretool",
            {
                "cwd": str(my_pers_dir),
                "session_id": "unlim-p",
                "tool_name": "Edit",
                "tool_input": {"file_path": str(my_pers_dir / "critical.yaml")},
            },
        )
        post_all = handle_hook(
            "posttool",
            {"cwd": str(my_pers_dir), "session_id": "unlim-p", "error": "RuntimeError: CRITICAL_SHARED_ERR_TOKEN"},
        )
        for i in range(5):
            self.assertIn(f"Critical prevention rule {i} with full guidance text " + ("R" * 90), pre_all)
            self.assertIn(f"Critical prevention rule {i} with full guidance text " + ("R" * 90), post_all)

        # 2. Shared team bundle: bind `assigned_study` locally; leave `teammate_alice` and `teammate_bob` unbound
        shared_root = init_bundle(Path(self.base) / "chem_lab_shared", title="Chem Lab Shared", language="en")
        init_project(
            shared_root,
            "assigned_study",
            purpose="Assigned shared catalyst mechanism study with full one-sentence description preserved without ninety-character cutting.",
            language="en",
        )
        init_project(shared_root, "teammate_alice", purpose="Alice's independent project.", language="en")
        init_project(shared_root, "teammate_bob", purpose="Bob's independent project.", language="en")
        append_rule(shared_root, "Lab-wide shared safety constraint", verified_by="alice", language="en")
        write_concept(
            shared_root,
            concept_type="Conflict",
            title="Alice internal conflict",
            body="Alice conflict",
            project="teammate_alice",
            status="draft",
            slug="alice-cf",
        )
        write_concept(
            shared_root,
            concept_type="Conflict",
            title="Assigned project conflict",
            body="Assigned conflict",
            project="assigned_study",
            status="draft",
            slug="assigned-cf",
        )

        self.assertEqual(_run_cli("bundle", "add", str(shared_root), "--name", "chem-lab", "--readonly")[0], 0)
        self.assertEqual(
            _run_cli(
                "project",
                "add",
                "assigned_study",
                "--bundle",
                "chem-lab",
                "--dir",
                str(my_team_dir),
                "--alias",
                "AssignedCat",
            )[0],
            0,
        )

        # Parent-dir start MUST list personal_study, personal_obs, and assigned_study (full 1-sentence purpose),
        # plus shared rules and assigned/personal conflicts, while EXCLUDING teammate_alice and teammate_bob
        shared_start = handle_hook("start", {"cwd": str(parent), "session_id": "team-s1", "source": "startup"})
        self.assertIn("Lab-wide shared safety constraint", shared_start)
        self.assertIn(f"- personal_study: {long_pers_purpose}", shared_start)
        self.assertIn("- personal_obs: Obsidian-created personal project.", shared_start)
        self.assertIn(
            "- assigned_study (AssignedCat): Assigned shared catalyst mechanism study with full one-sentence description preserved without ninety-character cutting.",
            shared_start,
        )
        self.assertIn("[assigned_study] Assigned project conflict", shared_start)
        self.assertNotIn("teammate_alice", shared_start)
        self.assertNotIn("teammate_bob", shared_start)
        self.assertNotIn("Alice internal conflict", shared_start)

        # Mentioning unassigned teammate projects in prompts MUST NOT auto-inject them
        unassigned_hit = handle_hook(
            "prompt",
            {"cwd": str(parent), "session_id": "team-s1", "prompt": "Ask about teammate_alice and teammate_bob results"},
        )
        self.assertEqual(unassigned_hit, "")

        # Mentioning 3 target projects in one prompt surfaces ALL 3 in full (no 2-project cap)
        multi_hit = handle_hook(
            "prompt",
            {
                "cwd": str(parent),
                "session_id": "team-s1",
                "prompt": "Compare personal_study, personal_obs, and AssignedCat together",
            },
        )
        self.assertIn("[labmemo] project: personal_study", multi_hit)
        self.assertIn("[labmemo] project: personal_obs", multi_hit)
        self.assertIn("[labmemo] project: assigned_study", multi_hit)

        # Pull CLI commands (`map`, `status`, `search`) still access all shared teammates' projects on demand
        rc_map, out_map, _ = _run_cli("map")
        self.assertEqual(rc_map, 0)
        self.assertIn("teammate_alice", out_map)
        self.assertIn("teammate_bob", out_map)
        rc_st, out_st, _ = _run_cli("status", "teammate_alice")
        self.assertEqual(rc_st, 0)
        self.assertIn("Alice's independent project.", out_st)


if __name__ == "__main__":
    unittest.main()
