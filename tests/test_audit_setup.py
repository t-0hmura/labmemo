"""Regression tests for `init`, `join`, `project add`, `setup` (3 clients) and the `check` inventory."""

from __future__ import annotations

import contextlib
import grp
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from typing import Any, Iterator
from unittest import mock

import labmemo.setup as setup_mod
from labmemo.cli import main
from labmemo.config import ConfigError, load_workspace
from labmemo.setup import (
    check_workspace,
    init_workspace,
    join_shared_vault,
    mount_shared_space,
    register_project_in_config,
    setup_client,
)

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(setup_mod.__file__)))
OWN_COMMAND = "labmemo hook claude"
GUARD_COMMAND = "/opt/guard/block-rm.sh"


def read_json(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path: str, content: Any) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content if isinstance(content, str) else json.dumps(content))
    return path


def mode_of(path: str) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def tree(root: str) -> dict[str, str]:
    """Every path below ``root`` with its link target or content."""
    out: dict[str, str] = {}
    for base, dirs, files in os.walk(root):
        for name in dirs + files:
            p = os.path.join(base, name)
            rel = os.path.relpath(p, root)
            out[rel] = os.readlink(p) if os.path.islink(p) else ("<dir>" if os.path.isdir(p) else read_text(p))
    return out


class AuditSetupBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = os.path.realpath(tmp.name)
        self.home = os.path.join(self.base, "home")
        os.makedirs(self.home, mode=0o700)
        self.claude_dir = os.path.join(self.home, ".claude")
        self.codex_dir = os.path.join(self.home, ".codex")
        self.agy_dir = os.path.join(self.home, ".gemini", "config")
        env = {
            "HOME": self.home,
            "CLAUDE_CONFIG_DIR": self.claude_dir,
            "CODEX_HOME": self.codex_dir,
            "GEMINI_CONFIG_DIR": self.agy_dir,
            "XDG_STATE_HOME": os.path.join(self.home, "state"),
            "LABMEMO_CACHE_DIR": os.path.join(self.base, "cache"),
            "PATH": os.path.join(self.base, "bin") + os.pathsep + os.environ.get("PATH", os.defpath),
        }
        self.exe = write(os.path.join(self.base, "bin", "labmemo"), "#!/bin/sh\n")
        os.chmod(self.exe, 0o755)
        for patcher in (mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", [self.exe])):
            patcher.start()
            self.addCleanup(patcher.stop)
        for var in ("LABMEMO_CONFIG", "LABMEMO_USER", "LABMEMO_WORKER", "HARNESS_SUBAGENT", "SHIELD_WORKER"):
            os.environ.pop(var, None)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.home)
        self.cfg = os.path.join(self.home, ".config", "labmemo", "config.json")
        self.settings = os.path.join(self.claude_dir, "settings.json")

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = main(list(args))
        return rc, out.getvalue(), err.getvalue()

    def lab_with_skill(self, name: str = "chem-lab", skill: str = "scaffold-split") -> str:
        root = os.path.join(self.base, name)
        init_workspace(shared_dir=root)
        write(os.path.join(root, "skills", skill, "SKILL.md"), f"---\nname: {skill}\n---\n# {skill}\n")
        return root


class HookFileTests(AuditSetupBase):
    def test_own_command_is_removed_and_sibling_hooks_stay(self) -> None:
        init_workspace()
        before = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {"type": "command", "command": GUARD_COMMAND},
                            {"type": "command", "command": OWN_COMMAND},
                        ],
                    },
                    {"hooks": [{"type": "command", "command": "~/bin/labmemo-hook-stats.sh"}]},
                    {"hooks": [{"type": "command", "command": "labmemo hook claude | tee /tmp/x"}]},
                ],
                "Stop": [{"hooks": [{"type": "command", "command": "/env/bin/python -m labmemo --config /c.json hook claude"}]}],
            }
        }
        write(self.settings, before)
        for uninstall in (False, True):
            setup_client("claude", ws=load_workspace(), apply=True, uninstall=uninstall)
            data = read_json(self.settings)
            commands = [h["command"] for g in data["hooks"]["PreToolUse"] for h in g["hooks"]]
            self.assertIn(GUARD_COMMAND, commands)
            self.assertIn("~/bin/labmemo-hook-stats.sh", commands)
            self.assertIn("labmemo hook claude | tee /tmp/x", commands)
            self.assertNotIn(OWN_COMMAND, commands)
            self.assertEqual(commands.count(f"{self.exe} hook claude"), 0 if uninstall else 1)
            self.assertNotIn("Stop", data["hooks"])
        guard_group = next(g for g in data["hooks"]["PreToolUse"] if g["hooks"][0]["command"] == GUARD_COMMAND)
        self.assertEqual(guard_group["matcher"], "Bash")

    def test_own_command_with_one_word_options_is_replaced_and_removed(self) -> None:
        init_workspace()
        own = [
            "labmemo --config=/c.json hook claude",
            "labmemo --space=chem-lab --config=/c.json hook claude",
            "/env/bin/python -P -m labmemo --space=chem-lab hook claude",
            "labmemo --config /c.json --space=chem-lab hook claude",
        ]
        foreign = ["labmemo --config=/c.json hook claude | tee /tmp/x", "labmemo --config=/c.json check"]
        for uninstall in (False, True):
            entries = [{"hooks": [{"type": "command", "command": c}]} for c in own + foreign]
            write(self.settings, {"hooks": {"UserPromptSubmit": entries}})
            setup_client("claude", ws=load_workspace(), apply=True, uninstall=uninstall)
            groups = read_json(self.settings)["hooks"]["UserPromptSubmit"]
            left = [h["command"] for g in groups for h in g["hooks"]]
            self.assertEqual(left, foreign + ([] if uninstall else [f"{self.exe} hook claude"]))

    def test_agy_group_keeps_foreign_handlers_and_enabled_flag(self) -> None:
        init_workspace()
        hooks_p = write(
            os.path.join(self.agy_dir, "hooks.json"),
            {"labmemo": {"enabled": False, "PreInvocation": [{"type": "command", "command": GUARD_COMMAND}]}},
        )
        setup_client("agy", ws=load_workspace(), apply=True)
        group = read_json(hooks_p)["labmemo"]
        self.assertIs(group["enabled"], False)
        self.assertEqual([h["command"] for h in group["PreInvocation"]], [GUARD_COMMAND, f"{self.exe} hook agy"])
        setup_client("agy", apply=True, uninstall=True)
        self.assertEqual(
            read_json(hooks_p)["labmemo"],
            {"enabled": False, "PreInvocation": [{"type": "command", "command": GUARD_COMMAND}]},
        )

    def test_first_backup_survives_later_runs(self) -> None:
        init_workspace()
        write(self.settings, {"model": "opus"})
        first = setup_client("claude", ws=load_workspace(), apply=True)
        self.assertEqual(first["backups"], [self.settings + ".bak"])
        data = read_json(self.settings)
        data["model"] = "sonnet"
        write(self.settings, data)
        setup_client("claude", apply=True, uninstall=True)
        setup_client("claude", ws=load_workspace(), apply=True)
        self.assertEqual(read_json(self.settings + ".bak"), {"model": "opus"})

    def test_backup_never_holds_a_file_that_setup_created(self) -> None:
        init_workspace()
        join_shared_vault(self.lab_with_skill())
        setup_client("all", ws=load_workspace(), apply=True)
        setup_client("all", apply=True, uninstall=True)
        self.assertEqual([p for p in tree(self.home) if p.endswith(".bak")], [])
        write(self.settings, {"model": "opus"})
        setup_client("claude", ws=load_workspace(), apply=True)
        self.assertEqual(read_json(self.settings + ".bak"), {"model": "opus"})

    def test_backup_beside_an_older_bak_file_gets_a_free_name_and_is_printed(self) -> None:
        init_workspace()
        write(self.settings, '{\n  "model": "opus"\n}\n')
        write(self.settings + ".bak", "of another tool")
        rc, out, _ = self.run_cli("setup", "claude", "--apply")
        self.assertEqual(rc, 0)
        self.assertEqual(read_text(self.settings + ".bak"), "of another tool")
        self.assertEqual(read_json(self.settings + ".2.bak"), {"model": "opus"})
        self.assertIn(self.settings + ".2.bak", out)
        self.assertNotIn(".bak", self.run_cli("setup", "claude", "--apply")[1])
        self.assertEqual(self.run_cli("setup", "claude", "--uninstall", "--apply")[0], 0)
        self.assertEqual(self.run_cli("setup", "claude", "--apply")[0], 0)
        self.assertFalse(os.path.exists(self.settings + ".3.bak"), "the same content is backed up once")

    def test_every_client_is_checked_before_the_first_write(self) -> None:
        init_workspace()
        write(self.settings, {"model": "opus"})
        for client, path in (
            ("all", os.path.join(self.codex_dir, "config.toml")),
            ("all", os.path.join(self.agy_dir, "skills.json")),
            ("claude", os.path.join(self.claude_dir, "skills", setup_mod.MANAGED_SKILLS_MANIFEST)),
        ):
            write(path, "[broken")
            for mode in ([], ["--uninstall"]) if path.endswith(".json") else ([],):
                before = tree(self.home)
                rc, _, err = self.run_cli("setup", client, *mode, "--apply")
                self.assertEqual(rc, 2, path)
                self.assertIn(path, err)
                self.assertEqual(tree(self.home), before, (path, mode))
            os.unlink(path)

    def test_repeated_apply_changes_nothing(self) -> None:
        init_workspace()
        join_shared_vault(self.lab_with_skill())
        setup_client("all", ws=load_workspace(), apply=True)
        before = tree(self.home)
        res = setup_client("all", ws=load_workspace(), apply=True)
        self.assertEqual(tree(self.home), before)
        self.assertEqual(res["backups"], [])

    def test_uninstall_with_nothing_installed_changes_nothing(self) -> None:
        setup_client("all", apply=True, uninstall=True)
        self.assertEqual(tree(self.home), {})
        write(self.settings, '{"hooks": {},   "model": "opus"}')
        write(os.path.join(self.codex_dir, "hooks.json"), '{"hooks": {"Stop": []}}')
        write(os.path.join(self.agy_dir, "skills.json"), '{"entries": [{"path": "/opt/skills"}]}')
        write(os.path.join(self.agy_dir, "hooks.json"), '{"labmemo": {"enabled": false}}')
        write(os.path.join(self.claude_dir, "skills", "labmemo", "SKILL.md"), "# my own labmemo notes\n")
        write(os.path.join(self.home, ".agents", "skills", "labmemo", "extra.md"), "mine\n")
        before = tree(self.home)
        setup_client("all", apply=True, uninstall=True)
        self.assertEqual(tree(self.home), before)

    def test_agents_md_option_is_restored_on_uninstall(self) -> None:
        init_workspace()
        for previous in (None, "claude-md"):
            original: dict[str, Any] = {"model": "opus"}
            if previous:
                original["pluginConfigs"] = {"agents-md@builtin": {"options": {"instructionFiles": previous}}}
            write(self.settings, original)
            setup_client("claude", ws=load_workspace(), apply=True)
            setup_client("claude", ws=load_workspace(), apply=True)
            opts = read_json(self.settings)["pluginConfigs"]["agents-md@builtin"]["options"]
            self.assertEqual(opts["instructionFiles"], "claude-md-and-agents-md")
            setup_client("claude", apply=True, uninstall=True)
            self.assertEqual(read_json(self.settings), original)

    def test_agents_md_option_set_by_the_user_stays(self) -> None:
        init_workspace()
        own = {"pluginConfigs": {"agents-md@builtin": {"options": {"instructionFiles": "claude-md-and-agents-md"}}}}
        write(self.settings, own)
        setup_client("claude", ws=load_workspace(), apply=True)
        setup_client("claude", apply=True, uninstall=True)
        self.assertEqual(read_json(self.settings), own)

    def test_invalid_client_json_is_reported_and_kept(self) -> None:
        init_workspace()
        write(self.settings, "{ broken")
        rc, _, err = self.run_cli("setup", "claude", "--apply")
        self.assertEqual(rc, 2)
        self.assertIn("settings.json", err)
        self.assertEqual(read_text(self.settings), "{ broken")

    def test_new_client_files_are_private_and_existing_modes_stay(self) -> None:
        init_workspace()
        join_shared_vault(self.lab_with_skill())
        write(self.settings, {"model": "opus"})
        os.chmod(self.settings, 0o640)
        setup_client("all", ws=load_workspace(), apply=True)
        self.assertEqual(mode_of(self.settings), 0o640)
        for path in (
            os.path.join(self.codex_dir, "hooks.json"),
            os.path.join(self.agy_dir, "hooks.json"),
            os.path.join(self.agy_dir, "skills.json"),
        ):
            self.assertEqual(mode_of(path), 0o600, path)


class SkillFileTests(AuditSetupBase):
    def skill_paths(self) -> dict[str, str]:
        return {
            "claude": os.path.join(self.claude_dir, "skills", "labmemo", "SKILL.md"),
            "codex": os.path.join(self.home, ".agents", "skills", "labmemo", "SKILL.md"),
            "agy": os.path.join(self.agy_dir, "skills", "labmemo", "SKILL.md"),
        }

    def test_existing_user_skill_is_neither_overwritten_nor_deleted(self) -> None:
        init_workspace()
        for client, path in self.skill_paths().items():
            write(path, "# hand-written\n")
            write(os.path.join(os.path.dirname(path), "notes.md"), "mine\n")
            for apply in (False, True):
                res = setup_client(client, ws=load_workspace(), apply=apply)
                self.assertTrue(any(a.startswith("WARNING") and path in a for a in res["actions"]), res["actions"])
            self.assertEqual(read_text(path), "# hand-written\n")
            setup_client(client, apply=True, uninstall=True)
            self.assertEqual(read_text(path), "# hand-written\n")
            self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(path), "notes.md")))

    def test_uninstall_removes_only_the_installed_skill_file(self) -> None:
        init_workspace()
        for client, path in self.skill_paths().items():
            setup_client(client, ws=load_workspace(), apply=True)
            self.assertTrue(os.path.isfile(path))
            neighbor = write(os.path.join(os.path.dirname(path), "notes.md"), "mine\n")
            setup_client(client, apply=True, uninstall=True)
            self.assertFalse(os.path.exists(path))
            self.assertTrue(os.path.isfile(neighbor))
            os.unlink(neighbor)
            setup_client(client, ws=load_workspace(), apply=True)
            setup_client(client, apply=True, uninstall=True)
            self.assertFalse(os.path.exists(os.path.dirname(path)))

    def test_skill_edited_after_install_is_kept(self) -> None:
        init_workspace()
        path = self.skill_paths()["claude"]
        setup_client("claude", ws=load_workspace(), apply=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n- lab addition\n")
        edited = read_text(path)
        setup_client("claude", ws=load_workspace(), apply=True)
        self.assertEqual(read_text(path), edited)
        setup_client("claude", apply=True, uninstall=True)
        self.assertEqual(read_text(path), edited)

    def test_skill_of_an_earlier_release_is_updated(self) -> None:
        init_workspace()
        path = write(self.skill_paths()["claude"], "# earlier release\n")
        released = hashlib.sha256(b"# earlier release\n").hexdigest()
        with mock.patch.object(setup_mod, "RELEASED_SKILL_SHA256", (released,)):
            setup_client("claude", ws=load_workspace(), apply=True)
        self.assertIn("name: labmemo", read_text(path))

    def test_skill_left_by_an_earlier_release_is_removed(self) -> None:
        init_workspace()
        text = "# earlier release\n"
        old_codex = os.path.join(self.codex_dir, "skills", "labmemo", "SKILL.md")
        released = hashlib.sha256(text.encode()).hexdigest()
        with mock.patch.object(setup_mod, "RELEASED_SKILL_SHA256", (released,)):
            for uninstall in (False, True):
                write(old_codex, text)
                preview = setup_client("codex", ws=load_workspace(), uninstall=uninstall)
                self.assertTrue(any(old_codex in a and a.startswith("Remove") for a in preview["actions"]), preview)
                self.assertTrue(os.path.isfile(old_codex))
                setup_client("codex", ws=load_workspace(), apply=True, uninstall=uninstall)
                self.assertFalse(os.path.exists(os.path.dirname(old_codex)))
            for client, path in self.skill_paths().items():
                write(path, text)
                setup_client(client, apply=True, uninstall=True)
                self.assertFalse(os.path.exists(os.path.dirname(path)), client)

            write(old_codex, text + "- lab addition\n")
            for uninstall in (False, True):
                res = setup_client("codex", ws=load_workspace(), apply=True, uninstall=uninstall)
                self.assertTrue(any(old_codex in a and "kept" in a.lower() for a in res["actions"]), res["actions"])
                self.assertTrue(os.path.isfile(old_codex))

            shared = write(os.path.join(self.base, "team-skills", "labmemo", "SKILL.md"), text)
            for client_dir in (self.claude_dir, self.codex_dir):
                shutil.rmtree(os.path.join(client_dir, "skills"), ignore_errors=True)
                os.symlink(os.path.dirname(os.path.dirname(shared)), os.path.join(client_dir, "skills"))
            for client in ("claude", "codex"):
                setup_client(client, apply=True, uninstall=True)
            self.assertTrue(os.path.isfile(shared), "a linked skills directory may belong to others")

    def test_manual_symlink_is_not_adopted(self) -> None:
        init_workspace()
        lab = self.lab_with_skill()
        join_shared_vault(lab)
        target = os.path.join(lab, "skills", "scaffold-split")
        link = os.path.join(self.claude_dir, "skills", "scaffold-split")
        os.makedirs(os.path.dirname(link))
        os.symlink(target, link)
        setup_client("claude", ws=load_workspace(), apply=True)
        setup_client("claude", apply=True, uninstall=True)
        self.assertEqual(os.readlink(link), target)

    def test_managed_link_retargeted_by_the_user_is_kept(self) -> None:
        init_workspace()
        join_shared_vault(self.lab_with_skill())
        setup_client("claude", ws=load_workspace(), apply=True)
        link = os.path.join(self.claude_dir, "skills", "scaffold-split")
        mine = os.path.join(self.base, "my-split")
        os.makedirs(mine)
        os.unlink(link)
        os.symlink(mine, link)
        setup_client("claude", ws=load_workspace(), apply=True)
        self.assertEqual(os.readlink(link), mine)
        setup_client("claude", apply=True, uninstall=True)
        self.assertEqual(os.readlink(link), mine)

    def test_links_of_an_unmounted_or_isolated_vault_are_removed(self) -> None:
        init_workspace()
        lab = self.lab_with_skill()
        join_shared_vault(lab)
        links = [os.path.join(d, "skills", "scaffold-split") for d in (self.claude_dir, os.path.join(self.home, ".agents"))]
        agy_skills = os.path.join(self.agy_dir, "skills.json")
        lab_entry = {"path": os.path.join(lab, "skills")}

        def installed() -> list[bool]:
            return [*(os.path.lexists(p) for p in links), lab_entry in read_json(agy_skills)["entries"]]

        write(agy_skills, {"entries": [{"path": "/opt/own-skills"}]})
        setup_client("all", ws=load_workspace(), apply=True)
        self.assertEqual(installed(), [True, True, True])

        shared_cfg = os.path.join(lab, ".labmemo", "config.json")
        raw = read_json(shared_cfg)
        write(shared_cfg, {**raw, "isolated": True})
        setup_client("all", ws=load_workspace(), apply=False)
        self.assertEqual(installed(), [True, True, True])
        setup_client("all", ws=load_workspace(), apply=True)
        self.assertEqual(installed(), [False, False, False])

        write(shared_cfg, raw)
        setup_client("all", ws=load_workspace(), apply=True)
        self.assertEqual(installed(), [True, True, True])
        personal = read_json(self.cfg)
        write(self.cfg, {**personal, "spaces": {}})
        setup_client("all", ws=load_workspace(), apply=True)
        self.assertEqual(installed(), [False, False, False])
        self.assertEqual(read_json(agy_skills)["entries"], [{"path": "/opt/own-skills"}])

    def test_shared_skill_resolving_outside_its_vault_is_not_linked(self) -> None:
        init_workspace()
        lab = self.lab_with_skill()
        outside = os.path.join(self.base, "elsewhere")
        write(os.path.join(outside, "dock", "SKILL.md"), "# dock\n")
        shared_skills = os.path.join(lab, "skills")
        os.symlink(os.path.join(outside, "dock"), os.path.join(shared_skills, "dock"))
        os.makedirs(os.path.join(shared_skills, "dock-file"))
        os.symlink(os.path.join(outside, "dock", "SKILL.md"), os.path.join(shared_skills, "dock-file", "SKILL.md"))
        os.symlink("scaffold-split", os.path.join(shared_skills, "split-alias"))
        own_skills = os.path.join(self.home, "my-skills")
        os.makedirs(own_skills)
        os.symlink(os.path.join(outside, "dock"), os.path.join(own_skills, "own-dock"))
        write(self.cfg, {**read_json(self.cfg), "skills": [own_skills]})
        join_shared_vault(lab)

        for client, skills_root in (
            ("claude", os.path.join(self.claude_dir, "skills")),
            ("codex", os.path.join(self.home, ".agents", "skills")),
        ):
            for apply in (False, True):
                res = setup_client(client, ws=load_workspace(), apply=apply)
                notes = [a for a in res["actions"] if "outside" in a]
                self.assertEqual(len(notes), 2, res["actions"])
                self.assertTrue(any("'dock'" in n and outside in n for n in notes), notes)
                self.assertTrue(any("'dock-file'" in n and "chem-lab" in n for n in notes), notes)
            links = {n for n in os.listdir(skills_root) if os.path.islink(os.path.join(skills_root, n))}
            self.assertEqual(links, {"scaffold-split", "split-alias", "own-dock"})

    def test_agy_registers_a_shared_directory_only_while_every_skill_stays_in_its_vault(self) -> None:
        init_workspace()
        lab = self.lab_with_skill()
        shared_skills = os.path.join(lab, "skills")
        nda = os.path.join(lab, "client-x")
        init_workspace(shared_dir=nda, isolated=True)
        write(os.path.join(nda, "skills", "assay", "SKILL.md"), "# assay\n")
        elsewhere = write(os.path.join(self.base, "elsewhere", "SKILL.md"), "# dock\n")
        own_skills = os.path.join(self.home, "my-skills")
        write(os.path.join(own_skills, "dock", "SKILL.md"), "# my dock\n")
        write(self.cfg, {**read_json(self.cfg), "skills": [own_skills]})
        join_shared_vault(lab)
        join_shared_vault(nda)
        agy_skills = os.path.join(self.agy_dir, "skills.json")

        def registered() -> set[str]:
            return {e["path"] for e in read_json(agy_skills)["entries"]}

        setup_client("agy", ws=load_workspace(), apply=True)
        self.assertEqual(registered(), {own_skills, shared_skills})
        for name, target in (("dock", os.path.dirname(elsewhere)), ("assay", os.path.join(nda, "skills", "assay"))):
            link = os.path.join(shared_skills, name)
            os.symlink(target, link)
            for apply in (False, True):
                res = setup_client("agy", ws=load_workspace(), apply=apply)
                notes = [a for a in res["actions"] if a.startswith("WARNING")]
                self.assertEqual(len(notes), 1, res["actions"])
                self.assertIn(f"'{name}'", notes[0])
                self.assertIn(shared_skills, notes[0])
            self.assertEqual(registered(), {own_skills}, name)
            setup_client("claude", ws=load_workspace(), apply=True)
            installed = os.path.join(self.claude_dir, "skills", name)
            self.assertNotEqual(os.path.realpath(installed), target)
            os.unlink(link)
            res = setup_client("agy", ws=load_workspace(), apply=True)
            self.assertEqual([a for a in res["actions"] if a.startswith("WARNING")], [])
            self.assertEqual(registered(), {own_skills, shared_skills}, name)

    def test_linked_skill_that_moves_outside_its_vault_is_unlinked(self) -> None:
        init_workspace()
        lab = self.lab_with_skill()
        join_shared_vault(lab)
        setup_client("claude", ws=load_workspace(), apply=True)
        link = os.path.join(self.claude_dir, "skills", "scaffold-split")
        self.assertTrue(os.path.islink(link))
        moved = os.path.join(self.base, "moved")
        os.rename(os.path.join(lab, "skills", "scaffold-split"), moved)
        os.symlink(moved, os.path.join(lab, "skills", "scaffold-split"))
        setup_client("claude", ws=load_workspace(), apply=True)
        self.assertFalse(os.path.lexists(link))

    def test_agy_entry_written_by_the_user_survives_uninstall(self) -> None:
        init_workspace()
        lab = self.lab_with_skill()
        join_shared_vault(lab)
        own = {"entries": [{"path": os.path.join(lab, "skills")}]}
        agy_skills = write(os.path.join(self.agy_dir, "skills.json"), own)
        setup_client("agy", ws=load_workspace(), apply=True)
        setup_client("agy", ws=load_workspace(), apply=True, uninstall=True)
        self.assertEqual(read_json(agy_skills), own)


class InstalledSkillSourceTests(AuditSetupBase):
    def install_layout(self, *, with_skill: bool) -> tuple[str, str]:
        """A user-site style layout: site-packages with RECORD, data files under a different prefix."""
        site = os.path.join(self.base, "userbase", "lib", "python", "site-packages")
        shutil.copytree(
            os.path.join(SRC_DIR, "labmemo"),
            os.path.join(site, "labmemo"),
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        rel = "../../../share/labmemo/skill/labmemo/SKILL.md"
        info = os.path.join(site, "labmemo-0.2.0.dist-info")
        write(os.path.join(info, "METADATA"), "Metadata-Version: 2.1\nName: labmemo\nVersion: 0.2.0\n")
        write(os.path.join(info, "RECORD"), f"{rel},,\nlabmemo/setup.py,,\n")
        if with_skill:
            write(os.path.normpath(os.path.join(site, rel)), "# skill of this installation\n")
        old_prefix = os.path.join(self.base, "old-prefix")
        write(os.path.join(old_prefix, "share", "labmemo", "skill", "labmemo", "SKILL.md"), "# older skill\n")
        return site, old_prefix

    def run_setup(self, site: str, prefix: str) -> subprocess.CompletedProcess[str]:
        code = f"import sys; sys.prefix = {prefix!r}; from labmemo.cli import main; raise SystemExit(main(sys.argv[1:]))"
        return subprocess.run(
            [sys.executable, "-B", "-c", code, "setup", "claude", "--apply"],
            env=dict(os.environ, PYTHONPATH=site),
            cwd=self.home,
            capture_output=True,
            text=True,
        )

    def test_skill_comes_from_the_installed_distribution(self) -> None:
        proc = self.run_setup(*self.install_layout(with_skill=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            read_text(os.path.join(self.claude_dir, "skills", "labmemo", "SKILL.md")), "# skill of this installation\n"
        )

    def test_missing_skill_fails_clearly(self) -> None:
        proc = self.run_setup(*self.install_layout(with_skill=False))
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("SKILL.md", proc.stderr)
        self.assertFalse(os.path.exists(self.settings))


class CodexAndConfigBindingTests(AuditSetupBase):
    def test_codex_toml_is_parsed_and_never_rewritten(self) -> None:
        init_workspace()
        toml_p = os.path.join(self.codex_dir, "config.toml")
        cases = {
            "# codex_hooks = false is the old name\nmodel = 'x'\n": False,
            "features = { web_search = true }\n": False,
            "[features]\nhooks = true\n": False,
            "# Reference: see [features] in the docs\nmodel = 'x'\n": False,
            "[features]\ncodex_hooks = false\n": True,
            "[features]\nhooks = false\n": True,
            "features = { hooks = false }\n": True,
        }
        for content, disabled in cases.items():
            write(toml_p, content)
            res = setup_client("codex", ws=load_workspace(), apply=True)
            warned = [a for a in res["actions"] if a.startswith("WARNING") and toml_p in a]
            self.assertEqual(bool(warned), disabled, (content, res["actions"]))
            self.assertEqual(read_text(toml_p), content)
        os.unlink(toml_p)
        res = setup_client("codex", ws=load_workspace(), apply=True)
        self.assertFalse(os.path.exists(toml_p))
        self.assertTrue(any("/hooks" in a for a in res["actions"]))

    def test_invalid_codex_toml_is_reported(self) -> None:
        init_workspace()
        write(os.path.join(self.codex_dir, "config.toml"), "[features\n")
        rc, _, err = self.run_cli("setup", "codex", "--apply")
        self.assertEqual(rc, 2)
        self.assertIn("config.toml", err)
        self.assertFalse(os.path.exists(os.path.join(self.codex_dir, "hooks.json")))

    def test_chosen_config_is_bound_into_the_hook_command(self) -> None:
        chosen = os.path.join(self.base, "my profile", "config.json")
        init_workspace(config_path=chosen)
        expected = f"{self.exe} --config '{chosen}' hook claude"

        def commands() -> set[str]:
            hooks = read_json(self.settings)["hooks"]
            return {h["command"] for groups in hooks.values() for g in groups for h in g["hooks"]}

        self.assertEqual(self.run_cli("--config", chosen, "setup", "claude", "--apply")[0], 0)
        self.assertEqual(commands(), {expected})
        with mock.patch.dict(os.environ, {"LABMEMO_CONFIG": chosen}):
            self.assertEqual(self.run_cli("setup", "claude", "--apply")[0], 0)
        self.assertEqual(commands(), {expected})
        init_workspace()
        self.assertEqual(self.run_cli("setup", "claude", "--apply")[0], 0)
        self.assertEqual(commands(), {f"{self.exe} hook claude"})

    def test_running_console_script_is_bound_before_another_one_on_path(self) -> None:
        init_workspace()
        running = write(os.path.join(self.base, "venv", "bin", "labmemo"), "#!/bin/sh\n")
        os.chmod(running, 0o755)
        with mock.patch.object(sys, "argv", [running, "setup", "claude"]):
            setup_client("claude", ws=load_workspace(), apply=True)
        command = read_json(self.settings)["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        self.assertEqual(command, f"{running} hook claude")

    def test_configuration_errors_are_not_swallowed(self) -> None:
        write(self.cfg, "{ broken")
        rc, _, err = self.run_cli("setup", "claude", "--apply")
        self.assertEqual(rc, 2)
        self.assertIn("config.json", err)
        self.assertFalse(os.path.exists(self.settings))
        self.assertEqual(self.run_cli("setup", "claude", "--uninstall", "--apply")[0], 0)
        rc, _, err = self.run_cli("--config", os.path.join(self.base, "missing.json"), "setup", "claude", "--apply")
        self.assertEqual(rc, 2)
        self.assertIn("missing.json", err)


class HookCommandIdentityTests(AuditSetupBase):
    """The installed command runs the code that ran setup, from an environment without that shell's variables."""

    def setUp(self) -> None:
        super().setUp()
        write(self.exe, "#!/bin/sh\necho 'another labmemo'\n")
        os.chmod(self.exe, 0o755)
        init_workspace()
        self.project = os.path.join(self.home, "work", "mol-prep")
        register_project_in_config(load_workspace().personal, "mol-prep", self.project)
        write(os.path.join(self.project, "json.py"), "raise RuntimeError('project file imported by the hook')\n")

    def venv(self, *, script: bool = True, recorded: bool = True) -> str:
        """A virtual environment holding this package the way an installer leaves it; return its interpreter."""
        root = os.path.join(self.base, "venv")
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", root], check=True, capture_output=True)
        py = os.path.join(root, "bin", "python")
        site = subprocess.run(
            [py, "-c", "import site; print(site.getsitepackages()[0])"], check=True, capture_output=True, text=True
        ).stdout.strip()
        shutil.copytree(
            os.path.join(SRC_DIR, "labmemo"), os.path.join(site, "labmemo"), ignore=shutil.ignore_patterns("__pycache__")
        )
        skill = os.path.join(root, "share", "labmemo", "skill", "labmemo", "SKILL.md")
        entry = os.path.join(root, "bin", "labmemo")
        write(skill, "# skill of this installation\n")
        if script:
            write(entry, f"#!{py}\nfrom labmemo.__main__ import _fast_main\nraise SystemExit(_fast_main())\n")
            os.chmod(entry, 0o755)
        info = os.path.join(site, "labmemo-0.2.0.dist-info")
        files = [skill, os.path.join(site, "labmemo", "setup.py"), *([entry] if recorded else [])]
        write(os.path.join(info, "METADATA"), "Metadata-Version: 2.1\nName: labmemo\nVersion: 0.2.0\n")
        write(os.path.join(info, "RECORD"), "".join(f"{os.path.relpath(p, site)},,\n" for p in files))
        return py

    def installed_command(self, argv: list[str], **env: str) -> str:
        proc = subprocess.run(
            [*argv, "setup", "claude", "--apply"],
            env={**{k: v for k, v in os.environ.items() if k != "PYTHONPATH"}, **env},
            cwd=self.home,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        groups = read_json(self.settings)["hooks"]["SessionStart"]
        self.assertEqual(len(groups), 1)
        return groups[0]["hooks"][0]["command"]

    def hook_output(self, command: str) -> str:
        event = {"hook_event_name": "SessionStart", "session_id": "s", "cwd": self.project, "source": "startup"}
        env = {k: os.environ[k] for k in ("HOME", "XDG_STATE_HOME", "LABMEMO_CACHE_DIR")}
        env["PATH"] = os.path.join(self.base, "bin") + ":" + os.path.dirname(sys.executable) + ":/usr/bin:/bin"
        return subprocess.run(
            command, shell=True, env=env, cwd=self.project, input=json.dumps(event), capture_output=True, text=True
        ).stdout

    def test_module_run_from_a_venv_binds_its_own_script(self) -> None:
        py = self.venv()
        command = self.installed_command([py, "-m", "labmemo"])
        self.assertEqual(command, f"{os.path.join(os.path.dirname(py), 'labmemo')} hook claude")
        self.assertIn("mol-prep", self.hook_output(command))

    def test_module_run_without_its_own_script_binds_the_interpreter(self) -> None:
        py = self.venv(script=False, recorded=False)
        command = self.installed_command([py, "-m", "labmemo"])
        self.assertEqual(command, f"{py} -P -m labmemo hook claude")
        self.assertIn("mol-prep", self.hook_output(command))
        self.assertEqual(self.installed_command([py, "-m", "labmemo"]), command)
        setup_client("claude", apply=True, uninstall=True)
        self.assertNotIn("hooks", read_json(self.settings))

    def test_script_of_another_installation_beside_the_interpreter_is_not_used(self) -> None:
        py = self.venv(recorded=False)
        self.assertEqual(self.installed_command([py, "-m", "labmemo"]), f"{py} -P -m labmemo hook claude")

    def source_tree(self, *, launcher: bool) -> str:
        root = os.path.join(self.base, "tree")
        shutil.copytree(
            os.path.join(SRC_DIR, "labmemo"),
            os.path.join(root, "src", "labmemo"),
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        write(os.path.join(root, "skills", "labmemo", "SKILL.md"), "# skill of the tree\n")
        if launcher:
            os.makedirs(os.path.join(root, "bin"))
            shutil.copy2(os.path.join(os.path.dirname(SRC_DIR), "bin", "labmemo"), os.path.join(root, "bin", "labmemo"))
        return root

    def test_source_tree_binds_its_launcher(self) -> None:
        root = self.source_tree(launcher=True)
        command = self.installed_command([sys.executable, "-m", "labmemo"], PYTHONPATH=os.path.join(root, "src"))
        self.assertEqual(command, f"{os.path.join(root, 'bin', 'labmemo')} hook claude")
        self.assertIn("mol-prep", self.hook_output(command))

    def test_source_tree_without_a_launcher_uses_path_or_fails(self) -> None:
        src = os.path.join(self.source_tree(launcher=False), "src")
        argv = [sys.executable, "-m", "labmemo"]
        self.assertEqual(self.installed_command(argv, PYTHONPATH=src), f"{self.exe} hook claude")
        os.unlink(self.settings)
        proc = subprocess.run(
            [*argv, "setup", "claude", "--apply"],
            env=dict(os.environ, PYTHONPATH=src, PATH=os.path.join(self.base, "empty")),
            cwd=self.home,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("install", proc.stderr)
        self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
        self.assertFalse(os.path.exists(self.settings))


class RegistrationTests(AuditSetupBase):
    def test_same_name_with_another_path_is_refused(self) -> None:
        init_workspace()
        first, second = (os.path.join(self.home, d, "virtual-screen") for d in ("a", "b"))
        self.assertEqual(self.run_cli("project", "add", first)[0], 0)
        rc, _, err = self.run_cli("project", "add", second)
        self.assertEqual(rc, 2)
        self.assertIn("--name", err)
        self.assertEqual(read_json(self.cfg)["projects"], {"virtual-screen": first})
        self.assertFalse(os.path.exists(second))
        self.assertEqual(self.run_cli("project", "add", second, "--name", "virtual-screen-2")[0], 0)

    def test_name_or_alias_in_use_by_another_project_is_refused(self) -> None:
        init_workspace()
        lab = self.lab_with_skill()
        join_shared_vault(lab)
        for space, top in (("personal", os.path.join(self.home, "work")), ("chem-lab", lab)):

            def add(name: str, *aliases: str) -> tuple[int, str]:
                argv = ["--space", space, "project", "add", os.path.join(top, name)]
                rc, _, err = self.run_cli(*argv, *(t for a in aliases for t in ("--alias", a)))
                return rc, err

            self.assertEqual(add("mol-prep", "desalt")[0], 0)
            self.assertEqual(add("solubility-qsar")[0], 0)
            for name, aliases, holder in (
                ("desalt", (), "mol-prep"),
                ("Desalt", (), "mol-prep"),
                ("Mol-Prep", (), "mol-prep"),
                ("virtual-screen", ("solubility-qsar",), "solubility-qsar"),
                ("virtual-screen", ("vs", "DESALT"), "mol-prep"),
                ("solubility-qsar", ("desalt",), "mol-prep"),
            ):
                rc, err = add(name, *aliases)
                self.assertEqual(rc, 2, (space, name, aliases))
                self.assertIn(f"'{holder}'", err)
            self.assertFalse(os.path.exists(os.path.join(top, "desalt")))
            self.assertFalse(os.path.exists(os.path.join(top, "virtual-screen")))
            projects = load_workspace().spaces[space].projects
            self.assertEqual({n: p.aliases for n, p in projects.items()}, {"mol-prep": ("desalt",), "solubility-qsar": ()})
            self.assertEqual(add("mol-prep", "desalt", "salts")[0], 0)

    def test_project_names_that_a_record_id_cannot_carry_are_refused(self) -> None:
        init_workspace()
        work = os.path.join(self.home, "work")
        before = read_json(self.cfg)
        for name, option in (
            ("My Project", "--name My-Project --alias 'My Project'"),
            ("R&D", "--name R-D --alias 'R&D'"),
            ("model-v2.0", "--name model-v2-0 --alias model-v2.0"),
            ("溶解度予測", "--name NAME --alias '溶解度予測'"),
            ("chem-lab/mol-prep", "--name chem-lab-mol-prep`"),
            ("mol:prep", "--name mol-prep`"),
            (".mol-prep", "--name mol-prep --alias .mol-prep"),
            ("~mol-prep", "--name mol-prep --alias"),
        ):
            rc, _, err = self.run_cli("project", "add", os.path.join(work, "x"), "--name", name)
            self.assertEqual(rc, 2, name)
            self.assertIn(option, err)
            self.assertEqual(self.run_cli("project", "add", os.path.join(work, "x"), "--alias", "a/b")[0], 2)
            self.assertEqual(self.run_cli("project", "add", os.path.join(work, "x"), "--alias", "a:b")[0], 2)
        self.assertEqual(self.run_cli("project", "add", "/")[0], 2)
        self.assertEqual(read_json(self.cfg), before)
        self.assertFalse(os.path.exists(work))

        pdir = os.path.join(work, "溶解度予測")
        rc, _, err = self.run_cli("project", "add", pdir)
        self.assertEqual(rc, 2)
        self.assertIn("--alias '溶解度予測'", err)
        aliases = ("溶解度予測", "model v2.0", "R&D")
        argv = ["project", "add", pdir, "--name", "solubility-qsar", *(t for a in aliases for t in ("--alias", a))]
        self.assertEqual(self.run_cli(*argv)[0], 0)
        for alias in aliases:
            self.assertEqual(load_workspace().resolve_project(alias).name, "solubility-qsar")

    def test_project_registered_earlier_under_another_name_stays_usable(self) -> None:
        init_workspace()
        pdir = os.path.join(self.home, "work", "溶解度予測")
        write(self.cfg, {**read_json(self.cfg), "projects": {"溶解度予測": pdir}})
        self.assertEqual(self.run_cli("project", "add", pdir, "--name", "溶解度予測", "--alias", "qsar")[0], 0)
        self.assertEqual(load_workspace().personal.projects["溶解度予測"].aliases, ("qsar",))

    def test_vault_name_without_ascii_letters_or_digits_is_refused(self) -> None:
        first, second = self.lab_with_skill(os.path.join("shared", "生物研")), self.lab_with_skill("化学研")
        for argv in (("join", first), ("join", first, "--dry-run"), ("join", second, "--name", "生物研"), ("join", first, "--name", "__")):
            rc, _, err = self.run_cli(*argv)
            self.assertEqual(rc, 2, argv)
            self.assertIn("--name", err)
        self.assertFalse(os.path.exists(self.cfg))
        init_workspace()
        for name in ("生物研", "bio lab", "bio:lab"):
            self.assertEqual(self.run_cli("project", "space", "add", name, first)[0], 2, name)
        self.assertEqual(read_json(self.cfg).get("spaces"), None)
        self.assertEqual(self.run_cli("join", first, "--name", "bio-lab")[0], 0)
        self.assertEqual(set(load_workspace().shared_spaces), {"bio-lab"})

    def test_directory_that_is_no_vault_is_refused(self) -> None:
        init_workspace()
        research = os.path.join(self.home, "research")
        write(os.path.join(research, "notes.md"), "mine\n")
        before = tree(self.home)
        for argv in (("join", research), ("join", research, "--dry-run"), ("join", research, "--isolated")):
            rc, _, err = self.run_cli(*argv)
            self.assertEqual(rc, 2, argv)
            self.assertIn(f"labmemo init --shared {research}{' --isolated' if '--isolated' in argv else ''}`", err)
        for target in (research, os.path.join(self.home, "missing")):
            for extra in ((), ("--dry-run",)):
                rc, _, err = self.run_cli("project", "space", "add", "research", target, *extra)
                self.assertEqual(rc, 2, (target, extra))
                self.assertIn("labmemo init --shared", err)
        self.assertEqual(tree(self.home), before)
        os.unlink(self.cfg)
        self.assertEqual(self.run_cli("join", research)[0], 2)
        self.assertFalse(os.path.exists(self.cfg))

    def test_check_reports_colliding_names_of_a_handwritten_config(self) -> None:
        init_workspace()
        dirs = {n: os.path.join(self.home, "work", n) for n in ("mol-prep", "desalt", "solubility-qsar", "private-screen")}
        for path in dirs.values():
            write(os.path.join(path, "AGENTS.md"), "# project\n")
        projects = {
            "mol-prep": {"path": dirs["mol-prep"], "aliases": ["desalt", "prep"]},
            "desalt": dirs["desalt"],
            "solubility-qsar": {"path": dirs["solubility-qsar"], "aliases": ["Prep"]},
            "private-screen": {"path": dirs["private-screen"], "aliases": ["mol-prep"]},
        }
        listing = write(os.path.join(self.home, "restricted.txt"), dirs["private-screen"] + "\n")
        write(self.cfg, {**read_json(self.cfg), "projects": projects, "restricted_lists": [listing]})

        def collisions() -> list[str]:
            return [w for w in check_workspace(load_workspace())["warnings"] if "more than one project" in w]

        found = collisions()
        self.assertEqual(len(found), 3, found)
        for word, holders in (
            ("'desalt'", ("mol-prep", "desalt")),
            ("'prep'", ("mol-prep", "solubility-qsar")),
            ("'mol-prep'", ("mol-prep", "private-screen")),
        ):
            line = next(w for w in found if w.startswith(word))
            for holder in holders:
                self.assertIn(holder, line)
        with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
            self.assertNotIn("private-screen", json.dumps(collisions()))
            self.assertEqual(len(collisions()), 2)

    def test_personal_project_inside_a_mounted_vault_is_refused(self) -> None:
        init_workspace()
        lab = self.lab_with_skill()
        join_shared_vault(lab)
        pdir = os.path.join(lab, "mol-prep")
        self.assertEqual(self.run_cli("--space", "chem-lab", "project", "add", pdir)[0], 0)
        link = os.path.join(self.home, "link")
        os.symlink(pdir, link)
        before = read_json(self.cfg)
        for target in (pdir, link, os.path.join(lab, "new-project"), lab):
            for argv in (["project", "add", target], ["--space", "personal", "project", "add", target]):
                rc, _, err = self.run_cli(*argv, "--name", "localcopy")
                self.assertEqual(rc, 2, argv)
                self.assertIn("labmemo --space chem-lab project add", err)
        self.assertEqual(read_json(self.cfg), before)
        self.assertFalse(os.path.exists(os.path.join(lab, "new-project")))
        self.assertEqual(self.run_cli("project", "add", os.path.join(self.home, "work", "solubility-qsar"))[0], 0)

    def test_joining_names_personal_projects_inside_the_vault(self) -> None:
        init_workspace()
        lab = self.lab_with_skill()
        self.assertEqual(self.run_cli("project", "add", os.path.join(lab, "mol-prep"), "--name", "localcopy")[0], 0)
        self.assertEqual(self.run_cli("project", "add", os.path.join(self.home, "work", "solubility-qsar"))[0], 0)
        config = read_json(self.cfg)
        for argv in (("join", lab, "--dry-run"), ("project", "space", "add", "chem-lab", lab), ("join", lab)):
            write(self.cfg, config)
            rc, _, err = self.run_cli(*argv)
            self.assertEqual(rc, 0, err)
            named = [ln for ln in err.splitlines() if ln.startswith("WARN") and "'localcopy'" in ln]
            self.assertEqual(len(named), 1, (argv, err))
            self.assertIn("chem-lab", named[0])
            self.assertNotIn("solubility-qsar", err)

    def test_registering_again_keeps_aliases_and_domains(self) -> None:
        init_workspace()
        pdir = os.path.join(self.home, "work", "mol-prep")
        self.run_cli("project", "add", pdir, "--alias", "desalt", "--domain", "cheminformatics")
        self.assertEqual(self.run_cli("project", "add", pdir)[0], 0)
        self.assertEqual(self.run_cli("project", "add", pdir, "--alias", "salts", "--domain", "curation")[0], 0)
        spec = load_workspace().personal.projects["mol-prep"]
        self.assertEqual(spec.aliases, ("desalt", "salts"))
        self.assertEqual(spec.domains, ("cheminformatics", "curation"))

    def test_table_registry_is_not_replaced(self) -> None:
        init_workspace()
        known = os.path.join(self.home, "work", "mol-prep")
        os.makedirs(known)
        write(os.path.join(os.path.dirname(self.cfg), "projects.tsv"), f"project\tpath\nmol-prep\t{known}\n")
        raw = {**read_json(self.cfg), "projects": "projects.tsv"}
        write(self.cfg, raw)
        new = os.path.join(self.home, "work", "virtual-screen")
        rc, _, err = self.run_cli("project", "add", new)
        self.assertEqual(rc, 2)
        self.assertIn("projects.tsv", err)
        self.assertEqual(read_json(self.cfg), raw)
        self.assertFalse(os.path.exists(new))

    def test_join_refuses_a_mounted_name_with_another_path(self) -> None:
        first = self.lab_with_skill(os.path.join("a", "chem-lab"))
        second = self.lab_with_skill(os.path.join("b", "chem-lab"))
        join_shared_vault(first)
        for apply in (False, True):
            with self.assertRaisesRegex(ConfigError, "--name"):
                join_shared_vault(second, apply=apply)
        self.assertEqual(read_json(self.cfg)["spaces"], {"chem-lab": first})
        join_shared_vault(first)
        join_shared_vault(second, name="chem-lab-b")
        self.assertEqual(set(load_workspace().shared_spaces), {"chem-lab", "chem-lab-b"})

    def test_join_keeps_list_form_spaces(self) -> None:
        init_workspace()
        first, second = self.lab_with_skill("chem-lab"), self.lab_with_skill("screen-team")
        write(self.cfg, {**read_json(self.cfg), "spaces": [{"name": "chem-lab", "path": first}]})
        join_shared_vault(second)
        self.assertEqual(set(load_workspace().shared_spaces), {"chem-lab", "screen-team"})

    def test_project_is_scaffolded_before_it_is_registered(self) -> None:
        init_workspace()
        pdir = os.path.join(self.home, "work", "mol-prep")
        with mock.patch.object(setup_mod, "scaffold_project_files", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                register_project_in_config(load_workspace().personal, "mol-prep", pdir)
        self.assertEqual(read_json(self.cfg)["projects"], {})

    def test_init_keeps_a_config_written_while_waiting_for_the_lock(self) -> None:
        real_lock = setup_mod.locked_dir
        shared_root = os.path.join(self.base, "chem-lab")
        shared_cfg = os.path.join(shared_root, ".labmemo", "config.json")
        for path, kwargs in ((self.cfg, {}), (shared_cfg, {"shared_dir": shared_root})):
            other = {"projects": {"mol-prep": "mol-prep"}}

            @contextlib.contextmanager
            def lock_after_other_process(*args: Any, **kw: Any) -> Iterator[str]:
                with real_lock(*args, **kw) as held:
                    write(path, other)
                    yield held

            with mock.patch.object(setup_mod, "locked_dir", lock_after_other_process):
                init_workspace(**kwargs)
            self.assertEqual(read_json(path), other)


class IsolationTests(AuditSetupBase):
    def nda(self, *, joined: bool = True) -> str:
        root = os.path.join(self.base, "client-x")
        init_workspace(shared_dir=root, isolated=True)
        if joined:
            join_shared_vault(root)
        return root

    def test_personal_or_team_project_inside_isolated_vault_is_refused(self) -> None:
        lab = self.lab_with_skill()
        root = os.path.join(lab, "client-x")
        init_workspace(shared_dir=root, isolated=True)
        join_shared_vault(lab)
        join_shared_vault(root)
        before = read_json(self.cfg)
        pdir = os.path.join(root, "virtual-screen")
        link = os.path.join(self.home, "link")
        os.makedirs(pdir)
        os.symlink(pdir, link)
        for argv in (["project", "add", pdir], ["project", "add", link], ["--space", "chem-lab", "project", "add", pdir]):
            rc, _, err = self.run_cli(*argv)
            self.assertEqual(rc, 2, argv)
            self.assertIn("client-x", err)
        self.assertEqual(read_json(self.cfg), before)
        self.assertEqual(self.run_cli("--space", "client-x", "project", "add", pdir)[0], 0)

    def test_join_pins_isolation_and_never_clears_it(self) -> None:
        root = self.nda()
        pinned = {"path": root, "isolated": True}
        self.assertEqual(read_json(self.cfg)["spaces"], {"client-x": pinned})
        self.assertTrue(join_shared_vault(root)["isolated"])

        plain = self.lab_with_skill("partner")
        join_shared_vault(plain, isolated=True)
        res = join_shared_vault(plain)
        self.assertTrue(res["isolated"])
        self.assertEqual(read_json(self.cfg)["spaces"]["partner"], {"path": plain, "isolated": True})
        join_shared_vault(plain, name="partner-again")
        self.assertTrue(load_workspace().shared_spaces["partner-again"].isolated)
        mount_shared_space(load_workspace(), "partner", plain)
        self.assertTrue(load_workspace().shared_spaces["partner"].isolated)

    def test_project_inside_an_isolated_vault_that_is_not_joined_is_refused(self) -> None:
        init_workspace()
        lab = self.lab_with_skill()
        join_shared_vault(lab)
        nested = os.path.join(lab, "client-y")
        for root in (self.nda(joined=False), nested):
            init_workspace(shared_dir=root, isolated=True)
            pdir = os.path.join(root, "series-q")
            for argv in (["project", "add", pdir], ["--space", "chem-lab", "project", "add", pdir]):
                if root != nested and "--space" in argv:
                    continue
                rc, _, err = self.run_cli(*argv)
                self.assertEqual(rc, 2, argv)
                self.assertIn(f"labmemo join {root}", err)
            os.chdir(root)
            self.assertEqual(self.run_cli("project", "add", pdir)[0], 2)
            os.chdir(self.home)
            self.assertFalse(os.path.exists(pdir))
            self.assertEqual(self.run_cli("join", root)[0], 0)
            self.assertEqual(self.run_cli("--space", os.path.basename(root), "project", "add", pdir)[0], 0)

    def test_init_shared_names_the_group_and_the_next_step(self) -> None:
        lab, root = os.path.join(self.base, "chem-lab"), os.path.join(self.base, "client x")
        for argv, isolated in ((("init", "--shared", lab), False), (("init", "--shared", root, "--isolated"), True)):
            rc, out, _ = self.run_cli(*argv)
            self.assertEqual(rc, 0)
            quoted = f"'{argv[2]}'" if " " in argv[2] else argv[2]
            self.assertIn(f"`labmemo join {quoted}`", out)
            self.assertIn(grp.getgrgid(os.stat(argv[2]).st_gid).gr_name, out)
            self.assertIn(f"`chgrp -R GROUP {quoted}`", out)
            self.assertEqual("once the vault is joined" in out, isolated, out)
        data = json.loads(self.run_cli("init", "--shared", lab, "--json")[1])
        self.assertEqual(data["next_step"], f"labmemo join {lab}")
        self.assertNotIn("chgrp", self.run_cli("init")[1])

    def test_init_says_that_an_existing_configuration_was_kept(self) -> None:
        rc, out, _ = self.run_cli("init", "--user", "alice")
        self.assertTrue(out.startswith("Initialized config"), out)
        before = read_text(self.cfg)
        rc, out, _ = self.run_cli("init", "--language", "ja", "--user", "bob")
        self.assertEqual(rc, 0)
        self.assertNotIn("Initialized", out)
        for part in ("Kept", self.cfg, "--language ja", "--user bob"):
            self.assertIn(part, out)
        self.assertEqual(read_text(self.cfg), before)
        out = self.run_cli("init", "--user", "alice")[1]
        self.assertIn("Kept", out)
        self.assertNotIn("--", out)

        lab = self.lab_with_skill()
        out = self.run_cli("init", "--shared", lab, "--language", "ja")[1]
        self.assertNotIn("Initialized", out)
        self.assertIn("--language ja", out)
        self.assertEqual(read_json(os.path.join(lab, ".labmemo", "config.json"))["language"], "en")

    def test_init_isolated_on_an_ordinary_vault_is_refused(self) -> None:
        lab = self.lab_with_skill()
        rc, out, err = self.run_cli("init", "--shared", lab, "--isolated")
        self.assertEqual(rc, 2, out)
        self.assertIn("isolated", err)
        self.assertNotIn("isolated", read_json(os.path.join(lab, ".labmemo", "config.json")))
        root = self.nda(joined=False)
        self.assertTrue(init_workspace(shared_dir=root)["isolated"])
        self.assertTrue(init_workspace(shared_dir=root, isolated=True)["isolated"])

    def test_isolated_vault_is_closed_to_others(self) -> None:
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        root, lab = self.nda(joined=False), self.lab_with_skill()
        for sub in ("", ".labmemo", "skills", "bookshelf", "knowledge"):
            self.assertEqual(mode_of(os.path.join(root, sub)), 0o2770, sub)
            self.assertEqual(mode_of(os.path.join(lab, sub)), 0o2775, sub)
        self.assertEqual(mode_of(os.path.join(root, "inbox")), 0o3770)
        self.assertEqual(mode_of(os.path.join(lab, "inbox")), 0o3775)
        self.assertEqual(mode_of(os.path.join(root, ".labmemo", "config.json")), 0o660)
        existing = os.path.join(self.base, "existing")
        os.makedirs(existing)
        os.chmod(existing, 0o750)
        init_workspace(shared_dir=existing, isolated=True)
        self.assertEqual(mode_of(existing), 0o750)
        self.assertEqual(mode_of(os.path.join(existing, "knowledge")), 0o2770)

    def test_isolated_vault_open_to_others_is_reported_and_not_changed(self) -> None:
        init_workspace()
        closed = self.nda()
        loose = os.path.join(self.base, "partner")
        os.makedirs(os.path.join(loose, "inbox"))
        os.chmod(loose, 0o755)
        os.chmod(os.path.join(loose, "inbox"), 0o3775)

        def warned(out: str) -> list[str]:
            return [ln for ln in out.splitlines() if ln.startswith("WARN") and "o-rwx" in ln]

        for argv in (
            ("init", "--shared", loose, "--isolated"),
            ("join", loose, "--dry-run"),
            ("join", loose, "--isolated"),
            ("project", "space", "add", "partner", loose),
            ("--space", "partner", "check"),
        ):
            rc, out, err = self.run_cli(*argv)
            self.assertEqual(rc, 0, err)
            lines = warned(out + err)
            self.assertEqual(len(lines), 1, (argv, out))
            for part in (loose, "0755", "3775", "chmod o-rwx"):
                self.assertIn(part, lines[0], argv)
        self.assertEqual(warned("".join(self.run_cli("check")[1:])), [])
        self.assertEqual((mode_of(loose), mode_of(os.path.join(loose, "inbox"))), (0o755, 0o3775))
        self.assertTrue(json.loads(self.run_cli("join", loose, "--json")[1])["write_warnings"])

        os.chmod(loose, 0o750)
        self.assertNotIn("0750", warned(self.run_cli("join", loose)[2])[0])
        os.chmod(os.path.join(loose, "inbox"), 0o3770)
        for argv in (("join", loose), ("join", closed), ("--space", "client-x", "check"), ("init", "--shared", closed)):
            self.assertEqual(warned("".join(self.run_cli(*argv)[1:])), [], argv)
        self.assertEqual(warned(self.run_cli("init", "--shared", self.lab_with_skill())[2]), [])

    def test_lock_files_are_ignored_by_git(self) -> None:
        lab = self.lab_with_skill()
        ignored = read_text(os.path.join(lab, ".gitignore")).splitlines()
        for name in (".record.lock", ".config.lock", ".inbox.lock", ".keywords.lock"):
            self.assertIn(name, ignored)
        write(os.path.join(lab, ".gitignore"), "*.sdf\n")
        init_workspace(shared_dir=lab)
        self.assertEqual(read_text(os.path.join(lab, ".gitignore")), "*.sdf\n")


class CheckInventoryTests(AuditSetupBase):
    def test_check_names_only_visible_vaults(self) -> None:
        lab = self.lab_with_skill()
        nda = os.path.join(self.base, "client-x")
        init_workspace(shared_dir=nda, isolated=True)
        write(os.path.join(nda, ".labmemo", "config.json"), {"isolated": True, "user": "x", "projects": {"series-z": "series-z"}})
        join_shared_vault(lab)
        join_shared_vault(nda)
        write(self.cfg, {**read_json(self.cfg), "projects": {"solubility-qsar": "/nonexistent/solubility-qsar"}, "colour": 1})

        personal = json.dumps(check_workspace(load_workspace()))
        self.assertIn("solubility-qsar", personal)
        self.assertNotIn(nda, personal)
        self.assertNotIn("series-z", personal)
        inside = json.dumps(check_workspace(load_workspace(cwd=nda)))
        self.assertIn("series-z", inside)
        self.assertIn("stripped forbidden key", inside)
        self.assertNotIn("solubility-qsar", inside)
        self.assertNotIn("colour", inside)
        self.assertNotIn(lab, inside)

    def test_check_names_each_vault_out_of_view_with_the_reason(self) -> None:
        roots = {n: self.lab_with_skill(n) for n in ("chem-lab", "client-a", "client-b", "client-c", "client-d", "client-e", "client-f")}
        for name, root in roots.items():
            join_shared_vault(root, isolated=name == "client-b")
        config = {n: os.path.join(r, ".labmemo", "config.json") for n, r in roots.items()}
        write(config["client-a"], {"isolated": True})
        write(config["client-c"], {"isolated": "true"})
        os.unlink(config["client-d"])
        write(config["client-e"], "<<<<<<< HEAD")
        shutil.rmtree(roots["client-f"])
        write(self.cfg, {**read_json(self.cfg), "spaces": {
            **read_json(self.cfg)["spaces"], "client-f": {"path": roots["client-f"], "isolated": True}
        }})
        reasons = {
            "client-a": "isolated by its configuration",
            "client-b": "isolated by its mount entry",
            "client-c": "'isolated' in its configuration is neither true nor false",
            "client-d": "its configuration is missing",
            "client-e": "its configuration cannot be read",
            "client-f": "its directory is missing",
        }

        def out_of_view(*argv: str) -> dict[str, str]:
            out = self.run_cli(*argv, "check")[1]
            found = {}
            for line in out.splitlines():
                if "out of view" in line:
                    self.assertTrue(line.startswith("WARN:  vault '"), line)
                    found[line.split("'")[1]] = line
            return found

        seen = out_of_view()
        self.assertEqual(set(seen), set(reasons))
        for name, reason in reasons.items():
            self.assertIn(reason, seen[name])
            self.assertNotIn(roots[name], seen[name])
        inside = out_of_view("--space", "chem-lab")
        self.assertEqual(set(inside), set(reasons))
        os.chdir(roots["client-a"])
        inside = out_of_view()
        self.assertEqual(set(inside), set(roots) - {"client-a"})
        self.assertIn("this check covers only 'client-a'", inside["chem-lab"])
        os.chdir(self.home)
        listing = write(os.path.join(self.home, "restricted.txt"), roots["client-a"] + "\n")
        write(self.cfg, {**read_json(self.cfg), "restricted_lists": [listing]})
        with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
            self.assertNotIn("client-a", out_of_view())

    def test_check_leaves_out_projects_hidden_from_a_worker(self) -> None:
        init_workspace()
        names = {"private-screen": "missing.csv", "mol-prep": "absent.csv"}
        for name, target in names.items():
            pdir = os.path.join(self.home, "work", name)
            register_project_in_config(load_workspace().personal, name, pdir)
            write(
                os.path.join(pdir, "DECISIONS.md"),
                f"# {name}\n\n## Decisions\nD1 2026-12-25 · [Split] Scaffold split.\n  - depends: {name}:D9\n",
            )
            write(
                os.path.join(pdir, "LOG.md"),
                f"# {name}\n\n## 2026-12-25 incident: overwrite\n- Rule: keep the raw file\n- On: `{target}`\n",
            )
        os.unlink(os.path.join(self.home, "work", "private-screen", "AGENTS.md"))
        listing = write(os.path.join(self.home, "restricted.txt"), os.path.join(self.home, "work", "private-screen") + "\n")
        write(self.cfg, {**read_json(self.cfg), "restricted_lists": [listing]})
        full = json.dumps(check_workspace(load_workspace())["warnings"])
        self.assertGreaterEqual(full.count("private-screen:"), 3, full)
        self.assertIn("no status file", full)
        with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
            seen = json.dumps(check_workspace(load_workspace())["warnings"])
        self.assertNotIn("private-screen", seen)
        self.assertIn("mol-prep:", seen)

    def test_worker_totals_leave_out_hidden_projects(self) -> None:
        init_workspace()

        def add(name: str) -> str:
            pdir = os.path.join(self.home, "work", name)
            register_project_in_config(load_workspace().personal, name, pdir)
            write(
                os.path.join(pdir, "DECISIONS.md"),
                f"# {name}\n\n## Decisions\nD1 2026-12-25 · [Split] Scaffold split.\n"
                "D2 2026-12-25 · [Radius] Radius 2.\n  - depends: D1\n",
            )
            return pdir

        def totals() -> tuple[int, int]:
            res = check_workspace(load_workspace())
            return res["records"], res["edges"]

        add("mol-prep")
        visible_only = totals()
        listing = write(os.path.join(self.home, "restricted.txt"), add("private-screen") + "\n")
        write(self.cfg, {**read_json(self.cfg), "restricted_lists": [listing]})
        everything = totals()
        self.assertEqual(everything, tuple(2 * n for n in visible_only))
        self.assertGreater(visible_only[1], 0)
        with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
            self.assertEqual(totals(), visible_only)
            self.assertIn(f"(records={visible_only[0]}, edges={visible_only[1]},", self.run_cli("check")[1])


if __name__ == "__main__":
    unittest.main()
