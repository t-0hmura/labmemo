"""Tests for file modes on write, vault-scoped project resolution, and shared-configuration handling."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from labmemo import config as cfg
from labmemo.config import ConfigError, atomic_write, load_workspace, locked_dir, makedirs_for
from labmemo.setup import init_workspace, mount_shared_space, register_project_in_config

ENV_KEYS = ("LABMEMO_CONFIG", "LABMEMO_CACHE_DIR", "LABMEMO_WORKER", "LABMEMO_USER", "HARNESS_SUBAGENT", "SHIELD_WORKER")


def mode_of(path: str) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = os.path.realpath(self._tmp.name)
        self.old_env = {k: os.environ.get(k) for k in ENV_KEYS}
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        os.environ["LABMEMO_CACHE_DIR"] = os.path.join(self.base, "local_cache")
        self.old_umask = os.umask(0o022)
        self.old_cwd = os.getcwd()

    def tearDown(self) -> None:
        os.chdir(self.old_cwd)
        os.umask(self.old_umask)
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def mkdir(self, rel: str, mode: int) -> str:
        path = os.path.join(self.base, rel)
        os.makedirs(path)
        os.chmod(path, mode)
        return path

    def workspace(self, *, isolated: bool = False, cwd: str | None = None, space: str | None = None):
        """A personal config with project `solubility-qsar` and a mounted vault `chem-lab` with project `mol-prep`."""
        self.p_cfg = os.path.join(self.base, "personal", "config.json")
        self.shared_root = os.path.join(self.base, "chem-lab")
        if not os.path.isfile(self.p_cfg):
            init_workspace(config_path=self.p_cfg, user="alice")
            init_workspace(shared_dir=self.shared_root, isolated=isolated)
            mount_shared_space(load_workspace(self.p_cfg), "chem-lab", self.shared_root, apply=True, isolated=isolated)
            ws = load_workspace(self.p_cfg)
            self.qsar = os.path.join(self.base, "work", "solubility-qsar")
            os.makedirs(self.qsar)
            register_project_in_config(ws.personal, "solubility-qsar", self.qsar)
            self.molprep = os.path.join(self.shared_root, "mol-prep")
            os.makedirs(self.molprep)
            register_project_in_config(ws.shared_spaces["chem-lab"], "mol-prep", self.molprep, aliases=["desalt"])
        return load_workspace(self.p_cfg, cwd=cwd or self.qsar, space=space)


class ModeTests(Base):
    def test_existing_modes_are_kept(self) -> None:
        d = self.mkdir("maintainer-only", 0o2755)
        f = os.path.join(d, "DECISIONS.md")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("old\n")
        os.chmod(f, 0o600)
        makedirs_for(d, shared=True)
        with locked_dir(d, shared=True):
            atomic_write(f, "new\n", shared=True)
        self.assertEqual(mode_of(d), 0o2755)
        self.assertEqual(mode_of(f), 0o600)

    def test_new_entries_follow_the_parent(self) -> None:
        for parent_mode, file_mode, dir_mode in (
            (0o2775, 0o664, 0o2775),
            (0o2755, 0o644, 0o2755),
            (0o2770, 0o660, 0o2770),
            (0o700, 0o600, 0o700),
            (0o755, 0o644, 0o755),
        ):
            with self.subTest(parent=oct(parent_mode)):
                d = self.mkdir(f"p{parent_mode:o}", parent_mode)
                in_vault = bool(parent_mode & stat.S_ISGID)
                atomic_write(os.path.join(d, "LOG.md"), "x\n", shared=in_vault)
                makedirs_for(os.path.join(d, "log"), shared=in_vault)
                self.assertEqual(mode_of(os.path.join(d, "LOG.md")), file_mode)
                self.assertEqual(mode_of(os.path.join(d, "log")), dir_mode)

    def test_sticky_inbox_keeps_its_bit_and_proposals_are_owner_writable(self) -> None:
        inbox = self.mkdir("inbox", 0o3775)
        with locked_dir(inbox, lock_name=".inbox.lock", shared=True):
            atomic_write(os.path.join(inbox, "proposal.md"), "x\n", shared=True)
        self.assertEqual(mode_of(inbox), 0o3775)
        self.assertEqual(mode_of(os.path.join(inbox, "proposal.md")), 0o644)
        self.assertEqual(mode_of(os.path.join(inbox, ".inbox.lock")), 0o664)

    def test_private_write_keeps_the_mode_of_an_existing_file(self) -> None:
        directory = self.mkdir("settings", 0o755)
        path = os.path.join(directory, "config.json")
        atomic_write(path, "{}\n", private=True)
        self.assertEqual(mode_of(path), 0o600)
        os.chmod(path, 0o640)
        atomic_write(path, '{"user": "alice"}\n', private=True)
        self.assertEqual(mode_of(path), 0o640)

    def test_umask_and_explicit_modes(self) -> None:
        d = self.mkdir("personal-dir", 0o755)
        os.umask(0o077)
        atomic_write(os.path.join(d, "a.md"), "x\n")
        self.assertEqual(mode_of(os.path.join(d, "a.md")), 0o600)
        os.umask(0o022)
        atomic_write(os.path.join(d, "settings.json"), "{}\n", mode=0o600)
        self.assertEqual(mode_of(os.path.join(d, "settings.json")), 0o600)
        makedirs_for(os.path.join(d, "nda"), mode=0o2770)
        self.assertEqual(mode_of(os.path.join(d, "nda")), 0o2770)

    def test_directories_in_a_git_clone_of_a_vault_are_not_widened(self) -> None:
        clone = self.mkdir("clone", 0o755)
        makedirs_for(os.path.join(clone, "mol-prep", "log"), shared=True)
        makedirs_for(os.path.join(clone, "inbox"), shared=True, sticky=True)
        self.assertEqual(mode_of(os.path.join(clone, "mol-prep", "log")), 0o755)
        self.assertEqual(mode_of(os.path.join(clone, "inbox")), 0o1755)

    def test_init_sets_the_vault_modes(self) -> None:
        for isolated, root_mode, inbox_mode in ((False, 0o2775, 0o3775), (True, 0o2770, 0o3770)):
            with self.subTest(isolated=isolated):
                root = os.path.join(self.base, f"vault-{isolated}")
                init_workspace(shared_dir=root, isolated=isolated)
                self.assertEqual(mode_of(root), root_mode)
                self.assertEqual(mode_of(os.path.join(root, "knowledge")), root_mode)
                self.assertEqual(mode_of(os.path.join(root, "inbox")), inbox_mode)

    def test_symlinks_and_containment(self) -> None:
        d = self.mkdir("proj", 0o755)
        with open(os.path.join(d, "CLAUDE.md"), "w", encoding="utf-8") as fh:
            fh.write("old\n")
        os.symlink("CLAUDE.md", os.path.join(d, "AGENTS.md"))
        atomic_write(os.path.join(d, "AGENTS.md"), "new\n", shared=True)
        self.assertTrue(os.path.islink(os.path.join(d, "AGENTS.md")))
        with open(os.path.join(d, "CLAUDE.md"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "new\n")

        outside = os.path.join(self.base, "private.txt")
        with open(outside, "w", encoding="utf-8") as fh:
            fh.write("private\n")
        os.symlink(outside, os.path.join(d, "LOG.md"))
        with self.assertRaises(ConfigError):
            atomic_write(os.path.join(d, "LOG.md"), "leak\n", shared=True)
        with self.assertRaises(ConfigError):
            atomic_write(os.path.join(d, "LOG.md"), "leak\n", within=d)
        with open(outside, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "private\n")

    def test_automounted_network_directory_is_a_network_filesystem(self) -> None:
        table = os.path.join(self.base, "mounts")
        with open(table, "w", encoding="utf-8") as fh:
            fh.write(
                "/dev/sda1 / xfs rw 0 0\n"
                "/etc/auto.data /data autofs rw,direct 0 0\n"
                "/etc/auto.data /scratch autofs rw,direct 0 0\n"
                "fileserver:/data /data nfs rw,vers=3 0 0\n"
                "/dev/sdb1 /data/local\\040disk ext4 rw 0 0\n"
            )
        read_table = cfg._mount_fstypes
        with mock.patch.object(cfg, "_mount_fstypes", lambda: read_table(table)):
            self.assertTrue(cfg.is_network_fs("/data/alice/vault"))
            self.assertFalse(cfg.is_network_fs("/data/local disk/index"))
            self.assertFalse(cfg.is_network_fs("/scratch/alice"))
            self.assertFalse(cfg.is_network_fs("/tmp/labmemo-1000"))

    def test_nested_lock_keeps_the_outer_lock(self) -> None:
        directory = self.mkdir("project", 0o755)
        probe = (
            "import fcntl, sys\n"
            "with open(sys.argv[1], 'r+') as fh:\n"
            "    try:\n"
            "        fcntl.lockf(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "    except OSError:\n"
            "        sys.exit(3)\n"
        )

        def free(lock_path: str) -> bool:
            return subprocess.run([sys.executable, "-c", probe, lock_path], check=False).returncode == 0

        with locked_dir(directory) as lock_path:
            with locked_dir(directory):
                self.assertFalse(free(lock_path))
            self.assertFalse(free(lock_path))
        self.assertTrue(free(lock_path))

    def test_index_directory_that_cannot_be_written_is_skipped(self) -> None:
        named = self.mkdir("named-index", 0o700)
        fallback = self.mkdir("tmp", 0o700)
        os.environ["LABMEMO_CACHE_DIR"] = named
        real_access = os.access

        def no_write_to_named(path, mode, **kw):  # as inside a sandbox that mounts the directory read-only
            if os.path.realpath(path) == named and mode & os.W_OK:
                return False
            return real_access(path, mode, **kw)

        with mock.patch.dict(os.environ, {"TMPDIR": fallback}), mock.patch.object(os, "access", no_write_to_named):
            self.assertEqual(cfg.local_index_dir(), os.path.join(fallback, f"labmemo-{os.getuid()}"))
            self.assertEqual(cfg.local_index_dir(need_write=False), named)

    def test_index_directory_is_never_an_unchecked_fallback(self) -> None:
        with mock.patch.object(cfg, "is_network_fs", return_value=True):
            with self.assertRaises(ConfigError):
                cfg.local_index_dir()


class ResolutionTests(Base):
    def test_shared_projects_from_a_personal_session(self) -> None:
        ws = self.workspace()
        self.assertEqual(ws.resolve_project("mol-prep").space, "chem-lab")
        self.assertEqual(ws.resolve_project("chem-lab/mol-prep", for_write=True).space, "chem-lab")
        self.assertEqual(ws.resolve_project(self.molprep, for_write=True).space, "chem-lab")
        with self.assertRaisesRegex(ConfigError, "--space chem-lab"):
            ws.resolve_project("desalt", for_write=True)
        with self.assertRaisesRegex(ConfigError, "Unknown project"):
            ws.resolve_project("no-such-record-id")
        ws_sh = self.workspace(space="chem-lab")
        self.assertEqual(ws_sh.resolve_project("mol-prep", for_write=True).space, "chem-lab")

    def test_all_from_inside_a_shared_vault_is_that_vault(self) -> None:
        ws = self.workspace()
        ws_in = load_workspace(self.p_cfg, cwd=self.molprep)
        self.assertEqual([sp.name for sp in ws_in.visible_spaces("all")], ["chem-lab"])
        self.assertEqual([sp.name for sp in ws.visible_spaces("all")], ["personal", "chem-lab"])

    def test_isolated_vault_is_reached_only_from_inside_or_by_space(self) -> None:
        ws = self.workspace(isolated=True)
        self.assertEqual([sp.name for sp in ws.visible_spaces()], ["personal"])
        for target in ("chem-lab/mol-prep", "mol-prep", self.molprep):
            with self.subTest(target=target):
                with self.assertRaises(ConfigError):
                    ws.resolve_project(target)
        self.assertEqual(self.workspace(space="chem-lab").resolve_project("mol-prep").space, "chem-lab")
        ws_in = load_workspace(self.p_cfg, cwd=self.molprep)
        self.assertEqual(ws_in.active_space, "chem-lab")
        with self.assertRaises(ConfigError):
            ws_in.resolve_project("solubility-qsar", space="personal")
        self.assertIsNotNone(ws.isolated_space_containing(os.path.join(self.molprep, "DECISIONS.md")))
        self.assertFalse(ws.may_index(ws.personal, os.path.join(self.molprep, "AGENTS.md")))

    def test_personal_project_inside_an_isolated_vault_is_ignored(self) -> None:
        ws = self.workspace(isolated=True)
        with open(self.p_cfg, encoding="utf-8") as fh:
            data = json.load(fh)
        data["projects"]["series-z"] = self.molprep
        data["projects"]["umbrella"] = self.base
        with open(self.p_cfg, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        ws = load_workspace(self.p_cfg, cwd=self.shared_root)
        self.assertNotIn("series-z", ws.personal.projects)
        self.assertTrue(any("series-z" in w for w in ws.warnings))
        self.assertEqual(ws.active_space, "chem-lab")
        self.assertIsNone(ws.project_for_cwd(self.shared_root))

    def test_a_name_that_matches_nothing_is_never_the_current_project(self) -> None:
        self.workspace()
        os.makedirs(os.path.join(self.molprep, "scripts"))
        nda = os.path.join(self.base, "client-x")
        init_workspace(shared_dir=nda, isolated=True)
        mount_shared_space(load_workspace(self.p_cfg), "client-x", nda, apply=True, isolated=True)
        os.makedirs(os.path.join(nda, "contract"))
        register_project_in_config(load_workspace(self.p_cfg).shared_spaces["client-x"], "contract", os.path.join(nda, "contract"))
        ws_in = load_workspace(self.p_cfg, cwd=self.molprep)
        os.chdir(self.molprep)
        for target in ("client-x/contract", "chem-lab/mol-perp", "personal/mol-prep", "notes/draft", "scripts", "mol-perp"):
            with self.subTest(target=target):
                with self.assertRaisesRegex(ConfigError, "Unknown project"):
                    ws_in.resolve_project(target, for_write=True)
        self.assertEqual(ws_in.resolve_project("./scripts", for_write=True).name, "mol-prep")
        self.assertEqual(ws_in.resolve_project("chem-lab/desalt", for_write=True).name, "mol-prep")

    def test_project_name_wins_over_an_alias(self) -> None:
        ws = self.workspace()
        for name, aliases in (("notebook", ["run", "lab"]), ("run", []), ("bench", ["lab"])):
            root = os.path.join(self.base, "work", name)
            os.makedirs(root)
            entry = {"path": root, "aliases": aliases}
            with open(self.p_cfg, encoding="utf-8") as fh:
                data = json.load(fh)
            data["projects"][name] = entry
            with open(self.p_cfg, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        ws = load_workspace(self.p_cfg, cwd=self.qsar)
        self.assertEqual(ws.resolve_project("run", for_write=True).name, "run")
        self.assertEqual(ws.resolve_project("RUN").name, "run")
        with self.assertRaisesRegex(ConfigError, "more than one project"):
            ws.resolve_project("lab", for_write=True)

    def test_personal_project_inside_a_shared_vault_is_ignored(self) -> None:
        self.workspace()
        with open(self.p_cfg, encoding="utf-8") as fh:
            data = json.load(fh)
        data["projects"]["localcopy"] = self.molprep
        with open(self.p_cfg, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        ws = load_workspace(self.p_cfg, cwd=self.molprep)
        self.assertNotIn("localcopy", ws.personal.projects)
        self.assertTrue(any("localcopy" in w and "--space chem-lab" in w for w in ws.warnings))
        self.assertEqual(ws.active_space, "chem-lab")
        self.assertEqual(ws.project_for_cwd(self.molprep).qualified, "chem-lab/mol-prep")

    def test_isolated_vault_that_is_not_joined_takes_no_personal_project(self) -> None:
        self.workspace()
        nda = os.path.join(self.base, "client-y")
        init_workspace(shared_dir=nda, isolated=True)
        plain = os.path.join(self.base, "open-lab")
        init_workspace(shared_dir=plain)
        for root in (os.path.join(nda, "series-q"), os.path.join(plain, "notes")):
            os.makedirs(root)
        with open(self.p_cfg, encoding="utf-8") as fh:
            data = json.load(fh)
        data["projects"]["series-q"] = os.path.join(nda, "series-q")
        data["projects"]["notes"] = os.path.join(plain, "notes")
        data["spaces"]["slip"] = {"pth": nda}
        data["spaces"]["all"] = nda
        with open(self.p_cfg, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        ws = load_workspace(self.p_cfg, cwd=os.path.join(nda, "series-q"))
        self.assertNotIn("series-q", ws.personal.projects)
        self.assertIn("notes", ws.personal.projects)
        self.assertEqual(ws.unjoined_isolated_root(os.path.join(nda, "series-q", "data.csv")), nda)
        self.assertEqual(ws.unjoined_isolated_root(os.path.join(plain, "notes")), "")
        self.assertEqual(ws.unjoined_isolated_root(self.molprep), "")
        self.assertEqual(sum(f"labmemo join {nda}" in w for w in ws.warnings), 2)
        self.assertTrue(any("'slip'" in w and "needs a 'path'" in w for w in ws.warnings))
        self.assertTrue(any("'all'" in w and "reserved" in w for w in ws.warnings))
        mount_shared_space(ws, "client-y", nda, apply=True, isolated=True)
        self.assertEqual(load_workspace(self.p_cfg, cwd=self.qsar).unjoined_isolated_root(nda), "")

    def test_record_files_belong_to_their_own_vault(self) -> None:
        ws = self.workspace()
        shared = ws.shared_spaces["chem-lab"]
        os.unlink(os.path.join(self.qsar, "LOG.md"))
        os.symlink(os.path.join(self.molprep, "LOG.md"), os.path.join(self.qsar, "LOG.md"))
        os.symlink(self.qsar, os.path.join(self.molprep, "log"))
        self.assertFalse(ws.owns_path(ws.personal, os.path.join(self.qsar, "LOG.md")))
        self.assertFalse(ws.owns_path(shared, os.path.join(self.molprep, "log", "2026-11.md")))
        self.assertTrue(ws.owns_path(ws.personal, os.path.join(self.qsar, "DECISIONS.md")))
        self.assertTrue(ws.owns_path(shared, os.path.join(self.molprep, "DECISIONS.md")))

    def test_shared_symlink_out_of_the_vault_is_not_indexed(self) -> None:
        ws = self.workspace()
        link = os.path.join(self.shared_root, "knowledge", "notes.md")
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(os.path.join(self.qsar, "AGENTS.md"), link)
        self.assertFalse(ws.may_index(ws.shared_spaces["chem-lab"], link))
        self.assertTrue(ws.may_index(ws.shared_spaces["chem-lab"], os.path.join(self.molprep, "AGENTS.md")))

    def test_workers_see_nothing_when_a_restricted_list_is_unreadable(self) -> None:
        ws = self.workspace()
        with open(self.p_cfg, encoding="utf-8") as fh:
            data = json.load(fh)
        data["restricted_lists"] = [os.path.join(self.base, "missing-zones.tsv")]
        with open(self.p_cfg, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        ws = load_workspace(self.p_cfg, cwd=self.qsar)
        self.assertFalse(ws.is_hidden_for_caller(self.qsar))
        os.environ["LABMEMO_WORKER"] = "1"
        self.assertTrue(ws.is_hidden_for_caller(self.qsar))
        with self.assertRaises(ConfigError):
            ws.resolve_project("solubility-qsar")


class SharedConfigTests(Base):
    def edit_shared(self, **changes: object) -> None:
        path = os.path.join(self.shared_root, ".labmemo", "config.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        data.update(changes)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def test_keys_outside_the_allowed_set_have_no_effect(self) -> None:
        self.workspace()
        rules = os.path.join(self.shared_root, "CORE.md")
        with open(rules, "w", encoding="utf-8") as fh:
            fh.write("# Core\n")
        self.edit_shared(core_rules="CORE.md", decisions_project="mol-prep", store="mol-prep")
        sp = load_workspace(self.p_cfg, cwd=self.qsar).shared_spaces["chem-lab"]
        self.assertEqual(sp.core_rules, "")
        self.assertEqual(sp.decisions_project, "")
        self.assertNotIn(rules, sp.rules_files)
        self.assertNotIn(self.molprep, sp.knowledge)

    def test_configuration_in_another_encoding_or_with_wrong_types_stops_nobody(self) -> None:
        self.workspace()
        shared_cfg = os.path.join(self.shared_root, ".labmemo", "config.json")
        with open(shared_cfg, encoding="utf-8") as fh:
            good = json.load(fh)
        with open(shared_cfg, "w", encoding="shift_jis") as fh:
            fh.write(json.dumps({"projects": {"溶解度": "mol-prep"}}, ensure_ascii=False))
        ws = load_workspace(self.p_cfg, cwd=self.qsar)
        self.assertEqual(ws.resolve_project("solubility-qsar").name, "solubility-qsar")
        self.assertTrue(ws.shared_spaces["chem-lab"].isolated)
        self.assertTrue(any("treated as isolated" in w for w in ws.warnings))
        good["projects"] = {
            "mol-prep": {"path": "mol-prep", "aliases": 5, "domains": True},
            "screen": {"path": "mol-prep", "aliases": "salts"},
            "broken": 5,
        }
        with open(shared_cfg, "w", encoding="utf-8") as fh:
            json.dump(good, fh)
        ws = load_workspace(self.p_cfg, cwd=self.qsar)
        projects = ws.shared_spaces["chem-lab"].projects
        self.assertEqual((projects["mol-prep"].aliases, projects["screen"].aliases), ((), ("salts",)))
        self.assertNotIn("broken", projects)
        self.assertEqual(sum("must be a list of strings" in w for w in ws.warnings), 2)
        self.assertTrue(any("'broken' needs a path" in w for w in ws.warnings))

    def test_vault_without_its_configuration_is_isolated(self) -> None:
        self.workspace()
        os.unlink(os.path.join(self.shared_root, ".labmemo", "config.json"))
        ws = load_workspace(self.p_cfg, cwd=self.qsar)
        self.assertTrue(ws.shared_spaces["chem-lab"].isolated)
        self.assertEqual([sp.name for sp in ws.visible_spaces()], ["personal"])
        self.assertTrue(any("is missing" in w for w in ws.warnings))

    def test_non_boolean_isolated_is_isolated(self) -> None:
        self.workspace()
        self.edit_shared(isolated="true")
        ws = load_workspace(self.p_cfg, cwd=self.qsar)
        self.assertTrue(ws.shared_spaces["chem-lab"].isolated)
        self.assertEqual([sp.name for sp in ws.visible_spaces()], ["personal"])

    def test_broken_shared_config_leaves_personal_work_running(self) -> None:
        self.workspace()
        with open(os.path.join(self.shared_root, ".labmemo", "config.json"), "w", encoding="utf-8") as fh:
            fh.write('{"projects": {\n<<<<<<< HEAD\n')
        ws = load_workspace(self.p_cfg, cwd=self.qsar)
        self.assertEqual(ws.resolve_project("solubility-qsar").space, "personal")
        self.assertEqual(ws.shared_spaces["chem-lab"].projects, {})
        self.assertTrue(any("invalid JSON" in w for w in ws.warnings))


class SharedWriteTests(Base):
    def test_any_record_of_an_isolated_vault_is_refused_elsewhere(self) -> None:
        ws = self.workspace()
        nda = os.path.join(self.base, "client-x")
        init_workspace(shared_dir=nda, isolated=True)
        mount_shared_space(ws, "client-x", nda, apply=True, isolated=True)
        ws = load_workspace(self.p_cfg, cwd=self.qsar)
        for ref in (
            "client-x/contract:D-20261220-bob-4c1e",
            "client-x/paper:paper/compound-z9",
            "client-x/doc:knowhow-20261225-863489",
            "client-x/contract:log:2026-12-25:f93ad6",
            "client-x/contract:C1",
            "client-x/溶解度:D1",
        ):
            for target in (ws.personal, ws.shared_spaces["chem-lab"]):
                with self.subTest(ref=ref, target=target.name):
                    with self.assertRaisesRegex(ConfigError, "isolated vault 'client-x'"):
                        ws.check_shared_write(target, f"Follow {ref} for the salt form")
        ws.check_shared_write(ws.shared_spaces["chem-lab"], "The client-x/y ratio of batch 3: 0.4")

    def test_path_into_a_vault_under_the_home_directory_is_written_relative(self) -> None:
        home = os.path.join(self.base, "home")
        vault = os.path.join(home, "clones", "team-vault")
        init_workspace(config_path=os.path.join(self.base, "personal", "config.json"), user="alice")
        init_workspace(shared_dir=vault)
        p_cfg = os.path.join(self.base, "personal", "config.json")
        mount_shared_space(load_workspace(p_cfg), "team-vault", vault, apply=True)
        with mock.patch.dict(os.environ, {"HOME": home}):
            ws = load_workspace(p_cfg, cwd=vault)
            shared = ws.shared_spaces["team-vault"]
            for text in (f"See {vault}/mol-prep/runs/x.csv", "See ~/clones/team-vault/mol-prep/runs/x.csv"):
                with self.subTest(text=text):
                    with self.assertRaisesRegex(ConfigError, "relative to the vault root .'mol-prep/runs/x.csv'"):
                        ws.check_shared_write(shared, text)
            ws.check_shared_write(shared, "See mol-prep/runs/x.csv and /nas/assays/plate7.csv")


class DiscoveryTests(Base):
    def test_standard_directory_linked_out_of_the_vault_is_not_discovered(self) -> None:
        self.workspace()
        outside = os.path.join(self.base, "elsewhere")
        os.makedirs(outside)
        with open(os.path.join(outside, "RULES.md"), "w", encoding="utf-8") as fh:
            fh.write("# rules\n")
        os.rmdir(os.path.join(self.shared_root, "knowledge"))
        os.symlink(outside, os.path.join(self.shared_root, "knowledge"))
        os.symlink(os.path.join(outside, "RULES.md"), os.path.join(self.shared_root, "RULES.md"))
        ws = load_workspace(self.p_cfg, cwd=self.qsar)
        shared = ws.shared_spaces["chem-lab"]
        self.assertEqual([k for k in shared.knowledge if k not in shared.skills_dirs], [])
        self.assertEqual(shared.rules_files, [])
        self.assertTrue(any("knowledge" in w and "outside the vault root" in w for w in ws.warnings))


class PersonalConfigTests(Base):
    def test_default_store_named_in_the_configuration_is_read_like_the_default(self) -> None:
        home = os.path.join(self.base, "home")
        os.makedirs(os.path.join(home, ".labmemo", "solubility-qsar"))
        os.makedirs(os.path.join(home, ".labmemo", "cache", "junk"))
        for cfg_dir in (os.path.join(home, ".config", "labmemo"), os.path.join(self.base, "custom")):
            os.makedirs(cfg_dir)
            with open(os.path.join(cfg_dir, "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"projects": {}, "store": "~/.labmemo"}, fh)
        with mock.patch.dict(os.environ, {"HOME": home}):
            for p_cfg in (None, os.path.join(self.base, "custom", "config.json")):
                with self.subTest(config=p_cfg):
                    sp = load_workspace(p_cfg, cwd=self.base).personal
                    self.assertIn(os.path.join(home, ".labmemo", "solubility-qsar"), sp.knowledge)
                    self.assertNotIn(os.path.join(home, ".labmemo", "cache"), sp.knowledge)
                    self.assertNotIn(os.path.join(home, ".labmemo"), sp.knowledge)

    def test_settings_of_a_0_1_configuration_keep_their_effect_or_stop_the_write(self) -> None:
        p_cfg = os.path.join(self.base, "custom", "config.json")
        notes = self.mkdir("notes", 0o755)
        for name in ("private-2026", "private", "public"):
            os.makedirs(os.path.join(notes, name))
        work = self.mkdir("work-a", 0o755)
        os.makedirs(os.path.dirname(p_cfg))
        with open(p_cfg, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "projects": {"work-a": work},
                    "exclude_paths": [os.path.join(notes, "private*"), os.path.join(notes, "public", "drafts")],
                    "write_project_files": False,
                },
                fh,
            )
        ws = load_workspace(p_cfg, cwd=work)
        self.assertTrue(ws.is_excluded(os.path.join(notes, "private-2026", "a.md")))
        self.assertTrue(ws.is_excluded(os.path.join(notes, "private")))
        self.assertTrue(ws.is_excluded(os.path.join(notes, "public", "drafts", "b.md")))
        self.assertFalse(ws.is_excluded(os.path.join(notes, "public", "c.md")))
        self.assertEqual(ws.resolve_project("work-a").name, "work-a")
        with self.assertRaisesRegex(ConfigError, "write_project_files"):
            ws.resolve_project("work-a", for_write=True)

    def test_legacy_hook_setting_of_another_type_is_ignored(self) -> None:
        p_cfg = os.path.join(self.base, "custom", "config.json")
        os.makedirs(os.path.dirname(p_cfg))
        with open(p_cfg, "w", encoding="utf-8") as fh:
            json.dump({"projects": {}, "hook": True}, fh)
        self.assertEqual(load_workspace(p_cfg, cwd=self.base).max_chars, cfg.DEFAULT_MAX_CHARS)

    def test_named_index_directory_keeps_its_mode(self) -> None:
        p_cfg = os.path.join(self.base, "personal", "config.json")
        init_workspace(config_path=p_cfg, user="alice")
        os.environ.pop("LABMEMO_CACHE_DIR", None)
        mine = self.mkdir("my-data", 0o755)
        open_dir = self.mkdir("open-data", 0o777)
        with open(p_cfg, encoding="utf-8") as fh:
            data = json.load(fh)
        for index_dir, used in ((mine, True), (open_dir, False), ("fresh-index", True)):
            with self.subTest(index_dir=index_dir):
                data["index_dir"] = index_dir
                with open(p_cfg, "w", encoding="utf-8") as fh:
                    json.dump(data, fh)
                ws = load_workspace(p_cfg, cwd=self.base)
                wanted = os.path.join(os.path.dirname(p_cfg), index_dir)
                self.assertEqual(ws.local_index_dir() == wanted, used)
                self.assertEqual(any("index directory" in w for w in ws.warnings), not used)
        self.assertEqual((mode_of(mine), mode_of(open_dir)), (0o755, 0o777))
        self.assertEqual(mode_of(os.path.join(os.path.dirname(p_cfg), "fresh-index")), 0o700)

    def test_default_write_directories_are_indexed_for_any_config_path(self) -> None:
        p_cfg = os.path.join(self.base, "custom", "config.json")
        os.makedirs(os.path.dirname(p_cfg))
        with open(p_cfg, "w", encoding="utf-8") as fh:
            json.dump({"projects": {}}, fh)
        ws = load_workspace(p_cfg, cwd=self.base)
        kdir, bdir = ws.personal.default_knowledge_dir, ws.personal.default_bookshelf_dir
        self.assertEqual(kdir, os.path.join(self.base, "custom", "knowledge"))
        os.makedirs(kdir)
        os.makedirs(bdir)
        sp = load_workspace(p_cfg, cwd=self.base).personal
        self.assertIn(kdir, sp.knowledge)
        self.assertIn(bdir, sp.bookshelves)

    def test_keyword_tables_of_0_1_are_accepted_and_ignored(self) -> None:
        p_cfg = os.path.join(self.base, "custom", "labmemo.json")
        os.makedirs(os.path.dirname(p_cfg))
        table = os.path.join(self.base, "custom", "keywords.tsv")
        with open(table, "w", encoding="utf-8") as fh:
            fh.write("solubility-qsar:D1\tscaffold, split\n")
        with open(p_cfg, "w", encoding="utf-8") as fh:
            json.dump({"projects": {}, "keywords": ["keywords.tsv"]}, fh)
        ws = load_workspace(p_cfg, cwd=self.base)
        self.assertFalse(hasattr(ws.personal, "keyword_files"))
        self.assertFalse(any("keywords" in w for w in ws.warnings))

    def test_records_of_the_0_1_default_store_are_indexed(self) -> None:
        home = os.path.join(self.base, "home")
        os.makedirs(os.path.join(home, ".labmemo", "solubility-qsar"))
        os.makedirs(os.path.join(home, ".labmemo", "cache", "junk"))
        os.makedirs(os.path.join(home, ".config", "labmemo"))
        with open(os.path.join(home, ".config", "labmemo", "config.json"), "w", encoding="utf-8") as fh:
            json.dump({"projects": {}}, fh)
        with mock.patch.dict(os.environ, {"HOME": home}):
            sp = load_workspace(cwd=self.base).personal
            self.assertEqual(sp.default_knowledge_dir, os.path.join(home, ".labmemo", "knowledge"))
            self.assertIn(os.path.join(home, ".labmemo", "solubility-qsar"), sp.knowledge)
            self.assertNotIn(os.path.join(home, ".labmemo", "cache"), sp.knowledge)

    def test_environment_overrides_the_configured_recorder_and_index_directory(self) -> None:
        p_cfg = os.path.join(self.base, "personal", "config.json")
        init_workspace(config_path=p_cfg, user="alice")
        with open(p_cfg, encoding="utf-8") as fh:
            data = json.load(fh)
        data["index_dir"] = os.path.join(self.base, "configured-index")
        with open(p_cfg, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.assertEqual(load_workspace(p_cfg, cwd=self.base).user, "alice")
        os.environ["LABMEMO_USER"] = "bob"
        ws = load_workspace(p_cfg, cwd=self.base)
        self.assertEqual(ws.user, "bob")
        self.assertEqual(ws.local_index_dir(), os.path.join(self.base, "configured-index"))


if __name__ == "__main__":
    unittest.main()
