"""One-shot client setup (`labmemo setup`) for bundle init, SKILL.md, lightweight hooks, and system-prompt rules."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
import sysconfig
from pathlib import Path
from typing import Any

from .config import (
    BundleConfig,
    ConfigError,
    atomic_write,
    default_bundle_dir,
    expand,
    load_config,
    locked_config,
    save_config,
)
from .okf import OVERFLOW_TARGET_CHARS, OVERFLOW_TRIGGER_CHARS, detect_bundle_language, init_bundle

SUPPORTED_CLIENTS = ("claude", "codex", "agy")
PROMPT_START_MARKER = "<!-- labmemo:start -->"
PROMPT_END_MARKER = "<!-- labmemo:end -->"
_MARKER_BLOCK_RE = re.compile(
    rf"{re.escape(PROMPT_START_MARKER)}.*?{re.escape(PROMPT_END_MARKER)}\n?",
    re.DOTALL,
)
_EXISTING_HOOK_RE = re.compile(r"\blabmemo(?:\.exe)?[\"'`]?\s+hook\b", re.I)
_CLAUDE_INCLUDE_RE = re.compile(r"^\s*@(\S+)\s*$", re.M)

CLAUDE_EDIT_MATCHER = "Edit|Write|MultiEdit|NotebookEdit"
CODEX_EDIT_MATCHER = "apply_patch|edit_file|write_file"
AGY_EDIT_MATCHER = (
    "write_file|write_to_file|create_file|edit_file|"
    "replace_file_content|multi_replace_file_content|str_replace_editor"
)


def render_prompt_block(language: str = "en") -> str:
    if (language or "").lower().startswith("ja"):
        return (
            f"{PROMPT_START_MARKER}\n"
            "## プロジェクト横断メモリ（`labmemo`）\n"
            "- 作業開始時や手法・条件の選択前、過去の決定・文献を確認する前に `labmemo` スキル"
            "（`labmemo status <project>`・`labmemo search \"<語>\"`・`labmemo shelf search \"<語>\"`）で既存の記録と本棚を検索する。\n"
            "- 対話で確認された決定・却下理由・不変の制約・失敗防止ルール、および研究計画・試行内容・分析結果のまとめ"
            "（生データは作業フォルダに置きパスで参照）はそのターン中に `labmemo record` で記録し、"
            f"`projects/<project>/index.md` が {OVERFLOW_TRIGGER_CHARS:,} 字を超えたときは完了分を `log.md` へ移して "
            f"{OVERFLOW_TARGET_CHARS:,} 字以内に整理する。\n"
            f"{PROMPT_END_MARKER}\n"
        )
    return (
        f"{PROMPT_START_MARKER}\n"
        "## Shared Memory (`labmemo`)\n"
        "- Before choosing methods or parameters, editing error-prone files, or answering questions about prior work, "
        "recall cross-project records and literature via the `labmemo` skill "
        "(`labmemo status <project>`, `labmemo search \"<terms>\"`, `labmemo shelf search \"<terms>\"`).\n"
        "- Record dialogue-confirmed decisions, rejections, invariant constraints, recurring failure rules, "
        "and research plans, experimental trial summaries, and analysis results "
        "(keeping raw data in working folders referenced by path) in the same turn with `labmemo record`, "
        f"and when `projects/<project>/index.md` exceeds {OVERFLOW_TRIGGER_CHARS:,} chars, "
        f"move completed details to `log.md` so it fits within {OVERFLOW_TARGET_CHARS:,} chars.\n"
        f"{PROMPT_END_MARKER}\n"
    )


def resolve_hook_binary(explicit_cmd: str = "") -> str:
    if explicit_cmd.strip():
        return explicit_cmd.strip()
    exe_name = "labmemo.exe" if os.name == "nt" else "labmemo"
    cand_dirs: list[Path] = []
    if sys.argv and sys.argv[0]:
        argv0 = Path(sys.argv[0])
        if argv0.name.lower() in ("labmemo", "labmemo.exe", "labmemo-script.py") and argv0.parent.is_dir():
            cand_dirs.append(argv0.parent)
    if sys.executable:
        cand_dirs.append(Path(sys.executable).parent)
    scripts_dir = sysconfig.get_path("scripts")
    if scripts_dir:
        cand_dirs.append(Path(scripts_dir))
    for scheme in ("posix_user", "nt_user"):
        with contextlib.suppress(Exception):
            u_scripts = sysconfig.get_path("scripts", scheme)
            if u_scripts:
                cand_dirs.append(Path(u_scripts))
    prefix_bin: Path | None = None
    for d in cand_dirs:
        cand = d / exe_name
        if cand.is_file():
            prefix_bin = Path(os.path.abspath(str(cand)))
            break
    which_hit = shutil.which("labmemo")
    in_isolated_env = (sys.prefix != getattr(sys, "base_prefix", sys.prefix)) or bool(os.environ.get("CONDA_PREFIX"))
    if prefix_bin is not None:
        same_as_which = False
        if which_hit:
            with contextlib.suppress(OSError):
                same_as_which = os.path.samefile(prefix_bin, which_hit)
        if not in_isolated_env and same_as_which:
            return "labmemo"
        s = str(prefix_bin)
        return f'"{s}"' if " " in s else s
    return "labmemo"


def _client_dirs(home_dir: Path, *, explicit_home: bool) -> dict[str, dict[str, Path]]:
    claude_dir = (
        Path(expand(os.environ["CLAUDE_CONFIG_DIR"]))
        if (not explicit_home and os.environ.get("CLAUDE_CONFIG_DIR"))
        else (home_dir / ".claude")
    )
    codex_dir = (
        Path(expand(os.environ["CODEX_HOME"]))
        if (not explicit_home and os.environ.get("CODEX_HOME"))
        else (home_dir / ".codex")
    )
    gemini_cfg_dir = (
        Path(expand(os.environ["GEMINI_CONFIG_DIR"]))
        if (not explicit_home and os.environ.get("GEMINI_CONFIG_DIR"))
        else (home_dir / ".gemini" / "config")
    )
    return {
        "claude": {
            "detect": claude_dir,
            "skill": claude_dir / "skills" / "labmemo" / "SKILL.md",
            "hooks": claude_dir / "settings.json",
            "prompt": claude_dir / "CLAUDE.md",
        },
        "codex": {
            "detect": codex_dir,
            "detect_alt": home_dir / ".agents",
            "skill": home_dir / ".agents" / "skills" / "labmemo" / "SKILL.md",
            "hooks": codex_dir / "hooks.json",
            "prompt": codex_dir / "AGENTS.md",
        },
        "agy": {
            "detect": home_dir / ".gemini",
            "detect_alt": gemini_cfg_dir,
            "skill": gemini_cfg_dir / "skills" / "labmemo" / "SKILL.md",
            "hooks": gemini_cfg_dir / "hooks.json",
            "prompt": gemini_cfg_dir / "AGENTS.md",
        },
    }


def _select_clients(requested: list[str], dirs: dict[str, dict[str, Path]]) -> list[str]:
    norm: list[str] = []
    for raw in requested:
        for part in raw.split(","):
            tok = part.strip().lower()
            if not tok:
                continue
            if tok == "all":
                return list(SUPPORTED_CLIENTS)
            if tok not in SUPPORTED_CLIENTS:
                raise ConfigError(f"Unsupported client {tok!r}; choose from claude, codex, agy, or all")
            if tok not in norm:
                norm.append(tok)
    if norm:
        return norm
    detected = [
        c
        for c in SUPPORTED_CLIENTS
        if dirs[c]["detect"].exists() or (dirs[c].get("detect_alt") and dirs[c]["detect_alt"].exists())
    ]
    return detected or list(SUPPORTED_CLIENTS)


def _install_skill(src: Path, dest: Path, *, copy_only: bool, dry_run: bool) -> dict[str, str]:
    if dest.exists():
        with contextlib.suppress(OSError):
            if os.path.samefile(src, dest):
                return {"path": str(dest), "status": "unchanged", "mode": "symlink"}
        if copy_only and not dest.is_symlink() and dest.is_file():
            with contextlib.suppress(OSError):
                if dest.read_bytes() == src.read_bytes():
                    return {"path": str(dest), "status": "unchanged", "mode": "copy"}
    if dry_run:
        return {"path": str(dest), "status": "would_update", "mode": "copy" if copy_only else "symlink"}

    dest.parent.mkdir(parents=True, exist_ok=True)
    if not copy_only:
        tmp_link = dest.parent / f".tmp-labmemo-skill-{os.getpid()}"
        with contextlib.suppress(OSError):
            if tmp_link.is_symlink() or tmp_link.exists():
                tmp_link.unlink()
        try:
            tmp_link.symlink_to(src)
            os.replace(tmp_link, dest)
            return {"path": str(dest), "status": "linked", "mode": "symlink"}
        except OSError:
            with contextlib.suppress(OSError):
                if tmp_link.is_symlink() or tmp_link.exists():
                    tmp_link.unlink()
    if not dest.is_symlink() and dest.is_file():
        with contextlib.suppress(OSError):
            if dest.read_bytes() == src.read_bytes():
                return {"path": str(dest), "status": "unchanged", "mode": "copy"}
    if dest.is_symlink():
        dest.unlink()
    atomic_write(dest, src.read_text(encoding="utf-8"))
    return {"path": str(dest), "status": "copied", "mode": "copy"}


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ConfigError(f"Expected a JSON object in {path}")
    return parsed


def _event_has_labmemo_hook(entries: Any) -> bool:
    if not isinstance(entries, list):
        return False
    for item in entries:
        if not isinstance(item, dict):
            continue
        cmd = item.get("command")
        if isinstance(cmd, str) and _EXISTING_HOOK_RE.search(cmd):
            return True
        sub_hooks = item.get("hooks")
        if isinstance(sub_hooks, list):
            for sh in sub_hooks:
                if isinstance(sh, dict) and isinstance(sh.get("command"), str) and _EXISTING_HOOK_RE.search(sh["command"]):
                    return True
    return False


def _configure_hooks(client: str, path: Path, hook_bin: str, *, dry_run: bool) -> dict[str, str]:
    data = _load_json_dict(path)
    changed = False

    if client in ("claude", "codex"):
        hooks_map = data.get("hooks")
        if hooks_map is None:
            hooks_map = {}
            data["hooks"] = hooks_map
        elif not isinstance(hooks_map, dict):
            raise ConfigError(f"Expected 'hooks' in {path} to be a JSON object")

        if client == "claude":
            cmd_str = f"{hook_bin} hook claude"
            specs: list[tuple[str, str | None, dict[str, Any]]] = [
                ("SessionStart", "startup|clear|compact|resume", {"type": "command", "command": cmd_str}),
                ("UserPromptSubmit", None, {"type": "command", "command": cmd_str}),
                ("PreToolUse", CLAUDE_EDIT_MATCHER, {"type": "command", "command": cmd_str}),
                ("PostToolUseFailure", None, {"type": "command", "command": cmd_str}),
            ]
        else:
            cmd_str = f"{hook_bin} hook codex"
            specs = [
                (
                    "SessionStart",
                    "startup|clear|compact|resume",
                    {"type": "command", "command": cmd_str, "additionalContextLimit": 0},
                ),
                ("UserPromptSubmit", None, {"type": "command", "command": cmd_str, "additionalContextLimit": 0}),
                (
                    "PreToolUse",
                    CODEX_EDIT_MATCHER,
                    {"type": "command", "command": cmd_str, "additionalContextLimit": 0},
                ),
                ("PostToolUse", "Bash", {"type": "command", "command": cmd_str, "additionalContextLimit": 0}),
            ]

        for ev_name, matcher, hook_entry in specs:
            cur_list = hooks_map.get(ev_name)
            if cur_list is None:
                cur_list = []
                hooks_map[ev_name] = cur_list
            elif not isinstance(cur_list, list):
                raise ConfigError(f"Expected 'hooks.{ev_name}' in {path} to be a list")
            if not _event_has_labmemo_hook(cur_list):
                block: dict[str, Any] = {"hooks": [hook_entry]}
                if matcher:
                    block["matcher"] = matcher
                cur_list.append(block)
                changed = True
    elif client == "agy":
        cmd_str = f"{hook_bin} hook agy"
        lm_group = data.get("labmemo")
        if lm_group is None:
            lm_group = {}
            data["labmemo"] = lm_group
        elif not isinstance(lm_group, dict):
            raise ConfigError(f"Expected 'labmemo' in {path} to be a JSON object")
        agy_specs: list[tuple[str, dict[str, Any]]] = [
            ("SessionStart", {"type": "command", "command": cmd_str, "timeout": 10}),
            ("PreInvocation", {"type": "command", "command": cmd_str, "timeout": 10}),
            ("PreToolUse", {"matcher": AGY_EDIT_MATCHER, "hooks": [{"type": "command", "command": cmd_str, "timeout": 10}]}),
            ("PostToolUse", {"matcher": "*", "hooks": [{"type": "command", "command": cmd_str, "timeout": 10}]}),
        ]
        for ev_name, entry in agy_specs:
            cur_list = lm_group.get(ev_name)
            if cur_list is None:
                cur_list = []
                lm_group[ev_name] = cur_list
            elif not isinstance(cur_list, list):
                raise ConfigError(f"Expected 'labmemo.{ev_name}' in {path} to be a list")
            if not _event_has_labmemo_hook(cur_list):
                cur_list.append(entry)
                changed = True

    if not changed:
        return {"path": str(path), "status": "unchanged"}
    if dry_run:
        return {"path": str(path), "status": "would_update"}
    target = path.resolve() if path.is_symlink() else path
    atomic_write(target, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return {"path": str(path), "status": "updated"}


def _referenced_files_mention_labmemo(text: str, base_dir: Path, home_dir: Path) -> bool:
    for m in _CLAUDE_INCLUDE_RE.finditer(text):
        raw_ref = m.group(1).strip()
        if raw_ref.startswith("~/") or raw_ref.startswith("~\\"):
            cand = home_dir / raw_ref[2:]
        else:
            p = Path(expand(raw_ref))
            cand = p if p.is_absolute() else (base_dir / p)
        with contextlib.suppress(OSError):
            if cand.is_file() and "labmemo" in cand.read_text(encoding="utf-8", errors="replace").lower():
                return True
    return False


def _configure_prompt(path: Path, *, language: str, home_dir: Path, dry_run: bool) -> dict[str, str]:
    block = render_prompt_block(language)
    exists = path.exists()
    existing = ""
    if exists:
        try:
            existing = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ConfigError(f"Cannot read {path}: {exc}") from exc

    if PROMPT_START_MARKER in existing and PROMPT_END_MARKER in existing:
        updated = _MARKER_BLOCK_RE.sub(block, existing, count=1)
        if updated == existing:
            return {"path": str(path), "status": "unchanged"}
        if dry_run:
            return {"path": str(path), "status": "would_update"}
        write_target = path.resolve() if path.is_symlink() else path
        atomic_write(write_target, updated)
        return {"path": str(path), "status": "updated"}

    if existing and (
        "labmemo" in existing.lower() or _referenced_files_mention_labmemo(existing, path.parent, home_dir)
    ):
        return {"path": str(path), "status": "already_present"}

    sep = "" if not existing else ("\n" if existing.endswith("\n\n") else ("\n\n" if not existing.endswith("\n") else "\n"))
    new_text = f"{existing}{sep}{block}" if existing else block
    if dry_run:
        return {"path": str(path), "status": "would_update"}
    write_target = path.resolve() if (path.is_symlink() and path.exists()) else path
    if path.is_symlink() and not path.exists():
        path.unlink()
        write_target = path
    atomic_write(write_target, new_text)
    return {"path": str(path), "status": "updated" if exists else "created"}


def run_setup(
    *,
    skill_src: Path | None,
    clients: list[str] | None = None,
    bundle_dir: str = "",
    language: str = "",
    home: str = "",
    hook_command: str = "",
    no_init: bool = False,
    no_skill: bool = False,
    no_hook: bool = False,
    no_prompt: bool = False,
    copy_skill: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    explicit_home = bool(home.strip())
    home_dir = Path(expand(home)).resolve() if explicit_home else Path(expand("~")).resolve()
    cdirs = _client_dirs(home_dir, explicit_home=explicit_home)
    selected = _select_clients(clients or [], cdirs)

    target_bundle = (
        Path(expand(bundle_dir)).resolve()
        if bundle_dir.strip()
        else ((home_dir / ".labmemo").resolve() if explicit_home else default_bundle_dir())
    )

    bundle_status = "skipped"
    eff_lang = language
    if not no_init:
        if dry_run:
            cfg = load_config()
            eff_lang = language or (
                detect_bundle_language(target_bundle, fallback=cfg.language)
                if (target_bundle / "index.md").is_file()
                else cfg.language
            )
            bundle_status = "unchanged" if (target_bundle / "index.md").is_file() else "would_init"
        else:
            with locked_config():
                cfg = load_config()
                eff_lang = language or (
                    detect_bundle_language(target_bundle, fallback=cfg.language)
                    if (target_bundle / "index.md").is_file()
                    else cfg.language
                )
                bname = "personal" if target_bundle == default_bundle_dir() else (target_bundle.name.lstrip(".") or "bundle")
                existing_b = next((b for b in cfg.bundles if b.path == target_bundle), None)
                if existing_b is not None and existing_b.readonly:
                    raise ConfigError(f"Bundle {existing_b.name!r} is configured read-only ({existing_b.path})")
                was_present = (target_bundle / "index.md").is_file()
                init_bundle(target_bundle, language=eff_lang)
                if existing_b is not None:
                    cfg._discovered_paths.discard(target_bundle)
                else:
                    if any(b.name.lower() == bname.lower() and b.path != target_bundle for b in cfg.bundles):
                        bname = f"{bname}-2"
                    cfg.register_bundle(BundleConfig(name=bname, path=target_bundle))
                if language:
                    cfg.language = language
                save_config(cfg)
                bundle_status = "unchanged" if was_present else "initialized"
    else:
        cfg = load_config()
        eff_lang = language or (
            detect_bundle_language(target_bundle, fallback=cfg.language)
            if (target_bundle / "index.md").is_file()
            else cfg.language
        )

    if not no_skill and skill_src is None:
        raise ConfigError("Bundled SKILL.md was not found in this installation")

    hook_bin = resolve_hook_binary(hook_command)
    client_reports: dict[str, dict[str, Any]] = {}
    for client in selected:
        paths = cdirs[client]
        rep: dict[str, Any] = {}
        rep["skill"] = (
            {"path": str(paths["skill"]), "status": "skipped"}
            if no_skill
            else _install_skill(skill_src, paths["skill"], copy_only=copy_skill, dry_run=dry_run)  # type: ignore[arg-type]
        )
        rep["hooks"] = (
            {"path": str(paths["hooks"]), "status": "skipped"}
            if no_hook
            else _configure_hooks(client, paths["hooks"], hook_bin, dry_run=dry_run)
        )
        rep["prompt"] = (
            {"path": str(paths["prompt"]), "status": "skipped"}
            if no_prompt
            else _configure_prompt(paths["prompt"], language=eff_lang, home_dir=home_dir, dry_run=dry_run)
        )
        client_reports[client] = rep

    return {
        "dry_run": dry_run,
        "language": eff_lang,
        "bundle": {"path": str(target_bundle), "status": bundle_status},
        "hook_command": hook_bin,
        "clients": client_reports,
    }
