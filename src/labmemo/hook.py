"""Minimal read-only hook (never blocks, no shell parsing, strict char budgets)."""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from .config import ConfigError, atomic_write, ensure_private_dir, load_config
from .index import MemoIndex
from .okf import split_frontmatter
from .text import SECRET_PATTERNS, short_hash, split_lines

MAX_START_RULES_CHARS = 1200
MAX_COMPACT_PROMPTS_CHARS = 1600
MAX_COMPACT_TOTAL_CHARS = 2800
MAX_PRETOOL_CHARS = 500
MAX_POSTTOOL_CHARS = 400
MAX_STORED_TURNS = 40
MAX_TURN_CHARS = 500

VALID_HOOK_EVENTS = frozenset({"start", "prompt", "pretool", "posttool", "claude", "codex", "agy"})
_PATH_KEYS = ("file_path", "path", "target_file", "TargetFile", "Path", "notebook_path", "AbsolutePath")
_EVENT_MAP = {
    "sessionstart": "start",
    "userpromptsubmit": "prompt",
    "pretooluse": "pretool",
    "posttooluse": "posttool",
    "posttoolusefailure": "posttool",
}


def _redact_secrets(text: str) -> str:
    out = text
    for _, pat in SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def _safe_session_id(raw: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", (raw or "default").strip()).strip("._")
    return (clean or "default")[:80]


def _turn_file(state_dir: Path, session_id: str) -> Path:
    tdir = ensure_private_dir(state_dir / "turns")
    return tdir / f"{_safe_session_id(session_id)}.jsonl"


def _session_key(payload: dict[str, Any], cwd: str) -> str:
    raw = str(payload.get("session_id") or payload.get("sessionId") or "").strip()
    if raw:
        return _safe_session_id(raw)
    return f"cwd-{short_hash(str(Path(cwd).resolve()), 10)}"


def _record_prompt(state_dir: Path, session_id: str, prompt_text: str) -> None:
    clean = _redact_secrets(re.sub(r"\s+", " ", prompt_text).strip())
    if not clean:
        return
    if len(clean) > MAX_TURN_CHARS:
        clean = clean[: MAX_TURN_CHARS - 1].rstrip() + "…"
    tf = _turn_file(state_dir, session_id)
    now = dt.datetime.now(dt.timezone.utc).strftime("%m/%d %H:%M")
    rec = json.dumps({"ts": now, "prompt": clean}, ensure_ascii=False)
    lock_p = tf.with_suffix(".lock")
    with open(lock_p, "a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            lines: list[str] = []
            if tf.is_file():
                with contextlib.suppress(OSError):
                    lines = [ln for ln in tf.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            lines.append(rec)
            lines = lines[-MAX_STORED_TURNS:]
            atomic_write(tf, "\n".join(lines) + "\n", private=True)
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def _read_recent_prompts(state_dir: Path, session_id: str, budget: int = MAX_COMPACT_PROMPTS_CHARS) -> str:
    tf = _turn_file(state_dir, session_id)
    if not tf.is_file():
        return ""
    entries: list[str] = []
    with contextlib.suppress(OSError):
        for ln in tf.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.strip():
                continue
            with contextlib.suppress(json.JSONDecodeError):
                obj = json.loads(ln)
                p = str(obj.get("prompt") or "").strip()
                ts = str(obj.get("ts") or "").strip()
                if p:
                    entries.append(f"[{ts}] {p}" if ts else p)
    if not entries:
        return ""
    chosen: list[str] = []
    used = 0
    for line in reversed(entries):
        cost = len(line) + 1
        if chosen and used + cost > budget:
            break
        if not chosen and len(line) > budget:
            chosen.append(line[: budget - 1].rstrip() + "…")
            break
        chosen.append(line)
        used += cost
    chosen.reverse()
    return "\n".join(chosen)


def _collect_rule_bullets(path: Path) -> list[str]:
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    fm, body, err = split_frontmatter(text)
    if err or (fm and str(fm.get("status") or "stable").lower() == "deprecated"):
        return []
    bullets = [ln.strip() for ln in split_lines(body) if ln.lstrip().startswith(("- ", "* "))]
    if not bullets and fm and fm.get("x-labmemo-rule"):
        bullets.append(f"- {str(fm['x-labmemo-rule']).strip()}")
    return bullets


def _trim(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def build_start_context(payload: dict[str, Any], *, cwd: str = "") -> str:
    here = str(payload.get("cwd") or cwd or os.getcwd())
    cfg = load_config(cwd=here)
    try:
        bundle, project = cfg.resolve_project(None, here)
    except ConfigError:
        return ""
    pdir = bundle.path / "projects" / project
    pidx = pdir / "index.md"
    if not pdir.is_dir():
        return ""

    header = f"[labmemo] project: {project} ({pidx})"
    bullets: list[str] = []
    # Project constraints first (rules/constraints.md + any other rules/*.md)
    p_rules_dir = pdir / "rules"
    if p_rules_dir.is_dir():
        cfile = p_rules_dir / "constraints.md"
        if cfile.is_file():
            bullets.extend(_collect_rule_bullets(cfile))
        for rf in sorted(p_rules_dir.glob("*.md")):
            if rf.name not in ("index.md", "constraints.md"):
                bullets.extend(_collect_rule_bullets(rf))
    # Shared constraints across ALL configured bundles (deduplicated)
    seen_bullets = set(bullets)
    seen_roots: set[Path] = set()
    for b_cfg in [bundle, *cfg.bundles]:
        if b_cfg.path in seen_roots:
            continue
        seen_roots.add(b_cfg.path)
        s_rules_dir = b_cfg.path / "rules"
        if s_rules_dir.is_dir():
            for rf in sorted(s_rules_dir.glob("*.md")):
                if rf.name != "index.md":
                    for bl in _collect_rule_bullets(rf):
                        if bl not in seen_bullets:
                            seen_bullets.add(bl)
                            bullets.append(bl)

    lines = [header]
    if bullets:
        lines.append("## constraints")
        used = len(header) + 16
        omitted = 0
        for b in bullets:
            if used + len(b) + 1 > MAX_START_RULES_CHARS - 40:
                omitted += 1
                continue
            lines.append(b)
            used += len(b) + 1
        if omitted:
            lines.append(f"… {omitted} more (run `labmemo status {project}`)")
    base = _trim("\n".join(lines), MAX_START_RULES_CHARS)

    source = str(payload.get("source") or payload.get("reason") or "").strip().lower()
    if source == "compact":
        sid = _session_key(payload, here)
        prompts = _read_recent_prompts(cfg.state_dir, sid, MAX_COMPACT_PROMPTS_CHARS)
        if prompts:
            combined = f"{base}\n## user prompts before compaction\n{prompts}"
            return _trim(combined, MAX_COMPACT_TOTAL_CHARS)
    return base


def _extract_target_paths(payload: dict[str, Any]) -> list[str]:
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else payload
    if not isinstance(ti, dict):
        return []
    found: list[str] = []
    for key in _PATH_KEYS:
        val = ti.get(key)
        if isinstance(val, str) and val.strip():
            found.append(val.strip())
    return list(dict.fromkeys(found))


def build_pretool_context(payload: dict[str, Any], *, cwd: str = "") -> str:
    paths = _extract_target_paths(payload)
    if not paths:
        return ""
    here = str(payload.get("cwd") or cwd or os.getcwd())
    cfg = load_config(cwd=here)
    if not cfg.bundles:
        return ""
    active_project = ""
    with contextlib.suppress(ConfigError):
        _, active_project = cfg.resolve_project(None, here)
    lines: list[str] = []
    seen: set[str] = set()
    with MemoIndex(cfg) as idx:
        idx.sync()
        for target in paths:
            for hit in idx.rules_for_path(target, project=active_project):
                uid = hit["concept_uid"]
                if uid in seen:
                    continue
                seen.add(uid)
                rel = hit["abs_path"]
                lines.append(f"[labmemo incident] {Path(target).name}: {hit['rule']} ({rel})")
                if len(lines) >= 3:
                    break
            if len(lines) >= 3:
                break
    return _trim("\n".join(lines), MAX_PRETOOL_CHARS) if lines else ""


def _extract_error_text(payload: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("error", "stderr", "error_message"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    resp = payload.get("tool_response")
    if isinstance(resp, dict):
        is_err = bool(resp.get("is_error") or resp.get("error") or (isinstance(resp.get("exit_code"), int) and resp["exit_code"] != 0))
        if is_err or str(payload.get("hook_event_name") or "").lower() == "posttoolusefailure":
            for k in ("error", "stderr", "output", "stdout"):
                val = resp.get(k)
                if isinstance(val, str) and val.strip():
                    parts.append(val.strip())
    elif isinstance(resp, str) and str(payload.get("hook_event_name") or "").lower() == "posttoolusefailure":
        parts.append(resp.strip())
    return "\n".join(parts)


def build_posttool_context(payload: dict[str, Any], *, cwd: str = "") -> str:
    err_text = _extract_error_text(payload)
    if not err_text:
        return ""
    here = str(payload.get("cwd") or cwd or os.getcwd())
    cfg = load_config(cwd=here)
    if not cfg.bundles:
        return ""
    active_project = ""
    with contextlib.suppress(ConfigError):
        _, active_project = cfg.resolve_project(None, here)
    lines: list[str] = []
    with MemoIndex(cfg) as idx:
        idx.sync()
        for hit in idx.rules_for_path("", project=active_project, error_text=err_text)[:2]:
            lines.append(f"[labmemo incident] {hit['rule']} ({hit['abs_path']})")
    return _trim("\n".join(lines), MAX_POSTTOOL_CHARS) if lines else ""


def handle_hook(event: str, payload: dict[str, Any], *, client: str = "plain", cwd: str = "") -> str:
    ev = event.strip().lower()
    if ev in ("claude", "codex", "agy"):
        client = ev
        raw_ev = str(payload.get("hook_event_name") or payload.get("event") or "").strip().lower()
        ev = _EVENT_MAP.get(raw_ev, raw_ev)

    if ev == "prompt":
        here = str(payload.get("cwd") or cwd or os.getcwd())
        cfg = load_config(cwd=here)
        prompt_text = str(payload.get("prompt") or payload.get("user_prompt") or payload.get("message") or "")
        sid = _session_key(payload, here)
        _record_prompt(cfg.state_dir, sid, prompt_text)
        return ""

    if ev == "start":
        text = build_start_context(payload, cwd=cwd)
        hook_name = "SessionStart"
    elif ev == "pretool":
        text = build_pretool_context(payload, cwd=cwd)
        hook_name = "PreToolUse"
    elif ev == "posttool":
        text = build_posttool_context(payload, cwd=cwd)
        hook_name = "PostToolUseFailure"
    else:
        return ""

    if not text:
        return ""
    if client == "claude":
        return json.dumps(
            {"hookSpecificOutput": {"hookEventName": hook_name, "additionalContext": text}},
            ensure_ascii=False,
        )
    return text


def fast_hook_main(args: list[str]) -> int:
    """Fast entrypoint for `labmemo hook <start|prompt|pretool|posttool|claude|codex|agy>`."""
    try:
        event = args[0] if args else ""
        fmt = "plain"
        cwd = ""
        i = 1
        while i < len(args):
            if args[i] == "--format" and i + 1 < len(args):
                fmt = args[i + 1]
                i += 2
            elif args[i] == "--cwd" and i + 1 < len(args):
                cwd = args[i + 1]
                i += 2
            else:
                i += 1
        raw = "" if sys.stdin.isatty() else sys.stdin.read()
        payload: dict[str, Any] = {}
        if raw.strip():
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    payload = parsed
        out = handle_hook(event, payload, client=fmt, cwd=cwd)
        if out:
            sys.stdout.write(out + "\n")
    except Exception:
        return 0
    return 0
