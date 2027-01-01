"""Regression tests for labmemo v1.0.4:
1. Per-bullet verification state in rules/constraints.md and shared rules/*.md.
2. README scale wording ("at a scale" / "扱えない量").
3. macOS CI matrix coverage and macOS /var -> /private/var symlinked tempdir path handling.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path

import yaml

from labmemo.cli import main as cli_main
from labmemo.hook import handle_hook
from labmemo.migrate import migrate_project
from labmemo.okf import (
    BULLET_TRUST_KEY,
    BULLET_TRUST_PER_BULLET,
    append_rule,
    dump_frontmatter,
    init_bundle,
    parse_concept_file,
    split_frontmatter,
    validate_bundle,
    verify_concept,
)
from tests.isolation import IsolatedTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli_main(list(args))
    return rc, out.getvalue(), err.getvalue()


class TestV104RuleTrustAndCi(IsolatedTestCase):
    def test_verified_append_preserves_unverified_on_existing_migrated_and_legacy_rules(self) -> None:
        # Case A: Newly migrated project with 10 unverified constraints + 1 verified addition
        leg_src = Path(self.base) / "legacy_ten"
        leg_src.mkdir(parents=True)
        ten_rules = "\n".join(f"S{i} Migrated unverified constraint number {i}." for i in range(1, 11))
        (leg_src / "AGENTS.md").write_text(
            f"# ten\n\n## Purpose\nCheck rule trust.\n\n## 本 project 固有の制約\n{ten_rules}\n",
            encoding="utf-8",
        )
        bundle = Path(self.base) / "bundle_mig"
        work_ten = Path(self.base) / "work_ten"
        work_ten.mkdir()
        rep = migrate_project(leg_src, bundle, project_name="ten", language="en")
        self.assertEqual(rep["validation"]["errors"], [])
        self.assertEqual(_run_cli("bundle", "add", str(bundle), "--name", "mig")[0], 0)
        self.assertEqual(_run_cli("project", "add", "ten", "--dir", str(work_ten), "--bundle", "mig")[0], 0)

        cpath = append_rule(
            bundle,
            "Confirmed dialogue constraint 11",
            project="ten",
            verified_by="agent/labmemo",
            language="en",
        )
        hook_out = handle_hook("start", {"source": "startup", "cwd": str(work_ten), "session_id": "mig-1"})
        for i in range(1, 11):
            self.assertIn(f"- [unverified] Migrated unverified constraint number {i}.", hook_out)
        self.assertIn("- Confirmed dialogue constraint 11 (2026-12-28)", hook_out)
        self.assertNotIn("[unverified] Confirmed dialogue constraint 11", hook_out)

        # File-level trust_tier remains unverified while unverified bullets remain, yet provenance is preserved
        doc = parse_concept_file("mig", bundle, cpath)
        self.assertIsNotNone(doc)
        self.assertEqual(doc.trust_tier, "unverified")
        self.assertEqual(len(doc.verified), 1)
        self.assertEqual(doc.verified[0]["by"], "agent/labmemo")

        # Case B: Pre-v1.0.4 legacy unverified constraints.md (no x-labmemo-bullet-trust, unprefixed bullets)
        work_old = Path(self.base) / "work_old"
        work_old.mkdir()
        self.assertEqual(_run_cli("project", "add", "oldfmt", "--dir", str(work_old), "--bundle", "mig")[0], 0)
        old_cpath = bundle / "projects" / "oldfmt" / "rules" / "constraints.md"
        old_fm = {
            "type": "Rule",
            "title": "oldfmt project constraints",
            "status": "stable",
            "generated": {"by": "agent/labmemo-migrate", "at": "2026-12-27T00:00:00Z"},
        }
        old_body = "\n".join(f"- Legacy unprefixed constraint {i}" for i in range(1, 11))
        old_cpath.write_text(dump_frontmatter(old_fm, old_body), encoding="utf-8")

        # Before editing: status and hook both label all 10 legacy bullets [unverified]
        rc_s0, st_before, _ = _run_cli("status", "mig/oldfmt")
        self.assertEqual(rc_s0, 0)
        self.assertIn("- [unverified] Legacy unprefixed constraint 1", st_before)

        # Appending 1 verified rule must NOT strip [unverified] from the existing 10 legacy bullets
        append_rule(
            bundle,
            "Verified addition on legacy file",
            project="oldfmt",
            verified_by="alice",
            language="en",
        )
        hook_old = handle_hook("start", {"source": "startup", "cwd": str(work_old), "session_id": "old-1"})
        for i in range(1, 11):
            self.assertIn(f"- [unverified] Legacy unprefixed constraint {i}", hook_old)
        self.assertIn("- Verified addition on legacy file (2026-12-28)", hook_old)
        self.assertNotIn("[unverified] Verified addition on legacy file", hook_old)

        rc_s1, st_after, _ = _run_cli("status", "mig/oldfmt")
        self.assertEqual(rc_s1, 0)
        self.assertIn("- [unverified] Legacy unprefixed constraint 10", st_after)
        self.assertNotIn("[unverified] Verified addition on legacy file", st_after)
        self.assertEqual(validate_bundle(bundle)["errors"], [])

    def test_unverified_append_preserves_verified_on_existing_bullets_and_shared_rules(self) -> None:
        bundle = init_bundle(Path(self.base) / "bundle_ver", language="en")
        work_p = Path(self.base) / "work_ver"
        work_p.mkdir()
        self.assertEqual(_run_cli("bundle", "add", str(bundle), "--name", "ver")[0], 0)
        self.assertEqual(_run_cli("project", "add", "alpha", "--dir", str(work_p), "--bundle", "ver")[0], 0)

        # Pre-v1.0.4 legacy verified constraints.md (10 verified rules, no x-labmemo-bullet-trust)
        cpath = bundle / "projects" / "alpha" / "rules" / "constraints.md"
        ver_fm = {
            "type": "Rule",
            "title": "alpha project constraints",
            "status": "stable",
            "generated": {"by": "agent/labmemo", "at": "2026-12-27T00:00:00Z"},
            "verified": [{"by": "human:alice", "at": "2026-12-27T00:00:00Z"}],
        }
        ver_body = "\n".join(f"- Confirmed rule {i}" for i in range(1, 11))
        cpath.write_text(dump_frontmatter(ver_fm, ver_body), encoding="utf-8")

        # Shared rules: 1 verified + 1 unverified in the same shared rules/core.md
        append_rule(bundle, "Shared confirmed safety rule", topic="core", verified_by="alice", language="en")
        append_rule(bundle, "Shared provisional draft rule", topic="core", verified_by="", language="en")

        # Append 1 unverified rule to alpha's 10 verified rules
        append_rule(bundle, "Provisional rule 11", project="alpha", verified_by="", language="en")

        hook_out = handle_hook("start", {"source": "startup", "cwd": str(work_p), "session_id": "ver-1"})
        for i in range(1, 11):
            self.assertIn(f"- Confirmed rule {i}", hook_out)
            self.assertNotIn(f"[unverified] Confirmed rule {i}", hook_out)
        self.assertIn("- [unverified] Provisional rule 11 (2026-12-28)", hook_out)
        self.assertIn("- Shared confirmed safety rule (2026-12-28)", hook_out)
        self.assertNotIn("[unverified] Shared confirmed safety rule", hook_out)
        self.assertIn("- [unverified] Shared provisional draft rule (2026-12-28)", hook_out)

    def test_duplicate_upgrade_no_downgrade_and_verify_concept_clears_all_bullets(self) -> None:
        bundle = init_bundle(Path(self.base) / "bundle_up", language="en")
        work_p = Path(self.base) / "work_up"
        work_p.mkdir()
        self.assertEqual(_run_cli("bundle", "add", str(bundle), "--name", "up")[0], 0)
        self.assertEqual(_run_cli("project", "add", "beta", "--dir", str(work_p), "--bundle", "up")[0], 0)

        cpath = append_rule(bundle, "Keep raw NMR FIDs immutable", project="beta", verified_by="alice", language="en")
        # Duplicate unverified call on an already-verified rule must NOT downgrade it
        append_rule(bundle, "Keep raw NMR FIDs immutable", project="beta", verified_by="", language="en")
        doc1 = parse_concept_file("up", bundle, cpath)
        self.assertIsNotNone(doc1)
        self.assertEqual(doc1.trust_tier, "verified")

        # Add an unverified draft rule, then confirm that same rule via --verified duplicate call
        append_rule(bundle, "Store processed spectra in derived/", project="beta", verified_by="", language="en")
        doc2 = parse_concept_file("up", bundle, cpath)
        self.assertEqual(doc2.trust_tier, "unverified")
        append_rule(bundle, "Store processed spectra in derived/", project="beta", verified_by="alice", language="en")
        doc3 = parse_concept_file("up", bundle, cpath)
        self.assertEqual(doc3.trust_tier, "verified")
        fm3, body3, _ = split_frontmatter(cpath.read_text(encoding="utf-8"))
        self.assertEqual(fm3.get(BULLET_TRUST_KEY), BULLET_TRUST_PER_BULLET)
        self.assertNotIn("[unverified]", body3)
        self.assertEqual(body3.count("Store processed spectra in derived/"), 1)

        # Add two more unverified rules and verify the whole file via verify_concept (even under frozen timestamp)
        append_rule(bundle, "Draft constraint A", project="beta", verified_by="", language="en")
        append_rule(bundle, "Draft constraint B", project="beta", verified_by="", language="en")
        verify_concept(bundle, str(cpath), verified_by="agent/labmemo", quote="Confirmed constraints A and B")
        doc4 = parse_concept_file("up", bundle, cpath)
        self.assertEqual(doc4.trust_tier, "verified")
        hook_out = handle_hook("start", {"source": "startup", "cwd": str(work_p), "session_id": "up-1"})
        self.assertNotIn("[unverified]", hook_out)
        self.assertIn("- Draft constraint A (2026-12-28)", hook_out)
        self.assertIn("- Draft constraint B (2026-12-28)", hook_out)

    def test_ci_includes_macos_and_readme_uses_scale_wording(self) -> None:
        ci = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        tests_os = ci["jobs"]["tests"]["strategy"]["matrix"]["os"]
        wheel_os = ci["jobs"]["wheel"]["strategy"]["matrix"]["os"]
        for expected_os in ("ubuntu-latest", "windows-latest", "macos-latest"):
            self.assertIn(expected_os, tests_os)
            self.assertIn(expected_os, wheel_os)

        readme_en = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        readme_ja = (REPO_ROOT / "README.ja.md").read_text(encoding="utf-8")
        self.assertIn("at a scale that default memory features", readme_en)
        self.assertNotIn("quality and scale", readme_en)
        self.assertIn("では扱えない量の一貫した記憶", readme_ja)
        self.assertNotIn("では扱えない質と量", readme_ja)

    def test_symlinked_tempdir_like_macos_private_var_roundtrips_config(self) -> None:
        real_root = Path(self.base) / "private_var_folders"
        real_root.mkdir(parents=True)
        link_root = Path(self.base) / "var_folders"
        try:
            os.symlink(real_root, link_root, target_is_directory=True)
        except (NotImplementedError, OSError):
            self.skipTest("Symlinks unavailable in current environment")
        resolved_base = Path(os.path.realpath(link_root))
        cfg_file = resolved_base / "config.json"
        with contextlib.ExitStack() as stack:
            from unittest import mock

            stack.enter_context(mock.patch.dict(os.environ, {"LABMEMO_CONFIG": str(cfg_file)}))
            bdir = resolved_base / "mem"
            wdir = link_root / "proj_via_symlink"
            wdir.mkdir()
            self.assertEqual(_run_cli("init", str(bdir), "--language", "en")[0], 0)
            cfg_json = json.loads(cfg_file.read_text(encoding="utf-8"))
            cfg_json["cache_dir"] = str(resolved_base / "custom_cache")
            cfg_file.write_text(json.dumps(cfg_json), encoding="utf-8")
            self.assertEqual(_run_cli("project", "add", "symproj", "--dir", str(wdir))[0], 0)
            saved = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["cache_dir"], str(resolved_base / "custom_cache"))
            self.assertEqual(saved["projects"][0]["root"], str(wdir.resolve()))
