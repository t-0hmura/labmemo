"""The session's statements: what the user said and answered, kept verbatim next to the hook's session state.

A compaction replaces the first part of a conversation with a summary, and the user's own words go with it. The hook
appends each prompt and each answer to a question here, and gives the newest ones back after the compaction.
"""

import json
import os
import re
import stat
import sys
import time

from .core import expand

MAX_ENTRY = 4000              # characters kept of one statement
SUFFIX = ".ledger.jsonl"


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


def manage(m, days, delete):
    """List or delete statement files by their last modification time."""
    root = directory(m, m.config.get("hook") or {})
    v, now = m.words, time.time()
    count = size = old = deleted = 0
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
    else:
        first = time.strftime("%Y-%m-%d", time.localtime(oldest)) if count else "-"
        last = time.strftime("%Y-%m-%d", time.localtime(newest)) if count else "-"
        print(v.statements_summary % (count, size, first, last, days, old))
    return int(failed)


def add(path, kind, text, stamp, question=""):
    """Append one statement (kind 'user' or 'answer'); a failure to write is ignored."""
    text = (text or "").strip()
    if not text:
        return False
    row = {"t": stamp, "kind": kind, "text": text[:MAX_ENTRY] + ("…" if len(text) > MAX_ENTRY else "")}
    if question:
        row["q"] = " ".join(question.split())[:300]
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
