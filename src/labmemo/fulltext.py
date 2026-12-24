"""Full text: the papers' page text, past sessions, and the upkeep of a shelf of papers.

- ``papers``: search the per-page text of the shelf's PDFs (``<store>/pages/<pdf path>.txt``, line n = physical page n),
  the ABSTRACT.md files and CATALOG.tsv, with the query language of the harness's bookshelf-search, ranked by BM25
  over pages and lines (a paper takes its best unit's score).
- ``update_pages``: extract the page text of new or changed PDFs (needs pypdf).
- ``sessions``: list past Claude Code or Codex sessions, newest first, optionally only those whose user messages
  contain a text. The user messages of each log are cached under ``<state_dir>/sessions/``; a log that grew is
  read only from where the last read stopped.
- ``catalog``: write the shelf's CATALOG.tsv (one row per record: a directory with a PDF or an ABSTRACT.md).
- ``inbox_check``: list the PDFs of an inbox that the shelf does not hold.

Standard library only: PDF reading uses PyMuPDF (fitz) or pypdf when one is importable. Files the configuration hides
(``Memory._excluded``) are never read, and their pages and rows are never shown.
"""

import concurrent.futures
import csv
import datetime
import glob
import hashlib
import json
import math
import os
import re
import signal
import socket
import sys
import tempfile
import time
import unicodedata

from .i18n import tx
from . import ledger, sources, spaces
from .store import fcntl
from .core import expand
from .words import JA

COMMANDS = ("papers", "sessions", "shelf")
K1, B = 1.2, 0.75
DASH = "-‐‑‒–—―−"
DOI_Q = re.compile(r"(?i)^(?:https?://(?:dx\.)?doi\.org/|doi:)?(10\.\d{4,9}/\S+)$")
ARXIV_Q = re.compile(r"(?i)^(?:arxiv:|https?://arxiv\.org/(?:abs|pdf)/)?(\d{4}\.\d{4,5}|[a-z][a-z.-]*/\d{7})(?:v\d+)?$")
DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>\[\]{}|`*，、。（）]+", re.I)   # Stop at Markdown delimiters or full-width punctuation.
ARXIV = re.compile(r"(?:arxiv[^0-9\n]{0,12}|eprint\s*=\s*[{\"])(\d{4}\.\d{4,5})(?!\d)", re.I)
YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
SESSION_CACHE = 3


class FulltextError(Exception):
    """A problem the caller reports (exit 2 on the command line)."""


# --- the shelves of the configuration ----------------------------------------------------------------

PROFILE_MARKER = None      # a file name: the ~/.claude-* directories holding it are Claude profiles whose sessions count

def shelves(m, *, writable_only=False):
    """[{"root", "store"}]: each shelf of papers in the config and where its page text is kept (a harness keeps it in
    <home>/state/bookshelf_text; a bookshelf source in its "pages" directory, else under the state directory)."""
    out, seen = [], set()
    for src in m.config.get("sources", []):
        if writable_only and src.get("readonly"):
            continue
        t = src.get("type")
        if t == "harness" and src.get("bookshelf", True):
            home = expand(src.get("home", "~/harness"), m.base)
            shelf = {"root": os.path.join(home, "bookshelf"), "store": os.path.join(home, "state", "bookshelf_text")}
        elif t == "bookshelf" and src.get("root"):
            root = expand(src["root"], m.base)
            store = expand(src["pages"], m.base) if src.get("pages") else \
                os.path.join(m.state_dir, "bookshelf_text", sources.h6(os.path.realpath(root)))
            shelf = {"root": root, "store": store}
        else:
            continue
        key = os.path.realpath(shelf["root"])
        if key not in seen and os.path.isdir(shelf["root"]):
            seen.add(key)
            out.append(shelf)
    return out


class _Hidden:
    """m._excluded with the harness's restricted lists loaded once, and a cache (it resolves symlinks)."""

    def __init__(self, m):
        self.m, self.seen, self.clear = m, {}, ()
        m._load_hidden()

    def clear_under(self, *roots):
        """Mark trees in which nothing can be hidden (no excluded path, glob, worker-only root or flagged file lies
        inside, above or across them), so their files need no check."""
        def near(a, b):
            return a == b or a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/")
        m, ok = self.m, []
        for root in roots:
            tops = {os.path.normpath(os.path.abspath(root)), os.path.realpath(root)}
            pats = []
            for p in list(m.exclude) + list(getattr(m, "space_exclude", ())):  # a glob counts from the directory before its first wildcard
                k = min([i for i in (p.find(c) for c in "*?[") if i >= 0], default=-1)
                pats.append(p if k < 0 else p[:k] if p[:k].endswith("/") else os.path.dirname(p[:k]))
            if not any(near(t, p or "/") for t in tops for p in pats) \
                    and not any(near(t, r) for t in tops for r in m.hidden_roots) \
                    and not any(f.startswith(t.rstrip("/") + "/") for t in tops for f in m.hidden_files):
                ok += [t.rstrip("/") + "/" for t in tops]
        self.clear = tuple(ok)

    def __call__(self, path):
        if self.clear and os.path.normpath(os.path.abspath(path)).startswith(self.clear) \
                and os.path.realpath(path).startswith(self.clear):        # a symlink out of the tree is checked
            return False
        if path not in self.seen:
            self.seen[path] = self.m._excluded(path)
        return self.seen[path]

    def dir(self, d):
        """Whether a directory is hidden as a whole (excluded, or a worker-only root)."""
        return self(os.path.join(d, ".labmemo-probe"))


# --- the query language (bookshelf-search) -------------------------------------------------------------

def terms(query):
    """A query -> terms: {"text", "kind" (word, phrase, doi, arxiv), "rx" (a Python pattern), "lit" (characters every
    matching line contains; lower-cased for case-insensitive terms)}.

    Words are AND-ed; "…" is a phrase whose words may be separated by any spaces, newlines or dashes; a term with a
    capital letter is case-sensitive; a term starting with a letter or digit matches at the start of a word; dashes
    (– — ‐ …) count as -; DOIs and arXiv IDs are identifiers."""
    out = []
    for m in re.finditer(r'"([^"]+)"|(\S+)', unicodedata.normalize("NFKC", query)):
        t = (m.group(1) or m.group(2)).strip()
        if not t:
            continue
        d, a = DOI_Q.match(t), ARXIV_Q.match(t)
        if m.group(2) and d:
            v = d.group(1).rstrip(".,;:").lower()
            out.append({"text": v, "kind": "doi", "rx": r"(?i)(?<![\w.])" + re.escape(v) + r"(?![\w/-])", "lit": v})
            continue
        if m.group(2) and a:
            v = a.group(1).lower()
            out.append({"text": v, "kind": "arxiv", "rx": r"(?i)(?<!\d)" + re.escape(v) + r"(?!\d)", "lit": v})
            continue
        words = re.split(r"[%s\s]+" % DASH, t) if m.group(1) else [t]
        sep = r"[%s\s]+" % DASH
        body = sep.join("".join("[%s]" % DASH if c in DASH else re.escape(c) for c in w) for w in words if w)
        if not body:
            continue
        head = r"\b" if re.match(r"[A-Za-z0-9]", t) else ""
        case = "" if re.search(r"[A-Z]", t) else "(?i)"
        lit = next((w for w in re.split(r"[%s\s]+" % DASH, t) if w), None)
        if lit is None:                                 # a word made only of dashes
            continue
        out.append({"text": t, "kind": "phrase" if m.group(1) else "word", "rx": case + head + body,
                    "lit": lit.lower() if case else lit})
    return out


def _catalog_cols(v):
    return [v.catalog_path, v.catalog_author, v.catalog_year, v.catalog_title, "DOI", "arXiv ID", v.catalog_medium,
            v.catalog_name, "PDF DOIs"]


CATALOG_COLS = _catalog_cols(JA)


def _catalog_rows(root, v):
    """{record path: {"record", "name", "title", "doi": [...], "arxiv": [...]}} from <root>/CATALOG.tsv."""
    try:
        with open(os.path.join(root, "CATALOG.tsv"), encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f, delimiter="\t"))
    except OSError:
        rows = []
    out = {}
    for r in rows:
        path = (r.get(v.catalog_path) or next((x for k, x in r.items() if k and k.startswith("path") and x), "")).strip("/")
        if path:
            out[path] = {"record": path, "name": r.get(v.catalog_name) or os.path.basename(path), "title": r.get(v.catalog_title) or "",
                         "doi": [d.lower() for d in re.split(r"[;,\s]+", r.get("DOI") or "") if d],
                         "arxiv": [re.sub(r"v\d+$", "", a.lower()) for a in re.split(r"[;,\s]+", r.get("arXiv ID") or "") if a]}
    return out


def _record_of(rel, cat):
    """A path inside the shelf -> the record (a CATALOG.tsv path) holding it, else the file's directory."""
    d = rel
    while d:
        if d in cat:
            return d
        d = os.path.dirname(d)
    return os.path.dirname(rel)


def _excerpt(line, spans):
    a = min(spans) if spans else 0
    lo = max(0, a - 60)
    s = line[lo:lo + 160]
    return ("…" if lo else "") + s + ("…" if lo + 160 < len(line) else "")


def _walk(root, name=None, suffix=None):
    """Files under root (hidden directories and files skipped), by exact name or suffix, sorted."""
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if not d.startswith("."))
        for f in sorted(fns):
            if not f.startswith(".") and (f == name if name else f.endswith(suffix)):
                out.append(os.path.join(dp, f))
    return out


def _lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().split("\n")
    except OSError:
        return []


def _manifest(store):
    try:
        with open(os.path.join(store, "manifest.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _search_shelf(shelf, ts, hidden, v):
    """Units of one shelf that hold a term: [(record, kind, rel, line no, line, tf)], the unit count N, the average
    page length, the catalog, whether page text exists."""
    root, store = shelf["root"], shelf["store"]
    pages = os.path.join(store, "pages")
    cat = {k: v for k, v in _catalog_rows(root, v).items() if not hidden.dir(os.path.join(root, k))}
    man = _manifest(store)
    low = [(t["rx"].startswith("(?i)"), t["lit"], re.compile(t["rx"][4:] if t["rx"].startswith("(?i)") else t["rx"]))
           for t in ts]
    lits = [(ci, lit) for ci, lit, _ in low]

    any_ci = any(ci for ci, _ in lits)

    def scan(text, record, kind, rel, out, first=1):
        lower = text.lower() if any_ci else text
        if not any(lit in (lower if ci else text) for ci, lit in lits):
            return
        for n, line in enumerate(text.split("\n"), first):
            if not line:
                continue
            lo = line.lower() if any_ci else line
            tf = [len(p.findall(x)) if lit in x else 0 for ci, lit, p in low for x in [lo if ci else line]]
            if any(tf):
                rec = record(n, line) if callable(record) else record
                if rec is not None:
                    out.append((rec, kind, rel, n, line, tf))

    hidden.clear_under(root, store)
    units = []
    if os.path.isdir(pages):
        listed = sorted(os.path.join(pages, rel + ".txt") for rel in ((man or {}).get("pdfs") or {}))
        for path in (listed if man and man.get("pdfs") else _walk(pages, suffix=".txt")):
            rel = os.path.relpath(path, pages)[:-len(".txt")]
            rec = _record_of(rel, cat)
            if hidden(path) or hidden(os.path.join(root, rel)) or hidden.dir(os.path.join(root, rec)):
                continue
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            scan(text.rstrip("\n"), rec, "page", rel, units)
    abstract_lines = 0
    for path in _walk(root, name="ABSTRACT.md"):
        rel = os.path.relpath(path, root)
        rec = _record_of(rel, cat)                     # without a catalog row: the ABSTRACT.md's own directory
        if hidden(path) or hidden.dir(os.path.join(root, rec)):
            continue
        text = "\n".join(_lines(path))
        abstract_lines += sum(1 for x in text.split("\n") if x.strip())
        scan(text, rec, "abstract", rel, units)
    catalog_path = os.path.join(root, "CATALOG.tsv")
    if not hidden(catalog_path):
        scan("\n".join(_lines(catalog_path)),
             lambda n, line: line.split("\t", 1)[0].strip("/") if line.split("\t", 1)[0].strip("/") in cat else None,
             "catalog", "CATALOG.tsv", units)
    n = ((man or {}).get("text_pages") or 0) + len(cat) + abstract_lines
    avg = max((man or {}).get("avg_page_chars") or 3000.0, 1.0)
    return units, n, avg, cat, man is not None


def papers(m, words, any_=False, limit=10):
    """Papers whose page text, ABSTRACT.md or catalog row holds the words, best first.

    {"results": [{"id", "record", "name", "title", "doi", "arxiv", "pdf", "page", "snippet", "score",
    "identifier_match", "matched_terms", "pages", "metadata"}], "total", "terms", "mode", "note"?}"""
    query = words if isinstance(words, str) else " ".join(words)
    ts = terms(query)
    if not ts:
        raise FulltextError(tx("no words to search for"))
    limit = max(1, min(int(limit or 10), 50))
    hidden = _Hidden(m)
    pys = [re.compile(t["rx"]) for t in ts]
    allp, notes = {}, []
    for shelf in shelves(m):
        units, n_units, avg, cat, has_pages = _search_shelf(shelf, ts, hidden, m.words)
        if not has_pages:
            notes.append(tx("no page text in %s (run `labmemo papers --update`); searched CATALOG.tsv and ABSTRACT.md only")
                         % shelf["store"])
        ids = sources.paper_ids(sources.shelf_papers(shelf["root"], m.words))
        df = [sum(1 for u in units if u[5][i]) for i in range(len(ts))]
        idf = [math.log(1 + (n_units - d + 0.5) / (d + 0.5)) if d <= n_units else 0.01 for d in df]
        for u in units:
            tf = u[5]
            L = len(u[4])
            s = sum(idf[i] * f * (K1 + 1) / (f + K1 * (1 - B + B * L / avg)) for i, f in enumerate(tf) if f)
            key = (shelf["root"], u[0])
            p = allp.setdefault(key, {"score": 0.0, "terms": set(), "units": [], "ident": False, "shelf": shelf,
                                      "cat": cat, "ids": ids})
            p["score"] = max(p["score"], s)
            p["terms"] |= {i for i, f in enumerate(tf) if f}
            p["units"].append((s, u, tf))
            if u[1] == "catalog":
                info = cat.get(u[0], {})
                p["ident"] |= any(t["kind"] == "doi" and t["text"] in info.get("doi", []) or
                                  t["kind"] == "arxiv" and t["text"] in info.get("arxiv", []) for t, f in zip(ts, tf) if f)
    keep = [(k, p) for k, p in allp.items() if any_ or len(p["terms"]) == len(ts)]
    keep.sort(key=lambda x: (not x[1]["ident"], -x[1]["score"], x[0][1]))
    results = []
    for (root, rec), p in keep[:limit]:
        info = p["cat"].get(rec, {"name": os.path.basename(rec), "title": "", "doi": [], "arxiv": []})
        units = sorted((x for x in p["units"] if x[1][1] == "page"), key=lambda x: (-x[0], x[1][2], x[1][3]))
        other = sorted((x for x in p["units"] if x[1][1] != "page"), key=lambda x: (-x[0], x[1][3]))

        def show(x, root=root):
            s, u, tf = x
            spans = [mt.start() for pat in pys for mt in [pat.search(u[4])] if mt]
            d = {"kind": u[1], "score": round(s, 3), "terms": [ts[i]["text"] for i, f in enumerate(tf) if f],
                 "excerpt": _excerpt(u[4], spans)}
            if u[1] == "page":
                d.update(pdf=os.path.join(root, u[2]), page=u[3])
            else:
                d.update(file=os.path.join(root, u[2]), line=u[3])
            return d

        pages_ = [show(x) for x in units[:3]]
        meta = [show(x) for x in other[:2]]
        best = pages_[0] if pages_ else None
        results.append({"id": p["ids"].get(rec, "shelf:" + os.path.basename(rec)), "record": os.path.join(root, rec),
                        "name": info["name"], "title": info["title"],
                        "doi": info["doi"][0] if info["doi"] else "", "arxiv": info["arxiv"][0] if info["arxiv"] else "",
                        "pdf": best["pdf"] if best else "", "page": best["page"] if best else None,
                        "snippet": (best or (meta[0] if meta else {})).get("excerpt", ""),
                        "score": round(p["score"], 3), "identifier_match": p["ident"],
                        "matched_terms": [ts[i]["text"] for i in sorted(p["terms"])], "pages": pages_, "metadata": meta})
    out = {"results": results, "total": len(keep), "terms": [{k: t[k] for k in ("text", "kind")} for t in ts],
           "mode": "any" if any_ else "all"}
    if notes:
        out["note"] = "; ".join(notes)
    return out


# --- page text extraction (needs pypdf) ----------------------------------------------------------------

def _normalize_page(text):
    """A page's text -> one line (NFKC, English words split by a line-end hyphen joined, whitespace runs as one space)."""
    text = re.sub("[\ud800-\udfff]", "�", text)
    text = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", "", unicodedata.normalize("NFKC", text).replace("\x00", ""))
    return " ".join(text.split())


def _extract(pdf):
    """PDF -> (page lines, failures). A failed page is recorded and left empty; one PDF gets 180 seconds."""
    import pypdf

    def alarm(signum, frame):
        raise TimeoutError(tx("PDF extraction exceeded 180 seconds"))

    old = signal.signal(signal.SIGALRM, alarm)
    signal.alarm(180)
    lines, failures = [], []
    try:
        for n, page in enumerate(pypdf.PdfReader(pdf).pages, 1):
            try:
                lines.append(_normalize_page(page.extract_text() or ""))
            except TimeoutError:
                raise
            except Exception as e:
                lines.append("")
                failures.append({"page": n, "reason": "%s: %s" % (type(e).__name__, str(e)[:300])})
    except Exception as e:
        failures.append({"page": None, "reason": "%s: %s" % (type(e).__name__, str(e)[:300])})
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    return lines, failures


def _write_atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%s.%d.tmp" % (path, socket.gethostname().split(".")[0], os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _extract_one(job):
    root, pages, rel = job
    pdf = os.path.join(root, rel)
    st = os.stat(pdf)
    lines, failures = _extract(pdf)
    _write_atomic(os.path.join(pages, rel + ".txt"), "".join(x + "\n" for x in lines))
    return rel, {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "pages": len(lines),
                 "chars": sum(len(x) for x in lines), "empty_pages": sum(1 for x in lines if not x), "failures": failures}


def _pdfs(root):
    return [os.path.relpath(p, root) for p in _walk(root, suffix="") if p.lower().endswith(".pdf")]


def update_pages(m, workers=None):
    """Extract the page text of new and changed PDFs of every shelf; remove the text of PDFs that are gone.
    Returns {"shelves": [{"root", "pdfs", "extracted", "removed", "pdfs_with_failures", "seconds"}]}."""
    try:
        import pypdf
    except ImportError:
        raise FulltextError(tx("extracting page text needs pypdf: pip install pypdf"))
    hidden, out = _Hidden(m), []
    for shelf in shelves(m):
        t0 = time.time()
        root, store = shelf["root"], shelf["store"]
        pages = os.path.join(store, "pages")
        os.makedirs(pages, exist_ok=True)
        with open(os.path.join(store, "update.lock"), "a") as lock:
            try:
                if fcntl:                                 # not POSIX: the update runs without the lock
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise FulltextError(tx("another update of %s is running") % store)
            old = ((_manifest(store) or {}).get("pdfs")) or {}
            every = _pdfs(root)
            now = [rel for rel in every if not hidden(os.path.join(root, rel))]
            kept = {rel: old[rel] for rel in every if rel in old and rel not in now}   # hidden: not read, text kept
            todo = []
            for rel in now:
                st, info = os.stat(os.path.join(root, rel)), old.get(rel)
                if not info or [info.get("size"), info.get("mtime_ns")] != [st.st_size, st.st_mtime_ns] \
                        or not os.path.isfile(os.path.join(pages, rel + ".txt")):
                    todo.append(rel)
            new = dict(kept, **{rel: old[rel] for rel in now if rel in old and rel not in todo})
            if todo:
                with concurrent.futures.ProcessPoolExecutor(max_workers=max(1, workers or 4)) as pool:
                    for rel, info in pool.map(_extract_one, [(root, pages, rel) for rel in todo]):
                        new[rel] = info
            gone = sorted(set(old) - set(every))
            for rel in gone:                    # only the text made here; the shelf's PDFs are never touched
                try:
                    os.remove(os.path.join(pages, rel + ".txt"))
                except FileNotFoundError:
                    pass
            text_pages = sum(v["pages"] - v["empty_pages"] for v in new.values())
            man = {"extractor": "pypdf %s" % pypdf.__version__, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                   "total_pages": sum(v["pages"] for v in new.values()), "text_pages": text_pages,
                   "avg_page_chars": round(sum(v["chars"] for v in new.values()) / max(text_pages, 1), 1),
                   "pdfs": {rel: new[rel] for rel in sorted(new)}}
            _write_atomic(os.path.join(store, "manifest.json"), json.dumps(man, ensure_ascii=False, indent=1) + "\n")
        out.append({"root": root, "pdfs": len(every), "extracted": len(todo), "removed": gone,
                    "pdfs_with_failures": sum(1 for v in new.values() if v["failures"]), "seconds": round(time.time() - t0, 2)})
    return {"shelves": out}


# --- past sessions -----------------------------------------------------------------------------------

REPLY = "<send_user_message_question_reply>"


def _loads(s):
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return None


def _claude_records(d):
    """(cwd, user text) of one Claude record: prompts, messages typed while a turn runs, and AskUserQuestion answers."""
    c = (d.get("message") or {}).get("content")
    at, ans = d.get("attachment") or {}, d.get("toolUseResult")
    text = ""
    if d.get("type") == "user" and not d.get("isCompactSummary"):
        text = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or []
                                                     if isinstance(x, dict) and x.get("type") == "text")
    elif d.get("type") == "attachment" and at.get("type") == "queued_command" and (at.get("origin") or {}).get("kind") == "human":
        text = at.get("prompt") if isinstance(at.get("prompt"), str) else ""
    yield d.get("cwd", ""), text
    if d.get("type") == "user" and isinstance(ans, dict) and "questions" in ans and isinstance(ans.get("answers"), dict):
        for v in ans["answers"].values():
            yield "", str(v)
        for v in (ans.get("annotations") or {}).values():
            yield "", (v or {}).get("notes") or ""
    elif d.get("type") == "user" and isinstance(ans, str) and "The user wants to clarify these questions." in ans:
        for line in ans.splitlines():
            if line.startswith(("  Answer: ", "  User notes: ")):
                yield "", line.split(": ", 1)[1]


def _codex_records(d):
    """(cwd, user text) of one Codex rollout record: prompts and request_user_input answers."""
    pl = d.get("payload") or {}
    if d.get("type") == "session_meta":
        yield pl.get("cwd", ""), ""
    elif d.get("type") == "response_item" and pl.get("type") == "message" and pl.get("role") == "user":
        for x in pl.get("content") or []:
            t = x.get("text", "") if isinstance(x, dict) else ""
            if t.startswith(REPLY):
                t = " ".join(r.get("answer") or "" for r in _loads(t[len(REPLY):].rsplit("</", 1)[0]) or []
                             if isinstance(r, dict))
            yield "", t
    elif d.get("type") == "response_item" and pl.get("type") == "function_call_output" \
            and str(pl.get("output")).startswith('{"answers"'):
        for v in (_loads(pl["output"]) or {}).get("answers", {}).values():
            yield "", " ".join(v.get("answers") or []) if isinstance(v, dict) else ""


def _claude_wanted(line):
    """Whether a Claude log line (bytes) can hold user text; the others are skipped without decoding or parsing."""
    return b'"type":"user"' in line or b'"type": "user"' in line or b'"queued_command"' in line


def _codex_wanted(line):
    return (b'"role":"user"' in line or b'"role": "user"' in line or b'"session_meta"' in line
            or (b'"function_call_output"' in line and b"answers" in line))


def session_dirs(m, codex=False):
    """The directories holding the session logs: the config's "sessions": {"claude": [...], "codex": [...]}, else
    $CLAUDE_CONFIG_DIR or ~/.claude (with the profiles ~/.claude-* that hold a PROFILE_MARKER file, when one is set),
    or $CODEX_HOME or ~/.codex."""
    cfg = (m.config.get("sessions") or {}).get("codex" if codex else "claude")
    if cfg:
        return [expand(d, m.base) for d in cfg]
    if codex:
        return [expand(os.environ.get("CODEX_HOME") or "~/.codex")]
    home = expand(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
    out = [home]
    for d in sorted(glob.glob(os.path.realpath(home) + "-*/")) if PROFILE_MARKER else []:
        if os.path.exists(os.path.join(d, PROFILE_MARKER)):
            out.append(d.rstrip("/"))
    return out


def _session_files(m, codex):
    files = []
    for d in session_dirs(m, codex):
        pattern = os.path.join(d, "sessions", "**", "*.jsonl") if codex else os.path.join(d, "projects", "*", "*.jsonl")
        files += glob.glob(pattern, recursive=codex)
    stamped = []
    for f in files:
        try:
            st = os.stat(f)
        except OSError:
            continue
        stamped.append((st.st_mtime, f, st))
    stamped.sort(key=lambda x: (-x[0], x[1]))
    out, seen = [], set()
    for _, f, st in stamped:
        if os.path.basename(f) in seen:      # a copy of a log (made for resuming elsewhere)
            continue
        seen.add(os.path.basename(f))
        out.append((f, st))
    return out


def _parse_session(path, codex, start=0, cwd="", texts=None, *, patterns=ledger.SECRET_PATTERNS):
    """(cwd, [user texts], end) of a log read from byte ``start`` (a line start) to its last complete line; ``end`` is
    where the next read starts (the logs only grow)."""
    records, wanted = (_codex_records, _codex_wanted) if codex else (_claude_records, _claude_wanted)
    skip = ("<", "# AGENTS.md instructions") if codex else ("<", "This session is being continued")
    texts, pos = list(texts or []), start
    with open(path, "rb") as fh:
        fh.seek(start)
        for line in fh:
            if not line.endswith(b"\n"):            # a line still being written: read it next time
                break
            pos += len(line)
            if not wanted(line):
                continue
            d = _loads(line.decode("utf-8", "replace"))
            if not isinstance(d, dict):
                continue
            for c, text in records(d):
                cwd = cwd or c
                text = (text or "").strip()
                if text and not text.startswith(skip):
                    texts.append(ledger.redact(text, patterns))
    return cwd, texts, pos


def _session_cache_path(m, path, codex):
    return os.path.join(m.state_dir, "sessions", "codex" if codex else "claude", sources.h6(path) + "-" +
                        hashlib.sha256(path.encode("utf-8")).hexdigest()[6:18] + ".json")


def _tail(path, end, n=64):
    """Hash the n bytes before ``end`` to detect a rewrite without storing raw log text."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, end - n))
            return hashlib.sha256(f.read(min(n, end))).hexdigest()
    except OSError:
        return None


def _session_info(m, path, st, codex, patterns, policy):
    """(cwd, texts) of a log. The cache file keeps what was read; a log that grew is read only from where the last
    read stopped (its inode and the bytes before that point unchanged), any other change reads it again."""
    cache = _session_cache_path(m, path, codex)
    stamp = [st.st_size, st.st_mtime_ns]
    c = None
    try:
        with open(cache, encoding="utf-8") as f:
            c = json.load(f)
        if not (isinstance(c, dict) and c.get("v") == SESSION_CACHE and c.get("path") == path
                and c.get("redaction") == policy):
            c = None
        elif c.get("stamp") == stamp:
            return c["cwd"], c["texts"]
    except (OSError, ValueError, KeyError):
        c = None
    if c and c.get("ino") == st.st_ino and 0 < c.get("end", 0) <= st.st_size and _tail(path, c["end"]) == c.get("tail"):
        cwd, texts, end = _parse_session(path, codex, c["end"], c.get("cwd", ""), c.get("texts"), patterns=patterns)
    else:
        cwd, texts, end = _parse_session(path, codex, patterns=patterns)
    try:
        _write_atomic(cache, json.dumps({"v": SESSION_CACHE, "path": path, "stamp": stamp, "ino": st.st_ino, "end": end,
                                         "tail": _tail(path, end), "cwd": cwd, "texts": texts, "redaction": policy},
                                        ensure_ascii=False))
    except OSError:
        pass                                   # the cache is optional
    return cwd, texts


def _around(text, q, width=160):
    flat = " ".join(text.split())
    i = flat.lower().find(q.lower())
    lo = max(0, i - width // 3)
    return ("…" if lo else "") + flat[lo:lo + width] + ("…" if lo + width < len(flat) else "")


def sessions(m, query=None, codex=False, limit=20, seconds=None, status=None):
    """Past sessions, newest first: [{"path", "time", "mtime", "cwd", "size_kb", "first_prompt", "resume", "matches"?}].
    With ``query``, only sessions whose user messages contain it (case-insensitive), with up to 3 matching passages.
    Sessions whose working directory or log the configuration hides are left out. With ``seconds``, the scan stops after
    that long (a first scan of a large Codex history reads gigabytes); ``status`` (a dict) then gets "complete",
    "scanned" and "logs" (the logs read so far are cached, so the next call goes further)."""
    try:
        patterns = ledger.redaction_patterns(m.config)
    except ValueError as e:
        raise FulltextError(str(e)) from e
    policy = hashlib.sha256(json.dumps([(p.pattern, p.flags) for p in patterns]).encode()).hexdigest()
    hidden = _Hidden(m)
    limit = max(1, int(limit or 20))
    out = []
    files = list(_session_files(m, codex))
    t0, scanned = time.time(), 0
    if status is not None:
        status.update(complete=True, logs=len(files))
    for path, st in files:
        if seconds is not None and time.time() - t0 > seconds:
            if status is not None:
                status.update(complete=False)
            break
        scanned += 1
        if status is not None:
            status["scanned"] = scanned
        if hidden(path):
            continue
        cwd, texts = _session_info(m, path, st, codex, patterns, policy)
        if not texts or (cwd and hidden.dir(cwd)) or not spaces.holds(m, cwd):
            continue
        item = {"path": path, "time": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%m-%d %H:%M"),
                "mtime": datetime.datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds"),
                "cwd": cwd, "size_kb": st.st_size // 1024, "first_prompt": texts[0][:400]}
        if query is not None:
            hits = [t for t in texts if query.lower() in t.lower()]
            if not hits:
                continue
            item["matches"] = [_around(t, query) for t in hits[:3]]
        sid = os.path.basename(path)[:-6][-36:]
        if codex:
            item["resume"] = "codex resume %s" % sid
        else:
            prof = os.path.dirname(os.path.dirname(os.path.dirname(path)))
            exe = "CLAUDE_CONFIG_DIR=%s claude" % prof \
                if PROFILE_MARKER and os.path.exists(os.path.join(prof, PROFILE_MARKER)) else "claude"
            item["resume"] = "cd %s && %s --resume %s" % (cwd, exe, sid)
        out.append(item)
        if len(out) >= limit:
            break
    return out


# --- PDF reading (optional: PyMuPDF, else pypdf) -------------------------------------------------------

def _pdf_backend():
    try:
        import fitz                            # PyMuPDF: text and font sizes (the title is the largest type)
        try:
            fitz.TOOLS.mupdf_display_errors(False)
            fitz.TOOLS.mupdf_display_warnings(False)
        except Exception:
            pass
        return "fitz"
    except ImportError:
        pass
    try:
        import pypdf  # noqa: F401           # text only
        return "pypdf"
    except ImportError:
        return None


def _pdf_texts(path, n):
    """The text of the first n pages of a PDF ([] when it cannot be read or no PDF library is installed)."""
    backend = _pdf_backend()
    try:
        if backend == "fitz":
            import fitz
            with fitz.open(path) as d:
                return [d[i].get_text() for i in range(min(n, d.page_count))]
        if backend == "pypdf":
            import pypdf
            r = pypdf.PdfReader(path)
            return [(r.pages[i].extract_text() or "") for i in range(min(n, len(r.pages)))]
    except Exception:
        pass
    return []


def _pdf_title_lines(path):
    """[(font size, line text)] of page 1 (PyMuPDF only; [] otherwise)."""
    if _pdf_backend() != "fitz":
        return []
    try:
        import fitz
        with fitz.open(path) as d:
            if not d.page_count:
                return []
            return [(max(s["size"] for s in line["spans"]), "".join(s["text"] for s in line["spans"]).strip())
                    for b in d[0].get_text("dict")["blocks"] for line in b.get("lines", []) if line["spans"]]
    except Exception:
        return []


def _clean(s):
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s).replace("**", "").replace("`", "")
    return re.sub(r"\s+", " ", s).strip()


def _dois(text):
    out = []
    for mt in DOI.finditer(text):
        d = mt.group(0).rstrip(".,;:'/")
        while d.endswith(")") and d.count(")") > d.count("("):
            d = d[:-1].rstrip(".,;:'/")
        if d.lower() not in out:
            out.append(d.lower())
    return out


def _arxivs(text):
    out = []
    for mt in ARXIV.finditer(text):
        if mt.group(1) not in out:
            out.append(mt.group(1))
    return out


def _header(text):
    mt = re.search(r"(?m)^## ", text)
    return text[:mt.start()] if mt else text


def _fields(head):
    out = {}
    for line in head.splitlines():
        mt = re.match(r"\s*(?:[-*>]\s*)*([^:：]{1,40}?)\s*[:：]\s*(.+)", line.replace("**", ""))
        if mt:
            out.setdefault(mt.group(1).strip().lower(), _clean(mt.group(2)))
    return out


def _bib_field(text, name):
    mt = re.search(r"(?<![a-z])" + name + r"\s*=\s*([{\"])", text, re.I)
    if not mt:
        return ""
    if mt.group(1) == '"':
        j = text.find('"', mt.end())
        return _clean(text[mt.end():j]) if j >= 0 else ""
    i, depth = mt.end(), 1
    while i < len(text) and depth:
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    return _clean(text[mt.end():i - 1].replace("{", "").replace("}", ""))


def _first_author(s):
    s = re.sub(r"\s*[（(][^（）()]*[)）]\s*$", "", _clean(s))
    if ";" in s:
        a = s.split(";")[0]
    elif re.search(r"\sand\s", s) and all("," in x for x in re.split(r"\s+and\s+", s)):
        a = re.split(r"\s+and\s+", s)[0]
    else:
        a = re.split(r",|、|，|•|·|\s+and\s+|\s*&\s*", s)[0]
    return re.sub(r"\s+et al\.?$", "", a.strip()).strip()


def _pdf_page1(path):
    """(page-1 text, title (the largest type), the first author on the lines after it)."""
    texts = _pdf_texts(path, 1)
    text = texts[0] if texts else ""
    lines = [(z, t) for z, t in _pdf_title_lines(path) if len(t) > 1]
    if not lines:
        return text, "", ""
    big = max(z for z, _ in lines)
    idx = [i for i, (z, _) in enumerate(lines) if z >= big - 0.5]
    after = [t for _, t in lines[idx[-1] + 1:idx[-1] + 7]
             if len(re.findall(r"\b[A-Z][^\W\d_A-Z][^\W\d_]*", t)) >= 2 and not re.search(r"\b(?:with|of|the|for|from|via|using|to)\b", t)
             and not re.search(r"journal|manuscript|http|www|doi|received|abstract|©", t, re.I)]
    author = _first_author(re.sub(r"[\d*†‡§¶∗]+", "", after[0])) if after else ""
    return text, _clean(" ".join(lines[i][1] for i in idx)), author


def _read(path, hidden):
    if hidden(path):
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


_RELATED_ARTICLES = re.compile(r"(?im)^\s*(?:articles you may be interested in|(?:view )?related articles)\s*:?\s*$")
_SUPPLEMENT_NAME = re.compile(
    r"(?:^|[_. -])(?:(?:si|supp(?:lement(?:al|ary)?)?(?:[_. -]+(?:info(?:rmation)?|materials?))?"
    r"|supporting[_. -]+info(?:rmation)?)(?:[_. -]?\d+)?|s\d{3})$", re.I)
_SUPPLEMENT_HEADING = re.compile(
    r"^(?:electronic\s+)?(?:supporting information|supplement(?:al|ary) (?:information|materials?|figures|tables))\b", re.I)
_CORRECTION = re.compile(r"^(?:correction|corrigendum|erratum|addendum)(?:[ _.:—-]|$)", re.I)


def _supplement(path, text):
    stem = os.path.splitext(os.path.basename(path))[0]
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return _SUPPLEMENT_NAME.search(stem) or any(_SUPPLEMENT_HEADING.match(line) for line in lines[:6])


def _catalog_row(root, r, hidden, vocab):
    files = sorted(os.path.join(r, f) for f in os.listdir(r) if os.path.isfile(os.path.join(r, f)))
    exts = {os.path.splitext(f)[1].lower() for f in files}
    abstract = os.path.join(r, "ABSTRACT.md")
    head = _header(_read(abstract, hidden)) if os.path.isfile(abstract) else ""
    bib = "\n".join(_read(f, hidden) for f in files if f.lower().endswith(".bib"))
    pdfs = [f for f in files if f.lower().endswith(".pdf") and not hidden(f)]
    pdfs.sort(key=lambda path: os.path.splitext(os.path.basename(path))[0] != os.path.basename(r))
    articles = []
    for f in pdfs:
        text, title, author = _pdf_page1(f)
        if not _supplement(f, text):
            articles.append((f, _RELATED_ARTICLES.split(text, maxsplit=1)[0], title, author))
    h = _fields(head)
    first = next((_clean(line.lstrip("#")) for line in head.splitlines() if line.strip()), "")
    empty = {"", "unknown", "-", "n/a", vocab.metadata_unknown.lower(), vocab.none_label.lower()}

    def pick(*vals):
        return next((v for v in vals if v.lower() not in empty), "")

    title = pick(h.get("title", ""), h.get(vocab.catalog_title, ""), first, _bib_field(bib, "title"), articles[0][2] if articles else "")
    author = pick(*(_first_author(v) for v in (h.get("authors", ""), h.get("author", ""), h.get(vocab.abstract_author, ""),
                                                _bib_field(bib, "author"))), articles[0][3] if articles else "")
    year = next((mt.group(0) for v in (h.get("year", ""), h.get(vocab.catalog_year, ""), _bib_field(bib, "year"), h.get("journal", ""),
                                       h.get(vocab.abstract_venue, ""), h.get("venue", ""), h.get("preprint", ""), first)
                 for mt in [YEAR.search(v)] if mt), "")
    metadata_doi = list(dict.fromkeys(_dois(head) + _dois(bib)))
    primary_doi = metadata_doi[0] if metadata_doi else ""
    doi = metadata_doi.copy()
    pdf_dois = dict.fromkeys(os.path.basename(path) for path in pdfs)
    for i, (path, text, pdf_title, _) in enumerate(articles):
        name = os.path.basename(path)
        companion = (_CORRECTION.match(pdf_title) or _CORRECTION.match(name)) and not _CORRECTION.match(title)
        ids = [d for d in _dois(text) if not d.endswith("/-/dcsupplemental") and not re.fullmatch(r"10\.1145/n+\.n+", d)]
        d = ids[0] if ids else ""
        if companion and d in ("", primary_doi):
            continue
        if not companion:
            if d.startswith("10.26434/"):
                # ChemRxiv PDFs can print a versioned form of the record's DOI.
                ids.insert(0, re.sub(r"/v\d+$", "", d))
            d = next((known for known in ids if known in metadata_doi), d)
            if d.endswith("-") and d not in metadata_doi:
                d = next((known for known in metadata_doi if known.startswith(d)), d)
            if not d and i == 0:
                d = primary_doi  # a scan or manuscript may have no readable DOI
        if d and d not in metadata_doi:
            # A DOI split across a PDF line can be repeated in full on that page.
            d = next((known for known in ids[1:] if known.startswith(d)), d)
        if d and d not in doi:
            doi.append(d)
        if d:
            pdf_dois[name] = d
    arx = list(dict.fromkeys(a for s in [head, bib] + [p[1] for p in articles] for a in _arxivs(s)))
    media = ("pdf" if articles else "si" if pdfs else "html" if exts & {".html", ".htm"}
             else "xml" if exts & {".xml", ".nxml"} else "none")
    return [os.path.relpath(r, root).replace(os.sep, "/"), author, year, title, ";".join(doi), ";".join(arx), media,
            os.path.basename(r), json.dumps(pdf_dois, ensure_ascii=False, separators=(",", ":"))]


def _records(root):
    """The record directories of a shelf: those holding an ABSTRACT.md or a PDF."""
    out = set()
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if not d.startswith("."))
        if any(f == "ABSTRACT.md" or f.lower().endswith(".pdf") for f in fns):
            out.add(dp)
    return sorted(out)


def _catalog_root(m, root):
    if root is None:
        found = shelves(m, writable_only=True)
        if not found:
            raise FulltextError(tx("no shelf of papers in the configuration"))
        root = found[0]["root"]
    return expand(root, m.base)


def catalog_text(m, root=None):
    """(root, the text of <shelf>/CATALOG.tsv as it would be written now)."""
    root = _catalog_root(m, root)
    hidden = _Hidden(m)
    rows = [[c.replace("\t", " ") for c in _catalog_row(root, r, hidden, m.words)] for r in _records(root)]
    return root, "".join(["\t".join(_catalog_cols(m.words)) + "\n"] + ["\t".join(r) + "\n" for r in rows])


def catalog_differs(m, root=None):
    """Whether writing <shelf>/CATALOG.tsv now would change it."""
    root, text = catalog_text(m, root)
    try:
        with open(os.path.join(root, "CATALOG.tsv"), encoding="utf-8") as f:
            return f.read() != text
    except OSError:
        return True


def catalog(m, root=None):
    """Write <shelf>/CATALOG.tsv, including DOI-to-PDF matches, replacing it in one step.
    Files the configuration hides are not read. Returns the path written."""
    root, text = catalog_text(m, root)
    fd, tmp = tempfile.mkstemp(prefix=".CATALOG.", suffix=".tmp", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        from .store import is_shared_dir
        os.chmod(tmp, 0o664 if is_shared_dir(root) else 0o644)
        os.replace(tmp, os.path.join(root, "CATALOG.tsv"))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return os.path.join(root, "CATALOG.tsv")


# --- the inbox check -----------------------------------------------------------------------------------

def _norm(s):
    return re.sub(r"[^a-z0-9々぀-ヿ㐀-鿿豈-﫿]+", "", unicodedata.normalize("NFKC", s).lower())


def _sha256(path, memo={}):
    if path not in memo:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        memo[path] = h.hexdigest()
    return memo[path]


def _title(path):
    lines = [(z, t) for z, t in _pdf_title_lines(path) if len(t) > 1]
    if not lines:
        return ""
    big = max(z for z, _ in lines)
    return " ".join(t for z, t in lines if z >= big - 0.5)


def inbox_check(m, inbox, shelf=None):
    """The PDFs of ``inbox`` the shelf does not hold, oldest first, as "path（DOI or title）" lines. A PDF counts as
    held when a DOI of its page 1 is a DOI of a record (ABSTRACT.md header, .bib, the record PDFs' pages 1–2), when its
    title (the largest type on page 1) is in a record's header or page 1, or when a record PDF has the same bytes."""
    if shelf is None:
        found = shelves(m)
        if not found:
            raise FulltextError(tx("no shelf of papers in the configuration"))
        shelf = found[0]["root"]
    v = m.words
    shelf, inbox = expand(shelf, m.base), expand(inbox, m.base)
    hidden = _Hidden(m)
    known, corpus, sizes = set(), [], {}
    for r in _records(shelf):
        for name in sorted(os.listdir(r)):
            f = os.path.join(r, name)
            if not os.path.isfile(f) or hidden(f):
                continue
            if name == "ABSTRACT.md" or name.endswith(".bib"):
                t = _read(f, hidden)
                if name == "ABSTRACT.md":
                    t = _header(t)
                known |= set(_dois(t))
                corpus.append(_norm(t))
            elif name.lower().endswith(".pdf"):
                pages = _pdf_texts(f, 2)
                known |= set(_dois(" ".join(pages)))
                corpus.append(_norm(pages[0]) if pages else "")
                sizes.setdefault(os.path.getsize(f), []).append(f)
    corpus = "\n".join(corpus)
    out = []
    pdfs = [p for p in _walk(inbox, suffix="") if p.lower().endswith(".pdf") and not hidden(p)]
    for p in sorted(pdfs, key=lambda x: os.stat(x).st_mtime):
        pages = _pdf_texts(p, 1)
        own = set(_dois(pages[0])) if pages else set()
        if own & known:
            continue
        t = _norm(_title(p))
        if len(t) >= 20 and t[:60] in corpus:
            continue
        if any(_sha256(p) == _sha256(q) for q in sizes.get(os.path.getsize(p), [])):
            continue
        label = sorted(own)[0] if own else (_title(p).strip()[:80] or v.paper_title_unknown)
        out.append(v.paper_inbox_row % (p, label))
    return out


# --- the command line --------------------------------------------------------------------------------

def register(sub):
    s = sub.add_parser("papers", help=tx("search the papers' page text, ABSTRACT.md and CATALOG.tsv (or --update the page text)"))
    s.add_argument("-n", "--limit", type=int, default=5)
    s.add_argument("--any", action="store_true", help=tx("papers holding any of the words (default: all)"))
    s.add_argument("--json", action="store_true")
    s.add_argument("--update", action="store_true", help=tx("extract the page text of new and changed PDFs (needs pypdf)"))
    s.add_argument("--workers", type=int, default=4)
    s.add_argument("words", nargs="*")
    s = sub.add_parser("sessions", help=tx("list past sessions, newest first"))
    s.add_argument("--codex", action="store_true", help=tx("Codex sessions instead of Claude Code"))
    s.add_argument("-n", type=int, default=20, help=tx("number of sessions to show (default 20)"))
    s.add_argument("-q", help=tx("only sessions whose user messages contain this text (case-insensitive)"))
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("shelf", help=tx("upkeep of the shelf of papers: write CATALOG.tsv, or list inbox PDFs not on the shelf"))
    s.add_argument("action", choices=["catalog", "check"])
    s.add_argument("inbox", nargs="?", help=tx("(check) the directory of PDFs to look for on the shelf"))
    s.add_argument("--shelf", help=tx("the shelf's root (default: the first shelf of the config)"))


def run(m, a):
    try:
        if a.cmd == "papers":
            return _run_papers(m, a)
        if a.cmd == "sessions":
            rows = sessions(m, a.q, a.codex, a.n)
            if a.json:
                print(json.dumps(rows, ensure_ascii=False, indent=1))
                return 0
            for r in rows:
                print(tx("%s  %7dK  %s\n  %s\n  resume: %s\n  > %s") % (r["time"], r["size_kb"], r["cwd"], r["path"], r["resume"],
                                                                 r["first_prompt"][:120].replace("\n", " ")))
            return 0
        if a.cmd == "shelf":
            if a.action == "catalog":
                print(catalog(m, a.shelf))
                return 0
            if not a.inbox:
                print(tx("labmemo: shelf check needs the inbox directory"), file=sys.stderr)
                return 2
            for line in inbox_check(m, a.inbox, a.shelf):
                print(line)
            return 0
    except FulltextError as e:
        print(tx("labmemo: %s") % e, file=sys.stderr)
        return 2
    return 2


def _run_papers(m, a):
    v = m.words
    if a.update:
        r = update_pages(m, a.workers)
        for s in r["shelves"]:
            if s["removed"]:
                print(tx("removed the page text of PDFs no longer on the shelf: %s") % json.dumps(s["removed"], ensure_ascii=False))
            print(json.dumps(dict(s, removed=len(s["removed"])), ensure_ascii=False))
        return 0
    if not a.words:
        print(tx("labmemo: give words to search for (or --update)"), file=sys.stderr)
        return 2
    if not 1 <= a.limit <= 50:
        print(tx("labmemo: -n must be 1 to 50"), file=sys.stderr)
        return 2
    t0 = time.time()
    r = papers(m, a.words, a.any, a.limit)
    r["seconds"] = round(time.time() - t0, 3)
    if r.get("note"):
        print(tx("labmemo: %s") % r["note"], file=sys.stderr)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r["results"] else 1
    if not r["results"]:
        print(v.papers_no_match % " / ".join(t["text"] for t in r["terms"]),
              file=sys.stderr)
        return 1
    print(v.papers_total % (
        r["total"], len(r["results"]), v.papers_mode_any if a.any else v.papers_mode_all, r["seconds"]))
    for i, h in enumerate(r["results"], 1):
        ids = "  ".join(x for x in ("DOI: " + h["doi"] if h["doi"] else "", "arXiv: " + h["arxiv"] if h["arxiv"] else "") if x)
        print("%d. %s — %s%s" % (i, h["name"], h["title"], v.papers_id_match if h["identifier_match"] else ""))
        print(tx("   record: %s%s  (%s)") % (h["record"], "  " + ids if ids else "", h["id"]))
        for x in h["pages"]:
            print("   %s p.%d: %s" % (x["pdf"], x["page"], x["excerpt"]))
        for x in h["metadata"]:
            print("   %s:%d: %s" % (x["file"], x["line"], x["excerpt"]))
    return 0
