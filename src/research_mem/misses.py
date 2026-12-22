"""The searches that matched no record, so that the words can become keywords of the record that answers them.

`research-mem search` appends each one to <state_dir>/search-misses.jsonl (credentials redacted, as in the statements);
`nightly` lists the frequent ones that still match nothing. `"search": {"log_misses": false}` turns it off.
"""

import datetime
import json
import os
import shlex
from collections import Counter

from . import ledger
from .store import local_lock
from .text import search_key

NAME = "search-misses.jsonl"
SIZE_MAX = 1 << 20            # the file stops growing here until nightly --apply drops the old lines
QUERY_MAX = 300
KEEP_DAYS = 30
LIMIT = 20
TRIES = 200                   # queries searched again in one night


def path_of(m):
    return os.path.join(m.state_dir, NAME)


def _on(m):
    opts = m.config.get("search")
    return not (isinstance(opts, dict) and opts.get("log_misses") is False)


def _key(r):
    return " ".join(search_key(r["q"]).split()), tuple(r.get("p") or ()), tuple(r.get("k") or ())


def rows(m, strict=False):
    out = []
    try:
        with open(path_of(m), encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and isinstance(r.get("q"), str) and isinstance(r.get("t"), str):
                    out.append(r)
    except OSError:
        if strict:
            raise
    return out


def note(m, query, projects, kinds, today):
    """Log one miss and return the line about earlier ones ("" for the first). A failure to write never stops a search."""
    if not _on(m):
        return ""
    try:
        query = " ".join(ledger.redact(query, ledger.redaction_patterns(m.config)).split())[:QUERY_MAX]
    except ValueError:                                      # a broken pattern in the config: save nothing unredacted
        return ""
    if not query:
        return ""
    row = {"t": str(today), "q": query, "p": sorted(projects or []), "k": sorted(kinds or [])}
    before = [r["t"] for r in rows(m) if _key(r) == _key(row)]
    path = path_of(m)
    try:
        os.makedirs(m.state_dir, mode=0o700, exist_ok=True)
        with local_lock(path + ".lock"):                    # nightly replaces the file
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                if os.fstat(fd).st_size < SIZE_MAX:
                    os.write(fd, (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
            finally:
                os.close(fd)
    except OSError:
        pass
    return m.words.miss_again % (len(before), max(before)) if before else ""


def nightly(m, today, apply=False):
    """The most frequent misses of the last KEEP_DAYS days that still match nothing. With apply, older lines are dropped."""
    if not _on(m):
        return []
    low = (datetime.date.fromisoformat(str(today)[:10]) - datetime.timedelta(days=KEEP_DAYS - 1)).isoformat()
    if apply:
        _drop(m, low)
    recent = [r for r in rows(m) if r["t"] >= low]
    count, last, first = Counter(map(_key, recent)), {}, {}
    for r in recent:
        last[_key(r)] = max(r["t"], last.get(_key(r), ""))
        first.setdefault(_key(r), r)
    out = []
    if recent:
        m.refresh(search=True)
    for k, n in sorted(count.items(), key=lambda x: (-x[1], x[0]))[:TRIES]:
        if len(out) == LIMIT:
            break
        r = first[k]
        try:
            if m.search(r["q"], r.get("p"), r.get("k"), limit=1, refresh=False)["total"]:
                continue
        except Exception:                                   # a project that is gone
            continue
        where = " (%s)" % ", ".join([*(r.get("p") or ()), *(r.get("k") or ())]) if r.get("p") or r.get("k") else ""
        out.append(m.words.miss_nightly % (r["q"], where, n, last[k], shlex.quote(r["q"])))
    return out


def _drop(m, low):
    from .writer import write
    path = path_of(m)
    if not os.path.isfile(path):
        return
    with local_lock(path + ".lock"):
        kept = [r for r in rows(m, strict=True) if r["t"] >= low]
        write(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept))
