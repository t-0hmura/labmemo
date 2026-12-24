"""The reference index: a SQLite file on the host's local disk, derived from the Markdown records.

It holds what the reference layer points to, one row per line-sized record: decisions and rejections, project
constraints, the lines of the shared rules, skills, knowledge files and shelf papers. Two things are read from it:

- names: the proper names a text can contain (a skill, a knowledge file or its alias, a paper's record name, DOI,
  arXiv number or a distinctive word of its title), normalised so that "Mace polar" finds MACE-POLAR. An ordinary
  word that ends a record name (the "benchmark" of Kromann_2016_benchmark) counts only next to the first author;
- terms: the search units of each record (text.units), for the search before a question and for recall.

The Markdown files stay the source. A hook only reads the index; `refresh` re-reads the files whose size or time
changed and is called by the CLI, after a record is written, by the nightly run and by a hook's detached child.
"""

import glob
import math
import os
import re
import sqlite3
import tempfile
import time
import unicodedata
import weakref

from . import sources
from .core import expand
from .text import normalize, units

VERSION = 13
CHECK_EVERY = 120                 # seconds between the source checks a hook asks for
BULLET = re.compile(r"^\s*(?:[-*] |\d+\. |S\d+\s)")
HEADING = re.compile(r"^(#{1,4})\s+(.*)$")
TITLE_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[-/+][A-Za-z0-9]+)*")
DATED_DIR = re.compile(r"^\d{8}(?:_|$)")       # a dated work directory: 20261210_name
AUTHOR_YEAR = re.compile(r"^[^_]+(?:_et_al|_and_[^_]+)?_\d{4}[a-z]?_(.+)$")
WEAK = "paper?"                   # the kind of a paper's name that counts only with the first author in the text
DAMAGED = ("malformed", "not a database", "corrupt", "disk image", "encrypted")   # the index file itself is unusable
KEYWORD = "keyword"               # the kind of a keyword from the keywords table: it calls a record up, it is not its name
DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>）)」、。]+", re.I)
ARXIV = re.compile(r"(?<![\d.])(\d{4}\.\d{4,5})(?:v\d+)?(?![\d.])")
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS src(path TEXT, label TEXT, sig TEXT, PRIMARY KEY(path, label));
CREATE TABLE IF NOT EXISTS rec(n INTEGER PRIMARY KEY, id TEXT, path TEXT, label TEXT, kind TEXT, project TEXT,
    status TEXT, date TEXT, title TEXT, text TEXT, line INTEGER, src TEXT, decision_by TEXT, scope TEXT);
CREATE INDEX IF NOT EXISTS rec_src ON rec(src, label);
CREATE INDEX IF NOT EXISTS rec_id ON rec(id);
CREATE INDEX IF NOT EXISTS rec_pool ON rec(project, kind);
CREATE TABLE IF NOT EXISTS term(u TEXT, n INTEGER, PRIMARY KEY(u, n)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS name(k TEXT, cjk INTEGER, kind TEXT, id TEXT, label TEXT, note TEXT, target TEXT,
    path TEXT, lbl TEXT);
CREATE INDEX IF NOT EXISTS name_k ON name(k);
CREATE INDEX IF NOT EXISTS name_src ON name(path, lbl);
CREATE TABLE IF NOT EXISTS fail(path TEXT, tail TEXT, id TEXT, project TEXT, kind TEXT, outcome TEXT, date TEXT,
    title TEXT, file TEXT, line INTEGER, src TEXT, lbl TEXT);
CREATE INDEX IF NOT EXISTS fail_path ON fail(path);
CREATE INDEX IF NOT EXISTS fail_src ON fail(src, lbl);
CREATE TABLE IF NOT EXISTS rule(path TEXT, id TEXT, project TEXT, date TEXT, rule TEXT, file TEXT, line INTEGER,
    src TEXT, lbl TEXT);
CREATE INDEX IF NOT EXISTS rule_path ON rule(path);
CREATE INDEX IF NOT EXISTS rule_src ON rule(src, lbl);
CREATE TABLE IF NOT EXISTS sig(sig TEXT, id TEXT, project TEXT, date TEXT, rule TEXT, file TEXT, line INTEGER,
    src TEXT, lbl TEXT);
CREATE INDEX IF NOT EXISTS sig_src ON sig(src, lbl);
"""
REC_FIELDS = "id, kind, project, status, date, title, text, path, line, scope, decision_by"
LIVE = ("active", "trial")      # the statuses a record is used in (trial: a reviewed rule on trial)


def key(name):
    """A name as it is compared: NFKC, lower case, and no spaces, hyphens or other marks between ASCII letters and digits.
    A name with other characters (Japanese) keeps them, without spaces."""
    s = normalize(name)
    return re.sub(r"[^a-z0-9]+", "", s) if s.isascii() else re.sub(r"\s+", "", s)


def keyword_id(rid):
    for short, full in (("skill:", "global:skill:"), ("knowledge:", "global:knowledge-index:")):
        if rid.startswith(short):
            return full + rid[len(short):]
    return rid


def keyword_words(text):
    return [w.strip() for w in re.split(r"[,、]", text) if w.strip()]


def keyword_rows(lines):
    """Yield the line index, canonical record ID and words for each entry in a keywords table."""
    for i, line in enumerate(lines):
        rid, sep, text = line.partition("\t")
        rid = rid.strip()
        if sep and rid and rid != "record" and not rid.startswith("#"):
            yield i, keyword_id(rid), keyword_words(text)


def damaged(e):
    """Whether a SQLite error says the file itself is unusable, rather than busy or in use."""
    return any(s in str(e).lower() for s in DAMAGED)


def index_path(m):
    """Where the index of this configuration lives: `index_dir` of the configuration, `cache_dir` (or
    `LABMEMO_CACHE_DIR`) when explicitly set, or a per-user directory under the system's temporary directory
    (local disk; the state directory can be on a network file system)."""
    d = m.config.get("index_dir")
    if d:
        d = expand(d, m.base)
    elif getattr(m, "_explicit_cache_dir", False):
        d = m.cache_dir
    else:
        d = os.path.join(tempfile.gettempdir(), "labmemo-%d" % os.getuid())
    real = os.path.realpath                                 # one index however the configuration's path is spelled
    tag = sources.h6((real(m.config_path) if m.config_path else "") + "\0" + real(m.state_dir) + "\0" + m.words.cache_key)
    return os.path.join(d, "index-%s-v%d.sqlite" % (tag, VERSION))


STALE_INDEX_DAYS = 7
INDEX_NAME = re.compile(r"^index-[0-9a-f]{6}-v(\d+)\.sqlite$")


def prune_old_indexes(m, keep_days=STALE_INDEX_DAYS, now=None):
    """Remove superseded or unused SQLite reference index files from the index directory."""
    active = os.path.realpath(index_path(m))
    d = os.path.dirname(active)
    if not os.path.isdir(d):
        return 0
    now = time.time() if now is None else float(now)
    cutoff = now - keep_days * 86400
    removed = 0
    try:
        names = list(os.listdir(d))
    except OSError:
        return 0
    for name in names:
        mm = INDEX_NAME.match(name)
        if not mm:
            continue
        full = os.path.realpath(os.path.join(d, name))
        if full == active:
            continue
        ver = int(mm.group(1))
        try:
            mtime = os.stat(full).st_mtime
        except OSError:
            continue
        if ver != VERSION or mtime < cutoff:
            unlinked = False
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.unlink(full + suffix)
                    if not suffix:
                        unlinked = True
                except OSError:
                    pass
            if unlinked:
                removed += 1
    return removed


def _sig(path):
    try:
        s = os.stat(path)
        return "%d:%d" % (s.st_mtime_ns, s.st_size)
    except OSError:
        return ""


CHANGE = re.compile(r"^(?:D\d+(?:[・,、 ]+D\d+)*\s*を(?:置き換え|訂正)\s*[：:]|(?:replaces|corrects) D\d+(?:[, ]+D\d+)*:)\s*", re.I)


def lead(text, width=30):
    """The leading phrase of a record's text, for a line that has no title of its own."""
    s = CHANGE.sub("", " ".join(text.split()))
    m = re.search(r"[。：:]|\s·\s|(?<=[a-z])\. ", s)
    cut = s[:m.start()] if m and 8 <= m.start() <= width + 10 else s
    return cut if len(cut) <= width + 10 else cut[:width] + "…"


_OPENED = weakref.WeakSet()         # the indexes of this process, so that a run closes the ones it opened


def close_opened():
    """Close the index connections of this process. A command ends here, so that none is left to the interpreter."""
    for ix in list(_OPENED):
        ix.close()


class RefIndex:
    def __init__(self, m, path=None):
        self.m, self.v = m, m.words
        self.path = path or index_path(m)
        self.db = None
        _OPENED.add(self)

    # --- the file ------------------------------------------------------------------------------------
    def open(self, create=False):
        """Connect; False when there is no usable index (a hook then works without references).

        A damaged file is removed and made again: the index holds nothing the records do not."""
        if self.db is not None:
            return True
        if not create and not os.path.isfile(self.path):
            return False
        for again in (True, False):
            try:
                db = self._connect(create)
            except sqlite3.DatabaseError as e:
                if not again or not damaged(e):
                    return False
                self._discard()
                if not create:                          # the next refresh makes it; this call works without it
                    return False
                continue
            except (sqlite3.Error, OSError):
                return False
            if db is None:
                return False
            self.db = db
            return True
        return False

    def _connect(self, create):
        """A connection to the index file, or None when it is not an index yet."""
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=1.0, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")         # WAL keeps this fast, and a crash leaves a readable file
        if create:
            db.executescript(SCHEMA)
        elif not db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone():
            db.close()
            return None
        return db

    def _discard(self):
        """Remove the index and its write-ahead files."""
        self.close()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.path + suffix)
            except OSError:
                pass

    def __del__(self):
        self.close()                    # a connection left to the interpreter is reported as an unclosed database

    def close(self):
        if self.db is not None:
            try:
                self.db.close()
            except sqlite3.Error:
                pass
            self.db = None

    def meta(self, k, default=""):
        try:
            row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        except sqlite3.Error:
            return default
        return row[0] if row else default

    def stale(self, every=CHECK_EVERY):
        """True when the sources have not been checked for `every` seconds (or there is no index yet)."""
        if not self.open():
            return True
        try:
            return time.time() - float(self.meta("checked", "0") or 0) > every
        except ValueError:
            return True

    # --- the sources ---------------------------------------------------------------------------------
    def sources(self):
        """[(path, label, reader)]; a reader returns (records, names) of one file."""
        m, v, out = self.m, self.v, []
        if not m.projects:
            m._load_hidden()
            m.projects = m._projects()
        for name, p in sorted(m.projects.items()):
            root = p["root"]
            out.append((os.path.join(p["records"], "DECISIONS.md"), "decisions:" + name,
                        lambda f, n=name: (sources.decisions(n, f, v), [])))
            out.append((os.path.join(root, "AGENTS.md"), "track:" + name,
                        lambda f, n=name: ([r for r in sources.track(n, f, v) if r["kind"] == "constraint"], [])))
            months = glob.glob(os.path.join(p["records"], "log", "[0-9]" * 4 + "-[0-9][0-9].md"))
            out += [(f, "fails:" + name, lambda f, n=name: (self.fail_records(n, f), []))   # failures on files
                    for f in [os.path.join(p["records"], "LOG.md")] + sorted(months) if os.path.isfile(f)]
        store = getattr(m, "store", None)
        extras = getattr(m, "extra_stores", ())
        if store is not None and (os.path.isdir(store.root) or any(os.path.isdir(s.root) for s in extras)):
            out.append((store.root, "store", self.store_records))   # its signature covers every file (store_sig)
        out += [(path, "keywords", self.keyword_names) for path in m.keyword_paths()]
        for src in m.config.get("sources", []):
            t = src.get("type")
            if t == "harness" and src.get("shared", True):
                home = expand(src.get("home", "~/harness"), m.base)
                dom = "domain:%s" % src.get("research_domain", v.research_domain)
                out.append((os.path.join(home, "AGENTS.md"), "rules", lambda f: (self.line_rules(f, "global"), [])))
                out.append((os.path.join(home, "RESEARCH.md"), "rules:" + dom, lambda f, d=dom: (self.line_rules(f, d), [])))
                out += [(f, "skill", self.skill) for f in sources.harness_skill_paths(home)]
                out += [(f, "knowledge", self.knowledge)
                        for f in sorted(glob.glob(os.path.join(home, "knowledge", "*", "INDEX.md")))]
                if src.get("bookshelf", True):
                    out += self.shelf(os.path.join(home, "bookshelf"))
            elif t == "bookshelf":
                out += self.shelf(expand(src["root"], m.base))
            elif t == "markdown":
                root, kind = expand(src["root"], m.base), src.get("kind", "knowledge")
                prefix = src.get("name") or os.path.basename(root.rstrip("/"))
                for dirpath, dirs, names in os.walk(root):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    out += [(os.path.join(dirpath, n), "markdown:" + prefix,
                             lambda f, k=kind, px=prefix, r=root, pj=src.get("project", ""): self.markdown(f, k, px, r, pj))
                            for n in sorted(names) if n.endswith(".md")]
        core = m.config.get("core_rules")
        if core:
            out.append((expand(core, m.base), "rules", lambda f: (self.line_rules(f, "global"), [])))
        for cp in m.config.get("_extra_core_rules") or ():
            out.append((expand(cp, m.base), "rules", lambda f: (self.line_rules(f, "global"), [])))
        for d, f in sorted((m.config.get("domain_rules") or {}).items()):
            out.append((expand(f, m.base), "rules:domain:" + d, lambda f, d=d: (self.line_rules(f, "domain:" + d), [])))
        for d, fs in sorted((m.config.get("_extra_domain_rules") or {}).items()):
            for f in (fs if isinstance(fs, list) else [fs]):
                out.append((expand(f, m.base), "rules:domain:" + d, lambda f, d=d: (self.line_rules(f, "domain:" + d), [])))
        seen, uniq = set(), []
        for path, label, reader in out:
            if (path, label) not in seen and not m._excluded(path):
                seen.add((path, label))
                uniq.append((path, label, reader))
        return uniq

    @staticmethod
    def fail_records(project, path):
        """The attempts (any outcome) and the incidents that name files, in one LOG file of a project: each with its files
        as (real absolute path, "") or ("", the relative path to match the end of a path with)."""
        out = []
        for r in sources.log(project, path):
            if r["kind"] == "attempt":
                names, what = r["files"], sources.attempt(r["title"])[2]
            elif r["kind"] == "incident":
                out.append(dict(r))                         # found by recall like any record
                names = sources.paths_in(r["title"] + "\n" + r["text"])
                what = re.sub(r"^incident(?:\s*\(minor\)|（軽微）)?\s*[:：]\s*", "", r["title"], flags=re.I) or r["title"]
            else:
                continue
            files = []
            for f in names:
                if f.startswith(("/", "~")):
                    files.append((os.path.realpath(os.path.expanduser(f)), ""))
                elif "/" in f:
                    files.append(("", f.lstrip("./")))
            if files:
                out.append(dict(r, fail=what, files=list(dict.fromkeys(files))))
            if r["kind"] == "incident":
                rule, on, errors = sources.incident_rule(r["text"])
                if rule and (on or errors):
                    out.append(dict(r, rule=rule, on=on, errors=errors))
        return out

    def rules_for_error(self, text):
        """[(rule, error excerpt, id, project, date, file, line)] of the incidents whose recorded error excerpt is in
        ``text`` (compared in lower case with white space collapsed), newest first, each once."""
        if not self.open() or not text:
            return []
        have = sources.signature(text)
        try:
            rows = self.db.execute("SELECT rule, sig, id, project, date, file, line FROM sig").fetchall()
        except sqlite3.Error:
            return []
        seen, out = set(), []
        for row in sorted(rows, key=lambda x: (x[4], x[2]), reverse=True):
            if row[1] in have and row[2] not in seen:
                seen.add(row[2])
                out.append(row)
        return out

    def rules_at(self, paths, stop=(), *, siblings=True):
        """[(rule, target, id, project, date, file, line)] of the incidents whose rule is for one of ``paths``, newest
        first, each once: a target that is the path itself or a directory above it (not above a directory in ``stop``,
        such as one that holds several projects). Explicit lookups also include dated-directory siblings."""
        if not paths:
            return []
        if not self.open():
            return self._rules_in_logs(paths)
        keys, dated, exact = [], [], set()
        for path in paths:
            p = os.path.realpath(os.path.expanduser(path))
            keys.append(p)
            if not siblings and not os.path.isdir(p):
                exact.add(p)
            d = p
            while d not in stop and os.path.dirname(d) != d:
                if siblings and DATED_DIR.match(os.path.basename(d)) and d not in dated:
                    dated.append(d)
                d = os.path.dirname(d)
                if d in stop:
                    break
                keys.append(d)
        keys = list(dict.fromkeys(keys))
        try:
            rows = self.db.execute("SELECT rule, path, id, project, date, file, line FROM rule WHERE path IN (%s)"
                                   % ",".join("?" * len(keys)), keys).fetchall()
            for d in dated:
                rows += self.db.execute("SELECT rule, path, id, project, date, file, line FROM rule "
                                        "WHERE substr(path, 1, ?) = ?", (len(d) + 1, d + "/")).fetchall()
        except sqlite3.Error:
            return []
        seen, out = set(), []
        for row in sorted(rows, key=lambda x: (x[1] in exact, x[4], x[2]), reverse=True):
            if row[2] not in seen:
                seen.add(row[2])
                out.append(row)
        return out

    def _rules_in_logs(self, paths):
        """rules_at while there is no index yet (a new machine, a cleared temporary directory, an upgrade): the rules for
        the files themselves, from the log files that name them. Rules for directories wait for the index."""
        files = {os.path.realpath(os.path.expanduser(p)) for p in paths}
        names = {os.path.basename(f) for f in files if not os.path.isdir(f)}
        out = {}
        for path, label, reader in self.sources() if names else ():
            if not label.startswith("fails:"):
                continue
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                if not any(n in text for n in names):
                    continue
                for r in reader(path)[0]:
                    for target in r.get("on", ()) if "rule" in r else ():
                        if target in files:
                            out.setdefault(r["id"], (r["rule"], target, r["id"], r["project"], r.get("date") or "",
                                                     r["source"]["path"], r["source"]["line"]))
            except (OSError, ValueError):
                continue
        return sorted(out.values(), key=lambda x: (x[4], x[2]), reverse=True)

    def failures(self, path):
        """[(project, kind, outcome, date, what, id, file, line)] recorded on a file, newest first: attempts on it and
        incidents that name it by its absolute path, or by a relative path that its absolute path ends with. A relative
        path counts only in the file's own project, when the file is in one (log/x.md is in every project)."""
        if not self.open():
            return []
        full = os.path.realpath(os.path.expanduser(path))
        if not self.m.projects:
            self.m._load_hidden()
            self.m.projects = self.m._projects()
        own = self.m.project_of_path(full)
        try:
            rows = self.db.execute(
                "SELECT project, kind, outcome, date, title, id, file, line FROM fail WHERE path=? OR "
                "(tail != '' AND substr(?, -length(tail) - 1) = '/' || tail AND (? IS NULL OR project = ?)) "
                "ORDER BY date DESC, line ASC", (full, full, own, own)).fetchall()
        except sqlite3.Error:
            return []
        return list(dict.fromkeys(rows))

    def line_rules(self, path, scope):
        """One rule per bullet or numbered line of a rules file, titled by the heading above it."""
        lines = sources.read_lines(path) or []
        out, head = [], ""
        for i, line in enumerate(lines, 1):
            h = HEADING.match(line)
            if h:
                head = h.group(2).strip()
                continue
            text = line.strip()
            if BULLET.match(line) and len(text) >= 20 and not re.search(self.v.inactive_pattern, text):
                out.append(sources._rec("rule:%s:%s" % (os.path.basename(path), sources.h6(text)), "", scope, "rule",
                                        head, re.sub(r"^(?:[-*] |\d+\. )", "", text), path, i))
        return out

    def store_records(self, root):
        """The store's records with the status and scope that the owner's reviews and supersession give them, as
        `Memory` reads them (a record the store cannot trust is left out)."""
        m, recs = self.m, {}
        for st in [m.store] + list(getattr(m, "extra_stores", ())):
            for f in st.files():
                if m._excluded(f):
                    continue
                for r in m._store_record(f):
                    if "problem" not in r:
                        recs.setdefault(r["id"], r)
        m._apply_store_links(recs)
        return list(recs.values()), []

    def store_sig(self):
        """One signature for the store: its files and the reviews (a review changes a record's status, not its file)."""
        stores = [self.m.store] + list(getattr(self.m, "extra_stores", ()))
        files = [f for st in stores for f in st.files() + [st.reviews_path()]]
        return sources.h6("\n".join("%s %s" % (f, _sig(f)) for f in files))

    def skill(self, path):
        name = os.path.basename(os.path.dirname(path))
        lines = sources.read_lines(path) or []
        recs = sources.skill_summary(path, lines) + sources.must_rules(path, "global", "global:skill:%s:must" % name,
                                                                        self.v, lines=lines)
        note = " ".join(recs[0]["text"].split())[:50] if recs and recs[0]["kind"] == "skill" else ""
        keys = {key(name), key(re.sub(r"-?skills?$", "", name))} | ({key(name)[:-1]} if name.endswith("s") else set())
        return recs, [(k, "skill", "global:skill:" + name, name, note, path) for k in sorted(keys) if len(k) >= 4]

    @staticmethod
    def keyword_names(path):
        """The keywords table: one line per record, its id as `labmemo search` prints it (or `skill:<name>`,
        `knowledge:<category>/<file>`), a tab, and the keywords with commas between. A keyword of ASCII letters has
        three or more characters, any other two or more."""
        names = []
        for _, rid, words in keyword_rows(sources.read_lines(path) or []):
            for w in words:
                k = key(w)
                if len(k) >= (3 if k.isascii() else 2):
                    names.append((k, KEYWORD, rid, w, "", ""))
        return [], names

    def knowledge(self, path):
        category = os.path.basename(os.path.dirname(path))
        recs, names = sources.knowledge_index(path, category, self.v), []
        for line in sources.read_lines(path) or []:
            m = sources.KNOWLEDGE_ROW.match(line)
            if not m or m.group(1) == "INDEX":
                continue
            f = os.path.join(os.path.dirname(path), m.group(1) + ".md")
            when = re.split(r"\s*·\s*" + self.v.alias_pattern(), m.group(2))[0].strip()
            rid = "global:knowledge-index:%s/%s" % (category, m.group(1))
            for a in [m.group(1), *sources.knowledge_aliases(m.group(2), self.v)]:
                if len(key(a)) >= 3:
                    names.append((key(a), "knowledge", rid, m.group(1) + ".md", when[:50], f))
        return recs, names

    def shelf(self, root):
        return [(os.path.join(root, "CATALOG.tsv"), "catalog", lambda f, r=root: self.catalog(r)),
                (os.path.join(root, "INDEX.md"), "shelves", lambda f, r=root: self.shelves(f, r))]

    def shelves(self, path, root):
        names = []
        for line in sources.read_lines(path) or []:
            m = re.match(r"\|\s*\[([^\]]+)\]\(\1/INDEX\.md\)\s*\|\s*([^|]*)\|", line)
            if m and len(key(m.group(1))) >= 4:
                names.append((key(m.group(1)), "shelf", "shelf-index:" + m.group(1), m.group(1), m.group(2).strip()[:70],
                              os.path.join(root, m.group(1), "INDEX.md")))
        return [], names

    def catalog(self, root):
        """The shelf's papers: a record each, and the names a text can call them by."""
        cat = sources.shelf_catalog(root, self.v) or {}
        words = {}
        for rel, row in cat.items():
            for w in {key(w) for w in self.title_words(row.get("title", ""))}:
                words.setdefault(w, set()).add(rel)
        recs, names = [], []
        for rel, row in sorted(cat.items()):
            name = os.path.basename(rel)
            path = os.path.join(root, rel, "ABSTRACT.md")
            rid = "shelf:" + name
            title = " ".join(x for x in (row.get("author", ""), row.get("year", ""), row.get("title", "")) if x)
            recs.append(sources._rec(rid, "", "global", "paper", title, row.get("title", ""), path, 1))
            ks, weak = {key(name)}, set()
            slug = AUTHOR_YEAR.match(name)
            if slug and len(key(slug.group(1))) >= 6:
                # several words or a proper name stand alone; one ordinary word (benchmark, embedding) does not
                (ks if "_" in slug.group(1) or self.proper(slug.group(1)) else weak).add(key(slug.group(1)))
            for w in {key(w) for w in self.title_words(row.get("title", ""))}:
                if len(words[w]) == 1:
                    ks.add(w)
                    ks.add(re.sub(r"\d+$", "", w) if len(re.sub(r"\d+$", "", w)) >= 6 else w)
            note = title[:70]
            names += [(k, "paper", rid, name, note, path) for k in sorted(ks) if k]
            names += [(k, WEAK, rid, name, note, path) for k in sorted(weak - ks)]
            if row.get("doi"):
                names.append((normalize(row["doi"]), "doi", rid, name, note, path))
            if row.get("arxiv"):
                names.append((normalize(row["arxiv"]), "arxiv", rid, name, note, path))
        return recs, names

    @staticmethod
    def proper(w):
        """True when a word reads as a proper name (MACE-POLAR-1, GFN2-xTB, MemGPT, OMol25): a digit beside letters or
        capitals mixed with lower case; in a compound, at least one part that does, a part of three or more capitals,
        or capitals with a number and no ordinary word (RK-682). A plain or all-capital word (CLAUDE), the plural of an
        abbreviation (MLIPs, WIREs) and a compound of ordinary words (AI-powered, on-the-fly, Diels-Alder, Phase-1) are
        too common."""
        def mixed(x):
            return sum(c.isupper() for c in x) >= 2 and any(c.islower() for c in x)

        def part(x, alone):
            if not any(c.isalpha() for c in x) or re.fullmatch(r"[A-Z]{2,}s", x):
                return False
            return any(c.isdigit() for c in x) or mixed(x) or (not alone and len(x) >= 3 and x.isupper())
        digit = any(c.isdigit() for c in w)
        if not (digit or "-" in w or mixed(w)):
            return False
        parts = [x for x in re.split(r"[-/+]", w) if x]
        if any(part(x, len(parts) == 1) for x in parts):
            return True
        ordinary = lambda x: x.isalpha() and (x.islower() or x[1:].islower())
        return digit and any(len(x) >= 2 and x.isalpha() and x.isupper() for x in parts) and not any(map(ordinary, parts))

    @classmethod
    def title_words(cls, title):
        """The words of a title that read as a proper name (see `proper`); at least five letters or digits."""
        return [w for w in TITLE_WORD.findall(title or "") if len(key(w)) >= 5 and cls.proper(w)]

    @staticmethod
    def backed(label, s):
        """True when the text s (normalised) has the first author of the record named label: the family name of four
        or more letters, or a shorter one together with the record's year."""
        m = re.match(r"^([^_]+)_(?:[^_\d][^_]*_)*?(\d{4})[a-z]?_", label)
        if not m:
            return False
        fold = lambda x: "".join(c for c in unicodedata.normalize("NFKD", x) if not unicodedata.combining(c))
        toks = set(re.findall(r"[a-z0-9]+", fold(s)))
        author = key(fold(m.group(1)))
        return author in toks and (len(author) >= 4 or (len(author) >= 2 and m.group(2) in toks))

    def markdown(self, path, kind, prefix, root, project):
        rel = os.path.relpath(path, root)[:-3].replace(os.sep, "/")
        recs = sources.markdown_sections(path, "project" if project else "global", kind, "%s:%s" % (prefix, rel), project)
        stem = os.path.basename(rel)
        names = [(key(stem), "knowledge", "%s:%s" % (prefix, rel), stem + ".md", "", path)] if len(key(stem)) >= 4 else []
        return recs, names

    # --- refresh -------------------------------------------------------------------------------------
    def refresh(self, force=False):
        """Re-read the files that changed. Returns the number of files read, or None when the index is busy or cannot
        be written (the old rows stay). A damaged index is made again from the records."""
        try:
            return self._refresh(force)
        except sqlite3.DatabaseError as e:
            if not damaged(e):
                return None
            self._discard()
            try:
                return self._refresh(force)
            except sqlite3.Error:
                return None

    def _refresh(self, force=False):
        if not self.open(create=True):
            return None
        db = self.db
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.Error:
            return None
        try:
            stamp = "%d %s" % (VERSION, self.v.cache_key)
            if force or self.meta("version") != stamp:
                for t in ("src", "rec", "term", "name", "fail", "rule", "sig"):
                    db.execute("DELETE FROM " + t)
                db.execute("INSERT OR REPLACE INTO meta VALUES('version', ?)", (stamp,))
            have = {(p, l): s for p, l, s in db.execute("SELECT path, label, sig FROM src")}
            todo, live = [], set()
            for path, label, reader in self.sources():
                sig = self.store_sig() if label == "store" else _sig(path)
                live.add((path, label))
                if have.get((path, label)) != sig:
                    todo.append((path, label, reader, sig))
            for path, label in set(have) - live:
                self._drop(path, label)
                db.execute("DELETE FROM src WHERE path=? AND label=?", (path, label))
            for path, label, reader, sig in todo:
                self._drop(path, label)
                recs, names = reader(path) if sig else ([], [])
                self._add(path, label, recs, names)
                db.execute("INSERT OR REPLACE INTO src VALUES(?,?,?)", (path, label, sig))
            db.execute("INSERT OR REPLACE INTO meta VALUES('checked', ?)", (repr(time.time()),))
            db.execute("COMMIT")
            return len(todo)
        except Exception:
            try:
                db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    def _drop(self, path, label):
        db = self.db
        # by the file read (src): a record's own path can be another file (a catalog row's paper lives in its ABSTRACT.md)
        db.execute("DELETE FROM term WHERE n IN (SELECT n FROM rec WHERE src=? AND label=?)", (path, label))
        db.execute("DELETE FROM rec WHERE src=? AND label=?", (path, label))
        db.execute("DELETE FROM name WHERE path=? AND lbl=?", (path, label))
        db.execute("DELETE FROM fail WHERE src=? AND lbl=?", (path, label))
        db.execute("DELETE FROM rule WHERE src=? AND lbl=?", (path, label))
        db.execute("DELETE FROM sig WHERE src=? AND lbl=?", (path, label))

    def _add(self, path, label, recs, names):
        db = self.db
        for r in recs:
            if "problem" in r:
                continue
            if "rule" in r:                                 # an incident's rule for its files and directories
                db.executemany("INSERT INTO rule VALUES(?,?,?,?,?,?,?,?,?)",
                               [(p, r["id"], r["project"], r.get("date") or "", r["rule"], r["source"]["path"],
                                 r["source"]["line"], path, label) for p in r["on"]])
                db.executemany("INSERT INTO sig VALUES(?,?,?,?,?,?,?,?,?)",
                               [(s, r["id"], r["project"], r.get("date") or "", r["rule"], r["source"]["path"],
                                 r["source"]["line"], path, label) for s in r["errors"]])
                continue
            if "fail" in r:                                 # a failure on files: its own table, not a search record
                db.executemany("INSERT INTO fail VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                               [(full, tail, r["id"], r["project"], r["kind"], r.get("outcome") or "", r.get("date") or "",
                                 r["fail"], r["source"]["path"], r["source"]["line"], path, label) for full, tail in r["files"]])
                continue
            cur = db.execute("INSERT INTO rec(id, path, label, kind, project, status, date, title, text, line, src, decision_by, "
                             "scope) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (r["id"], r["source"]["path"], label, r["kind"], r.get("project") or "", r.get("status") or "active",
                              r.get("date") or "", r.get("title") or "", r.get("text") or "", r["source"]["line"], path, r.get("by"),
                              r.get("scope") or ("project" if r.get("project") else "global")))
            us = set(units("%s\n%s" % (r.get("title") or "", r.get("text") or "")))
            db.executemany("INSERT OR IGNORE INTO term VALUES(?,?)", [(u, cur.lastrowid) for u in us])
        db.executemany("INSERT INTO name(k, cjk, kind, id, label, note, target, path, lbl) VALUES(?,?,?,?,?,?,?,?,?)",
                       [(k, 0 if k.isascii() else 1, kind, rid, shown, note, target, path, label)
                        for k, kind, rid, shown, note, target in names if k])

    # --- reading -------------------------------------------------------------------------------------
    def get(self, rid):
        if not self.open():
            return None
        row = self.db.execute(f"SELECT {REC_FIELDS} FROM rec WHERE id=? "
                              "ORDER BY status IN ('active', 'trial') DESC LIMIT 1", (rid,)).fetchone()
        return self._row(row) if row else None

    def in_force(self, project, did, v):
        """Whether DECISIONS.md still holds a decision and no other line of it says it replaces or corrects that one."""
        if not self.get("%s:%s" % (project, did)):
            return False
        rows = self.db.execute("SELECT id, text FROM rec WHERE project=? AND kind='decision' AND status='active' "
                               "AND text LIKE ?", (project, "%" + did + "%"))
        return not any(did in re.findall(r"D\d+", g["ids"]) for rid, text in rows if rid != "%s:%s" % (project, did)
                       for g in sources.change_references(text, v))

    def of_kind(self, kind):
        """The records of one kind in use (active, or on trial)."""
        if not self.open():
            return []
        try:
            return [self._row(row) for row in self.db.execute(
                f"SELECT {REC_FIELDS} FROM rec WHERE kind=? AND status IN ('active', 'trial')", (kind,))]
        except sqlite3.Error:
            return []

    @staticmethod
    def _row(row):
        *fields, by = row
        record = dict(zip(("id", "kind", "project", "status", "date", "title", "text", "path", "line", "scope"), fields))
        if by is not None:
            record["by"] = by
        return record

    def scopes_reaching(self, names):
        """The domain and project scopes that reach any of the projects ``names`` (as `Memory._shared_applies` decides)."""
        m = self.m
        if names and not m.projects:
            m._load_hidden()
            m.projects = m._projects()
        out = set()
        for n in names:
            out.add("project:" + n)
            out.update("domain:" + d for d in m.domains_of(n))
        return sorted(out)

    def applies(self, r, names):
        """Whether a record's scope reaches any of the projects ``names`` (a project's own records always do)."""
        scope = r.get("scope") or "global"
        return not scope.startswith(("domain:", "project:")) or scope in self.scopes_reaching(names)

    def max_decision(self, project):
        """The highest decision number of a project (0 when it has none)."""
        if not self.open():
            return 0
        best = 0
        for (rid,) in self.db.execute("SELECT id FROM rec WHERE project=? AND kind='decision'", (project,)):
            m = re.search(r":D(\d+)$", rid)
            best = max(best, int(m.group(1))) if m else best
        return best

    def keywords_in(self, text):
        """{record id: the keywords of the table that the text has}. A keyword of ASCII letters and digits matches whole
        words (with or without spaces, hyphens and underscores between its parts), any other where it is written."""
        if not self.open():
            return {}
        s, found = normalize(text), {}
        toks = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"[a-z0-9]+", s)]
        grams = set()
        for i in range(len(toks)):
            word, end = "", toks[i][1]
            for j in range(i, min(i + 4, len(toks))):
                if j > i and not re.fullmatch(r"[\s\-_./+]{0,3}", s[end:toks[j][1]]):
                    break
                word, end = word + toks[j][0], toks[j][2]
                grams.add(word)
        try:
            ks = sorted(grams)
            for i in range(0, len(ks), 500):
                part = ks[i:i + 500]
                for k, rid in self.db.execute("SELECT k, id FROM name WHERE cjk=0 AND kind=? AND k IN (%s)"
                                              % ",".join("?" * len(part)), [KEYWORD] + part):
                    found.setdefault(rid, set()).add(k)
            if not s.isascii():
                flat = re.sub(r"\s+", "", s)
                for k, rid in self.db.execute("SELECT k, id FROM name WHERE cjk=1 AND kind=?", (KEYWORD,)):
                    if k in flat:
                        found.setdefault(rid, set()).add(k)
        except sqlite3.Error:
            return {}
        return found

    def names_in(self, text):
        """[(position, name row)] of the names the text contains, in the order they appear. A name of ASCII letters and
        digits matches whole words written with or without spaces, hyphens and underscores between its parts. A name
        that only occurs inside a longer name the text also has ("mace" in "mace polar") is left out, and so is an
        ordinary word that ends a paper's record name unless the text also has the first author (`backed`)."""
        if not self.open():
            return []
        s = normalize(text)
        found = {}
        for m in DOI.finditer(s):
            found.setdefault(("doi", m.group(0).rstrip(".,;")), m.start())
        for m in ARXIV.finditer(s):
            found.setdefault(("arxiv", m.group(1)), m.start())
        toks = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"[a-z0-9]+", s)]
        grams = {}
        for i in range(len(toks)):
            word, end = "", toks[i][1]
            for j in range(i, min(i + 5, len(toks))):
                if j > i and not re.fullmatch(r"[\s\-_./+]{0,3}", s[end:toks[j][1]]):
                    break
                word, end = word + toks[j][0], toks[j][2]
                if len(word) >= 3:
                    grams.setdefault(word, []).append((toks[i][1], end))
        out, hits = [], []
        cols = "k, kind, id, label, note, target"
        try:
            ks = list(grams)
            for i in range(0, len(ks), 500):
                part = ks[i:i + 500]
                hits += list(self.db.execute("SELECT %s FROM name WHERE cjk=0 AND kind NOT IN ('doi','arxiv','%s') AND k IN (%s)"
                                             % (cols, KEYWORD, ",".join("?" * len(part))), part))
            hits = [row for row in hits if row[1] != WEAK or self.backed(row[3], s)]
            spans = {sp for row in hits for sp in grams[row[0]]}
            for row in hits:
                free = [a for a, b in grams[row[0]]
                        if not any(c <= a and b <= d and d - c > b - a for c, d in spans)]
                if free:
                    out.append((free[0], row))
            for (kind, k), pos in found.items():
                out += [(pos, row) for row in self.db.execute("SELECT %s FROM name WHERE kind=? AND k=?" % cols, (kind, k))]
            if not s.isascii():
                flat = re.sub(r"\s+", "", s)
                for row in self.db.execute("SELECT %s FROM name WHERE cjk=1 AND kind!='%s'" % (cols, KEYWORD)):
                    pos = flat.find(row[0])
                    if pos >= 0:
                        out.append((pos, row))
        except sqlite3.Error:
            return []
        best = {}                                           # one entry per record: where it first appears; a number wins
        for pos, row in sorted(out, key=lambda x: (x[0], -len(x[1][0]))):
            kept = best.get(row[2])
            if kept is None:
                best[row[2]] = (pos, row)
            elif row[1] in ("doi", "arxiv") and kept[1][1] not in ("doi", "arxiv"):
                best[row[2]] = (kept[0], row)
        return [(pos, dict(zip(("key", "kind", "id", "label", "note", "path"), row), kind="paper" if row[1] == WEAK else row[1]))
                for pos, row in sorted(best.values(), key=lambda x: x[0])]

    def search(self, text, projects=None, kinds=("decision", "constraint", "rule"), others=False, limit=10, skip=None,
               floor=0.0, applies_to=None):
        """[(score, matched units, record)] for the records that cover the text's search units best.

        The score is the share of the text's units (weighted by how rare each is in the pool) that the record has.
        `projects` limits the pool to those projects; `others` takes every record outside them instead.
        `skip(record)` leaves a record out (shown already, written by this session, later than a replayed moment).
        `floor` leaves out the records that score below it; with `limit=None` every record above it comes back.
        `applies_to` (project names) leaves out the shared records whose scope (a domain, or `project:<name>`) does not
        reach any of them: a research rule is not a rule of a software project."""
        if not self.open():
            return []
        q = [u for u in dict.fromkeys(units(text)) if len(u) > 1]
        if not q:
            return []
        db, names = self.db, list(projects or [])
        where = "kind IN (%s) AND status IN ('active', 'trial')" % ",".join("?" * len(kinds))
        args = list(kinds)
        if applies_to is not None:
            reach = self.scopes_reaching(applies_to)
            where += (" AND (scope NOT LIKE 'domain:%%' AND scope NOT LIKE 'project:%%' OR scope IN (%s))"
                      % ",".join("?" * len(reach))) if reach else " AND scope NOT LIKE 'domain:%' AND scope NOT LIKE 'project:%'"
            args += reach
        if names:
            where += " AND project %s (%s)" % ("NOT IN" if others else "IN", ",".join("?" * len(names)))
            args += names
        try:
            total = db.execute("SELECT COUNT(*) FROM rec WHERE " + where, args).fetchone()[0]
            if not total:
                return []
            hits, df = {}, {}
            for i in range(0, len(q), 400):
                part = q[i:i + 400]
                sql = ("SELECT term.u, term.n FROM term JOIN rec ON rec.n = term.n WHERE term.u IN (%s) AND %s"
                       % (",".join("?" * len(part)), where))
                for u, n in db.execute(sql, part + args):
                    hits.setdefault(n, []).append(u)
                    df[u] = df.get(u, 0) + 1
            if not hits:
                return []
            idf = {u: math.log(1 + total / df[u]) if u in df else math.log(1 + total) for u in q}
            whole = sum(idf.values())
            ranked = sorted(((sum(idf[u] for u in us) / whole, us, n) for n, us in hits.items()), reverse=True)
            out = []
            for score, us, n in (ranked if limit is None else ranked[:max(limit * 6, 30)]):
                if score < floor:
                    break
                row = db.execute(f"SELECT {REC_FIELDS} FROM rec WHERE n=?", (n,)).fetchone()
                r = self._row(row)
                if skip and skip(r):
                    continue
                out.append((score, sorted(us, key=lambda u: -idf[u]), r))
                if limit is not None and len(out) >= limit:
                    break
            return out
        except sqlite3.Error:
            return []
