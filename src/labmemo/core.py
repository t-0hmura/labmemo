"""The memory: loads records from the configured sources and the store, and answers the five operations.

Files are re-read when their size, mtime, ctime or inode changes. The disk cache holds reusable directory listings,
parsed records and search term counts keyed by the exact text they were computed from.
"""

import fnmatch
import hashlib
import json
import os
import re
import tempfile
import threading
import unicodedata

from . import __version__, sources
from .store import KINDS, Store, StoreError, file_name, parse, read_text, sha
from .text import Index, merge_term_counts, normalize, search_key, snippet, term_counts
from .words import load_words
from .i18n import set_language, tx

DEFAULT_CONFIG = os.path.join("~", ".config", "labmemo", "config.json")
MAX_LIMIT, TEXT_MAX, OUT_MAX = 50, 4000, 12000
SHARED_KINDS = ("rule", "knowledge", "skill")
# kinds that `record` writes into a project's own files (DECISIONS.md, LOG.md, the track), as the harness's bin/record
FILE_KINDS = ("decision", "rejection", "retraction", "done", "log", "incident")
KIND_WEIGHT = {"note": 0.7}         # search score factor by kind: work notes are many and would crowd out decisions
CACHE_VERSION, BIG = 6, 1 << 18     # before the first search, keep only large files and HTML on disk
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


def read_config(path=None):
    """(the configuration file as it is written, its path)."""
    path = expand(path or os.environ.get("LABMEMO_CONFIG") or DEFAULT_CONFIG)
    if not os.path.exists(path):
        return {"store": "~/.labmemo", "sources": []}, path
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError(tx("%s: the config must be a JSON object") % path)
    return cfg, path


def load_config(path=None, space=None, directory=None):
    """(configuration, its path) for the space of a name, else of a directory, else the person's own (spaces.py). Without
    "spaces" in the file this is the file."""
    cfg, path = read_config(path)
    if not cfg.get("spaces"):
        if space:
            from . import spaces
            spaces.pick(cfg, path, space)                # an unknown name is an error, not silently the person's own
        return cfg, path
    from . import spaces
    return spaces.view(cfg, path, spaces.pick(cfg, path, space, directory))


class Memory:
    def __init__(self, config=None, config_path=None, state_dir=None, cache_dir=None):
        if config is None:
            config, config_path = load_config(config_path)
        self.config, self.config_path = config, config_path
        self.words = load_words(config)
        set_language(self.words.language)
        base = os.path.dirname(os.path.abspath(config_path)) if config_path and os.path.isfile(config_path) else None
        self.base = base                 # relative paths in the config are taken from the config's directory
        shared_space = bool((config.get("_space") or {}).get("root"))
        self.store = Store(expand(config.get("store") or "~/.labmemo", base), shared=shared_space)
        self.extra_stores = [Store(expand(p, base), shared_only=True) for p in config.get("_extra_stores") or []]
        self.state_dir = expand(state_dir or config.get("state_dir") or
                                os.path.join(os.environ.get("XDG_STATE_HOME") or "~/.local/state", "labmemo"), base)
        env_cache = os.environ.get("LABMEMO_CACHE_DIR")
        if cache_dir:
            self.cache_dir, self._explicit_cache_dir = expand(cache_dir, base), True
        elif state_dir is not None:
            self.cache_dir, self._explicit_cache_dir = self.state_dir, False
        elif env_cache:
            inner = config["_space"]["name"] if (config.get("_space") or {}).get("root") else ""
            self.cache_dir, self._explicit_cache_dir = os.path.join(expand(env_cache), *(["spaces", inner] if inner else [])), True
        elif config.get("cache_dir"):
            self.cache_dir, self._explicit_cache_dir = expand(config.get("cache_dir"), base), True
        else:
            self.cache_dir, self._explicit_cache_dir = self.state_dir, False
        self.exclude = []
        for p in config.get("exclude_paths", []):
            p = expand(p, base)
            self.exclude.append(_glob_root(p) if any(c in p for c in "*?[") else os.path.realpath(p))
        self.space_exclude = [os.path.realpath(expand(p, base)) for p in config.get("_space_excludes") or []]
        self.space_allow = [os.path.realpath(expand(p, base)) for p in config.get("_space_allows") or []]
        self.hidden_files, self.hidden_roots, self._hidden_lists = set(), set(), []
        self._only_projects = None   # set by light(project=...) to read one project's files without pruning others
        self._cache = {}             # (path, reader label) -> (stat, [records])
        self._dirs = {}              # dated directory -> (mtimes, files, report dirs)
        self._terms = None           # text digest -> {search unit: count} (flat fallback)
        self._terms_by_file = None   # entry hash -> {text digest: {search unit: count}}
        self._disk_files = set()     # entry hashes present in cache-v<N>/files
        self._disk_terms = set()     # entry hashes present in cache-v<N>/terms
        self._dirty_files = set()    # (path, reader label) entries to write on save
        self._removed_hashes = set() # entry hashes to unlink from files/ and terms/
        self._record_hash = {}       # record id -> entry hash of the source file that yielded it
        self._meta_dirty = False
        self._disk_loaded, self._disk_dirty = False, False
        self._cache_all = False
        self._lock = threading.Lock()
        self.problems = []           # what check reports: unreadable store files, duplicate ids, forks...
        self.records, self.projects = {}, {}
        self._index, self._index_of = None, None
        self._stamp = None

    # --- loading ------------------------------------------------------------------------------------
    def _projects(self, *, strict=False):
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
                for name, aliases, root, field in sources.harness_projects(mp, self.words, strict=strict):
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
            for f in sorted(os.listdir(logdir)):
                if re.fullmatch(r"[0-9]{4}-[0-9]{2}\.md", f):
                    out.append((os.path.join(logdir, f), "log:monthly:" + name,
                                lambda f: sources.log(name, f, monthly_words=self.words)))
                elif len(f) == 10 and f[:4].isdigit() and f.endswith(".md"):
                    out.append((os.path.join(logdir, f), "log:" + name, lambda f: sources.log(name, f)))
        if p.get("dated", True):
            out += [(f, "dated:" + name, lambda f: sources.dated_note(name, root, f)) for f in self._dated(root)]
        return out

    def _files(self):
        """[(path, reader label, reader)] for every file the sources and the store name."""
        if self._only_projects is not None:
            out = []
            for name in sorted(self._only_projects):
                if name in self.projects:
                    out += self._project_files(name, self.projects[name])
            return out
        out = []
        for name, p in self.projects.items():
            out += self._project_files(name, p)
        for src in self.config.get("sources", []):
            t = src.get("type")
            if t == "harness" and src.get("shared", True):
                home = expand(src.get("home", "~/harness"), self.base)
                label = "harness:" + home + ":" + str(src.get("research_domain"))
                out += [(f, label + (":skill" if os.path.basename(f) == "SKILL.md" else ""), r)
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
                            label = "markdown:" + repr((prefix, rel, scope, kind, src.get("project", "")))
                            out.append((f, label,
                                        lambda f, s=scope, k=kind, px="%s:%s" % (prefix, rel), pj=src.get("project", ""):
                                        sources.markdown_sections(f, s, k, px, pj)))
        for cp in self.config.get("_extra_core_rules") or []:
            f = expand(cp, self.base)
            if os.path.isfile(f):
                out.append((f, "extra_rules:global:" + f,
                            lambda f: sources.markdown_sections(f, "global", "rule", "rules:" + os.path.basename(f), "")))
        for dom, dfs in sorted((self.config.get("_extra_domain_rules") or {}).items()):
            for df in (dfs if isinstance(dfs, list) else [dfs]):
                f = expand(df, self.base)
                if os.path.isfile(f):
                    out.append((f, "extra_rules:%s:%s" % (dom, f),
                                lambda f, d=dom: sources.markdown_sections(f, "domain:" + d, "rule", "rules:" + d, "")))
        out += [(f, "store", self._store_record) for f in self.store.files()]
        for st in self.extra_stores:
            out += [(f, "store:" + st.root, self._store_record) for f in st.files()]
        return out

    def _dated(self, root):
        """The README and report files of a project's dated directories. Each directory is listed again only when it
        or one of its report directories changed (listing hundreds of directories on a network file system is slow)."""
        from concurrent.futures import ThreadPoolExecutor   # imported here: it costs ~0.3 s and only this method needs it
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
                    self._meta_dirty = self._disk_dirty = True
                out += cached[1]
        return out

    def _dir_key(self, dd, reports):
        return tuple(v for d in [dd] + reports for v in self._stat(d)[2:])

    # --- the parse cache on disk: checked against each file's stat, so it cannot go stale ---------------
    @staticmethod
    def _entry_hash(path, label):
        return hashlib.sha256(("%s\t%s" % (path, label)).encode("utf-8", "surrogatepass")).hexdigest()[:24]

    def _cache_meta(self):
        return [CACHE_VERSION, __version__, self.words.cache_key]

    def _cache_file(self):
        return os.path.join(self.cache_dir, "cache-v%d.json" % CACHE_VERSION)

    def _cache_root(self):
        return os.path.join(self.cache_dir, "cache-v%d" % CACHE_VERSION)

    def _files_cache_dir(self):
        return os.path.join(self._cache_root(), "files")

    def _terms_cache_dir(self):
        return os.path.join(self._cache_root(), "terms")

    def _terms_file(self):
        return self._terms_cache_dir()

    def _load_one_file(self, path, label):
        h = self._entry_hash(path, label)
        fp = os.path.join(self._files_cache_dir(), h + ".json")
        try:
            with open(fp, "rb") as f:
                item = json.loads(f.read())
            if (item.get("v") == self._cache_meta() and item.get("u") == unicodedata.unidata_version
                    and item.get("key") == [path, label] and isinstance(item.get("rs"), list)):
                val = (tuple(item["st"]), item["rs"])
                self._cache[(path, label)] = val
                self._disk_files.add(h)
                return val
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        return None

    def _load_disk(self):
        self._disk_loaded = True
        current = self._cache_meta()
        try:
            legacy = False
            try:
                with open(self._cache_file(), "rb") as f:
                    data = json.loads(f.read())
            except FileNotFoundError:
                legacy = True
                with open(os.path.join(self.state_dir, "cache.json"), "rb") as f:
                    data = json.loads(f.read())
            version = data.get("version")
            accepted = ([2, *current[1:]], [3, *current[1:]]) if legacy else (current,)
            if version not in accepted:
                return
            if not legacy and data.get("unicode") != unicodedata.unidata_version:
                return
            self._cache_all = bool(data.get("all_files", False))
            for d, (key, files, reports) in data.get("dirs", {}).items():
                self._dirs.setdefault(d, (tuple(key) if key else None, files, reports))
            for k, (st, rs) in data.get("files", {}).items():
                path, label = k.split("\t", 1)
                self._cache.setdefault((path, label), (tuple(st), rs))
            if legacy:
                self._meta_dirty = self._disk_dirty = True
                for (path, label), (st, _) in self._cache.items():
                    if self._keep_parsed(path, st):
                        self._dirty_files.add((path, label))
                return
        except (OSError, ValueError, TypeError, AttributeError):
            self._meta_dirty = True
            return                                  # no cache, or an unreadable one: parse the files
        if self._only_projects is not None:
            return                                  # single-project reads load only their own entries on demand
        fdir = self._files_cache_dir()
        try:
            entries = list(os.scandir(fdir))
        except OSError:
            return
        uni = unicodedata.unidata_version
        for entry in entries:
            name = entry.name
            if not name.endswith(".json") or name.startswith("."):
                continue
            h = name[:-5]
            try:
                with open(entry.path, "rb") as f:
                    item = json.loads(f.read())
                k = item.get("key")
                if (item.get("v") == current and item.get("u") == uni and isinstance(k, list) and len(k) == 2
                        and isinstance(item.get("st"), list) and isinstance(item.get("rs"), list)):
                    if self._entry_hash(k[0], k[1]) == h:
                        self._cache.setdefault((k[0], k[1]), (tuple(item["st"]), item["rs"]))
                        self._disk_files.add(h)
                        continue
            except (OSError, ValueError, TypeError, AttributeError):
                pass
            self._removed_hashes.add(h)
            self._disk_dirty = True

    def _load_terms(self):
        """The term counts of the records, kept in one file per source file: only a search reads them."""
        if self._terms_by_file is not None:
            return self._terms_by_file
        self._terms_by_file = {}
        tdir = self._terms_cache_dir()
        try:
            entries = list(os.scandir(tdir))
        except OSError:
            return self._terms_by_file
        current, uni = self._cache_meta(), unicodedata.unidata_version
        for entry in entries:
            name = entry.name
            if not name.endswith(".json") or name.startswith("."):
                continue
            h = name[:-5]
            try:
                with open(entry.path, "rb") as f:
                    data = json.loads(f.read())
                if (data.get("v") == current and data.get("u") == uni and isinstance(data.get("terms"), dict)):
                    self._terms_by_file[h] = data["terms"]
                    self._disk_terms.add(h)
                    continue
            except (OSError, ValueError, TypeError, AttributeError):
                pass
            try:
                os.unlink(entry.path)
            except OSError:
                pass
        return self._terms_by_file

    def _save_terms(self, dirty_hashes, active_hashes):
        tdir = self._terms_cache_dir()
        meta, uni = self._cache_meta(), unicodedata.unidata_version
        for h in dirty_hashes:
            terms = (self._terms_by_file or {}).get(h)
            if terms:
                self._write_json(os.path.join(tdir, h + ".json"), {"v": meta, "u": uni, "terms": terms})
                self._disk_terms.add(h)
            else:
                self._unlink(os.path.join(tdir, h + ".json"))
                self._disk_terms.discard(h)
        if self._only_projects is None:
            for h in list(self._disk_terms - active_hashes):
                self._unlink(os.path.join(tdir, h + ".json"))
                self._disk_terms.discard(h)
                if self._terms_by_file is not None:
                    self._terms_by_file.pop(h, None)

    def _keep_parsed(self, path, st):
        return self._cache_all or st[1] >= BIG or path.lower().endswith(".html")

    @staticmethod
    def _unlink(path):
        try:
            os.unlink(path)
        except OSError:
            pass

    def _save_disk(self):
        """Write only the directory manifest (when changed) and the parsed records of changed files."""
        self._disk_dirty = False
        meta, uni = self._cache_meta(), unicodedata.unidata_version
        fdir, tdir = self._files_cache_dir(), self._terms_cache_dir()
        if self._meta_dirty or not os.path.isfile(self._cache_file()):
            self._meta_dirty = False
            self._write_json(self._cache_file(), {"version": meta, "dirs": self._dirs, "all_files": self._cache_all,
                                                  "unicode": uni})
        for key in list(self._dirty_files):
            c = self._cache.get(key)
            h = self._entry_hash(key[0], key[1])
            if c is not None and self._keep_parsed(key[0], c[0]):
                self._write_json(os.path.join(fdir, h + ".json"),
                                 {"v": meta, "u": uni, "key": [key[0], key[1]], "st": list(c[0]), "rs": c[1]})
                self._disk_files.add(h)
            else:
                self._removed_hashes.add(h)
        self._dirty_files.clear()
        for h in list(self._removed_hashes):
            self._unlink(os.path.join(fdir, h + ".json"))
            self._unlink(os.path.join(tdir, h + ".json"))
            self._disk_files.discard(h)
            self._disk_terms.discard(h)
            if self._terms_by_file is not None:
                self._terms_by_file.pop(h, None)
        self._removed_hashes.clear()
        for base_dir in dict.fromkeys((self.cache_dir, self.state_dir)):
            for old in ("%s-v%d.json" % (n, v) for n in ("cache", "terms") for v in range(2, CACHE_VERSION)):
                self._unlink(os.path.join(base_dir, old))

    def _write_json(self, path, data):
        """Write one file of the cache, or leave the file as it is: the cache is optional."""
        tmp = None
        parent = os.path.dirname(path)
        try:
            os.makedirs(parent, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=parent, prefix=".cache.", suffix=".tmp", mode="w",
                                             encoding="utf-8", delete=False) as f:
                tmp = f.name
                f.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
            os.replace(tmp, path)
            tmp = None
        except (OSError, TypeError, ValueError):
            pass
        finally:
            if tmp is not None:
                self._unlink(tmp)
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
                 "refs": meta.get("sources") or [],
                 **({"by": sources.decision_by(body, self.words)} if kind == "decision" else {})}]

    def light(self, project=None):
        """A Memory of the projects' own record files only (tracks, DECISIONS.md, LOG.md, log/, ARCHIVE.md): no dated
        notes, shared rules, skills, shelves, markdown sources or store. It keeps its own disk cache, so the full one stays
        whole. decisions, history, lines and related read no more than this; with ``project``, only that project's files."""
        cfg = dict(self.config)
        cfg["sources"] = [dict(s, dated=False, shared=False, bookshelf=False) for s in cfg.get("sources", [])
                          if s.get("type") in ("harness", "project")]
        lm = Memory(cfg, self.config_path, os.path.join(self.state_dir, "light"),
                    cache_dir=os.path.join(self.cache_dir, "light"))
        lm._explicit_cache_dir = self._explicit_cache_dir
        lm.store = Store(os.path.join(self.cache_dir, "light", "no-store"))
        lm.extra_stores = []
        if hasattr(self, "zones_unreadable"):
            lm.zones_unreadable = self.zones_unreadable
        if project is not None:
            lm.projects_only()
            try:
                lm._only_projects = {lm.resolve(project)}
            except MemoryError_:
                pass
        return lm

    def projects_only(self):
        """Read the hidden lists and the projects, not their files: enough for map, which reads the map and the
        knowledge and shelf indexes as it goes."""
        with self._lock:
            self._load_hidden()
            self.projects = self._projects()

    def keyword_paths(self, *, writable_only=False):
        paths = self.config.get("keywords") or []
        own = [expand(str(p), self.base) for p in ([paths] if isinstance(paths, str) else paths)]
        if writable_only:
            return own
        extra = [expand(str(p), self.base) for p in (self.config.get("_extra_keywords") or [])]
        return list(dict.fromkeys(own + extra))

    def refresh(self, *, search=False):
        """Re-read changed files; rebuild the search index when anything changed."""
        with self._lock:
            return self._refresh(search=search)

    def _refresh(self, *, search=False):
        if not self._disk_loaded:
            self._load_disk()
        became_all = False
        if search and not self._cache_all:
            self._cache_all = self._meta_dirty = self._disk_dirty = became_all = True
        self._load_hidden()
        self.projects = self._projects()
        files = self._files()
        stamp = [self._stat(p) for p, _, _ in files] + [self._stat(st.reviews_path()) for st in [self.store] + self.extra_stores]
        stamp += [self._stat(p) for p in self._hidden_lists]
        keyword_paths = self.keyword_paths() if search else []
        index_stamp = (stamp, [label for _, label, _ in files], search, [self._stat(p) for p in keyword_paths])
        if index_stamp == self._stamp and self._index_of is not None:
            return False
        recs, problems, visible, rec_hashes = {}, [], set(), {}
        for (path, label, reader), st in zip(files, stamp):
            if st[1] is None or self._excluded(path):
                continue
            visible.add((path, label))
            h = self._entry_hash(path, label)
            cached = self._cache.get((path, label))
            if cached is None and self._only_projects is not None:
                cached = self._load_one_file(path, label)
            if cached and cached[0] == st:
                rs = cached[1]
                if became_all and h not in self._disk_files and self._keep_parsed(path, st):
                    self._dirty_files.add((path, label))
                    self._disk_dirty = True
            else:
                rs = reader(path)
                st2 = self._stat(path)
                if st2 != st and st2[1] is not None:
                    rs = reader(path)
                    st = st2 if self._stat(path) == st2 else None
                if st is not None and st2 == st:
                    self._cache[(path, label)] = (st, rs)
                    if self._keep_parsed(path, st):
                        self._dirty_files.add((path, label))
                        self._disk_dirty = True
            if label.startswith("log:monthly:"):
                rs = sources.monthly_records(rs, recs, self.words)
            for r in rs:
                if "problem" in r:
                    problems.append(r["problem"])
                elif r["id"] in recs:   # the first wins: a store record cannot take the id of a project record
                    problems.append(tx("%s:%d: duplicate id %s (kept %s:%d)") % (
                        r["source"]["path"], r["source"]["line"], r["id"], recs[r["id"]]["source"]["path"],
                        recs[r["id"]]["source"]["line"]))
                else:
                    recs[r["id"]] = dict(r, links=dict(r.get("links", {})))
                    rec_hashes[r["id"]] = h
        # Deleted files and entire excluded directories may no longer appear in the source list.
        if self._only_projects is None:
            removed = self._cache.keys() - visible
            if removed:
                for key in removed:
                    del self._cache[key]
                    self._dirty_files.discard(key)
                    self._removed_hashes.add(self._entry_hash(key[0], key[1]))
                self._disk_dirty = True
        self._record_hash = rec_hashes
        self.problems = problems
        self._apply_store_links(recs)
        self.records = recs
        aliases = self._search_aliases(recs, keyword_paths) if keyword_paths else None
        self._index, self._index_of = None, (recs, aliases, search)
        self._stamp = index_stamp
        if self._disk_dirty:
            self._save_disk()
        return True

    @property
    def index(self):
        """The search index of the records that were read last, built when a search first asks for it."""
        if self._index is None:
            recs, aliases, search = self._index_of or (self.records, None, False)
            self._index = self._build_index(recs, aliases, search=search)
        return self._index

    def _search_aliases(self, recs, paths):
        """Read the keywords for search, including short aliases that do not trigger hooks."""
        from .index import keyword_rows

        aliases = {}
        for path in paths:
            for _, rid, words in keyword_rows(sources.read_lines(path) or []):
                if rid in recs:
                    for alias in words:
                        aliases.setdefault(rid, {}).setdefault(search_key(alias), alias)
        return aliases

    def _build_index(self, recs, aliases=None, *, search=True):
        index = Index(short_case=search, lazy=search)
        known_by_file = self._load_terms()
        new_by_file, flat_known, dirty_hashes = {}, {}, set()
        aliases = aliases or {}
        has_mapped = False
        for rid, r in recs.items():
            text = "%s\n%s\n%s\n%s" % (r["title"], r["title"], r.get("conditions", ""), r["text"])
            key = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
            h = self._record_hash.get(rid)
            if h is not None:
                has_mapped = True
                bucket = new_by_file.setdefault(h, {})
                counts = bucket.get(key)
                if counts is None:
                    counts = (known_by_file.get(h) or {}).get(key)
            else:
                bucket = None
                counts = flat_known.get(key)
            extra = term_counts("\n".join(aliases[rid].values())) if rid in aliases else None
            if isinstance(counts, dict):
                try:
                    index.add_counts(rid, merge_term_counts(counts, extra) if extra else counts)
                except TypeError:                      # malformed cached counts
                    pass
                else:
                    if bucket is not None:
                        bucket[key] = counts
                    else:
                        flat_known[key] = counts
                    continue
            counts = term_counts(text)
            if bucket is not None:
                bucket[key] = counts
                dirty_hashes.add(h)
            else:
                flat_known[key] = counts
            index.add_counts(rid, merge_term_counts(counts, extra) if extra else counts)
        if has_mapped:
            for h, bucket in new_by_file.items():
                old_bucket = known_by_file.get(h)
                if old_bucket is None or len(bucket) != len(old_bucket):
                    dirty_hashes.add(h)
            active_hashes = set(new_by_file)
            self._terms_by_file = new_by_file
            if dirty_hashes or (self._only_projects is None and (self._disk_terms - active_hashes)):
                self._save_terms(dirty_hashes, active_hashes)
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
        """Whether a source file is hidden: under exclude_paths (paths or globs), in another space, or restricted by
        the harness. For a directory, worker-only roots do not count: their README.md and notes stay readable, file by file."""
        if not (self.exclude or self.space_exclude or self.hidden_files or not directory and self.hidden_roots):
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
        if self.space_exclude:
            ex_hits = [len(ex) for ex in self.space_exclude if rp == ex or rp.startswith(ex.rstrip("/") + "/")]
            if ex_hits:
                best_ex = max(ex_hits)
                ok = any((rp == al or rp.startswith(al.rstrip("/") + "/")) and len(al) >= best_ex
                         for al in self.space_allow)
                if not ok:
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
        reviews = {}
        for st in reversed([self.store] + self.extra_stores):
            reviews.update(st.reviews())
        for rid, (state, scope, rev, date, note) in reviews.items():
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
        from . import spaces
        there = spaces.where(self, name)
        if there:
            raise MemoryError_(self.words.space_elsewhere % (name, there, there))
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
    def brief(self, r, hits=(), why=None, *, short_case=False):
        src = r["source"]
        out = {"id": r["id"], "project": r["project"], "scope": r["scope"], "kind": r["kind"], "status": r["status"],
               "title": r["title"], "date": r["date"], "snippet": snippet(r["text"], hits, short_case=short_case),
               "source": "%s:%d" % (src["path"], src["line"])}
        if "by" in r:
            out["by"] = r["by"]
        if r["kind"] == "decision":
            from .premises import Marks
            challenge = Marks(r["text"], self.words).open()
            if challenge:
                out["challenge"] = challenge
        if why:
            out["why"] = why
        return out

    # --- the five operations --------------------------------------------------------------------------
    def search(self, query, projects=None, kinds=None, statuses=None, limit=10, cursor=0, *, refresh=True):
        if refresh:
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
            self._mark_checks(out["results"])
            if cursor + limit < len(order):
                out["next_cursor"] = cursor + limit
            return out
        exact = [rid for rid in keys if normalize(rid) == normalize(query.strip())]
        ranked = sorted(((s * KIND_WEIGHT.get(self.records[k]["kind"], 1.0), k, m) for s, k, m in self.index.search(query, keys)
                         if k not in exact), key=lambda h: (-h[0], h[1]))
        hits = [(9e9, rid, []) for rid in exact] + ranked
        page = hits[cursor:cursor + limit]
        results = [self.brief(self.records[rid], m, why=self._why(rid, m), short_case=True) for _, rid, m in page]
        out = {"results": results, "total": len(hits)}
        if cursor + limit < len(hits):
            out["next_cursor"] = cursor + limit
        self._mark_checks(results)
        if not hits and not names:
            out["note"] = tx("no record matched; try other words, or fewer of them")
        return out

    def _mark_checks(self, items):
        """``check`` on each decision whose premise changed: "D12 superseded -> D20"."""
        from . import premises
        changes = premises.Changes(self)
        for item in items:
            notes = premises.to_check(changes, self.records[item["id"]], self.words)
            if notes:
                item["check"] = notes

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

    def read(self, ids, history=False, offset=0, *, full=False):
        """The current text of each record, paged unless the CLI requests the full text."""
        self.refresh()
        offset = max(0, int(offset or 0))
        out, missing = [], []
        for rid in ids:
            r = self.records.get(rid)
            if r is None:
                missing.append(rid)
                continue
            item = dict(self.brief(r), text=r["text"] if full else r["text"][offset:offset + TEXT_MAX],
                        revision=sha(r["title"] + "\n" + r["text"]))
            if not full and len(r["text"]) > offset + TEXT_MAX:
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
        self._mark_checks(out)
        res = {"records": out}
        if missing:
            res["missing"] = missing
            res["note"] = tx("unknown ids (or hidden by the configuration): %s") % ", ".join(missing)
        return res if full else self._cap(res)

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
        """Write project entries through Writer and plain store records through Store."""
        if project and kind in FILE_KINDS:
            if self.config.get("write_project_files", True):
                return self.write_file(project, kind, title, body, **extra)
            # Let Writer format quotes and incident rules even when the destination is the store.
            if kind in KINDS and any(extra.values()):
                if conditions or sources_ or supersedes or key:
                    raise MemoryError_(tx("cannot combine project record fields with store options"))
                return self.write_file(project, kind, title, body, **extra)
        if kind not in KINDS:
            raise MemoryError_(tx("kind %s writes into a project's files, which write_project_files turns off" if project
                                  else "kind %s writes into a project's files: name the project") % kind
                               if kind in FILE_KINDS else tx("unknown kind %s") % kind)
        self.refresh()
        name = self.resolve(project) if project else ""
        if supersedes and supersedes not in self.records:
            raise MemoryError_(tx("supersedes: unknown id %s") % supersedes)
        if supersedes and not self.records[supersedes].get("store"):
            raise MemoryError_(tx("supersedes: %s is in a project file, not in the labmemo store; record the change in that "
                               "project's own decision log instead") % supersedes)
        from . import users
        try:
            me = users.current(self)
        except users.UsersError as e:
            raise MemoryError_(str(e))
        if me:
            body = "%s\n\n%s" % (body.rstrip(), self.words.user_line % me)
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
                           number=a.get("number"), affects=a.get("affects", ""), rule=a.get("rule", ""), on=a.get("on"),
                           errors=a.get("errors") or ())

    def write_file(self, project, kind, title="", body="", words="", topic=None, replaces=None, corrects=None, ids=None,
                   number=None, affects="", session=None, rule="", on=None, errors=()):
        """Write into a project's own files as the harness's bin/record does (writer.Writer): under the lock that
        bin/record and the LOG rotation also take, re-reading each file just before replacing it."""
        from . import writer
        title, body = (title or "").strip(), (body or "").strip()
        w = writer.Writer(self)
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
                                 affects.strip()[m.end():].strip() if m else None, session=session, rule=rule, on=on, errors=errors)
        except writer.WriteError as e:
            raise MemoryError_(str(e))
        out = {"path": res.get("path"), "written": res.get("written", []), "created": True}
        if res.get("id"):
            out["id"] = res["id"]
        for k in ("shown", "moved", "warnings"):
            if res.get(k):
                out[k] = res[k]
        try:
            self.refresh()
            found = self._ids_of(res.get("path"), res.get("written", []))
            if found and "id" not in out:
                out["id"] = found[0]
        except Exception as e:
            out.setdefault("warnings", []).append(tx("written, but the files could not be read again: %s") % e)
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
