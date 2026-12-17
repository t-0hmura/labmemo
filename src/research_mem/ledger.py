"""The session's statements: what the user said and answered, kept next to the hook's session state.

A compaction replaces the first part of a conversation with a summary, and the user's own words go with it. The hook
appends each prompt and each answer to a question here, and gives the newest ones back after the compaction.
"""

import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from contextlib import suppress
from functools import lru_cache

from .core import expand
from .i18n import tx
from .store import local_lock

MAX_ENTRY = 4000              # characters kept of one statement
SUFFIX = ".ledger.jsonl"
REDACTED = "[REDACTED]"
_TOKEN_START = r"(?<![\w./\\%-])"
_TOKEN_END = r"(?![\w/\\%~+=-]|\.[\w/\\])"
_VALUE = r"[A-Za-z0-9_~+%-]+(?:\.[A-Za-z0-9_~+%-]+){2}={0,2}|[A-Za-z0-9_~+%-]+={0,2}"
_PEM_NEWLINE = r"(?:\r?\n|(?:\\r)?\\n)"
SECRET_PATTERNS = (
    re.compile(_TOKEN_START + r"sk-[A-Za-z0-9_-]{20,}" + _TOKEN_END),
    re.compile(_TOKEN_START + r"ghp_[A-Za-z0-9]{20,}" + _TOKEN_END),
    re.compile(_TOKEN_START + r"github_pat_[A-Za-z0-9_]{20,}" + _TOKEN_END),
    re.compile(_TOKEN_START + r"AKIA[A-Z0-9]{16}" + _TOKEN_END),
    re.compile(_TOKEN_START + r"xoxb-[0-9]+-[A-Za-z0-9-]{16,}" + _TOKEN_END),
    re.compile(_TOKEN_START + r"(?i:Authorization:[ \t]*Bearer)[ \t]+"
               r"(?P<secret>[A-Za-z0-9_~+%-]+(?:\.[A-Za-z0-9_~+%-]+)*={0,2})" + _TOKEN_END),
    re.compile(_TOKEN_START + r"[A-Z_][A-Z0-9_]*_(?:API_KEY|TOKEN|SECRET)[ \t]*=[ \t]*"
               r"(?P<quote>['\"]?)(?P<secret>" + _VALUE + r")(?P=quote)" + _TOKEN_END),
    re.compile(r"-----BEGIN (?P<label>(?:[A-Z0-9]+ )*PRIVATE KEY)-----[ \t]*" + _PEM_NEWLINE +
               r"(?P<secret>[\s\S]+?)(?=" + _PEM_NEWLINE + r"-----END (?P=label)-----)"),
)

def _options(config):
    opts = (config or {}).get("ledger")
    return opts if isinstance(opts, dict) else {}


@lru_cache(maxsize=16)
def _extra_patterns(patterns):
    return tuple(re.compile(pattern) for pattern in patterns)


def redaction_patterns(config=None):
    """The default and configured patterns, or an empty tuple when redaction is off."""
    opts = _options(config)
    if opts.get("redact") is False:
        return ()
    try:
        patterns = opts.get("redact_patterns", [])
        if not isinstance(patterns, list):
            raise TypeError
        return SECRET_PATTERNS + _extra_patterns(tuple(patterns))
    except (re.error, TypeError) as e:
        raise ValueError(tx("ledger.redact_patterns must be a list of valid regular expressions")) from e


def redact(text, patterns=SECRET_PATTERNS):
    """Replace matched credentials, preserving context around a named 'secret' group."""
    for pattern in patterns:
        if "secret" in pattern.groupindex:
            text = pattern.sub(_redact_group, text)
        else:
            text = pattern.sub(lambda match: REDACTED if match.group() else "", text)
    return text


def _redact_group(match):
    start, end = match.span("secret")
    if start == end:
        return match.group()
    return match.string[match.start():start] + REDACTED + match.string[end:match.end()]


def directory(m, opts):
    return expand(opts["state_dir"], m.base) if opts.get("state_dir") else os.path.join(m.state_dir, "hook")


def path_of(state_path):
    return (state_path[:-5] if state_path.endswith(".json") else state_path) + SUFFIX


RECORDED = ".recorded"


def session_id():
    """The id of the client session this process runs in ('' when the client does not say)."""
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID") or ""


def note_recorded(m, rid):
    """Note a decision id the current session recorded, beside the session's state file (nothing outside a session)."""
    sid = session_id()
    if not sid:
        return
    d = directory(m, m.config.get("hook") or {})
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        with open(os.path.join(d, re.sub(r"[^\w.-]", "_", sid)[:120] + RECORDED), "a", encoding="utf-8") as f:
            f.write(rid + "\n")
    except OSError:
        pass


def recorded(state_path):
    """The decision ids the session of ``state_path`` recorded, in order, each once."""
    path = (state_path[:-5] if state_path.endswith(".json") else state_path) + RECORDED
    try:
        with open(path, encoding="utf-8") as f:
            return list(dict.fromkeys(x.strip() for x in f if x.strip()))
    except OSError:
        return []


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _archive_file(source, info, root, *parts):
    """Publish a complete copy before removing the source. Keep any existing archive entry."""
    os.makedirs(root, mode=0o700, exist_ok=True)
    folder = root
    for part in parts:
        folder = os.path.join(folder, part)
        os.makedirs(folder, mode=0o700, exist_ok=True)
    target = os.path.join(folder, os.path.basename(source))
    with local_lock(os.path.join(root, ".lock")):
        if os.path.lexists(target):
            return False
        tmp = None
        try:
            version = _version(info)
            with open(source, "rb") as contents:
                if _version(os.fstat(contents.fileno())) != version:
                    return False
                with tempfile.NamedTemporaryFile(dir=folder, prefix=".archive-", delete=False) as copy:
                    tmp = copy.name
                    shutil.copyfileobj(contents, copy)
                    copy.flush()
                    os.utime(copy.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))
                    os.fsync(copy.fileno())
            if _version(os.lstat(source)) != version:
                return False
            os.replace(tmp, target)
            tmp = None
            if _version(os.lstat(source)) == version:
                os.unlink(source)
            return True
        finally:
            if tmp is not None:
                os.unlink(tmp)


def archive_expired(m):
    """Archive ledgers and session caches older than ledger.keep_days. Return the number archived."""
    days = _options(m.config).get("keep_days", 0)
    if not days or days < 0:
        return 0
    cutoff = time.time() - days * 86400
    root = os.path.join(m.state_dir, "archive")
    sessions = os.path.join(m.state_dir, "sessions")
    hook = directory(m, m.config.get("hook") or {})
    sources = (
        (hook, SUFFIX, ("hook",)),
        (sessions, ".json", ("sessions",)),
        (os.path.join(sessions, "claude"), ".json", ("sessions", "claude")),
        (os.path.join(sessions, "codex"), ".json", ("sessions", "codex")),
    )
    archived = 0
    for folder, suffix, parts in sources:
        with suppress(FileNotFoundError), os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.endswith(suffix):
                    with suppress(FileNotFoundError):
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                            archived += _archive_file(entry.path, info, root, *parts)
    return archived


def manage(m, days, delete, archive=False):
    """List, delete or archive statement files by their last modification time."""
    root = directory(m, m.config.get("hook") or {})
    v, now = m.words, time.time()
    count = size = old = deleted = archived = 0
    oldest, newest = float("inf"), float("-inf")
    failed = False
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if not entry.name.endswith(SUFFIX):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    count += 1
                    size += info.st_size
                    oldest = min(oldest, info.st_mtime)
                    newest = max(newest, info.st_mtime)
                    if days == 0 or now - info.st_mtime > days * 86400:
                        old += 1
                        if delete:
                            os.unlink(entry.path)
                            deleted += 1
                        elif archive:
                            archived += _archive_file(entry.path, info, os.path.join(m.state_dir, "archive"), "hook")
                except FileNotFoundError:                 # another process removed this ledger
                    continue
                except OSError as e:
                    print(v.statements_error % e, file=sys.stderr)
                    failed = True
    except FileNotFoundError:                             # no hook state yet
        pass
    except OSError as e:
        print(v.statements_error % e, file=sys.stderr)
        failed = True
    if delete:
        print(v.statements_deleted % deleted)
    elif archive:
        print(tx("Statement files archived: %d.") % archived)
    else:
        first = time.strftime("%Y-%m-%d", time.localtime(oldest)) if count else "-"
        last = time.strftime("%Y-%m-%d", time.localtime(newest)) if count else "-"
        print(v.statements_summary % (count, size, first, last, days, old))
    return int(failed)


def add(path, kind, text, stamp, question="", *, config=None):
    """Append one statement (kind 'user' or 'answer'); a failure to write is ignored."""
    text = (text or "").strip()
    if not text:
        return False
    try:
        patterns = redaction_patterns(config)
    except ValueError as e:
        print(tx("research-mem: %s") % e, file=sys.stderr)
        return False
    text = redact(text, patterns)
    row = {"t": stamp, "kind": kind, "text": text[:MAX_ENTRY] + ("…" if len(text) > MAX_ENTRY else "")}
    if question:
        row["q"] = " ".join(redact(question, patterns).split())[:300]
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        return True
    except OSError:
        return False


def end(path, stamp):
    """Note the end of a turn (the client's Stop): the statements before it were answered."""
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, (json.dumps({"t": stamp, "kind": "end"}) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except OSError:
        pass


def last_end(path):
    """The time of the last turn's end noted in a statements file ('' when none)."""
    last = ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"end"' in line:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict) and r.get("kind") == "end":
                        last = max(last, str(r.get("t") or ""))
    except OSError:
        pass
    return last


def codex_pending(entries, transcript, config):
    """Match ledger prompts to Codex turns. A later completion does not answer an interrupted turn."""
    from collections import defaultdict, deque

    turns, done = defaultdict(deque), set()
    try:
        patterns = redaction_patterns(config)
        with open(transcript, "rb") as f:
            for line in f:
                if b"task_complete" not in line and b"UserMessage" not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get("type") != "event_msg":
                    continue
                event = row.get("payload")
                if not isinstance(event, dict) or not isinstance(event.get("turn_id"), str):
                    continue
                if event.get("type") == "task_complete":
                    done.add(event["turn_id"])
                item = event.get("item")
                if not isinstance(item, dict) or item.get("type") != "UserMessage":
                    continue
                text = "".join(str(part.get("text", "")) for part in item.get("content") or []
                               if isinstance(part, dict))
                text = redact(text.strip(), patterns)
                turns[text[:MAX_ENTRY] + ("…" if len(text) > MAX_ENTRY else "")].append(event["turn_id"])
    except (OSError, ValueError):
        return entries
    return [r for r in entries if r.get("kind") == "answer" or not turns[r["text"]]
            or turns[r["text"]].popleft() not in done]


def rows(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get("text"):
                    out.append(r)
    except OSError:
        pass
    return out


def pick(entries, since, budget, width=lambda r: len(r["text"]) + 40):
    """(chosen entries oldest first, number left out): the statements after `since` newest first, then the earlier
    ones, whole entries only, within budget characters. The newest entry is cut to fit when it alone is too long."""
    order = [i for i, r in enumerate(entries) if r.get("t", "") > (since or "")][::-1]
    order += [i for i, r in enumerate(entries) if r.get("t", "") <= (since or "")][::-1]
    chosen, room = {}, budget
    for i in order:
        r = entries[i]
        need = width(r)
        if need > room:
            if not chosen and room > 200:
                chosen[i] = dict(r, text=r["text"][:room - 60] + "…")
            break
        chosen[i] = r
        room -= need
    return [chosen[i] for i in sorted(chosen)], len(entries) - len(chosen)


def local(stamp):
    """A UTC stamp (YYYY-MM-DDTHH:MM:SS) as local month/day hour:minute."""
    try:
        import calendar
        return time.strftime("%m/%d %H:%M", time.localtime(calendar.timegm(time.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S"))))
    except (ValueError, TypeError):
        return str(stamp)[:16]
