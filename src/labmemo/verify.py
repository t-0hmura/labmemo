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
BACKGROUND = re.compile(r"\A\s*Command (?:running in background with ID|did not complete within)")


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


def transcripts(m, sid):
    """The logs Claude Code keeps of a session: its own and those of its subagents."""
    from . import fulltext
    out, sid = [], glob.escape(sid)
    for d in fulltext.session_dirs(m):
        base = os.path.join(glob.escape(d), "projects", "*", sid)
        out += glob.glob(base + ".jsonl") + glob.glob(os.path.join(base, "subagents", "**", "*.jsonl"), recursive=True)
    return out


def _failed(d, block):
    """Whether a tool result is no proof of success: an error, an interrupted or background call, or an exit status
    that the client explained instead of reporting an error (grep without a match)."""
    res = d.get("toolUseResult")
    if block.get("is_error") or isinstance(res, dict) and any(
            res.get(k) for k in ("interrupted", "backgroundTaskId", "returnCodeInterpretation", "timedOutAfterMs")):
        return True
    text = block.get("content")
    if isinstance(text, list):
        text = "".join(x.get("text") or "" for x in text if isinstance(x, dict))
    return bool(BACKGROUND.search(text or ""))


def last_run(files, check):
    """(start time, succeeded) of the last finished run of a check in these logs, or None."""
    calls, last = {}, None
    for path in files:
        try:
            with open(path, "rb") as f:
                for line in f:
                    if b'"tool_use"' not in line and b'"tool_result"' not in line:
                        continue
                    try:
                        d = json.loads(line.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    content = (d.get("message") or {}).get("content") if isinstance(d, dict) else None
                    for b in content if isinstance(content, list) else []:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "tool_use" and b.get("name") == "Bash" and isinstance(b.get("input"), dict):
                            if runs(b["input"].get("command"), check):
                                calls[b.get("id")] = _stamp(d.get("timestamp"))
                        elif b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                            t = calls.pop(b["tool_use_id"])
                            if last is None or t >= last[0]:
                                last = (t, not _failed(d, b))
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
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    files = transcripts(m, sid) if sid else []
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
