"""Facts that code decides instead of the agent: whether a command really succeeded after a file was last changed, and
whether a text about to be recorded holds a credential. Nothing here runs a command."""

import glob
import json
import os
import re
import time
from datetime import datetime

from . import ledger

SECRET_MIN = 12         # a shorter value, or one without both a letter and a digit, reads as a word or a placeholder
CLOCK_SLACK = 2.0       # seconds between the clock of a file server and that of the client's log
BACKGROUND = re.compile(r"\A\s*(?:Command (?:running in background with ID|did not complete within)|Tool is running as a background task)")
CODEX_EXIT = re.compile(r"(?:Process exited with code|Exit code:)\s*(-?\d+)")
CODEX_EXEC_CMD = re.compile(r"""exec_command\(\s*\{\s*cmd\s*:\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""")
CODEX_JSON_EXIT = re.compile(r'"exit_code"\s*:\s*(-?\d+)')
AGY_EXIT = re.compile(r"(?m)^Command exited with code (-?\d+)\.")


def credential(text, config=None):
    """The start of the first credential in a text (never its value: at most four characters), or ''. The built-in
    patterns count when the value could be a real one; a configured pattern counts as it is."""
    built_in = len(ledger.SECRET_PATTERNS)
    for i, pattern in enumerate(ledger.redaction_patterns(config)):
        for m in pattern.finditer(text or ""):
            value = m.group("secret") if "secret" in pattern.groupindex else m.group()
            if not value:
                continue
            if i >= built_in or len(value) >= SECRET_MIN and re.search(r"[A-Za-z]", value) and re.search(r"\d", value):
                return value[:4]
    return ""


def _separators(cmd):
    from . import selector
    return [word for kind, word, _, _, _ in selector.shell_parts(cmd) if kind == "separator" and word]


def _normal(cmd):
    return " ".join((cmd or "").replace("\\\n", " ").split())


def decides(check):
    """Whether the exit status of a shell line is that of the check: a pipe, ";", "||" or "&" can hide a failure."""
    return bool(_normal(check)) and all(s == "&&" for s in _separators(check))


def runs(line, check):
    """Whether a shell line that succeeded implies that the check succeeded: the check alone, or as the last part of a
    chain of "&&"."""
    line, check = _normal(line), _normal(check)
    return line == check or line.endswith("&& " + check) and decides(line)


def _stamp(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def transcripts(m, sid=""):
    """The session logs of Claude Code, Codex or Antigravity (agy) for the active session."""
    explicit = os.environ.get("LABMEMO_TRANSCRIPT") or ""
    if explicit:
        return [p for p in explicit.split(os.pathsep) if p and os.path.isfile(p)]
    from . import fulltext
    out = []
    sid = sid or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    if sid:
        esc = glob.escape(sid)
        for d in fulltext.session_dirs(m):
            base = os.path.join(glob.escape(d), "projects", "*", esc)
            out += glob.glob(base + ".jsonl") + glob.glob(os.path.join(base, "subagents", "**", "*.jsonl"), recursive=True)
    tid = os.environ.get("CODEX_THREAD_ID") or ""
    if tid:
        esc = glob.escape(tid)
        roots = [os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")]
        roots += [d for d in fulltext.session_dirs(m) if d not in roots]
        for d in roots:
            out += glob.glob(os.path.join(glob.escape(d), "sessions", "**", "*%s*.jsonl" % esc), recursive=True)
    agy_ids = [x for x in (os.environ.get("ANTIGRAVITY_CONVERSATION_ID"),
                           os.environ.get("ANTIGRAVITY_ROOT_CONVERSATION_ID")) if x]
    if agy_ids:
        app = os.path.expanduser(os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or "~/.gemini/antigravity-cli")
        for cid in dict.fromkeys(agy_ids):
            logs_dir = os.path.join(app, "brain", cid, ".system_generated", "logs")
            full_p = os.path.join(logs_dir, "transcript_full.jsonl")
            comp_p = os.path.join(logs_dir, "transcript.jsonl")
            if os.path.isfile(full_p):
                out.append(full_p)
            elif os.path.isfile(comp_p):
                out.append(comp_p)
    return list(dict.fromkeys(out))


def _failed(d, block):
    """Whether a Claude Code tool result is no proof of success."""
    res = d.get("toolUseResult")
    if block.get("is_error") or isinstance(res, dict) and any(
            res.get(k) for k in ("interrupted", "backgroundTaskId", "returnCodeInterpretation", "timedOutAfterMs")):
        return True
    text = block.get("content")
    if isinstance(text, list):
        text = "".join(x.get("text") or "" for x in text if isinstance(x, dict))
    return bool(BACKGROUND.search(text or ""))


def _codex_output_text(output):
    if isinstance(output, str):
        s = output.lstrip()
        if s.startswith("["):
            try:
                arr = json.loads(s)
                if isinstance(arr, list):
                    return "\n".join(str(x.get("text") or "") for x in arr if isinstance(x, dict))
            except ValueError:
                pass
        return output
    if isinstance(output, list):
        return "\n".join(str(x.get("text") or "") for x in output if isinstance(x, dict))
    return ""


def _codex_succeeded(text):
    if not text or BACKGROUND.search(text):
        return False
    codes = [int(x) for x in CODEX_JSON_EXIT.findall(text)]
    if codes:
        return all(c == 0 for c in codes)
    m = CODEX_EXIT.search(text)
    if m:
        return int(m.group(1)) == 0
    try:
        obj = json.loads(text)
        if isinstance(obj, dict) and "metadata" in obj and isinstance(obj["metadata"], dict):
            return obj["metadata"].get("exit_code") == 0
    except ValueError:
        pass
    return False


def _agy_arg_str(val):
    if not isinstance(val, str):
        return ""
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            parsed = json.loads(s)
            if isinstance(parsed, str):
                return parsed
        except ValueError:
            pass
    return val


def last_run(files, check):
    """(start time, succeeded) of the last finished run of a check in Claude Code, Codex or agy logs, or None."""
    last = None
    for path in files:
        calls = {}
        agy_pending = []
        try:
            with open(path, "rb") as f:
                for line in f:
                    if not any(tok in line for tok in (b'"tool_use"', b'"tool_result"', b'"response_item"',
                                                       b'"PLANNER_RESPONSE"', b'"GENERIC"')):
                        continue
                    try:
                        d = json.loads(line.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    if not isinstance(d, dict):
                        continue
                    dtype = d.get("type")
                    # 1. Claude Code
                    content = (d.get("message") or {}).get("content")
                    if isinstance(content, list):
                        for b in content:
                            if not isinstance(b, dict):
                                continue
                            if b.get("type") == "tool_use" and b.get("name") == "Bash" and isinstance(b.get("input"), dict):
                                if runs(b["input"].get("command"), check):
                                    calls[b.get("id")] = ("claude", _stamp(d.get("timestamp")))
                            elif b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                                _, t = calls.pop(b["tool_use_id"])
                                if last is None or t >= last[0]:
                                    last = (t, not _failed(d, b))
                    # 2. Codex rollouts
                    if dtype == "response_item" and isinstance(d.get("payload"), dict):
                        p = d["payload"]
                        ptype = p.get("type")
                        ts = _stamp(d.get("timestamp"))
                        if ptype == "function_call" and p.get("name") in ("exec_command", "shell", "local_shell"):
                            try:
                                args = json.loads(p.get("arguments") or "{}")
                            except ValueError:
                                args = {}
                            cmd = args.get("cmd") or args.get("command")
                            if isinstance(cmd, list):
                                cmd = " ".join(str(x) for x in cmd)
                            if isinstance(cmd, str) and runs(cmd, check):
                                calls[p.get("call_id")] = ("codex", ts)
                        elif ptype == "custom_tool_call" and p.get("name") == "exec":
                            src = str(p.get("input") or "")
                            cmds = []
                            for m in CODEX_EXEC_CMD.finditer(src):
                                raw = m.group(1)
                                try:
                                    cmds.append(json.loads(raw) if raw.startswith('"') else raw[1:-1])
                                except ValueError:
                                    pass
                            if len(cmds) == 1 and runs(cmds[0], check):
                                calls[p.get("call_id")] = ("codex", ts)
                        elif ptype in ("function_call_output", "custom_tool_call_output") and p.get("call_id") in calls:
                            _, t = calls.pop(p.get("call_id"))
                            ok = _codex_succeeded(_codex_output_text(p.get("output")))
                            if last is None or t >= last[0]:
                                last = (t, ok)
                        elif ptype == "local_shell_call":
                            act = p.get("action") if isinstance(p.get("action"), dict) else {}
                            cmd = act.get("command")
                            if isinstance(cmd, list):
                                cmd = " ".join(str(x) for x in cmd[-1:]) if len(cmd) >= 3 and cmd[1] == "-lc" else " ".join(str(x) for x in cmd)
                            if isinstance(cmd, str) and runs(cmd, check) and p.get("status") == "completed":
                                ok = p.get("exit_code") == 0
                                if last is None or ts >= last[0]:
                                    last = (ts, ok)
                    # 3. Antigravity (agy) transcript.jsonl / transcript_full.jsonl
                    if dtype == "PLANNER_RESPONSE" and isinstance(d.get("tool_calls"), list):
                        agy_pending = []
                        ts = _stamp(d.get("created_at"))
                        for tc in d["tool_calls"]:
                            if not isinstance(tc, dict):
                                continue
                            match = False
                            if tc.get("name") == "run_command" and isinstance(tc.get("args"), dict):
                                cmd = _agy_arg_str(tc["args"].get("CommandLine", ""))
                                match = runs(cmd, check)
                            agy_pending.append((match, ts))
                    elif dtype == "GENERIC" and agy_pending:
                        match, ts = agy_pending.pop(0)
                        if match:
                            body = str(d.get("content") or "")
                            bg = "Tool is running as a background task" in body
                            ec = d.get("exit_code")
                            if ec is None:
                                m = AGY_EXIT.search(body)
                                ec = int(m.group(1)) if m else None
                            ok = (not bg) and d.get("status") == "DONE" and ec == 0
                            t = ts or _stamp(d.get("created_at"))
                            if last is None or t >= last[0]:
                                last = (t, ok)
        except OSError:
            continue
    return last


def confirm(m, path, check):
    """'' when the check succeeded in this session after the file was last changed, else the reason it does not count."""
    v = m.words
    if not decides(check):
        return v.check_hides % _normal(check)
    if not os.path.isfile(path):
        return v.check_no_file % path
    files = transcripts(m)
    if not files:
        return v.check_no_log
    run = last_run(files, check)
    if run is None:
        return v.check_not_run % _normal(check)
    if not run[1]:
        return v.check_failed % _normal(check)
    changed = os.path.getmtime(path)
    if run[0] + CLOCK_SLACK < changed:
        return v.check_stale % (path, time.strftime("%H:%M:%S", time.localtime(changed)), _normal(check))
    return ""
