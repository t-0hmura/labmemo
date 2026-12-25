"""Unified 3-event passive memory hooks for Claude Code, Codex CLI, and Antigravity (`agy`).

Events handled (<35 ms warm, zero tool denial, shell commands split with ``shlex``, zero Stop apology blocking):
1. ``SessionStart`` (and post-compaction resume): concise project status, constraints, domain rules,
   stale-premise alerts, and (if ``keep_prompts``) redacted user instructions from before compaction.
2. ``UserPromptSubmit`` (and ``agy`` turn-start ``PreInvocation``): up to 5 one-line pointers for named
   projects, record IDs, DOIs/arXiv IDs, papers, 2-keyword matches, and matching task/scene rules.
3. ``PreToolUse`` (write/edit/exec tools): past-failure ``Rule:`` lines for target files/directories
   plus matching task/scene ``Required`` / ``必須`` sections, emitted once per session, subagent, and compaction.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import sys
import time

from .config import ConfigError, ProjectSpec, Workspace, atomic_write, expand, load_workspace, locked_dir
from .db import MemoDB
from .text import SECRET_PATTERNS, short_hash

TYPE_CHECKING = False
if TYPE_CHECKING:
    from collections.abc import Iterator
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
_CLIP_MARK = "\n… (truncated)"
_PROMPT_CHARS = 400
_PROMPTS_REPLAYED = 8
_CONSTRAINTS_SHOWN = 8
_CONSTRAINT_CHARS = 220
_STATUS_LINES = 12
_RULES_SHOWN = 5
_POINTERS_SHOWN = 5

# Commands that only read or print their arguments: reading a file never shows its edit rules
_READ_ONLY_COMMANDS = frozenset(
    {"cat", "head", "tail", "less", "grep", "rg", "ls", "stat", "wc", "diff", "echo", "printf"}
)
_SHELL_OPERATORS = "();<>|&\n"
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_]\w*=")
_HEREDOC_RE = re.compile(
    r"(?<!<)<<-?[ \t]*(['\"\\]?)([A-Za-z_][\w.-]*)\1?([^\n]*)\n.*?(?:^[ \t]*\2[ \t]*$|\Z)", re.M | re.S
)
_PATCH_FILE_RE = re.compile(r"^\*\*\* (?:(?:Update|Add|Delete) File|Move to):[ \t]*(.+?)[ \t\r]*$", re.M)
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)", re.S
)


def split_global_options(argv: list[str]) -> tuple[int, str | None, str | None]:
    """Index of the first word after the leading ``--config`` / ``--space`` options (``--x V`` or ``--x=V``), and
    the two values."""
    values: dict[str, str] = {}
    i = 0
    while i < len(argv):
        name, equals, value = argv[i].partition("=")
        if name not in ("--config", "--space") or not (equals or i + 1 < len(argv)):
            break
        values[name] = value if equals else argv[i + 1]
        i += 1 if equals else 2
    return i, values.get("--config"), values.get("--space")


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
        conv = str(payload.get("conversationId") or payload.get("session_id") or "")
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
        workspaces = payload.get("workspacePaths")
        workspace = workspaces[0] if isinstance(workspaces, list) and workspaces and isinstance(workspaces[0], str) else ""
        return {
            "client": "agy",
            "event": ev,
            "raw_event": ev_raw,
            "session_id": root_conv,
            "agent_id": conv if is_subagent else "",
            "transcript_path": str(payload.get("transcriptPath") or ""),
            "cwd": str(payload.get("cwd") or workspace or os.getcwd()),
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
        "session_id": str(payload.get("session_id") or payload.get("thread_id") or ""),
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


def _shell_targets(command: str, cwd: str) -> tuple[list[str], str]:
    """Paths a shell command line may run or change: ``>`` targets, and the command word (when written as a path)
    and path-like or existing arguments of commands that are not read-only.

    Each command of the line is judged on its own, relative to the directory set by an earlier ``cd``.
    Also returns the directory after the last command.
    """
    import shlex

    script = _HEREDOC_RE.sub(r"\3\n", command.replace("\\\n", " "))
    lexer = shlex.shlex(script, posix=True, punctuation_chars=_SHELL_OPERATORS)
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = script.split()

    paths: list[str] = []
    here = cwd
    words: list[str] = []
    redirect = comment = False

    def add(word: str) -> None:
        cand = expand(word.strip("\"'"), here)
        if os.path.exists(cand) or os.path.isdir(os.path.dirname(cand)):
            paths.append(cand)

    for tok in [*tokens, "\n"]:
        if tok and not tok.strip(_SHELL_OPERATORS):
            comment = comment and "\n" not in tok
            redirect = ">" in tok and "(" not in tok
            if comment or redirect or tok == "<":
                continue
            while words and _ASSIGNMENT_RE.match(words[0]):
                words.pop(0)
            name = os.path.basename(words[0]) if words else ""
            if name == "cd":
                dest = next((expand(w, here) for w in words[1:] if not w.startswith("-")), here)
                here = dest if os.path.isdir(dest) else here
            elif name not in _READ_ONLY_COMMANDS:
                for i, w in enumerate(words):
                    if w.startswith("-") or "://" in w or "=" in w:
                        continue
                    if "/" in w or (i > 0 and ("." in w or os.path.exists(expand(w, here)))):
                        add(w)
            words = []
        elif comment or tok.startswith("#"):
            comment = True
        elif redirect:
            redirect = False
            if tok != "-" and not tok.isdigit() and not tok.startswith("/dev/"):
                add(tok)
        else:
            words.append(tok)
    return paths, here


def extract_tool_targets(tool_name: str, tool_input: dict[str, Any], cwd: str) -> tuple[list[str], str]:
    """Extract target file paths and the shell command string (empty for a patch) from a tool call."""
    base = next(
        (expand(v.strip(), cwd) for k in ("workdir", "cwd", "Cwd") if isinstance(v := tool_input.get(k), str) and v.strip()),
        cwd,
    )
    paths: list[str] = []
    for key in ("file_path", "path", "notebook_path", "Path", "TargetFile", "AbsolutePath", "FilePath"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(expand(val.strip(), base))

    cmd_str = next(
        (v.strip() for k in ("command", "cmd", "CommandLine") if isinstance(v := tool_input.get(k), str) and v.strip()),
        "",
    )
    # Codex sends the patch of ``apply_patch`` in ``command``; a shell command can also carry one
    patch_txt = cmd_str if "*** Begin Patch" in cmd_str else ""
    if tool_name == "apply_patch":
        patch_txt = str(tool_input.get("patch") or tool_input.get("input") or cmd_str)
        cmd_str = ""
    if cmd_str:
        found, base = _shell_targets(cmd_str, base)
        paths.extend(found)
    paths.extend(expand(m.group(1), base) for m in _PATCH_FILE_RE.finditer(patch_txt))
    return list(dict.fromkeys(paths)), cmd_str


def redact_secrets(text: str) -> str:
    out = _PRIVATE_KEY_RE.sub("[REDACTED]", text)
    for _, pat in SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def _client_autoloads_agents_md(client: str, proj_root: str, cwd: str) -> bool:
    """Avoid injecting ``AGENTS.md`` twice when Codex, Antigravity, or Claude (`@AGENTS.md`, or the instruction
    setting written by ``labmemo setup claude``) already loaded it."""
    if os.path.realpath(proj_root) != os.path.realpath(cwd):
        return False
    if client in ("codex", "agy") and os.path.isfile(os.path.join(proj_root, "AGENTS.md")):
        return True
    if client == "claude":
        if os.path.isfile(os.path.join(proj_root, "AGENTS.md")) and _claude_loads_both_files():
            return True
        cm = os.path.join(proj_root, "CLAUDE.md")
        if os.path.isfile(cm):
            try:
                with open(cm, encoding="utf-8", errors="replace") as fh:
                    if "@AGENTS.md" in fh.read(512):
                        return True
            except OSError:
                pass
    return False


def _claude_loads_both_files() -> bool:
    """Whether the user settings of Claude Code load ``AGENTS.md`` together with ``CLAUDE.md``."""
    settings = os.path.join(expand(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"), "settings.json")
    try:
        with open(settings, encoding="utf-8") as fh:
            plugins = json.load(fh)["pluginConfigs"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    for plugin in ("cc-plugin-agents-md@builtin", "agents-md@builtin"):
        with contextlib.suppress(KeyError, TypeError):
            return plugins[plugin]["options"]["instructionFiles"] == "claude-md-and-agents-md"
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
    return "\n".join(out).strip()


class SessionState:
    """JSON state of one client session in ``state_dir/sessions/`` (`0600`), with one bucket per vault and subagent.

    Without a session ID nothing is read or stored.
    """

    def __init__(self, ws: Workspace, client: str, session_id: str, agent_id: str = "") -> None:
        sp = ws.spaces.get(ws.active_space, ws.personal)
        self.bucket = f"{sp.name}|{os.path.realpath(sp.root)}|{agent_id}"
        self.buckets: dict[str, dict[str, Any]] = {}
        self.failure: Exception | None = None
        self.dir = os.path.join(ws.state_dir, "sessions")
        self.path = ""
        if session_id:
            safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)[:40]
            key = short_hash(f"{client}\n{session_id}\n{os.path.realpath(ws.config_path)}\n{ws.is_worker}", 12)
            self.path = os.path.join(self.dir, f"{client}-{safe_id}-{key}.json")

    @contextlib.contextmanager
    def locked(self) -> Iterator[dict[str, Any]]:
        """Yield the current bucket, holding the session lock from loading to the end of the block.

        When the state directory cannot be used, the event goes on without state and ``failure`` holds the reason.
        """
        with contextlib.ExitStack() as stack:
            if self.path:
                try:
                    os.makedirs(self.dir, mode=0o700, exist_ok=True)
                    lock_name = f".{os.path.basename(self.path)}.lock"
                    stack.enter_context(locked_dir(self.dir, lock_name=lock_name, shared=False))
                    self.buckets = self._load()
                except (OSError, ConfigError) as exc:
                    self.path, self.failure = "", exc
            yield self._current()

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                loaded = json.load(fh)["buckets"]
            return {k: v for k, v in loaded.items() if isinstance(v, dict)}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _current(self) -> dict[str, Any]:
        st = self.buckets.setdefault(self.bucket, {})
        for key in ("shown_projects", "shown_rules", "shown_scenes", "prompts", "agy_queue"):
            st.setdefault(key, [])
        return st

    def forget_shown(self) -> None:
        """Mark everything as not shown yet: a compaction drops it from the context of the whole session."""
        for st in self.buckets.values():
            st.update(shown_projects=[], shown_rules=[], shown_scenes=[])

    def forget_prompts(self) -> None:
        """Delete the saved prompt excerpts of the session."""
        if any(st.get("prompts") for st in self.buckets.values()):
            for st in self.buckets.values():
                st["prompts"] = []
            self.save()

    def save(self) -> None:
        if self.path:
            try:
                atomic_write(self.path, json.dumps({"buckets": self.buckets}, ensure_ascii=False), private=True)
            except OSError as exc:
                self.failure = exc


def queue_for_agy(ws: Workspace, session_id: str, text: str, *, agent_id: str = "") -> None:
    """Helper allowing external tool guards on Antigravity (`agy`) to queue context for next ``PreInvocation``.

    ``session_id`` is the root conversation; ``agent_id`` is the subagent's own conversation, empty for the root.
    """
    if not text or not text.strip():
        return
    store = SessionState(ws, "agy", session_id, agent_id)
    with store.locked() as st:
        st["agy_queue"].append(text.strip())
        store.save()


def _fit(
    items: list[str],
    room: int,
    rest: str,
    *,
    limit: int | None = None,
    least: int = 1,
    unit: str = "",
    shortened: bool = False,
) -> list[str]:
    """The leading ``items`` that fit into ``room`` characters, at least ``least`` and at most ``limit`` of them.

    When some are left out, or are ``shortened``, a last line says so and names ``rest``, where to read them.
    """
    kept = items[:limit]
    while True:
        left = len(items) - len(kept)
        note = f"… {left} more{unit}: {rest}" if left else (f"… full text: {rest}" if shortened else "")
        lines = [*kept, note] if note else kept
        if len(kept) <= least or sum(len(ln) + 1 for ln in lines) <= room:
            return lines
        kept = kept[:-1]


def _prompt_replay(prompts: list[str], room: int) -> str:
    """The newest saved prompts that fit into ``room`` characters, at least one."""
    head = (
        f"labmemo · User prompts before compaction (excerpts: at most the last {_PROMPTS_REPLAYED}, credentials "
        f"redacted, first {_PROMPT_CHARS} characters each):"
    )
    recent = prompts[-_PROMPTS_REPLAYED:]
    for gone in range(len(recent)):
        text = "\n".join([head, *([f"… {gone} earlier left out"] if gone else []), *recent[gone:]])
        if len(text) <= room:
            break
    return text


def scene_text(sc: dict[str, Any]) -> str:
    """The complete section of a matching task rule."""
    return _read_must_section(sc["source_path"], sc["section_name"])


def fit_scene(sc: dict[str, Any], text: str, room: int) -> list[str]:
    """The lines of a task-rule section that fit into ``room`` characters, with a visible mark when it is cut."""
    rest = (f"section '{sc['section_name']}' of " if sc["section_name"] else "") + sc["display_source"]
    return _fit(text.splitlines(), room, rest, unit=" lines")


def visible_scenes(ws: Workspace, db: MemoDB, **query: Any) -> list[dict[str, Any]]:
    """Matching task rules whose source file the caller may see."""
    return [sc for sc in db.match_scenes(**query) if not ws.is_hidden_for_caller(sc["source_path"])]


def _visible_project(ws: Workspace, proj: ProjectSpec | None) -> ProjectSpec | None:
    """``proj`` when the caller may see it from the active vault."""
    if proj is None or ws.is_hidden_for_caller(proj.root):
        return None
    return proj if any(sp.name == proj.space for sp in ws.visible_spaces()) else None


def _brief_head(ws: Workspace, db: MemoDB, proj: ProjectSpec, room: int | None = None) -> str:
    """Constraints, stale premises, domain rules, and decision count of a project; complete without ``room``.

    Raises ``ConfigError`` for a project the caller may not see.
    """
    if _visible_project(ws, proj) is None:
        raise ConfigError(f"Project {proj.qualified!r} is not visible from vault {ws.active_space!r}")
    conn = db.connect(proj.space)
    rest = f"labmemo show {proj.qualified}"
    active_decs = [
        r
        for r in conn.execute(
            "SELECT path, COUNT(*) AS n, SUM(stale_premise) AS stale FROM records "
            "WHERE space = ? AND project = ? AND kind = 'decision' AND status = 'active' GROUP BY path",
            (proj.space, proj.name),
        ).fetchall()
        if not ws.is_hidden_for_caller(r["path"])
    ]
    n_dec = sum(int(r["n"]) for r in active_decs)
    n_stale = sum(int(r["stale"] or 0) for r in active_decs)

    after: list[str] = []
    if n_stale > 0:
        stale = [
            f"{r['id']} ({r['title']})"
            for r in conn.execute(
                "SELECT id, title, path FROM records WHERE space = ? AND project = ? AND kind = 'decision' "
                "AND status = 'active' AND stale_premise = 1",
                (proj.space, proj.name),
            ).fetchall()
            if not ws.is_hidden_for_caller(r["path"])
        ]
        shown = stale if room is None else stale[:5]
        more = f", … {len(stale) - len(shown)} more: {rest}" if len(stale) > len(shown) else ""
        after.append(f"Check premise (depends on a replaced/retracted decision): {', '.join(shown)}{more}")

    sp = ws.spaces.get(proj.space)
    if sp and proj.domains:
        for dom in proj.domains:
            if dom in sp.domain_rules and not ws.is_hidden_for_caller(sp.domain_rules[dom]):
                after.append(f"Domain rules ({dom}): {ws.display_path(sp.domain_rules[dom])}")

    dec_path = ws.display_path(os.path.join(proj.root, "DECISIONS.md"))
    after.append(f"Active decisions: {n_dec} (`labmemo search -p {proj.qualified} -k decision`, source: {dec_path})")

    lines = [f"labmemo · {proj.qualified} ({ws.display_path(proj.status_path)})"]
    constraints = [
        (r["id"].split(":")[-1], r["body"])
        for r in conn.execute(
            "SELECT id, body, path FROM records WHERE space = ? AND project = ? AND kind = 'constraint' "
            "AND status = 'active' ORDER BY line ASC",
            (proj.space, proj.name),
        ).fetchall()
        if not ws.is_hidden_for_caller(r["path"])
    ]
    if constraints:
        lines.append("Constraints:")
        if room is None:
            lines.extend(f"- {cid}: {body}" for cid, body in constraints)
        else:
            items = [
                f"- {cid}: {body if len(body) <= _CONSTRAINT_CHARS else body[: _CONSTRAINT_CHARS - 1].rstrip() + '…'}"
                for cid, body in constraints
            ]
            lines += _fit(
                items,
                room - sum(len(ln) + 1 for ln in [*lines, *after]),
                rest,
                limit=_CONSTRAINTS_SHOWN,
                shortened=any(len(body) > _CONSTRAINT_CHARS for _, body in constraints),
            )
    return "\n".join([*lines, *after])


def _status_lines(db: MemoDB, proj: ProjectSpec) -> list[str]:
    status_rec = db.get_record(f"{proj.qualified}:status", space="all")
    return status_rec["body"].splitlines() if status_rec else []


def build_project_brief(ws: Workspace, db: MemoDB, proj: ProjectSpec, *, include_body: bool = True) -> str:
    """The complete project brief: every constraint and stale premise, then the purpose and state sections.

    Raises ``ConfigError`` for a project the caller may not see.
    """
    head = _brief_head(ws, db, proj)
    status = _status_lines(db, proj) if include_body else []
    return "\n".join([head, "", *status]) if status else head


def handle_hook_event(ws: Workspace, db: MemoDB, ev: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """Process a normalized hook event and return ``(plain_context, client_json_response_or_None)``."""
    # A session starts from the files as they are; later events of a busy session reuse an index of up to 30 s
    db.refresh(min_interval_sec=0.0 if ev["event"] == "SessionStart" else 30.0)
    store = SessionState(ws, ev["client"], ev["session_id"], ev.get("agent_id", ""))
    with store.locked() as st:
        if not ws.keep_prompts:
            store.forget_prompts()
        result = _handle_event(ws, db, ev, store, st)
    if store.failure is not None:
        _note_failure(ws.state_dir, ev["client"], store.failure)
    return result


def _handle_event(
    ws: Workspace, db: MemoDB, ev: dict[str, Any], store: SessionState, st: dict[str, Any]
) -> tuple[str, dict[str, Any] | None]:
    dirty = False
    blocks: list[str] = []
    # (state key, value, text): the value counts as shown once the text is in the clipped output
    marks: list[tuple[str, str, str]] = []
    # Purpose and state sections: the last block, in the room that the others leave
    status: list[str] = []
    status_head = status_rest = ""

    client = ev["client"]
    event_name = ev["event"]
    cwd = ev["cwd"]
    proj = ws.project_for_cwd(cwd)
    agent_id = ev.get("agent_id", "")
    brief_proj = _visible_project(ws, proj)

    def room() -> int:
        """Characters left for the next block, keeping enough for a status block that is cut to its last line."""
        reserved = len(f"{status_head}\n… {len(status)} more lines: {status_rest}") + 2 if status else 0
        return ws.max_chars - reserved - sum(len(b) + 2 for b in blocks)

    def add_brief() -> None:
        nonlocal status, status_head, status_rest
        if brief_proj is None or any(key == "shown_projects" for key, _, _ in marks):
            return
        if not _client_autoloads_agents_md(client, brief_proj.root, cwd):
            status = _status_lines(db, brief_proj)
            status_head = f"labmemo · {brief_proj.qualified} status:"
            status_rest = f"labmemo show {brief_proj.qualified}"
        blocks.append(_brief_head(ws, db, brief_proj, room()))
        marks.append(("shown_projects", brief_proj.qualified, blocks[-1].split("\n", 1)[0]))

    def add_replay() -> None:
        if ws.keep_prompts and st["prompts"]:
            blocks.append(_prompt_replay(st["prompts"], room()))

    def add_scenes(**query: Any) -> None:
        for sc in visible_scenes(ws, db, active_project=proj, **query):
            must_txt = "" if sc["name"] in st["shown_scenes"] else scene_text(sc)
            if must_txt:
                head = f"labmemo · Task rules ({sc['name']} — {sc['display_source']}):"
                text = "\n".join([head, *fit_scene(sc, must_txt, room() - len(head) - 1)])
                # A section that had the whole budget counts as shown even when it was cut
                marks.append(("shown_scenes", sc["name"], f"{head}\n{must_txt}" if blocks else head))
                blocks.append(text)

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
            store.forget_shown()
            dirty = True
            add_brief()
            add_replay()

    # Flush queued agy PreToolUse context at PreInvocation; entries that do not fit wait for the next one
    if client == "agy" and event_name in ("UserPromptSubmit", "PreInvocationFollowup"):
        queue = st["agy_queue"]
        while queue and (not blocks or len(queue[0]) <= room()):
            blocks.append(queue.pop(0))
            dirty = True

    # 1. SessionStart (or compaction resume / entering a new project)
    if event_name == "SessionStart":
        is_compact = ev["source"] == "compact"
        if is_compact:
            store.forget_shown()
            dirty = True
        add_brief()
        if is_compact:
            add_replay()

    # 2. UserPromptSubmit (or agy turn-start PreInvocation)
    elif event_name == "UserPromptSubmit":
        prompt = ev["prompt"].strip()
        is_repeat = False
        if client == "agy" and prompt:
            is_repeat, rep_dirty = _agy_is_repeated_prompt(st, prompt, agy_newest_input)
            if rep_dirty:
                dirty = True

        if brief_proj is not None and brief_proj.qualified not in st["shown_projects"]:
            add_brief()

        if prompt and not is_repeat:
            if ws.keep_prompts:
                stamp = time.strftime("%m/%d %H:%M")
                text = redact_secrets(prompt)
                entry = f"[{stamp}] {text[:_PROMPT_CHARS]}{'…' if len(text) > _PROMPT_CHARS else ''}"
                if not st["prompts"] or st["prompts"][-1] != entry:
                    st["prompts"].append(entry)
                    st["prompts"] = st["prompts"][-20:]
                    dirty = True

            add_scenes(prompt=prompt)

            ptrs = db.match_prompt_references(
                prompt,
                current_project=proj.name if proj else "",
                limit=50,
            )
            if ptrs:
                head = "labmemo · Relevant references:"
                items = [f"- [{p['kind']}] {p['id']} · {p['label']} ({p['path']}:{p['line']})" for p in ptrs]
                fitted = _fit(items, room() - len(head) - 1, "labmemo search WORDS", limit=_POINTERS_SHOWN)
                blocks.append("\n".join([head, *fitted]))

    # 3. PreToolUse (write / edit / exec tools only)
    elif event_name == "PreToolUse":
        t_name = ev["tool_name"]
        if t_name in WRITE_OR_EXEC_TOOLS:
            targets, cmd_str = extract_tool_targets(t_name, ev["tool_input"], cwd)
            matched_rules = db.rules_for_paths(targets)
            new_rules = [r for r in matched_rules if r["rec_id"] not in st["shown_rules"]]
            if new_rules:
                head = "labmemo · Past-failure rules for target path:"
                rlines = [
                    f"- {r['rule_text']} ({r['rec_id']} · {r['display_source']}:{r['source_line']})" for r in new_rules
                ]
                marks += [("shown_rules", r["rec_id"], ln) for r, ln in zip(new_rules, rlines, strict=True)]
                rest = ""
                if len(rlines) > 1:
                    import shlex

                    ruled = itertools.islice((t for t in targets if db.rules_for_paths([t])), 3)
                    rest = f"labmemo show {' '.join(map(shlex.quote, ruled))}"
                blocks.append("\n".join([head, *_fit(rlines, room() - len(head) - 1, rest, limit=_RULES_SHOWN)]))
            add_scenes(command=cmd_str, paths=targets)

    if status:
        space_left = ws.max_chars - sum(len(b) + 2 for b in blocks) - len(status_head) - 1
        lines = _fit(status, space_left, status_rest, limit=_STATUS_LINES, least=0, unit=" lines")
        blocks.append("\n".join([status_head, *lines]))

    text_out = "\n\n".join(b for b in blocks if b.strip()).strip()
    if len(text_out) > ws.max_chars:
        keep = ws.max_chars - len(_CLIP_MARK)
        text_out = text_out[:keep].rstrip() + _CLIP_MARK if keep > 0 else text_out[: ws.max_chars]
    for i, (key, value, text) in enumerate(marks):
        # An item that opens the output had the whole budget: repeating it would show no more of it
        if text in text_out or (i == 0 and text in blocks[0]):
            if value not in st[key]:
                st[key].append(value)
                dirty = True

    # On Antigravity, PreToolUse cannot inject context directly; queue for the next PreInvocation!
    # Return no stdout so Antigravity's own user permission policy applies untouched.
    if client == "agy" and event_name == "PreToolUse":
        if text_out:
            st["agy_queue"].append(text_out)
            dirty = True
        if dirty:
            store.save()
        return "", None

    if dirty:
        store.save()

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


def _note_failure(state_dir: str, client: str, exc: Exception) -> None:
    """Keep the latest hook failure as one line in ``state_dir/hook-error.log`` (`0600`)."""
    message = redact_secrets(" ".join(f"{type(exc).__name__}: {exc}".split()))[:500]
    with contextlib.suppress(Exception):
        os.makedirs(state_dir, mode=0o700, exist_ok=True)
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {client} {message}\n"
        atomic_write(os.path.join(state_dir, "hook-error.log"), line, private=True)


def _utf8_stdio() -> None:
    """Read and write UTF-8 whatever the locale is: the clients exchange UTF-8."""
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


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
    """Entry point for ``labmemo hook <claude|codex|agy>`` (fails open with exit 0 on unexpected errors).

    A failure is noted in the state directory; with ``dry_run`` it is raised to the caller instead.
    """
    ws: Workspace | None = None
    try:
        _utf8_stdio()
        if dry_run:
            ws = load_workspace(config_path, space=space, cwd=cwd)
            with MemoDB(ws, allow_stale=True) as db:
                db.refresh()
                proj = ws.project_for_cwd(cwd)
                parts: list[str] = []
                if not prompt and not target_path and not command:
                    # The output of a session start; without a session ID nothing is stored
                    ev = normalize_client_event("claude", {"hook_event_name": "SessionStart", "cwd": cwd})
                    ev["client"] = client
                    parts.append(handle_hook_event(ws, db, ev)[0])
                if prompt:
                    for p in db.match_prompt_references(prompt, current_project=proj.name if proj else "", limit=5):
                        parts.append(f"- [{p['kind']}] {p['id']} · {p['label']} ({p['path']}:{p['line']})")
                if prompt or target_path or command:
                    base = cwd or os.getcwd()
                    t_paths = [expand(target_path, base)] if target_path else []
                    t_paths += extract_tool_targets("Bash", {"command": command}, base)[0]
                    for r in db.rules_for_paths(t_paths):
                        parts.append(f"- [rule] {r['rule_text']} ({r['rec_id']})")
                    for sc in visible_scenes(ws, db, prompt=prompt, command=command, paths=t_paths, active_project=proj):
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
        with MemoDB(ws, allow_stale=True) as db:
            plain, json_resp = handle_hook_event(ws, db, ev)
        if json_resp is not None:
            sys.stdout.write(json.dumps(json_resp, ensure_ascii=False) + "\n")
        elif plain:
            sys.stdout.write(plain + "\n")
        sys.stdout.flush()
    except Exception as exc:
        if dry_run:
            raise
        # Hooks must never break the user's coding agent session on unexpected errors
        default_dir = os.path.join(os.environ.get("XDG_STATE_HOME") or "~/.local/state", "labmemo")
        _note_failure(ws.state_dir if ws is not None else expand(default_dir), client, exc)
        return 0
    return 0
