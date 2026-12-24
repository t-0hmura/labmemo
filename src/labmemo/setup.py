"""Vault initialization, 1-command `join`, project registration, 3-client hook/skill sync, and `check`."""

from __future__ import annotations

import json
import os
import re
import shutil
from typing import Any

from .config import (
    DEFAULT_CONFIG,
    SHARED_CONFIG_REL,
    ConfigError,
    ProjectSpec,
    Space,
    Workspace,
    atomic_write,
    default_user,
    expand,
    is_within,
    load_workspace,
    locked_dir,
    makedirs_for,
)
from .db import MemoDB
from .writer import scaffold_project_files, tidy_workspace

AGY_WRITE_TOOL_MATCHER = (
    "write_file|write_to_file|create_file|edit_file|replace_file_content|"
    "multi_replace_file_content|str_replace_editor|run_command"
)
MANAGED_SKILLS_MANIFEST = ".labmemo-managed.json"


def _skill_source_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    repo_cand = os.path.abspath(os.path.join(here, "..", "..", "skills", "labmemo", "SKILL.md"))
    if os.path.isfile(repo_cand):
        return repo_cand
    import sys as _sys

    return os.path.join(_sys.prefix, "share", "labmemo", "skill", "labmemo", "SKILL.md")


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
        makedirs_for(os.path.dirname(cfg_file), shared=True)
        makedirs_for(os.path.join(root, "skills"), shared=True)
        makedirs_for(os.path.join(root, "bookshelf"), shared=True)
        makedirs_for(os.path.join(root, "knowledge"), shared=True)
        makedirs_for(os.path.join(root, "inbox"), shared=True, sticky=True)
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
                atomic_write(cfg_file, json.dumps(data, ensure_ascii=False, indent=2) + "\n", shared=True)
        return {"shared": True, "isolated": isolated, "root": root, "config_path": cfg_file}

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
    if not os.path.isfile(cfg_file):
        data = {
            "user": user.strip() or default_user(),
            "language": lang,
            "projects": {},
            "bookshelves": [def_bs],
            "knowledge": [def_kn],
        }
        with locked_dir(parent, lock_name=".config.lock", shared=False):
            atomic_write(cfg_file, json.dumps(data, ensure_ascii=False, indent=2) + "\n", private=True)
    return {"shared": False, "config_path": cfg_file}


def register_project_in_config(
    sp: Space,
    name: str,
    raw_dir: str,
    *,
    aliases: list[str] | None = None,
    domain: str = "",
) -> dict[str, Any]:
    """Locked atomic update of ``config.json`` to add a project (uses relative paths in shared vaults)."""
    cfg_file = sp.config_path
    cfg_dir = os.path.dirname(cfg_file)
    makedirs_for(cfg_dir, shared=sp.shared)

    abs_proj = expand(raw_dir, sp.root if sp.shared else None)
    if sp.shared:
        if not is_within(abs_proj, sp.root):
            raise ConfigError(f"Shared project '{abs_proj}' must reside inside shared vault root '{sp.root}'")
        stored_path = os.path.relpath(abs_proj, sp.root).replace(os.sep, "/")
    else:
        stored_path = abs_proj

    with locked_dir(cfg_dir, lock_name=".config.lock", shared=sp.shared):
        cur: dict[str, Any] = {}
        if os.path.isfile(cfg_file):
            with open(cfg_file, encoding="utf-8") as fh:
                cur = json.load(fh)
        if not isinstance(cur.get("projects"), dict):
            cur["projects"] = {}
        clean_aliases = [a.strip() for a in (aliases or ()) if a.strip()]
        if clean_aliases or domain:
            entry: dict[str, Any] = {"path": stored_path}
            if clean_aliases:
                entry["aliases"] = clean_aliases
            if domain:
                entry["domain"] = domain.strip()
            cur["projects"][name] = entry
        else:
            cur["projects"][name] = stored_path
        atomic_write(
            cfg_file,
            json.dumps(cur, ensure_ascii=False, indent=2) + "\n",
            shared=sp.shared,
            private=not sp.shared,
        )

    pspec = ProjectSpec(name=name, space=sp.name, root=abs_proj, aliases=tuple(clean_aliases))
    created = scaffold_project_files(pspec, language=sp.language, shared=sp.shared)
    return {"project": pspec.qualified, "root": abs_proj, "config_path": cfg_file, "created_files": created}


def mount_shared_space(
    ws: Workspace,
    space_name: str,
    space_dir: str,
    *,
    isolated: bool = False,
    apply: bool = True,
) -> dict[str, Any]:
    """Mount a shared laboratory or isolated NDA Vault in personal ``config.json``."""
    sname = space_name.strip()
    if not sname or sname in ("personal", "all") or "/" in sname:
        raise ConfigError(f"Invalid shared vault name: {space_name!r}")
    root = expand(space_dir)
    shared_cfg = os.path.join(root, SHARED_CONFIG_REL)
    plan = {
        "space": sname,
        "root": root,
        "isolated": isolated,
        "personal_config": ws.config_path,
        "shared_config": shared_cfg,
        "applied": apply,
    }
    if not apply:
        return plan

    # Only initialize shared directory metadata if missing AND directory is writable by caller
    if not os.path.isfile(shared_cfg) and (not os.path.exists(root) or os.access(root, os.W_OK)):
        init_workspace(shared_dir=root, language=ws.language, isolated=isolated)

    cfg_dir = os.path.dirname(ws.config_path)
    os.makedirs(cfg_dir, mode=0o700, exist_ok=True)
    with locked_dir(cfg_dir, lock_name=".config.lock", shared=False):
        cur: dict[str, Any] = {}
        if os.path.isfile(ws.config_path):
            with open(ws.config_path, encoding="utf-8") as fh:
                cur = json.load(fh)
        if not isinstance(cur.get("spaces"), dict):
            cur["spaces"] = {}
        cur["spaces"][sname] = {"path": root, "isolated": True} if isolated else root
        atomic_write(ws.config_path, json.dumps(cur, ensure_ascii=False, indent=2) + "\n", private=True)
    return plan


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
    raw_name = name.strip() or os.path.basename(root.rstrip(os.sep))
    sname = re.sub(r"[^A-Za-z0-9_-]+", "-", raw_name).strip("-") or "lab"
    if apply:
        init_workspace(config_path=config_path, language=language, user=user)
    ws = load_workspace(config_path)
    mounted = mount_shared_space(ws, sname, root, isolated=isolated, apply=apply)
    return {
        **mounted,
        "next_step": "labmemo setup all --apply",
    }


# --- Client hook & custom skill synchronization (`claude`, `codex`, `agy`, `all`) -------------------
def _discover_custom_skills(skills_dirs: list[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    seen_names: set[str] = {"labmemo"}
    for root in skills_dirs:
        if not os.path.isdir(root):
            continue
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for name in entries:
            if name.startswith(".") or name in seen_names:
                continue
            sdir = os.path.join(root, name)
            if os.path.isdir(sdir) and os.path.isfile(os.path.join(sdir, "SKILL.md")):
                seen_names.add(name)
                found.append((name, os.path.abspath(sdir)))
    return found


def setup_client(
    client: str,
    *,
    ws: Workspace | None = None,
    apply: bool = False,
    uninstall: bool = False,
    home_dir: str | None = None,
) -> dict[str, Any]:
    if client == "all":
        sub_results = [
            setup_client(c, ws=ws, apply=apply, uninstall=uninstall, home_dir=home_dir)
            for c in ("claude", "codex", "agy")
        ]
        return {
            "client": "all",
            "applied": apply,
            "uninstalled": uninstall,
            "actions": [f"[{r['client']}] {a}" for r in sub_results for a in r["actions"]],
            "backups": [b for r in sub_results for b in r["backups"]],
            "clients": sub_results,
        }

    if client not in ("claude", "codex", "agy"):
        raise ConfigError(f"Unsupported client: {client!r} (expected claude, codex, agy, or all)")

    home = os.path.abspath(home_dir or os.path.expanduser("~"))
    use_env_dirs = home_dir is None
    skills_dirs = ws.all_skills_dirs() if ws is not None else []
    custom_skills = _discover_custom_skills(skills_dirs)

    cmd_str = f"labmemo hook {client}"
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
            actions.append(f"Remove labmemo hooks from {settings_p}")
            actions.append(f"Remove labmemo skill and managed skill symlinks from {skills_root}")
            if apply:
                _merge_hooks_json(settings_p, {}, backups, ensure_claude_agents_md=False)
                _unsync_client_skills_dir(skills_root)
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
            actions.append(f"Configure 3 passive hook events + AGENTS.md loading in {settings_p}")
            actions.extend(_plan_or_sync_skills_dir(skills_root, custom_skills, skills_dirs, apply=apply))
            if apply:
                _merge_hooks_json(settings_p, hook_spec, backups, ensure_claude_agents_md=True)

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
            actions.append(f"Remove labmemo hooks from {hooks_p}")
            actions.append(f"Remove labmemo skill and managed skill symlinks from {skills_root}")
            if apply:
                _merge_hooks_json(hooks_p, {}, backups, ensure_claude_agents_md=False)
                _unsync_client_skills_dir(skills_root)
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
            actions.append(f"Configure 3 passive hook events in {hooks_p}")
            actions.append(f"Ensure `[features] codex_hooks = true` in {toml_p}")
            actions.extend(_plan_or_sync_skills_dir(skills_root, custom_skills, skills_dirs, apply=apply))
            if apply:
                _merge_hooks_json(hooks_p, hook_spec, backups, ensure_claude_agents_md=False)
                _ensure_codex_toml_hooks(toml_p, backups)

    elif client == "agy":
        agy_cfg_dir = (
            expand(os.environ["GEMINI_CONFIG_DIR"])
            if (use_env_dirs and os.environ.get("GEMINI_CONFIG_DIR"))
            else os.path.join(home, ".gemini", "config")
        )
        hooks_p = os.path.join(agy_cfg_dir, "hooks.json")
        skills_json_p = os.path.join(agy_cfg_dir, "skills.json")
        skill_dst = os.path.join(agy_cfg_dir, "skills", "labmemo", "SKILL.md")
        if uninstall:
            actions.append(f"Remove 'labmemo' hook group from {hooks_p}")
            actions.append(f"Remove {skill_dst} and labmemo-registered skill dirs from {skills_json_p}")
            if apply:
                _merge_agy_hooks_json(hooks_p, None, backups)
                _sync_agy_skills_json(skills_json_p, [], backups, uninstall=True, target_dirs=skills_dirs)
                if os.path.isfile(skill_dst):
                    os.unlink(skill_dst)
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
            actions.append(f"Configure 'labmemo' hook group (SessionStart, PreInvocation, PreToolUse) in {hooks_p}")
            actions.append(f"Install labmemo skill to {skill_dst}")
            if skills_dirs:
                actions.append(f"Register {len(skills_dirs)} custom skill dir(s) in {skills_json_p}")
            if apply:
                _merge_agy_hooks_json(hooks_p, agy_group, backups)
                _copy_skill(skill_dst)
                if skills_dirs:
                    _sync_agy_skills_json(skills_json_p, skills_dirs, backups, uninstall=False)

    return {
        "client": client,
        "applied": apply,
        "uninstalled": uninstall,
        "actions": actions,
        "backups": backups,
    }


def _plan_or_sync_skills_dir(
    skills_root: str,
    custom_skills: list[tuple[str, str]],
    skills_dirs: list[str],
    *,
    apply: bool,
) -> list[str]:
    notes: list[str] = []
    if os.path.islink(skills_root):
        real_target = os.path.realpath(skills_root)
        if any(os.path.realpath(d) == real_target for d in skills_dirs):
            notes.append(f"Skills directory {skills_root} already links to {real_target} (kept intact)")
            return notes

    labmemo_dst = os.path.join(skills_root, "labmemo", "SKILL.md")
    notes.append(f"Install labmemo skill to {labmemo_dst}")
    if apply and not os.path.islink(os.path.join(skills_root, "labmemo")):
        _copy_skill(labmemo_dst)

    if not custom_skills:
        return notes

    manifest_p = os.path.join(skills_root, MANAGED_SKILLS_MANIFEST)
    managed: set[str] = set()
    if os.path.isfile(manifest_p):
        try:
            with open(manifest_p, encoding="utf-8") as fh:
                managed = set(json.load(fh).get("managed_symlinks", ()))
        except (OSError, ValueError):
            pass

    allowed_roots = [os.path.realpath(d) for d in skills_dirs]
    linked_count = 0
    skipped_count = 0

    for sname, ssrc in custom_skills:
        dst = os.path.join(skills_root, sname)
        if os.path.islink(dst):
            cur_target = os.path.realpath(dst)
            if cur_target == os.path.realpath(ssrc):
                managed.add(sname)
                linked_count += 1
                continue
            if sname in managed or any(is_within(cur_target, ar) for ar in allowed_roots):
                linked_count += 1
                managed.add(sname)
                if apply:
                    os.unlink(dst)
                    os.symlink(ssrc, dst)
            else:
                skipped_count += 1
        elif os.path.exists(dst):
            skipped_count += 1
        else:
            linked_count += 1
            managed.add(sname)
            if apply:
                os.makedirs(skills_root, mode=0o755, exist_ok=True)
                os.symlink(ssrc, dst)

    if apply and managed:
        os.makedirs(skills_root, mode=0o755, exist_ok=True)
        atomic_write(manifest_p, json.dumps({"managed_symlinks": sorted(managed)}, indent=2) + "\n")

    msg = f"Sync {linked_count} custom skill symlink(s) into {skills_root}"
    if skipped_count:
        msg += f" ({skipped_count} existing user skill(s) left untouched)"
    notes.append(msg)
    return notes


def _unsync_client_skills_dir(skills_root: str) -> None:
    if os.path.islink(skills_root) or not os.path.isdir(skills_root):
        return
    labmemo_dir = os.path.join(skills_root, "labmemo")
    if os.path.isdir(labmemo_dir) and not os.path.islink(labmemo_dir):
        shutil.rmtree(labmemo_dir, ignore_errors=True)
    manifest_p = os.path.join(skills_root, MANAGED_SKILLS_MANIFEST)
    if os.path.isfile(manifest_p):
        try:
            with open(manifest_p, encoding="utf-8") as fh:
                names = json.load(fh).get("managed_symlinks", ())
        except (OSError, ValueError):
            names = ()
        for sname in names:
            p = os.path.join(skills_root, str(sname))
            if os.path.islink(p):
                os.unlink(p)
        os.unlink(manifest_p)


def _merge_hooks_json(
    path: str,
    new_hooks: dict[str, list[dict[str, Any]]],
    backups: list[str],
    *,
    ensure_claude_agents_md: bool = False,
) -> None:
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    data: dict[str, Any] = {}
    if os.path.isfile(path):
        bak = path + ".bak"
        shutil.copy2(path, bak)
        backups.append(bak)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    hooks_obj = data.setdefault("hooks", {})
    for ev_key in list(hooks_obj.keys()):
        entries = hooks_obj.get(ev_key)
        if not isinstance(entries, list):
            continue
        kept = []
        for ent in entries:
            inner = ent.get("hooks") if isinstance(ent, dict) else []
            if any("labmemo" in str(h.get("command", "")) and "hook" in str(h.get("command", "")) for h in (inner or [])):
                continue
            kept.append(ent)
        if kept:
            hooks_obj[ev_key] = kept
        else:
            del hooks_obj[ev_key]

    for ev_key, ev_entries in new_hooks.items():
        hooks_obj.setdefault(ev_key, []).extend(ev_entries)
    if not hooks_obj:
        data.pop("hooks", None)

    if ensure_claude_agents_md:
        data.setdefault("pluginConfigs", {}).setdefault("agents-md@builtin", {}).setdefault("options", {})[
            "instructionFiles"
        ] = "claude-md-and-agents-md"

    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _merge_agy_hooks_json(path: str, agy_group: dict[str, Any] | None, backups: list[str]) -> None:
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    data: dict[str, Any] = {}
    if os.path.isfile(path):
        bak = path + ".bak"
        shutil.copy2(path, bak)
        backups.append(bak)
        with open(path, encoding="utf-8") as fh:
            raw = fh.read().strip()
            if raw:
                data = json.loads(raw)
    if agy_group is None:
        data.pop("labmemo", None)
    else:
        prev = data.get("labmemo")
        merged = dict(agy_group)
        if isinstance(prev, dict) and "enabled" in prev:
            merged = {"enabled": prev["enabled"], **merged}
        data["labmemo"] = merged
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _sync_agy_skills_json(
    path: str,
    skills_dirs: list[str],
    backups: list[str],
    *,
    uninstall: bool = False,
    target_dirs: list[str] | None = None,
) -> None:
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    data: dict[str, Any] = {}
    if os.path.isfile(path):
        bak = path + ".bak"
        shutil.copy2(path, bak)
        backups.append(bak)
        with open(path, encoding="utf-8") as fh:
            raw = fh.read().strip()
            if raw:
                data = json.loads(raw)
    entries = list(data.get("entries") or [])
    if uninstall:
        rm_set = {os.path.realpath(d) for d in (target_dirs or ())}
        entries = [
            e
            for e in entries
            if not (isinstance(e, dict) and isinstance(e.get("path"), str) and os.path.realpath(expand(e["path"])) in rm_set)
        ]
    else:
        existing_real = {
            os.path.realpath(expand(e["path"]))
            for e in entries
            if isinstance(e, dict) and isinstance(e.get("path"), str)
        }
        for sdir in skills_dirs:
            rp = os.path.realpath(sdir)
            if rp not in existing_real:
                entries.append({"path": os.path.abspath(sdir)})
                existing_real.add(rp)
    data["entries"] = entries
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _ensure_codex_toml_hooks(toml_path: str, backups: list[str]) -> None:
    os.makedirs(os.path.dirname(toml_path), mode=0o755, exist_ok=True)
    cur = ""
    if os.path.isfile(toml_path):
        bak = toml_path + ".bak"
        shutil.copy2(toml_path, bak)
        backups.append(bak)
        with open(toml_path, encoding="utf-8") as fh:
            cur = fh.read()
    if "codex_hooks" in cur:
        return
    addition = "\n[features]\ncodex_hooks = true\n" if "[features]" not in cur else ""
    if addition:
        atomic_write(toml_path, cur.rstrip() + addition)
    else:
        updated = cur.replace("[features]", "[features]\ncodex_hooks = true", 1)
        atomic_write(toml_path, updated)


def _copy_skill(dst: str) -> None:
    src = _skill_source_path()
    if not os.path.isfile(src):
        return
    os.makedirs(os.path.dirname(dst), mode=0o755, exist_ok=True)
    shutil.copy2(src, dst)


# --- Diagnostics & integrity verification (`labmemo check`) -----------------------------------------
def check_workspace(
    ws: Workspace,
    *,
    tidy: bool = False,
    space: str | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = list(ws.warnings)
    tidy_report: dict[str, Any] = {}
    pending_inbox: dict[str, int] = {}

    if not os.path.isfile(ws.config_path) and not ws.personal.projects and not ws.shared_spaces:
        errors.append(f"Configuration file not found: {ws.config_path} (run `labmemo init` or `labmemo join <DIR>`)")

    vis_spaces = ws.visible_spaces(space)
    for sp in vis_spaces:
        if sp.shared and not os.path.isdir(sp.root):
            errors.append(f"Shared vault '{sp.name}' root directory is missing: {sp.root}")
        if sp.shared and os.path.isdir(sp.inbox_dir):
            cnt = sum(1 for fn in os.listdir(sp.inbox_dir) if fn.endswith(".md"))
            if cnt > 0:
                pending_inbox[sp.name] = cnt
        for proj in sp.projects.values():
            if not os.path.isdir(proj.root):
                errors.append(f"Project '{proj.qualified}' root directory is missing: {proj.root}")
            elif not os.path.isfile(proj.status_path):
                warnings.append(f"Project '{proj.qualified}' has no status file: {proj.status_path}")

    with MemoDB(ws) as db:
        sync_stats = db.refresh(space=space)
        if tidy:
            tidy_report = tidy_workspace(ws, db, space=space)
            warnings.extend(f"check --tidy: {msg}" for msg in tidy_report["skipped"])
        graph = db.integrity_check(space=space)
        rec_count, edge_count = db.total_counts(space=space)

    warnings.extend(graph["stale_premises"])
    warnings.extend(graph["superseded_citations"])
    warnings.extend(graph["broken_rule_paths"])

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
