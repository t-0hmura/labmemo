"""Minimal read-only hook (never blocks, no shell parsing, O(1) index reads, 10,000 -> 8,000 char overflow buffer)."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import sys
import traceback
from pathlib import Path
from typing import Any, Callable

from .config import (
    BundleConfig,
    ConfigError,
    LabmemoConfig,
    acquire_flock,
    atomic_write,
    default_bundle_dir,
    default_state_dir,
    ensure_private_dir,
    is_safe_bundle_path,
    load_config,
    release_flock,
)
from .index import MemoIndex
from .okf import (
    BULLET_TRUST_KEY,
    BULLET_TRUST_PER_BULLET,
    OVERFLOW_TARGET_CHARS,
    OVERFLOW_TRIGGER_CHARS,
    extract_project_one_liner,
    frontmatter_trust_tier,
    split_frontmatter,
    utc_now_iso,
)
from .text import detect_secret, short_hash, split_lines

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
_TOC_HEADING_RE = re.compile(r"^##\s+(?:目次|Contents)$", re.I)
_OVERVIEW_PLACEHOLDERS = frozenset(
    {
        "目的を 2〜4 文で記載する。",
        "Describe the goal and current conclusion in 2-4 sentences.",
        "（移行元 AGENTS.md から抽出）",
        "(Extracted from legacy AGENTS.md)",
        "- 初期登録済み。",
        "- Initialized.",
        "- 移行済み。",
        "- Migrated.",
        "- なし",
        "- None",
    }
)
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


def _strip_html_comments(text: str) -> str:
    return _HTML_COMMENT_RE.sub("", text).strip()


def _safe_session_id(raw: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", (raw or "default").strip()).strip("._")
    return (clean or "default")[:80]


def _cleanup_legacy_turns(state_dir: Path) -> None:
    """Remove obsolete turns/ prompt logs left by <= v1.0.1 without traversing symlinks."""
    tdir = state_dir / "turns"
    try:
        if tdir.is_symlink():
            tdir.unlink()
        elif tdir.is_dir():
            shutil.rmtree(tdir, ignore_errors=True)
    except OSError:
        pass


def _session_file(state_dir: Path, session_id: str) -> Path:
    ensure_private_dir(state_dir)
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
            st["shown_projects"] = list(dict.fromkeys(st.get("shown_projects", [])))[-200:]
            st["shown_incidents"] = list(dict.fromkeys(st.get("shown_incidents", [])))[-500:]
            atomic_write(sf, json.dumps(st, ensure_ascii=False) + "\n", private=True)
            return st
        finally:
            release_flock(lfh.fileno())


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
    per_bullet = bool(fm and str(fm.get(BULLET_TRUST_KEY) or "").strip().lower() == BULLET_TRUST_PER_BULLET)
    file_unverified = frontmatter_trust_tier(fm) == "unverified"
    is_unverified = (not per_bullet) and file_unverified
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
            if file_unverified and not rule_clean.lower().startswith("[unverified]"):
                bullets.append(f"- [unverified] {rule_clean}")
            else:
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


def _parse_project_overview(pidx: Path, bundle_root: Path | None = None) -> list[str]:
    """O(1) read of hand-written prose sections in projects/<name>/index.md (excludes auto-managed TOC)."""
    if not pidx.is_file():
        return []
    if bundle_root is not None and not is_safe_bundle_path(pidx, bundle_root):
        return []
    try:
        text = pidx.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    _, body, _ = split_frontmatter(text)
    body = _HTML_COMMENT_RE.sub("", body)

    sections: list[tuple[str | None, list[str]]] = []
    cur_heading: str | None = None
    cur_lines: list[str] = []
    saw_h1 = False
    in_fence = False
    for raw in split_lines(body):
        r = raw.rstrip()
        s = r.strip()
        if s.startswith("```"):
            in_fence = not in_fence
            cur_lines.append(r)
            continue
        if in_fence:
            cur_lines.append(r)
            continue
        if not s:
            continue
        if cur_heading is None and not cur_lines and not saw_h1 and s.startswith("# ") and not s.startswith("## "):
            saw_h1 = True
            continue
        if s.startswith("## ") and not s.startswith("### "):
            sections.append((cur_heading, cur_lines))
            cur_heading = s
            cur_lines = []
            continue
        if s in _OVERVIEW_PLACEHOLDERS:
            continue
        cur_lines.append(r)
    sections.append((cur_heading, cur_lines))

    out: list[str] = []
    for heading, content in sections:
        if heading is not None and _TOC_HEADING_RE.match(heading):
            continue
        if not any(not ln.lstrip().startswith("#") for ln in content):
            continue
        if heading is not None:
            out.append(heading)
        out.extend(content)
    return out


def _build_project_memory_index(pdir: Path, bundle_root: Path | None = None) -> str:
    """O(1) Level-1 memory index built strictly from pre-generated index.md files (zero rglob, untruncated)."""
    hdr = "## memory index (pull via `labmemo search` / `show`)"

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
    note_labels = [lbl for lbl, _, _ in n_items] + [
        f"{lbl}({_extract_count(extra)})" for lbl, _, extra in n_subdirs if _extract_count(extra) > 0
    ]

    i_subdirs, i_items = _parse_okf_index(pdir / "incidents" / "index.md", bundle_root)
    inc_cnt = len(i_items) + sum(_extract_count(extra) for _, _, extra in i_subdirs)

    _, c_items = _parse_okf_index(pdir / "conflicts" / "index.md", bundle_root)

    out: list[str] = [hdr]
    if c_items:
        out.append(f"- open conflicts ({len(c_items)}): resolve with teammate via `labmemo status` / `show`")
    if dec_topics:
        total_dec = sum(cnt for _, cnt in dec_topics)
        shown = [f"{lbl}({cnt})" for lbl, cnt in dec_topics]
        out.append(f"- decisions ({total_dec}): " + " / ".join(shown))
    if rej_count:
        out.append(f'- rejected ({rej_count}): pull via `labmemo search "<query>" --type rejected`')
    if note_labels:
        out.append("- notes: " + " / ".join(note_labels))
    if inc_cnt:
        out.append(f"- incidents ({inc_cnt}): prevention rules surface automatically on edit/error")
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


def _build_shared_memory_index(cfg: LabmemoConfig) -> list[str]:
    """O(1) shared notes & bookshelf index across bundles (reads only top-level index.md files, untruncated)."""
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

    if not note_labels and not shelf_topics:
        return []
    out_s: list[str] = ["## shared memory index (pull via `labmemo search`)"]
    if note_labels:
        out_s.append("- notes: " + " / ".join(note_labels))
    if shelf_topics:
        merged: dict[str, int] = {}
        for lbl, cnt in shelf_topics:
            merged[lbl] = merged.get(lbl, 0) + cnt
        ordered = sorted(merged.items(), key=lambda kv: (-kv[1], kv[0]))
        out_s.append("- bookshelf: " + " / ".join(f"{lbl}({cnt})" for lbl, cnt in ordered))
    return out_s if len(out_s) > 1 else []


def _build_project_parts(
    cfg: LabmemoConfig,
    bundle: BundleConfig,
    project: str,
    *,
    include_shared_rules: bool = True,
) -> tuple[list[str], list[str], bool]:
    """Build (priority_lines, overview_lines, index_oversized) for one project.

    Priority order ensures safety constraints, open conflicts, and the memory index
    precede hand-written overview prose and survive any >10,000-char overflow adjustment.
    """
    pdir = bundle.path / "projects" / project
    pidx = pdir / "index.md"
    if not pdir.is_dir() or not is_safe_bundle_path(pdir, bundle.path):
        return [], [], False

    index_oversized = False
    if pidx.is_file() and is_safe_bundle_path(pidx, bundle.path):
        with contextlib.suppress(OSError):
            raw_idx = pidx.read_text(encoding="utf-8", errors="replace")
            index_oversized = _measure_chars(raw_idx) > OVERFLOW_TRIGGER_CHARS

    pri: list[str] = [f"[labmemo] project: {project} ({pidx})"]

    open_conflicts = _collect_open_conflicts_from_index(pdir / "conflicts" / "index.md", bundle.path)
    if open_conflicts:
        pri.append("## open conflicts (agree with teammate before merging)")
        for lbl, cpath in open_conflicts:
            pri.append(f"- {lbl} ({cpath})")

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
    if bullets:
        pri.append("## constraints")
        pri.extend(bullets)

    mem_idx = _build_project_memory_index(pdir, bundle.path)
    if mem_idx:
        pri.append(mem_idx)

    overview = _parse_project_overview(pidx, bundle.path)
    low = ["## overview", *overview] if overview else []
    return pri, low, index_oversized


def _build_project_context(
    cfg: LabmemoConfig,
    bundle: BundleConfig,
    project: str,
    *,
    include_shared_rules: bool = True,
) -> str:
    pri, low, _ = _build_project_parts(cfg, bundle, project, include_shared_rules=include_shared_rules)
    if not pri and not low:
        return ""
    return "\n".join([*pri, *low])


def _measure_chars(text: str) -> int:
    if not text:
        return 0
    return max(len(text), len(text.encode("utf-16-le")) // 2)


def _lines_cost(lines: list[str]) -> int:
    if not lines:
        return 0
    return sum(_measure_chars(ln) for ln in lines) + (len(lines) - 1)


def _take_whole_lines(lines: list[str], budget: int) -> list[str]:
    if budget <= 0 or not lines:
        return []
    kept: list[str] = []
    used = 0
    in_fence = False
    for ln in lines:
        add_cost = _measure_chars(ln) + (1 if kept else 0)
        toggles = ln.strip().startswith("```")
        next_in_fence = (not in_fence) if toggles else in_fence
        close_reserve = 4 if next_in_fence else 0
        if used + add_cost + close_reserve > budget:
            break
        kept.append(ln)
        used += add_cost
        in_fence = next_in_fence
    if in_fence:
        kept.append("```")
    while kept and kept[-1].lstrip().startswith("#") and not in_fence:
        kept.pop()
    return kept


def _fit_hook_blocks(
    blocks: list[tuple[list[str], list[str], str, bool]],
    *,
    trigger: int = OVERFLOW_TRIGGER_CHARS,
    target: int = OVERFLOW_TARGET_CHARS,
) -> str:
    """Emit blocks untouched when <= trigger (10,000 chars); otherwise trim whole lines to <= target (8,000 chars)."""
    clean_blocks = [(pri, low, pname, ov) for pri, low, pname, ov in blocks if pri or low]
    if not clean_blocks:
        return ""
    full_text = "\n".join(ln for pri, low, _, _ in clean_blocks for ln in (*pri, *low))
    if _measure_chars(full_text) <= trigger:
        return full_text

    pnames = [p for _, _, p, _ in clean_blocks if p]
    oversized_p = [p for _, _, p, ov in clean_blocks if p and ov]
    status_cmd = f"labmemo status {pnames[0]}" if len(pnames) == 1 else "labmemo status <project>"
    if oversized_p:
        p_tag = ", ".join(oversized_p[:3])
        notice = (
            f"[labmemo note] Hook output exceeded {trigger:,} chars and was adjusted to <= {target:,} chars; "
            f"run `{status_cmd}` for full overview and compact `index.md` ({p_tag}) to <= {target:,} chars "
            "by moving completed items to `log.md`."
        )
    else:
        notice = (
            f"[labmemo note] Hook output exceeded {trigger:,} chars and was adjusted to <= {target:,} chars; "
            f"run `{status_cmd}` for full project context."
        )

    avail = max(0, target - _measure_chars(notice) - 1)
    all_pri = [ln for pri, _, _, _ in clean_blocks for ln in pri]
    pri_cost = _lines_cost(all_pri)
    if pri_cost > avail:
        kept_pri = _take_whole_lines(all_pri, avail)
        return "\n".join([*kept_pri, notice]) if kept_pri else notice

    rem = avail - pri_cost
    kept_low_by_idx: dict[int, list[str]] = {}
    pending = [i for i, (_, low, _, _) in enumerate(clean_blocks) if low]
    costs = {i: _lines_cost(clean_blocks[i][1]) + (1 if clean_blocks[i][0] else 0) for i in pending}

    while pending and rem > 0:
        share = rem // len(pending)
        fit_now = [i for i in pending if costs[i] <= share]
        if not fit_now:
            break
        for i in fit_now:
            kept_low_by_idx[i] = list(clean_blocks[i][1])
            rem -= costs[i]
            pending.remove(i)

    for idx_pos, i in enumerate(pending):
        left = len(pending) - idx_pos
        share = rem // left if left > 0 else 0
        sep = 1 if clean_blocks[i][0] else 0
        sub = _take_whole_lines(clean_blocks[i][1], share - sep)
        if sub:
            kept_low_by_idx[i] = sub
            rem -= _lines_cost(sub) + sep

    out_lines: list[str] = []
    for i, (pri, _, _, _) in enumerate(clean_blocks):
        out_lines.extend(pri)
        if i in kept_low_by_idx:
            out_lines.extend(kept_low_by_idx[i])
    out_lines.append(notice)
    return "\n".join(out_lines)


def _fit_plain_hook_text(
    text: str,
    *,
    trigger: int = OVERFLOW_TRIGGER_CHARS,
    target: int = OVERFLOW_TARGET_CHARS,
    hint: str = "labmemo status",
) -> str:
    if not text or _measure_chars(text) <= trigger:
        return text
    notice = (
        f"[labmemo note] Hook output exceeded {trigger:,} chars and was adjusted to <= {target:,} chars; "
        f"run `{hint}` for remaining details."
    )
    avail = max(0, target - _measure_chars(notice) - 1)
    kept = _take_whole_lines(split_lines(text), avail)
    return "\n".join([*kept, notice]) if kept else notice


def _is_personal_bundle(
    cfg: LabmemoConfig,
    b_cfg: BundleConfig,
    def_dir: Path,
    bound_by_bundle: dict[str, set[str]],
) -> bool:
    """Return True when all projects in b_cfg belong to the user (personal bundle).

    Additional/shared bundles auto-surface only projects bound in the user's local config.json,
    keeping other teammates' projects pull-only via `labmemo search`, `map`, and `status`.
    """
    if b_cfg.readonly:
        return False
    if b_cfg.path == def_dir or b_cfg.name.lower() == "personal":
        return True
    if len(cfg.bundles) == 1 and not bound_by_bundle.get(b_cfg.name.lower()):
        return True
    return False


def _list_all_projects(
    cfg: LabmemoConfig, *, include_summaries: bool = True
) -> list[tuple[BundleConfig, str, tuple[str, ...], str]]:
    """Collect hook-target projects (all personal projects + locally bound shared-bundle projects)."""
    def_dir = default_bundle_dir()
    bound_by_bundle: dict[str, set[str]] = {}
    aliases_by_key: dict[tuple[str, str], tuple[str, ...]] = {}
    for p in cfg.projects:
        b_low = p.bundle.lower()
        p_low = p.name.lower()
        bound_by_bundle.setdefault(b_low, set()).add(p_low)
        aliases_by_key[(b_low, p_low)] = p.aliases

    found: dict[tuple[Path, str], tuple[BundleConfig, str, tuple[str, ...], str]] = {}
    seen_roots: set[Path] = set()
    for b_cfg in cfg.bundles:
        if b_cfg.path in seen_roots or not b_cfg.path.is_dir():
            continue
        seen_roots.add(b_cfg.path)
        personal_b = _is_personal_bundle(cfg, b_cfg, def_dir, bound_by_bundle)
        allowed_names = None if personal_b else bound_by_bundle.get(b_cfg.name.lower(), set())
        if allowed_names is not None and not allowed_names:
            continue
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
                if allowed_names is not None and d.name.lower() not in allowed_names:
                    continue
                key = (b_cfg.path, d.name.lower())
                if key in found:
                    continue
                one = ""
                if include_summaries:
                    cached_one = summaries.get(d.name.lower(), "")
                    if cached_one and not cached_one.endswith("…"):
                        one = cached_one
                    else:
                        one = extract_project_one_liner(d / "index.md")
                aliases = aliases_by_key.get((b_cfg.name.lower(), d.name.lower()), ())
                found[key] = (b_cfg, d.name, aliases, one)
    return sorted(found.values(), key=lambda x: (x[1].lower(), x[0].name.lower()))


def _build_shared_start_parts(cfg: LabmemoConfig) -> tuple[list[str], list[str]]:
    """Shared (priority_lines, project_list_lines) emitted when starting in a parent/non-project directory."""
    if not cfg.bundles:
        return [], []
    primary = cfg.bundles[0]
    root_idx = primary.path / "index.md"
    shared_rules = _collect_shared_rules(cfg)
    projects = _list_all_projects(cfg, include_summaries=True)
    shared_idx = _build_shared_memory_index(cfg)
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
        return [], []

    pri = [f"[labmemo] shared bundle ({root_idx})"]
    if open_conflicts:
        pri.append("## open conflicts (needs user agreement)")
        for scope, lbl, cpath in open_conflicts:
            pri.append(f"- [{scope}] {lbl} ({cpath})")
    if shared_rules:
        pri.append("## shared constraints")
        pri.extend(shared_rules)
    pri.extend(shared_idx)

    low: list[str] = []
    if projects:
        low.append("## projects (mention by name or run `labmemo status <name>`)")
        name_counts: dict[str, int] = {}
        for _, pname, _, _ in projects:
            name_counts[pname.lower()] = name_counts.get(pname.lower(), 0) + 1
        for b_cfg, pname, aliases, one in projects:
            disp_name = f"{b_cfg.name}/{pname}" if name_counts.get(pname.lower(), 0) > 1 else pname
            alias_s = f" ({', '.join(aliases)})" if aliases else ""
            entry = f"- {disp_name}{alias_s}" + (f": {one}" if one else "")
            low.append(entry)
    return pri, low


def _build_shared_start_context(cfg: LabmemoConfig) -> str:
    pri, low = _build_shared_start_parts(cfg)
    if not pri and not low:
        return ""
    return _fit_hook_blocks([(pri, low, "", False)])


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
    _cleanup_legacy_turns(cfg.state_dir)
    if not cfg.bundles:
        return ""
    sid = _session_key(payload, here)
    source = str(payload.get("source") or payload.get("reason") or "").strip().lower()

    bundle: BundleConfig | None = None
    project = ""
    with contextlib.suppress(ConfigError):
        bundle, project = cfg.resolve_project(None, here)

    base = ""
    used_project = False
    if bundle is not None and project:
        pri, low, idx_ov = _build_project_parts(cfg, bundle, project, include_shared_rules=True)
        if pri or low:
            base = _fit_hook_blocks([(pri, low, project, idx_ov)])
            used_project = True

            def _mark_proj(st: dict[str, Any]) -> None:
                st["shown_projects"] = [_project_key(bundle.name, project)]
                st["shown_incidents"] = []

            _update_session_state(cfg.state_dir, sid, _mark_proj)

    if not used_project:
        prev_state = _load_session_state(cfg.state_dir, sid)
        blocks: list[tuple[list[str], list[str], str, bool]] = []
        restored_names: list[str] = []
        sh_pri, sh_low = _build_shared_start_parts(cfg)
        if sh_pri or sh_low:
            blocks.append((sh_pri, sh_low, "", False))
        if source == "compact" and prev_state["shown_projects"]:
            for entry in prev_state["shown_projects"]:
                bname, pname = _parse_project_key(entry)
                if not bname or not pname:
                    continue
                with contextlib.suppress(ConfigError):
                    b_p, resolved_p = cfg.resolve_project(f"{bname}/{pname}")
                    p_pri, p_low, p_ov = _build_project_parts(cfg, b_p, resolved_p, include_shared_rules=False)
                    if p_pri or p_low:
                        blocks.append((p_pri, p_low, resolved_p, p_ov))
                        restored_names.append(_project_key(b_p.name, resolved_p))
        base = _fit_hook_blocks(blocks)
        if not base:
            return ""

        def _mark_shared(st: dict[str, Any]) -> None:
            st["shown_incidents"] = []
            st["shown_projects"] = restored_names if source == "compact" else []

        _update_session_state(cfg.state_dir, sid, _mark_shared)

    return base


def build_prompt_context(payload: dict[str, Any], *, cwd: str = "") -> str:
    """Emit project context ONLY on first mention of an unshown project name/alias."""
    here = str(payload.get("cwd") or cwd or os.getcwd())
    cfg = load_config(cwd=here, discover_cwd=False)
    raw_prompt = str(
        payload.get("prompt") or payload.get("user_prompt") or payload.get("message") or payload.get("lastUserInput") or ""
    )
    prompt_text = _strip_system_notifications(raw_prompt)
    if not prompt_text or not cfg.bundles:
        return ""

    matched = _match_mentioned_projects(cfg, prompt_text)
    if not matched:
        return ""

    sid = _session_key(payload, here)

    st = _load_session_state(cfg.state_dir, sid)
    shown_keys = {item.strip().lower() for item in st["shown_projects"] if isinstance(item, str) and "/" in item}
    unshown = [(b, p) for b, p in matched if _project_key(b.name, p).lower() not in shown_keys]
    if not unshown:
        return ""

    blocks: list[tuple[list[str], list[str], str, bool]] = []
    newly_shown: list[str] = []
    for b_cfg, pname in unshown:
        p_pri, p_low, p_ov = _build_project_parts(cfg, b_cfg, pname, include_shared_rules=False)
        if p_pri or p_low:
            blocks.append((p_pri, p_low, pname, p_ov))
            newly_shown.append(_project_key(b_cfg.name, pname))
    if not blocks:
        return ""

    _update_session_state(cfg.state_dir, sid, lambda s: s["shown_projects"].extend(newly_shown))
    return _fit_hook_blocks(blocks)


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
                seen.add(uid)
                newly_shown.append(uid)
                lines.append(line)
    if not lines:
        return ""
    _update_session_state(cfg.state_dir, sid, lambda s: s["shown_incidents"].extend(newly_shown))
    return _fit_plain_hook_text("\n".join(lines), hint="labmemo for-path <file>")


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
        else:
            for hit in idx.rules_for_path("", project="", error_text=err_text, shared_only=True):
                uid = hit["concept_uid"]
                if uid in seen_uids:
                    continue
                seen_uids.add(uid)
                tag = "[labmemo incident (unverified)]" if hit.get("trust_tier") == "unverified" else "[labmemo incident]"
                lines.append(f"{tag} {hit['rule']} ({hit['abs_path']})")
    return _fit_plain_hook_text("\n".join(lines), hint="labmemo for-path <file>") if lines else ""


def _agy_inject(texts: list[str]) -> str:
    clean = [x for x in texts if x]
    if not clean:
        return ""
    combined = _fit_plain_hook_text("\n\n".join(clean), hint="labmemo status")
    return json.dumps(
        {"injectSteps": [{"systemMessage": {"systemMessage": combined}}]},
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


HOOK_ERROR_LOG_MAX_BYTES = 64 * 1024
HOOK_ERROR_LOG_KEEP_BYTES = 32 * 1024


def _is_broken_pipe(exc: BaseException) -> bool:
    if isinstance(exc, BrokenPipeError):
        return True
    if os.name == "nt" and isinstance(exc, OSError) and exc.errno in (errno.EINVAL, errno.EPIPE):
        return True
    return False


def _log_hook_error(exc: BaseException, *, event: str = "", fmt: str = "") -> None:
    """Append a sanitized, size-bounded diagnostic line to <state_dir>/hook-errors.log (never raises)."""
    with contextlib.suppress(Exception):
        sdir = ensure_private_dir(default_state_dir())
        log_path = sdir / "hook-errors.log"
        lock_path = sdir / ".hook-errors.lock"
        raw_msg = " ".join(str(exc).split())[:300]
        if detect_secret(raw_msg):
            raw_msg = "[redacted]"
        frames = traceback.extract_tb(exc.__traceback__) if exc.__traceback__ else []
        where = " -> ".join(f"{Path(fr.filename).name}:{fr.lineno}:{fr.name}" for fr in frames[-4:]) or "?"
        entry = (
            f"{utc_now_iso()} event={event or '?'} format={fmt or 'plain'} pid={os.getpid()} "
            f"{type(exc).__name__}: {raw_msg} [{where}]\n"
        ).encode("utf-8", errors="replace")

        with open(lock_path, "a+b") as lfh:
            locked = acquire_flock(lfh.fileno(), timeout=0.5)
            try:
                existing = log_path.read_bytes() if log_path.is_file() else b""
                combined = existing + entry
                if len(combined) > HOOK_ERROR_LOG_MAX_BYTES:
                    tail = combined[-HOOK_ERROR_LOG_KEEP_BYTES:]
                    nl = tail.find(b"\n")
                    combined = tail[nl + 1 :] if (0 <= nl < len(tail) - 1) else tail
                atomic_write(log_path, combined.decode("utf-8", errors="replace"), private=True)
            finally:
                if locked:
                    release_flock(lfh.fileno())


def fast_hook_main(args: list[str]) -> int:
    """Fast entrypoint for `labmemo hook <start|prompt|pretool|posttool|claude|codex|agy>`."""
    event = args[0] if args else ""
    fmt = "plain"
    cwd = ""
    try:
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
    except Exception as exc:
        if not _is_broken_pipe(exc):
            _log_hook_error(exc, event=event, fmt=fmt)
    return 0
