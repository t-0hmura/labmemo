"""Unit tests for OKF v0.3 structure, config, rules, decisions, trust tiers, log rotation, and concurrency."""

from __future__ import annotations

import concurrent.futures
import os
import subprocess
import sys
from pathlib import Path

from labmemo.config import BundleConfig, ConfigError, default_bundle_dir, load_config
from labmemo.okf import (
    append_log,
    append_rule,
    compute_trust_tier,
    init_bundle,
    init_project,
    parse_concept_file,
    regenerate_indexes,
    retract_concept,
    rotate_log,
    split_frontmatter,
    validate_bundle,
    verify_concept,
    write_concept,
)
from tests.isolation import IsolatedTestCase


class TestOkfAndConfig(IsolatedTestCase):
    def test_init_bundle_and_project_structure(self) -> None:
        root = init_bundle(default_bundle_dir(), language="ja")
        self.assertEqual(root, (Path(self.home) / ".labmemo").resolve())
        pdir = init_project(root, "catalyst-study", purpose="Reaction free-energy MD tool", language="ja")
        self.assertTrue((pdir / "index.md").is_file())
        self.assertTrue((pdir / "rules" / "constraints.md").is_file())
        self.assertTrue((pdir / "log.md").is_file())

        # OKF §8: root index has frontmatter; subdirectory index.md has NO frontmatter
        root_fm, _, root_err = split_frontmatter((root / "index.md").read_text(encoding="utf-8"))
        self.assertIsNone(root_err)
        self.assertEqual(root_fm["okf_version"], "0.3")
        sub_fm, _, _ = split_frontmatter((pdir / "index.md").read_text(encoding="utf-8"))
        self.assertIsNone(sub_fm)
        log_fm, _, _ = split_frontmatter((pdir / "log.md").read_text(encoding="utf-8"))
        self.assertIsNone(log_fm)

        val = validate_bundle(root)
        self.assertEqual(val["errors"], [])
        self.assertEqual(val["warnings"], [])

    def test_rules_single_file_and_dedup(self) -> None:
        root = init_bundle(Path(self.base) / "mem", language="ja")
        cpath = append_rule(root, "MLIP は UMA-S-1.2・fp32 を使う", project="catalyst-study", label="MLIP 精度", quote="fp32", verified_by="alice", language="ja")
        append_rule(root, "MLIP は UMA-S-1.2・fp32 を使う", project="catalyst-study", label="MLIP 精度", quote="fp32", verified_by="alice", language="ja")
        self.assertEqual(cpath, root / "projects" / "catalyst-study" / "rules" / "constraints.md")
        text = cpath.read_text(encoding="utf-8")
        self.assertEqual(text.count("UMA-S-1.2"), 1)
        doc = parse_concept_file("mem", root, cpath)
        self.assertIsNotNone(doc)
        self.assertEqual(doc.trust_tier, "human-reviewed")

    def test_decisions_supersede_retract_and_trust_downgrade(self) -> None:
        root = init_bundle(Path(self.base) / "mem")
        d1 = write_concept(
            root,
            concept_type="Decision",
            title="Use random split",
            body="# Decision\n\nRandom 80/20 split.",
            project="qsar",
            topic="eval",
            quote="Use random split",
            verified_by="alice",
        )
        d2 = write_concept(
            root,
            concept_type="Decision",
            title="Use Murcko scaffold split",
            body="# Decision\n\nBemis-Murcko scaffold split.",
            project="qsar",
            topic="eval",
            quote="Switch to Murcko scaffold split",
            supersedes=str(d1.relative_to(root)),
            verified_by="alice",
        )
        old_doc = parse_concept_file("mem", root, d1)
        self.assertEqual(old_doc.status, "deprecated")
        self.assertEqual(old_doc.superseded_by, "/" + d2.relative_to(root).as_posix())

        # Trust tier: AI edit after human verification downgrades to unverified (OKF §5.3)
        self.assertEqual(
            compute_trust_tier({"by": "agent/labmemo", "at": "2026-12-28T10:00:00Z"}, [{"by": "human:alice", "at": "2026-12-28T09:00:00Z"}]),
            "unverified",
        )
        self.assertEqual(
            compute_trust_tier({"by": "agent/labmemo", "at": "2026-12-28T09:00:00Z"}, [{"by": "human:alice", "at": "2026-12-28T09:00:00Z"}]),
            "human-reviewed",
        )
        self.assertEqual(
            compute_trust_tier({"by": "agent/labmemo", "at": "2026-12-28T09:00:00Z"}, [{"by": "agent/labmemo", "at": "2026-12-28T09:00:00Z"}]),
            "ai-confirmed",
        )

        # Retract preserves file non-destructively
        retract_concept(root, str(d2.relative_to(root)), "Superseded by temporal split study", project="qsar")
        doc2 = parse_concept_file("mem", root, d2)
        self.assertEqual(doc2.status, "deprecated")
        self.assertIn("temporal split", doc2.retracted_reason)
        self.assertEqual(validate_bundle(root)["errors"], [])

    def test_symmetric_notes_and_secret_rejection(self) -> None:
        root = init_bundle(Path(self.base) / "mem")
        n_root = write_concept(root, concept_type="Note", title="PBS GPU tips", body="# Key Points\n\nUse select=1.", project="")
        n_proj = write_concept(root, concept_type="Note", title="MD protocol", body="# Key Points\n\n200 ns.", project="polymer-md")
        self.assertEqual(n_root.relative_to(root).parts[0], "notes")
        self.assertEqual(n_proj.relative_to(root).parts[:3], ("projects", "polymer-md", "notes"))

        with self.assertRaises(ConfigError):
            write_concept(root, concept_type="Note", title="Bad", body="token sk-ant-1234567890abcdefghijklmno", project="")

    def test_log_newest_first_and_rotation(self) -> None:
        root = init_bundle(Path(self.base) / "mem")
        lp = root / "log.md"
        lp.write_text("# Update Log\n\n## 2026-12-28\n* **Note**: Dec item\n\n## 2026-11-15\n* **Note**: Nov item\n", encoding="utf-8")
        dry = rotate_log(lp, root, keep_month="2026-12", apply=False)
        self.assertEqual(dry["moved_sections"], 1)
        self.assertFalse((root / "log" / "2026-11.md").exists())
        applied = rotate_log(lp, root, keep_month="2026-12", apply=True)
        self.assertEqual(applied["moved_sections"], 1)
        self.assertTrue((root / "log" / "2026-11.md").is_file())
        self.assertNotIn("2026-11-15", lp.read_text(encoding="utf-8"))
        self.assertEqual(validate_bundle(root)["errors"], [])

    def test_oversized_topic_warning_and_symlink_escape(self) -> None:
        root = init_bundle(Path(self.base) / "mem")
        for i in range(21):
            write_concept(root, concept_type="Decision", title=f"Choice {i}", body=f"Body {i}", project="big", topic="one")
        val = validate_bundle(root, max_topic_files=20)
        self.assertEqual(val["errors"], [])
        self.assertEqual(len(val["oversized_dirs"]), 1)

        outside = Path(self.base) / "outside.md"
        outside.write_text("---\ntype: Note\n---\nsecret\n", encoding="utf-8")
        try:
            (root / "notes" / "escape.md").symlink_to(outside)
        except OSError:
            if os.name != "nt":
                raise
            return
        val2 = validate_bundle(root)
        self.assertTrue(any("symlink escapes" in e for e in val2["errors"]))

    def test_parallel_writes_preserve_all_records(self) -> None:
        root = init_bundle(Path(self.base) / "mem")
        init_project(root, "conc")
        src_dir = str(Path(__file__).resolve().parents[1] / "src")
        env = dict(os.environ, PYTHONPATH=src_dir, LABMEMO_HOME=str(root))

        def _worker(i: int) -> int:
            res = subprocess.run(
                [sys.executable, "-m", "labmemo", "record", "decide", "conc", f"Decision number {i}", f"Quote {i}", "--topic", "par", "--title", f"Par {i}"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            return res.returncode

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            codes = list(ex.map(_worker, range(12)))
        self.assertEqual(codes, [0] * 12)
        dec_files = [p for p in (root / "projects" / "conc" / "decisions" / "par").glob("*.md") if p.name != "index.md"]
        self.assertEqual(len(dec_files), 12)
        self.assertEqual(validate_bundle(root)["errors"], [])

    def test_topic_named_log_is_indexed_while_monthly_archive_dir_is_skipped(self) -> None:
        root = init_bundle(Path(self.base) / "mem")
        init_project(root, "alpha")
        write_concept(root, concept_type="Decision", title="Keep audit log concise", body="Keep it concise.", project="alpha", topic="log")
        arch_dir = root / "projects" / "alpha" / "log"
        arch_dir.mkdir(parents=True, exist_ok=True)
        (arch_dir / "2026-11.md").write_text("# log archive\n", encoding="utf-8")
        regenerate_indexes(root, language="en")
        dec_idx = (root / "projects" / "alpha" / "decisions" / "index.md").read_text(encoding="utf-8")
        topic_idx = (root / "projects" / "alpha" / "decisions" / "log" / "index.md").read_text(encoding="utf-8")
        self.assertIn("(log/index.md)", dec_idx)
        self.assertIn("Keep audit log concise", topic_idx)
        self.assertFalse((arch_dir / "index.md").exists())
        self.assertEqual(validate_bundle(root)["errors"], [])
