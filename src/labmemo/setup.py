"""Vault initialization, 1-command `join`, project registration, 3-client hook/skill sync, and `check`."""

from __future__ import annotations

import copy
import grp
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from typing import Any, Iterable, Iterator

from .config import (
    DEFAULT_CONFIG,
    SHARED_CONFIG_REL,
    ConfigError,
    ProjectSpec,
    Space,
    Workspace,
    _read_json_dict,
    atomic_write,
    default_user,
    expand,
    is_within,
    load_workspace,
    locked_dir,
    makedirs_for,
)
from .db import MemoDB
from .writer import pending_proposals, scaffold_project_files, tidy_workspace

AGY_WRITE_TOOL_MATCHER = (
    "write_file|write_to_file|create_file|edit_file|replace_file_content|"
    "multi_replace_file_content|str_replace_editor|run_command"
)
CLIENTS = ("claude", "codex", "agy")
# What setup wrote into a client directory, kept there so that uninstall and later runs touch nothing else
MANAGED_SKILLS_MANIFEST = ".labmemo-managed.json"
WHEEL_SKILL = "share/labmemo/skill/labmemo/SKILL.md"
# SKILL.md of 0.1.0, 0.1.1 and 0.1.2, whose setup kept no manifest: an unmodified copy is updated in place
RELEASED_SKILL_SHA256 = (
    "da2ddee3a6cf4eb4c48912a00df02c71a98c93bc2ed46ffb393e928f78fda922",
    "8e7f58eb3c8c7eb6d44d5a4152806ff3aaf454b83bba0294ffbe641b731362bd",
    "ce6b472c87368acf9858ec7ec83602ef4ba24d4c96bd848099717e5c7cf52149",
)
# Names that a record ID (`<vault>/<project>:D1`) can carry
ID_NAME_RE = re.compile(r"_*[A-Za-z0-9][A-Za-z0-9_-]*")
VAULT_NAME_RULE = "ASCII letters, digits, '-' or '_', at least one letter or digit"
CLAUDE_INSTRUCTION_FILES = "claude-md-and-agents-md"
# Lock files that labmemo leaves in a vault
VAULT_GITIGNORE = ".record.lock\n.config.lock\n.inbox.lock\n.keywords.lock\n"


def _skill_source_path() -> str:
    """The bundled SKILL.md: the source tree's, or the one recorded by the distribution this module belongs to."""
    here = os.path.dirname(os.path.realpath(__file__))
    repo_cand = os.path.abspath(os.path.join(here, "..", "..", "skills", "labmemo", "SKILL.md"))
    if os.path.isfile(repo_cand):
        return repo_cand
    for path in _own_installed_files():
        if path.replace(os.sep, "/").endswith(WHEEL_SKILL) and os.path.isfile(path):
            return path
    raise ConfigError(f"The labmemo installation in {here} has no {WHEEL_SKILL}: reinstall labmemo")


def _own_installed_files() -> Iterator[str]:
    """Paths recorded by the installed distribution that this module belongs to (none for a source tree)."""
    from importlib import metadata

    here = os.path.dirname(os.path.realpath(__file__))
    for dist in metadata.distributions(name="labmemo"):
        if os.path.realpath(str(dist.locate_file("labmemo"))) == here:
            for entry in dist.files or ():
                yield os.path.abspath(str(dist.locate_file(entry)))


def _vault_isolation(cfg_file: str) -> bool:
    """Isolation stored in a vault's own configuration; a value other than true or false counts as isolated."""
    raw = _read_json_dict(cfg_file) if os.path.isfile(cfg_file) else {}
    return raw.get("isolated", False) is not False


def init_workspace(
    *,
    config_path: str | None = None,
    shared_dir: str | None = None,
    language: str = "en",
    user: str = "",
    isolated: bool = False,
) -> dict[str, Any]:
    """Initialize a personal configuration (`0600`) or a shared/team/NDA Vault (`--shared`, `02775` + `03775` `inbox/`)."""
    lang = "ja" if language.lower().startswith("ja") else "en"
    if shared_dir:
        root = expand(shared_dir)
        cfg_file = os.path.join(root, SHARED_CONFIG_REL)
        created = False
        if os.path.isfile(cfg_file):
            isolated = _stored_isolation(cfg_file, isolated)
        dir_mode = 0o2770 if isolated else 0o2775
        for sub in ("", os.path.dirname(SHARED_CONFIG_REL), "skills", "bookshelf", "knowledge"):
            makedirs_for(os.path.join(root, sub) if sub else root, shared=True, mode=dir_mode)
        makedirs_for(os.path.join(root, "inbox"), shared=True, sticky=True, mode=0o3770 if isolated else 0o3775)
        if not os.path.isfile(cfg_file):
            data: dict[str, Any] = {
                "language": lang,
                "projects": {},
                "skills": ["skills"],
                "bookshelves": ["bookshelf"],
                "knowledge": ["knowledge"],
            }
            if isolated:
                data["isolated"] = True
            with locked_dir(os.path.dirname(cfg_file), lock_name=".config.lock", shared=True):
                if not os.path.isfile(cfg_file):
                    atomic_write(cfg_file, json.dumps(data, ensure_ascii=False, indent=2) + "\n", shared=True)
                    created = True
            isolated = _stored_isolation(cfg_file, isolated)
        gitignore = os.path.join(root, ".gitignore")
        if not os.path.lexists(gitignore) and os.access(root, os.W_OK):
            atomic_write(gitignore, VAULT_GITIGNORE, shared=True)
        return {
            "shared": True,
            "isolated": isolated,
            "root": root,
            "config_path": cfg_file,
            "created": created,
            "ignored_options": _ignored_options(cfg_file, lang, user),
            "group": _group_name(root),
            "next_step": f"labmemo join {shlex.quote(root)}",
            "write_warnings": _open_to_others(root) if isolated else [],
        }

    cfg_file = expand(config_path or os.environ.get("LABMEMO_CONFIG") or DEFAULT_CONFIG)
    parent = os.path.dirname(cfg_file)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    is_default_cfg = os.path.realpath(cfg_file) == os.path.realpath(expand(DEFAULT_CONFIG))
    if is_default_cfg:
        def_bs = "~/.labmemo/bookshelf"
        def_kn = "~/.labmemo/knowledge"
        os.makedirs(expand(def_bs), mode=0o700, exist_ok=True)
        os.makedirs(expand(def_kn), mode=0o700, exist_ok=True)
    else:
        def_bs = os.path.join(parent, "bookshelf")
        def_kn = os.path.join(parent, "knowledge")
        os.makedirs(def_bs, mode=0o700, exist_ok=True)
        os.makedirs(def_kn, mode=0o700, exist_ok=True)
    created = False
    if not os.path.isfile(cfg_file):
        data = {
            "user": user.strip() or default_user(),
            "language": lang,
            "projects": {},
            "bookshelves": [def_bs],
            "knowledge": [def_kn],
        }
        with locked_dir(parent, lock_name=".config.lock", shared=False):
            if not os.path.isfile(cfg_file):
                atomic_write(cfg_file, json.dumps(data, ensure_ascii=False, indent=2) + "\n", private=True)
                created = True
    return {
        "shared": False,
        "config_path": cfg_file,
        "created": created,
        "ignored_options": _ignored_options(cfg_file, lang, user),
    }


def describe_init(res: dict[str, Any]) -> str:
    """The text that ``labmemo init`` prints for the result of :func:`init_workspace`."""
    kind = ("isolated vault" if res["isolated"] else "shared vault") if res["shared"] else "config"
    lines = [f"{'Initialized' if res['created'] else 'Kept the existing'} {kind}: {res['config_path']}"]
    if res["ignored_options"]:
        lines.append(f"Without effect: {', '.join(res['ignored_options'])} (edit the file to change its settings)")
    if res["shared"]:
        root = shlex.quote(res["root"])
        lines.append(f"Group: {res['group']} (another group gets access with `chgrp -R GROUP {root}`)")
        if res["isolated"]:
            lines.append("The isolation applies, for each member, once the vault is joined")
        lines.append(f"Next: `{res['next_step']}`")
    return "\n".join(lines)


def _ignored_options(cfg_file: str, language: str, user: str) -> list[str]:
    """The ``init`` options whose value differs from the configuration on disk. ``en`` is the default, not a request."""
    stored = _read_json_dict(cfg_file)
    ignored = []
    if language == "ja" and not str(stored.get("language") or "en").lower().startswith("ja"):
        ignored.append("--language ja")
    if user.strip() and user.strip() != stored.get("user"):
        ignored.append(f"--user {user.strip()}")
    return ignored


def _group_name(path: str) -> str:
    gid = os.stat(path).st_gid
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return str(gid)


def _open_to_others(root: str) -> list[str]:
    """One warning when the root or ``inbox/`` of an isolated vault grants access to users outside its group."""
    loose: dict[str, int] = {}
    for path in (root, os.path.join(root, "inbox")):
        try:
            mode = stat.S_IMODE(os.stat(path).st_mode)
        except OSError:
            continue
        if mode & 0o007:
            loose[path] = mode
    if not loose:
        return []
    listed = ", ".join(f"{path} (mode {mode:04o})" for path, mode in loose.items())
    return [
        f"isolated vault is open to users outside its group: {listed}; "
        f"close it with `chmod o-rwx {shlex.join(loose)}`"
    ]


def _stored_isolation(cfg_file: str, requested: bool) -> bool:
    """The isolation in effect in an existing vault; refuse ``--isolated`` when the vault is an ordinary one."""
    stored = _vault_isolation(cfg_file)
    if requested and not stored:
        raise ConfigError(
            f"{cfg_file} already configures an ordinary shared vault; nothing was changed. "
            'Set "isolated": true in it, or join it with `labmemo join <DIR> --isolated`'
        )
    return stored


def _check_project_name(name: str) -> None:
    """Refuse a project name that a record ID cannot carry, and suggest it as an alias of an ASCII name."""
    if ID_NAME_RE.fullmatch(name):
        return
    options = f"--name {re.sub(r'[^A-Za-z0-9_-]+', '-', name).strip('-') or 'NAME'}"
    if name and not re.search(r"[/:]", name):
        options += f" --alias {shlex.quote(name)}"
    raise ConfigError(
        f"{name!r} cannot be a project name, because record IDs carry only ASCII letters, digits, '-' and '_': "
        f"pass `{options}`"
    )


def _word_holders(projects: dict[str, Iterable[str]]) -> dict[str, dict[str, str]]:
    """Each project name and alias in lower case, as names are looked up, with the projects that hold it and how."""
    holders: dict[str, dict[str, str]] = {}
    for name, aliases in projects.items():
        for alias in aliases:
            holders.setdefault(alias.lower(), {})[name] = "alias"
        holders.setdefault(name.lower(), {})[name] = "name"
    return holders


def register_project_in_config(
    sp: Space,
    name: str,
    raw_dir: str,
    *,
    aliases: list[str] | None = None,
    domain: str = "",
    ws: Workspace | None = None,
) -> dict[str, Any]:
    """Locked atomic update of ``config.json`` to add a project (uses relative paths in shared vaults).

    A name registered with another path is refused, and so is a name or alias that another project of the vault holds;
    registering the same path again adds aliases and domains. With ``ws``, a path inside a mounted vault is refused
    for a personal project, and a path inside an isolated vault for every other vault.
    """
    cfg_file = sp.config_path
    cfg_dir = os.path.dirname(cfg_file)

    abs_proj = expand(raw_dir, sp.root if sp.shared else None)
    if sp.shared:
        if not is_within(abs_proj, sp.root):
            raise ConfigError(f"Shared project '{abs_proj}' must reside inside shared vault root '{sp.root}'")
        stored_path = os.path.relpath(abs_proj, sp.root).replace(os.sep, "/")
    else:
        stored_path = abs_proj
    unjoined = ws.unjoined_isolated_root(abs_proj) if ws is not None else ""
    if unjoined:
        raise ConfigError(
            f"Clearance boundary: '{abs_proj}' lies inside an isolated vault that is not joined: "
            f"run `labmemo join {shlex.quote(unjoined)}` first"
        )
    owner = ws.isolated_space_containing(abs_proj) if ws is not None else None
    if owner is None and ws is not None and not sp.shared:
        mounted = [v for v in ws.shared_spaces.values() if is_within(abs_proj, v.root)]
        owner = max(mounted, key=lambda v: len(os.path.realpath(v.root)), default=None)
    if owner is not None and owner.name != sp.name:
        raise ConfigError(
            f"Clearance boundary: '{abs_proj}' lies inside {'isolated' if owner.isolated else 'shared'} vault "
            f"'{owner.name}'; register it there with `labmemo --space {owner.name} project add {shlex.quote(abs_proj)}`"
        )

    makedirs_for(cfg_dir, shared=sp.shared)
    with locked_dir(cfg_dir, lock_name=".config.lock", shared=sp.shared):
        cur = _read_json_dict(cfg_file) if os.path.isfile(cfg_file) else {}
        projects = cur.get("projects") or {}
        if not isinstance(projects, dict):
            raise ConfigError(f"{cfg_file} reads its projects from {projects!r}: add '{name}' to that table")
        old = projects.get(name)
        entry: dict[str, Any] = dict(old) if isinstance(old, dict) else {"path": old or stored_path}
        known = ""
        if old:
            known = expand(str(entry.setdefault("path", stored_path)), sp.root)
        elif name in sp.projects:
            known = sp.projects[name].root
        if known and os.path.realpath(known) != os.path.realpath(abs_proj):
            raise ConfigError(
                f"Project '{name}' is already registered at {known}: pass another name with `--name`, "
                f"or edit {cfg_file} if the project moved"
            )
        all_aliases = list(entry.get("aliases") or ())
        new_aliases = [a.strip() for a in (aliases or ()) if a.strip() and a.strip() not in all_aliases]
        others: dict[str, Iterable[str]] = {n: p.aliases for n, p in sp.projects.items()}
        for n, val in projects.items():
            others[str(n)] = [str(a) for a in (val.get("aliases") or ())] if isinstance(val, dict) else ()
        others.pop(name, None)
        holders = _word_holders(others)
        if not known:
            _check_project_name(name)
        bad_alias = next((a for a in new_aliases if re.search(r"[/:]", a)), "")
        if bad_alias:
            raise ConfigError(f"Alias {bad_alias!r} must not contain '/' or ':'")
        for word, option in [*([] if known else [(name, "--name")]), *((a, "--alias") for a in new_aliases)]:
            held = holders.get(word.lower())
            if held:
                holder, use = next(iter(held.items()))
                raise ConfigError(
                    f"'{word}' is already {'the name' if use == 'name' else 'an alias'} of project '{holder}' "
                    f"in vault '{sp.name}': choose another one with `{option}`"
                )
        all_aliases += new_aliases
        if all_aliases:
            entry["aliases"] = all_aliases
        domains = list(entry.get("domains") or ([entry["domain"]] if entry.get("domain") else ()))
        if domain.strip() and domain.strip() not in domains:
            if domains:
                entry.pop("domain", None)
                entry["domains"] = [*domains, domain.strip()]
            else:
                entry["domain"] = domain.strip()
        projects[name] = entry if len(entry) > 1 else entry["path"]
        cur["projects"] = projects

        pspec = ProjectSpec(name=name, space=sp.name, root=abs_proj, aliases=tuple(all_aliases))
        created = scaffold_project_files(pspec, language=sp.language, shared=sp.shared)
        atomic_write(
            cfg_file,
            json.dumps(cur, ensure_ascii=False, indent=2) + "\n",
            shared=sp.shared,
            private=not sp.shared,
        )
    return {"project": pspec.qualified, "root": abs_proj, "config_path": cfg_file, "created_files": created}


def mount_shared_space(
    ws: Workspace,
    space_name: str,
    space_dir: str,
    *,
    isolated: bool = False,
    apply: bool = True,
) -> dict[str, Any]:
    """Mount a shared laboratory or isolated NDA Vault in personal ``config.json``.

    The entry stores the isolation given by the flag, by the vault's own configuration or by an earlier mount of
    the same directory; joining again never clears it. A name mounted with another path is refused.
    """
    sname = space_name.strip()
    if sname in ("personal", "all"):
        raise ConfigError(f"Invalid shared vault name: {space_name!r}")
    if sname not in ws.shared_spaces and not ID_NAME_RE.fullmatch(sname):
        raise ConfigError(f"Invalid shared vault name: {space_name!r} ({VAULT_NAME_RULE})")
    root = expand(space_dir)
    _require_vault(root, isolated)
    shared_cfg = os.path.join(root, SHARED_CONFIG_REL)
    isolated = isolated or _vault_isolation(shared_cfg) or ws.isolated_space_containing(root) is not None
    if sname in ws.shared_spaces:
        _check_same_mount(sname, ws.shared_spaces[sname].root, root)
    inside = [
        f"personal project '{p.name}' lies inside vault '{sname}' and is ignored once the vault is mounted: "
        f"use it as a project of the vault (`labmemo --space {sname} project add {shlex.quote(p.root)}`)"
        for p in ws.personal.projects.values()
        if is_within(p.root, root) and not ws.is_hidden_for_caller(p.root)
    ]
    plan = {
        "space": sname,
        "root": root,
        "isolated": isolated,
        "personal_config": ws.config_path,
        "shared_config": shared_cfg,
        "applied": apply,
        "write_warnings": [*inside, *(_open_to_others(root) if isolated else [])],
    }
    if not apply:
        return plan

    cfg_dir = os.path.dirname(ws.config_path)
    os.makedirs(cfg_dir, mode=0o700, exist_ok=True)
    with locked_dir(cfg_dir, lock_name=".config.lock", shared=False):
        cur = _read_json_dict(ws.config_path) if os.path.isfile(ws.config_path) else {}
        spaces = cur.get("spaces") or {}
        if isinstance(spaces, dict):
            old = spaces.get(sname)
        elif isinstance(spaces, list):
            old = next((e for e in spaces if isinstance(e, dict) and e.get("name") == sname), None)
        else:
            raise ConfigError(f"{ws.config_path}: 'spaces' must be an object")
        entry: dict[str, Any] = dict(old) if isinstance(old, dict) else {"path": old or root}
        _check_same_mount(sname, expand(str(entry.setdefault("path", root)), cfg_dir), root)
        plan["isolated"] = isolated = isolated or bool(entry.get("isolated"))
        if isolated:
            entry["isolated"] = True
        if isinstance(spaces, dict):
            spaces[sname] = entry if len(entry) > 1 else entry["path"]
        elif old is None:
            spaces.append({"name": sname, **entry})
        else:
            spaces[spaces.index(old)] = entry
        cur["spaces"] = spaces
        atomic_write(ws.config_path, json.dumps(cur, ensure_ascii=False, indent=2) + "\n", private=True)
    plan["write_warnings"] = [*inside, *(_open_to_others(root) if isolated else [])]
    return plan


def _require_vault(root: str, isolated: bool) -> None:
    if not os.path.isfile(os.path.join(root, SHARED_CONFIG_REL)):
        raise ConfigError(
            f"{root} is no labmemo vault: it has no readable {SHARED_CONFIG_REL}. Its maintainer creates one with "
            f"`labmemo init --shared {shlex.quote(root)}{' --isolated' if isolated else ''}`"
        )


def _check_same_mount(name: str, mounted: str, root: str) -> None:
    if os.path.realpath(mounted) != os.path.realpath(root):
        raise ConfigError(
            f"Vault name '{name}' is already mounted from {mounted}: join {root} under another name with `--name`"
        )


def join_shared_vault(
    space_dir: str,
    *,
    config_path: str | None = None,
    name: str = "",
    isolated: bool = False,
    language: str = "en",
    user: str = "",
    apply: bool = True,
) -> dict[str, Any]:
    """1-command onboarding for lab & team members: ensure personal config exists and mount ``space_dir``."""
    root = expand(space_dir)
    if not os.path.isdir(root):
        raise ConfigError(f"Shared vault directory does not exist: {root}")
    _require_vault(root, isolated)
    raw_name = name.strip() or os.path.basename(root.rstrip(os.sep))
    sname = re.sub(r"[^A-Za-z0-9_-]+", "-", raw_name).strip("-")
    if not re.search(r"[A-Za-z0-9]", sname):
        raise ConfigError(f"{raw_name!r} cannot name the vault in record IDs: pass `--name` ({VAULT_NAME_RULE})")
    if apply:
        init_workspace(config_path=config_path, language=language, user=user)
    ws = load_workspace(config_path)
    mounted = mount_shared_space(ws, sname, root, isolated=isolated, apply=apply)
    return {
        **mounted,
        "next_step": "labmemo setup all --apply",
    }


# --- Client hook & custom skill synchronization (`claude`, `codex`, `agy`, `all`) -------------------
def _discover_custom_skills(ws: Workspace) -> tuple[dict[str, str], dict[str, list[str]]]:
    """The custom skills to link (name -> directory), and a note for each skill left out by its skills directory.

    A skill of a shared vault whose directory or SKILL.md resolves outside that vault, or inside an isolated vault
    below it, is left out. A personal skills directory may link anywhere.
    """
    found: dict[str, str] = {}
    outside: dict[str, list[str]] = {}
    seen_names: set[str] = {"labmemo"}
    for root in ws.all_skills_dirs():
        real_root = os.path.realpath(root)
        vault = next(
            (sp for sp in ws.shared_spaces.values() if real_root in map(os.path.realpath, sp.skills_dirs)), None
        )
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for name in entries:
            sdir = os.path.join(root, name)
            skill_md = os.path.join(sdir, "SKILL.md")
            if not os.path.isdir(sdir) or not os.path.isfile(skill_md):
                continue
            escaped = next((p for p in (sdir, skill_md) if vault is not None and not ws.may_index(vault, p)), None)
            if vault is not None and escaped is not None:
                outside.setdefault(root, []).append(
                    f"skill '{name}' of vault '{vault.name}' resolves to {os.path.realpath(escaped)}, outside that vault"
                )
                continue
            if name.startswith(".") or name in seen_names:
                continue
            seen_names.add(name)
            found[name] = os.path.abspath(sdir)
    return found, outside


def setup_client(
    client: str,
    *,
    ws: Workspace | None = None,
    apply: bool = False,
    uninstall: bool = False,
    home_dir: str | None = None,
) -> dict[str, Any]:
    """Preview, install or uninstall the integration of one client or of ``all``.

    Before the first write, a preview reads every file of every client concerned, so an invalid one changes nothing.
    """
    if client != "all" and client not in CLIENTS:
        raise ConfigError(f"Unsupported client: {client!r} (expected claude, codex, agy, or all)")
    clients = CLIENTS if client == "all" else (client,)
    for write in (False, True) if apply else (False,):
        sub_results = [_setup_one_client(c, ws=ws, apply=write, uninstall=uninstall, home_dir=home_dir) for c in clients]
    if client == "all":
        return {
            "client": "all",
            "applied": apply,
            "uninstalled": uninstall,
            "actions": [f"[{r['client']}] {a}" for r in sub_results for a in r["actions"]],
            "backups": [b for r in sub_results for b in r["backups"]],
            "clients": sub_results,
        }

    return sub_results[0]


def _setup_one_client(
    client: str, *, ws: Workspace | None, apply: bool, uninstall: bool, home_dir: str | None
) -> dict[str, Any]:
    home = os.path.abspath(home_dir or os.path.expanduser("~"))
    use_env_dirs = home_dir is None
    skills_dirs = ws.all_skills_dirs() if ws is not None else []
    custom_skills, outside = _discover_custom_skills(ws) if ws is not None and not uninstall else ({}, {})
    not_linked = [f"WARNING: {note}: not linked" for notes in outside.values() for note in notes]

    cmd_str = ""
    if not uninstall:
        cmd_str = _hook_command(client, ws)
        _skill_source_path()  # an incomplete installation fails before any file is written
    actions: list[str] = []
    backups: list[str] = []

    if client == "claude":
        claude_dir = (
            expand(os.environ["CLAUDE_CONFIG_DIR"])
            if (use_env_dirs and os.environ.get("CLAUDE_CONFIG_DIR"))
            else os.path.join(home, ".claude")
        )
        settings_p = os.path.join(claude_dir, "settings.json")
        skills_root = os.path.join(claude_dir, "skills")
        if uninstall:
            changed = _merge_hooks_json(settings_p, {}, backups, apply=apply, options_dir=claude_dir)
            verb = "Remove labmemo hooks and options from" if changed else "Found no labmemo hooks in"
            actions.append(f"{verb} {settings_p}")
            actions.extend(_sync_skills_dir(skills_root, {}, apply=apply, uninstall=True))
        else:
            hook_spec = {
                "SessionStart": [
                    {"matcher": "startup|clear|compact|resume", "hooks": [{"type": "command", "command": cmd_str}]}
                ],
                "UserPromptSubmit": [{"hooks": [{"type": "command", "command": cmd_str}]}],
                "PreToolUse": [
                    {
                        "matcher": "Bash|Edit|Write|MultiEdit|NotebookEdit",
                        "hooks": [{"type": "command", "command": cmd_str}],
                    }
                ],
            }
            _merge_hooks_json(settings_p, hook_spec, backups, apply=apply, options_dir=claude_dir)
            actions.append(f"Configure 3 passive hook events + AGENTS.md loading in {settings_p}")
            actions.extend(_plan_or_sync_skills_dir(skills_root, custom_skills, skills_dirs, apply=apply))
            actions.extend(not_linked)

    elif client == "codex":
        codex_dir = (
            expand(os.environ["CODEX_HOME"])
            if (use_env_dirs and os.environ.get("CODEX_HOME"))
            else os.path.join(home, ".codex")
        )
        hooks_p = os.path.join(codex_dir, "hooks.json")
        toml_p = os.path.join(codex_dir, "config.toml")
        skills_root = os.path.join(home, ".agents", "skills")
        if uninstall:
            changed = _merge_hooks_json(hooks_p, {}, backups, apply=apply)
            actions.append(f"{'Remove labmemo hooks from' if changed else 'Found no labmemo hooks in'} {hooks_p}")
            actions.extend(_sync_skills_dir(skills_root, {}, apply=apply, uninstall=True))
            actions.extend(_remove_old_codex_skill(codex_dir, skills_root, apply=apply))
        else:
            hook_spec = {
                "SessionStart": [
                    {
                        "matcher": "startup|clear|compact|resume",
                        "hooks": [{"type": "command", "command": cmd_str, "additionalContextLimit": 4000}],
                    }
                ],
                "UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": cmd_str, "additionalContextLimit": 4000}]}
                ],
                "PreToolUse": [
                    {"matcher": "Bash|exec_command|apply_patch", "hooks": [{"type": "command", "command": cmd_str}]}
                ],
            }
            activation = _codex_activation_note(toml_p)
            _merge_hooks_json(hooks_p, hook_spec, backups, apply=apply)
            actions.append(f"Configure 3 passive hook events in {hooks_p}")
            actions.append(activation)
            actions.extend(_plan_or_sync_skills_dir(skills_root, custom_skills, skills_dirs, apply=apply))
            actions.extend(_remove_old_codex_skill(codex_dir, skills_root, apply=apply))
            actions.extend(not_linked)

    elif client == "agy":
        agy_cfg_dir = (
            expand(os.environ["GEMINI_CONFIG_DIR"])
            if (use_env_dirs and os.environ.get("GEMINI_CONFIG_DIR"))
            else os.path.join(home, ".gemini", "config")
        )
        hooks_p = os.path.join(agy_cfg_dir, "hooks.json")
        skills_json_p = os.path.join(agy_cfg_dir, "skills.json")
        skills_root = os.path.join(agy_cfg_dir, "skills")
        if uninstall:
            changed = _merge_agy_hooks_json(hooks_p, {}, backups, apply=apply)
            actions.append(f"{'Remove labmemo hooks from' if changed else 'Found no labmemo hooks in'} {hooks_p}")
            changed = _sync_agy_skills_json(skills_json_p, [], backups, apply=apply)
            verb = "Remove labmemo-registered skill dirs from" if changed else "Found no labmemo-registered skill dirs in"
            actions.append(f"{verb} {skills_json_p}")
            actions.extend(_sync_skills_dir(skills_root, {}, apply=apply, uninstall=True))
        else:
            agy_group = {
                "SessionStart": [{"type": "command", "command": cmd_str, "timeout": 10}],
                "PreInvocation": [{"type": "command", "command": cmd_str, "timeout": 10}],
                "PreToolUse": [
                    {
                        "matcher": AGY_WRITE_TOOL_MATCHER,
                        "hooks": [{"type": "command", "command": cmd_str, "timeout": 10}],
                    }
                ],
            }
            _merge_agy_hooks_json(hooks_p, agy_group, backups, apply=apply)
            actions.append(f"Configure 'labmemo' hook group (SessionStart, PreInvocation, PreToolUse) in {hooks_p}")
            closed_dirs = [d for d in skills_dirs if d not in outside]  # agy reads every skill of a registered directory
            changed = _sync_agy_skills_json(skills_json_p, closed_dirs, backups, apply=apply)
            if closed_dirs or changed:
                actions.append(f"Register {len(closed_dirs)} custom skill dir(s) in {skills_json_p}")
            actions.extend(
                f"WARNING: {d} is not registered: {'; '.join(notes)}. Fix or remove it, then rerun setup"
                for d, notes in outside.items()
            )
            actions.extend(_sync_skills_dir(skills_root, {}, apply=apply))

    actions.extend(f"Saved the content from before this change as {bak}" for bak in backups)
    return {
        "client": client,
        "applied": apply,
        "uninstalled": uninstall,
        "actions": actions,
        "backups": backups,
    }


def _hook_command(client: str, ws: Workspace | None) -> str:
    """The command a client runs: this code, by absolute path, with a non-default configuration named in it."""
    argv = _own_launch_argv()
    if ws is not None and os.path.realpath(ws.config_path) != os.path.realpath(expand(DEFAULT_CONFIG)):
        if not os.path.isfile(ws.config_path):
            raise ConfigError(f"Configuration file not found: {ws.config_path}")
        argv += ["--config", ws.config_path]
    return shlex.join([*argv, "hook", client])


def _own_launch_argv() -> list[str]:
    """How a client, which has neither this shell's ``PATH`` nor its ``PYTHONPATH``, starts the code running now.

    In order: the console script being run; this interpreter's installation (its script beside the interpreter, else
    ``python -P -m labmemo``, where ``-P`` keeps modules of the session's directory from being imported); the launcher
    of a source tree or plugin; ``labmemo`` on ``PATH``.
    """
    here = os.path.dirname(os.path.realpath(__file__))
    running = shutil.which(sys.argv[0]) if os.path.basename(sys.argv[0]) == "labmemo" else None
    if running:
        return [os.path.abspath(running)]
    if _installed_for_interpreter(here):
        script = os.path.join(os.path.dirname(sys.executable), "labmemo")
        if os.access(script, os.X_OK) and os.path.realpath(script) in map(os.path.realpath, _own_installed_files()):
            return [script]
        return [sys.executable, "-P", "-m", "labmemo"]
    launcher = os.path.join(os.path.dirname(os.path.dirname(here)), "bin", "labmemo")
    if os.path.basename(os.path.dirname(here)) == "src" and os.access(launcher, os.X_OK):
        return [launcher]
    on_path = shutil.which("labmemo")
    if on_path:
        return [os.path.abspath(on_path)]
    raise ConfigError(
        f"No client can start the labmemo in {here}: install it (`python -m pip install labmemo`), then rerun setup"
    )


def _installed_for_interpreter(package_dir: str) -> bool:
    """Whether this interpreter imports ``package_dir`` as labmemo without any ``PYTHON*`` variable."""
    if not sys.executable:
        return False
    proc = subprocess.run(
        [sys.executable, "-B", "-P", "-c", "import labmemo; print(labmemo.__file__)"],
        env={k: v for k, v in os.environ.items() if not k.startswith("PYTHON")},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    found = proc.stdout.strip()
    return proc.returncode == 0 and os.path.dirname(os.path.realpath(found)) == package_dir


def _is_own_hook(handler: Any) -> bool:
    """Whether a hook handler runs exactly ``labmemo [--config F] [--space S] hook CLIENT``, by script or by
    ``python [-P] -m labmemo``. An option and its value may be one word (``--config=F``)."""
    command = handler.get("command") if isinstance(handler, dict) else None
    if not isinstance(command, str):
        return False
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    if "-P" in argv[1:2]:
        del argv[1]
    if argv[1:3] == ["-m", "labmemo"]:
        rest = argv[3:]
    elif argv and os.path.basename(argv[0]) == "labmemo":
        rest = argv[1:]
    else:
        return False
    while rest and rest[0].split("=", 1)[0] in ("--config", "--space"):
        rest = rest[1 if "=" in rest[0] else 2 :]
    return len(rest) == 2 and rest[0] == "hook" and rest[1] in CLIENTS


def _without_own_hooks(events: dict[str, Any]) -> dict[str, Any]:
    """Copy of an event map without labmemo's own commands; every other command, matcher and setting stays."""
    out: dict[str, Any] = {}
    for event, entries in events.items():
        if not isinstance(entries, list):
            out[event] = entries
            continue
        kept = []
        for ent in entries:
            inner = ent.get("hooks") if isinstance(ent, dict) else None
            if _is_own_hook(ent):
                continue
            if isinstance(inner, list) and any(_is_own_hook(h) for h in inner):
                others = [h for h in inner if not _is_own_hook(h)]
                if not others:
                    continue
                ent = {**ent, "hooks": others}
            kept.append(ent)
        if kept or not entries:
            out[event] = kept
    return out


def _replace_own_hooks(path: str, events: Any, new_hooks: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    if not isinstance(events, dict):
        raise ConfigError(f"{path}: hooks must be a JSON object")
    out = _without_own_hooks(events)
    for event, entries in new_hooks.items():
        kept = out.get(event, [])
        if not isinstance(kept, list):
            raise ConfigError(f"{path}: hooks for {event} must be a JSON array")
        out[event] = [*kept, *entries]
    return out


def _read_client_json(path: str) -> dict[str, Any]:
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        return {}
    return _read_json_dict(path)


def _write_client_json(path: str, data: dict[str, Any], backups: list[str], *, has_own: bool) -> None:
    """Write a client configuration file. A file that holds nothing of labmemo yet (not ``has_own``) is first copied to
    ``<path>.bak``, or to the next free ``<path>.<n>.bak`` when an earlier backup has another content."""
    if os.path.isfile(path) and not has_own:
        bak, n = path + ".bak", 1
        while os.path.lexists(bak) and _file_sha256(bak) != _file_sha256(path):
            n += 1
            bak = f"{path}.{n}.bak"
        if not os.path.lexists(bak):
            shutil.copy2(path, bak)
            backups.append(bak)
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", mode=0o600)


def _save_manifest(directory: str, manifest: dict[str, Any]) -> None:
    """Store what setup wrote into ``directory``; an empty manifest is removed."""
    path = os.path.join(directory, MANAGED_SKILLS_MANIFEST)
    kept = {k: v for k, v in manifest.items() if v}
    if kept == _read_client_json(path):
        return
    if kept:
        atomic_write(path, json.dumps(kept, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    else:
        os.unlink(path)


def _merge_hooks_json(
    path: str,
    new_hooks: dict[str, list[dict[str, Any]]],
    backups: list[str],
    *,
    apply: bool,
    options_dir: str = "",
) -> bool:
    """Replace labmemo's own hooks in ``path`` with ``new_hooks`` (none: uninstall) and return whether it changes.

    ``options_dir`` (Claude Code) also sets the AGENTS.md loading option, or restores its earlier value.
    """
    before = _read_client_json(path)
    data = copy.deepcopy(before)
    old_hooks = data.get("hooks") or {}
    hooks = _replace_own_hooks(path, old_hooks, new_hooks)
    if hooks:
        data["hooks"] = hooks
    elif before.get("hooks"):
        del data["hooks"]
    manifest: dict[str, Any] = {}
    if options_dir:
        manifest = _read_client_json(os.path.join(options_dir, MANAGED_SKILLS_MANIFEST))
        _merge_agents_md_option(data, manifest, enable=bool(new_hooks))
    if apply:
        if data != before:
            _write_client_json(path, data, backups, has_own=_without_own_hooks(old_hooks) != old_hooks)
        if options_dir:
            _save_manifest(options_dir, manifest)
    return data != before


def _merge_agents_md_option(data: dict[str, Any], manifest: dict[str, Any], *, enable: bool) -> None:
    keys = ("pluginConfigs", "agents-md@builtin", "options")
    if enable:
        node = data
        for key in keys:
            if node.get(key) is None:
                node[key] = {}
            node = node[key]
            if not isinstance(node, dict):
                raise ConfigError(f"Claude Code settings: {key} must be a JSON object")
        if node.get("instructionFiles") != CLAUDE_INSTRUCTION_FILES:
            manifest["instruction_files"] = {"previous": node.get("instructionFiles")}
            node["instructionFiles"] = CLAUDE_INSTRUCTION_FILES
        return
    record = manifest.pop("instruction_files", None)
    if not record:
        return
    nodes = [data]
    for key in keys:
        nodes.append(nodes[-1].get(key) or {})
    if nodes[-1].get("instructionFiles") != CLAUDE_INSTRUCTION_FILES:
        return
    if record["previous"] is not None:
        nodes[-1]["instructionFiles"] = record["previous"]
        return
    del nodes[-1]["instructionFiles"]
    for parent, key, node in reversed(list(zip(nodes, keys, nodes[1:]))):
        if not node:
            del parent[key]


def _merge_agy_hooks_json(
    path: str, new_hooks: dict[str, list[dict[str, Any]]], backups: list[str], *, apply: bool
) -> bool:
    """Same as :func:`_merge_hooks_json` for the ``labmemo`` group of Antigravity; its ``enabled`` flag stays."""
    before = _read_client_json(path)
    data = dict(before)
    old_group = before.get("labmemo") or {}
    group = _replace_own_hooks(path, old_group, new_hooks)
    if group == old_group:
        return False
    if any(isinstance(v, list) for v in group.values()):
        data["labmemo"] = group
    else:
        del data["labmemo"]
    if apply:
        _write_client_json(path, data, backups, has_own=_without_own_hooks(old_group) != old_group)
    return True


def _sync_agy_skills_json(path: str, skills_dirs: list[str], backups: list[str], *, apply: bool) -> bool:
    """Register ``skills_dirs`` and drop the entries that an earlier setup registered and that are not among them."""
    before = _read_client_json(path)
    cfg_dir = os.path.dirname(path)
    manifest = _read_client_json(os.path.join(cfg_dir, MANAGED_SKILLS_MANIFEST))
    wanted = [os.path.abspath(d) for d in skills_dirs]
    recorded = [p for p in manifest.get("skill_entries") or () if isinstance(p, str)]
    stale = [{"path": p} for p in recorded if p not in wanted]
    old_entries = list(before.get("entries") or [])
    entries = [e for e in old_entries if e not in stale]
    recorded = [p for p in recorded if p in wanted and {"path": p} in entries]
    present = {
        os.path.realpath(expand(e["path"])) for e in entries if isinstance(e, dict) and isinstance(e.get("path"), str)
    }
    for sdir in wanted:
        if os.path.realpath(sdir) not in present:
            entries.append({"path": sdir})
            recorded.append(sdir)
            present.add(os.path.realpath(sdir))
    if apply:
        if entries != old_entries:
            _write_client_json(path, {**before, "entries": entries}, backups, has_own=bool(manifest.get("skill_entries")))
        _save_manifest(cfg_dir, {**manifest, "skill_entries": recorded})
    return entries != old_entries


def _codex_activation_note(toml_path: str) -> str:
    """How Codex will treat the hooks: on by default, off with ``features.hooks`` (old name ``codex_hooks``) = false."""
    import tomllib

    data: dict[str, Any] = {}
    if os.path.isfile(toml_path):
        try:
            with open(toml_path, "rb") as fh:
                data = tomllib.load(fh)
        except ValueError as exc:
            raise ConfigError(f"{toml_path}: invalid TOML ({exc})") from exc
    features = data.get("features")
    if isinstance(features, dict):
        for key in ("hooks", "codex_hooks"):
            if key in features:
                if features[key] is False:
                    return f"WARNING: hooks stay off until `features.{key} = false` is removed from {toml_path}"
                break
    return "Codex runs new or changed hooks only after you trust them: open `/hooks` in Codex"


def _plan_or_sync_skills_dir(
    skills_root: str,
    custom_skills: dict[str, str],
    skills_dirs: list[str],
    *,
    apply: bool,
) -> list[str]:
    if os.path.islink(skills_root):
        real_target = os.path.realpath(skills_root)
        if any(os.path.realpath(d) == real_target for d in skills_dirs):
            return [f"Skills directory {skills_root} already links to {real_target} (kept intact)"]
    return _sync_skills_dir(skills_root, custom_skills, apply=apply)


def _sync_skills_dir(
    skills_root: str,
    custom_skills: dict[str, str],
    *,
    apply: bool,
    uninstall: bool = False,
) -> list[str]:
    """Bring labmemo's skill file and custom skill links in ``skills_root`` to the wanted set.

    The manifest in ``skills_root`` lists each installed file (hash) and link (target). Only an entry that still
    matches it is replaced or removed.
    """
    manifest = _read_client_json(os.path.join(skills_root, MANAGED_SKILLS_MANIFEST))
    skill_dst = os.path.join(skills_root, "labmemo", "SKILL.md")
    notes = [(_remove_skill if uninstall else _install_skill)(skill_dst, manifest, apply=apply)]

    recorded = manifest.get("managed_symlinks")
    links: dict[str, str] = dict(recorded) if isinstance(recorded, dict) else {}
    removed: set[str] = set()
    for name, target in list(links.items()):
        dst = os.path.join(skills_root, name)
        intact = os.path.islink(dst) and os.readlink(dst) == target
        if intact and custom_skills.get(name) == target:
            continue
        if intact:
            removed.add(name)
            if apply:
                os.unlink(dst)
        del links[name]

    skipped = 0
    for name, target in custom_skills.items():
        dst = os.path.join(skills_root, name)
        if name in links:
            continue
        if os.path.lexists(dst) and name not in removed:
            skipped += 1
            continue
        links[name] = target
        if apply:
            os.makedirs(skills_root, mode=0o755, exist_ok=True)
            os.symlink(target, dst)

    if apply:
        _save_manifest(skills_root, {**manifest, "managed_symlinks": links})
    if custom_skills:
        msg = f"Sync {len(links)} custom skill symlink(s) into {skills_root}"
        if skipped:
            msg += f" ({skipped} existing user skill(s) left untouched)"
        notes.append(msg)
    stale = removed - set(links)
    if stale:
        notes.append(f"Remove {len(stale)} custom skill symlink(s) from {skills_root}: {', '.join(sorted(stale))}")
    return notes


def _file_sha256(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _install_skill(dst: str, manifest: dict[str, Any], *, apply: bool) -> str:
    if os.path.islink(dst) or os.path.islink(os.path.dirname(dst)):
        return f"Keep the linked labmemo skill {dst}"
    source = _skill_source_path()
    new, cur = _file_sha256(source), _file_sha256(dst)
    if cur and cur not in (new, manifest.get("skill_sha256"), *RELEASED_SKILL_SHA256):
        return (
            f"WARNING: kept {dst}, which labmemo did not install or which was edited since: "
            "move it away and rerun setup to get the current labmemo skill"
        )
    if apply:
        if cur != new:
            with open(source, encoding="utf-8") as fh:
                atomic_write(dst, fh.read())
        manifest["skill_sha256"] = new
    return f"Install labmemo skill to {dst}"


def _remove_skill(dst: str, manifest: dict[str, Any], *, apply: bool) -> str:
    recorded = manifest.get("skill_sha256")
    if not recorded:
        if _is_released_skill(dst):
            recorded = _file_sha256(dst)
        elif os.path.isfile(dst):
            return f"Keep {dst}: labmemo did not install it, or it was edited since"
        else:
            return f"Found no installed labmemo skill at {dst}"
    if apply:
        manifest.pop("skill_sha256", None)
    if os.path.islink(dst) or _file_sha256(dst) != recorded:
        return f"Keep {dst}: it changed since labmemo installed it"
    if apply:
        os.unlink(dst)
        if not os.listdir(os.path.dirname(dst)):
            os.rmdir(os.path.dirname(dst))
    return f"Remove labmemo skill {dst}"


def _is_released_skill(path: str) -> bool:
    """Whether ``path`` is an unmodified SKILL.md of 0.1, which kept no manifest. Not below a linked skills directory,
    which may belong to others."""
    skill_dir = os.path.dirname(path)
    linked = any(map(os.path.islink, (path, skill_dir, os.path.dirname(skill_dir))))
    return not linked and _file_sha256(path) in RELEASED_SKILL_SHA256


def _remove_old_codex_skill(codex_dir: str, skills_root: str, *, apply: bool) -> list[str]:
    """Remove the skill that 0.1 installed below the Codex directory, where this version installs none."""
    old = os.path.join(codex_dir, "skills", "labmemo", "SKILL.md")
    if not os.path.isfile(old) or is_within(old, skills_root):
        return []
    if _is_released_skill(old):
        return [_remove_skill(old, {}, apply=apply)]
    return [f"WARNING: kept {old}: it is not an unmodified skill of labmemo 0.1; remove it yourself if it is outdated"]


# --- Diagnostics & integrity verification (`labmemo check`) -----------------------------------------
def check_workspace(
    ws: Workspace,
    *,
    tidy: bool = False,
    space: str | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    tidy_report: dict[str, Any] = {}
    pending_inbox: dict[str, int] = {}

    if not os.path.isfile(ws.config_path) and not ws.personal.projects and not ws.shared_spaces:
        errors.append(f"Configuration file not found: {ws.config_path} (run `labmemo init` or `labmemo join <DIR>`)")

    vis_spaces = ws.visible_spaces(space)
    out_of_view = {w for sp in ws.shared_spaces.values() if sp not in vis_spaces for w in sp.warnings}
    warnings = [w for w in ws.warnings if w not in out_of_view]
    if ws.personal not in vis_spaces:
        warnings = [w for w in warnings if not w.startswith(f"{ws.config_path}:")]
    warnings = [*_vaults_out_of_view(ws, vis_spaces), *warnings]
    for sp in vis_spaces:
        if sp.isolated and not ws.is_hidden_for_caller(sp.root):
            warnings.extend(_open_to_others(sp.root))
        if sp.shared and not os.path.isdir(sp.root):
            errors.append(f"Shared vault '{sp.name}' root directory is missing: {sp.root}")
        if sp.shared and os.path.isdir(sp.inbox_dir):
            cnt = len(pending_proposals(sp))
            if cnt > 0:
                pending_inbox[sp.name] = cnt
        shown = [p for p in sp.projects.values() if not ws.is_hidden_for_caller(p.root)]
        for word, held in _word_holders({p.name: p.aliases for p in shown}).items():
            if len(held) > 1:
                uses = ", ".join(f"{use} of '{holder}'" for holder, use in held.items())
                warnings.append(
                    f"'{word}' stands for more than one project in vault '{sp.name}' ({uses}): edit {sp.config_path}"
                )
        for proj in shown:
            if not os.path.isdir(proj.root):
                errors.append(f"Project '{proj.qualified}' root directory is missing: {proj.root}")
            elif not os.path.isfile(proj.status_path):
                warnings.append(f"Project '{proj.qualified}' has no status file: {proj.status_path}")

    with MemoDB(ws) as db:
        sync_stats = db.refresh(space=space)
        if tidy:
            tidy_report = tidy_workspace(ws, db, space=space)
            warnings.extend(f"check --tidy: {msg}" for msg in tidy_report["skipped"])
            warnings.extend(tidy_report["shelf_failures"])
        graph = db.integrity_check(space=space)
        rec_count, edge_count = db.total_counts(space=space)
        hidden_ids = _ids_hidden_from_caller(ws, db, space)

    for kind in ("undecodable_files", "duplicate_ids", "stale_premises", "superseded_citations", "broken_rule_paths"):
        warnings.extend(w for w in graph[kind] if not any(rid in w for rid in hidden_ids))

    vault_dbs = {sp.name: ws.space_db_path(sp.name) for sp in vis_spaces}
    return {
        "ok": len(errors) == 0,
        "index_path": ws.index_db_path(),
        "vault_dbs": vault_dbs,
        "records": rec_count,
        "edges": edge_count,
        "pending_proposals": pending_inbox,
        "sync": sync_stats,
        "errors": errors,
        "warnings": warnings,
        "tidy": tidy_report,
    }


def _vaults_out_of_view(ws: Workspace, visible: list[Space]) -> list[str]:
    """One line, with the name and the reason only, for each mounted vault that an abnormal state keeps out of view.

    A vault isolated with ``true``, by its configuration or by its mount entry, is never named in another session.
    """
    raw = _read_json_dict(ws.config_path) if os.path.isfile(ws.config_path) else {}
    spaces = raw.get("spaces") or {}
    entries = spaces if isinstance(spaces, dict) else {e.get("name"): e for e in spaces if isinstance(e, dict)}
    lines = []
    for sp in ws.shared_spaces.values():
        if sp in visible or ws.is_hidden_for_caller(sp.root):
            continue
        entry = entries.get(sp.name)
        reason = _abnormal_state(sp, entry.get("isolated", False) if isinstance(entry, dict) else False)
        if reason:
            lines.append(f"vault '{sp.name}' is out of view: {reason}")
    return lines


def _abnormal_state(sp: Space, mounted_as_isolated: Any) -> str:
    if mounted_as_isolated is True:
        return ""
    if not os.path.isdir(sp.root):
        return "its directory is missing"
    if not os.path.isfile(sp.config_path):
        return "its configuration is missing, so it counts as isolated"
    try:
        stored = _read_json_dict(sp.config_path).get("isolated", False)
    except ConfigError:
        return "its configuration cannot be read, so it counts as isolated"
    if stored is True:
        return ""
    for value, place in ((stored, "configuration"), (mounted_as_isolated, "mount entry")):
        if value is not False:
            return f"'isolated' in its {place} is neither true nor false, so it counts as isolated"
    return ""


def _ids_hidden_from_caller(ws: Workspace, db: MemoDB, space: str | None) -> set[str]:
    """IDs of the indexed records whose file is hidden from a worker caller."""
    if not ws.is_worker:
        return set()
    return {
        row["id"]
        for _, conn in db._visible_conns(space)
        for row in conn.execute("SELECT id, path FROM records")
        if ws.is_hidden_for_caller(row["path"])
    }
