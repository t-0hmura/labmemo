"""The labmemo store: one Markdown file per record, plus the owner's review ledger.

A record file ``<store>/<project or _shared>/<id with : as _>.md`` looks like::

    ---
    id: alpha:k-20261127-1a2b3c
    project: alpha
    scope: project
    kind: knowhow
    title: Write job logs into the dated directory
    date: 2026-11-27
    conditions: when a job script sets -o
    sources: ["alpha:D12"]
    key: 6f1c...                      (the client's idempotency key, optional)
    ---
    Free Markdown text.

Front matter values are one-line text with optional surrounding quotes. Only ``sources`` is JSON.
Records are written once: a correction is a new record whose ``supersedes`` names the old one.

Reviews (``reviews.md`` next to the records) are written only by the owner's command line
(``labmemo review``), never through the hook or the other commands an agent runs, so an agent cannot approve its own proposals.
"""

import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time
from .i18n import tx

try:
    import fcntl
except ImportError:                     # not POSIX: appends go without a lock
    fcntl = None

FIELDS = ("id", "project", "scope", "kind", "title", "date", "conditions", "sources", "supersedes", "key")
KINDS = ("decision", "rule", "knowhow", "incident", "note")
REVIEW_STATES = ("active", "trial", "retired", "rejected")
REVIEW_LINE = re.compile(r"^- (\S+) (\S+) (\S+) (\S+) (\d{4}-\d{2}-\d{2}) ·\s*(.*)$")
CONTROL = re.compile("[\x00-\x1f\x7f\x85  ]")
NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]*$")


class StoreError(Exception):
    pass


def read_text(path, *, newline=""):
    with open(path, encoding="utf-8", newline=newline) as f:
        return f.read()


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def file_name(rid):
    return re.sub(r"[^\w.\-]+", "_", rid) + ".md"


def parse(text):
    """(front matter dict, body) of a record file, with newlines normalized to LF."""
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        raise StoreError(tx("no front matter"))
    end = text.find("\n---\n", 4)
    if end < 0:
        raise StoreError(tx("front matter is not closed"))
    meta = {}
    for number, line in enumerate(text[4:end].split("\n"), start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        k, sep, v = line.partition(":")
        if not sep:
            raise StoreError(tx("bad front matter line %d: %r") % (number, line))
        k, v = k.strip(), v.strip(" \t")
        if CONTROL.search(v):
            raise StoreError(tx("front matter line %d: %s contains control characters") % (number, k))
        v = v.strip()
        if len(v) >= 2 and v[0] in "\"'" and v[0] == v[-1]:
            v = v[1:-1]
        if k == "sources":
            try:
                v = json.loads(v) if v else []
            except ValueError as e:
                raise StoreError(tx("front matter line %d: bad JSON for sources: %s") % (number, e)) from e
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise StoreError(tx("front matter line %d: sources must be a JSON list of strings") % number)
            if any(CONTROL.search(x) for x in v):
                raise StoreError(tx("front matter line %d: %s contains control characters") % (number, k))
        meta[k] = v
    return meta, text[end + 5:].replace("\r", "\n")


def render(meta, body):
    lines = ["---"]
    for k in FIELDS:
        v = meta.get(k)
        if v in (None, "", [], {}):
            continue
        if k == "sources":
            v = json.dumps(v, ensure_ascii=False)
        elif isinstance(v, str) and len(v) >= 2 and v[0] in "\"'" and v[0] == v[-1]:
            v = '"' + v + '"'  # preserve a literal pair of quotes on readback
        lines.append("%s: %s" % (k, v))
    lines.append("---")
    return "\n".join(lines) + "\n" + body.rstrip("\n") + "\n"


def one_line(name, value):
    """A front matter value: one line, no control characters (a CR would start a new line when read back)."""
    value = (value or "").strip()
    if CONTROL.search(value):
        raise StoreError(tx("%s must be one line without control characters") % name)
    return value


def wait_for_lock(operation, flags, file, wait):
    """Bound contention retries for flock or lockf, whose individual syscalls may still block on NFS."""
    end = time.monotonic() + wait
    while True:
        try:
            operation(file, flags)
            return
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                raise
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(tx("lock busy: %s") % file.name) from e
            time.sleep(min(0.05, remaining))


def is_shared_dir(path):
    """Whether ``path`` lies in a shared space (.labmemo/config.json) or a setgid directory."""
    if not path:
        return False
    cur = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
    while True:
        try:
            st = os.stat(cur)
            if stat.S_ISDIR(st.st_mode) and (st.st_mode & stat.S_ISGID):
                return True
        except OSError:
            pass
        if os.path.isfile(os.path.join(cur, ".labmemo", "config.json")):
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            return False
        cur = parent


def chmod_if_owner(path, mode):
    """Set ``mode`` on ``path`` when owned by the current user (never fails on another colleague's file)."""
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return
        if not hasattr(os, "getuid") or st.st_uid == os.getuid():
            os.chmod(path, mode)
    except OSError:
        pass


def makedirs_shared(path, shared=False):
    """Create ``path`` and its missing parents, making new directories group-writable when shared."""
    if not path:
        return
    shared = shared or is_shared_dir(path)
    target = os.path.abspath(os.path.expanduser(path))
    missing, cur = [], target
    while cur and not os.path.exists(cur):
        missing.append(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    os.makedirs(target, exist_ok=True)
    if shared:
        for d in reversed(missing):
            try:
                os.chmod(d, 0o2775)
            except OSError:
                chmod_if_owner(d, 0o775)


def locked_append(path, text, header="", wait=None, shared=False):
    """Append ``text`` to ``path`` while holding a POSIX lock on the hidden file .<name>.lock beside it (it also works
    across hosts on NFS), so lines that several processes append at once never interleave. ``header`` is written first
    into a new file. ``wait`` bounds the wait for the lock in seconds: past it nothing is written and TimeoutError is
    raised. None uses the default five-second wait."""
    folder, name = os.path.split(os.path.abspath(path))
    shared = shared or is_shared_dir(folder)
    makedirs_shared(folder, shared)
    lock_path = os.path.join(folder, "." + name + ".lock")
    with open(lock_path, "a") as lock:
        if shared:
            chmod_if_owner(lock_path, 0o664)
        if fcntl:
            wait_for_lock(fcntl.lockf, fcntl.LOCK_EX | fcntl.LOCK_NB, lock, 5 if wait is None else wait)
        try:
            with open(path, "ab") as f:
                if header and f.tell() == 0:
                    f.write(header.encode("utf-8"))
                f.write(text.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            if shared:
                chmod_if_owner(path, 0o664)
        finally:
            if fcntl:
                fcntl.lockf(lock, fcntl.LOCK_UN)


def private_local_dir(base, name, create=True):
    """A private per-user directory beneath a host-local temporary directory."""
    uid = os.getuid() if hasattr(os, "getuid") else None
    path = Path(base) / ("%s-%d" % (name, uid) if uid is not None else name)
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or (uid is not None and (info.st_uid != uid or info.st_mode & 0o077)):
        raise PermissionError(tx("not a private directory: %s") % path)
    return path


def local_lock(path, wait=True):
    """Return an open local lock file. flock lasts until the last inherited descriptor closes."""
    lock = open(path, "ab")
    try:
        if fcntl and wait:
            wait_for_lock(fcntl.flock, fcntl.LOCK_EX | fcntl.LOCK_NB, lock, 5)
        elif fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise
    return lock


def _link_new(path, text, shared=False):
    """Write ``text`` under a temporary name, flush it to disk, and link it to ``path``; FileExistsError if taken."""
    d = os.path.dirname(path)
    shared = shared or is_shared_dir(d)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o664 if shared else 0o644)
        os.link(tmp, path)              # fails if the name exists: written once, also on NFS
    finally:
        os.unlink(tmp)
    try:
        dfd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


class Store:
    def __init__(self, root, *, shared=False, shared_only=False):
        self.root = os.path.abspath(os.path.expanduser(root))
        self.shared = bool(shared) or is_shared_dir(self.root)
        self.shared_only = bool(shared_only)

    def dir_of(self, project):
        if project and not NAME.match(project):
            raise StoreError(tx("project name %r cannot be a directory name") % project)
        return os.path.join(self.root, project or "_shared")

    def path_of(self, project, rid):
        return os.path.join(self.dir_of(project), file_name(rid))

    def files(self):
        out = []
        walk_root = os.path.join(self.root, "_shared") if self.shared_only else self.root
        if not os.path.isdir(walk_root):
            return out
        for dirpath, dirs, names in os.walk(walk_root):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            out.extend(os.path.join(dirpath, n) for n in sorted(names)
                       if n.endswith(".md") and n != "reviews.md" and not n.startswith("."))
        return out

    def _key_marker(self, project, key):
        return os.path.join(self.dir_of(project), ".keys", sha(key))

    def find_key(self, project, key):
        """(path, meta, body) of the record written with ``key``, or None."""
        if not key:
            return None
        d = self.dir_of(project)
        marker = self._key_marker(project, key)
        try:
            rid = read_text(marker).strip()
        except (OSError, ValueError):
            rid = ""
        if rid:
            for _ in range(20):         # the writer that took the key may still be linking the record
                try:
                    meta, body = parse(read_text(os.path.join(d, file_name(rid))))
                    return os.path.join(d, file_name(rid)), meta, body
                except (OSError, ValueError, StoreError):
                    time.sleep(0.1)
            raise StoreError(tx("key %s is taken by %s, which cannot be read") % (key, rid))
        if not os.path.isdir(d):
            return None
        for name in sorted(os.listdir(d)):      # records written by hand with a key: field
            if not name.endswith(".md") or name.startswith("."):
                continue
            p = os.path.join(d, name)
            try:
                meta, body = parse(read_text(p))
            except (OSError, ValueError, StoreError):
                continue
            if meta.get("key") == key:
                return p, meta, body
        return None

    def write(self, project, kind, title, body, conditions="", sources=None, supersedes="", key="", today=None):
        """Write a new record and return (id, path, created). The same key with the same content returns the
        existing record; the same key with different content is a conflict."""
        if kind not in KINDS:
            raise StoreError(tx("kind must be one of: %s") % ", ".join(KINDS))
        title, conditions = one_line("title", title), one_line("conditions", conditions)
        supersedes, key = one_line("supersedes", supersedes), one_line("key", key)
        if not title:
            raise StoreError(tx("title must be one non-empty line"))
        sources = [one_line("sources", s) for s in (sources or [])]
        body = (body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        content = {"title": title, "body": body, "kind": kind, "conditions": conditions, "sources": sources,
                   "supersedes": supersedes}
        d = self.dir_of(project)
        makedirs_shared(d, self.shared)
        found = self.find_key(project, key)
        if found:
            return self._same(found, content, key)
        today = today or datetime.date.today().isoformat()
        rid = "%s:%s-%s-%s" % (project or "shared", kind[0], today.replace("-", ""), secrets.token_hex(3))
        path = self.path_of(project, rid)
        if key:                         # take the key first, atomically, so two processes cannot both write it
            makedirs_shared(os.path.dirname(self._key_marker(project, key)), self.shared)
            try:
                _link_new(self._key_marker(project, key), rid + "\n", shared=self.shared)
            except FileExistsError:
                return self._same(self.find_key(project, key), content, key)
        meta = dict(id=rid, project=project, scope="project" if project else "global", kind=kind, title=title,
                    date=today, conditions=conditions, sources=sources, supersedes=supersedes, key=key)
        try:
            _link_new(path, render(meta, body), shared=self.shared)
        except BaseException:
            if key:
                try:
                    os.unlink(self._key_marker(project, key))
                except OSError:
                    pass
            raise
        return rid, path, True

    @staticmethod
    def _same(found, content, key):
        p, meta, old = found
        same = all((meta.get(k) or ([] if k == "sources" else "")) == content[k]
                   for k in ("title", "kind", "conditions", "sources", "supersedes")) and old.strip() == content["body"]
        if same:
            return meta["id"], p, False
        raise StoreError(tx("key %s was already used for %s with other content") % (key, meta.get("id")))

    # --- the owner's review ledger -------------------------------------------------------------------
    def reviews_path(self):
        return os.path.join(self.root, "reviews.md")

    def reviews(self):
        """{record id: (state, scope, rev, date, note)} — the last review of each record wins."""
        out = {}
        try:
            lines = read_text(self.reviews_path(), newline=None).split("\n")
        except (OSError, ValueError):
            return out
        for line in lines:
            m = REVIEW_LINE.match(line.rstrip())
            if m:
                rid, state, scope, rev, date, note = m.groups()
                out[rid] = (state, scope, rev, date, note)
        return out

    def review(self, rid, state, scope, rev, note, today=None):
        """Append one review line (owner only; no command an agent is told to run calls this)."""
        if state not in REVIEW_STATES:
            raise StoreError(tx("state must be one of: %s") % ", ".join(REVIEW_STATES))
        if not re.match(r"^(project|global|domain:\S+|project:\S+)$", scope):
            raise StoreError(tx("scope must be project, project:<name>, domain:<name> or global"))
        note = " ".join((note or "").split()) or "-"
        line = "- %s %s %s %s %s · %s\n" % (rid, state, scope, rev, today or datetime.date.today().isoformat(), note)
        locked_append(self.reviews_path(), line, tx("# labmemo reviews\n\nWritten by `labmemo review`. One line per "
                      "decision: id, state, scope, revision, date · note.\n\n"), shared=self.shared)
        return line.strip()
