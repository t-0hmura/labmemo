"""Regression tests for labmemo v1.0.7:
1. Shared-machine private directory safety (`ensure_private_dir`): rejects symlinks, foreign UID ownership, and group/world permissions.
2. Removal of CLI `--by` actor flag and prevention of `human:<name>` fabrication from bare identifiers.
3. Mandatory auditable basis check on `labmemo verify` and `labmemo shelf verify` (requiring existing basis or `--quote` / `--evidence` / `--doi`).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import unittest
from pathlib import Path
from unittest import mock

from labmemo.cli import main as cli_main
from labmemo.config import ConfigError, default_bundle_dir, ensure_private_dir
from labmemo.okf import parse_concept_file, validate_bundle, verify_concept
from tests.isolation import IsolatedTestCase


def _run_cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli_main(list(args))
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 2
    return rc, out.getvalue(), err.getvalue()


class TestV107SecurityAndVerify(IsolatedTestCase):
    def test_01_ensure_private_dir_rejects_symlink_and_foreign_owner_and_enforces_0700(self) -> None:
        real_dir = Path(self.base) / "real_target"
        real_dir.mkdir(parents=True)
        link_dir = Path(self.base) / "symlink_cache"
        try:
            link_dir.symlink_to(real_dir, target_is_directory=True)
            can_symlink = True
        except OSError:
            can_symlink = False

        if can_symlink:
            with self.assertRaises(ConfigError):
                ensure_private_dir(link_dir)

        priv = Path(self.base) / "owned_cache"
        out = ensure_private_dir(priv)
        self.assertEqual(out, priv.resolve() if not priv.is_symlink() else priv)
        if os.name != "nt":
            st = os.lstat(priv)
            self.assertEqual(stat.S_IMODE(st.st_mode), 0o700)

            # Broaden permissions and confirm ensure_private_dir tightens back to 0700
            os.chmod(priv, 0o755)
            ensure_private_dir(priv)
            self.assertEqual(stat.S_IMODE(os.lstat(priv).st_mode), 0o700)

            # Simulate another user owning the /tmp directory on a shared lab server
            my_uid = os.getuid()
            with mock.patch("os.getuid", return_value=my_uid + 1):
                with self.assertRaises(ConfigError) as ctx:
                    ensure_private_dir(priv)
                self.assertIn("owned by uid", str(ctx.exception))

    def test_02_cli_rejects_by_flag_and_bare_actor_never_fabricates_human_prefix(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        self.assertEqual(_run_cli("project", "add", "alpha")[0], 0)
        broot = default_bundle_dir()

        rc_d, out_d, _ = _run_cli(
            "record",
            "decide",
            "alpha",
            "Use water at 298 K",
            "--quote",
            "Use water at 298 K",
            "--slug",
            "water",
            "--json",
        )
        self.assertEqual(rc_d, 0)
        d_path = Path(json.loads(out_d)["path"])

        for bad_actor in ("user", "alice", "human:alice"):
            rc_bad, _, _ = _run_cli("verify", str(d_path), "--by", bad_actor)
            self.assertNotEqual(rc_bad, 0)

        # Python API bare string defaults to agent/<name>, never human:<name>
        verify_concept(broot, str(d_path), verified_by="subworker")
        doc = parse_concept_file("personal", broot, d_path)
        assert doc is not None
        self.assertEqual(doc.trust_tier, "verified")
        self.assertEqual(doc.verified[0]["by"], "agent/subworker")

    def test_03_verify_and_shelf_verify_require_existing_or_supplied_basis(self) -> None:
        self.assertEqual(_run_cli("init", "--language", "en")[0], 0)
        self.assertEqual(_run_cli("project", "add", "alpha")[0], 0)
        broot = default_bundle_dir()

        # 1. Unverified Decision without quote or evidence cannot be verified bare
        rc_d, out_d, _ = _run_cli("record", "decide", "alpha", "Use 2 fs timestep", "--slug", "dt-2fs", "--json")
        self.assertEqual(rc_d, 0)
        d_path = Path(json.loads(out_d)["path"])

        rc_v_bad, _, err_v_bad = _run_cli("verify", str(d_path))
        self.assertNotEqual(rc_v_bad, 0)
        self.assertIn("--quote", err_v_bad)
        self.assertEqual(parse_concept_file("personal", broot, d_path).trust_tier, "unverified")

        # Supplying --evidence records the basis into the Markdown file and marks verified
        rc_v_ok, _, _ = _run_cli("verify", str(d_path), "--evidence", "runs/dt_test/drift.csv (< 0.01 kcal/mol/ns)")
        self.assertEqual(rc_v_ok, 0)
        doc_d = parse_concept_file("personal", broot, d_path)
        self.assertEqual(doc_d.trust_tier, "verified")
        self.assertIn("runs/dt_test/drift.csv", doc_d.body)

        # 2. Unverified Rule without inline quote cannot be verified without --quote
        self.assertEqual(_run_cli("record", "rule", "alpha", "Keep raw trajectories immutable")[0], 0)
        r_path = broot / "projects" / "alpha" / "rules" / "constraints.md"
        rc_rv_bad, _, err_rv_bad = _run_cli("verify", str(r_path))
        self.assertNotEqual(rc_rv_bad, 0)
        self.assertIn("--quote", err_rv_bad)

        rc_rv_ok, _, _ = _run_cli("verify", str(r_path), "--quote", "Never modify raw trajectories")
        self.assertEqual(rc_rv_ok, 0)
        doc_r = parse_concept_file("personal", broot, r_path)
        self.assertEqual(doc_r.trust_tier, "verified")
        self.assertEqual(doc_r.quote, "Never modify raw trajectories")

        # 3. Unverified Note without details or quote cannot be verified bare
        rc_n, out_n, _ = _run_cli("record", "note", "alpha", "Trial summary", "Short summary only", "--slug", "t1", "--json")
        self.assertEqual(rc_n, 0)
        n_path = Path(json.loads(out_n)["path"])
        self.assertNotEqual(_run_cli("verify", str(n_path))[0], 0)
        self.assertEqual(_run_cli("verify", str(n_path), "--evidence", "runs/t1/metrics.json (R2=0.94)")[0], 0)
        self.assertEqual(parse_concept_file("personal", broot, n_path).trust_tier, "verified")

        # 4. Metadata-only Bookshelf entry without file or DOI cannot be shelf-verified without --doi
        rc_s, out_s, _ = _run_cli(
            "shelf", "add", "--topic", "kinetics", "--title", "Unanchored ref", "--summary", "Draft ref", "--slug", "unref", "--json"
        )
        self.assertEqual(rc_s, 0)
        s_path = Path(json.loads(out_s)["concept_path"])
        rc_sv_bad, _, err_sv_bad = _run_cli("shelf", "verify", str(s_path))
        self.assertNotEqual(rc_sv_bad, 0)
        self.assertIn("--doi", err_sv_bad)

        rc_sv_ok, _, _ = _run_cli("shelf", "verify", str(s_path), "--doi", "10.1073/pnas.0408098102")
        self.assertEqual(rc_sv_ok, 0)
        doc_s = parse_concept_file("personal", broot, s_path)
        self.assertEqual(doc_s.trust_tier, "verified")
        self.assertEqual(doc_s.resource, "https://doi.org/10.1073/pnas.0408098102")

        # Bundle passes full OKF validation with 0 errors and 0 warnings
        rep = validate_bundle(broot)
        self.assertEqual(rep["errors"], [])
        self.assertEqual(rep["warnings"], [])


if __name__ == "__main__":
    unittest.main()
