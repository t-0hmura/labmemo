"""Minimal read-only hook (never blocks, no shell parsing, O(1) index reads, strict char budgets)."""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable

from .config import (
    BundleConfig,
    ConfigError,
    LabmemoConfig,
    acquire_flock,
    atomic_write,
    ensure_private_dir,
    is_safe_bundle_path,
    load_config,
    release_flock,
)
from .index import MemoIndex
from .okf import extract_project_one_liner, frontmatter_trust_tier, split_frontmatter
from .text import SECRET_PATTERNS, short_hash, split_lines

MAX_START_RULES_CHARS = 1000
MAX_START_OVERVIEW_CHARS = 700
MAX_START_INDEX_CHARS = 650
MAX_START_PROJECT_CHARS = 2200
MAX_START_SHARED_CHARS = 2500
MAX_PROMPT_PROJECT_CHARS = 2200
MAX_COMPACT_PROMPTS_CHARS = 900
MAX_COMPACT_SINGLE_PROMPT_CHARS = 220
MAX_COMPACT_TOTAL_CHARS = 4000
MAX_PRETOOL_CHARS = 500
MAX_POSTTOOL_CHARS = 400
MAX_STORED_TURNS = 40
MAX_TURN_CHARS = 500

_PATH_KEYS = ("file_path", "path", "target_file", "TargetFile", "Path", "FilePath", "notebook_path", "AbsolutePath")
_EDIT_TOOLS = frozenset(
    {
        "edit",
        "write",
        "multiedit",
        "notebookedit",
        "apply_patch",
        "edit_file",
        "write_file",
        "write_to_file",
        "create_file",
        "replace_file_content",
        "multi_replace_file_content",
        "str_replace_editor",
    }
)
_SHELL_TOOLS = frozenset(
    {
        "bash",
        "run_command",
        "shell",
        "exec_command",
        "terminal",
        "command",
        "powershell",
        "cmd",
    }
)
_SHELL_OK_RE = re.compile(
    r"(?:^|\n)\s*(?:Command exited with code 0|Exit code:\s*0|exit status 0|Command running in background)\b",
    re.I,
)
_BULLET_PREFIX_RE = re.compile(r"^\s*[-*]\s+")
_MD_LINK_URL_RE = re.compile(r"\[([^\]]+)\]\((?:https?|file)://[^)\s]+\)")
_BARE_URL_RE = re.compile(r"(https?://[^/\s]+)(/[^\s)\]>\"']{20,})")
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_LABMEMO_CLI_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])labmemo\s+(?:init|skill-path|project|bundle|record|verify|map|status|search|show|for-path|shelf|check|migrate|hook|--version|--help)\b",
    re.I,
)
_PATH_SPAN_RE = re.compile(
    r"(?:https?|file)://\S+|(?:[A-Za-z]:\\|\\\\|\.{1,2}[\\/]|~?[\\/])[^\s`\"'()\[\]{}<>,;]+|[A-Za-z0-9_.-]+(?:[\\/][A-Za-z0-9_.-]+)+"
)
_PATCH_FILE_RE = re.compile(r"^\*\*\*\s+(?:(?:Update|Add|Delete)\s+File|Move\s+to):\s*(.+?)\s*$", re.M)
_EVENT_MAP = {
    "sessionstart": "start",
    "userpromptsubmit": "prompt",
    "pretooluse": "pretool",
    "posttooluse": "posttool",
    "posttoolusefailure": "posttool",
}
_HTML_COMMENT_RE = re.compile(r"\s*<!--.*?-->", re.DOTALL)
_INDEX_ITEM_RE = re.compile(r"^\*\s+\[(.+?)\]\(([^)\s]+)\)(?:\s+-\s+(.+))?$")
_COUNT_RE = re.compile(r"\b(\d+)\b")
_ASCII_WORD_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_AGY_REREAD = 256 << 10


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
    raw = str(
        payload.get("session_id")
        or payload.get("sessionId")
        or payload.get("rootConversationId")
        or payload.get("conversationId")
        or ""
    ).strip()
    if raw:
        return _safe_session_id(raw)
    return f"cwd-{short_hash(str(Path(cwd).resolve()), 10)}"


def _project_key(bundle_name: str, project_name: str) -> str:
    return f"{bundle_name}/{project_name}"


def _parse_project_key(raw: str) -> tuple[str, str]:
    clean = (raw or "").strip()
    if "/" in clean:
        b, p = clean.split("/", 1)
        return b.strip(), p.strip()
    return "", ""


def _default_session_state() -> dict[str, Any]:
    return {"shown_projects": [], "shown_incidents": []}


def _load_session_state(state_dir: Path, session_id: str) -> dict[str, Any]:
    sf = _session_file(state_dir, session_id)
    if not sf.is_file():
        return _default_session_state()
    with contextlib.suppress(OSError, json.JSONDecodeError):
        data = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            st = dict(data)
            st["shown_projects"] = [str(x) for x in data.get("shown_projects", []) if str(x).strip()]
            st["shown_incidents"] = [str(x) for x in data.get("shown_incidents", []) if str(x).strip()]
            return st
    return _default_session_state()


_TASK_NOTIFICATION_RE = re.compile(r"<task-notification\b[^>]*>.*?</task-notification>", re.IGNORECASE | re.DOTALL)
_SYSTEM_REMINDER_RE = re.compile(r"<system-reminder\b[^>]*>.*?</system-reminder>", re.IGNORECASE | re.DOTALL)
_UNCLOSED_NOTIFICATION_RE = re.compile(r"^\s*<(?:task-notification|system-reminder)\b.*$", re.IGNORECASE | re.DOTALL)


def _strip_system_notifications(text: str) -> str:
    """Strip client-injected background task/system notifications so only user text remains."""
    if not text:
        return ""
    cleaned = _TASK_NOTIFICATION_RE.sub(" ", text)
    cleaned = _SYSTEM_REMINDER_RE.sub(" ", cleaned)
    cleaned = _UNCLOSED_NOTIFICATION_RE.sub("", cleaned)
    return cleaned.strip()


def _update_session_state(state_dir: Path, session_id: str, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    sf = _session_file(state_dir, session_id)
    lock_p = sf.with_suffix(".lock")
    with open(lock_p, "a+b") as lfh:
        if not acquire_flock(lfh.fileno(), timeout=2.0):
            st = _load_session_state(state_dir, session_id)
            mutator(st)
            return st
        try:
            st = _load_session_state(state_dir, session_id)
            mutator(st)
            st["shown_projects"] = list(dict.fromkeys(st.get("shown_projects", [])))[-20:]
            st["shown_incidents"] = list(dict.fromkeys(st.get("shown_incidents", [])))[-100:]
            atomic_write(sf, json.dumps(st, ensure_ascii=False) + "\n", private=True)
            return st
        finally:
            release_flock(lfh.fileno())


def _record_prompt(state_dir: Path, session_id: str, prompt_text: str) -> None:
    stripped = _strip_system_notifications(prompt_text)
    if not stripped:
        return
    redacted = _redact_secrets(stripped)
    clean = re.sub(r"\s+", " ", redacted).strip()
    if not clean:
        return
    if len(clean) > MAX_TURN_CHARS:
        clean = clean[: MAX_TURN_CHARS - 1].rstrip() + "…"
    tf = _turn_file(state_dir, session_id)
    now = dt.datetime.now().astimezone().strftime("%m/%d %H:%M")
    rec = json.dumps({"ts": now, "prompt": clean}, ensure_ascii=False)
    lock_p = tf.with_suffix(".lock")
    with open(lock_p, "a+b") as lfh:
        if not acquire_flock(lfh.fileno(), timeout=2.0):
            return
        try:
            lines: list[str] = []
            if tf.is_file():
                with contextlib.suppress(OSError):
                    lines = [ln for ln in tf.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            lines.append(rec)
            lines = lines[-MAX_STORED_TURNS:]
            atomic_write(tf, "\n".join(lines) + "\n", private=True)
        finally:
            release_flock(lfh.fileno())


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
                p = _strip_system_notifications(str(obj.get("prompt") or ""))
                ts = str(obj.get("ts") or "").strip()
                if p:
                    if len(p) > MAX_COMPACT_SINGLE_PROMPT_CHARS:
                        p = p[: MAX_COMPACT_SINGLE_PROMPT_CHARS - 1].rstrip() + "…"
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


def _collect_rule_bullets(path: Path, bundle_root: Path | None = None) -> list[str]:
    if not path.is_file():
        return []
    if bundle_root is not None and not is_safe_bundle_path(path, bundle_root):
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    fm, body, err = split_frontmatter(text)
    if err or (fm and str(fm.get("status") or "stable").lower() == "deprecated"):
        return []
    is_unverified = frontmatter_trust_tier(fm) == "unverified"
    clean_body = _HTML_COMMENT_RE.sub("", body)
    bullets: list[str] = []
    for ln in split_lines(clean_body):
        stripped = ln.strip()
        if ln.lstrip().startswith(("- ", "* ")):
            if stripped not in ("-", "*"):
                bullets.append(stripped)
        elif bullets and stripped and ln.startswith(("  ", "\t")) and not stripped.startswith("#"):
            bullets[-1] = bullets[-1] + " " + stripped
    if not bullets and fm and fm.get("x-labmemo-rule"):
        rule_clean = _strip_html_comments(str(fm["x-labmemo-rule"]).strip())
        if rule_clean:
            bullets.append(f"- {rule_clean}")
    if is_unverified and bullets:
        tagged: list[str] = []
        for b in bullets:
            marker = b[:2]
            rest = b[2:].lstrip()
            if not rest.lower().startswith("[unverified]"):
                tagged.append(f"{marker}[unverified] {rest}")
            else:
                tagged.append(b)
        return tagged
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
        if s_rules_dir.is_dir() and is_safe_bundle_path(s_rules_dir, b_cfg.path):
            for rf in sorted(s_rules_dir.glob("*.md")):
                if rf.name != "index.md":
                    for bl in _collect_rule_bullets(rf, b_cfg.path):
                        if bl not in seen_bullets:
                            seen_bullets.add(bl)
                            bullets.append(bl)
    return bullets


def _trim(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _parse_okf_index(idx_path: Path, bundle_root: Path | None = None) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """O(1) single-file parser for an OKF subdirectory index.md.

    Returns (subdirs, active_items), each as (label, target, extra). Deprecated section is skipped.
    """
    if not idx_path.is_file():
        return [], []
    if bundle_root is not None and not is_safe_bundle_path(idx_path, bundle_root):
        return [], []
    try:
        text = idx_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], []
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


def _parse_project_overview(pidx: Path, budget: int = MAX_START_OVERVIEW_CHARS, bundle_root: Path | None = None) -> list[str]:
    """O(1) summary of projects/<name>/index.md (Purpose, Current State, Open Work)."""
    if not pidx.is_file() or budget < 80:
        return []
    if bundle_root is not None and not is_safe_bundle_path(pidx, bundle_root):
        return []
    try:
        text = pidx.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    _, body, _ = split_frontmatter(text)
    body = _HTML_COMMENT_RE.sub("", body)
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
        if s in ("- なし", "- None", "- 初期登録済み。", "- Initialized.", "- 移行済み。", "- Migrated."):
            continue
        sections[cur].append(s)

    def _clean_item(raw_item: str) -> str:
        s_item = _BULLET_PREFIX_RE.sub("", raw_item).strip()
        s_item = _MD_LINK_URL_RE.sub(r"\1", s_item)
        s_item = _BARE_URL_RE.sub(r"\1/…", s_item)
        return s_item

    per_field = max(80, min(240, budget // 3))
    lines: list[str] = []
    if sections["purpose"]:
        p_text = " ".join(_clean_item(x) for x in sections["purpose"][:2])
        lines.append(f"- purpose: {_trim(p_text, per_field)}")
    if sections["state"]:
        st_items = [_clean_item(x) for x in sections["state"][:2]]
        lines.append(f"- state: {_trim(' / '.join(st_items), per_field)}")
    if sections["open"]:
        op_items = [_clean_item(x) for x in sections["open"][:3]]
        lines.append(f"- open: {_trim(' / '.join(op_items), per_field)}")
    if not lines:
        return []
    return _trim("\n".join(lines), budget).splitlines()


def _build_project_memory_index(pdir: Path, budget: int = MAX_START_INDEX_CHARS, bundle_root: Path | None = None) -> str:
    """O(1) Level-1 memory index built strictly from pre-generated index.md files (zero rglob, line-safe budget)."""
    hdr = "## memory index (pull via `labmemo search` / `show`)"
    if budget <= len(hdr) + 18:
        return ""

    d_subdirs, d_direct = _parse_okf_index(pdir / "decisions" / "index.md", bundle_root)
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

    n_subdirs, n_items = _parse_okf_index(pdir / "notes" / "index.md", bundle_root)
    note_labels = [lbl for lbl, _, _ in n_items[:5]] + [
        f"{lbl}({_extract_count(extra)})" for lbl, _, extra in n_subdirs if _extract_count(extra) > 0
    ][:3]
    note_total = len(n_items) + sum(_extract_count(extra) for _, _, extra in n_subdirs)

    i_subdirs, i_items = _parse_okf_index(pdir / "incidents" / "index.md", bundle_root)
    inc_cnt = len(i_items) + sum(_extract_count(extra) for _, _, extra in i_subdirs)

    _, c_items = _parse_okf_index(pdir / "conflicts" / "index.md", bundle_root)

    # Assemble complete lines only (never chop CLI hints or backticks mid-line)
    out: list[str] = [hdr]
    used = len(hdr)

    def _try_add(candidates: list[str], reserve: int = 0) -> bool:
        nonlocal used
        for cand in candidates:
            if cand and used + 1 + len(cand) + reserve <= budget:
                out.append(cand)
                used += 1 + len(cand)
                return True
        return False

    if c_items:
        _try_add(
            [
                f"- open conflicts ({len(c_items)}): resolve with teammate via `labmemo status` / `show`",
                f"- open conflicts ({len(c_items)}): see `labmemo status`",
            ]
        )

    if dec_topics:
        total_dec = sum(cnt for _, cnt in dec_topics)
        dec_cands: list[str] = []
        for top_k in (6, 3, 2, 1):
            shown = [f"{lbl}({cnt})" for lbl, cnt in dec_topics[:top_k]]
            if len(dec_topics) > top_k:
                shown.append(f"+{len(dec_topics) - top_k}")
            dec_cands.append(f"- decisions ({total_dec}): " + " / ".join(shown))
        dec_cands.append(f"- decisions ({total_dec}): pull via `labmemo search`")
        tail_reserve = (48 if rej_count else 0) + (22 if inc_cnt else 0)
        if not _try_add(dec_cands, reserve=min(tail_reserve, max(0, (budget - used) // 2))):
            _try_add(dec_cands)

    if rej_count:
        _try_add(
            [
                f'- rejected ({rej_count}): pull via `labmemo search "<query>" --type rejected`',
                f"- rejected ({rej_count}): `labmemo search --type rejected`",
                f"- rejected ({rej_count})",
            ]
        )

    if note_labels:
        _try_add(
            [
                "- notes: " + " / ".join(note_labels),
                "- notes: " + " / ".join(note_labels[:3]) + (f" / +{len(note_labels) - 3}" if len(note_labels) > 3 else ""),
                f"- notes ({note_total})",
            ]
        )

    if inc_cnt:
        _try_add(
            [
                f"- incidents ({inc_cnt}): prevention rules surface automatically on edit/error",
                f"- incidents ({inc_cnt})",
            ]
        )

    return "\n".join(out) if len(out) > 1 else ""


def _collect_open_conflicts_from_index(idx_path: Path, bundle_root: Path) -> list[tuple[str, str]]:
    """O(1) read of a conflicts/index.md file; returns active (title, abs_path) pairs."""
    if not idx_path.is_file():
        return []
    _, items = _parse_okf_index(idx_path, bundle_root)
    out: list[tuple[str, str]] = []
    for lbl, target, _ in items:
        cand = (idx_path.parent / target).resolve()
        if is_safe_bundle_path(cand, bundle_root):
            out.append((lbl, str(cand)))
    return out


def _build_shared_memory_index(cfg: LabmemoConfig, budget: int = 550) -> list[str]:
    """O(1) shared notes & bookshelf index across bundles (reads only top-level index.md files)."""
    note_labels: list[str] = []
    shelf_topics: list[tuple[str, int]] = []
    seen_roots: set[Path] = set()
    for b_cfg in cfg.bundles:
        if b_cfg.path in seen_roots or not b_cfg.path.is_dir():
            continue
        seen_roots.add(b_cfg.path)
        n_sub, n_items = _parse_okf_index(b_cfg.path / "notes" / "index.md", b_cfg.path)
        for lbl, _, _ in n_items:
            if lbl not in note_labels:
                note_labels.append(lbl)
        for lbl, _, extra in n_sub:
            cnt = _extract_count(extra)
            if cnt > 0:
                tag = f"{lbl}({cnt})"
                if tag not in note_labels:
                    note_labels.append(tag)
        s_sub, s_items = _parse_okf_index(b_cfg.path / "bookshelf" / "index.md", b_cfg.path)
        for lbl, _, extra in s_sub:
            cnt = _extract_count(extra)
            if cnt > 0:
                shelf_topics.append((lbl, cnt))
        if s_items:
            shelf_topics.append(("general", len(s_items)))

    hdr_s = "## shared memory index (pull via `labmemo search`)"
    if not note_labels and not shelf_topics:
        return []
    out_s: list[str] = [hdr_s]
    used_s = len(hdr_s)
    if note_labels:
        for k_n in (8, 4, 2):
            shown_n = note_labels[:k_n] + ([f"+{len(note_labels) - k_n}"] if len(note_labels) > k_n else [])
            cand_n = "- notes: " + " / ".join(shown_n)
            if used_s + 1 + len(cand_n) <= budget:
                out_s.append(cand_n)
                used_s += 1 + len(cand_n)
                break
    if shelf_topics:
        merged: dict[str, int] = {}
        for lbl, cnt in shelf_topics:
            merged[lbl] = merged.get(lbl, 0) + cnt
        ordered = sorted(merged.items(), key=lambda kv: (-kv[1], kv[0]))
        for k_s in (8, 4, 2):
            shown_s = [f"{lbl}({cnt})" for lbl, cnt in ordered[:k_s]]
            if len(ordered) > k_s:
                shown_s.append(f"+{len(ordered) - k_s}")
            cand_s = "- bookshelf: " + " / ".join(shown_s)
            if used_s + 1 + len(cand_s) <= budget:
                out_s.append(cand_s)
                used_s += 1 + len(cand_s)
                break
    return out_s if len(out_s) > 1 else []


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
    if not pdir.is_dir() or not is_safe_bundle_path(pdir, bundle.path):
        return ""

    header = f"[labmemo] project: {project} ({pidx})"
    lines = [header]

    # Allocate sub-budgets proportionally so memory index & overflow footer never get chopped mid-line
    avail = max(240, budget - len(header) - 48)
    idx_budget = min(MAX_START_INDEX_CHARS, max(120, int(avail * 0.28)))
    mem_idx = _build_project_memory_index(pdir, idx_budget, bundle.path)
    idx_cost = (len(mem_idx) + 1) if mem_idx else 0

    ov_budget = min(MAX_START_OVERVIEW_CHARS, max(100, int((avail - idx_cost) * 0.38)))
    overview = _parse_project_overview(pidx, ov_budget, bundle.path)
    ov_cost = 0
    if overview:
        lines.append("## overview")
        lines.extend(overview)
        ov_cost = len("## overview\n") + sum(len(x) + 1 for x in overview)

    open_conflicts = _collect_open_conflicts_from_index(pdir / "conflicts" / "index.md", bundle.path)
    conf_cost = 0
    if open_conflicts:
        conf_lines = ["## open conflicts (agree with teammate before merging)"]
        for lbl, cpath in open_conflicts[:3]:
            conf_lines.append(f"- {_trim(lbl, 70)} ({cpath})")
        if len(open_conflicts) > 3:
            conf_lines.append(f"… +{len(open_conflicts) - 3} more (`labmemo status {project}`)")
        lines.extend(conf_lines)
        conf_cost = sum(len(x) + 1 for x in conf_lines)

    bullets: list[str] = []
    p_rules_dir = pdir / "rules"
    if p_rules_dir.is_dir() and is_safe_bundle_path(p_rules_dir, bundle.path):
        cfile = p_rules_dir / "constraints.md"
        if cfile.is_file():
            bullets.extend(_collect_rule_bullets(cfile, bundle.path))
        for rf in sorted(p_rules_dir.glob("*.md")):
            if rf.name not in ("index.md", "constraints.md"):
                bullets.extend(_collect_rule_bullets(rf, bundle.path))
    if include_shared_rules:
        seen_bullets = set(bullets)
        for bl in _collect_shared_rules(cfg, primary=bundle):
            if bl not in seen_bullets:
                seen_bullets.add(bl)
                bullets.append(bl)

    cur_len = len("\n".join(lines))
    rem_for_rules = budget - cur_len - idx_cost
    rules_hdr = "## constraints"
    rules_cap = min(MAX_START_RULES_CHARS, rem_for_rules) - (len(rules_hdr) + 2)
    if bullets and rules_cap >= 36:
        footer_reserve = len(f"… {len(bullets)} more (run `labmemo status {project}`)") + 1
        chosen_r: list[str] = []
        used_r = 0
        omitted = 0
        total_b = len(bullets)
        for idx_b, b in enumerate(bullets):
            need_footer = (omitted > 0) or (idx_b < total_b - 1)
            reserve = footer_reserve if need_footer else 0
            if used_r + len(b) + 1 + reserve <= rules_cap:
                chosen_r.append(b)
                used_r += len(b) + 1
            else:
                omitted += 1
        rule_block: list[str] = list(chosen_r)
        if omitted:
            footer = f"… {omitted} more (run `labmemo status {project}`)"
            if used_r + len(footer) <= rules_cap:
                rule_block.append(footer)
        if rule_block:
            lines.append(rules_hdr)
            lines.extend(rule_block)

    if mem_idx:
        lines.append(mem_idx)

    return _trim("\n".join(lines), budget)


def _list_all_projects(
    cfg: LabmemoConfig, *, include_summaries: bool = True
) -> list[tuple[BundleConfig, str, tuple[str, ...], str]]:
    """Collect all registered/discovered projects with bundle-scoped aliases and optional 1-line summaries."""
    aliases_by_key: dict[tuple[str, str], tuple[str, ...]] = {
        (p.bundle.lower(), p.name.lower()): p.aliases for p in cfg.projects
    }
    found: dict[tuple[Path, str], tuple[BundleConfig, str, tuple[str, ...], str]] = {}
    seen_roots: set[Path] = set()
    for b_cfg in cfg.bundles:
        if b_cfg.path in seen_roots or not b_cfg.path.is_dir():
            continue
        seen_roots.add(b_cfg.path)
        summaries: dict[str, str] = {}
        if include_summaries:
            root_idx = b_cfg.path / "index.md"
            if root_idx.is_file() and is_safe_bundle_path(root_idx, b_cfg.path):
                with contextlib.suppress(OSError):
                    text = root_idx.read_text(encoding="utf-8", errors="replace")
                    _, body, _ = split_frontmatter(text)
                    for raw in split_lines(body):
                        if m := _INDEX_ITEM_RE.match(raw.strip()):
                            lbl, target, extra = m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()
                            if target.startswith("projects/") and target.endswith("/index.md"):
                                summaries[lbl.lower()] = extra
        p_root = b_cfg.path / "projects"
        if p_root.is_dir() and is_safe_bundle_path(p_root, b_cfg.path):
            for d in sorted(p_root.iterdir()):
                if not d.is_dir() or d.name.startswith(".") or d.is_symlink():
                    continue
                key = (b_cfg.path, d.name.lower())
                if key in found:
                    continue
                one = ""
                if include_summaries:
                    one = summaries.get(d.name.lower()) or extract_project_one_liner(d / "index.md", max_chars=90)
                aliases = aliases_by_key.get((b_cfg.name.lower(), d.name.lower()), ())
                found[key] = (b_cfg, d.name, aliases, one)
    return sorted(found.values(), key=lambda x: (x[1].lower(), x[0].name.lower()))


def _build_shared_start_context(cfg: LabmemoConfig, budget: int = MAX_START_SHARED_CHARS) -> str:
    """Shared context emitted when starting in a parent/non-project directory (lists all projects dynamically)."""
    if not cfg.bundles:
        return ""
    primary = cfg.bundles[0]
    root_idx = primary.path / "index.md"
    shared_rules = _collect_shared_rules(cfg)
    projects = _list_all_projects(cfg, include_summaries=True)
    shared_idx = _build_shared_memory_index(cfg, budget=min(500, max(160, budget // 4)))
    open_conflicts: list[tuple[str, str, str]] = []
    seen_cf_roots: set[Path] = set()
    for b_cfg in cfg.bundles:
        if b_cfg.path in seen_cf_roots or not b_cfg.path.is_dir():
            continue
        seen_cf_roots.add(b_cfg.path)
        for lbl, cpath in _collect_open_conflicts_from_index(b_cfg.path / "conflicts" / "index.md", b_cfg.path):
            open_conflicts.append(("common", lbl, cpath))
    for b_cfg, pname, _, _ in projects:
        for lbl, cpath in _collect_open_conflicts_from_index(b_cfg.path / "projects" / pname / "conflicts" / "index.md", b_cfg.path):
            open_conflicts.append((pname, lbl, cpath))
    if not shared_rules and not projects and not shared_idx and not open_conflicts:
        return ""

    lines = [f"[labmemo] shared bundle ({root_idx})"]
    if open_conflicts:
        lines.append("## open conflicts (needs user agreement)")
        for scope, lbl, cpath in open_conflicts[:4]:
            lines.append(f"- [{scope}] {_trim(lbl, 60)} ({cpath})")
        if len(open_conflicts) > 4:
            lines.append(f"… +{len(open_conflicts) - 4} more (`labmemo check`)")
    if shared_rules:
        lines.append("## shared constraints")
        rule_cap = min(650, max(160, budget // 3))
        used_r = 0
        omitted = 0
        for b in shared_rules:
            if used_r + len(b) + 1 > rule_cap:
                omitted += 1
                continue
            lines.append(b)
            used_r += len(b) + 1
        if omitted:
            lines.append(f"… {omitted} more (run `labmemo show rules/core.md` or `labmemo search --type rule \"\"`)")

    if projects:
        lines.append("## projects (mention by name or run `labmemo status <name>`)")
        proj_budget = max(300, budget - sum(len(x) + 1 for x in lines) - sum(len(x) + 1 for x in shared_idx) - 48)
        # Dynamically compress one-line summaries so all project names fit before falling back to truncation
        chosen_entries: list[str] = []
        omitted_p = 0
        for one_max in (90, 52, 28, 0):
            cand: list[str] = []
            total = 0
            for _, pname, aliases, one in projects:
                alias_s = f" ({', '.join(aliases[:4])})" if aliases else ""
                short_one = _trim(one, one_max) if (one and one_max > 0) else ""
                entry = f"- {pname}{alias_s}" + (f": {short_one}" if short_one else "")
                cand.append(entry)
                total += len(entry) + 1
            if total <= proj_budget:
                chosen_entries = cand
                omitted_p = 0
                break
            if one_max == 0:
                used_p = 0
                for entry in cand:
                    if used_p + len(entry) + 1 > proj_budget - 32:
                        omitted_p += 1
                        continue
                    chosen_entries.append(entry)
                    used_p += len(entry) + 1
        lines.extend(chosen_entries)
        if omitted_p:
            lines.append(f"… +{omitted_p} more (`labmemo map`)")

    lines.extend(shared_idx)
    return _trim("\n".join(lines), budget)


def _strip_non_mention_spans(text: str) -> str:
    """Remove code blocks, command/path inline code, URLs, file paths, and `labmemo <subcmd>` calls."""
    cleaned = _FENCED_CODE_RE.sub(" ", text)

    def _keep_simple_code(m: re.Match[str]) -> str:
        inner = m.group(1).strip()
        if any(ch in inner for ch in (" ", "\t", "/", "\\", "--", ":")):
            return " "
        return f" {inner} "

    cleaned = _INLINE_CODE_RE.sub(_keep_simple_code, cleaned)
    cleaned = _LABMEMO_CLI_RE.sub(" ", cleaned)
    cleaned = _PATH_SPAN_RE.sub(" ", cleaned)
    return cleaned


def _match_mentioned_projects(cfg: LabmemoConfig, prompt_text: str) -> list[tuple[BundleConfig, str]]:
    """Return projects whose registered name or alias appears in prompt_text (deterministic boundary match)."""
    if not prompt_text.strip():
        return []
    scan_text = _strip_non_mention_spans(prompt_text)
    if not scan_text.strip():
        return []
    matches: list[tuple[BundleConfig, str]] = []
    low_prompt = scan_text.lower()
    for b_cfg, pname, aliases, _ in _list_all_projects(cfg, include_summaries=False):
        terms = [pname, *aliases]
        hit = False
        for term in terms:
            t = term.strip()
            if len(t) < 2:
                continue
            if _ASCII_WORD_RE.match(t):
                pat = rf"(?<![A-Za-z0-9_.-]){re.escape(t)}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_])"
                if re.search(pat, scan_text, re.IGNORECASE):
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
    cfg = load_config(cwd=here, discover_cwd=False)
    if not cfg.bundles:
        return ""
    sid = _session_key(payload, here)
    source = str(payload.get("source") or payload.get("reason") or "").strip().lower()

    prompt_block = ""
    if source == "compact":
        prompts = _read_recent_prompts(cfg.state_dir, sid, MAX_COMPACT_PROMPTS_CHARS)
        if prompts:
            prompt_block = f"\n## user prompts before compaction\n{prompts}"

    bundle: BundleConfig | None = None
    project = ""
    with contextlib.suppress(ConfigError):
        bundle, project = cfg.resolve_project(None, here)

    base = ""
    used_project = False
    if bundle is not None and project:
        proj_budget = (
            max(800, MAX_COMPACT_TOTAL_CHARS - len(prompt_block))
            if source == "compact"
            else MAX_START_PROJECT_CHARS
        )
        base = _build_project_context(cfg, bundle, project, include_shared_rules=True, budget=proj_budget)
        if base:
            used_project = True

            def _mark_proj(st: dict[str, Any]) -> None:
                st["shown_projects"] = [_project_key(bundle.name, project)]
                st["shown_incidents"] = []

            _update_session_state(cfg.state_dir, sid, _mark_proj)

    if not used_project:
        prev_state = _load_session_state(cfg.state_dir, sid)
        restored_blocks: list[str] = []
        restored_names: list[str] = []
        total_base_budget = (
            max(900, MAX_COMPACT_TOTAL_CHARS - len(prompt_block))
            if source == "compact"
            else MAX_START_SHARED_CHARS
        )
        if source == "compact" and prev_state["shown_projects"]:
            targets = prev_state["shown_projects"][-3:]
            shared_cap = min(850, max(450, total_base_budget // 4))
            shared_blk = _build_shared_start_context(cfg, budget=shared_cap)
            rem_for_projs = max(360, total_base_budget - (len(shared_blk) + 1 if shared_blk else 0))
            per_proj = max(320, (rem_for_projs - len(targets)) // max(1, len(targets)))
            for entry in targets:
                bname, pname = _parse_project_key(entry)
                if not bname or not pname:
                    continue
                with contextlib.suppress(ConfigError):
                    b_p, resolved_p = cfg.resolve_project(f"{bname}/{pname}")
                    blk = _build_project_context(cfg, b_p, resolved_p, include_shared_rules=False, budget=per_proj)
                    if blk:
                        restored_blocks.append(blk)
                        restored_names.append(_project_key(b_p.name, resolved_p))
            if not restored_blocks:
                shared_blk = _build_shared_start_context(cfg, budget=total_base_budget)
        else:
            shared_blk = _build_shared_start_context(cfg, budget=total_base_budget)
        parts = [p for p in [shared_blk, *restored_blocks] if p]
        base = _trim("\n".join(parts), total_base_budget)
        if not base and not prompt_block:
            return ""

        def _mark_shared(st: dict[str, Any]) -> None:
            st["shown_incidents"] = []
            st["shown_projects"] = restored_names if source == "compact" else []

        _update_session_state(cfg.state_dir, sid, _mark_shared)

    if source == "compact":
        if prompt_block:
            return f"{base}{prompt_block}" if base else prompt_block.lstrip("\n")
        return _trim(base, MAX_COMPACT_TOTAL_CHARS)
    return _trim(base, MAX_START_PROJECT_CHARS if used_project else MAX_START_SHARED_CHARS)


def build_prompt_context(payload: dict[str, Any], *, cwd: str = "") -> str:
    """Record prompt silently; emit project context ONLY on first mention of an unshown project name/alias."""
    here = str(payload.get("cwd") or cwd or os.getcwd())
    cfg = load_config(cwd=here, discover_cwd=False)
    raw_prompt = str(
        payload.get("prompt") or payload.get("user_prompt") or payload.get("message") or payload.get("lastUserInput") or ""
    )
    prompt_text = _strip_system_notifications(raw_prompt)
    sid = _session_key(payload, here)
    _record_prompt(cfg.state_dir, sid, prompt_text)
    if not prompt_text or not cfg.bundles:
        return ""

    matched = _match_mentioned_projects(cfg, prompt_text)
    if not matched:
        return ""

    st = _load_session_state(cfg.state_dir, sid)
    shown_keys = {item.strip().lower() for item in st["shown_projects"] if isinstance(item, str) and "/" in item}
    unshown = [(b, p) for b, p in matched if _project_key(b.name, p).lower() not in shown_keys]
    if not unshown:
        return ""

    blocks: list[str] = []
    newly_shown: list[str] = []
    chosen = unshown[:2]
    per_budget = MAX_PROMPT_PROJECT_CHARS if len(chosen) == 1 else (MAX_PROMPT_PROJECT_CHARS - 8) // 2
    for b_cfg, pname in chosen:
        blk = _build_project_context(cfg, b_cfg, pname, include_shared_rules=False, budget=per_budget)
        if blk:
            blocks.append(blk)
            newly_shown.append(_project_key(b_cfg.name, pname))
    if not blocks:
        return ""

    _update_session_state(cfg.state_dir, sid, lambda s: s["shown_projects"].extend(newly_shown))
    return _trim("\n".join(blocks), MAX_PROMPT_PROJECT_CHARS)


def _extract_patch_paths(text: str) -> list[str]:
    return [m.group(1).strip() for m in _PATCH_FILE_RE.finditer(text) if m.group(1).strip()]


def _extract_target_paths(payload: dict[str, Any]) -> list[str]:
    raw_ti = payload.get("tool_input")
    if raw_ti is None and isinstance(payload.get("toolCall"), dict):
        raw_ti = payload["toolCall"].get("args")
    found: list[str] = []
    if isinstance(raw_ti, str):
        found.extend(_extract_patch_paths(raw_ti))
    else:
        ti = raw_ti if isinstance(raw_ti, dict) else payload
        if isinstance(ti, dict):
            for key in _PATH_KEYS:
                val = ti.get(key)
                if isinstance(val, str) and val.strip():
                    found.append(val.strip())
            for pkey in ("patch", "input", "command", "raw"):
                pval = ti.get(pkey)
                if isinstance(pval, str) and "*** " in pval:
                    found.extend(_extract_patch_paths(pval))
    return list(dict.fromkeys(found))


def _extract_tool_name(payload: dict[str, Any]) -> str:
    if isinstance(payload.get("tool_name"), str) and payload["tool_name"].strip():
        return payload["tool_name"].strip()
    if isinstance(payload.get("toolCall"), dict):
        name = payload["toolCall"].get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return ""


def build_pretool_context(payload: dict[str, Any], *, cwd: str = "") -> str:
    """Emit matching incident prevention rules at most once per session per incident."""
    tname = _extract_tool_name(payload)
    if tname and tname.lower() not in _EDIT_TOOLS:
        return ""
    paths = _extract_target_paths(payload)
    if not paths:
        return ""
    here = str(payload.get("cwd") or cwd or os.getcwd())
    here_path = Path(here).resolve()
    cfg = load_config(cwd=here, discover_cwd=False)
    if not cfg.bundles:
        return ""
    sid = _session_key(payload, here)
    st = _load_session_state(cfg.state_dir, sid)
    already_shown = set(st["shown_incidents"])

    resolved_targets: list[tuple[str, Path, str, str]] = []
    target_projects: set[str] = set()
    for target in paths:
        t_path = Path(target)
        resolved_t = t_path.resolve() if t_path.is_absolute() else (here_path / t_path).resolve()
        target_bundle = ""
        target_project = ""
        with contextlib.suppress(ConfigError):
            b_t, target_project = cfg.resolve_project(None, resolved_t)
            target_bundle = b_t.name
        resolved_targets.append((target, resolved_t, target_bundle, target_project))
        if target_project:
            target_projects.add(target_project)

    lines: list[str] = []
    newly_shown: list[str] = []
    seen = set(already_shown)
    used_chars = 0
    with MemoIndex(cfg) as idx:
        idx.sync_incidents(projects=target_projects)
        for target, resolved_t, target_bundle, target_project in resolved_targets:
            hits = idx.rules_for_path(
                str(resolved_t),
                project=target_project,
                shared_only=not bool(target_project),
            )
            if not hits and target != str(resolved_t):
                hits = idx.rules_for_path(
                    target,
                    project=target_project,
                    shared_only=not bool(target_project),
                )
            for hit in hits:
                if target_bundle and hit.get("project") and hit.get("bundle", "").lower() != target_bundle.lower():
                    continue
                uid = hit["concept_uid"]
                if uid in seen:
                    continue
                tag = "[labmemo incident (unverified)]" if hit.get("trust_tier") == "unverified" else "[labmemo incident]"
                line = f"{tag} {Path(target).name}: {hit['rule']} ({hit['abs_path']})"
                cost = len(line) + (1 if lines else 0)
                if lines and used_chars + cost > MAX_PRETOOL_CHARS:
                    continue
                if not lines and len(line) > MAX_PRETOOL_CHARS:
                    line = _trim(line, MAX_PRETOOL_CHARS)
                    cost = len(line)
                seen.add(uid)
                newly_shown.append(uid)
                lines.append(line)
                used_chars += cost
                if len(lines) >= 3:
                    break
            if len(lines) >= 3:
                break
    if not lines:
        return ""
    _update_session_state(cfg.state_dir, sid, lambda s: s["shown_incidents"].extend(newly_shown))
    return "\n".join(lines)


def _extract_error_text(payload: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("error", "stderr", "error_message"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    resp = payload.get("tool_response")
    if resp is None and "result" in payload:
        resp = payload.get("result")
    ev_low = str(payload.get("hook_event_name") or payload.get("hookEventName") or "").lower()
    tname_low = _extract_tool_name(payload).lower()
    top_ok = (
        (isinstance(payload.get("exit_code"), int) and payload["exit_code"] == 0)
        or (isinstance(payload.get("exitCode"), int) and payload["exitCode"] == 0)
    )
    top_err = bool(
        payload.get("is_error")
        or payload.get("isError")
        or str(payload.get("status") or "").lower() == "error"
        or (isinstance(payload.get("exit_code"), int) and payload["exit_code"] != 0)
        or (isinstance(payload.get("exitCode"), int) and payload["exitCode"] != 0)
    )
    if isinstance(resp, str):
        s_resp = resp.strip()
        if s_resp.startswith("{") and s_resp.endswith("}"):
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads(s_resp)
                if isinstance(parsed, dict):
                    resp = parsed
    if isinstance(resp, dict):
        is_err = bool(
            top_err
            or resp.get("is_error")
            or resp.get("isError")
            or resp.get("error")
            or str(resp.get("status") or "").lower() == "error"
            or (isinstance(resp.get("exit_code"), int) and resp["exit_code"] != 0)
            or (isinstance(resp.get("exitCode"), int) and resp["exitCode"] != 0)
        )
        if is_err or ev_low == "posttoolusefailure":
            for k in ("error", "stderr", "output", "stdout", "message"):
                val = resp.get(k)
                if isinstance(val, str) and val.strip():
                    parts.append(val.strip())
    elif isinstance(resp, str) and resp.strip():
        if ev_low == "posttoolusefailure" or top_err:
            parts.append(resp.strip())
        elif ev_low == "posttooluse" and not top_ok and tname_low in _SHELL_TOOLS and not _SHELL_OK_RE.search(resp):
            parts.append(resp.strip())
    return "\n".join(parts)


def build_posttool_context(payload: dict[str, Any], *, cwd: str = "") -> str:
    err_text = _extract_error_text(payload)
    if not err_text:
        return ""
    here = str(payload.get("cwd") or cwd or os.getcwd())
    cfg = load_config(cwd=here, discover_cwd=False)
    if not cfg.bundles:
        return ""
    active_bundle = ""
    active_project = ""
    with contextlib.suppress(ConfigError):
        b_act, active_project = cfg.resolve_project(None, here)
        active_bundle = b_act.name
    target_pairs: list[tuple[str, str]] = []
    if active_project:
        target_pairs.append((active_bundle, active_project))
    else:
        sid = _session_key(payload, here)
        st = _load_session_state(cfg.state_dir, sid)
        for item in st.get("shown_projects") or []:
            if not isinstance(item, str) or not item.strip():
                continue
            pair = _parse_project_key(item)
            if pair[1] and pair not in target_pairs:
                target_pairs.append(pair)
    lines: list[str] = []
    seen_uids: set[str] = set()
    with MemoIndex(cfg) as idx:
        idx.sync_incidents(projects={p for _, p in target_pairs})
        if target_pairs:
            for bname, proj in target_pairs:
                for hit in idx.rules_for_path("", project=proj, error_text=err_text, shared_only=False):
                    if bname and hit.get("project") and hit.get("bundle", "").lower() != bname.lower():
                        continue
                    uid = hit["concept_uid"]
                    if uid in seen_uids:
                        continue
                    seen_uids.add(uid)
                    tag = "[labmemo incident (unverified)]" if hit.get("trust_tier") == "unverified" else "[labmemo incident]"
                    lines.append(f"{tag} {hit['rule']} ({hit['abs_path']})")
                    if len(lines) >= 2:
                        break
                if len(lines) >= 2:
                    break
        else:
            for hit in idx.rules_for_path("", project="", error_text=err_text, shared_only=True)[:2]:
                tag = "[labmemo incident (unverified)]" if hit.get("trust_tier") == "unverified" else "[labmemo incident]"
                lines.append(f"{tag} {hit['rule']} ({hit['abs_path']})")
    return _trim("\n".join(lines), MAX_POSTTOOL_CHARS) if lines else ""


def _agy_inject(texts: list[str]) -> str:
    clean = [x for x in texts if x]
    if not clean:
        return ""
    return json.dumps(
        {"injectSteps": [{"systemMessage": {"systemMessage": "\n\n".join(clean)}}]},
        ensure_ascii=False,
    )


def _agy_transcript_progress(st: dict[str, Any], path: str) -> tuple[bool, str]:
    if not path:
        return False, ""
    seen = st.get("agy_tx")
    first = not isinstance(seen, dict) or seen.get("path") != path
    if first:
        seen = {"path": path, "off": 0, "input": ""}
    compacted, newest, off = False, str(seen.get("input") or ""), int(seen.get("off") or 0)
    try:
        with open(path, "rb") as fh:
            if os.fstat(fh.fileno()).st_size < off:
                off, first = 0, True
            fh.seek(off)
            data = fh.read()
    except (OSError, ValueError):
        return False, newest
    data = data[: data.rfind(b"\n") + 1]
    for line in data.splitlines():
        if b"CHECKPOINT" not in line and b"USER_INPUT" not in line:
            continue
        with contextlib.suppress(ValueError):
            rec = json.loads(line)
            if isinstance(rec, dict):
                if rec.get("type") == "CHECKPOINT":
                    compacted = True
                elif rec.get("type") == "USER_INPUT":
                    newest = f"{rec.get('step_index')} {rec.get('created_at')}"
    if first or compacted or len(data) > _AGY_REREAD:
        st["agy_tx"] = {"path": path, "off": off + len(data), "input": newest}
    return compacted and not first, newest


def _agy_is_repeated_prompt(st: dict[str, Any], prompt: str, newest: str) -> bool:
    digest = hashlib.sha256(prompt.encode("utf-8", "replace")).hexdigest()[:16]
    last = st.get("agy_prompt")
    if not isinstance(last, dict):
        last = {"digest": "", "input": "", "late": False}
    if last.get("digest") == digest and (newest == last.get("input") or last.get("late")):
        if newest != last.get("input"):
            st["agy_prompt"] = {"digest": digest, "input": newest, "late": False}
        return True
    st["agy_prompt"] = {"digest": digest, "input": newest, "late": newest == last.get("input")}
    return False


def _handle_agy_hook(payload: dict[str, Any], *, cwd: str = "") -> str:
    ev = str(payload.get("hookEventName") or payload.get("hook_event_name") or payload.get("event") or "").strip()
    ev_low = ev.lower()
    here = str(payload.get("cwd") or cwd or os.getcwd())
    conv_id = str(payload.get("conversationId") or "").strip()
    root_id = str(payload.get("rootConversationId") or conv_id).strip()
    sub_ctx = bool(conv_id and root_id and conv_id != root_id)
    queue_key = conv_id if sub_ctx else "root"

    norm_payload: dict[str, Any] = dict(payload)
    norm_payload["cwd"] = here
    if root_id:
        norm_payload["session_id"] = root_id

    cfg = load_config(cwd=here, discover_cwd=False)
    if not cfg.bundles:
        return ""
    sid = _session_key(norm_payload, here)

    if ev_low == "pretooluse":
        text = build_pretool_context(norm_payload, cwd=here)
        if text:
            def _enq_pre(st: dict[str, Any]) -> None:
                queues = st.setdefault("agy_queues", {})
                if isinstance(queues, dict):
                    queues.setdefault(queue_key, []).append(text)
            _update_session_state(cfg.state_dir, sid, _enq_pre)
        return ""

    if ev_low in ("posttooluse", "posttoolusefailure"):
        text = build_posttool_context(norm_payload, cwd=here)
        if text:
            def _enq_post(st: dict[str, Any]) -> None:
                queues = st.setdefault("agy_queues", {})
                if isinstance(queues, dict):
                    queues.setdefault(queue_key, []).append(text)
            _update_session_state(cfg.state_dir, sid, _enq_post)
        return ""

    if ev_low == "sessionstart":
        if sub_ctx:
            return ""
        st_before = _load_session_state(cfg.state_dir, sid)
        src = str(payload.get("source") or ("resume" if st_before.get("agy_started") else "startup"))
        text = build_start_context({**norm_payload, "source": src}, cwd=here)
        drained: list[str] = []

        def _mark_start(st: dict[str, Any]) -> None:
            st["agy_started"] = True
            queues = st.get("agy_queues")
            if isinstance(queues, dict) and queue_key in queues:
                q = queues.pop(queue_key, [])
                if isinstance(q, list):
                    drained.extend(str(x) for x in q if str(x).strip())

        _update_session_state(cfg.state_dir, sid, _mark_start)
        return _agy_inject([*drained, *([text] if text else [])])

    if ev_low == "preinvocation":
        tx_path = str(payload.get("transcriptPath") or "").strip()
        texts: list[str] = []
        compacted = False
        newest = ""
        is_new_prompt = False
        prompt_text = str(payload.get("lastUserInput") or "")

        if not sub_ctx:
            st_cur = _load_session_state(cfg.state_dir, sid)
            tx_before = st_cur.get("agy_tx")
            compacted, newest = _agy_transcript_progress(st_cur, tx_path)
            pr_before = st_cur.get("agy_prompt")
            if payload.get("invocationNum") == 0 and prompt_text.strip():
                is_new_prompt = not _agy_is_repeated_prompt(st_cur, prompt_text, newest)
            if st_cur.get("agy_tx") != tx_before or st_cur.get("agy_prompt") != pr_before:
                tx_snap = st_cur.get("agy_tx")
                pr_snap = st_cur.get("agy_prompt")

                def _save_meta(st: dict[str, Any]) -> None:
                    if tx_snap is not None:
                        st["agy_tx"] = tx_snap
                    if pr_snap is not None:
                        st["agy_prompt"] = pr_snap

                _update_session_state(cfg.state_dir, sid, _save_meta)

            if compacted:
                c_txt = build_start_context({**norm_payload, "source": "compact"}, cwd=here)
                if c_txt:
                    texts.append(c_txt)
            if is_new_prompt:
                p_txt = build_prompt_context({**norm_payload, "prompt": prompt_text}, cwd=here)
                if p_txt:
                    texts.append(p_txt)

        drained_pre: list[str] = []
        st_check = _load_session_state(cfg.state_dir, sid)
        queues_check = st_check.get("agy_queues")
        if isinstance(queues_check, dict) and queues_check.get(queue_key):
            def _drain(st: dict[str, Any]) -> None:
                queues = st.get("agy_queues")
                if isinstance(queues, dict):
                    q = queues.pop(queue_key, [])
                    if isinstance(q, list):
                        drained_pre.extend(str(x) for x in q if str(x).strip())

            _update_session_state(cfg.state_dir, sid, _drain)
        return _agy_inject([*drained_pre, *texts])

    return ""


def handle_hook(event: str, payload: dict[str, Any], *, client: str = "plain", cwd: str = "") -> str:
    ev = event.strip().lower()
    if ev == "agy" or client == "agy":
        return _handle_agy_hook(payload, cwd=cwd)
    raw_ev = str(payload.get("hook_event_name") or payload.get("hookEventName") or payload.get("event") or "").strip().lower()
    if ev in ("claude", "codex"):
        client = ev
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
        hook_name = "PostToolUse" if raw_ev == "posttooluse" else "PostToolUseFailure"
    else:
        return ""

    if not text:
        return ""
    if client in ("claude", "codex"):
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
        pass
    return 0
