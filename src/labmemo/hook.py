"""Unified 3-event passive memory hooks for Claude Code, Codex CLI, and Antigravity (`agy`).

Events handled (<35 ms warm, zero tool denial, zero custom shell parser, zero Stop apology blocking):
1. ``SessionStart`` (and post-compaction resume): concise project status, constraints, domain rules,
   stale-premise alerts, and (if ``keep_prompts``) redacted user instructions from before compaction.
2. ``UserPromptSubmit`` (and ``agy`` turn-start ``PreInvocation``): up to 5 one-line pointers for named
   projects, record IDs, DOIs/arXiv IDs, papers, 2-keyword matches, and matching task/scene rules.
3. ``PreToolUse`` (write/edit/exec tools): past-failure ``Rule:`` lines for target files/directories
   plus matching task/scene ``Required`` / ``必須`` sections, emitted once per session.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time

from .config import ProjectSpec, Workspace, atomic_write, expand, load_workspace, locked_dir
from .db import MemoDB
from .text import SECRET_PATTERNS, short_hash

TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

_H2_RE = re.compile(r"^##\s+(.+?)\s*$")
_MUST_HEAD_RE = re.compile(r"^(?:Required|Must(?:\s+follow)?|必須)(?:[\s（(:：]|$)", re.I)

WRITE_OR_EXEC_TOOLS = frozenset(
    {
        "Edit",
        "Write",
        "MultiEdit",
        "NotebookEdit",
        "Bash",
        "exec_command",
        "apply_patch",
        "edit_file",
        "write_file",
        "write_to_file",
        "create_file",
        "replace_file_content",
        "multi_replace_file_content",
        "str_replace_editor",
        "run_command",
    }
)

_AGY_REREAD_BYTES = 256 << 10


def normalize_client_event(client: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize Claude Code, Codex CLI, and Antigravity (`agy`) hook JSON into one canonical dict."""
    if client == "agy":
        ev_raw = str(payload.get("hookEventName") or payload.get("hook_event_name") or "")
        tc = payload.get("toolCall") or {}
        t_name = str(tc.get("name") or payload.get("tool_name") or "")
        t_args = tc.get("args") or payload.get("tool_input") or {}
        if isinstance(t_args, str):
            try:
                t_args = json.loads(t_args)
            except ValueError:
                t_args = {}
        conv = str(payload.get("conversationId") or payload.get("session_id") or "default")
        root_conv = str(payload.get("rootConversationId") or conv)
        is_subagent = bool(conv and root_conv and conv != root_conv)
        if ev_raw == "PreInvocation":
            inv_num = int(payload.get("invocationNum") or 0)
            ev = "UserPromptSubmit" if (inv_num == 0 and not is_subagent) else "PreInvocationFollowup"
        else:
            ev = ev_raw
        prompt_val = str(
            payload.get("lastUserInput") or payload.get("userPrompt") or payload.get("prompt") or ""
        )
        return {
            "client": "agy",
            "event": ev,
            "raw_event": ev_raw,
            "session_id": root_conv,
            "agent_id": conv if is_subagent else "",
            "transcript_path": str(payload.get("transcriptPath") or ""),
            "cwd": str(payload.get("cwd") or os.getcwd()),
            "prompt": prompt_val,
            "source": str(payload.get("source") or ""),
            "tool_name": t_name,
            "tool_input": t_args if isinstance(t_args, dict) else {},
        }

    ev = str(payload.get("hook_event_name") or payload.get("hookEventName") or "")
    t_in = payload.get("tool_input") or {}
    if isinstance(t_in, str):
        try:
            t_in = json.loads(t_in)
        except ValueError:
            t_in = {}
    return {
        "client": client,
        "event": ev,
        "raw_event": ev,
        "session_id": str(payload.get("session_id") or payload.get("thread_id") or "default"),
        "agent_id": str(payload.get("agent_id") or ""),
        "transcript_path": str(payload.get("transcript_path") or ""),
        "cwd": str(payload.get("cwd") or os.getcwd()),
        "prompt": str(payload.get("prompt") or ""),
        "source": str(payload.get("source") or ""),
        "tool_name": str(payload.get("tool_name") or ""),
        "tool_input": t_in if isinstance(t_in, dict) else {},
    }


def _agy_transcript_progress(st: dict[str, Any], path: str) -> tuple[bool, str, bool]:
    """Detect mid-session ``CHECKPOINT`` compactions and new ``USER_INPUT`` lines in ``agy`` transcripts.
    Returns ``(compacted, newest_user_step, state_changed)``."""
    if not path or not os.path.isfile(path):
        return False, "", False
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
        return False, newest, False
    nl_pos = data.rfind(b"\n")
    if nl_pos < 0:
        return False, newest, False
    data = data[: nl_pos + 1]
    for line in data.splitlines():
        if b"CHECKPOINT" not in line and b"USER_INPUT" not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("type") == "CHECKPOINT":
            compacted = True
        elif row.get("type") == "USER_INPUT":
            newest = f"{row.get('step_index')} {row.get('created_at')}"
    changed = False
    if first or compacted or len(data) > _AGY_REREAD_BYTES:
        new_tx = {"path": path, "off": off + len(data), "input": newest}
        if st.get("agy_tx") != new_tx:
            st["agy_tx"] = new_tx
            changed = True
    return (compacted and not first), newest, changed


def _agy_is_repeated_prompt(st: dict[str, Any], prompt: str, newest: str) -> tuple[bool, bool]:
    """Return ``(is_repeated, state_changed)`` so background-task wakeups on ``agy`` do not re-fire prompt hooks."""
    digest = short_hash(prompt, 16)
    last = st.get("agy_prompt")
    if not isinstance(last, dict):
        last = {"digest": "", "input": "", "late": False}
    if last.get("digest") == digest and (newest == last.get("input") or bool(last.get("late"))):
        changed = False
        if newest != last.get("input"):
            st["agy_prompt"] = {"digest": digest, "input": newest, "late": False}
            changed = True
        return True, changed
    new_val = {"digest": digest, "input": newest, "late": newest == last.get("input")}
    st["agy_prompt"] = new_val
    return False, True


def extract_tool_targets(tool_name: str, tool_input: dict[str, Any], cwd: str) -> tuple[list[str], str]:
    """Extract target file paths and shell command string using structured keys + ``shlex.split``."""
    paths: list[str] = []
    cmd_str = ""

    for key in ("file_path", "path", "notebook_path", "Path", "TargetFile", "AbsolutePath", "FilePath"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(expand(val.strip(), cwd))

    # Codex apply_patch header extraction
    patch_txt = tool_input.get("patch") or tool_input.get("input") or ""
    if tool_name == "apply_patch" and isinstance(patch_txt, str):
        for m in re.finditer(r"^\*\*\* (?:Update|Add|Delete) File:\s*(.+)$", patch_txt, re.M):
            paths.append(expand(m.group(1).strip(), cwd))

    for ckey in ("command", "cmd", "CommandLine"):
        val = tool_input.get(ckey)
        if isinstance(val, str) and val.strip():
            cmd_str = val.strip()
            break

    if cmd_str:
        import shlex

        try:
            toks = shlex.split(cmd_str, comments=True, posix=True)
        except ValueError:
            toks = cmd_str.split()
        # Skip pure read-only inspection commands so reading files never spams edit rules
        read_only_cmds = {"cat", "head", "tail", "less", "grep", "rg", "ls", "stat", "wc", "diff"}
        first_cmd = os.path.basename(toks[0]) if toks else ""
        if first_cmd not in read_only_cmds:
            for tok in toks[1:]:
                if tok.startswith("-") or "://" in tok or "=" in tok:
                    continue
                if "/" in tok or "." in tok:
                    cand = expand(tok.strip("\"'"), cwd)
                    if os.path.exists(cand) or os.path.isdir(os.path.dirname(cand)):
                        paths.append(cand)

    return list(dict.fromkeys(paths)), cmd_str


def redact_secrets(text: str) -> str:
    out = text
    for _, pat in SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def _client_autoloads_agents_md(client: str, proj_root: str, cwd: str) -> bool:
    """Avoid injecting ``AGENTS.md`` twice when Codex, Antigravity, or Claude (`@AGENTS.md`) already loaded it."""
    if os.path.realpath(proj_root) != os.path.realpath(cwd):
        return False
    if client in ("codex", "agy") and os.path.isfile(os.path.join(proj_root, "AGENTS.md")):
        return True
    if client == "claude":
        cm = os.path.join(proj_root, "CLAUDE.md")
        if os.path.isfile(cm):
            try:
                with open(cm, encoding="utf-8", errors="replace") as fh:
                    if "@AGENTS.md" in fh.read(512):
                        return True
            except OSError:
                pass
    return False


def _read_must_section(path: str, section_name: str = "") -> str:
    """Extract the ``## Required`` / ``## 必須`` bullet block from a skill or rules Markdown file."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return ""

    out: list[str] = []
    capturing = False
    for ln in lines:
        m2 = _H2_RE.match(ln)
        if m2:
            head = m2.group(1).strip()
            if capturing:
                break
            if section_name and section_name.lower() in head.lower():
                capturing = True
                continue
            if not section_name and _MUST_HEAD_RE.match(head):
                capturing = True
                continue
        elif capturing:
            out.append(ln)
    return "\n".join(out).strip()[:1200]


class SessionState:
    """Lightweight per-session JSON state in local ``state_dir/sessions/<sid>.json`` (`0600`)."""

    def __init__(self, state_dir: str, session_id: str) -> None:
        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)[:64] or "default"
        self.dir = os.path.join(state_dir, "sessions")
        self.path = os.path.join(self.dir, f"{safe_id}.json")

    def load(self) -> dict[str, Any]:
        if not os.path.isfile(self.path):
            return {"shown_projects": [], "shown_rules": [], "shown_scenes": [], "prompts": [], "agy_queue": []}
        try:
            with open(self.path, encoding="utf-8") as fh:
                d = json.load(fh)
            if isinstance(d, dict):
                d.setdefault("shown_projects", [])
                d.setdefault("shown_rules", [])
                d.setdefault("shown_scenes", [])
                d.setdefault("prompts", [])
                d.setdefault("agy_queue", [])
                return d
        except (OSError, ValueError):
            pass
        return {"shown_projects": [], "shown_rules": [], "shown_scenes": [], "prompts": [], "agy_queue": []}

    def save(self, data: dict[str, Any]) -> None:
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        with locked_dir(self.dir, lock_name=".session.lock", shared=False):
            atomic_write(self.path, json.dumps(data, ensure_ascii=False), private=True)


def queue_for_agy(ws: Workspace, session_id: str, text: str) -> None:
    """Helper allowing external tool guards on Antigravity (`agy`) to queue context for next ``PreInvocation``."""
    if not text or not text.strip():
        return
    st_store = SessionState(ws.state_dir, session_id)
    st = st_store.load()
    st["agy_queue"].append(text.strip())
    st_store.save(st)


def build_project_brief(ws: Workspace, db: MemoDB, proj: ProjectSpec, *, include_body: bool = True) -> str:
    """Build Block 1: concise project status, constraints, domain rules, decision count, and stale premises."""
    conn = db.connect(proj.space)
    active_decs = conn.execute(
        "SELECT COUNT(*) AS n, SUM(stale_premise) AS stale FROM records "
        "WHERE space = ? AND project = ? AND kind = 'decision' AND status = 'active'",
        (proj.space, proj.name),
    ).fetchone()
    n_dec = int(active_decs["n"] or 0) if active_decs else 0
    n_stale = int(active_decs["stale"] or 0) if active_decs else 0

    lines: list[str] = [
        f"labmemo · {proj.qualified} ({ws.display_path(proj.status_path)})"
    ]
    if include_body:
        status_rec = db.get_record(f"{proj.qualified}:status", space="all")
        if status_rec:
            excerpt_lines = status_rec["body"].splitlines()[:12]
            lines.extend(excerpt_lines)

    constraints = conn.execute(
        "SELECT id, body FROM records WHERE space = ? AND project = ? AND kind = 'constraint' AND status = 'active' "
        "ORDER BY line ASC",
        (proj.space, proj.name),
    ).fetchall()
    if constraints:
        lines.append("Constraints:")
        for c in constraints[:8]:
            short_cid = c["id"].split(":")[-1]
            lines.append(f"- {short_cid}: {c['body'][:220]}")

    sp = ws.spaces.get(proj.space)
    if sp and proj.domains:
        for dom in proj.domains:
            if dom in sp.domain_rules:
                lines.append(f"Domain rules ({dom}): {ws.display_path(sp.domain_rules[dom])}")

    dec_path = ws.display_path(os.path.join(proj.root, "DECISIONS.md"))
    lines.append(f"Active decisions: {n_dec} (`labmemo search -p {proj.qualified} -k decision`, source: {dec_path})")
    if n_stale > 0:
        stale_rows = conn.execute(
            "SELECT id, title FROM records WHERE space = ? AND project = ? AND kind = 'decision' "
            "AND status = 'active' AND stale_premise = 1 LIMIT 5",
            (proj.space, proj.name),
        ).fetchall()
        ids = ", ".join(f"{r['id']} ({r['title']})" for r in stale_rows)
        lines.append(f"Check premise (depends on a replaced/retracted decision): {ids}")
    return "\n".join(lines)


def handle_hook_event(ws: Workspace, db: MemoDB, ev: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """Process a normalized hook event and return ``(plain_context, client_json_response_or_None)``."""
    db.refresh(min_interval_sec=30.0)
    st_store = SessionState(ws.state_dir, ev["session_id"])
    st = st_store.load()
    dirty = False
    blocks: list[str] = []

    client = ev["client"]
    event_name = ev["event"]
    cwd = ev["cwd"]
    proj = ws.project_for_cwd(cwd)
    agent_id = ev.get("agent_id", "")

    # Subagent sessions on agy skip root SessionStart
    if client == "agy" and agent_id and event_name == "SessionStart":
        return "", None

    # Check Antigravity transcript for mid-session CHECKPOINT compaction and background-task wakeups
    agy_newest_input = ""
    if client == "agy" and not agent_id and event_name in ("UserPromptSubmit", "PreInvocationFollowup"):
        compacted, agy_newest_input, tx_dirty = _agy_transcript_progress(st, ev.get("transcript_path", ""))
        if tx_dirty:
            dirty = True
        if compacted:
            st["shown_projects"] = []
            st["shown_scenes"] = []
            dirty = True
            if proj is not None and not ws.is_hidden_for_caller(proj.root):
                include_body = not _client_autoloads_agents_md(client, proj.root, cwd)
                blocks.append(build_project_brief(ws, db, proj, include_body=include_body))
                st["shown_projects"].append(proj.qualified)
            if ws.keep_prompts and st["prompts"]:
                blocks.append("labmemo · User prompts before compaction:\n" + "\n".join(st["prompts"][-8:]))

    # Flush any queued agy PreToolUse context at PreInvocation
    q_key = f"agy_queue:{agent_id}" if agent_id else "agy_queue"
    if client == "agy" and event_name in ("UserPromptSubmit", "PreInvocationFollowup") and st.get(q_key):
        blocks.extend(st[q_key])
        st[q_key] = []
        dirty = True

    # 1. SessionStart (or compaction resume / entering a new project)
    if event_name == "SessionStart":
        is_compact = ev["source"] == "compact"
        if is_compact:
            st["shown_projects"] = []
            st["shown_scenes"] = []
            dirty = True
        if proj is not None and not ws.is_hidden_for_caller(proj.root):
            include_body = not _client_autoloads_agents_md(client, proj.root, cwd)
            blocks.append(build_project_brief(ws, db, proj, include_body=include_body))
            if proj.qualified not in st["shown_projects"]:
                st["shown_projects"].append(proj.qualified)
                dirty = True
        if is_compact and ws.keep_prompts and st["prompts"]:
            recent = st["prompts"][-8:]
            blocks.append("labmemo · User prompts before compaction:\n" + "\n".join(recent))

    # 2. UserPromptSubmit (or agy turn-start PreInvocation)
    elif event_name == "UserPromptSubmit":
        prompt = ev["prompt"].strip()
        is_repeat = False
        if client == "agy" and prompt:
            is_repeat, rep_dirty = _agy_is_repeated_prompt(st, prompt, agy_newest_input)
            if rep_dirty:
                dirty = True

        if proj is not None and proj.qualified not in st["shown_projects"] and not ws.is_hidden_for_caller(proj.root):
            include_body = not _client_autoloads_agents_md(client, proj.root, cwd)
            blocks.append(build_project_brief(ws, db, proj, include_body=include_body))
            st["shown_projects"].append(proj.qualified)
            dirty = True

        if prompt and not is_repeat:
            if ws.keep_prompts:
                stamp = time.strftime("%m/%d %H:%M")
                entry = f"[{stamp}] {redact_secrets(prompt[:400])}"
                if not st["prompts"] or st["prompts"][-1] != entry:
                    st["prompts"].append(entry)
                    st["prompts"] = st["prompts"][-20:]
                    dirty = True

            ptrs = db.match_prompt_references(
                prompt,
                current_project=proj.name if proj else "",
                limit=5,
            )
            if ptrs:
                ptr_lines = ["labmemo · Relevant references:"]
                for p in ptrs:
                    ptr_lines.append(f"- [{p['kind']}] {p['id']} · {p['label']} ({p['path']}:{p['line']})")
                blocks.append("\n".join(ptr_lines))

            for sc in db.match_scenes(prompt=prompt, active_project=proj):
                if sc["name"] not in st["shown_scenes"]:
                    must_txt = _read_must_section(sc["source_path"], sc["section_name"])
                    if must_txt:
                        blocks.append(f"labmemo · Task rules ({sc['name']} — {sc['display_source']}):\n{must_txt}")
                        st["shown_scenes"].append(sc["name"])
                        dirty = True

    # 3. PreToolUse (write / edit / exec tools only)
    elif event_name == "PreToolUse":
        t_name = ev["tool_name"]
        if t_name in WRITE_OR_EXEC_TOOLS:
            targets, cmd_str = extract_tool_targets(t_name, ev["tool_input"], cwd)
            matched_rules = db.rules_for_paths(targets)
            new_rules = [r for r in matched_rules if r["rec_id"] not in st["shown_rules"]]
            if new_rules:
                rlines = ["labmemo · Past-failure rules for target path:"]
                for r in new_rules[:5]:
                    rlines.append(f"- {r['rule_text']} ({r['rec_id']} · {r['display_source']}:{r['source_line']})")
                    st["shown_rules"].append(r["rec_id"])
                blocks.append("\n".join(rlines))
                dirty = True

            for sc in db.match_scenes(command=cmd_str, paths=targets, active_project=proj):
                if sc["name"] not in st["shown_scenes"]:
                    must_txt = _read_must_section(sc["source_path"], sc["section_name"])
                    if must_txt:
                        blocks.append(f"labmemo · Task rules ({sc['name']} — {sc['display_source']}):\n{must_txt}")
                        st["shown_scenes"].append(sc["name"])
                        dirty = True

    text_out = "\n\n".join(b for b in blocks if b.strip()).strip()
    if len(text_out) > ws.max_chars:
        text_out = text_out[: ws.max_chars - 24].rstrip() + "\n… (truncated)"

    # On Antigravity, PreToolUse cannot inject context directly; queue for the next PreInvocation!
    # Return no stdout so Antigravity's own user permission policy applies untouched.
    if client == "agy" and event_name == "PreToolUse":
        if text_out:
            st.setdefault(q_key, []).append(text_out)
            dirty = True
        if dirty:
            st_store.save(st)
        return "", None

    if dirty:
        st_store.save(st)

    if not text_out:
        return "", None

    if client == "agy":
        return text_out, {"injectSteps": [{"systemMessage": {"systemMessage": text_out}}]}
    if event_name == "PreToolUse":
        return text_out, {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "additionalContext": text_out,
            }
        }
    if client == "codex":
        return text_out, {
            "hookSpecificOutput": {
                "hookEventName": event_name,
                "additionalContext": text_out,
            }
        }
    return text_out, None


def run_hook_cli(
    client: str,
    *,
    config_path: str | None = None,
    space: str | None = None,
    dry_run: bool = False,
    prompt: str = "",
    cwd: str | None = None,
    target_path: str = "",
    command: str = "",
    stdin_text: str | None = None,
) -> int:
    """Entry point for ``labmemo hook <claude|codex|agy>`` (fails open with exit 0 on unexpected errors)."""
    try:
        if dry_run:
            ws = load_workspace(config_path, space=space, cwd=cwd)
            with MemoDB(ws) as db:
                db.refresh()
                proj = ws.project_for_cwd(cwd)
                parts: list[str] = []
                if proj is not None and not prompt and not target_path and not command:
                    parts.append(build_project_brief(ws, db, proj, include_body=True))
                if prompt:
                    for p in db.match_prompt_references(prompt, current_project=proj.name if proj else "", limit=5):
                        parts.append(f"- [{p['kind']}] {p['id']} · {p['label']} ({p['path']}:{p['line']})")
                if target_path or command:
                    t_paths = [expand(target_path, cwd or os.getcwd())] if target_path else []
                    for r in db.rules_for_paths(t_paths):
                        parts.append(f"- [rule] {r['rule_text']} ({r['rec_id']})")
                    for sc in db.match_scenes(prompt=prompt, command=command, paths=t_paths, active_project=proj):
                        parts.append(f"- [scene:{sc['name']}] {sc['display_source']}")
                out = "\n".join(parts).strip()
                if out:
                    sys.stdout.write(out + "\n")
            return 0

        raw_in = stdin_text if stdin_text is not None else sys.stdin.read()
        if not raw_in.strip():
            return 0
        payload = json.loads(raw_in)
        ev = normalize_client_event(client, payload)
        ws = load_workspace(config_path, space=space, cwd=ev["cwd"])
        if not os.path.isfile(ws.config_path) and not ws.personal.projects and not ws.shared_spaces:
            return 0
        with MemoDB(ws) as db:
            plain, json_resp = handle_hook_event(ws, db, ev)
        if json_resp is not None:
            sys.stdout.write(json.dumps(json_resp, ensure_ascii=False) + "\n")
        elif plain:
            sys.stdout.write(plain + "\n")
        sys.stdout.flush()
    except Exception:
        # Hooks must never break the user's coding agent session on unexpected errors
        return 0
    return 0
