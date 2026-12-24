"""Writing a project's own files: decisions, rejections, retractions, done to-dos, LOG entries, incidents, the decision
index, and the monthly move of LOG.md.

A port of the harness's ``bin/record`` and ``bin/logrotate.py``: the same formats, the same numbering and the same locks,
so that labmemo, the harness's tools and several agents can write one project at the same time.

- Dates are today's in the configured time zone (``"timezone"`` in the config; Asia/Tokyo when a harness source is
  configured, as the harness does; else the local time).
- A D number is the largest one in DECISIONS.md, log/decisions_replaced.md, LOG.md and log/*.md, plus 1 (never reused).
  Two projects can share their decision number sequence.
- While it reads and writes, a writer holds the POSIX lock (``lockf``) on ``<project dir>/.record.lock``, and on the
  ``.record.lock`` of the directory that holds the target of a record file that is a symlink, taken in real-path order
  (the harness's ``bin/record`` and ``bin/logrotate.py`` take the same locks). Inside one process a thread lock is held
  too, because POSIX locks do not exclude the threads of one process.
- Each target is read again right before it is replaced; when one changed since the first read (another host or
  session wrote it), the write is done again once from the current files, and refused when it changes again.
- A file is replaced through a temporary file beside the real file (a symlinked record file stays a symlink).
"""

import argparse
import contextlib
import datetime
import errno
import glob
import os
import re
import sys
import tempfile
import threading
import time

try:
    import fcntl
except ImportError:                                  # not POSIX: writing project files is refused
    fcntl = None

from .i18n import tx
from . import ledger, sources, spaces, users, verify
from .store import chmod_if_owner, is_shared_dir, makedirs_shared
from .text import normalize
from .words import JA

DLINE = re.compile(r"^(- )?D(\d+) \d{4}-\d{2}-\d{2}\b")
XLINE = re.compile(r"^(- )?× \d{4}-\d{2}-\d{2}\b")
IDX_START, IDX_END = JA.index_start, JA.index_end
LOCK_WAIT = 60                                       # seconds to wait for a lock another writer holds
ROTATE_LOCK_WAIT = 30
TRACK_BYTES, TRACK_KEEP = 8192, 3      # a track over 8 KB loses its oldest state lines, but keeps its newest three
RECORD_FILES = ("AGENTS.md", "DECISIONS.md", "LOG.md", "ARCHIVE.md", "log")
RELATED_TOP, RELATED_MAX = 3, 450
RELATED_HEAD = JA.related_head
ROTATE_DATE = re.compile(r"^## (\d{4}-\d{2}-\d{2})")
ACTIONS = ("decide", "premises", "challenge", "resolve", "keywords", "retract", "done", "reject", "log", "incident", "rule", "attempt", "index", "archive")
REVISION_ACTIONS = ("decide", "premises", "challenge", "resolve", "retract")    # what --if-revision can guard
COMMANDS = ("record", "rotate")
TMP_SUFFIX = ".labmemo-tmp"
INCIDENT_USAGE = JA.incident_usage

_PROCESS_LOCK = threading.RLock()


class WriteError(Exception):
    """A write refused: unknown project, missing file or heading, bad arguments, a lock not had, files that kept changing."""


class Changed(Exception):
    """A target file changed between the first read and its replace."""


class Outranked(Exception):
    """The decisions to change belong to people who stand above the writer (users.py): [(D<n>, owner)]."""


# --- files and locks ----------------------------------------------------------------------------------

def read(path):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return None


def write(path, text, *, seen=..., mode=0o644, shared=False):
    """Replace path atomically, keeping its mode. A symlinked record file stays a symlink: the temporary file is made
    beside the resolved real file, and that file is replaced."""
    path = os.path.realpath(path)
    shared = shared or is_shared_dir(os.path.dirname(path))
    if os.path.exists(path):
        mode = (os.stat(path).st_mode & 0o7777) | (0o664 if shared else 0)
    elif shared:
        mode = 0o664
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix="." + os.path.basename(path) + ".", suffix=TMP_SUFFIX)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if seen is not ... and read(path) != seen:
            raise Changed(path)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def lock_dirs(d):
    """{real path: dir to open .record.lock in}: d itself, plus the dir that holds the target of a record file that is a
    symlink (for log/, the dir above the real log dir), as the harness's bin/record and logrotate.py take them."""
    out = {os.path.realpath(d): d}
    for n in RECORD_FILES:
        p = os.path.join(d, n)
        if os.path.islink(p):
            q = os.path.dirname(os.path.realpath(p))
            out.setdefault(q, q)
    return out


def _lock_one(p, t0, wait, v):
    """(open file with the POSIX lock held, None) or (None, the reason)."""
    if fcntl is None:
        return None, v.lock_no_posix % p
    try:
        f = open(p, "a")
    except OSError as e:
        return None, v.lock_open_failed % (p, e)
    if is_shared_dir(os.path.dirname(p)):
        chmod_if_owner(p, 0o664)
    while True:
        try:
            fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f, None
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EACCES):
                f.close()
                return None, v.lock_failed % (p, e)
        if time.monotonic() - t0 > wait:
            f.close()
            return None, v.lock_timeout % (wait, p)
        time.sleep(0.2)


def one_line(text):
    """A field written into one line (a decision, the user's words, a rejection, a log title): line breaks become spaces,
    so a paragraph sent as one field never splits the line or adds headings and D lines of its own."""
    return " ".join(x.strip() for x in str(text or "").splitlines() if x.strip())


def body_lines(lines):
    """The lines of a log body, a line with breaks split into lines."""
    return [y.strip() for x in lines for y in str(x).splitlines() if y.strip()]


def take_locks(d, wait=None, also=(), v=JA):
    """(held, None) with the project's .record.lock files held (one per dir of lock_dirs, of d and of the dirs in also,
    in real-path order, so two writers never wait on each other), or (None, the reason). held.close() releases them."""
    wait = LOCK_WAIT if wait is None else wait
    t0 = time.monotonic()

    def all_dirs():
        out = {}
        for x in [d] + [y for y in also if os.path.isdir(y)]:
            out.update(lock_dirs(x))
        return out

    for _ in range(3):
        dirs = all_dirs()
        held = contextlib.ExitStack()
        for real in sorted(dirs):
            f, why = _lock_one(os.path.join(dirs[real], ".record.lock"), t0, wait, v)
            if f is None:
                held.close()
                return None, why
            held.enter_context(f)
        if all_dirs() == dirs:                       # no symlink moved while we waited
            return held, None
        held.close()
    return None, v.lock_symlink_changed % d


@contextlib.contextmanager
def locked(d, wait=None, also=(), v=JA):
    with _PROCESS_LOCK:
        held, why = take_locks(d, wait, also, v)
        if held is None:
            raise WriteError(why)
        with held:
            yield


def replace_all(writes, mode=0o644):
    """writes: [(path, text read first or None, new text)]. Re-read every target right before replacing any; raise
    Changed if one differs from the first read."""
    for path, seen, _ in writes:
        if read(path) != seen:
            raise Changed(path)
    done = []
    try:
        for path, seen, new in writes:
            path = os.path.realpath(path)
            makedirs_shared(os.path.dirname(path))
            write(path, new, seen=seen, mode=mode)
            done.append((path, seen, new))
    except Changed:
        # A retry must not append twice. Undo only our own unchanged writes.
        for path, seen, new in reversed(done):
            if read(path) == new:
                if seen is None:
                    os.unlink(path)
                else:
                    write(path, seen, seen=new)
        raise


# --- the text of DECISIONS.md ---------------------------------------------------------------------------

def sections(lines):
    """[(heading index or -1, start, end)] for each '## ' section; the preamble has heading -1."""
    heads = [i for i, l in enumerate(lines) if l.startswith("## ")]
    out, prev = [], -1
    for i in heads + [len(lines)]:
        out.append((prev, prev + 1 if prev >= 0 else 0, i))
        prev = i
    return out


def decision_sections(lines):
    """The names and line bounds of level-two headings in a decisions file."""
    return [(lines[h][3:].strip(), (h, s, e)) for h, s, e in sections(lines) if h >= 0]


def style(lines, rx):
    """('- ' or '', newest_first) from the matching lines."""
    hits = [l for l in lines if rx.match(l)]
    dash = sum(1 for l in hits if l.startswith("- ")) * 2 > len(hits) if hits else False
    nums = [int(rx.match(l).group(2)) for l in hits if rx is DLINE]
    newest_first = len(nums) >= 2 and nums[0] > nums[-1]
    return ("- " if dash else ""), newest_first


def insert_in(lines, s, e, new, rx, newest_first):
    """Put new at the top or bottom of the matching lines of section [s, e)."""
    idx = [i for i in range(s, e) if rx.match(lines[i])]
    if not idx:
        j = e
        while j > s and not lines[j - 1].strip():
            j -= 1
        lines[j:j] = [new]
    elif newest_first:
        lines[idx[0]:idx[0]] = [new]
    else:
        lines[idx[-1] + 1:idx[-1] + 1] = [new]


def active(line, v=JA):
    return bool(DLINE.match(line)) and not re.match(r"^(- )?D\d+ \d{4}-\d{2}-\d{2} · " + re.escape(v.hold_marker), line)


def index_lines(lines, v=JA):
    """The index block for the second-level headings."""
    out = []
    for h, s, e in sections(lines):
        if h < 0:
            continue
        ds = ["D%s" % DLINE.match(l).group(2) for l in lines[s:e] if active(l, v)]
        xs = sum(1 for l in lines[s:e] if XLINE.match(l))
        out.append(v.index_row(lines[h][3:].strip(), ds, xs))
    return [v.index_start] + out + [v.index_end]


def with_index(lines, force=False, v=JA):
    """lines with the index block rebuilt (or put after line 1 when force); unchanged when there is no block."""
    lines = list(lines)
    if v.index_start in lines and v.index_end in lines:
        a, b = lines.index(v.index_start), lines.index(v.index_end)
        del lines[a:b + 1]
        lines[a:a] = index_lines(lines, v)
    elif force:
        rest = lines[1:]
        while rest and not rest[0].strip():
            rest.pop(0)
        lines = lines[:1] + [""] + index_lines(lines, v) + [""] + rest
    return lines


def split_ids(spec):
    if isinstance(spec, (list, tuple)):
        spec = ",".join(str(x) for x in spec)
    return [x.strip() for x in re.split(r"[,、\s]+", spec or "") if x.strip()]


def take_decisions(lines, ids, v=JA):
    if not ids or len(ids) != len(set(ids)) or any(not re.fullmatch(r"D\d+", r) for r in ids):
        raise WriteError(v.decision_ids_invalid)
    moved = []
    for r in ids:
        hits = [l for l in lines if DLINE.match(l) and "D%s" % DLINE.match(l).group(2) == r]
        if len(hits) != 1:
            raise WriteError(v.decision_id_not_unique % r)
        moved.extend(hits)
    return [l for l in lines if l not in moved], moved


def replaced_in_place(lines, v=JA):
    """[(old id, new number, date, "replace" or "correct")] for the active decision lines that another decision line
    of the same file says it replaces or corrects (「D<n> を置き換え」 / "replaces D<n>"), oldest replacement first."""
    have = {"D%s" % DLINE.match(l).group(2) for l in lines if DLINE.match(l)}
    out, seen = [], set()
    for l in lines:
        mm = re.match(r"^(?:- )?D(\d+) (\d{4}-\d{2}-\d{2})\b", l)
        if not mm or not active(l, v):                    # a pending decision replaces nothing yet
            continue
        for g in sources.change_references(re.sub(r"^\s*·\s*", "", l[mm.end():]), v):
            action = "correct" if g.group("action") in (v.correct_reference, v.correct_action) else "replace"
            for old in re.findall(r"D\d+", g.group("ids")):
                if old in have and old != "D" + mm.group(1) and old not in seen:
                    seen.add(old)
                    out.append((old, mm.group(1), mm.group(2), action))
    return sorted(out, key=lambda x: (x[2], int(x[1])))


def archive_write(d, moved, heading, v=JA, base=None):
    """(path, text read, new text) of log/decisions_replaced.md with ``moved`` under ``heading``; ``base`` is a text
    this write already changed (several headings at once)."""
    rp = os.path.join(d, "log", "decisions_replaced.md")
    seen = read(rp)
    old = base if base is not None else seen if seen is not None else v.archive_title % os.path.basename(d)
    ol = old.rstrip("\n").split("\n")
    have = set(ol)
    moved = [l for l in moved if l not in have]          # moved by an earlier, interrupted write
    if not moved:
        return rp, seen, old
    k = next((i for i, l in enumerate(ol) if l.startswith("## ")), len(ol))
    block = ["## " + heading] + moved + [""]
    if k == len(ol):
        ol += [""] + block[:-1]
    else:
        ol[k:k] = block
    return rp, seen, "\n".join(ol).rstrip("\n") + "\n"


def same_topic(lines, h, s, e, top=15, width=100, v=JA):
    """Section [s, e)'s current decisions: newest first, each cut to width characters, top lines at most."""
    ds = sorted((l[2:] if l.startswith("- ") else l for l in lines[s:e] if active(l, v)),
                key=lambda l: -int(DLINE.match(l).group(2)))
    head = v.topic_current % lines[h].strip()
    if not ds:
        return [head + v.topic_empty]
    out = [head + v.topic_total % len(ds)]
    for line in ds[:top]:
        from . import premises
        body = sources.D_LINE.match(line)[3]
        tag = v.choice_tag(sources.decision_by(body, v)) + premises.tag(v, [], premises.Marks(body, v).open())
        out.append("  " + (line[:width] + "…" if len(line) > width else line) + tag)
    if len(ds) > top:
        out.append(v.topic_more % (len(ds) - top))
    return out


# --- the text of the track and LOG.md -----------------------------------------------------------------

def log_moved(d, text, title, moved, today):
    """Prepend a dated LOG entry without changing the moved lines or existing text."""
    lines = (text if text is not None else "# %s LOG\n" % os.path.basename(d)).splitlines(keepends=True)
    k = next((i for i, l in enumerate(lines) if l.startswith("## ")), len(lines))
    prefix = "".join(lines[:k])
    sep = "" if prefix.endswith(("\n\n", "\r\n\r\n")) else "\n" if prefix.endswith("\n") else "\n\n"
    body = "".join(l if l.endswith("\n") else l + "\n" for l in moved)
    return prefix + sep + "## %s %s\n" % (today, title) + body + "\n" + "".join(lines[k:])


def track_bounds(lines, anchor):
    if not anchor:
        return 0, len(lines)
    heads = [(i, len(m.group(1))) for i, l in enumerate(lines)
             if (m := re.match(r"^(#+) (.+?)\s*$", l)) and m.group(2) == anchor]
    if len(heads) != 1:
        return 0, 0
    start, level = heads[0]
    end = next((i for i in range(start + 1, len(lines))
                if (m := re.match(r"^(#+) ", lines[i])) and len(m.group(1)) <= level), len(lines))
    return start, end


def track_section(lines, heading, bounds=None):
    s, e = bounds or (0, len(lines))
    heads = [(i, len(m.group(1))) for i in range(s, e)
             if (m := re.match(r"^(#+) (.+?)\s*$", lines[i])) and m.group(2) == heading]
    if len(heads) != 1:
        return None
    head, level = heads[0]
    start = head + 1
    end = next((i for i in range(start, e)
                if (m := re.match(r"^(#+) ", lines[i])) and len(m.group(1)) <= level), e)
    return start, end


ITEM = re.compile(r"^(?:[-*] |\d+\. )")
ARCHIVE_HEAD = re.compile(r"^## A(\d+)\b")
SENTENCE_WIDTH = 300
PREVIEW_WIDTH = 32
PREVIEW_TOKEN = re.compile(r"[DS]\d+|`[^`]*`|\[[^\]]*\](?:\([^)]*\))?|〔A\d+〕|"
                           r"(?<![\w./~-])(?:[\w.@+~-]*/)+[\w.@+-]+")


def track_items(lines, start, end):
    """[(first line, line after the last)] of the bullet and numbered items in lines[start:end].  A line right
    under an item that does not start one continues it."""
    out = []
    for i in range(start, end):
        if ITEM.match(lines[i]):
            out.append([i, i + 1])
        elif out and out[-1][1] == i and lines[i].strip() and not lines[i].startswith("#"):
            out[-1][1] = i + 1
    return [tuple(x) for x in out]


def archive_bodies(text):
    return {m[1]: "\n".join(body) for head, _, _, body in sources.sections(text.splitlines())
            if (m := sources.A_HEAD.match(head))}


def with_originals(text, bodies, v):
    """A reference in the omitted part still counts. An edited item can link to earlier versions."""
    if not bodies:
        return text
    mark = re.compile(v.archive_mark_pattern())
    pending, seen, parts = mark.findall(text), set(), [text]
    while pending:
        number = pending.pop()
        if number in bodies and number not in seen:
            seen.add(number)
            parts.append(bodies[number])
            pending.extend(mark.findall(parts[-1]))
    return "\n".join(parts)


def status_date(line):
    """Only a leading full date dates the line (a time may follow it in brackets: 2026-11-28（02:41）：); dates in
    quoted history do not."""
    m = re.match(r"^\s*(?:[-*] |\d+\. )?\[?(\d{4}-\d{2}-\d{2})\]?(?=$|\s|[:：·（(])", line)
    try:
        return datetime.date.fromisoformat(m.group(1)) if m else None
    except ValueError:
        return None


def status_referenced(line, future, v=JA):
    """Only explicit references in open work protect a state line from the move."""
    def references(text):
        ids = re.findall(r"(?<![A-Za-z0-9_])(?:[DS]\d+|\d{8}[_-][A-Za-z0-9_-]+)(?![A-Za-z0-9_])", text)
        paths = re.findall(r"(?<![A-Za-z0-9_./~-])[A-Za-z0-9_@.+~-]*(?:/[A-Za-z0-9_@.+-]+)+", text)
        return set(ids) | set(sources.paths_in(text)) | {
            p.rstrip(".") for p in paths if not re.fullmatch(r"\d+(?:/\d+)+\.?", p)}

    if references(line) & references(future):
        return True
    return any(re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", line)
               for name in re.findall(r"`([^`\n]+)`", future))


def largest_sections(lines, v):
    """The three largest sections of the remaining track, including their headings, in UTF-8 bytes."""
    level = next((len(m[1]) for line in lines if (m := re.match(r"^(#+) (.+?)\s*$", line))
                  and m[2] in (v.track_state, v.track_todo, v.track_purpose, v.track_constraints, v.track_references)), 2)
    sizes = []
    for line in lines:
        if line.startswith("#" * level + " ") or not sizes:
            sizes.append([0, line.lstrip("# ").strip() if line.startswith("#") else "…"])
        sizes[-1][0] += len(line.encode("utf-8"))
    return v.list_separator.join("%s (%s)" % (title, v.track_bytes % size)
                                 for size, title in sorted(sizes, reverse=True)[:3])


# --- LOG.md's monthly move (bin/logrotate.py) ----------------------------------------------------------

def _rotate_sections(lines):
    head, secs, cur = [], [], None
    for l in lines:
        if l.startswith("## "):
            m = ROTATE_DATE.match(l)
            cur = (m.group(1) if m else None, [l])
            secs.append(cur)
        elif cur is None:
            head.append(l)
        else:
            cur[1].append(l)
    return head, secs


def _rotate_body(secs):
    out = []
    for _, ls in secs:
        ls = list(ls)
        while ls and not ls[-1].strip():
            ls.pop()
        out.append("\n".join(ls))
    return "\n\n".join(out) + "\n" if out else ""


def _nonblank(text, v):
    import collections
    return collections.Counter(l for l in text.splitlines() if l.strip() and not l.startswith(v.rotate_note))


def _rotate_read(f):
    with open(f, encoding="utf-8", newline="") as fh:
        return fh.read()


def _rotate_move(path, month, v):
    """One pass of the move: (msgs, done). Nothing is written and done is False when a file changed since it was read."""
    import collections
    msgs = []
    text = _rotate_read(path)
    head, secs = _rotate_sections(text.replace("\r\n", "\n").split("\n"))
    title = next((l for l in head if l.startswith("# ")), "# " + os.path.basename(os.path.dirname(path)) + " LOG")
    for d, ls in secs:
        if d is None:
            msgs.append(v.rotate_undated % (path, ls[0][:60]))
    old = [(d, ls) for d, ls in secs if d and d[:7] < month]
    if not old:
        return msgs, True
    keep = [(d, ls) for d, ls in secs if not (d and d[:7] < month)]
    logdir = os.path.join(os.path.dirname(path), "log")
    by = collections.OrderedDict()
    for d, ls in old:
        by.setdefault(d[:7], []).append((d, ls))
    writes, before, after = {}, _nonblank(text, v), collections.Counter()
    seen = {path: text}
    name = title.lstrip("# ").strip()
    for mo, new in by.items():
        f = os.path.join(logdir, mo + ".md")
        cur_head, cur = [], []
        seen[f] = None
        if os.path.exists(f):
            t = seen[f] = _rotate_read(f)
            before += _nonblank(t, v)
            cur_head, cur = _rotate_sections(t.replace("\r\n", "\n").split("\n"))
        mtitle = next((l for l in cur_head if l.startswith("# ")), v.rotate_month_title.format(name=name, year=mo[:4], month=int(mo[5:])))
        merged = sorted(new + cur, key=lambda s: s[0] or "", reverse=True)
        writes[f] = mtitle + "\n\n" + _rotate_body(merged)
        before[mtitle] += 0 if seen[f] is not None else 1
    past = sorted(set(os.path.splitext(x)[0] for x in (os.listdir(logdir) if os.path.isdir(logdir) else [])
                      if re.match(r"\d{4}-\d{2}\.md$", x)) | set(by), reverse=True)
    note = v.rotate_note + v.list_separator.join("`log/%s.md`" % p for p in past) + v.rotate_note_end
    other = [l for l in head if l.strip() and not l.startswith("# ") and not l.startswith(v.rotate_note)]
    writes[path] = "\n\n".join([title, note] + (["\n".join(other)] if other else [])) + "\n\n" + _rotate_body(keep)
    for t in writes.values():
        after += _nonblank(t, v)
    if +before != +after:
        return msgs + [v.rotate_mismatch % path], True
    mode = os.stat(path).st_mode & 0o7777                 # a new month file is no more open than LOG.md
    try:
        replace_all([(f, seen[f], t) for f, t in writes.items()], mode=mode)
    except Changed:
        return msgs, False
    msgs.append(v.rotate_moved % (path, len(old), v.id_separator.join("log/%s.md" % m for m in by)))
    return msgs, True


def rotate_pending(path, month, v=JA):
    """[message] naming the sections of earlier months in ``path``, without moving anything."""
    if not os.path.isfile(path):
        return []
    try:
        _, secs = _rotate_sections(_rotate_read(path).split("\n"))
    except OSError as e:
        return [v.rotate_error % (path, e)]
    old = [d for d, _ in secs if d and d[:7] < month]
    if not old:
        return []
    months = sorted({d[:7] for d in old}, reverse=True)
    return [v.rotate_pending.format(path=path, n=len(old), months=v.list_separator.join(months))]


def rotate_one(path, month, min_age, now=None, v=JA):
    now = now or time.time()
    if now - os.stat(path).st_mtime < min_age:
        return [v.rotate_recent % (path, min_age)]
    with _PROCESS_LOCK:
        d = os.path.dirname(os.path.abspath(path))
        # The harness shim supplies a two-argument lock function for this entry point.
        held, why = take_locks(d, ROTATE_LOCK_WAIT) if v is JA else take_locks(d, ROTATE_LOCK_WAIT, v=v)
        if held is None:
            if why.startswith(v.lock_timeout_prefix):
                why = v.rotate_busy % path
            else:
                why = why.replace(v.lock_stopped, v.rotate_deferred)
            return [why]
        with held:
            for _ in range(2):
                msgs, done = _rotate_move(path, month, v)
                if done:
                    return msgs
            return msgs + [v.rotate_changed % path]


# --- the writer ----------------------------------------------------------------------------------------

def _tz(memory):
    name = memory.config.get("timezone")
    if name is None and any(s.get("type") == "harness" for s in memory.config.get("sources", [])):
        name = "Asia/Tokyo"
    if not name:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:                               # no zone data: the harness's zone is UTC+9 all year
        return datetime.timezone(datetime.timedelta(hours=9)) if name == "Asia/Tokyo" else None


def _session_line(session, v):
    """The session line of a LOG entry: from the argument, else from the client's environment, else none."""
    if session is not None:
        return v.session_line % session if session.strip() else None
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID") or ""
    tool = "Claude" if os.environ.get("CLAUDE_CODE_SESSION_ID") else "Codex" if sid else ""
    return v.session_tool_line % (tool, sid) if sid else None


def parse_incident(args, v=JA):
    """Incident CLI arguments with a search description or a reason to omit it, the rule (--rule) and the files or
    directories it is for (--on, repeated; --on none for none). -> (project, title, lines, affects, reason, rule, on)."""
    pos, found, reason, rule, on, errors, i = [], None, None, None, [], [], 0
    while i < len(args):
        arg = args[i]
        if arg in ("--rule", "--on", "--error"):
            if i + 1 >= len(args) or not args[i + 1].strip() or (arg == "--rule" and rule is not None):
                raise WriteError(v.incident_usage)
            if arg == "--rule":
                rule = args[i + 1]
            elif arg == "--on":
                on.append(args[i + 1].strip())
            else:
                errors.append(args[i + 1])
            i += 2
        elif arg == "--affects":
            if found is not None or reason is not None or i + 1 >= len(args) or not args[i + 1].strip():
                raise WriteError(v.incident_usage)
            value, i = args[i + 1].strip(), i + 2
            if value == "none":
                if i >= len(args) or not args[i].strip() or args[i].startswith("--"):
                    raise WriteError(v.incident_usage)
                reason, i = args[i], i + 1
            elif v.affects_separator not in value.strip(v.affects_separator):
                raise WriteError(v.incident_usage)
            else:
                found = value
        elif arg.startswith("--"):
            raise WriteError(v.incident_usage)
        else:
            pos.append(arg)
            i += 1
    if len(pos) < 3 or not all(x.strip() for x in pos) or (reason is None and found is None) or rule is None or not on:
        raise WriteError(v.incident_usage)
    return pos[0], pos[1], pos[2:], ("none" if reason is not None else found), reason, rule, on, errors


class Writer:
    """Writes a project's DECISIONS.md, log/decisions_replaced.md, LOG.md and track as the harness's bin/record does.

    Every method returns {"path", "written", "shown", "related", "warnings", "messages"}: the file written, the lines
    written, the lines shown before writing (the topic's current decisions), the briefs of other projects' related
    decisions, what bin/record prints on stderr, and what it prints on stdout after the shown lines."""

    def __init__(self, memory, related=True, today=None, any_dir=False):
        self.m = memory
        self.v = memory.words
        self.related = related
        self._today = today
        self.any_dir = any_dir          # bin/record: an absolute dir is written as given, inside a project or not
        self.expect = {}                # {decision id: revision}: write only while each one is still as it was read
        self._checked = None            # DECISIONS.md as it was when the revisions were compared

    # --- names, dirs and dates -----------------------------------------------------------------------
    def today(self):
        if self._today:
            return self._today
        tz = _tz(self.m)
        return (datetime.datetime.now(tz) if tz else datetime.datetime.now()).strftime("%Y-%m-%d")

    def _prep(self):
        self.m._load_hidden()
        self.m.projects = self.m._projects()

    def _rows(self):
        """[(project, aliases text, track spec)] of every configured project, hidden or not (numbering must see them)."""
        out = []
        for src in self.m.config.get("sources", []):
            t = src.get("type")
            if t == "harness":
                from .core import expand
                home = expand(src.get("home", "~/harness"), self.m.base)
                mp = expand(src.get("map") or os.path.join(home, "desk", "projects.tsv"), self.m.base)
                lines = (sources.read_lines(mp) or [])
                lines = [l for l in lines if not l.startswith("#")]
                cols = [c.strip() for c in lines[0].split("\t")] if lines else []
                for l in lines[1:]:
                    if not l.strip():
                        continue
                    r = dict(zip(cols, [c.strip() for c in l.split("\t")]))
                    if re.match(r"/\S+\.md(#.*)?$", r.get("track") or ""):
                        out.append((r.get("project", ""), r.get(self.v.map_aliases, ""), r["track"]))
            elif t == "project":
                from .core import expand
                root = expand(src["root"], self.m.base)
                out.append((src["name"], " ".join(src.get("aliases", [])), os.path.join(root, "AGENTS.md")))
        return out

    def _map_dir(self, name):
        for pj, aliases, track in self._rows():
            d = os.path.dirname(track.split("#")[0])
            names = {w.lower() for w in re.split(r"[\s,、/・]+", pj + " " + aliases) if w} | {os.path.basename(d).lower()}
            if name.lower() in names:
                return d
        return None

    def project_dir(self, project):
        """(name, dir) of a project given by name, alias or an absolute dir inside a known project."""
        v = self.v
        from .core import MemoryError_
        self._prep()
        if not project or not str(project).strip():
            raise WriteError(v.project_required)
        project = str(project).strip()
        if project.startswith("/"):
            if not os.path.isdir(project):
                raise WriteError(v.dir_missing % project)
            name = self.m.project_of_path(project)
            if self.any_dir:
                return name or os.path.basename(project.rstrip("/")), project.rstrip("/")
            if not name:
                raise WriteError(v.dir_unknown % project)
            return name, self.m.projects[name]["root"].rstrip("/")
        try:
            name = self.m.resolve(project)
        except MemoryError_ as e:
            hits = [n for n, p in self.m.projects.items() if os.path.basename(p["root"].rstrip("/")).lower() == project.lower()]
            if len(hits) != 1:
                if getattr(e, "candidates", None):                # the name is ambiguous, not unknown
                    raise WriteError(v.project_ambiguous % (project, e))
                there = spaces.where(self.m, project)
                raise WriteError(v.space_elsewhere % (project, there, there) if there else v.project_unknown % project)
            name = hits[0]
        return name, self.m.projects[name]["root"].rstrip("/")

    def _check(self, *paths):
        v = self.v
        for p in paths:
            if self.m._excluded(p):
                raise WriteError(v.file_hidden % p)

    def _track_source(self, d):
        """(path, text, (start, end)) of the track of dir d: the map's track (possibly README.md#section), else AGENTS.md."""
        path, anchor = os.path.join(d, "AGENTS.md"), ""
        for _, _, spec in self._rows():
            target, _, section = spec.partition("#")
            if os.path.realpath(os.path.dirname(target)) == os.path.realpath(d):
                path, anchor = target, section
                break
        text = read(path)
        lines = text.splitlines(keepends=True) if text is not None else []
        return path, text, track_bounds(lines, anchor)

    def _shared_partner(self, d):
        _, text, (s, e) = self._track_source(d)
        lines = (text or "").splitlines()[s:e]
        m = re.search(self.v.shared_number_pattern, lines[1]) if len(lines) > 1 else None
        return self._map_dir(m.group(1)) if m else None

    def _number_dirs(self, d):
        rows = self._rows()
        if not rows:
            return [d]
        dirs, seen = [d], {os.path.realpath(d)}
        p = self._shared_partner(d)
        if p and os.path.realpath(p) not in seen:
            dirs.append(p)
            seen.add(os.path.realpath(p))
        for _, _, spec in rows:
            other = os.path.dirname(spec.split("#")[0])
            if os.path.realpath(other) in seen or not os.path.isdir(other):
                continue
            q = self._shared_partner(other)
            if q and os.path.realpath(q) == os.path.realpath(d):
                dirs.append(other)
                seen.add(os.path.realpath(other))
        return dirs

    def next_d(self, d):
        top = 0
        for dd in map(self._records, self._number_dirs(d)):
            files = [os.path.join(dd, "DECISIONS.md"), os.path.join(dd, "log", "decisions_replaced.md"), os.path.join(dd, "LOG.md")]
            logd = os.path.join(dd, "log")
            if os.path.isdir(logd):
                files += [os.path.join(logd, f) for f in sorted(os.listdir(logd)) if f.endswith(".md")]
            for f in files:
                for m in re.finditer(r"(?m)(?:^|[\s" + re.escape(self.v.quote_open) + r"（(])D(\d+) \d{4}-\d{2}-\d{2}\b", read(f) or ""):
                    top = max(top, int(m.group(1)))
        return top + 1

    # --- running one write under the locks ------------------------------------------------------------
    def _records(self, d):
        """The dir of the records of the project at dir d (the config's records_dir, else d itself)."""
        if self.m.config.get("records_dir"):
            real = os.path.realpath(d)
            for p in self.m.projects.values():
                if os.path.realpath(p["root"]) == real:
                    return p["records"]
        return d

    def _locks(self, d, partners=False):
        """The dirs to lock besides d: the partners that share its numbers, and each one's records dir (made here)."""
        dirs = self._number_dirs(d) if partners else [d]
        also = dirs[1:]
        for x in dirs:
            rd = self._records(x)
            if rd != x:
                os.makedirs(rd, exist_ok=True)
                also.append(rd)
        return also

    def _require_project_writes(self):
        if not self.m.config.get("write_project_files", True):
            raise WriteError(tx("write_project_files is false: this operation requires editing project files"))

    def _store(self, name, kind, title, body):
        from .store import StoreError

        try:
            rid, path, _ = self.m.store.write(name, kind, title, body, today=self.today())
        except (StoreError, OSError) as e:
            raise WriteError(str(e)) from e
        return {"id": rid, "path": path, "written": body.splitlines(),
                "messages": [tx("stored %s in %s") % (rid, path)]}

    def expecting(self, project, spec):
        """Take "D12=<revision>, other-project:D3=<revision>" (revisions as `read` prints them) as the condition of the
        next write."""
        v = self.v
        self._require_project_writes()
        name, _ = self.project_dir(project)
        for x in split_ids(spec):
            did, _, revision = x.partition("=")
            other, _, did = did.rpartition(":")
            if not re.fullmatch(r"D\d+", did) or not revision:
                raise WriteError(v.revision_usage)
            try:
                rid = "%s:%s" % (self.m.resolve(other) if other else name, did)
            except Exception:
                raise WriteError(v.premise_unknown % x)
            if self.expect.setdefault(rid, revision) != revision:
                raise WriteError(v.revision_usage)
        if not self.expect:
            raise WriteError(v.revision_usage)

    def _compare_revisions(self, d):
        """Refuse the write when a decision of ``expect`` was edited, replaced or retracted since it was read. The files
        are parsed anew: a cache keyed by size and time can miss an edit of the same length."""
        from . import premises
        from .core import Memory
        path = os.path.join(self._records(d), "DECISIONS.md")
        self._checked = (path, read(path))
        with tempfile.TemporaryDirectory(prefix="labmemo-") as fresh:
            m = Memory(self.m.config, self.m.config_path, state_dir=self.m.state_dir, cache_dir=fresh)
            m._only_projects = {rid.split(":", 1)[0] for rid in self.expect}
            m.refresh()
            changes, stale = premises.Changes(m), []
            for rid, revision in self.expect.items():
                if rid not in m.records:
                    raise WriteError(self.v.premise_unknown % rid)
                now = m.read([rid], full=True)["records"][0]
                state = changes.get(rid)
                if state or now["revision"] != revision:
                    note = premises.note(self.v, rid, state, "") if state else rid
                    stale.append("%s  %s\n%s" % (note, now["revision"], now["text"]))
        if stale:
            raise WriteError(self.v.revision_stale % "\n".join(stale))

    def _run(self, d, fn, dry_run=False, partners=False, also=()):
        if self.expect:
            write_it = fn

            def fn():
                self._compare_revisions(d)
                return write_it()
        if dry_run and not self.m.config.get("write_project_files", True):
            return fn()  # Preview without creating a project lock file.
        self._require_project_writes()
        v = self.v
        with locked(d, also=self._locks(d, partners) + [x for x in also if x != d], v=v):
            try:
                res = fn()
            except Changed:
                try:
                    res = fn()
                except Changed as e:
                    raise WriteError(v.write_changed % e)
            res.setdefault("messages", [])
            res.setdefault("warnings", [])
            if not dry_run:
                for attempt in range(2):
                    try:
                        res["messages"] += self._prune_track(d)
                        break
                    except Changed as e:
                        if attempt:                  # the record itself is written: report, do not fail
                            res["warnings"].append(v.prune_changed % e)
                res["warnings"] += self._warn_long_future(d)
        for k in ("written", "shown", "related"):
            res.setdefault(k, [])
        return res

    def _decisions_file(self, d):
        v = self.v
        path = os.path.join(self._records(d), "DECISIONS.md")
        text = read(path)
        if text is None:
            raise WriteError(v.decisions_missing % path)
        if self._checked and self._checked[0] == path and self._checked[1] != text:
            raise Changed(path)                             # edited after its revisions were compared: compare again
        return path, text

    # --- several people (users.py) ------------------------------------------------------------------
    def _who(self, d):
        """(the writer's name or "", the Users of USERS.md or None) for the project at dir d."""
        try:
            return users.writer(self.m, self._records(d))
        except (users.UsersError, OSError, UnicodeError) as e:
            raise WriteError(str(e)) from e

    def _above(self, d, lines, ids):
        """[(D<n>, owner)] of the decisions in ``lines`` that the writer may not change."""
        me, people = self._who(d)
        if not people:
            return []
        out, topic = [], ""
        for l in lines:
            if l.startswith("## "):
                topic = l[3:].strip()
            m = DLINE.match(l)
            if m and "D" + m.group(2) in ids:
                by = users.owner(l, self.v)
                if not people.may_change(me, by, topic):
                    out.append(("D" + m.group(2), by or people.unrecorded or min(people.ranks, key=people.ranks.get)))
        return out

    def _object(self, project, d, above, text):
        """Record what the writer wanted as an objection to each decision of a person who stands above them."""
        v = self.v
        self.expect = {}                                    # compared when the refused write was tried
        text = re.sub(r"\s+·\s+", ", ", re.sub(r"[〕\]]", ")", re.sub(r"[〔\[]", "(", one_line(text))))
        res = {"path": "", "written": [], "shown": [], "related": [], "warnings": [], "held": [x for x, _ in above],
               "messages": [v.outranked % (v.list_separator.join(dict.fromkeys(o for _, o in above)), self._who(d)[0])]}
        for did, _ in above:
            try:
                one = self.challenge(project, did, text)
            except WriteError as e:                         # an objection is open already: the text goes to the writer
                res["warnings"].append(str(e))
                continue
            res["path"], res["written"] = one["path"], res["written"] + one["written"]
            res["messages"] += one["written"]
        return res

    # --- the operations -----------------------------------------------------------------------------
    def decide(self, project, text, words="", topic=None, replaces=None, corrects=None, session=None, title=None,
               beside=None, *, by="user", keywords=None, rests_on=None,
               evidence=None, reopen_when=None):
        from . import premises
        from .index import keyword_words

        v = self.v
        if replaces and corrects:
            raise WriteError(v.decide_one_action)
        if by not in ("agent", "user"):
            raise WriteError(v.decide_by_usage)
        text, words, topic, title = one_line(text), one_line(words), one_line(topic) or None, one_line(title)
        if not text or (by == "user" and not words):
            raise WriteError(v.decide_usage)
        attribution = v.agent_choice_marker if by == "agent" else v.quoted(words)
        name, d = self.project_dir(project)
        if topic or replaces or corrects:
            self._require_project_writes()
        kws = keyword_words(one_line(keywords))
        table = self._keywords_table(name) if kws else None
        if keywords is not None and not kws:
            raise WriteError(v.decide_usage)
        if kws and not table:
            raise WriteError(v.keywords_no_table)
        action = "correct" if corrects else "replace" if replaces else None
        repl = split_ids(corrects or replaces) if action else []
        grounds = ""
        if rests_on is not None:
            self._require_project_writes()
            grounds = premises.mark(self._premises(name, rests_on, skip=["%s:%s" % (name, r) for r in repl]), name, v)
        info = [self._detail(x) for x in (evidence, reopen_when)]
        if any(info):
            self._require_project_writes()
        me = self._who(d)[0]
        grounds = premises.details(v, *info, user=me) + grounds

        def readable(text, line=True):                      # what is written must be read back in the same parts
            m = premises.Marks(text, v, line=line)
            if m.tail != " · " + attribution or not (m.details + m.premises).strip().endswith(grounds.strip()):
                raise WriteError(v.decide_separator % (" · " + v.quote_open))
            return text
        if title:                                           # the pending mark stays first, so the line stays pending
            hold = re.match(re.escape(v.hold_marker) + r"\s*", text)
            hold = hold.group(0) if hold else ""
            text = hold + v.decision_title % title + text[len(hold):]
        out = {}

        def fn():
            if rests_on is not None:                        # again under the locks: a premise may have changed meanwhile
                self._premises(name, rests_on, skip=["%s:%s" % (name, r) for r in repl])
            path, seen = self._decisions_file(d)
            self._check(path, os.path.join(self._records(d), "log", "decisions_replaced.md"))
            lines = seen.split("\n")
            n = self.next_d(d)
            moved = []
            if action is not None:
                above = self._above(d, lines, repl)
                if above:
                    raise Outranked(above)
                lines, moved = take_decisions(lines, repl, v)
            date = self.today()
            what = text
            if repl and not all(re.search(r"%s(?!\d)" % r, what) for r in repl):
                what = v.change_line.format(ids=v.id_separator.join(repl), action=getattr(v, action + "_reference"), text=what)
            what += grounds
            dash, newest_first = style(lines, DLINE)
            secs = decision_sections(lines)
            names = [heading for heading, _ in secs]
            if topic:
                tgt = [bounds for heading, bounds in secs if heading == topic]
                if not tgt:
                    raise WriteError(v.topic_missing % (topic, v.list_separator.join(names)))
            else:
                tgt = [bounds for heading, bounds in secs if heading.startswith(v.decision_heading)]
                if not tgt:
                    if any(x != v.rejected_heading for x in names):
                        raise WriteError(v.topic_required % v.list_separator.join(x for x in names if x != v.rejected_heading))
                    raise WriteError(v.decision_heading_missing % (v.decision_heading, path))
            h, s, e = tgt[0]
            if sum(1 for l in lines[s:e] if DLINE.match(l)) >= 2:
                _, newest_first = style(lines[s:e], DLINE)
            body = "%s · %s" % (what, attribution)
            new = readable("%sD%d %s · %s" % (dash, n, date, body))
            shown = same_topic(lines, h, s, e, v=v)
            insert_in(lines, s, e, new, DLINE, newest_first)
            writes = []
            if moved:
                heading = v.archive_change.format(date=date, number=n, action=getattr(v, action + "_action"))
                writes.append(archive_write(self._records(d), moved, heading, v))
            replace_all(writes + [(path, seen, "\n".join(with_index(lines, v=v)))])
            msgs = [v.decision_written % (path, new)]
            if moved:
                msgs.append(v.decision_archived % (os.path.join(self._records(d), "log", "decisions_replaced.md"), "\n".join(moved)))
            out["wrote"] = body
            ledger.note_recorded(self.m, "%s:D%d" % (name, n))
            return {"path": path, "written": [new], "shown": shown, "messages": msgs, "moved": moved, "id": "%s:D%d" % (name, n)}

        if self.m.config.get("write_project_files", True):
            try:
                res = self._run(d, fn, partners=True, also=self._premise_dirs(name, rests_on))
            except Outranked as e:
                return self._object(project, d, e.args[0], v.outranked_replace % (text + (" (%s)" % words if words else "")))
        else:
            body = readable("%s%s · %s" % (text, grounds, attribution), line=False)
            res = self._store(name, "decision", title or text, body)
            ledger.note_recorded(self.m, res["id"])
            out["wrote"] = body
        if kws:
            added = self._write_keywords(table, res["id"], kws)
            if added:
                res["messages"].append(v.keywords_written % (table, "%s\t%s" % (res["id"], ", ".join(added))))
        if repl:
            self._dependents(name, repl, res, skip=(res["id"],))
        shown_ids = {"%s:D%s" % (name, m.group(2)) for l in res.get("shown", ()) if (m := DLINE.match(l.strip()))}
        skip_same = {res["id"], *("%s:%s" % (name, r) for r in repl), *shown_ids}
        same_briefs, same_lines = self._same_project_related(name, out.get("wrote", ""), skip_same)
        other_briefs, other_lines = self._related(name, d, out.get("wrote", ""))
        res["same_project_related"] = same_briefs
        res["related"] = other_briefs
        res["related_lines"] = same_lines + other_lines
        return res

    def _detail(self, value):
        """A value of the details mark: one line without the characters that end a part of it."""
        value = one_line(value)
        if re.search(r"[()（）;；]", value):
            raise WriteError(self.v.detail_invalid % value)
        return value

    def _premise_dirs(self, name, text):
        """The directories of the other projects a --rests-on list names, to lock with the project's own."""
        out = []
        for x in split_ids(text or ""):
            project = x.rpartition(":")[0]
            if project:
                try:
                    root = self.m.projects[self.m.resolve(project)]["root"]
                except Exception:                           # named wrongly: _premises says so
                    continue
                out += [root] + self._locks(root)
        return list(dict.fromkeys(out))

    def _premises(self, name, text, skip=()):
        """The ids of a --rests-on list, each an active decision."""
        from . import premises
        v, ids = self.v, []
        self.m.refresh()
        changes = premises.Changes(self.m)
        for x in split_ids(text):
            project, _, d = x.rpartition(":")
            if not re.fullmatch(r"D\d+", d):
                raise WriteError(v.premise_unknown % x)
            try:
                rid = "%s:%s" % (self.m.resolve(project) if project else name, d)
            except Exception:
                raise WriteError(v.premise_unknown % x)
            if not changes.known(rid):
                raise WriteError(v.premise_unknown % x)
            if changes.get(rid) or rid in skip:
                raise WriteError(v.premise_inactive % (premises.note(v, rid, changes.get(rid), name) if changes.get(rid) else x))
            if self.m.records[rid]["status"] != "active":              # pending
                raise WriteError(v.premise_inactive % x)
            marks = premises.Marks(self.m.records[rid]["text"], v)
            if marks.open():
                raise WriteError(v.premise_challenged % (x, marks.open()))
            if marks.unclear(only_open=True):
                raise WriteError(v.marks_unclear % x)
            if rid not in ids:
                ids.append(rid)
        if not ids:
            raise WriteError(v.premises_usage)
        return ids

    def _dependents(self, name, ids, res, skip=()):
        """Add to a write's messages the active decisions on the ones it changed. The write is done: a failure here is
        a warning."""
        from . import premises
        v = self.v
        try:
            self.m.refresh()
            if name not in self.m.projects:                 # a directory the configuration does not list
                return
            by_dir = {os.path.realpath(p["root"]): n for n, p in self.m.projects.items()}
            partners = {}
            for d in self._number_dirs(self.m.projects[name]["root"])[1:]:
                if os.path.realpath(d) in by_dir:
                    partners[by_dir[os.path.realpath(d)]] = [name]
            found = premises.dependents(self.m, {"%s:%s" % (name, i): "" for i in ids}, partners, skip)
            if found:
                res["messages"].append("\n".join([v.premise_after % len(found)] + premises.rows(self.m, found, premises.SHOWN)))
                if len(found) > premises.SHOWN:
                    res["messages"].append(v.premise_more % (len(found) - premises.SHOWN, name, " ".join(ids)))
            res["dependents"] = [{"id": r["id"], "on": x, "how": how} for r, x, how in found]
        except Exception as e:
            res["warnings"].append(v.premise_failed % (e, name, " ".join(ids)))

    def premises(self, project, did, text):
        """Set the premises of an active decision: its mark alone changes, never the decision or the user's words."""
        from . import premises
        v = self.v
        self._require_project_writes()
        name, d = self.project_dir(project)
        did = did.strip()
        if not re.fullmatch(r"D\d+", did) or not (text or "").strip():
            raise WriteError(v.premises_usage)
        rid = "%s:%s" % (name, did)
        none = text.strip() == "none"
        if not none:
            self._premises(name, text, skip=[rid])
        return self._remark(d, did, lambda line: premises.remark(line, [] if none else self._premises(name, text, skip=[rid]), name, v),
                            v.premises_written, also=() if none else self._premise_dirs(name, text), settle=True)

    def _remark(self, d, did, change, message, also=(), settle=False):
        """Rewrite the marks of one active decision line with ``change`` (it raises WriteError to refuse). With
        ``settle``, only for a writer who may change the decision."""
        v = self.v

        def fn():
            path, seen = self._decisions_file(d)
            self._check(path)
            lines = seen.split("\n")
            hits = [i for i, l in enumerate(lines) if DLINE.match(l) and "D" + DLINE.match(l).group(2) == did]
            if len(hits) != 1:
                raise WriteError(v.decision_id_not_unique % did)
            for _, by in self._above(d, lines, [did]) if settle else ():
                raise WriteError(v.outranked_settle % (did, by, self._who(d)[0]))
            new = change(lines[hits[0]])
            if new is None:                                 # it would be read back as something else
                raise WriteError(v.marks_unclear % did)
            lines[hits[0]] = new
            replace_all([(path, seen, "\n".join(lines))])
            return {"path": path, "written": [lines[hits[0]]], "messages": [message % (path, lines[hits[0]])]}

        return self._run(d, fn, also=also)

    def challenge(self, project, did, reason, evidence=None):
        """Object to an active decision, on the user's or the agent's own account: until the user decides, it is shown
        as challenged everywhere and cannot be a premise."""
        from . import premises
        v = self.v
        self._require_project_writes()
        name, d = self.project_dir(project)
        reason, evidence = one_line(reason), one_line(evidence)
        w = premises.wording(v)
        text = reason + (w.challenge_evidence % evidence if evidence else "")
        me = self._who(d)[0]
        stamp = self.today() + (" " + me if me else "")
        if not re.fullmatch(r"D\d+", did.strip()) or not reason or re.search(r"[\[\]〔〕]", text):
            raise WriteError(v.challenge_usage)

        def change(line):
            m = premises.Marks(line, v, line=True)
            if not active(line, v):
                raise WriteError(v.challenge_inactive % did.strip())
            if m.open():
                raise WriteError(v.challenge_open % (did.strip(), m.open()))
            if m.unclear():
                raise WriteError(v.marks_unclear % did.strip())
            m.challenges.append(w.challenge_mark % (stamp, text))
            if not m.written() or premises.Marks(m.text(), v, line=True).open() != "%s: %s" % (stamp, text):
                raise WriteError(v.challenge_usage)         # a reason that would not be read back as it was written
            return m.text()
        res = self._remark(d, did.strip(), change, v.challenge_written)
        self._dependents(name, [did.strip()], res)
        return res

    def resolve(self, project, did, words):
        """The user's decision to keep a challenged decision, in the user's words. (Another decision instead: decide
        --replaces.)"""
        from . import premises
        v = self.v
        self._require_project_writes()
        name, d = self.project_dir(project)
        words = one_line(words)
        if not re.fullmatch(r"D\d+", did.strip()) or not words or re.search(r"[\[\]〔〕]", words):
            raise WriteError(v.resolve_usage)
        me = self._who(d)[0]
        stamp = self.today() + (" " + me if me else "")

        def change(line):
            m = premises.Marks(line, v, line=True)
            if m.unclear():
                raise WriteError(v.marks_unclear % did.strip())
            if not m.open():
                raise WriteError(v.challenge_none % did.strip())
            k = next(i for i in range(len(m.challenges) - 1, -1, -1) if not premises.CHALLENGE.search(m.challenges[i])["kept"])
            m.challenges[k] = m.challenges[k][:-1] + premises.wording(v).challenge_kept % (stamp, v.quoted(words)) + m.challenges[k][-1]
            if not m.written() or premises.Marks(m.text(), v, line=True).open():
                raise WriteError(v.resolve_usage)
            return m.text()
        return self._remark(d, did.strip(), change, v.resolve_written, settle=True)

    def add_keywords(self, rid, text):
        from .index import keyword_id, keyword_words

        v = self.v
        rid, words = keyword_id(rid.strip()), keyword_words(one_line(text))
        if not rid or not words:
            raise WriteError(v.keywords_usage)
        self.m.refresh()
        if rid.startswith("project:"):                       # a project's own keywords
            project = rid[len("project:"):]
            if project not in self.m.projects:
                raise WriteError(v.keywords_unknown % rid)
        else:
            record = self.m.records.get(rid)
            if record is None:
                raise WriteError(v.keywords_unknown % rid)
            project = record["project"]
        table = self._keywords_table(project, rid)
        if not table:
            raise WriteError(v.keywords_no_table)
        added = self._write_keywords(table, rid, words)
        msg = v.keywords_added % (rid, ", ".join(added)) if added else v.keywords_unchanged % rid
        return {"messages": [msg]}

    def _keywords_table(self, name, rid=None):
        """Use the table with the record's row, the first with rows for the project, or the first configured table."""
        from .index import keyword_rows

        paths = self.m.keyword_paths(writable_only=True)
        project_table = None
        for p in paths:
            for _, row_id, _ in keyword_rows(sources.read_lines(p) or []):
                if rid == row_id:
                    return p
                if name and project_table is None and row_id.startswith(name + ":"):
                    if rid is None:
                        return p
                    project_table = p
        return project_table or (paths[0] if paths else None)

    def _write_keywords(self, table, rid, words):
        """Add new words to the existing row, or append a row for this record."""
        from .index import keyword_rows

        try:
            with locked(os.path.dirname(os.path.realpath(table)), v=self.v):
                text = read(table) or ""
                lines = text.splitlines(keepends=True)
                target, seen = None, set()
                for path in self.m.keyword_paths():
                    rows = lines if path == table else sources.read_lines(path) or []
                    for i, row_id, current in keyword_rows(rows):
                        if row_id == rid:
                            seen.update(normalize(w) for w in current)
                            if path == table and target is None:
                                target = i
                added = []
                for word in words:
                    normalized = normalize(word)
                    if normalized not in seen:
                        added.append(word)
                        seen.add(normalized)
                if not added:
                    return added
                if target is None:
                    sep = "\n" if text and not text.endswith("\n") else ""
                    text += "%s%s\t%s\n" % (sep, rid, ", ".join(added))
                else:
                    old = lines[target].rstrip("\r\n")
                    sep = ", " if old.partition("\t")[2].strip() else ""
                    lines[target] = old + sep + ", ".join(added) + lines[target][len(old):]
                    text = "".join(lines)
                write(table, text)
                return added
        except (OSError, UnicodeError) as e:
            raise WriteError(self.v.keywords_write_failed % (table, e)) from e

    def retract(self, project, ids, reason, session=None):
        v = self.v
        if not (reason or "").strip() or "\n" in reason:
            raise WriteError(v.retract_usage)
        name, d = self.project_dir(project)
        ids = split_ids(ids)

        def fn():
            path, seen = self._decisions_file(d)
            self._check(path, os.path.join(self._records(d), "log", "decisions_replaced.md"))
            lines = seen.split("\n")
            above = self._above(d, lines, ids)
            if above:
                raise Outranked(above)
            lines, moved = take_decisions(lines, ids, v)
            history = archive_write(self._records(d), moved, v.archive_retract % (self.today(), reason), v)
            replace_all([history, (path, seen, "\n".join(with_index(lines, v=v)))])
            return {"path": history[0], "written": moved, "moved": moved,
                    "messages": [v.decision_retracted % (history[0], "\n".join(moved))]}

        try:
            res = self._run(d, fn)
        except Outranked as e:
            return self._object(project, d, e.args[0], v.outranked_retract % reason)
        self._dependents(name, ids, res)
        return res

    def reject(self, project, proposal, reason, session=None, *, reopen_when=None):
        from . import premises
        v = self.v
        proposal, reason, reopen = one_line(proposal), one_line(reason), one_line(reopen_when)
        if reopen_when is not None and not reopen:
            raise WriteError(v.reject_usage)
        if not proposal or not reason:
            raise WriteError(v.reject_usage)
        name, d = self.project_dir(project)
        reason += premises.details(v, user=self._who(d)[0])
        if reopen:
            reason += " · " + v.reopen_when % reopen

        def fn():
            path, seen = self._decisions_file(d)
            self._check(path)
            lines = seen.split("\n")
            dash, _ = style(lines, XLINE)
            if not any(XLINE.match(l) for l in lines):
                dash, _ = style(lines, DLINE)
            new = "%s× %s · %s · %s" % (dash, self.today(), proposal, reason)
            secs = [(s, e) for h, s, e in sections(lines) if h >= 0 and lines[h][3:].strip().startswith(v.rejected_heading)]
            if secs:
                s, e = secs[0]
                insert_in(lines, s, e, new, XLINE, False)
            else:
                while lines and not lines[-1].strip():
                    lines.pop()
                lines += ["", "## " + v.rejected_heading, new, ""]
            replace_all([(path, seen, "\n".join(with_index(lines, v=v)))])
            return {"path": path, "written": [new], "messages": [v.rejection_written % (path, new)]}

        res = self._run(d, fn)
        res["related"], res["related_lines"] = self._related(name, d, "%s · %s" % (proposal, reason))
        return res

    def log(self, project, title, lines, session=None, *, incident=False):
        v = self.v
        lines = [lines] if isinstance(lines, str) else list(lines or [])
        if not all(str(x).strip() for x in lines):
            lines = []
        title, lines = one_line(title), body_lines(lines)
        if not title or not lines:
            raise WriteError(v.log_usage)
        body = [x if x.startswith("- ") else "- " + x for x in lines]
        return self._entry(project, title, body, _session_line(session, v), incident=incident)

    def _entry(self, project, title, body, sline, *, incident=False):
        """Put ``## <today> title``, the body lines and the session line at the top of the project's LOG.md."""
        v = self.v
        name, d = self.project_dir(project)
        me = self._who(d)[0]
        sline = "\n".join(x for x in (v.user_line % me if me else "", sline) if x)
        if incident and not self.m.config.get("write_project_files", True):
            return self._store(name, "incident", title, "\n".join(body + ([sline] if sline else [])))
        size = sum(len(x) for x in body)

        def fn():
            path = os.path.join(self._records(d), "LOG.md")
            seen = read(path)
            if seen is None:
                raise WriteError(v.log_missing % path)
            self._check(path)
            block = ["## %s %s" % (self.today(), title.strip())] + body + ([sline] if sline else []) + [""]
            ls = seen.split("\n")
            k = next((i for i, l in enumerate(ls) if l.startswith("## ")), None)
            if k is None:
                while ls and not ls[-1].strip():
                    ls.pop()
                ls += [""] + block
            else:
                ls[k:k] = block
            replace_all([(path, seen, "\n".join(ls).rstrip("\n") + "\n")])
            warn = []
            if len(body) > 5 or size > 600:
                warn.append(v.log_too_long % (len(body), size))
            return {"path": path, "written": block[:-1], "warnings": warn,
                    "messages": [v.log_written % (path, "\n".join(block).rstrip("\n"))]}

        return self._run(d, fn)

    def incident_minor(self, project, title):
        """A slip fixed at once with no effect outside the session: the LOG.md heading line alone."""
        v = self.v
        title = one_line(title or "")
        if not title:
            raise WriteError(v.incident_minor_usage)
        return self._entry(project, v.incident_minor_prefix + title, [], None, incident=True)

    def attempt(self, project, path, what, outcome, session=None, check=None):
        """A fix attempt on one file, as one LOG.md heading: ``## <today> attempt (<outcome>): <file>: <what>``. The file is
        kept absolute (relative to the working directory when given relative), so the hooks can match it. ``check`` is a
        command that must have succeeded in this session after the file's last change (verify.py); it is named in the
        heading, so a success that a command decided reads differently from one the agent reported."""
        v = self.v
        what, path = one_line(what or ""), (path or "").strip()
        if outcome not in ("failed", "partial", "worked") or not what or not path or "\n" in path:
            raise WriteError(v.attempt_usage)
        path = os.path.abspath(os.path.expanduser(path))
        if check is not None:
            check = one_line(check)
            if outcome != "worked" or not check:
                raise WriteError(v.attempt_usage)
            why = verify.confirm(self.m, path, check)
            if why:
                raise WriteError(why)
            what += v.attempt_checked % check
        return self._entry(project, v.attempt_title % (v.attempt_outcomes[outcome], path, what), [],
                           _session_line(session, v))

    def incident(self, project, title, lines, affects, affects_none_reason=None, session=None, rule=None, on=None,
                 errors=()):
        """An incident in LOG.md: the lines, the rule an agent must follow at the files or directories ``on`` (absolute,
        or relative to the working directory; ["none"] when no path is concerned), the parts of an error output that
        call the rule up after a failed tool call, and where else it may matter."""
        v = self.v
        lines = [lines] if isinstance(lines, str) else list(lines or [])
        rule_lines = self._rule_lines(rule, on, errors, v.incident_usage)
        affects = (affects or "").strip()
        if affects == "none":
            if not (affects_none_reason or "").strip():
                raise WriteError(v.incident_usage)
            line = v.affects_none % affects_none_reason
        elif affects and v.affects_separator in affects.strip(v.affects_separator):
            line = v.affects_line % affects
        else:
            raise WriteError(v.incident_usage)
        if not (title or "").strip() or not lines or not all(str(x).strip() for x in lines):
            raise WriteError(v.incident_usage)
        title = one_line(title)
        if not re.match(r"incident\b", title, re.I):
            title = v.incident_prefix + title
        return self.log(project, title, v.incident_lines(lines) + rule_lines + [line], session=session, incident=True)

    def _rule_lines(self, rule, on, errors, usage):
        """The Rule, On and Error lines of an incident: one rule, its files or directories (absolute; ["none"] for
        none) and error excerpts of SIGNATURE_MIN characters or more."""
        v = self.v
        rule = one_line(rule or "")
        on = [on] if isinstance(on, str) else [x.strip() for x in on or [] if x and x.strip()]
        if not rule or not on or ("none" in on and len(on) > 1) or any("\n" in x for x in on):
            raise WriteError(usage)
        on = [] if on == ["none"] else list(dict.fromkeys(os.path.abspath(os.path.expanduser(x)) for x in on))
        errors = [one_line(e) for e in ([errors] if isinstance(errors, str) else errors or [])]
        if any(len(sources.signature(e)) < sources.SIGNATURE_MIN for e in errors):
            raise WriteError(usage)
        return ([v.incident_rule_line % rule, v.incident_on_line % (v.incident_on_sep.join(on) or v.incident_on_none)]
                + [v.incident_error_line % e for e in dict.fromkeys(errors)])

    def incident_rule(self, project, rid, rule, on, errors=()):
        """Give an incident already in LOG.md or log/YYYY-MM.md its rule, targets and error excerpts: its Rule, On and
        Error lines are replaced by the new ones, placed before its Affects line (or at the end of its body)."""
        v = self.v
        new = ["- " + x for x in self._rule_lines(rule, on, errors, v.rule_usage)]
        name, d = self.project_dir(project)
        old = re.compile(r"^\s*- (?:Rule|On|Error|指示|対象|エラー文)\s*[:：]")
        stop = re.compile(r"^\s*- (?:%s|%s|session)\b" % (re.escape(v.affects_label), "Affects|影響先"))

        def fn():
            rd = self._records(d)
            for path in [os.path.join(rd, "LOG.md")] + sorted(glob.glob(os.path.join(rd, "log", "[0-9]" * 4 + "-[0-9][0-9].md"))):
                r = next((x for x in sources.log(name, path) if x["id"] == rid and x["kind"] == "incident"), None)
                if r is None:
                    continue
                seen = read(path)
                ls = seen.split("\n")
                start, end = r["source"]["line"], r["source"]["end_line"]          # 1-based, the heading and the last line
                body = [x for x in ls[start:end] if not old.match(x)]
                at = next((i for i, x in enumerate(body) if stop.match(x)), len(body))
                ls[start:end] = body[:at] + new + body[at:]
                replace_all([(path, seen, "\n".join(ls))])
                return {"path": path, "written": new, "messages": [v.rule_written % (rid, path, "\n".join(new))]}
            raise WriteError(v.rule_not_found % (rid, name))

        return self._run(d, fn)

    def done(self, project, number, session=None):
        v = self.v
        number = str(number).strip()
        if not re.fullmatch(r"[1-9]\d*", number):
            raise WriteError(v.done_usage)
        name, d = self.project_dir(project)

        def fn():
            path, seen, bounds = self._track_source(d)
            if seen is None:
                raise WriteError(v.track_missing % path)
            lp = os.path.join(self._records(d), "LOG.md")
            self._check(path, lp)
            lines = seen.splitlines(keepends=True)
            section = track_section(lines, v.track_todo, bounds)
            if section is None:
                raise WriteError(v.todo_section_not_unique % (v.track_todo, path))
            s, e = section
            hits = [i for i in range(s, e) if re.match(r"^%s\.\s" % number, lines[i])]
            if len(hits) != 1:
                raise WriteError(v.todo_not_unique % (v.track_todo, number, path))
            start = hits[0]
            end = start + 1
            while end < e and (lines[end].startswith((" ", "\t")) or not lines[end].strip()):
                end += 1
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            moved = lines[start:end]
            del lines[start:end]
            lseen = read(lp)
            replace_all([(lp, lseen, log_moved(d, lseen, v.done_title % (v.track_todo, number), moved, self.today())),
                         (path, seen, "".join(lines))])
            return {"path": lp, "written": [l.rstrip("\n") for l in moved],
                    "messages": [v.done_written % (lp, "".join(moved).rstrip("\n"))]}

        return self._run(d, fn)

    def index(self, project, dry_run=False, move_replaced=False):
        v = self.v
        name, d = self.project_dir(project)
        if move_replaced:
            return self._move_replaced(d, dry_run)

        def fn():
            path, seen = self._decisions_file(d)
            self._check(path)
            lines = seen.split("\n")
            if not any(l.startswith("## ") and not l[3:].strip().startswith((v.decision_heading, v.rejected_heading)) for l in lines):
                raise WriteError(v.index_requires_topics % path)
            new = with_index(lines, force=True, v=v)
            n = (sum(1 for h, s, e in sections(new) if h >= 0), sum(1 for l in new if active(l, v)), sum(1 for l in new if XLINE.match(l)))
            if dry_run:
                return {"path": path, "written": [],
                        "messages": [v.index_dry_run % ((path,) + n)]}
            replace_all([(path, seen, "\n".join(new))])
            return {"path": path, "written": [], "messages": [v.index_written % ((path,) + n)]}

        return self._run(d, fn, dry_run=dry_run)

    def _move_replaced(self, d, dry_run):
        """Move the decision lines that a later line of DECISIONS.md replaces or corrects in its text (without
        --replaces) verbatim to log/decisions_replaced.md, under the replacing decision's date and number."""
        v = self.v

        def fn():
            path, seen = self._decisions_file(d)
            rp = os.path.join(self._records(d), "log", "decisions_replaced.md")
            self._check(path, rp)
            lines = seen.split("\n")
            found = replaced_in_place(lines, v)
            if not found:
                return {"path": path, "written": [], "messages": [v.replaced_none % path]}
            groups, moved_all = {}, []
            for old, new, date, action in found:
                groups.setdefault((date, int(new), action), []).append(old)
            if dry_run:
                rows = [l for l in lines if DLINE.match(l) and "D%s" % DLINE.match(l).group(2) in {x[0] for x in found}]
                return {"path": path, "written": [], "messages": [v.replaced_preview % (len(rows), path, "\n".join(rows))]}
            text, original = None, None
            for (date, new, action), olds in sorted(groups.items()):
                lines, moved = take_decisions(lines, olds, v)
                heading = v.archive_change.format(date=date, number=new, action=getattr(v, action + "_action"))
                rp, read_text, text = archive_write(self._records(d), moved, heading, v, base=text)
                original = read_text if original is None else original
                moved_all += moved
            replace_all([(rp, original, text), (path, seen, "\n".join(with_index(lines, v=v)))])
            return {"path": rp, "written": moved_all, "moved": moved_all,
                    "messages": [v.replaced_moved % (len(moved_all), path, rp, "\n".join(moved_all))]}

        return self._run(d, fn, dry_run=dry_run)

    def rotate(self, paths, month=None, min_age=600, now=None):
        """bin/logrotate.py: move the sections of months before ``month`` from each LOG.md to log/YYYY-MM.md."""
        v = self.v
        self._prep()
        month = month or self.today()[:7]
        msgs = []
        for p in ([paths] if isinstance(paths, str) else paths):
            if not os.path.isfile(p):
                continue
            logdir = os.path.join(os.path.dirname(p), "log")
            if self.m._excluded(p) or self.m._excluded(logdir):
                msgs.append(v.rotate_hidden % p)
                continue
            try:
                msgs += rotate_one(p, month, min_age, now, v)
            except (OSError, UnicodeDecodeError) as e:
                msgs.append(v.rotate_error % (p, e))
        return {"path": "", "written": [], "shown": [], "related": [], "warnings": [], "messages": msgs}

    # --- the track's 8 KB rule ----------------------------------------------------------------------
    def archive(self, project):
        """Kept for scripts that call it: items are no longer cut, so there is nothing to do."""
        self._require_project_writes()
        name, d = self.project_dir(project)
        return {"messages": [self.v.archive_none % name]}

    def _prune_track(self, d, dry=False):
        """Move whole dated state lines to LOG.md, oldest first. No item is cut: a track that stays over the limit is
        reported with its largest sections."""
        v = self.v
        path, text, bounds = self._track_source(d)
        if text is None:
            return []
        document = text.splitlines(keepends=True)
        lines = document[slice(*bounds)]
        size = len("".join(lines).encode("utf-8"))
        if size <= TRACK_BYTES or self.m._excluded(path):
            return []
        section = track_section(lines, v.track_state)
        future_section = track_section(lines, v.track_todo)
        lp = os.path.join(self._records(d), "LOG.md")
        ap = os.path.join(self._records(d), "ARCHIVE.md")
        bodies = archive_bodies((read(ap) if not self.m._excluded(ap) else None) or "")   # originals cut by 0.3 and earlier
        if not section or not future_section or self.m._excluded(lp):
            section = (0, 0)
        future = with_originals("".join(lines[slice(*future_section)]), bodies, v) if future_section else ""
        dated = sorted(((status_date(lines[i]), i) for i in range(*section) if status_date(lines[i]) is not None),
                       key=lambda x: (x[0], -x[1]), reverse=True)
        newest = {i for _, i in dated[:TRACK_KEEP]}
        candidates = []
        for day, i in dated:
            if i in newest or status_referenced(with_originals(lines[i], bodies, v), future, v):
                continue
            if i + 1 < section[1] and lines[i + 1].strip() and lines[i + 1].startswith((" ", "\t")):
                continue
            candidates.append((day, i))
        removed = []
        for _, i in sorted(candidates):
            if size <= TRACK_BYTES:
                break
            removed.append(i)
            size -= len(lines[i].encode("utf-8"))
        report, writes = [], []
        skipped = set(removed)
        remaining = [line for i, line in enumerate(lines) if i not in skipped]
        if removed:
            moved = [lines[i] for i in removed]
            if dry:
                report.append(v.prune_pending.format(path=path, count=len(moved)))
            else:
                seen = read(lp)
                writes.append((lp, seen, log_moved(d, seen, v.prune_title, moved, self.today())))
                report.append(v.prune_written.format(path=lp, count=len(moved), text="".join(moved).rstrip("\n")))
        if size > TRACK_BYTES:
            excess = v.track_bytes % (size - TRACK_BYTES)
            report.append(v.prune_large % (path, largest_sections(remaining, v)) + v.prune_excess % excess)
        if not dry and remaining != lines:
            document[slice(*bounds)] = remaining
            replace_all(writes + [(path, text, "".join(document))])
        return report

    def prune_tracks(self, dry=False):
        """Nightly track upkeep. The preview uses the same plan without locks or writes."""
        msgs = []
        if not self.m.projects:
            self.m.refresh()
        for name in sorted(self.m.projects):
            try:
                _, d = self.project_dir(name)
                if dry:
                    msgs += self._prune_track(d, dry=True)
                    continue
                with locked(d, also=self._locks(d), v=self.v):
                    msgs += [m.split("\n", 1)[0] for m in self._prune_track(d)]
            except (WriteError, Changed, OSError) as e:
                msgs.append(self.v.prune_failed % (name, e))
        return {"path": "", "written": [], "shown": [], "related": [], "warnings": [], "messages": msgs}

    def _warn_long_future(self, d):
        v = self.v
        path, text, bounds = self._track_source(d)
        if text is None:
            return []
        lines = text.splitlines(keepends=True)
        if len("".join(lines[slice(*bounds)]).encode("utf-8")) <= TRACK_BYTES:
            return []
        section = track_section(lines, v.track_todo, bounds)
        if section is None:
            return []
        starts = [(i, m.group(1)) for i in range(*section) if (m := re.match(r"^([1-9]\d*)\.\s", lines[i]))]
        out = []
        for j, (start, number) in enumerate(starts):
            end = starts[j + 1][0] if j + 1 < len(starts) else section[1]
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            size = len("".join(lines[start:end]).encode("utf-8"))
            if size > 1500:
                out.append(v.todo_too_long % (number, size))
        return out

    # --- related decisions (same project across sections, and other projects) ------------------------------
    def _same_project_related(self, name, text, skip_ids):
        """Up to 3 active decisions in other sections of the same project on the same subject as the line just written."""
        if not self.related or not text:
            return [], []
        try:
            from . import refs
            self.m.refresh()
            lines, ids = refs.same_project_related(
                self.m, name, text, self.v.same_project_related_head, skip_ids=skip_ids, top=RELATED_TOP, limit=RELATED_MAX
            )
            briefs = [self.m.brief(r) for rid in ids if (r := self.m.records.get(rid)) is not None]
            return briefs, lines
        except Exception:
            return [], []

    def _related(self, name, d, text):
        """Up to 3 active decisions of other projects on the same subject as the line just written, within 450
        characters with the heading: ([briefs], [printed lines]). Nothing on no hit or on any error (the write is done)."""
        if not self.related or not text:
            return [], []
        try:
            from . import refs
            self.m.refresh()
            lines, ids = refs.related(self.m, d, text, self.v.related_head, RELATED_TOP, RELATED_MAX)
            briefs = []
            for rid in ids:
                r = self.m.records.get(rid)
                if r is None:
                    continue
                src = r["source"]
                zoned = any(os.path.realpath(src["path"]).startswith(z + "/") for z in self.m.hidden_roots)
                briefs.append(self.m.brief(r) if not zoned else
                              {"id": rid, "project": r["project"], "source": "%s:%d" % (src["path"], src["line"])})
            return briefs, lines
        except Exception:                           # the record is written; showing related lines is optional
            return [], []


# --- the command line -------------------------------------------------------------------------------------

def register(sub):
    """Add `labmemo record <action> …` (bin/record's arguments) and `labmemo rotate …` (bin/logrotate.py's)."""
    p = sub.add_parser("record", help=tx("update project records, or save decisions and incidents in the store "
                                         "when write_project_files is false"))
    p.add_argument("action", choices=ACTIONS)
    p.add_argument("args", nargs=argparse.REMAINDER)
    p = sub.add_parser("rotate", help=tx("move earlier months of LOG.md to log/YYYY-MM.md"))
    p.add_argument("--month")
    p.add_argument("--min-age", type=int, default=600)
    p.add_argument("paths", nargs="*")


def _parse_decide(rest, v, extra):
    """(the decision and the user's words), topic, replaces, corrects; the other options go into `extra`."""
    topic, repl, pos, action = None, None, [], None
    i = 0
    while i < len(rest):
        if rest[i] == "--topic" and i + 1 < len(rest):
            topic, i = rest[i + 1], i + 2
        elif rest[i] in ("--title", "--beside", "--keywords", "--rests-on", "--evidence", "--reopen-when"):
            if i + 1 >= len(rest):
                raise WriteError(v.decide_usage)
            extra[rest[i][2:].replace("-", "_")] = rest[i + 1]
            i += 2
        elif rest[i] == "--by" or rest[i].startswith("--by="):
            _, equals, by = rest[i].partition("=")
            i += 1
            if not equals and i < len(rest):
                by = rest[i]
                i += 1
            if by not in ("agent", "user"):
                raise WriteError(v.decide_by_usage)
            extra["by"] = by
        elif rest[i] in ("--replaces", "--corrects") and i + 1 < len(rest):
            if action is not None:
                raise WriteError(v.decide_one_action)
            action, repl, i = rest[i], rest[i + 1], i + 2
        else:
            pos.append(rest[i])
            i += 1
    if len(pos) == 1 and extra.get("by") == "agent":
        pos.append("")
    if len(pos) != 2 or not pos[0].strip() or (extra.get("by") != "agent" and not pos[1].strip()):
        raise WriteError(v.decide_usage)
    return pos, topic, (repl if action == "--replaces" else None), (repl if action == "--corrects" else None)


def _say(lines, stream=None):
    stream = stream or sys.stdout
    try:
        if lines:
            print("\n".join(lines), file=stream)
            stream.flush()
    except (AttributeError, OSError, ValueError):
        pass


def run(memory, a):
    """Run `labmemo record …` or `labmemo rotate …` and print what bin/record or logrotate.py print. Exit code."""
    v = memory.words
    w = Writer(memory)
    if a.cmd == "rotate":
        _say(w.rotate(a.paths, a.month, a.min_age)["messages"])
        return 0
    args = list(a.args or [])
    try:
        if a.action == "keywords" and args in (["--help"], ["-h"]):
            _say([v.keywords_usage])
            return 0
        if not args:
            raise WriteError(v.keywords_usage if a.action == "keywords" else v.record_usage % a.action)
        try:
            found = verify.credential("\n".join(args), memory.config)
        except ValueError as e:                        # a configured pattern that is no regular expression
            raise WriteError(str(e)) from e
        if found:
            raise WriteError(v.credential_refused % found)
        other = spaces.foreign(memory, "\n".join(args[1:]))
        if other:
            raise WriteError(v.space_refused % other)
        if "--if-revision" in args:
            i = args.index("--if-revision")
            if a.action not in REVISION_ACTIONS or len(args) < 3 or i + 1 >= len(args) or "--if-revision" in args[i + 1:]:
                raise WriteError(v.revision_usage)
            spec = args[i + 1]
            del args[i:i + 2]
            w.expecting(args[0], spec)
        act, pj, rest = a.action, args[0], args[1:]
        if act == "decide":
            extra = {}
            (what, words), topic, repl, corr = _parse_decide(rest, v, extra)
            res = w.decide(pj, what, words, topic=topic, replaces=repl, corrects=corr, **extra)
        elif act == "keywords":
            if len(args) != 2:
                raise WriteError(v.keywords_usage)
            res = w.add_keywords(pj, rest[0])
        elif act == "retract":
            if len(args) != 3 or not args[2].strip() or "\n" in args[2]:
                raise WriteError(v.retract_usage)
            res = w.retract(pj, args[1], args[2])
        elif act == "done":
            if len(args) != 2:
                raise WriteError(v.done_usage)
            res = w.done(pj, args[1])
        elif act == "reject":
            reopen = None
            if "--reopen-when" in args:
                i = args.index("--reopen-when")
                if i + 1 >= len(args):
                    raise WriteError(v.reject_usage)
                reopen = args[i + 1]
                del args[i:i + 2]
            if len(args) != 3:
                raise WriteError(v.reject_usage)
            res = w.reject(args[0], args[1], args[2], reopen_when=reopen)
        elif act == "challenge":
            proof = None
            if "--evidence" in args:
                i = args.index("--evidence")
                if i + 1 >= len(args):
                    raise WriteError(v.challenge_usage)
                proof = args[i + 1]
                del args[i:i + 2]
            if len(args) != 3:
                raise WriteError(v.challenge_usage)
            res = w.challenge(args[0], args[1], args[2], proof)
        elif act == "resolve":
            if len(args) != 3:
                raise WriteError(v.resolve_usage)
            res = w.resolve(pj, args[1], args[2])
        elif act == "premises":
            if len(args) != 3:
                raise WriteError(v.premises_usage)
            res = w.premises(pj, args[1], args[2])
        elif act == "log":
            if len(args) < 3:
                raise WriteError(v.log_usage)
            res = w.log(pj, args[1], args[2:])
        elif act == "archive":
            if len(args) != 1:
                raise WriteError(v.archive_usage)
            res = w.archive(pj)
        elif act == "attempt":
            check = None
            if "--check" in args:
                i = args.index("--check")
                if i + 1 >= len(args):
                    raise WriteError(v.attempt_usage)
                check = args[i + 1]
                del args[i:i + 2]
            if len(args) != 4:
                raise WriteError(v.attempt_usage)
            res = w.attempt(pj, args[1], args[2], args[3], check=check)
        elif act == "incident" and "--minor" in args:
            pos = [x for x in args if x != "--minor"]
            if len(pos) != 2 or any(x.startswith("--") for x in pos):
                raise WriteError(v.incident_minor_usage)
            res = w.incident_minor(pos[0], pos[1])
        elif act == "rule":
            pos, rule, on, errors, i = [], None, [], [], 0
            while i < len(args):
                if args[i] in ("--rule", "--on", "--error") and i + 1 < len(args) and args[i + 1].strip():
                    if args[i] == "--rule":
                        if rule is not None:
                            raise WriteError(v.rule_usage)
                        rule = args[i + 1]
                    else:
                        (on if args[i] == "--on" else errors).append(args[i + 1].strip())
                    i += 2
                elif args[i].startswith("--"):
                    raise WriteError(v.rule_usage)
                else:
                    pos.append(args[i])
                    i += 1
            if len(pos) != 2 or rule is None or not on:
                raise WriteError(v.rule_usage)
            res = w.incident_rule(pos[0], pos[1], rule, on, errors)
        elif act == "incident":
            pj, title, lines, affects, reason, rule, on, errors = parse_incident(args, v)
            res = w.incident(pj, title, lines, affects, reason, rule=rule, on=on, errors=errors)
        else:
            pos = [x for x in args if x not in ("--dry-run", "--move-replaced")]
            if len(pos) != 1 or any(x.startswith("--") for x in pos):
                raise WriteError(v.index_usage)
            res = w.index(pos[0], dry_run="--dry-run" in args, move_replaced="--move-replaced" in args)
    except WriteError as e:
        sys.stderr.write("record: %s\n" % e)
        return 2
    if act != "index" or "--dry-run" not in args:
        # The next hook reads this index without checking the files. Include newly written keywords too.
        from .index import RefIndex
        ix = RefIndex(memory)
        try:
            refreshed = ix.refresh()
        except Exception:  # the record itself is already on disk
            refreshed = None
        finally:
            ix.close()
        if refreshed is None:
            res.setdefault("warnings", []).append(v.record_index_failed)
    _say(res.get("shown", []))
    _say(res.get("messages", []))
    _say(res.get("warnings", []), sys.stderr)
    _say(res.get("related_lines", []))
    return 3 if res.get("held") else 0                      # nothing replaced or retracted: an objection instead
