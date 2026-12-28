"""Minimal read-only hook (never blocks, no shell parsing, O(1) index reads, strict char budgets)."""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable

from .config import BundleConfig, ConfigError, LabmemoConfig, atomic_write, ensure_private_dir, load_config
from .index import MemoIndex
from .okf import extract_project_one_liner, split_frontmatter
from .text import SECRET_PATTERNS, short_hash, split_lines

MAX_START_RULES_CHARS = 1000
MAX_START_OVERVIEW_CHARS = 700
MAX_START_INDEX_CHARS = 650
MAX_START_PROJECT_CHARS = 2200
MAX_START_SHARED_CHARS = 2500
MAX_START_TOTAL_CHARS = MAX_START_PROJECT_CHARS
MAX_PROMPT_PROJECT_CHARS = 2200
MAX_COMPACT_PROMPTS_CHARS = 1600
MAX_COMPACT_TOTAL_CHARS = 4000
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
_HTML_COMMENT_RE = re.compile(r"\s*<!--.*?-->")
_INDEX_ITEM_RE = re.compile(r"^\*\s+\[([^\]]+)\]\(([^)]+)\)(?:\s+-\s+(.+))?$")
_COUNT_RE = re.compile(r"\b(\d+)\b")
_ASCII_WORD_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _redact_secrets(text: str) -> str:
    out = text
    for _, pat in SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def _strip_html_comments(text: str) -> str:
    return _HTML_COMMENT_RE.sub("", text).strip()


def _safe_session_id(raw: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", (raw or "default").strip()).strip("._")
    return (clean or "default")[:80]


def _turn_file(state_dir: Path, session_id: str) -> Path:
    tdir = ensure_private_dir(state_dir / "turns")
    return tdir / f"{_safe_session_id(session_id)}.jsonl"


def _session_file(state_dir: Path, session_id: str) -> Path:
    sdir = ensure_private_dir(state_dir / "sessions")
    return sdir / f"{_safe_session_id(session_id)}.json"


def _session_key(payload: dict[str, Any], cwd: str) -> str:
    raw = str(payload.get("session_id") or payload.get("sessionId") or "").strip()
    if raw:
        return _safe_session_id(raw)
    return f"cwd-{short_hash(str(Path(cwd).resolve()), 10)}"


def _load_session_state(state_dir: Path, session_id: str) -> dict[str, Any]:
    sf = _session_file(state_dir, session_id)
    if not sf.is_file():
        return {"shown_projects": [], "shown_incidents": []}
    with contextlib.suppress(OSError, json.JSONDecodeError):
        data = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            return {
                "shown_projects": [str(x) for x in data.get("shown_projects", []) if str(x).strip()],
                "shown_incidents": [str(x) for x in data.get("shown_incidents", []) if str(x).strip()],
            }
    return {"shown_projects": [], "shown_incidents": []}


def _update_session_state(state_dir: Path, session_id: str, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    sf = _session_file(state_dir, session_id)
    lock_p = sf.with_suffix(".lock")
    with open(lock_p, "a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            st = _load_session_state(state_dir, session_id)
            mutator(st)
            st["shown_projects"] = list(dict.fromkeys(st.get("shown_projects", [])))[-20:]
            st["shown_incidents"] = list(dict.fromkeys(st.get("shown_incidents", [])))[-100:]
            atomic_write(sf, json.dumps(st, ensure_ascii=False) + "\n", private=True)
            return st
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def _record_prompt(state_dir: Path, session_id: str, prompt_text: str) -> None:
    clean = _redact_secrets(re.sub(r"\s+", " ", prompt_text).strip())
    if not clean:
        return
    if len(clean) > MAX_TURN_CHARS:
        clean = clean[: MAX_TURN_CHARS - 1].rstrip() + "…"
    tf = _turn_file(state_dir, session_id)
    now = dt.datetime.now().astimezone().strftime("%m/%d %H:%M")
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
    bullets: list[str] = []
    for ln in split_lines(body):
        if ln.lstrip().startswith(("- ", "* ")):
            cleaned = _strip_html_comments(ln.strip())
            if cleaned not in ("-", "*"):
                bullets.append(cleaned)
    if not bullets and fm and fm.get("x-labmemo-rule"):
        bullets.append(f"- {_strip_html_comments(str(fm['x-labmemo-rule']).strip())}")
    return bullets


def _collect_shared_rules(cfg: LabmemoConfig, primary: BundleConfig | None = None) -> list[str]:
    bullets: list[str] = []
    seen_bullets: set[str] = set()
    seen_roots: set[Path] = set()
    ordered = ([primary] if primary else []) + list(cfg.bundles)
    for b_cfg in ordered:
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
    return bullets


def _trim(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _parse_okf_index(idx_path: Path) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """O(1) single-file parser for an OKF subdirectory index.md.

    Returns (subdirs, active_items), each as (label, target, extra). Deprecated section is skipped.
    """
    if not idx_path.is_file():
        return [], []
    text = idx_path.read_text(encoding="utf-8", errors="replace")
    _, body, _ = split_frontmatter(text)
    subdirs: list[tuple[str, str, str]] = []
    active: list[tuple[str, str, str]] = []
    section = ""
    for raw in split_lines(body):
        s = raw.strip()
        if s.startswith("## "):
            h = s[3:].strip().lower()
            if any(k in h for k in ("deprecated", "置き換え", "撤回")):
                section = "deprecated"
            elif any(k in h for k in ("subdirector", "サブフォルダ", "話題")):
                section = "subdirs"
            else:
                section = "active"
            continue
        if section == "deprecated":
            continue
        if m := _INDEX_ITEM_RE.match(s):
            label, target, extra = m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()
            if section == "subdirs" or target.endswith("/index.md"):
                subdirs.append((label, target, extra))
            else:
                active.append((label, target, extra))
    return subdirs, active


def _extract_count(extra: str) -> int:
    m = _COUNT_RE.search(extra)
    return int(m.group(1)) if m else 0


def _parse_project_overview(pidx: Path, budget: int = MAX_START_OVERVIEW_CHARS) -> list[str]:
    """O(1) summary of projects/<name>/index.md (Purpose, Current State, Open Work)."""
    if not pidx.is_file() or budget < 80:
        return []
    text = pidx.read_text(encoding="utf-8", errors="replace")
    _, body, _ = split_frontmatter(text)
    sections: dict[str, list[str]] = {"purpose": [], "state": [], "open": []}
    cur = ""
    for raw in split_lines(body):
        s = raw.strip()
        if s.startswith("## "):
            h = s[3:].strip().lower()
            if any(k in h for k in ("目的", "purpose", "goal")):
                cur = "purpose"
            elif any(k in h for k in ("現在の状態", "現状", "current state", "status")):
                cur = "state"
            elif any(k in h for k in ("残課題", "今後の作業", "open work", "next")):
                cur = "open"
            else:
                cur = ""
            continue
        if not cur or not s or s.startswith("#"):
            continue
        if s.startswith(("出典：", "出典:", "Sources:", "目的を 2〜4 文", "Describe the goal", "（移行元", "(Extracted from")):
            continue
        cleaned = _strip_html_comments(s)
        if not cleaned or cleaned in ("- なし", "- None", "- 初期登録済み。", "- Initialized.", "- 移行済み。", "- Migrated."):
            continue
        sections[cur].append(cleaned)

    lines: list[str] = []
    if sections["purpose"]:
        p_text = " ".join(x.lstrip("-* ").strip() for x in sections["purpose"][:2])
        lines.append(f"- purpose: {_trim(p_text, 240)}")
    if sections["state"]:
        st_items = [x.lstrip("-* ").strip() for x in sections["state"][:2]]
        lines.append(f"- state: {_trim(' / '.join(st_items), 240)}")
    if sections["open"]:
        op_items = [x.lstrip("-* ").strip() for x in sections["open"][:3]]
        lines.append(f"- open: {_trim(' / '.join(op_items), 220)}")
    if not lines:
        return []
    joined = _trim("\n".join(lines), budget)
    return joined.splitlines()


def _build_project_memory_index(pdir: Path, budget: int = MAX_START_INDEX_CHARS) -> str:
    """O(1) Level-1 memory index built strictly from pre-generated index.md files (zero rglob)."""
    if budget < 80:
        return ""
    lines: list[str] = []

    # 1. Decisions & rejected (reads only projects/<proj>/decisions/index.md)
    d_subdirs, d_direct = _parse_okf_index(pdir / "decisions" / "index.md")
    dec_topics: list[tuple[str, int]] = []
    rej_count = 0
    for label, target, extra in d_subdirs:
        cnt = _extract_count(extra)
        if target.startswith("rejected/") or target == "rejected/index.md":
            rej_count += cnt
        elif cnt > 0:
            dec_topics.append((label, cnt))
    if d_direct:
        dec_topics.append(("general", len(d_direct)))
    dec_topics.sort(key=lambda kv: (-kv[1], kv[0]))
    if dec_topics:
        total_dec = sum(cnt for _, cnt in dec_topics)
        shown = [f"{lbl}({cnt})" for lbl, cnt in dec_topics[:6]]
        if len(dec_topics) > 6:
            shown.append(f"+{len(dec_topics) - 6}")
        lines.append(f"- decisions ({total_dec}): " + " / ".join(shown))
    if rej_count:
        lines.append(f"- rejected ({rej_count}): pull via `labmemo search --type rejected`")

    # 2. Project notes (reads only projects/<proj>/notes/index.md)
    n_subdirs, n_items = _parse_okf_index(pdir / "notes" / "index.md")
    note_labels = [lbl for lbl, _, _ in n_items[:5]] + [
        f"{lbl}({_extract_count(extra)})" for lbl, _, extra in n_subdirs if _extract_count(extra) > 0
    ][:3]
    if note_labels:
        lines.append("- notes: " + " / ".join(note_labels))

    # 3. Project incidents count (reads only projects/<proj>/incidents/index.md)
    i_subdirs, i_items = _parse_okf_index(pdir / "incidents" / "index.md")
    inc_cnt = len(i_items) + sum(_extract_count(extra) for _, _, extra in i_subdirs)
    if inc_cnt:
        lines.append(f"- incidents ({inc_cnt}): prevention rules surface automatically on edit/error")

    if not lines:
        return ""
    return _trim("\n".join(["## memory index (pull via `labmemo search` / `show`)", *lines]), budget)


def _build_shared_memory_index(cfg: LabmemoConfig, budget: int = 550) -> list[str]:
    """O(1) shared notes & bookshelf index across bundles (reads only top-level index.md files)."""
    note_labels: list[str] = []
    shelf_topics: list[tuple[str, int]] = []
    seen_roots: set[Path] = set()
    for b_cfg in cfg.bundles:
        if b_cfg.path in seen_roots or not b_cfg.path.is_dir():
            continue
        seen_roots.add(b_cfg.path)
        n_sub, n_items = _parse_okf_index(b_cfg.path / "notes" / "index.md")
        for lbl, _, _ in n_items:
            if lbl not in note_labels:
                note_labels.append(lbl)
        for lbl, _, extra in n_sub:
            cnt = _extract_count(extra)
            if cnt > 0:
                tag = f"{lbl}({cnt})"
                if tag not in note_labels:
                    note_labels.append(tag)
        s_sub, s_items = _parse_okf_index(b_cfg.path / "bookshelf" / "index.md")
        for lbl, _, extra in s_sub:
            cnt = _extract_count(extra)
            if cnt > 0:
                shelf_topics.append((lbl, cnt))
        if s_items:
            shelf_topics.append(("general", len(s_items)))

    lines: list[str] = []
    if note_labels:
        shown_n = note_labels[:8]
        if len(note_labels) > 8:
            shown_n.append(f"+{len(note_labels) - 8}")
        lines.append("- notes: " + " / ".join(shown_n))
    if shelf_topics:
        merged: dict[str, int] = {}
        for lbl, cnt in shelf_topics:
            merged[lbl] = merged.get(lbl, 0) + cnt
        ordered = sorted(merged.items(), key=lambda kv: (-kv[1], kv[0]))
        shown_s = [f"{lbl}({cnt})" for lbl, cnt in ordered[:8]]
        if len(ordered) > 8:
            shown_s.append(f"+{len(ordered) - 8}")
        lines.append("- bookshelf: " + " / ".join(shown_s))
    if not lines:
        return []
    return _trim("\n".join(["## shared memory index (pull via `labmemo search`)", *lines]), budget).splitlines()


def _build_project_context(
    cfg: LabmemoConfig,
    bundle: BundleConfig,
    project: str,
    *,
    include_shared_rules: bool = True,
    budget: int = MAX_START_PROJECT_CHARS,
) -> str:
    pdir = bundle.path / "projects" / project
    pidx = pdir / "index.md"
    if not pdir.is_dir():
        return ""

    header = f"[labmemo] project: {project} ({pidx})"
    lines = [header]

    overview = _parse_project_overview(pidx, MAX_START_OVERVIEW_CHARS)
    if overview:
        lines.append("## overview")
        lines.extend(overview)

    bullets: list[str] = []
    p_rules_dir = pdir / "rules"
    if p_rules_dir.is_dir():
        cfile = p_rules_dir / "constraints.md"
        if cfile.is_file():
            bullets.extend(_collect_rule_bullets(cfile))
        for rf in sorted(p_rules_dir.glob("*.md")):
            if rf.name not in ("index.md", "constraints.md"):
                bullets.extend(_collect_rule_bullets(rf))
    if include_shared_rules:
        seen_bullets = set(bullets)
        for bl in _collect_shared_rules(cfg, primary=bundle):
            if bl not in seen_bullets:
                seen_bullets.add(bl)
                bullets.append(bl)

    if bullets:
        lines.append("## constraints")
        used_r = 0
        omitted = 0
        for b in bullets:
            if used_r + len(b) + 1 > MAX_START_RULES_CHARS - 40:
                omitted += 1
                continue
            lines.append(b)
            used_r += len(b) + 1
        if omitted:
            lines.append(f"… {omitted} more (run `labmemo status {project}`)")

    mem_idx = _build_project_memory_index(pdir, MAX_START_INDEX_CHARS)
    if mem_idx:
        lines.append(mem_idx)

    return _trim("\n".join(lines), budget)


def _list_all_projects(cfg: LabmemoConfig) -> list[tuple[BundleConfig, str, tuple[str, ...], str]]:
    """Collect all registered/discovered projects with aliases and one-line summaries (O(1) per bundle)."""
    aliases_by_name: dict[str, tuple[str, ...]] = {p.name.lower(): p.aliases for p in cfg.projects}
    found: dict[str, tuple[BundleConfig, str, tuple[str, ...], str]] = {}
    seen_roots: set[Path] = set()
    for b_cfg in cfg.bundles:
        if b_cfg.path in seen_roots or not b_cfg.path.is_dir():
            continue
        seen_roots.add(b_cfg.path)
        root_idx = b_cfg.path / "index.md"
        summaries: dict[str, str] = {}
        if root_idx.is_file():
            text = root_idx.read_text(encoding="utf-8", errors="replace")
            _, body, _ = split_frontmatter(text)
            for raw in split_lines(body):
                if m := _INDEX_ITEM_RE.match(raw.strip()):
                    lbl, target, extra = m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()
                    if target.startswith("projects/") and target.endswith("/index.md"):
                        summaries[lbl.lower()] = extra
        p_root = b_cfg.path / "projects"
        if p_root.is_dir():
            for d in sorted(p_root.iterdir()):
                if not d.is_dir() or d.name.startswith("."):
                    continue
                key = d.name.lower()
                if key in found:
                    continue
                one = summaries.get(key) or extract_project_one_liner(d / "index.md", max_chars=90)
                found[key] = (b_cfg, d.name, aliases_by_name.get(key, ()), one)
    return sorted(found.values(), key=lambda x: x[1].lower())


def _build_shared_start_context(cfg: LabmemoConfig, budget: int = MAX_START_SHARED_CHARS) -> str:
    """Shared context emitted when starting in a parent/non-project directory (lists all projects without truncation)."""
    if not cfg.bundles:
        return ""
    primary = cfg.bundles[0]
    root_idx = primary.path / "index.md"
    shared_rules = _collect_shared_rules(cfg)
    projects = _list_all_projects(cfg)
    shared_idx = _build_shared_memory_index(cfg, budget=500)
    if not shared_rules and not projects and not shared_idx:
        return ""

    lines = [f"[labmemo] shared bundle ({root_idx})"]
    if shared_rules:
        lines.append("## shared constraints")
        used_r = 0
        omitted = 0
        for b in shared_rules:
            if used_r + len(b) + 1 > 650:
                omitted += 1
                continue
            lines.append(b)
            used_r += len(b) + 1
        if omitted:
            lines.append(f"… {omitted} more (run `labmemo map`)")

    if projects:
        lines.append("## projects (mention by name or run `labmemo status <name>`)")
        # Show ALL projects by default; only truncate as a safety valve if budget would be exceeded
        proj_budget = max(400, budget - sum(len(x) + 1 for x in lines) - sum(len(x) + 1 for x in shared_idx) - 60)
        used_p = 0
        omitted_p = 0
        for _, pname, aliases, one in projects:
            alias_s = f" ({', '.join(aliases[:4])})" if aliases else ""
            entry = f"- {pname}{alias_s}" + (f": {one}" if one else "")
            if used_p + len(entry) + 1 > proj_budget:
                omitted_p += 1
                continue
            lines.append(entry)
            used_p += len(entry) + 1
        if omitted_p:
            lines.append(f"… +{omitted_p} more (`labmemo map`)")

    lines.extend(shared_idx)
    return _trim("\n".join(lines), budget)


def _match_mentioned_projects(cfg: LabmemoConfig, prompt_text: str) -> list[tuple[BundleConfig, str]]:
    """Return projects whose registered name or alias appears in prompt_text (deterministic word-boundary match)."""
    if not prompt_text.strip():
        return []
    matches: list[tuple[BundleConfig, str]] = []
    low_prompt = prompt_text.lower()
    for b_cfg, pname, aliases, _ in _list_all_projects(cfg):
        terms = [pname, *aliases]
        hit = False
        for term in terms:
            t = term.strip()
            if len(t) < 2:
                continue
            if _ASCII_WORD_RE.match(t):
                if re.search(rf"(?<![A-Za-z0-9_]){re.escape(t)}(?![A-Za-z0-9_])", prompt_text, re.IGNORECASE):
                    hit = True
                    break
            elif t.lower() in low_prompt:
                hit = True
                break
        if hit:
            matches.append((b_cfg, pname))
    return matches


def build_start_context(payload: dict[str, Any], *, cwd: str = "") -> str:
    here = str(payload.get("cwd") or cwd or os.getcwd())
    cfg = load_config(cwd=here)
    if not cfg.bundles:
        return ""
    sid = _session_key(payload, here)
    source = str(payload.get("source") or payload.get("reason") or "").strip().lower()

    bundle: BundleConfig | None = None
    project = ""
    with contextlib.suppress(ConfigError):
        bundle, project = cfg.resolve_project(None, here)

    if bundle is not None and project:
        base = _build_project_context(cfg, bundle, project, include_shared_rules=True, budget=MAX_START_PROJECT_CHARS)
        if not base:
            return ""

        def _mark_proj(st: dict[str, Any]) -> None:
            if source == "compact":
                st["shown_incidents"] = []
                if project not in st["shown_projects"]:
                    st["shown_projects"].append(project)
            else:
                st["shown_projects"] = [project]
                st["shown_incidents"] = []

        _update_session_state(cfg.state_dir, sid, _mark_proj)
    else:
        prev_state = _load_session_state(cfg.state_dir, sid)
        restored_blocks: list[str] = []
        restored_names: list[str] = []
        if source == "compact" and prev_state["shown_projects"]:
            for pname in prev_state["shown_projects"][-2:]:
                with contextlib.suppress(ConfigError):
                    b_p, resolved_p = cfg.resolve_project(pname)
                    blk = _build_project_context(cfg, b_p, resolved_p, include_shared_rules=False, budget=1300)
                    if blk:
                        restored_blocks.append(blk)
                        restored_names.append(resolved_p)
        shared_blk = _build_shared_start_context(cfg, budget=MAX_START_SHARED_CHARS if not restored_blocks else 1100)
        parts = [p for p in [shared_blk, *restored_blocks] if p]
        base = "\n".join(parts)
        if not base:
            return ""

        def _mark_shared(st: dict[str, Any]) -> None:
            st["shown_incidents"] = []
            st["shown_projects"] = restored_names if source == "compact" else []

        _update_session_state(cfg.state_dir, sid, _mark_shared)

    if source == "compact":
        prompts = _read_recent_prompts(cfg.state_dir, sid, MAX_COMPACT_PROMPTS_CHARS)
        if prompts:
            return _trim(f"{base}\n## user prompts before compaction\n{prompts}", MAX_COMPACT_TOTAL_CHARS)
        return _trim(base, MAX_COMPACT_TOTAL_CHARS)
    return _trim(base, MAX_START_SHARED_CHARS if not project else MAX_START_PROJECT_CHARS)


def build_prompt_context(payload: dict[str, Any], *, cwd: str = "") -> str:
    """Record prompt silently; emit project context ONLY on first mention of an unshown project name/alias."""
    here = str(payload.get("cwd") or cwd or os.getcwd())
    cfg = load_config(cwd=here)
    prompt_text = str(payload.get("prompt") or payload.get("user_prompt") or payload.get("message") or "")
    sid = _session_key(payload, here)
    _record_prompt(cfg.state_dir, sid, prompt_text)
    if not prompt_text.strip() or not cfg.bundles:
        return ""

    matched = _match_mentioned_projects(cfg, prompt_text)
    if not matched:
        return ""

    st = _load_session_state(cfg.state_dir, sid)
    shown_lower = {p.lower() for p in st["shown_projects"]}
    unshown = [(b, p) for b, p in matched if p.lower() not in shown_lower]
    if not unshown:
        return ""

    blocks: list[str] = []
    newly_shown: list[str] = []
    per_budget = MAX_PROMPT_PROJECT_CHARS if len(unshown) == 1 else MAX_PROMPT_PROJECT_CHARS // 2
    for b_cfg, pname in unshown[:2]:
        blk = _build_project_context(cfg, b_cfg, pname, include_shared_rules=False, budget=per_budget)
        if blk:
            blocks.append(blk)
            newly_shown.append(pname)
    if not blocks:
        return ""

    _update_session_state(cfg.state_dir, sid, lambda s: s["shown_projects"].extend(newly_shown))
    return _trim("\n".join(blocks), MAX_PROMPT_PROJECT_CHARS)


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
    """Emit matching incident prevention rules at most once per session per incident."""
    paths = _extract_target_paths(payload)
    if not paths:
        return ""
    here = str(payload.get("cwd") or cwd or os.getcwd())
    cfg = load_config(cwd=here)
    if not cfg.bundles:
        return ""
    sid = _session_key(payload, here)
    st = _load_session_state(cfg.state_dir, sid)
    already_shown = set(st["shown_incidents"])

    active_project = ""
    with contextlib.suppress(ConfigError):
        _, active_project = cfg.resolve_project(None, here)
    if not active_project:
        for target in paths:
            if proj := cfg.project_for_path(Path(target)):
                active_project = proj.name
                break

    lines: list[str] = []
    newly_shown: list[str] = []
    seen = set(already_shown)
    with MemoIndex(cfg) as idx:
        idx.sync()
        for target in paths:
            for hit in idx.rules_for_path(target, project=active_project):
                uid = hit["concept_uid"]
                if uid in seen:
                    continue
                seen.add(uid)
                newly_shown.append(uid)
                rel = hit["abs_path"]
                lines.append(f"[labmemo incident] {Path(target).name}: {hit['rule']} ({rel})")
                if len(lines) >= 3:
                    break
            if len(lines) >= 3:
                break
    if not lines:
        return ""
    _update_session_state(cfg.state_dir, sid, lambda s: s["shown_incidents"].extend(newly_shown))
    return _trim("\n".join(lines), MAX_PRETOOL_CHARS)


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
        text = build_prompt_context(payload, cwd=cwd)
        hook_name = "UserPromptSubmit"
    elif ev == "start":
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
