"""References between records, knowledge files, skills, the shelf of papers and the tracks (a port of the harness's
bin/refs and of the lookups of its bin/kg: map, decisions, check, check --obsolete).

Nothing is indexed on disk: every call reads the files named by the memory's sources. A file the memory hides
(``exclude_paths``, the harness's flagged files and worker-only roots) is never read here and never shown.

  pointing_to(m, target)   lines that point to a knowledge file, a shelf record or directory, or a path (refs <name>)
  check(m)                 placement and broken references (refs --check), unreadable and malformed lines (kg check)
  cites(m, path)           the papers a file cites (refs --cites)
  used_in(m, paper)        the records that cite a paper, and its ABSTRACT.md usage lines (refs --used-in)
  edges(m, ...)            the same as source/relation/target edges (refs --edges)
  map_rows(m, words)       the map's project, knowledge and shelf rows (kg map)
  decisions(m, project)    the active decisions of a project, one line each (kg decisions)
  history(m, project, d)   the chain of replacements, corrections and retractions around a decision (kg history)
  related(m, dir, text)    active decisions of other projects on the subject of a text (kg related)
  obsolete(m)              references to replaced, corrected or retracted decisions in tracks, skills and rules
"""

import csv
import functools
import hashlib
import math
import os
import re
import sys
import unicodedata
from urllib.parse import unquote

from .i18n import tx
from . import sources
from .words import JA
from .core import expand

COMMANDS = ("refs", "map", "decisions", "history", "dependents", "related")
CAT_MAX = 30
WIDTH = 240                 # a shown line is the quote and at most this many characters around it
HTML_RAW = 2_000_000        # HTML reports up to this size are searched in the file (links too); larger ones in their text
PAGE = 600                  # decisions(): the rows get limit_chars minus this (kg: 9,400 of 10,000)
PATH = re.compile(r"(?<![A-Za-z0-9_.~/$<>{}%:@-])(?:~/|/)[\w.][^\s`'\"<>|()\[\]{}*,;:!?#、。，．（）「」『』【】・：；！？]*")
LINK = re.compile(r"\]\(\s*(<[^>]+>|[^)\s]+)")
CODE = re.compile(r"(`+).+?\1")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*")
PLACEHOLDER = re.compile(r"YYYY|MMDD|XXX|\.\.\.|…")
HISTORY = re.compile(r"移設前|旧 ?path|削除済み|今は無い|/before/")
DOI = re.compile(r"(?<![\w.])10\.\d{4,9}/[A-Za-z0-9\-._;()/:+]+")
ARXIV = re.compile(r"(?i)\barxiv(?:\.org/(?:abs|pdf)/|\s*[:：]\s*|\.|\s+(?:preprint\s+)?)(\d{4}\.\d{4,5}|[a-z][a-z.-]*/\d{7})(?:v\d+)?")
SPECIFIC = re.compile(r"[_\d-]")     # shelf record names found by name (plain words are found only by path)
ARXIV_DOI = "10.48550/arxiv."
DLINE = re.compile(r"^(- )?D(\d+) (\d{4}-\d{2}-\d{2})\b")
XLINE = re.compile(r"^(- )?× (\d{4}-\d{2}-\d{2})\b")
SLINE, TLINE = re.compile(r"^(?:- )?S(\d+)\s"), re.compile(r"^(\d+)\. ")
LOGH = re.compile(r"^## (\d{4}-\d{2}-\d{2})\b ?(.*)$")


# D1-D3 that name a doctoral year (Japanese academic usage: 研究室の D2, 博士課程 D1, D1–D3 在籍中), not decisions. A setup
# may add words of its own (GRADE_WORDS: a line holding one of them; GRADE_AFTER: what follows the number).
GRADE_BEFORE = re.compile(r"(?:研究室|研|課程|学年の「|(?<![A-Za-z0-9_])D[1-3]\s*[-–—〜~])\s*$")
GRADE_WORDS = ()
GRADE_AFTER = re.compile(r"\s*(?:[-–—〜~]\s*D[1-3]\s*(?:在籍|進学|修了|課程|学年)|在籍|進学|修了)")

def read(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def numbered(p, text=None):
    """(line number, line, inside ```)."""
    fence = False
    for i, line in enumerate((read(p) if text is None else text).splitlines(), 1):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        yield i, line, fence


def lines_of(p):
    """(line number, line, inside ```), counting lines by \\n as an editor does."""
    try:
        with open(p, encoding="utf-8", errors="replace", newline="") as f:
            text = f.read()
    except OSError:
        return
    fence = False
    for i, line in enumerate(text.split("\n"), 1):
        line = line.rstrip("\r")
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        yield i, line, fence


def short(s):
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:10]


def clip(line, pos):
    a = max(0, min(pos - WIDTH // 3, len(line) - WIDTH))
    s = line[a:a + WIDTH].replace("\t", " ")
    return ("…" if a else "") + s + ("…" if a + WIDTH < len(line) else "")


# --- where the harness is, and the paths that name it -------------------------------------------------

class Ctx:
    """The harness home and shelf of a memory, the path aliases that name them, and the files to read."""

    def __init__(self, m):
        self.m = m
        self.v = m.words
        homes = [expand(s.get("home", "~/harness"), m.base) for s in m.config.get("sources", []) if s.get("type") == "harness"]
        self.home = os.path.normpath(homes[0]) if homes else ""
        self.src = next((s for s in m.config.get("sources", []) if s.get("type") == "harness"), {})
        shelves = []
        if self.home and self.src.get("bookshelf", True):
            shelves.append(os.path.join(self.home, "bookshelf"))
        shelves += [os.path.normpath(expand(s["root"], m.base)) for s in m.config.get("sources", [])
                    if s.get("type") == "bookshelf" and s.get("root")]
        self.shelves = [s for s in dict.fromkeys(shelves) if os.path.isdir(s)]
        self.shelf = self.shelves[0] if self.shelves else ""
        self.kn = os.path.join(self.home, "knowledge") if self.home else ""
        self.aliases = self._aliases()
        self._canon = functools.lru_cache(maxsize=200000)(self._canon_uncached)

    def _aliases(self):
        """[(written root, canonical root)], longest first: the configured home and shelves, their real paths, and the
        symbolic links in the home directory and ~/.claude to one of them (e.g. ~/harness, ~/.claude/bookshelf). A link
        to a directory inside them (~/.claude/skills) is not an alias, as in the harness's refs."""
        roots = ([(self.home, self.home)] if self.home else []) + [(s, s) for s in self.shelves]
        roots += [(os.path.normpath(os.path.expanduser(a)), self.home) for a in self.src.get("aliases", []) if self.home]
        roots += [(os.path.normpath(os.path.expanduser(a)), self.shelf) for a in self.src.get("shelf_aliases", []) if self.shelf]
        out = []
        for written, canonical in roots:            # other names of the home and the shelf in the config ("aliases")
            out += [(written, canonical), (os.path.realpath(written), canonical)]
        real = [(os.path.realpath(c), c) for _, c in roots]
        for d in dict.fromkeys([os.path.expanduser("~"), os.path.expanduser("~/.claude"),
                                os.path.realpath(os.path.expanduser("~/.claude"))]):
            try:
                entries = list(os.scandir(d))
            except OSError:
                continue
            for e in entries:
                if not e.is_symlink():
                    continue
                r = os.path.realpath(e.path)
                out += [(e.path, c) for rc, c in real if r == rc]
        return sorted(dict.fromkeys(out), key=lambda x: -len(x[0]))

    def canon(self, p):
        return self._canon(p)

    def _canon_uncached(self, p):
        """A written or real path in the form used for comparing (the configured home and shelf)."""
        p = os.path.expanduser(p)
        for a, c in self.aliases:
            if p == a or p.startswith(a + "/"):
                p = c + p[len(a):]
                break
        return os.path.normpath(p)

    def pick(self, p):
        """Resolve a path followed by Japanese text, preferring a path that exists."""
        p = p.rstrip(".")
        a = re.match(r"[ -~]*", p).group(0).rstrip(".")
        if a == p or os.path.exists(self.canon(p)):
            return p
        if os.path.exists(self.canon(a)) or "/" not in p[len(a):]:
            return a
        return p

    def under_home(self, p, part):
        root = os.path.join(self.home, part) if self.home else ""
        return bool(root) and (p == root or p.startswith(root + "/"))

    def files(self):
        """[(path, label)] of the memory's source files that exist and are not hidden, in the memory's order."""
        out, seen = [], set()
        for p, label, _ in self.m._files():
            if p in seen or not os.path.isfile(p) or self.m._excluded(p):
                continue
            seen.add(p)
            out.append((p, label))
        return out

    def hidden(self, p):
        return self.m._excluded(p)


def refs_in(ctx, src, line, names, fence=False):
    """The references of one line: [(target, how)], how being path (absolute path), link or name."""
    out, spans = [], []
    code = [m.span() for m in CODE.finditer(line)]
    for m in LINK.finditer(line):
        spans.append(m.span())
        if fence or any(a <= m.start() < b for a, b in code):
            continue                                        # `[x](y.md)` shows how to write a link
        t = m.group(1).strip("<>")
        if t.startswith("file://"):
            t = t[7:]
        elif re.match(r"[A-Za-z][\w+.-]*:", t) or t.startswith("#"):
            continue
        t = unquote(t.split("#")[0])
        if t:
            if not t.startswith(("/", "~/")):
                t = os.path.join(os.path.dirname(os.path.realpath(src)), t)
            out.append((ctx.canon(t), "link"))
    for m in PATH.finditer(line):
        spans.append(m.span())
        if line[m.end():m.end() + 1] in ("*", "?", "<", "{", "$") and m.end() < len(line) or PLACEHOLDER.search(m.group(0)):
            continue                                        # globs and templates such as <project>
        out.append((ctx.canon(ctx.pick(m.group(0))), "path"))
    text = unquote(line)
    for m in TOKEN.finditer(text):
        t = m.group(0).rstrip(".")
        if t in names and not any(a <= m.start() < b for a, b in spans if text == line):
            seg = re.search(r"([^\s/`'\"<>()\[\]]+)/$", text[:m.start()])   # 「other/uma.md」: only if the parent matches
            out += [(ctx.canon(p), "name") for p in names[t] if not seg or os.path.basename(os.path.dirname(p)) == seg.group(1)]
    return out


# --- the knowledge tree and the shelf tree -----------------------------------------------------------

class Tree:
    """knowledge/ or a shelf: index directories (INDEX.md, what is below) and leaves (knowledge files, shelf records)."""

    def __init__(self, top, shelf, walk=True, catalog=None):
        self.top, self.shelf = top, shelf
        self.dirs, self.leaves, self.noabs, self.stray = {}, {}, [], []
        if not top or not os.path.isdir(top):
            return
        if not walk and catalog is not None:                # the shelf from its catalog: no walk over every record
            for x in catalog:
                p = os.path.join(top, x["path"])
                self.leaves.setdefault(os.path.basename(p), []).append(p)
            return
        for dp, dns, fns in os.walk(top):
            dns[:] = sorted(d for d in dns if not d.startswith(".") and d != "__pycache__")
            if shelf and ("ABSTRACT.md" in fns or any(f.lower().endswith(".pdf") for f in fns)):
                self.leaves.setdefault(os.path.basename(dp), []).append(dp)
                if "ABSTRACT.md" not in fns:
                    self.noabs.append(dp)
                dns[:] = []
                continue
            files = [] if shelf else sorted(f for f in fns if f.endswith(".md") and f != "INDEX.md")
            if dp == top and not shelf:
                self.stray, files = [os.path.join(dp, f) for f in files], []
            for f in files:
                self.leaves.setdefault(f, []).append(os.path.join(dp, f))
            self.dirs[dp] = ("INDEX.md" in fns, list(dns) + files, bool(files))
        if shelf:
            for ps in self.leaves.values():
                for p in ps:
                    d = os.path.dirname(p)
                    if d in self.dirs:
                        self.dirs[d] = self.dirs[d][:2] + (True,)


def doi_of(s):
    s = s.rstrip(".,;:")
    while s.endswith(")") and s.count(")") > s.count("("):
        s = s[:-1].rstrip(".,;:")
    return s.lower()


def arxiv_of(s):
    return re.sub(r"v\d+$", "", s.strip().lower())


class Shelf:
    """The records of the shelves' CATALOG.tsv and each paper's id (its first DOI, else its record name)."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.rows, self.by_path, self.by_doi, self.by_arxiv = [], {}, {}, {}
        for root in ctx.shelves:
            try:
                with open(os.path.join(root, "CATALOG.tsv"), encoding="utf-8", newline="") as f:
                    rows = list(csv.DictReader(f, delimiter="\t"))
            except OSError:
                rows = []
            for r in rows:
                path = (r.get(ctx.v.catalog_path) or next((v for k, v in r.items() if k and k.startswith("path") and v), "")).strip("/")
                if not path:
                    continue
                full = os.path.join(root, path)
                if ctx.hidden(full) or ctx.hidden(os.path.join(full, "ABSTRACT.md")):
                    continue
                dois = [doi_of(d) for d in re.split(r"[;,\s]+", r.get("DOI") or r.get("doi") or "") if d.strip()]
                axs = [arxiv_of(a) for a in re.split(r"[;,\s]+", r.get("arXiv ID") or r.get("arxiv") or "") if a.strip()]
                axs += [arxiv_of(d[len(ARXIV_DOI):]) for d in dois if d.startswith(ARXIV_DOI)]
                x = {"root": root, "path": path, "full": ctx.canon(full),
                     "name": (r.get(ctx.v.catalog_name) or os.path.basename(path)).strip(),
                     "title": (r.get(ctx.v.catalog_title) or r.get("title") or "").strip(),
                     "doi": dois[0] if dois else "", "arxiv": axs[0] if axs else "", "dois": dois, "arxivs": axs}
                x["id"] = x["doi"] or x["name"]
                self.rows.append(x)
                self.by_path[x["full"]] = x
                for d in dict.fromkeys(dois):
                    self.by_doi.setdefault(d, []).append(x)
                for a in dict.fromkeys(axs):
                    self.by_arxiv.setdefault(a, []).append(x)
        self.names = {x["name"]: [os.path.join(x["root"], x["path"])] for x in self.rows
                      if TOKEN.fullmatch(x["name"]) and SPECIFIC.search(x["name"])}
        self.by_name = {x["name"].lower(): x for x in self.rows}

    def record_of(self, c):
        """The record that holds the canonical path c, or None."""
        while c and c != "/":
            if c in self.by_path:
                return self.by_path[c]
            c = os.path.dirname(c)
        return None

    def doi(self, d):
        a = arxiv_of(d[len(ARXIV_DOI):]) if d.startswith(ARXIV_DOI) else ""
        rs = self.by_doi.get(d) or (self.by_arxiv.get(a) if a else None)
        return [(r["id"], r) for r in rs] if rs else [(d, None)]

    def arxiv(self, a):
        rs = self.by_arxiv.get(arxiv_of(a))
        return [(r["id"], r) for r in rs] if rs else [("arXiv:" + arxiv_of(a), None)]


def cited(ctx, src, line, shelf, fence=False):
    """The papers one line cites: [(id, record or None, position)], each paper once."""
    out, spans = [], []
    for m in DOI.finditer(line):
        spans.append(m.span())
        out += [(i, r, m.start()) for i, r in shelf.doi(doi_of(m.group(0)))]
    for m in ARXIV.finditer(line):
        if not any(a <= m.start(1) < b for a, b in spans):
            out += [(i, r, m.start()) for i, r in shelf.arxiv(m.group(1))]
    for t, _ in refs_in(ctx, src, line, shelf.names, fence):
        r = shelf.record_of(t)
        if r:
            out.append((r["id"], r, max(line.find(r["name"]), 0)))
    for m in re.finditer(r"(?<![A-Za-z0-9_.+/-])([A-Za-z0-9][A-Za-z0-9_.+-]*)\.(?:pdf|bib)\b", line):
        if m.group(1) in shelf.names:
            r = shelf.by_name[m.group(1).lower()]
            out.append((r["id"], r, m.start()))
    seen, uniq = set(), []
    for i, r, pos in out:
        k = (i, r["full"] if r else "")
        if k not in seen:
            seen.add(k)
            uniq.append((i, r, pos))
    return uniq


def label(r, i, v=JA):
    return "%s · %s · %s" % (i, r["path"], r["title"]) if r else v.paper_not_on_shelf % i


# --- the sources refs reads ---------------------------------------------------------------------------

def _kind(ctx, path, label):
    """What refs calls a file: knowledge, index, abstract, skill, track, core; '' for the others."""
    base = os.path.basename(path)
    if label.startswith("track:"):
        return "track"
    if label.startswith("shelf:"):
        return "abstract" if base == "ABSTRACT.md" else "index" if base == "INDEX.md" else ""
    if label.startswith("harness:") and ctx.home:
        if ctx.under_home(path, "knowledge"):
            return "knowledge"
        if ctx.under_home(path, "skills"):
            return "skill"
        if path in (os.path.join(ctx.home, "AGENTS.md"), os.path.join(ctx.home, "RESEARCH.md")):
            return "core"
    return ""


ORDER = ("knowledge", "index", "abstract", "skill", "track", "core")


def ref_sources(ctx, kt=None):
    """[(path, kind)] that refs reads, in its order: knowledge files (and stray ones at the top of knowledge/), shelf
    INDEX.md files, ABSTRACT.md files, skills, tracks, the always-on rules and the research rules."""
    got = [(p, _kind(ctx, p, l)) for p, l in ctx.files()]
    got = [(p, k) for p, k in got if k]
    if kt is not None:                                       # stray knowledge files are read too (refs reads them)
        have = {p for p, _ in got}
        got += [(p, "knowledge") for p in kt.stray if p not in have and not ctx.hidden(p)]
    rank = {k: i for i, k in enumerate(ORDER)}
    keep = {"skill": 1, "track": 1}                         # the memory's own order (the map's, the walk's)
    return sorted(got, key=lambda x: (rank[x[1]], 0 if x[1] in keep else x[0]))


def knowledge_aliases(ctx, kt):
    """Alias (lower-case) → knowledge files, from the category INDEX rows and the aliases declared in those files."""
    out = {}
    for d, (has, _, _) in kt.dirs.items():
        idx = os.path.join(d, "INDEX.md")
        if not has or ctx.hidden(idx):
            continue
        for it in re.split(r"\n(?=\S)", read(idx)):
            m = re.search(ctx.v.alias_pattern() + r"\s*(.+)", it, re.S)
            f = re.search(r"([\w.+-]+\.md)\b", it)
            if m and f and f.group(1) != "INDEX.md" and os.path.isfile(os.path.join(d, f.group(1))):
                for a in re.split(r"\s*[,、，;；]\s*", " ".join(m.group(1).split()).rstrip("。")):
                    if a:
                        out.setdefault(a.lower(), set()).add(os.path.join(d, f.group(1)))
    for ps in kt.leaves.values():
        for p in ps:
            if ctx.hidden(p):
                continue
            m = re.search(r"(?m)^\s*(?:[-*]\s*)?" + ctx.v.alias_pattern() + r"\s*(.+)$", read(p))
            for a in re.split(r"\s*[,、，;；]\s*", m.group(1).strip().rstrip("。")) if m else ():
                if a:
                    out.setdefault(a.lower(), set()).add(p)
    return out


def resolve(ctx, q, kt, st):
    """A name, alias or path → the canonical targets."""
    if q.startswith(("/", "~")):
        return {ctx.canon(q)}
    if "/" in q:
        return {ctx.canon(os.path.abspath(q) if os.path.exists(q) else os.path.join(ctx.home or os.getcwd(), q))}
    ql, out = q.lower(), set()
    for tree in (kt, st):
        for d in tree.dirs:
            if d != tree.top and os.path.basename(d).lower() == ql:
                out.add(ctx.canon(d))
        for name, ps in tree.leaves.items():
            if ql == name.lower() or (not tree.shelf and ql == os.path.splitext(name)[0].lower()):
                out |= {ctx.canon(p) for p in ps}
    out |= {ctx.canon(p) for p in knowledge_aliases(ctx, kt).get(ql, ())}
    if not out:
        out |= {ctx.canon(p) for p in (os.path.abspath(q), os.path.join(ctx.home, q) if ctx.home else "") if p and os.path.exists(p)}
    return out


def _trees(ctx, walk_shelf=False):
    kt = Tree(ctx.kn, False)
    shelf = Shelf(ctx)
    if ctx.shelf and (walk_shelf or not os.path.isfile(os.path.join(ctx.shelf, "CATALOG.tsv"))):
        st = Tree(ctx.shelf, True)
    else:
        st = Tree(ctx.shelf, True, walk=False, catalog=[x for x in shelf.rows if x["root"] == ctx.shelf])
        for x in shelf.rows:                                 # the index directories above the records, for resolve()
            d = os.path.dirname(os.path.join(ctx.shelf, x["path"]))
            while d.startswith(ctx.shelf + "/"):
                st.dirs.setdefault(d, (os.path.isfile(os.path.join(d, "INDEX.md")), [], False))
                d = os.path.dirname(d)
    return kt, st, shelf


# --- refs <name> --------------------------------------------------------------------------------------

def pointing_to(m, target):
    """The lines that point to a knowledge file, a shelf record or directory, or a path (and what is below it),
    outside the target itself: [{"source": "path:line", "line": text, "target": path}]."""
    ctx = Ctx(m)
    kt, st, _ = _trees(ctx)
    targets = resolve(ctx, target, kt, st)
    if not targets:
        return []
    under = lambda p: any(p == x or p.startswith(x.rstrip("/") + "/") for x in targets)
    names = {**kt.leaves, **st.leaves}
    rows, seen = [], set()
    for src, _ in ref_sources(ctx, kt):
        cs = ctx.canon(src)
        if under(cs):
            continue                                        # lines inside the target (a record's own PDF)
        for i, line, fence in numbered(src):
            for t, _ in refs_in(ctx, src, line, names, fence):
                key = (cs, i, t)
                if under(t) and key not in seen:
                    seen.add(key)
                    rows.append({"source": "%s:%d" % (cs, i), "line": clip(line, 0), "target": t})
    return rows


# --- refs --check and kg check ------------------------------------------------------------------------

def mentioned(name, text):
    return name in text and re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(name) + r"(?![A-Za-z0-9_-])", text)


def _short_list(xs, v, n=5):
    return ", ".join(xs[:n]) + (v.refs_more % (len(xs) - n) if len(xs) > n else "")


def check_scope(ctx):
    """The roots for bare paths, and runtime paths to ignore in every form."""
    roots = ctx.src.get("check_roots")      # where a missing path counts (default: the dirs that hold the projects)
    if roots is None:
        roots = [os.path.dirname(os.path.realpath(p["root"])) for p in ctx.m.projects.values()] + \
            [os.path.dirname(p["root"]) for p in ctx.m.projects.values()]
    scope = tuple(dict.fromkeys(x for x in [ctx.home + "/" if ctx.home else ""] +
                                [os.path.join(os.path.expanduser(r), "") for r in roots] if x))
    runtime = tuple(os.path.join(ctx.home, x) + "/" for x in ("WARN", "WARN.new", "state", "backups")) if ctx.home else ()
    return scope, runtime


def broken_paths(targets, line, scope, runtime, kind=""):
    """Missing paths among the references on one line, in their order."""
    seen = set()
    for target, how in targets:
        if how == "name" or target in seen or (target + "/").startswith(runtime):
            continue
        if how == "path" and (kind == "abstract" or HISTORY.search(line) or not (target + "/").startswith(scope)):
            continue
        seen.add(target)
        if not os.path.exists(target):
            yield target


def refs_check(m):
    """refs --check: placement and broken references, one problem per line."""
    v = m.words
    ctx = Ctx(m)
    if not ctx.home and not ctx.shelf:
        return []
    kt, st = Tree(ctx.kn, False), Tree(ctx.shelf, True)
    scope, runtime = check_scope(ctx)
    out = [v.knowledge_outside_category % ctx.canon(p) for p in kt.stray if not ctx.hidden(p)]
    for tree in (kt, st):
        for d in sorted(tree.dirs):
            has, kids, bottom = tree.dirs[d]
            kids = [k for k in kids if not ctx.hidden(os.path.join(d, k))]     # a hidden file is not named
            if not kids or ctx.hidden(os.path.join(d, "INDEX.md")):
                continue
            if not has:
                out.append(v.index_missing % (ctx.canon(d), _short_list(kids, v)))
                continue
            text = unquote(read(os.path.join(d, "INDEX.md")))
            if tree.shelf:
                miss = [k for k in kids if not mentioned(k, text)]
            else:
                linked = {os.path.normpath(x.group(1).strip("<>").split("#")[0]).split("/")[0] for x in LINK.finditer(text)}
                miss = [k for k in kids if k not in linked]
            if miss:
                out.append(v.index_entry_missing % (ctx.canon(d), _short_list(miss, v)))
            up = [] if bottom else sorted({t for t in (x.group(0).rstrip(".") for x in TOKEN.finditer(text)) if t in tree.leaves})
            if up:
                out.append(v.index_entry_too_high % (ctx.canon(d), _short_list(up, v)))
    names = {**kt.leaves, **st.leaves}
    for src, kind in ref_sources(ctx, kt):
        for i, line, fence in numbered(src):
            for target in broken_paths(refs_in(ctx, src, line, names, fence), line, scope, runtime, kind):
                out.append(v.broken_path % (ctx.canon(src), i, target))
    out += [v.missing_abstract % ctx.canon(p) for p in sorted(st.noabs) if not ctx.hidden(p)]
    for d in sorted(kt.dirs):
        n = sum(1 for k in kt.dirs[d][1] if k.endswith(".md"))
        if n > CAT_MAX:
            out.append(v.category_too_large % (n, CAT_MAX, ctx.canon(d)))
    return out


def _decode(p):
    """(text, line numbers that are not UTF-8)."""
    try:
        with open(p, "rb") as f:
            b = f.read()
    except OSError:
        return None, []
    try:
        return b.decode("utf-8"), []
    except UnicodeDecodeError:
        t = b.decode("utf-8", "replace")
        return t, [i for i, l in enumerate(t.split("\n"), 1) if "�" in l]


def format_check(m):
    """kg check: lines that are not UTF-8, and lines that fit none of the record forms ("path:line<TAB>why<TAB>line")."""
    v = m.words
    ctx = Ctx(m)
    bad, notes = [], []
    files = [(p, l) for p, l in ctx.files() if not p.lower().endswith(".html")]
    if ctx.home:
        scenes = os.environ.get("HARNESS_SCENES") or os.path.join(ctx.home, "scenes.tsv")
        if os.path.isfile(scenes) and not ctx.hidden(scenes):
            files.append((scenes, "scenes"))
        mp = _map_path(ctx)
        if os.path.isfile(mp) and not ctx.hidden(mp):
            files.append((mp, "map"))
    for p, label in files:
        text, wrong = _decode(p)
        if text is None:
            bad.append((p, 0, "", v.cannot_open))
            continue
        bad += [(p, n, "", v.not_utf8) for n in wrong]
        base = os.path.basename(p)
        if label.startswith("track:"):
            notes += _track_notes(p, text, v)
        elif label.startswith("decisions:"):
            notes += _decision_notes(p, text, "DECISIONS.md", v)
        elif label.startswith("replaced:"):
            notes += _decision_notes(p, text, "log/decisions_replaced.md", v)
        elif label.startswith("log:") and (base == "LOG.md" or re.match(r"^\d{4}-\d{2}\.md$", base)):
            notes += [(p, n, l, v.undated_log_section) for n, l in enumerate(text.split("\n"), 1)
                      if l.startswith("## ") and not LOGH.match(l)]
        elif label == "scenes":
            bad += _scene_rows(p, text, v)
    rows = ["%s:%d\t%s\t%s" % (p, n, why, t) for p, n, t, why in sorted(bad, key=lambda x: (x[0], x[1]))]
    rows += [v.bad_record_line % (p, n, where, t[:200]) for p, n, t, where in sorted(notes, key=lambda x: (x[0], x[1]))]
    return rows


def _track_notes(p, text, v):
    out, sec, last = [], "", None
    for n, l in enumerate(text.split("\n"), 1):
        if l.startswith("## "):
            sec, last = l[3:].strip(), None
            continue
        if not l.strip() or l.startswith("#"):
            continue
        if v.track_constraints_prefix in sec:
            if not SLINE.match(l):
                out.append((p, n, l, v.track_constraints))
        elif v.track_todo in sec:
            if TLINE.match(l):
                last = n
            elif last is None:
                out.append((p, n, l, v.track_todo))
    return out


def _decision_notes(p, text, where, v):
    out, inidx, topic = [], False, None
    for n, l in enumerate(text.split("\n"), 1):
        s = l.strip()
        if s == v.index_start:
            inidx = True
            continue
        if inidx:
            inidx = s != v.index_end
            continue
        if l.startswith("## "):
            topic = l[3:].strip()
            continue
        if not s or l.startswith("#") or topic is None:
            continue
        if not DLINE.match(l) and not XLINE.match(l):
            out.append((p, n, l, where))
    return out


def _scene_rows(p, text, v):
    out, cols = [], None
    for n, l in enumerate(text.split("\n"), 1):
        if not l.strip() or l.startswith("#"):
            continue
        if cols is None:
            cols = [c.strip() for c in l.split("\t")]
            continue
        r = dict(zip(cols, [c.strip() for c in l.split("\t")]))
        if not r.get(v.scene_name) or not r.get(v.scene_source):
            out.append((p, n, l, v.scene_missing_fields))
    return out


def check(m):
    """refs --check, then kg check (unreadable and malformed lines). obsolete() is separate."""
    return refs_check(m) + format_check(m)


# --- papers: refs --cites, --used-in, --edges --------------------------------------------------------

def cite_rows(ctx, p, shelf, edges=False):
    c = ctx.canon(p)
    own = shelf.record_of(c) if os.path.basename(c) == "ABSTRACT.md" else None
    rows, seen = [], set()
    for n, line, fence in lines_of(p):
        for i, r, _ in cited(ctx, p, line, shelf, fence):
            if own and r is own:
                continue                                    # the ABSTRACT.md's own DOI and PDF
            if edges:
                row = (own["id"] if own else c, "cites", i, "%s:%d" % (c, n))
            else:
                row = (n, i, r["path"] if r else ctx.v.not_on_shelf, r["title"] if r else "")
            if row not in seen:
                seen.add(row)
                rows.append(row)
    return rows


def cites(m, path):
    """The papers a file cites: [{"line", "paper", "record", "title"}] ([] when the file is hidden or missing)."""
    ctx = Ctx(m)
    p = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(p) or ctx.hidden(p):
        return []
    return [{"line": n, "paper": i, "record": rec, "title": title} for n, i, rec, title in cite_rows(ctx, p, Shelf(ctx))]


def paper_of(ctx, q, shelf):
    s = q.strip()
    m = re.match(r"(?i)^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?(10\.\d{4,9}/\S+)$", s)
    if m:
        return shelf.doi(doi_of(m.group(1)))
    m = re.match(r"(?i)^(?:arxiv:\s*|https?://arxiv\.org/(?:abs|pdf)/)?(\d{4}\.\d{4,5}|[a-z][a-z.-]*/\d{7})(?:v\d+)?(?:\.pdf)?$", s)
    if m:
        return shelf.arxiv(m.group(1))
    r = next((x for x in shelf.rows if x["path"] == s.strip("/")), None) or shelf.by_name.get(s.lower())
    if not r and (s.startswith(("/", "~", ".")) or "/" in s):
        r = shelf.record_of(ctx.canon(os.path.abspath(os.path.expanduser(s))))
    return [(r["id"], r)] if r else []


def usage(ctx, r, edges=False):
    """The usage lines of a record’s ABSTRACT.md, or as
    edges: used-in for those sections and abstract-notes for the records named in the others."""
    a = os.path.join(r["root"], r["path"], "ABSTRACT.md")
    if ctx.hidden(a):
        return []
    sec, out = "", []
    for n, line, fence in lines_of(a):
        if line.startswith("## "):
            sec = line[3:].strip()
            continue
        if not line.strip() or line.strip() in ("- " + ctx.v.paper_usage_none, ctx.v.paper_usage_none):
            continue
        if edges:
            rel = "used-in" if sec in (ctx.v.paper_usage_heading, ctx.v.paper_sources_heading) else "abstract-notes"
            for t, _ in refs_in(ctx, a, line, {}, fence):
                if not any(t == ctx.canon(s) or t.startswith(ctx.canon(s) + "/") for s in ctx.shelves):
                    out.append((r["id"], rel, t, "%s:%d" % (ctx.canon(a), n)))
        elif sec in (ctx.v.paper_usage_heading, ctx.v.paper_sources_heading):
            out.append("%s:%d\t[%s] %s" % (ctx.canon(a), n, sec, clip(line, 0)))
    return out


def _used_files(ctx, skip):
    """The files --used-in reads: the projects' records (tracks, decisions, logs, dated notes), knowledge, skills, the
    always-on and research rules, the other papers' ABSTRACT.md, and the memory's store."""
    out = []
    for p, label in ctx.files():
        base = os.path.basename(p)
        if label.startswith(("decisions:", "replaced:", "track:", "log:", "dated:", "store")):
            out.append(p)
        elif label.startswith("harness:") and (ctx.under_home(p, "knowledge") or ctx.under_home(p, "skills")
                                               or p in (os.path.join(ctx.home, "AGENTS.md"), os.path.join(ctx.home, "RESEARCH.md"))):
            out.append(p)
        elif label.startswith("shelf:") and base == "ABSTRACT.md" and os.path.dirname(p) not in skip:
            out.append(p)
    return out


def _hits(ctx, m, files, pats):
    """(path, line number, line) of the lines with one of pats (lower-case), read from the file itself. HTML reports
    larger than HTML_RAW (images and videos embedded) are matched in their text as the memory read it, at the line of
    each section, so a DOI that is only a link target there is not found."""
    texts = {}
    for r in m.records.values():
        src = r.get("source", {})
        if str(src.get("path", "")).lower().endswith(".html"):
            texts.setdefault(src["path"], []).append((src.get("line", 1), r["title"] + "\n" + r["text"]))
    out = []
    for p in files:
        if p.lower().endswith(".html") and os.path.getsize(p) > HTML_RAW:
            for line_no, text in sorted(texts.get(p, [])):
                out += [(p, line_no, l) for l in text.split("\n") if any(x in l.lower() for x in pats)]
            continue
        raw = read(p)
        if not any(x in raw.lower() for x in pats):
            continue
        out += [(p, n, l) for n, l, _ in lines_of(p) if any(x in l.lower() for x in pats)]
    return sorted(out)


def used_in(m, paper):
    """The records that cite a paper and the paper's own usage lines: {"paper", "papers", "lines": [{"source", "line"}],
    "usage": [...]}; {} when no paper matches."""
    ctx = Ctx(m)
    shelf = Shelf(ctx)
    targets = paper_of(ctx, paper, shelf)
    if not targets:
        return {}
    ids = {i for i, _ in targets}
    recs = [r for _, r in targets if r]
    pats = set()
    for i, r in targets:
        pats |= {x for x in [i] + (r["dois"] + r["arxivs"] + [r["name"]] if r else []) if x and not x.startswith("arXiv:")}
        pats |= {i[len("arXiv:"):]} if i.startswith("arXiv:") else {arxiv_of(i[len(ARXIV_DOI):])} if i.startswith(ARXIV_DOI) else set()
    skip = {os.path.join(r["root"], r["path"]) for r in recs}
    rows = []
    for path, n, line in _hits(ctx, m, _used_files(ctx, skip), sorted(x.lower() for x in pats)):
        hit = [(i, r, pos) for i, r, pos in cited(ctx, path, line, shelf) if i in ids]
        if hit:
            row = {"source": "%s:%d" % (ctx.canon(path), n), "line": clip(line, hit[0][2]), "papers": sorted({i for i, _, _ in hit})}
            if row not in rows:
                rows.append(row)
    groups = [usage(ctx, r) for r in recs]
    return {"paper": targets[0][0], "papers": [label(r, i, ctx.v) for i, r in targets], "lines": rows,
            "usage": [x for g in groups for x in g], "usage_groups": groups}


def edges(m, cites_path=None, used_in_paper=None):
    """refs --edges: [(source, relation, target, "file:line")] for a file's citations or for a paper's uses."""
    ctx = Ctx(m)
    shelf = Shelf(ctx)
    if cites_path:
        p = os.path.abspath(os.path.expanduser(cites_path))
        return [] if not os.path.isfile(p) or ctx.hidden(p) else cite_rows(ctx, p, shelf, edges=True)
    if not used_in_paper:
        return []
    targets = paper_of(ctx, used_in_paper, shelf)
    if not targets:
        return []
    ids = {i for i, _ in targets}
    recs = [r for _, r in targets if r]
    pats = set()
    for i, r in targets:
        pats |= {x for x in [i] + (r["dois"] + r["arxivs"] + [r["name"]] if r else []) if x and not x.startswith("arXiv:")}
    skip = {os.path.join(r["root"], r["path"]) for r in recs}
    out = []
    for path, n, line in _hits(ctx, m, _used_files(ctx, skip), sorted(x.lower() for x in pats)):
        c = ctx.canon(path)
        src = shelf.record_of(c) if os.path.basename(c) == "ABSTRACT.md" else None
        for i in dict.fromkeys(i for i, _, _ in cited(ctx, path, line, shelf) if i in ids):
            e = (src["id"] if src else c, "cites", i, "%s:%d" % (c, n))
            if e not in out:
                out.append(e)
    for r in recs:
        out += [e for e in usage(ctx, r, edges=True) if e not in out]
    return out


# --- kg map, kg decisions, kg check --obsolete -------------------------------------------------------

def _table(path):
    """The rows of a project map ({column: cell}) that have a project and a track."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    cols = [c.strip() for c in lines[0].split("\t")] if lines else []
    rows = [dict(zip(cols, [c.strip() for c in l.split("\t")] + [""] * len(cols))) for l in lines[1:]
            if l.strip() and not l.startswith("#")]                     # a comment, as the map's reader skips it
    return [r for r in rows if r.get("project") and re.match(r"/\S+\.md(#.*)?$", r.get("track") or "")]


def _map_path(ctx):
    return expand(ctx.src.get("map") or os.path.join(ctx.home, "desk", "projects.tsv"), ctx.m.base) if ctx.home else ""


def _map_items(ctx):
    """[(type, line, key, names, row)] for the map's projects, knowledge rows and shelves (kg's nodes of those types)."""
    v = ctx.v
    m, out = ctx.m, []
    for r in _table(_map_path(ctx)):
        if r["project"] not in m.projects:
            continue                                        # a project the memory hides
        names = [r["project"]] + [w for w in re.split(r"[\s,、/・]+", r.get(v.map_aliases, "")) if w]
        out.append(("project", 0, "project:" + r["project"], names, v.map_project_row % (
            r["project"], r.get(v.map_aliases, ""), r["track"], r.get(v.map_domain, ""), r.get(v.map_description, ""))))
    kdirs = ([ctx.kn] if ctx.kn and os.path.isdir(ctx.kn) else []) + sorted(
        os.path.join(ctx.kn, d) for d in (os.listdir(ctx.kn) if ctx.kn and os.path.isdir(ctx.kn) else ())
        if os.path.isdir(os.path.join(ctx.kn, d)) and not d.startswith("."))
    for d in kdirs:
        idx = os.path.join(d, "INDEX.md")
        if not os.path.isfile(idx) or ctx.hidden(idx):
            continue
        for n, l in enumerate(read(idx).split("\n"), 1):
            mm = re.match(r"- \[([\w.+-]+\.md)\]\(([^)]+)\)\s*·\s*(.*)$", l)
            if not mm or mm.group(1) == "INDEX.md":
                continue
            f = ctx.canon(os.path.join(d, mm.group(1)))
            al = re.search(v.alias_pattern() + r"\s*(.+)$", l)
            aliases = [a for a in re.split(r"\s*[,、，;；]\s*", " ".join(al.group(1).split()).rstrip("。")) if a] if al else []
            when = re.split(r"\s*·\s*" + v.alias_pattern(), mm.group(3))[0].strip()
            out.append(("knowledge", n, "knowledge:" + mm.group(1),
                        [os.path.basename(f), os.path.splitext(os.path.basename(f))[0]] + aliases,
                        v.map_knowledge_row % (f, when, ", ".join(aliases))))
    idx = os.path.join(ctx.shelf, "INDEX.md") if ctx.shelf else ""
    if idx and os.path.isfile(idx) and not ctx.hidden(idx):
        for n, l in enumerate(read(idx).split("\n"), 1):
            mm = re.match(r"\|\s*\[([^\]]+)\]\(\1/INDEX\.md\)\s*\|\s*([^|]*)\|", l)
            if mm:
                out.append(("shelf", n, "shelf:" + mm.group(1), [mm.group(1)], v.map_shelf_row % (
                    mm.group(1), mm.group(2).strip(), ctx.canon(os.path.join(ctx.shelf, mm.group(1), "INDEX.md")))))
    out.sort(key=lambda x: (x[0] != "project", x[0], x[1], x[2]))
    return out


def named(text, names):
    alt = "|".join(sorted({re.escape(n) for n in names if n}, key=len, reverse=True))
    return bool(alt) and re.search(r"(?<![A-Za-z0-9_])(%s)(?![A-Za-z0-9_])" % alt, text, re.I) is not None


def map_rows(m, words=None):
    """kg map: the map's rows (projects, knowledge files, shelves); with words, only the rows whose name or alias they
    name (as the hooks pick them)."""
    items = _map_items(Ctx(m))
    text = " ".join(words or [])
    return [row for _, _, _, names, row in items if not words or named(text, names)]


def _states(m, project, records=None):
    """{decision id: (kg state, [successors])} for a project's decisions, and the ids of the active ones, as kg derives
    them from the archive headings and references in decision lines."""
    v = m.words
    records = m.records.values() if records is None else records
    recs = [r for r in records if r["project"] == project and r["kind"] == "decision"]
    inactive = {"superseded": v.state_superseded, "retired": v.state_retired_history,
                "corrected": v.state_corrected, "retracted": v.state_retracted}
    state, succ = {}, {}
    for r in recs:
        if r["status"] in inactive:
            state[r["id"]] = inactive[r["status"]]
            by = r.get("links", {}).get("replaced_by")
            if by:
                rel = "corrects" if r["status"] == "corrected" else "supersedes"
                succ.setdefault(r["id"], []).append("%s %s" % (rel, by))
            elif r["status"] == "retracted":
                succ.setdefault(r["id"], []).append("retracts %s:retract:%s:%s" % (project, _changed(r), short(r["title"])))
    for r in recs:                                          # as writer.replaced_in_place reads them
        if r["status"] == "pending":                        # a pending decision replaces nothing yet
            continue
        for g in sources.change_references(r["text"], v):
            for d in re.findall(r"D(\d+)", g.group("ids")):
                k = "%s:D%s" % (project, d)
                rel = "corrects" if g.group("action") == v.correct_reference else "supersedes"
                new = v.state_corrected if rel == "corrects" else v.state_superseded
                state[k] = v.state_retracted if state.get(k) == v.state_retracted else v.state_corrected if v.state_corrected in (state.get(k), new) else new
                if "%s %s" % (rel, r["id"]) not in succ.get(k, []):
                    succ.setdefault(k, []).append("%s %s" % (rel, r["id"]))
    for k in succ:                                          # kg lists them by the replacing record
        succ[k].sort(key=lambda x: x.split(" ", 1)[1])
    return recs, state, succ


def _changed(r):
    m = re.match(r"(\d{4}-\d{2}-\d{2})", r.get("title", ""))
    return m.group(1) if m else r.get("date", "")


def active_decisions(m, project, records=None):
    recs, state, _ = _states(m, project, records)
    return [r for r in recs if r["status"] == "active" and r["id"] not in state
            and re.fullmatch(r"[^:]+:D\d+", r["id"])
            and not re.search(r"(?:^|\s·\s*)" + re.escape(m.words.hold_marker), r["text"])]


def _decision_row(v, d):
    from . import premises
    return "%s\t%s\t%s%s\t%s\t%s" % (d["id"], d["date"], v.state_active, v.choice_tag(d.get("by")) + premises.tag(v, d.get("check"), d.get("challenge")), d["text"], d["source"])


def decisions(m, project, offset=0, limit_chars=10000):
    """kg decisions: the active decisions of a project (id, date, first line), within limit_chars characters from offset:
    {"project", "total", "offset", "decisions": [{"id", "date", "text", "source", "by", "user"?, "check"?, "challenge"?}],
    "next_offset"?}.
    ``check`` names the premises that changed, ``challenge`` the objection the user has not decided."""
    from . import premises
    v = m.words
    p = m.resolve(project)
    active, changes = active_decisions(m, p), premises.Changes(m)
    active.sort(key=lambda r: int(r["id"].rsplit("D", 1)[1]))
    if offset < 0 or offset > len(active):
        raise ValueError(tx("offset must be 0 to %d") % len(active))
    out, size, n = [], 0, offset
    for r in active[offset:]:
        first = r["text"].splitlines()[0] if r["text"] else ""
        if len(first) > 1000:
            first = first[:1000] + v.full_text_at_source
        item = {"id": r["id"], "date": r["date"] or v.date_unrecorded, "text": first, "by": r.get("by"),
                "source": "%s:%d" % (r["source"]["path"], r["source"]["line"])}
        check = premises.to_check(changes, r, v)
        if check:
            item["check"] = check
        marks = premises.Marks(r["text"], v)
        if marks.detail("user"):
            item["user"] = marks.detail("user")
        challenge = marks.open()
        if challenge:
            item["challenge"] = challenge
        row = _decision_row(v, item)
        if out and size + len(row) > limit_chars - PAGE:    # one row at least, so that the next page moves on
            break
        out.append(item)
        size += len(row) + 1
        n += 1
    res = {"project": p, "total": len(active), "offset": offset, "decisions": out}
    if n < len(active):
        res["next_offset"] = n
    return res


# --- the record lines: history, search and related decisions (kg history, search, related) ---------------

LINE_KINDS = ("D", "×", "S", "log", "incident")
RELATED_MIN, RELATED_COMMON, RELATED_TOP, RELATED_MAX = 0.08, 0.05, 3, 450
LINE_WIDTH = 160
DPREFIX = re.compile(r"^(?:- )?D\d+ \d{4}-\d{2}-\d{2}\s*·?\s*")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _fold(s):
    return unicodedata.normalize("NFKC", s).lower()


def first_line(text, limit=1000):
    """A decision line's first line without its number and date, cut at ``limit`` characters."""
    first = DPREFIX.sub("", (text.splitlines() or [""])[0])
    return first[:limit] + "…" if len(first) > limit else first


def grams(text):
    """The units of a text: each word of two characters, and every 3 characters of longer words (so a Japanese
    phrase without spaces still matches)."""
    out = {}
    for c in re.findall(r"[^\W_]+", _fold(text)):
        for u in ([c] if len(c) == 2 else [c[i:i + 3] for i in range(len(c) - 2)]):
            out[u] = 1
    return list(out)


def cut(text, units, width=LINE_WIDTH):
    """The text on one line, at most ``width`` characters, starting a little before the first unit it contains."""
    s = " ".join(text.split())
    if len(s) <= width:
        return s
    low = s.lower()
    at = min([i for i in (low.find(u) for u in units) if i >= 0] or [0])
    a = max(0, min(at - 20, len(s) - width))
    return ("…" if a else "") + s[a:a + width] + ("…" if a + width < len(s) else "")


def _line(path, n, cache):
    if path not in cache:
        cache[path] = sources.read_lines(path) or []
    lines = cache[path]
    return lines[n - 1] if 0 < n <= len(lines) else ""


def log_entries(path):
    """[(line, date, "log" or "incident", title and body)] of a LOG file's dated entries."""
    out, cur = [], None
    for n, line in enumerate(sources.read_lines(path) or [], 1):
        if line.startswith("## "):
            mm, cur = LOGH.match(line), None
            if mm:
                title = mm.group(2).strip()
                cur = [n, mm.group(1), "incident" if re.match(r"incident\b", title, re.I) else "log", [title]]
                out.append(cur)
        elif cur and line.strip():
            cur[3].append(re.sub(r"^- ", "", line.strip()))
    return [(n, d, k, "\n".join(ls)) for n, d, k, ls in out]


def line_records(m, kinds=LINE_KINDS):
    """[(project, kind, number or date, date, path, line, text)]: the active D, × and S lines in path and line
    order, then the entries of each project's LOG.md and log/YYYY-MM.md in path order."""
    v = m.words
    marks, cache = [], {}
    for p in sorted(m.projects):
        _, state, _ = _states(m, p)
        for r in m.records.values():
            if r["project"] != p or r.get("store"):
                continue
            kind = {"decision": "D", "rejection": "×"}.get(r["kind"])
            if r["kind"] == "constraint" and re.search(r":S\d+$", r["id"]):
                kind = "S"
            if kind not in kinds or r["status"] != "active" or r["id"] in state:
                continue
            if kind == "D" and re.search(r"(?:^|\s·\s*)" + re.escape(v.hold_marker), r["text"]):
                continue
            path, n = r["source"]["path"], r["source"]["line"]
            text = _line(path, n, cache).strip()
            mm = re.match(r"(?:- )?([DS]\d+)", text)
            date = (DATE.findall(text) or [""])[0]
            marks.append((p, kind, mm.group(1) if mm else date, date, path, n, text[2:] if text.startswith("- ") else text))
    marks.sort(key=lambda x: (x[4], x[5]))
    logs = {}
    if "log" in kinds or "incident" in kinds:
        for p in sorted(m.projects):
            root = m.projects[p]["records"]
            ld = os.path.join(root, "log")
            months = sorted(f for f in (os.listdir(ld) if os.path.isdir(ld) else []) if re.fullmatch(r"\d{4}-\d{2}\.md", f))
            for path in [os.path.join(root, "LOG.md")] + [os.path.join(ld, f) for f in months]:
                if os.path.isfile(path) and not m._excluded(path):
                    logs.setdefault(path, p)
    out = marks
    for path in sorted(logs):
        out += [(logs[path], k, d, d, path, n, t) for n, d, k, t in log_entries(path) if k in kinds]
    return out


def _hidden(m, path):
    if getattr(m, "zones_unreadable", False):           # the list of hidden roots could not be read: hide every text
        return True
    rp = os.path.realpath(path)
    return any(x == r or x.startswith(r + "/") for r in m.hidden_roots for x in (path, rp))


def overlap_weights(size, frequencies):
    """Give more weight to words found in fewer records."""
    return {u: math.log(1 + size / count) for u, count in frequencies.items()}


def overlap_score(shared, weights, left_weight, right_weight):
    """Normalize the shared words' weight by the geometric mean of the two records' weights."""
    return sum(weights[u] for u in shared) / math.sqrt(left_weight * right_weight)


def _nearest(docs, text):
    q = grams(text)
    sets = [set(grams(DPREFIX.sub("", x[6]))) for x in docs]
    df = dict.fromkeys(q, 1)
    for s in sets:
        for u in s:
            df[u] = df.get(u, 0) + 1
    n = len(docs) + 1
    top = max(5, RELATED_COMMON * n)                     # units in many lines say nothing about the subject
    w = overlap_weights(n, {u: k for u, k in df.items() if k <= top})
    wq = sum(w[u] for u in q if u in w)
    hits = []
    for x, s in zip(docs, sets):
        g = [u for u in q if u in s and u in w]
        if len(g) >= 2:
            hits.append((overlap_score(g, w, wq, sum(w[u] for u in s if u in w)), x, g, w))
    hits.sort(key=lambda h: h[1][3], reverse=True)
    hits.sort(key=lambda h: -round(h[0], 6))
    return hits


def related(m, d, text, head, top=RELATED_TOP, limit=RELATED_MAX):
    """Up to ``top`` active decisions of projects other than the one at directory ``d`` on the subject of ``text``,
    as ``head`` and one row each within ``limit`` characters: ([head, rows…] or [], [record ids])."""
    from . import premises
    docs = line_records(m, ("D",))
    d = os.path.realpath(d)
    own = {p for p, v in m.projects.items() if os.path.realpath(v["root"]) == d}
    docs = [x for x in docs if x[0] not in own and not os.path.realpath(x[4]).startswith(d + "/")]
    hits = [h for h in _nearest(docs, text) if h[0] >= RELATED_MIN]
    hits = [h for h in hits if os.path.isfile(h[1][4])][:top]
    if not hits:
        return [], []
    room = (limit - len(head) - 1) // len(hits) - 1
    rows, ids = [], []
    for _, (pj, kind, ident, date, path, line, t), g, w in hits:
        rid = "%s:%s" % (pj, ident)
        row = "%s %s %s:%d" % (pj, ident, path, line)
        if not _hidden(m, path):
            row += m.words.choice_tag(m.records.get(rid, {}).get("by"))
            challenge = premises.Marks(t, m.words).open()
            over = len(row + premises.tag(m.words, [], challenge)) - room
            if challenge and over > 0:                      # the reason is cut before the row is dropped
                challenge = challenge[:max(0, len(challenge) - over - 1)] + "…"
            row += premises.tag(m.words, [], challenge)
            if room - len(row) - 3 >= 20:
                row += " " + cut(DPREFIX.sub("", t), sorted(g, key=lambda u: -w[u]), room - len(row) - 3)
        rows.append(row)
        ids.append(rid)
    while rows and len("\n".join([head] + rows)) > limit:
        rows.pop()
        ids.pop()
    return ([head] + rows if rows else []), ids


def same_project_related(m, project, text, head, skip_ids=(), top=RELATED_TOP, limit=RELATED_MAX):
    """Up to ``top`` active decisions of ``project`` (excluding ``skip_ids``) on the subject of ``text``,
    so recording a decision surfaces overlapping or conflicting decisions in other sections of the same project."""
    from . import premises
    skip = set(skip_ids)
    docs = [x for x in line_records(m, ("D",)) if x[0] == project and ("%s:%s" % (x[0], x[2])) not in skip]
    hits = [h for h in _nearest(docs, text) if h[0] >= RELATED_MIN]
    hits = [h for h in hits if os.path.isfile(h[1][4])][:top]
    if not hits:
        return [], []
    room = max(40, (limit - len(head) - 1) // len(hits) - 1)
    rows, ids = [], []
    for _, (pj, kind, ident, date, path, line, t), g, w in hits:
        rid = "%s:%s" % (pj, ident)
        row = "%s %s:%d" % (ident, path, line)
        if not _hidden(m, path):
            row += m.words.choice_tag(m.records.get(rid, {}).get("by"))
            challenge = premises.Marks(t, m.words).open()
            over = len(row + premises.tag(m.words, [], challenge)) - room
            if challenge and over > 0:
                challenge = challenge[:max(0, len(challenge) - over - 1)] + "…"
            row += premises.tag(m.words, [], challenge)
            if room - len(row) - 3 >= 20:
                row += " " + cut(DPREFIX.sub("", t), sorted(g, key=lambda u: -w[u]), room - len(row) - 3)
        rows.append(row)
        ids.append(rid)
    while rows and len("\n".join([head] + rows)) > limit:
        rows.pop()
        ids.pop()
    return ([head] + rows if rows else []), ids


def _replaced_heads(m, p):
    """Map each pair of old and new decision IDs to the date in the archive heading."""
    out, cur = {}, None
    root = m.projects.get(p, {}).get("root", "")
    for line in sources.read_lines(os.path.join(root, "log", "decisions_replaced.md")) or []:
        if line.startswith("## "):
            mm = re.match(m.words.history_replaced_pattern, line)
            cur = (mm.group(1), "%s:D%s" % (p, mm.group(2))) if mm else None
            continue
        d = re.match(r"^(?:- )?D(\d+) \d{4}-\d{2}-\d{2}\b", line)
        if cur and d:
            out[("%s:D%s" % (p, d.group(1)), cur[1])] = cur[0]
    return out


def history(m, project, did):
    """The decisions linked to ``did`` by replacement, correction or retraction, in either direction:
    {"project", "nodes": [{"id", "date", "state", "text", "source"}] (by id), "edges": [{"date", "rel", "from", "to"}]}.
    A node without a line has state None; dates the records do not give are ""."""
    from . import premises
    v = m.words
    p = m.resolve(project)
    recs, state, succ = _states(m, p)
    cache, nodes = {}, {}
    for r in recs:
        st = state.get(r["id"]) or getattr(v, "state_" + r["status"], v.state_active)
        nodes[r["id"]] = (st, _line(r["source"]["path"], r["source"]["line"], cache) or r["text"], r["date"],
                          r["source"]["path"], r["source"]["line"], r)
    edges = set()
    for old, lst in succ.items():
        for x in lst:
            rel, new = x.split(" ", 1)
            edges.add((new, rel, old))
            if rel == "retracts" and new not in nodes:
                r = nodes[old][5] if old in nodes else None
                nodes[new] = (v.state_retracted, r["title"] if r else "", _changed(r) if r else "",
                              r["source"]["path"] if r else "", r["source"]["line"] if r else 0, None)
    links = {}
    for src, rel, dst in edges:
        links.setdefault(src, set()).add(dst)
        links.setdefault(dst, set()).add(src)
    start = "%s:%s" % (p, did)
    if start not in nodes and start not in links:
        raise ValueError(tx("no such decision: ") + start)
    seen, todo = set(), [start]
    while todo:
        k = todo.pop()
        if k not in seen:
            seen.add(k)
            todo.extend(links.get(k, set()) - seen)
    heads = _replaced_heads(m, p)
    out = {"project": p, "nodes": [], "edges": []}
    for k in sorted(seen):
        if k in nodes:
            st, text, date, path, line, record = nodes[k]
            item = {"id": k, "date": date or "", "state": st, "text": text, "source": "%s:%d" % (path, line)}
            if record and "by" in record:
                item["by"] = record["by"]
            challenge = premises.Marks(record["text"], v).open() if record and record["status"] == "active" else ""
            if challenge:
                item["challenge"] = challenge
            out["nodes"].append(item)
        else:
            out["nodes"].append({"id": k, "date": "", "state": None, "text": "", "source": ""})
    for src, rel, dst in sorted(edges):
        if src in seen and dst in seen:
            date = nodes[src][2] if src in nodes else ""
            r = nodes.get(dst, (None,) * 6)[5]
            if r is not None and r.get("links", {}).get("replaced_by") == src:
                date = _changed(r) or date
            out["edges"].append({"date": heads.get((dst, src), date) or "", "rel": rel, "from": src, "to": dst})
    return out


def decision_refs(text, names, home, known, scopes=(), local_ids=()):
    """The decisions a line cites: an explicit project or decision file first, then a run of numbers, else home."""
    prev, end = home, -1
    labels = "|".join(re.escape(p) for p in sorted(names, key=len, reverse=True))
    for m in re.finditer(r"(?<![A-Za-z0-9_$])D(\d+)(?![A-Za-z0-9_])", text):
        prefix, suffix = text[:m.start()], text[m.end():]
        if prefix.count('`') % 2:
            continue                                        # a D number inside inline code is not a citation
        if re.search(r"[A-Za-z0-9)]-$", prefix) and not re.search(r"(?<![A-Za-z0-9_])D\d+-$", prefix):
            continue                                        # dispersion / model suffix such as DFT-D3, B3LYP-D3, PBE0-D4
        if re.match(r"\(BJ\)|/[A-CE-Za-z]\d+\b", suffix):
            continue                                        # chemical / dataset notation such as D3(BJ) or D3/V3
        explicit = re.search(r"(?<![A-Za-z0-9_-])(" + labels + r")(?:\s*(?:の|は|：|:)\s*)?(?:DECISIONS\.md\s*)?(?:\s+S\d+\s*[、・,]\s*)?\s*$",
                             prefix, re.I) if labels else None
        path = re.search(r"/([^/` ]+)/DECISIONS\.md[` ]*の\s*$", prefix)
        log = re.search(r"(?<![\w-])(" + labels + r")/LOG\.md「[^」]*$", prefix, re.I) if labels else None
        lab = (path or explicit or log).group(1).lower() if path or explicit or log else ""
        if re.match(r"\s*型", suffix) or (not lab and m.group(1) in ("1", "2", "3") and
                (GRADE_BEFORE.search(prefix) or any(w in text for w in GRADE_WORDS)
                 or (GRADE_AFTER and GRADE_AFTER.match(suffix)))):
            continue
        if lab and lab not in names:
            continue
        if not lab and "D" + m.group(1) in local_ids:
            continue
        if lab:
            project = names[lab]
        elif end >= 0 and re.fullmatch(r"(?:[\s・、,/／と]|「[^」]*」|（[^）]*）)*", text[end:m.start()]):
            project = prev
        else:
            project = home
        if not lab and "%s:D%s" % (project, m.group(1)) not in known:
            candidates = [p for p in scopes if "%s:D%s" % (p, m.group(1)) in known]
            if len(candidates) == 1:
                project = candidates[0]
        yield "%s:D%s" % (project, m.group(1))
        prev, end = project, m.end()


def obsolete(m):
    """kg check --obsolete: lines of the tracks, skills, always-on rules and research rules that cite a replaced,
    corrected or retracted decision ("path:line<TAB>why<TAB>line"). Citations as history are listed too."""
    v = m.words
    ctx = Ctx(m)
    names = {}
    for n, p in sorted(m.projects.items()):
        for w in [n] + list(p["aliases"]):
            for x in re.split(r"[\s,、/・]+", w):
                if x:
                    names.setdefault(x.lower(), n)
    known = {r["id"] for r in m.records.values() if r["kind"] == "decision" and re.match(r"^[^:]+:D\d+$", r["id"])}
    invalid, succ = {}, {}
    for p in m.projects:
        _, st, sc = _states(m, p)
        invalid.update(st)
        succ.update(sc)
    default = ctx.src.get("decisions_project") or ""   # the project whose decisions the harness's own files cite
    out = []
    for path, label in ctx.files():
        if label.startswith("track:"):
            kind, project = "track", label[6:]
        elif label.startswith("harness:") and (ctx.under_home(path, "skills") or
                                               path in (os.path.join(ctx.home, "AGENTS.md"), os.path.join(ctx.home, "RESEARCH.md"))):
            kind, project = ("skill" if ctx.under_home(path, "skills") else "core"), ""
        else:
            continue
        text = read(path)
        scopes = {names[p.lower()] for p in re.findall(r"/([^/` ]+)/DECISIONS\.md", text) if p.lower() in names}
        local_ids = set(re.findall(r"^\| (D\d+) \|", text, re.M))
        owner = os.path.relpath(path, os.path.join(ctx.home, "skills")).split(os.sep)[0] if kind == "skill" else ""
        owners = {p for name, p in names.items() if owner == name or owner.startswith(name + "-")}
        home = project or (next(iter(owners)) if len(owners) == 1 else default)
        fence = False
        for n, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith(("```", "~~~")):
                fence = not fence
                continue
            if fence:
                continue
            hits = sorted(set(decision_refs(line, names, home, known, scopes, local_ids)) & invalid.keys())
            if hits:
                why = "; ".join("%s %s -> %s" % (k, invalid[k], ", ".join(succ.get(k, [])) or v.no_successor) for k in hits)
                out.append("%s:%d\t%s\t%s" % (path, n, why, line))
    return out


# --- the command line --------------------------------------------------------------------------------

def register(sub):
    s = sub.add_parser("refs", help=tx("what points to a knowledge file, a skill, a shelf record or a path; papers cited and used"))
    s.add_argument("target", nargs="?", help=tx("a name, an alias or a path"))
    s.add_argument("--check", action="store_true", help=tx("placement and broken references"))
    s.add_argument("--cites", metavar="FILE", help=tx("the papers FILE cites"))
    s.add_argument("--used-in", metavar="PAPER", dest="used_in", help=tx("the records that cite PAPER (DOI, arXiv ID, record name or path)"))
    s.add_argument("--edges", action="store_true", help=tx("with --cites or --used-in: source, relation, target, file:line"))
    s = sub.add_parser("map", help=tx("the map's project, knowledge and shelf rows"))
    s.add_argument("words", nargs="*")
    s = sub.add_parser("decisions", help=tx("the active decisions of a project, one line each"))
    s.add_argument("project")
    s.add_argument("--offset", type=int, default=0)
    s = sub.add_parser("history", help=tx("the replacements, corrections and retractions around a decision"))
    s.add_argument("project")
    s.add_argument("decision", metavar="D<n>")
    s = sub.add_parser("dependents", help=tx("the active decisions that rest on or cite a decision"))
    s.add_argument("project")
    s.add_argument("decisions", metavar="D<n>", nargs="+")
    s = sub.add_parser("related", help=tx("active decisions of other projects on the subject of the text on stdin"))
    s.add_argument("dir", help=tx("the directory of the project the text belongs to"))


def _say(lines):
    if lines:
        sys.stdout.write("\n".join(lines) + "\n")


def run(m, a):
    v = m.words
    if a.cmd == "map":
        m.projects_only()                                   # the map, knowledge and shelf indexes: no record is read
    elif a.cmd in ("decisions", "history"):
        m = m.light(project=a.project)                      # only the requested project's record files are read
        m.refresh()
    elif a.cmd in ("related", "dependents"):
        m = m.light()                                       # the projects' record files are all they read
        m.refresh()
    else:
        m.refresh()
    if a.cmd == "map":
        _say(map_rows(m, a.words))
        return 0
    if a.cmd == "decisions":
        try:
            res = decisions(m, a.project, a.offset)
        except Exception as e:                              # unknown project, bad offset
            print(tx("labmemo: %s") % e, file=sys.stderr)
            return 2
        lines = [v.decisions_total % (res["project"], res["total"], res["offset"])]
        lines += [_decision_row(v, d) for d in res["decisions"]]
        if "next_offset" in res:
            lines.append(v.decisions_next % (res["project"], res["next_offset"]))
        _say(lines)
        return 0
    if a.cmd == "dependents":
        from . import premises
        from .writer import Writer
        try:
            p = m.resolve(a.project)
            if not all(re.fullmatch(r"D\d+", x) for x in a.decisions):
                raise ValueError(tx("give the decision as D<n>"))
            ids = ["%s:%s" % (p, x) for x in a.decisions]
            changes = premises.Changes(m)
            missing = [x for x in ids if not changes.known(x)]
            if missing:
                raise ValueError(tx("no such decision: ") + ", ".join(missing))
            roots = {os.path.realpath(q["root"]): n for n, q in m.projects.items()}
            dirs = Writer(m, related=False)._number_dirs(m.projects[p]["root"])[1:]
            partners = {roots[os.path.realpath(x)]: [p] for x in dirs if os.path.realpath(x) in roots}
        except Exception as e:                              # unknown project or decision
            print(tx("labmemo: %s") % e, file=sys.stderr)
            return 2
        _say(premises.rows(m, premises.dependents(m, dict.fromkeys(ids, ""), partners)) or
             [v.premise_none % v.id_separator.join(ids)])
        return 0
    if a.cmd in ("history", "related"):
        try:
            if a.cmd == "history":
                if not re.fullmatch(r"D\d+", a.decision):
                    raise ValueError(tx("give the decision as D<n>"))
                res = history(m, a.project, a.decision)
                from . import premises
                _say(["%s\t%s\t%s%s\t%s\t%s" % (x["id"], x["date"] or "-", x["state"] or "-",
                                                 v.choice_tag(x.get("by")) + premises.tag(v, [], x.get("challenge")),
                                                 first_line(x["text"]), x["source"])
                      for x in res["nodes"]] +
                     ["%s\t%s\t%s -> %s" % (e["date"] or "-", e["rel"], e["from"], e["to"]) for e in res["edges"]])
            else:
                _say(related(m, a.dir, sys.stdin.read(), v.related_head)[0])
        except ValueError as e:
            print(tx("labmemo: %s") % e, file=sys.stderr)
            return 2
        return 0
    if (a.cites or a.used_in) and (a.check or a.target):
        print(tx("labmemo refs: give one of NAME, --check, --cites FILE or --used-in PAPER"), file=sys.stderr)
        return 2
    if a.cites:
        if a.edges:
            rows = ["\t".join(map(str, e)) for e in edges(m, cites_path=a.cites)]
        else:
            rows = ["%d\t%s\t%s\t%s" % (x["line"], x["paper"], x["record"], x["title"]) for x in cites(m, a.cites)]
        if not rows:
            print(v.refs_no_citation % a.cites, file=sys.stderr)
            return 1
        _say(rows)
        return 0
    if a.used_in:
        if a.edges:
            rows = ["\t".join(map(str, e)) for e in edges(m, used_in_paper=a.used_in)]
            if not rows:
                print(v.refs_no_usage % a.used_in, file=sys.stderr)
                return 1
            _say(rows)
            return 0
        res = used_in(m, a.used_in)
        if not res:
            print(v.refs_no_paper % a.used_in,
                  file=sys.stderr)
            return 1
        if not res["lines"] and not res["usage"]:
            print(v.refs_no_usage % a.used_in, file=sys.stderr)
            return 1
        lines = [v.refs_paper_heading % x for x in res["papers"]] + [v.refs_citing_records % len(res["lines"])]
        lines += ["%s\t%s" % (x["source"], x["line"]) for x in res["lines"]]
        for g in res["usage_groups"]:
            lines += [v.refs_abstract_usage % len(g)] + g
        _say(lines)
        return 0
    if a.edges:
        print(tx("labmemo refs: --edges goes with --cites or --used-in"), file=sys.stderr)
        return 2
    if a.check:
        _say(refs_check(m))
        return 0
    if not a.target:
        print(tx("labmemo refs: give a name, an alias or a path (or --check, --cites FILE, --used-in PAPER)"), file=sys.stderr)
        return 2
    rows = pointing_to(m, a.target)
    if not rows:
        print(v.refs_no_target % a.target, file=sys.stderr)
        return 1
    _say(["%s\t%s\t%s" % (x["source"].rsplit(":", 1)[0], x["source"].rsplit(":", 1)[1], x["target"]) for x in rows])
    return 0
