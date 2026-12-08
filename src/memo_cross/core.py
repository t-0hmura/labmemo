"""The memory: loads records from the configured sources and the store, and answers the five operations.

Files are re-read when their size, mtime, ctime or inode changes. The disk cache holds reusable directory listings,
parsed records from large files and search term counts keyed by the exact text they were computed from.
"""

from concurrent.futures import ThreadPoolExecutor
import fnmatch
import hashlib
import json
import os
import re
import socket
import tempfile
import threading
import time
import unicodedata

from . import __version__, sources
from .store import KINDS, Store, StoreError, file_name, parse, read_text, sha
from .text import Index, complete_excerpt, merge_term_counts, normalize, rank_skills, snippet, term_counts, units
from .words import load_words
from .i18n import set_language, tx

DEFAULT_CONFIG = os.path.join("~", ".config", "memo-cross", "config.json")
MAX_LIMIT, TEXT_MAX, OUT_MAX = 50, 4000, 12000
SHARED_KINDS = ("rule", "knowledge", "skill")
# kinds that `record` writes into a project's own files (DECISIONS.md, LOG.md, the track), as the harness's bin/record
FILE_KINDS = ("decision", "rejection", "retraction", "done", "log", "incident")
KIND_WEIGHT = {"note": 0.7}         # search score factor by kind: work notes are many and would crowd out decisions
CACHE_VERSION, BIG = 3, 1 << 18     # files of 256 KB or more, and HTML files, keep their parsed records on disk
ACTIVE = ("active",)


class MemoryError_(Exception):
    """An error the model should see (unknown project, ambiguous name, bad id...)."""


def expand(p, base=None):
    """An absolute path: ~ and $VARS expanded, a relative path taken from ``base`` (default: the working directory)."""
    if not p:
        return p
    p = os.path.expanduser(os.path.expandvars(p))
    return os.path.abspath(os.path.join(base, p) if base and not os.path.isabs(p) else p)


def _glob_root(pat):
    """A glob with its wildcard-free leading directories resolved (so it matches real paths through symlinks)."""
    parts = pat.split("/")
    k = next((i for i, x in enumerate(parts) if any(c in x for c in "*?[")), len(parts))
    head = "/".join(parts[:k]) or "/"
    return "/".join([os.path.realpath(head).rstrip("/")] + parts[k:])


def load_config(path=None):
    path = expand(path or os.environ.get("MEMO_CROSS_CONFIG") or DEFAULT_CONFIG)
    if not os.path.exists(path):
        return {"store": "~/.memo-cross", "sources": []}, path
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError(tx("%s: the config must be a JSON object") % path)
    return cfg, path


class Memory:
    def __init__(self, config=None, config_path=None, state_dir=None):
        if config is None:
            config, config_path = load_config(config_path)
        self.config, self.config_path = config, config_path
        self.words = load_words(config)
        set_language(self.words.language)
        base = os.path.dirname(os.path.abspath(config_path)) if config_path and os.path.isfile(config_path) else None
        self.base = base                 # relative paths in the config are taken from the config's directory
        self.store = Store(expand(config.get("store") or "~/.memo-cross", base))
        self.state_dir = expand(state_dir or config.get("state_dir") or
                                os.path.join(os.environ.get("XDG_STATE_HOME") or "~/.local/state", "memo-cross"), base)
        self.exclude = []
        for p in config.get("exclude_paths", []):
            p = expand(p, base)
            self.exclude.append(_glob_root(p) if any(c in p for c in "*?[") else os.path.realpath(p))
        self.hidden_files, self.hidden_roots, self._hidden_lists = set(), set(), []
        self._cache = {}             # (path, reader label) -> (stat, [records])
        self._dirs = {}              # dated directory -> (mtimes, files, report dirs)
        self._terms = {}             # text digest -> {search unit: count}
        self._disk_loaded, self._disk_dirty = False, False
        self._lock = threading.Lock()
        self.problems = []           # what check reports: unreadable store files, duplicate ids, forks...
        self.records, self.projects = {}, {}
        self.index = None
        self._stamp = None

    # --- loading ------------------------------------------------------------------------------------
    def _projects(self):
        """{name: {"root", "records", "aliases", "domains", "layout"}} from the config's sources.  "records" is the dir
        of DECISIONS.md, LOG.md, log/ and ARCHIVE.md: <records_dir>/<name> when the config sets records_dir, else
        the root."""
        out = {}
        for src in self.config.get("sources", []):
            t = src.get("type")
            if t == "harness":
                skip = set(src.get("exclude_projects", []))
                home = expand(src.get("home", "~/harness"), self.base)
                mp = expand(src.get("map") or os.path.join(home, "desk", "projects.tsv"), self.base)
                for name, aliases, root, field in sources.harness_projects(mp, self.words):
                    if name not in skip:
                        out[name] = {"root": expand(root, self.base), "aliases": aliases,
                                     "domains": [field] if field else [], "layout": "harness",
                                     "dated": src.get("dated", True)}
            elif t == "project":
                out[src["name"]] = {"root": expand(src["root"], self.base), "aliases": src.get("aliases", []),
                                    "domains": src.get("domains", []), "layout": src.get("layout", "harness"),
                                    "dated": src.get("dated", True)}
        for name, extra in (self.config.get("projects") or {}).items():      # overrides: extra aliases or domains
            if name in out:
                out[name]["aliases"] = sorted(set(out[name]["aliases"]) | set(extra.get("aliases", [])))
                out[name]["domains"] = sorted(set(out[name]["domains"]) | set(extra.get("domains", [])))
        base = self.config.get("records_dir")
        for name, p in out.items():
            p["records"] = os.path.join(expand(base, self.base), name) if base else p["root"]
        return {n: p for n, p in out.items() if not self._excluded(p["root"])}     # a hidden project is not known

    def _project_files(self, name, p):
        root, rd = p["root"], p["records"]
        out = [(os.path.join(rd, "DECISIONS.md"), "decisions:" + name, lambda f: sources.decisions(name, f, self.words)),
               (os.path.join(rd, "log", "decisions_replaced.md"), "replaced:" + name,
                lambda f: sources.replaced_decisions(name, f, self.words)),
               (os.path.join(root, "AGENTS.md"), "track:" + name, lambda f: sources.track(name, f, self.words)),
               (os.path.join(rd, "LOG.md"), "log:" + name, lambda f: sources.log(name, f)),
               (os.path.join(rd, "ARCHIVE.md"), "archive:" + name, lambda f: sources.archive(name, f))]
        logdir = os.path.join(rd, "log")
        if os.path.isdir(logdir):
            out += [(os.path.join(logdir, f), "log:" + name, lambda f: sources.log(name, f))
                    for f in sorted(os.listdir(logdir)) if len(f) == 10 and f[:4].isdigit() and f.endswith(".md")]
        if p.get("dated", True):
            out += [(f, "dated:" + name, lambda f: sources.dated_note(name, root, f)) for f in self._dated(root)]
        return out

    def _files(self):
        """[(path, reader label, reader)] for every file the sources and the store name."""
        out = []
        for name, p in self.projects.items():
            out += self._project_files(name, p)
        for src in self.config.get("sources", []):
            t = src.get("type")
            if t == "harness" and src.get("shared", True):
                home = expand(src.get("home", "~/harness"), self.base)
                out += [(f, "harness:" + home + (":skill" if os.path.basename(f) == "SKILL.md" else ""), r)
                        for f, r in sources.harness_shared_files(home, src.get("research_domain"), self.words)]
                if src.get("bookshelf", True):
                    shelf = os.path.join(home, "bookshelf")
                    out += [(f, "shelf:%s:%s" % (shelf, tag), r) for f, r, tag in sources.shelf_files(shelf, self.words)]
            elif t == "bookshelf":
                shelf = expand(src["root"], self.base)
                out += [(f, "shelf:%s:%s" % (shelf, tag), r) for f, r, tag in sources.shelf_files(shelf, self.words)]
            elif t == "markdown":
                root, scope = expand(src["root"], self.base), src.get("scope", "global")
                kind, prefix = src.get("kind", "knowledge"), src.get("name") or os.path.basename(root.rstrip("/"))
                for dirpath, dirs, names in os.walk(root):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    for n in sorted(names):
                        if n.endswith(".md"):
                            f = os.path.join(dirpath, n)
                            rel = os.path.relpath(f, root)[:-3].replace(os.sep, "/")
                            out.append((f, "markdown:" + prefix,
                                        lambda f, s=scope, k=kind, px="%s:%s" % (prefix, rel), pj=src.get("project", ""):
                                        sources.markdown_sections(f, s, k, px, pj)))
        out += [(f, "store", self._store_record) for f in self.store.files()]
        return out

    def _dated(self, root):
        """The README and report files of a project's dated directories. Each directory is listed again only when it
        or one of its report directories changed (listing hundreds of directories on a network file system is slow)."""
        out = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for dd in sources.dated_dirs(root):
                if self._excluded(dd, directory=True):
                    continue
                cached = self._dirs.get(dd)
                key = self._dir_key(dd, cached[2] if cached else [])
                if not cached or cached[0] != key:
                    files, reports = sources.dated_files(dd, pool)
                    cached = self._dirs[dd] = (self._dir_key(dd, reports), list(dict.fromkeys(files)), reports)
                    self._disk_dirty = True
                out += cached[1]
        return out

    @staticmethod
    def _dir_key(dd, reports):
        try:
            return tuple(os.stat(d).st_mtime_ns for d in [dd] + reports)
        except OSError:
            return None

    # --- the parse cache on disk: checked against each file's stat, so it cannot go stale ---------------
    def _cache_file(self):
        return os.path.join(self.state_dir, "cache-v%d.json" % CACHE_VERSION)

    def _load_disk(self):
        self._disk_loaded = True
        try:
            legacy = False
            try:
                f = open(self._cache_file(), encoding="utf-8")
            except FileNotFoundError:
                legacy = True
                f = open(os.path.join(self.state_dir, "cache.json"), encoding="utf-8")
            with f:
                data = json.load(f)
            version = data.get("version")
            current = [CACHE_VERSION, __version__, self.words.cache_key]
            # Both formats used the unversioned filename.
            accepted = ([2, *current[1:]], [3, *current[1:]]) if legacy else (current,)
            if version not in accepted:
                return
            for d, (key, files, reports) in data.get("dirs", {}).items():
                self._dirs.setdefault(d, (tuple(key) if key else None, files, reports))
            for k, (st, rs) in data.get("files", {}).items():
                path, label = k.split("\t", 1)
                self._cache.setdefault((path, label), (tuple(st), rs))
            terms = data.get("terms")
            if version == current and data.get("unicode") == unicodedata.unidata_version and isinstance(terms, dict):
                self._terms = terms
            if legacy:
                self._disk_dirty = True       # publish the imported data under the new name on refresh
        except (OSError, ValueError, TypeError, AttributeError):
            pass                                    # no cache, or an unreadable one: parse the files

    def _save_disk(self, files):
        """Keep directory listings, parsed large files and term counts for the visible records."""
        self._disk_dirty = False
        keep = {}
        for path, label in files:
            c = self._cache.get((path, label))
            if c and (c[0][1] >= BIG or path.lower().endswith(".html")) and not self._excluded(path):
                keep["%s\t%s" % (path, label)] = c
        data = {"version": [CACHE_VERSION, __version__, self.words.cache_key], "dirs": self._dirs, "files": keep,
                "unicode": unicodedata.unidata_version, "terms": self._terms}
        tmp = None
        try:
            os.makedirs(self.state_dir, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.state_dir, prefix=".cache.", suffix=".tmp", mode="w",
                                             encoding="utf-8", delete=False) as f:
                tmp = f.name
                f.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
            os.replace(tmp, self._cache_file())
            tmp = None
        except (OSError, TypeError, ValueError):
            pass                                    # the cache is optional
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    def _store_record(self, path):
        """The record of one store file, or a problem when the file cannot be trusted as written by the store."""
        try:
            meta, body = parse(read_text(path))
        except (OSError, ValueError, StoreError) as e:
            return [{"problem": tx("%s: cannot read the store record (%s)") % (path, e)}]
        project, kind, rid = meta.get("project", ""), meta.get("kind", ""), meta.get("id", "")
        folder = os.path.basename(os.path.dirname(path))
        if kind not in KINDS or not rid or os.path.basename(path) != file_name(rid) \
                or folder != (project or "_shared") or not rid.startswith((project or "shared") + ":"):
            return [{"problem": tx("%s: front matter does not match the file (id %r, project %r, kind %r)")
                     % (path, rid, project, kind)}]
        return [{"id": rid, "project": project, "scope": "project" if project else "global", "kind": kind,
                 "status": "candidate" if kind == "rule" else "active", "title": meta.get("title", ""),
                 "text": body.strip(), "date": meta.get("date", ""), "conditions": meta.get("conditions", ""),
                 "source": {"path": path, "line": 1, "end_line": body.count("\n") + 1}, "store": True,
                 "links": {k: meta[k] for k in ("supersedes",) if meta.get(k)},
                 "refs": meta.get("sources") or []}]

    def light(self):
        """A Memory of the projects' own record files only (tracks, DECISIONS.md, LOG.md, log/, ARCHIVE.md): no dated
        notes, shared rules, skills, shelves, markdown sources or store. It keeps its own disk cache, so the full one stays
        whole. decisions, history, lines and related read no more than this."""
        cfg = dict(self.config)
        cfg["sources"] = [dict(s, dated=False, shared=False, bookshelf=False) for s in cfg.get("sources", [])
                          if s.get("type") in ("harness", "project")]
        lm = Memory(cfg, self.config_path, os.path.join(self.state_dir, "light"))
        lm.store = Store(os.path.join(self.state_dir, "light", "no-store"))
        if hasattr(self, "zones_unreadable"):
            lm.zones_unreadable = self.zones_unreadable
        return lm

    def projects_only(self):
        """Read the hidden lists and the projects, not their files: enough for map, which reads the map and the
        knowledge and shelf indexes as it goes."""
        with self._lock:
            self._load_hidden()
            self.projects = self._projects()

    def keyword_paths(self):
        paths = self.config.get("keywords") or []
        return [expand(str(p), self.base) for p in ([paths] if isinstance(paths, str) else paths)]

    def refresh(self, *, search=False):
        """Re-read changed files; rebuild the search index when anything changed."""
        with self._lock:
            return self._refresh(search=search)

    def _refresh(self, *, search=False):
        if not self._disk_loaded:
            self._load_disk()
        self._load_hidden()
        self.projects = self._projects()
        files = self._files()
        stamp = [self._stat(p) for p, _, _ in files] + [self._stat(self.store.reviews_path())]
        stamp += [self._stat(p) for p in self._hidden_lists]
        keyword_paths = self.keyword_paths() if search else []
        index_stamp = (stamp, [self._stat(p) for p in keyword_paths])
        if index_stamp == self._stamp and self.index is not None:
            return False
        recs, problems, visible = {}, [], []
        for (path, label, reader), st in zip(files, stamp):
            if st[1] is None or self._excluded(path):
                if self._cache.pop((path, label), None) is not None and st[1] is not None:
                    self._disk_dirty = True          # a hidden file's text must not stay in the cache
                continue
            visible.append((path, label))
            cached = self._cache.get((path, label))
            if cached and cached[0] == st:
                rs = cached[1]
            else:
                rs = reader(path)
                self._cache[(path, label)] = (st, rs)
                if st[1] >= BIG or path.lower().endswith(".html"):
                    self._disk_dirty = True
            for r in rs:
                if "problem" in r:
                    problems.append(r["problem"])
                elif r["id"] in recs:   # the first wins: a store record cannot take the id of a project record
                    problems.append(tx("%s:%d: duplicate id %s (kept %s:%d)") % (
                        r["source"]["path"], r["source"]["line"], r["id"], recs[r["id"]]["source"]["path"],
                        recs[r["id"]]["source"]["line"]))
                else:
                    recs[r["id"]] = dict(r, links=dict(r.get("links", {})))
        self.problems = problems
        self._apply_store_links(recs)
        self.records = recs
        aliases = self._search_aliases(recs, keyword_paths) if keyword_paths else None
        self.index = self._build_index(recs, aliases)
        self._stamp = index_stamp
        if self._disk_dirty:
            self._save_disk(visible)
        return True

    def _search_aliases(self, recs, paths):
        """Read the keywords for search, including short aliases that do not trigger hooks."""
        from .index import keyword_rows

        aliases = {}
        for path in paths:
            for _, rid, words in keyword_rows(sources.read_lines(path) or []):
                if rid in recs:
                    for alias in words:
                        aliases.setdefault(rid, {}).setdefault(normalize(alias), alias)
        return aliases

    def _build_index(self, recs, aliases=None):
        index, terms = Index(), {}
        aliases = aliases or {}
        for rid, r in recs.items():
            text = "%s\n%s\n%s\n%s" % (r["title"], r["title"], r.get("conditions", ""), r["text"])
            key = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
            counts = terms.get(key, self._terms.get(key))
            extra = term_counts("\n".join(aliases[rid].values())) if rid in aliases else None
            if isinstance(counts, dict):
                try:
                    index.add_counts(rid, merge_term_counts(counts, extra) if extra else counts)
                except TypeError:                      # malformed cached counts
                    pass
                else:
                    terms[key] = counts
                    continue
            counts = terms[key] = term_counts(text)
            index.add_counts(rid, merge_term_counts(counts, extra) if extra else counts)
            self._disk_dirty = True
        if len(terms) != len(self._terms):
            self._disk_dirty = True                   # removed records' terms leave the disk cache
        self._terms = terms
        return index

    @staticmethod
    def _stat(path):
        try:
            s = os.stat(path)
            return (path, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino)
        except (OSError, TypeError):
            return (path, None, None, None, None)

    def _load_hidden(self):
        """The harness's restricted files and roots, read again on every refresh (they change while it runs)."""
        files, roots, lists = set(), set(), []
        for src in self.config.get("sources", []):
            if src.get("type") == "harness" and src.get("restricted", True):
                f, r, ls = sources.harness_restricted(expand(src.get("home", "~/harness"), self.base))
                files |= f
                roots |= r
                lists += ls
        self.hidden_files, self.hidden_roots, self._hidden_lists = files, roots, lists

    def _excluded(self, path, directory=False):
        """Whether a source file is hidden: under exclude_paths (paths or globs) or restricted by the harness. For a
        directory, worker-only roots do not count: their README.md and notes stay readable, file by file."""
        if not (self.exclude or self.hidden_files or not directory and self.hidden_roots):
            return False
        rp = os.path.realpath(path)
        if self.exclude:
            chain = [rp]                    # the file and every directory above it
            while os.path.dirname(chain[-1]) != chain[-1]:
                chain.append(os.path.dirname(chain[-1]))
            for pat in self.exclude:
                if any(c in pat for c in "*?["):
                    if any(fnmatch.fnmatchcase(p, pat) for p in chain):
                        return True
                elif rp == pat or rp.startswith(pat.rstrip("/") + "/"):
                    return True
        if rp in self.hidden_files or os.path.normpath(os.path.abspath(path)) in self.hidden_files:
            return True
        if directory:
            return False
        return any(rp.startswith(root + "/") and not sources.zone_note(os.path.relpath(rp, root))
                   for root in self.hidden_roots)

    def _apply_store_links(self, recs):
        """Supersession between store records, then the owner's reviews, which win: a record the owner made active
        or trial stays so even when an agent's record supersedes it, until the owner reviews it again."""
        successors = {}
        for r in list(recs.values()):
            old = r.get("links", {}).get("supersedes")
            if r.get("store") and old in recs and recs[old].get("store"):
                successors.setdefault(old, []).append(r["id"])
        for old, new in successors.items():
            if len(new) > 1:
                self.problems.append(tx("%s is superseded by several records: %s") % (old, ", ".join(sorted(new))))
            recs[old]["status"] = "superseded"
            recs[old]["links"]["replaced_by"] = sorted(new)[-1]
        for rid, (state, scope, rev, date, note) in self.store.reviews().items():
            r = recs.get(rid)
            if not r or not r.get("store"):
                continue
            current = sha(r["title"] + "\n" + r["text"])
            if rev != current:
                r["status"], r["review"] = "needs-review", {"state": state, "scope": scope, "date": date, "note": note,
                                                            "reason": tx("changed since the review")}
                continue
            r["status"] = state
            if scope != "project":
                r["scope"] = scope            # global, domain:<name> or project:<name>
            r["review"] = {"state": state, "scope": scope, "date": date, "note": note}

    # --- names --------------------------------------------------------------------------------------
    def resolve(self, name):
        """The project a name or alias means. Raises MemoryError_ with the candidates when it is unknown or ambiguous."""
        if name in self.projects:
            return name
        low = normalize(name)
        hits = [p for p, v in self.projects.items() if low in [normalize(a) for a in v["aliases"]] or normalize(p) == low]
        if len(hits) == 1:
            return hits[0]
        if hits:
            e = MemoryError_(tx("%r matches several projects: %s") % (name, ", ".join(sorted(hits))))
            e.candidates = sorted(hits)
            raise e
        near = sorted(p for p in self.projects if low in normalize(p) or normalize(p) in low)
        raise MemoryError_(tx("unknown project %r%s") % (name, (tx(" (did you mean: %s?)") % ", ".join(near)) if near else ""))

    def project_of_path(self, path):
        rp = os.path.realpath(expand(path))
        best = None
        for name, p in self.projects.items():
            root = os.path.realpath(p["root"])
            if rp == root or rp.startswith(root + "/"):
                if best is None or len(root) > len(os.path.realpath(self.projects[best]["root"])):
                    best = name
        if best is None:                            # a file of a project's records kept outside its root
            for name, p in self.projects.items():
                rd = os.path.realpath(p["records"])
                if rp == rd or rp.startswith(rd + "/"):
                    return name
        return best

    def domains_of(self, project):
        return set(self.projects.get(project, {}).get("domains", []))

    # --- views --------------------------------------------------------------------------------------
    def brief(self, r, hits=(), why=None):
        src = r["source"]
        out = {"id": r["id"], "project": r["project"], "scope": r["scope"], "kind": r["kind"], "status": r["status"],
               "title": r["title"], "date": r["date"], "snippet": snippet(r["text"], hits),
               "source": "%s:%d" % (src["path"], src["line"])}
        if "by" in r:
            out["by"] = r["by"]
        if why:
            out["why"] = why
        return out

    # --- the five operations --------------------------------------------------------------------------
    def search(self, query, projects=None, kinds=None, statuses=None, limit=10, cursor=0):
        self.refresh(search=True)
        limit = max(1, min(int(limit or 10), MAX_LIMIT))
        cursor = max(0, int(cursor or 0))
        statuses = set(statuses or ACTIVE)
        names = {self.resolve(p) for p in (projects or [])}
        keys = {rid for rid, r in self.records.items()
                if (not names or self._shared_applies(r, names))
                and (not kinds or r["kind"] in kinds) and r["status"] in statuses}
        if not (query or "").strip():                       # a listing: the matching records in order, no ranking
            if not names and not kinds:
                raise MemoryError_(tx("an empty query lists records: give projects or kinds"))
            order = sorted(keys, key=lambda k: _order_key(self.records[k]))
            page = order[cursor:cursor + limit]
            out = {"results": [self.brief(self.records[k]) for k in page], "total": len(order)}
            if cursor + limit < len(order):
                out["next_cursor"] = cursor + limit
            return out
        exact = [rid for rid in keys if normalize(rid) == normalize(query.strip())]
        ranked = sorted(((s * KIND_WEIGHT.get(self.records[k]["kind"], 1.0), k, m) for s, k, m in self.index.search(query, keys)
                         if k not in exact), key=lambda h: (-h[0], h[1]))
        hits = [(9e9, rid, []) for rid in exact] + ranked
        page = hits[cursor:cursor + limit]
        results = [self.brief(self.records[rid], m, why=self._why(rid, m)) for _, rid, m in page]
        out = {"results": results, "total": len(hits)}
        if cursor + limit < len(hits):
            out["next_cursor"] = cursor + limit
        if not hits and not names:
            out["note"] = tx("no record matched; try other words, or fewer of them")
        return out

    def _shared_applies(self, r, names):
        """Whether a record's scope reaches any of the projects ``names`` (its own project always does)."""
        scope = r["scope"]
        if r["project"] in names or scope == "global":
            return True
        if scope.startswith("domain:"):
            return any(scope[7:] in self.domains_of(n) for n in names)
        if scope.startswith("project:"):
            return scope[8:] in names
        return False

    def _why(self, rid, matched):
        if not matched:
            return tx("the id matched")
        return tx("matched: ") + ", ".join(matched[:6])

    def recall(self, project=None, path=None, task="", command=""):
        """What applies to the work at hand: the project's state and constraints, and the shared rules and
        project decisions that match the task, command or path, and the skills that match the task.
        Other projects are only counted."""
        self.refresh()
        name = self.resolve(project) if project else (self.project_of_path(path) if path else None)
        if not name:
            raise MemoryError_(tx("name a project (or give a path inside one); known projects: %s")
                               % ", ".join(sorted(self.projects)))
        mine = [r for r in self.records.values() if r["project"] == name]
        state = [self.brief(r) for r in mine if r["kind"] in ("state", "todo") and r["status"] == "active"]
        constraints = [self.brief(r) for r in mine if r["kind"] == "constraint" and r["status"] == "active"]
        work = " ".join(x for x in (task, command, os.path.basename(path or "")) if x)
        skills = (r for r in self.records.values() if r["kind"] == "skill" and r["status"] in ("active", "trial")
                  and self._shared_applies(r, {name}))
        out = {"project": name, "domains": sorted(self.domains_of(name)), "state": state, "constraints": constraints,
               "skills": [self.brief(r, hits, why=self._why(r["id"], hits) if hits else None)
                          for _, r, hits in rank_skills(task, skills)[:3]]}
        if work.strip():
            shared = {rid for rid, r in self.records.items() if r["kind"] in SHARED_KINDS and r["kind"] != "skill"
                      and r["status"] in ("active", "trial") and self._shared_applies(r, {name})}
            out["rules"] = [self.brief(self.records[rid], m, why=self._why(rid, m))
                            for _, rid, m in self.index.search(work, shared, min_units=2)[:6]]
            decided = {r["id"] for r in mine if r["kind"] in ("decision", "rejection", "knowhow", "incident")
                       and r["status"] == "active"}
            out["decisions"] = [self.brief(self.records[rid], m, why=self._why(rid, m))
                                for _, rid, m in self.index.search(work, decided)[:6]]
            others = {r["id"] for r in self.records.values() if r["project"] and r["project"] != name and r["status"] == "active"}
            n = len(self.index.search(work, others))
            if n:
                out["elsewhere"] = tx("%d records in other projects also match; call search without projects to see them") % n
        out = self._cap(out, count_notice=True)
        self._fit_recall_excerpts(out, work)
        return out

    def _fit_recall_excerpts(self, out, work):
        """Use the remaining response budget without displacing the selected records."""
        room = OUT_MAX - len(json.dumps(out, ensure_ascii=False))
        hits = set(units(work))
        items = [r for key in ("constraints", "decisions", "rules", "state") for r in out.get(key, [])]
        for item in sorted(items, key=lambda r: r["kind"] not in ("decision", "rule", "constraint")):
            old = item["snippet"]
            if not old.startswith("…") and not old.endswith("…"):
                continue
            old_size = len(json.dumps(old, ensure_ascii=False))
            record = self.records[item["id"]]
            matched = set() if item["kind"] == "constraint" else hits
            excerpt = complete_excerpt(record["text"], matched, old_size + room, decision=item["kind"] == "decision")
            if excerpt is not None:
                item["snippet"] = excerpt
                room += old_size - len(json.dumps(excerpt, ensure_ascii=False))

    def read(self, ids, history=False, offset=0):
        """The current text of each record (TEXT_MAX characters from ``offset``), with its revision and replacement chain."""
        self.refresh()
        offset = max(0, int(offset or 0))
        out, missing = [], []
        for rid in ids:
            r = self.records.get(rid)
            if r is None:
                missing.append(rid)
                continue
            item = dict(self.brief(r), text=r["text"][offset:offset + TEXT_MAX],
                        revision=sha(r["title"] + "\n" + r["text"]))
            if len(r["text"]) > offset + TEXT_MAX:
                item["next_offset"] = offset + TEXT_MAX
            if r.get("conditions"):
                item["conditions"] = r["conditions"]
            if r.get("refs"):
                item["refs"] = r["refs"]
            if r.get("review"):
                item["review"] = r["review"]
            if r.get("links"):
                item["links"] = r["links"]
            if history:
                item["history"] = self._history(rid)
            out.append(item)
        res = {"records": out}
        if missing:
            res["missing"] = missing
            res["note"] = tx("unknown ids (or hidden by the configuration): %s") % ", ".join(missing)
        return self._cap(res)

    def _history(self, rid):
        chain, seen, cur = [], set(), rid
        while cur and cur not in seen:                 # forward: what replaced this one
            seen.add(cur)
            r = self.records.get(cur)
            if not r:
                chain.append({"id": cur, "status": "unknown"})
                break
            chain.append({"id": cur, "status": r["status"], "date": r["date"], "title": r["title"]})
            cur = r.get("links", {}).get("replaced_by")
        before = [{"id": x["id"], "status": x["status"], "date": x["date"]} for x in self.records.values()
                  if x.get("links", {}).get("replaced_by") == rid]
        return {"replaces": before, "chain": chain}

    def record(self, project, kind, title, body, conditions="", sources_=None, supersedes="", key="", **extra):
        """Write a record: a project's decision, rejection, retraction, done to-do, log entry or incident into that
        project's own files (``write_file``); know-how, a rule proposal or a note (and anything without a project)
        into the store, with up to three related active records of other projects."""
        if project and kind in FILE_KINDS and self.config.get("write_project_files", True):
            return self.write_file(project, kind, title, body, key=key, **extra)
        if kind not in KINDS:
            raise MemoryError_(tx("kind %s writes into a project's files, which write_project_files turns off" if project
                                  else "kind %s writes into a project's files: name the project") % kind
                               if kind in FILE_KINDS else tx("unknown kind %s") % kind)
        self.refresh()
        name = self.resolve(project) if project else ""
        if supersedes and supersedes not in self.records:
            raise MemoryError_(tx("supersedes: unknown id %s") % supersedes)
        if supersedes and not self.records[supersedes].get("store"):
            raise MemoryError_(tx("supersedes: %s is in a project file, not in the memo-cross store; record the change in that "
                               "project's own decision log instead") % supersedes)
        try:
            rid, path, created = self.store.write(name, kind, title, body, conditions, sources_ or [], supersedes, key)
        except StoreError as e:
            raise MemoryError_(str(e))
        self.refresh()
        others = {r["id"] for r in self.records.values() if r["project"] and r["project"] != name
                  and r["status"] == "active" and r["kind"] in ("decision", "constraint", "knowhow", "incident")}
        related = [self.brief(self.records[k], m, why=self._why(k, m))
                   for _, k, m in self.index.search(title + "\n" + conditions + "\n" + body, others)[:3]]
        out = {"id": rid, "path": path, "created": created}
        if related:
            out["related_elsewhere"] = related
            out["note"] = tx("read a related record before reusing it; reusing is your decision, not automatic")
        return out

    def record_from(self, a):
        """`record` from a mapping of its arguments (the command line's `note` and a program's own call)."""
        return self.record(a.get("project", ""), a["kind"], a.get("title", ""), a.get("body", ""), a.get("conditions", ""),
                           a.get("sources"), a.get("supersedes", ""), a.get("key", ""), words=a.get("words", ""),
                           topic=a.get("topic"), replaces=a.get("replaces"), corrects=a.get("corrects"), ids=a.get("ids"),
                           number=a.get("number"), affects=a.get("affects", ""))

    def write_file(self, project, kind, title="", body="", words="", topic=None, replaces=None, corrects=None, ids=None,
                   number=None, affects="", key="", session=None):
        """Write into a project's own files as the harness's bin/record does (writer.Writer): under the lock that
        bin/record and the LOG rotation also take, re-reading each file just before replacing it. With ``key``, a
        retry returns what the first call wrote."""
        from . import writer
        title, body = (title or "").strip(), (body or "").strip()
        w = writer.Writer(self)
        marker = None
        if key:
            try:
                _, d = w.project_dir(project)
            except writer.WriteError as e:
                raise MemoryError_(str(e))
            what = json.dumps([kind, os.path.realpath(d), title, body, words, topic, replaces, corrects, ids, number,
                               affects], ensure_ascii=False, default=str)
            marker = self._claim_key(os.path.realpath(d), key, sha(what))
            if marker[1] is not None:
                return dict(marker[1], created=False)
        try:
            if kind == "decision":
                text = self.words.decision_body_format % (title, body) if title and body and body != title else (title or body)
                res = w.decide(project, text, words, topic=topic, replaces=replaces or None, corrects=corrects or None,
                               session=session)
            elif kind == "rejection":
                res = w.reject(project, title, body, session=session)
            elif kind == "retraction":
                res = w.retract(project, ",".join(ids or []), body or title, session=session)
            elif kind == "done":
                res = w.done(project, number, session=session)
            elif kind == "log":
                res = w.log(project, title, _lines(body), session=session)
            else:
                m = re.match(r"none(?:\s*[:：]\s*|\s*$)", affects.strip())      # "none: why"; "none found…" is a result
                res = w.incident(project, title, _lines(body), "none" if m else affects,
                                 affects.strip()[m.end():].strip() if m else None, session=session)
        except BaseException as e:                     # nothing was written: a retry with the key may write
            if marker:
                self._release_key(marker[0])
            if isinstance(e, writer.WriteError):
                raise MemoryError_(str(e))
            raise
        out = {"path": res.get("path"), "written": res.get("written", []), "created": True}
        if res.get("id"):
            out["id"] = res["id"]
        for k in ("shown", "moved", "warnings"):
            if res.get(k):
                out[k] = res[k]
        try:                                           # the lines are written: the key keeps them whatever happens next
            self.refresh()
            found = self._ids_of(res.get("path"), res.get("written", []))
            if found and "id" not in out:
                out["id"] = found[0]
        except Exception as e:
            out.setdefault("warnings", []).append(tx("written, but the files could not be read again: %s") % e)
        if marker:
            self._finish_key(marker[0], marker[2], out)
        if res.get("related"):
            out["related_elsewhere"] = res["related"]
            out["note"] = tx("read a related record before reusing it; reusing is your decision, not automatic")
        return out

    def _ids_of(self, path, written):
        """The ids of the records read from ``path`` whose first line is one of the lines just written."""
        if not path:
            return []
        rp = os.path.realpath(path)
        heads = {w.strip() for w in written if w.strip()}
        out = []
        for rid, r in self.records.items():
            if os.path.realpath(r["source"]["path"]) == rp:
                line = (sources.read_lines(path) or [""])[r["source"]["line"] - 1:r["source"]["line"]]
                if line and line[0].strip() in heads:
                    out.append(rid)
        return out

    KEY_STALE = 120          # seconds after which an unfinished claim of a key counts as abandoned (LOCK_WAIT is 60)

    def _claim_key(self, root, key, what):
        """(marker path, result written before or None, what). The marker is claimed with O_EXCL, so of two processes
        retrying with one key only one writes; the other waits for its result. A key reused for other content is
        refused, as the store refuses it; a claim whose process is gone (same host) or older than KEY_STALE is taken
        over."""
        path = os.path.join(self.store.root, ".file-keys", sha("%s\n%s" % (root, key)))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mine = json.dumps({"what": what, "host": socket.gethostname(), "pid": os.getpid(), "time": time.time()})
        for _ in range(100):
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(mine)
                return path, None, what
            except FileExistsError:
                pass
            try:
                with open(path, encoding="utf-8") as f:
                    m = json.loads(f.read() or "{}")
            except (OSError, ValueError):
                m = {}
            if m.get("what") not in (None, what):
                raise MemoryError_(tx("key %r was already used for other content; use a new key for a new record") % key)
            if "result" in m:
                return path, m["result"], what
            if m and "what" not in m:                  # a marker of an earlier version: the result itself
                return path, m, what
            gone = m.get("host") == socket.gethostname() and m.get("pid") and not _alive(m["pid"])
            if gone or time.time() - m.get("time", time.time()) > self.KEY_STALE:
                self._release_key(path)
                continue
            time.sleep(0.1)
        raise MemoryError_(tx("key %r: another call with this key has not finished; try again") % key)

    @staticmethod
    def _finish_key(path, what, result):
        """Keep what was written (not the related records of other projects, which a later call may not see)."""
        tmp = path + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"what": what, "result": result}, f, ensure_ascii=False)
        os.replace(tmp, path)

    @staticmethod
    def _release_key(path):
        try:
            os.remove(path)
        except OSError:
            pass

    def _cap(self, out, *, count_notice=False):
        """Keep a result under OUT_MAX characters by dropping list items from the end, and say so."""
        text = json.dumps(out, ensure_ascii=False)
        dropped = 0
        notice = tx("%d items left out to stay under %d characters; ask for fewer or read by id")
        while len(text) > OUT_MAX:
            lists = [k for k, v in out.items() if isinstance(v, list) and v]
            if not lists:
                break
            k = max(lists, key=lambda k: len(json.dumps(out[k], ensure_ascii=False)))
            out[k].pop()
            dropped += 1
            if count_notice:
                out["truncated"] = notice % (dropped, OUT_MAX)
            text = json.dumps(out, ensure_ascii=False)
        if dropped and not count_notice:
            out["truncated"] = notice % (dropped, OUT_MAX)
        return out


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except (OSError, ValueError):
        return True


def _lines(body):
    """The lines of a log entry from a body: one per line, without list markers."""
    out = []
    for line in (body or "").split("\n"):
        line = line.strip()
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        if line:
            out.append(line)
    return out


def _order_key(r):
    """Listing order: by project, then decisions by number, then by date and id."""
    m = re.match(r"^(.*):D(\d+)$", r["id"])
    return (r["project"], 0 if m else 1, int(m.group(2)) if m else 0, r["date"], r["id"])
