"""Tests for 3-client hooks (`claude`, `codex`, `agy`), shared skill sync in `setup`, and 9-command CLI."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from unittest import mock

from labmemo.cli import main
from labmemo.config import atomic_write, load_workspace
from labmemo.db import MemoDB
from labmemo.hook import handle_hook_event, normalize_client_event
from labmemo.setup import init_workspace, mount_shared_space, register_project_in_config, setup_client
from labmemo.writer import Writer


class HooksSetupAndCLITests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.cache_dir = os.path.join(self.base, "cache")
        self.old_env = {k: os.environ.get(k) for k in ("LABMEMO_CONFIG", "LABMEMO_CACHE_DIR")}
        self.p_cfg = os.path.join(self.base, "config", "config.json")
        os.environ["LABMEMO_CONFIG"] = self.p_cfg
        os.environ["LABMEMO_CACHE_DIR"] = self.cache_dir

        # Shared space with a custom skill (`qsar-split/SKILL.md`), a shared project, and a paper
        self.shared_root = os.path.join(self.base, "chem-lab")
        init_workspace(config_path=self.p_cfg, user="alice")
        init_workspace(shared_dir=self.shared_root)
        custom_skill_dir = os.path.join(self.shared_root, "skills", "qsar-split")
        os.makedirs(custom_skill_dir, exist_ok=True)
        atomic_write(
            os.path.join(custom_skill_dir, "SKILL.md"),
            "---\nname: qsar-split\ndescription: Bemis-Murcko splitting workflow.\n---\n# qsar-split\n\n## Required\n- Fit scalers on training fold only.\n",
            shared=True,
        )
        ws0 = load_workspace(self.p_cfg)
        mount_shared_space(ws0, "chem-lab", self.shared_root, apply=True)

        ws1 = load_workspace(self.p_cfg)
        self.sh_proj = os.path.join(self.shared_root, "mol-prep")
        self.p_proj = os.path.join(self.base, "work", "solubility-qsar")
        register_project_in_config(ws1.shared_spaces["chem-lab"], "mol-prep", self.sh_proj)
        register_project_in_config(ws1.personal, "solubility-qsar", self.p_proj)

        paper_dir = os.path.join(self.shared_root, "bookshelf", "bemis1996")
        os.makedirs(paper_dir, exist_ok=True)
        atomic_write(os.path.join(paper_dir, "ABSTRACT.md"), "# Molecular Frameworks\nDOI: 10.1021/jm9602928\n", shared=True)

        self.ws = load_workspace(self.p_cfg)
        with MemoDB(self.ws) as db:
            w = Writer(self.ws, db, today="2026-12-25")
            w.incident(
                "solubility-qsar",
                "Scaler overwrite",
                ["Problem: --fit on test"],
                rule="Never pass --fit on test CSV.",
                on=["scripts/featurize.py"],
            )

    def tearDown(self) -> None:
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_setup_all_syncs_hooks_and_shared_skills_and_uninstalls_safely(self) -> None:
        fake_home = os.path.join(self.base, "fake_home")
        os.makedirs(fake_home)
        # Pre-seed a retired v0.1 Stop hook and a hand-authored personal skill to verify safety
        claude_settings = os.path.join(fake_home, ".claude", "settings.json")
        os.makedirs(os.path.dirname(claude_settings))
        atomic_write(
            claude_settings,
            json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "labmemo hook claude"}]}]}}),
        )
        hand_skill = os.path.join(fake_home, ".claude", "skills", "my-hand-skill")
        os.makedirs(hand_skill)
        atomic_write(os.path.join(hand_skill, "SKILL.md"), "# hand skill\n")

        # Dry-run touches nothing
        dry = setup_client("all", ws=self.ws, apply=False, home_dir=fake_home)
        self.assertFalse(dry["applied"])
        self.assertFalse(os.path.exists(os.path.join(fake_home, ".codex", "hooks.json")))

        # Apply wires Claude, Codex, and Antigravity (`~/.gemini/config/hooks.json` & `skills.json`)
        res = setup_client("all", ws=self.ws, apply=True, home_dir=fake_home)
        self.assertTrue(res["applied"])

        with open(claude_settings, encoding="utf-8") as fh:
            cl_data = json.load(fh)
        self.assertNotIn("Stop", cl_data["hooks"])
        self.assertEqual(set(cl_data["hooks"].keys()), {"SessionStart", "UserPromptSubmit", "PreToolUse"})
        self.assertTrue(os.path.islink(os.path.join(fake_home, ".claude", "skills", "qsar-split")))
        self.assertTrue(os.path.islink(os.path.join(fake_home, ".agents", "skills", "qsar-split")))
        self.assertTrue(os.path.isfile(os.path.join(hand_skill, "SKILL.md")))

        agy_hooks_p = os.path.join(fake_home, ".gemini", "config", "hooks.json")
        agy_skills_p = os.path.join(fake_home, ".gemini", "config", "skills.json")
        with open(agy_hooks_p, encoding="utf-8") as fh:
            agy_h = json.load(fh)
        self.assertIn("labmemo", agy_h)
        self.assertIn("PreInvocation", agy_h["labmemo"])
        with open(agy_skills_p, encoding="utf-8") as fh:
            agy_s = json.load(fh)
        self.assertTrue(any("chem-lab/skills" in e["path"] for e in agy_s["entries"]))

        # Uninstall removes hooks & managed symlinks while keeping hand-authored skills and ALL project Markdown!
        setup_client("all", ws=self.ws, apply=True, uninstall=True, home_dir=fake_home)
        self.assertFalse(os.path.exists(os.path.join(fake_home, ".claude", "skills", "qsar-split")))
        self.assertTrue(os.path.isfile(os.path.join(hand_skill, "SKILL.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.sh_proj, "AGENTS.md")))

    def test_hook_protocols_across_claude_codex_and_agy(self) -> None:
        tx_path = os.path.join(self.base, "transcript.jsonl")
        atomic_write(tx_path, json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": "t1"}) + "\n")

        with MemoDB(self.ws) as db:
            # 1. Claude SessionStart + UserPromptSubmit + PreToolUse + compact replay
            ev_start = normalize_client_event(
                "claude", {"hook_event_name": "SessionStart", "session_id": "s1", "cwd": self.p_proj, "source": "startup"}
            )
            txt1, j1 = handle_hook_event(self.ws, db, ev_start)
            self.assertIsNone(j1)
            self.assertIn("solubility-qsar", txt1)

            ev_prompt = normalize_client_event(
                "claude",
                {
                    "hook_event_name": "UserPromptSubmit",
                    "session_id": "s1",
                    "cwd": self.p_proj,
                    "prompt": "Compare with mol-prep and 10.1021/jm9602928 using sk-proj-abcdefghijklmnopqrstuvwxyz12345",
                },
            )
            txt2, _ = handle_hook_event(self.ws, db, ev_prompt)
            self.assertIn("chem-lab/mol-prep", txt2)
            self.assertIn("bemis1996", txt2)

            # Read-only Bash (`cat`) emits NO past-failure rule; editing `scripts/featurize.py` DOES emit it once!
            ev_ro = normalize_client_event(
                "claude",
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "s1",
                    "cwd": self.p_proj,
                    "tool_name": "Bash",
                    "tool_input": {"command": "cat scripts/featurize.py"},
                },
            )
            txt_ro, _ = handle_hook_event(self.ws, db, ev_ro)
            self.assertEqual(txt_ro, "")

            ev_edit = normalize_client_event(
                "codex",
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "s1",
                    "cwd": self.p_proj,
                    "tool_name": "apply_patch",
                    "tool_input": {"patch": "*** Begin Patch\n*** Update File: scripts/featurize.py\n@@\n"},
                },
            )
            _, j_edit = handle_hook_event(self.ws, db, ev_edit)
            self.assertIn("Never pass --fit", j_edit["hookSpecificOutput"]["additionalContext"])

            ev_compact = normalize_client_event(
                "claude", {"hook_event_name": "SessionStart", "session_id": "s1", "cwd": self.p_proj, "source": "compact"}
            )
            txt_comp, _ = handle_hook_event(self.ws, db, ev_compact)
            self.assertIn("[REDACTED]", txt_comp)

            # 2. Antigravity (`agy`): PreToolUse queues context -> flushed as nested systemMessage on PreInvocation!
            ev_agy_tool = normalize_client_event(
                "agy",
                {
                    "hookEventName": "PreToolUse",
                    "conversationId": "convA",
                    "transcriptPath": tx_path,
                    "cwd": self.p_proj,
                    "toolCall": {"name": "edit_file", "args": {"Path": os.path.join(self.p_proj, "scripts", "featurize.py")}},
                },
            )
            _, j_agy_tool = handle_hook_event(self.ws, db, ev_agy_tool)
            self.assertIsNone(j_agy_tool)  # zero stdout on allowed agy PreToolUse

            ev_agy_inv = normalize_client_event(
                "agy",
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 1,
                    "conversationId": "convA",
                    "transcriptPath": tx_path,
                    "cwd": self.p_proj,
                },
            )
            _, j_agy_inv = handle_hook_event(self.ws, db, ev_agy_inv)
            nested_msg = j_agy_inv["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Never pass --fit", nested_msg)

            # Append CHECKPOINT to transcript -> next PreInvocation re-injects project brief!
            with open(tx_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"step_index": 2, "type": "CHECKPOINT", "created_at": "t2"}) + "\n")
            _, j_agy_cp = handle_hook_event(self.ws, db, ev_agy_inv)
            self.assertIn("solubility-qsar", j_agy_cp["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_cli_10_commands_join_shelf_promote_and_legacy_aliases(self) -> None:
        def run_cli(*args: str) -> tuple[int, str]:
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = main(list(args))
            return rc, buf.getvalue()

        # 1-command onboarding `labmemo join` on a second team vault
        team2_dir = os.path.join(self.base, "screen-team")
        init_workspace(shared_dir=team2_dir)
        rc, out = run_cli("join", team2_dir, "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["space"], "screen-team")

        rc, out = run_cli("project", "list", "--json")
        self.assertEqual(rc, 0)
        spaces_out = json.loads(out)["spaces"]
        self.assertIn("chem-lab", spaces_out)
        self.assertIn("screen-team", spaces_out)

        rc, out = run_cli(
            "record",
            "decide",
            "solubility-qsar",
            "Use Bemis-Murcko scaffold split",
            "scaffold split",
            "--title",
            "Scaffold split",
            "--json",
        )
        self.assertEqual(rc, 0)
        did = json.loads(out)["id"]

        # `record shelf` for an admin SOP Markdown file
        sop_md = os.path.join(self.base, "cluster_sop.md")
        atomic_write(sop_md, "# Cluster Queue SOP\nAlways request local scratch for SQLite indexes.\n")
        rc, out = run_cli("record", "shelf", sop_md, "--type", "admin", "--title", "Cluster SOP", "--json")
        self.assertEqual(rc, 0)
        sop_id = json.loads(out)["id"]

        rc, out = run_cli("search", "local scratch", "-k", "shelf", "--json")
        self.assertEqual(rc, 0)
        self.assertTrue(any(h["id"] == sop_id for h in json.loads(out)))

        # `promote` proposal -> `--list` -> `--accept --apply`
        rc, out = run_cli("promote", did, "--to", "chem-lab", "--project", "mol-prep", "--apply", "--json")
        self.assertEqual(rc, 0)
        prop_id = json.loads(out)["proposal_id"]

        rc, out = run_cli("promote", "--to", "chem-lab", "--list", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(len(json.loads(out)), 1)

        rc, out = run_cli("promote", "--to", "chem-lab", "--accept", prop_id, "--apply", "--json")
        self.assertEqual(rc, 0)
        self.assertIn("chem-lab/mol-prep:D-", json.loads(out)["promoted_id"])

        rc, out = run_cli("search", "Bemis-Murcko", "--json")
        self.assertEqual(rc, 0)
        self.assertTrue(any(h["id"] == did for h in json.loads(out)))

        rc, out = run_cli("show", did, "--history", "--refs", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)[0]["record"]["id"], did)

        # Legacy aliases (`decisions`, `refs --check`, `map`) translate cleanly
        rc, _ = run_cli("decisions", "solubility-qsar")
        self.assertEqual(rc, 0)
        rc, _ = run_cli("refs", "--check")
        self.assertEqual(rc, 0)
        rc, _ = run_cli("map")
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
