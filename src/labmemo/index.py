"""Single local SQLite (WAL + FTS5 + logs + edges + path_rules + bookshelf assets) cache for OKF bundles."""

from __future__ import annotations

import contextlib
import fnmatch
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterator

from .config import (
    BundleConfig,
    ConfigError,
    LabmemoConfig,
    acquire_flock,
    ensure_private_dir,
    is_safe_bundle_path,
    release_flock,
)
from .okf import (
    MD_LINK_RE,
    compute_is_stale,
    infer_project_from_rel,
    is_bookshelf_asset_file,
    parse_concept_file,
    parse_log_entries,
    resolve_okf_path,
)
from .text import (
    ARXIV_RE,
    DOI_RE,
    fold_accents,
    fts_query,
    fts_tokens,
    normalize,
    shelf_topic_slug,
    short_hash,
    slugify,
    snippet,
    units,
)

SCHEMA_VERSION = 7
_PAGE_MARKER_RE = re.compile(r"(?:\[page (\d+)\]|\[slide (\d+)(?:\s+notes)?\]|=== page (\d+) ===)", re.I)


def _split_asset_pages(content: str) -> list[tuple[int, str]]:
    """Split extracted pages.txt into (page_no, text) chunks when page/slide markers exist."""
    if not content:
        return []
    matches = list(_PAGE_MARKER_RE.finditer(content))
    if not matches:
        return []
    by_page: dict[int, list[str]] = {}
    prefix = content[: matches[0].start()].strip()
    for idx, m in enumerate(matches):
        pno = int(m.group(1) or m.group(2) or m.group(3))
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(content)
        chunk = content[m.start() : end].strip()
        if idx == 0 and prefix:
            chunk = f"{prefix}\n{chunk}"
        if chunk:
            by_page.setdefault(pno, []).append(chunk)
    return [(pno, "\n".join(parts)) for pno, parts in by_page.items()]


def _find_page_at(content: str, query: str) -> int | None:
    """Return the page/slide number active at the first query match position in full asset text."""
    if not content:
        return None
    c_norm = fold_accents(normalize(content))
    q_norm = fold_accents(normalize(query))
    pos = -1
    if q_norm:
        cands = [q_norm] + [t for t in re.split(r"\s+", q_norm) if t]
        cands.extend(sorted((u for u in units(query, include_unigrams=False) if len(u) >= 2), key=len, reverse=True))
        for cand in dict.fromkeys(cands):
            pos = c_norm.find(cand)
            if pos >= 0:
                break
    if pos < 0:
        return None
    prefix = c_norm[: pos + 1]
    last_page: int | None = None
    for m in _PAGE_MARKER_RE.finditer(prefix):
        last_page = int(m.group(1) or m.group(2) or m.group(3))
    return last_page

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS files (
    bundle TEXT NOT NULL, rel_path TEXT NOT NULL, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL,
    PRIMARY KEY (bundle, rel_path)
);
CREATE TABLE IF NOT EXISTS concepts (
    uid TEXT PRIMARY KEY, bundle TEXT NOT NULL, project TEXT NOT NULL, concept_id TEXT NOT NULL,
    rel_path TEXT NOT NULL, abs_path TEXT NOT NULL, type TEXT NOT NULL, title TEXT NOT NULL,
    description TEXT NOT NULL, resource TEXT NOT NULL, tags TEXT NOT NULL, status TEXT NOT NULL,
    superseded_by TEXT NOT NULL, stale_after TEXT NOT NULL, trust_tier TEXT NOT NULL,
    is_stale INTEGER NOT NULL, quote TEXT NOT NULL, reopen_when TEXT NOT NULL,
    rule TEXT NOT NULL, error_substr TEXT NOT NULL, body TEXT NOT NULL, mtime_ns INTEGER NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS concepts_fts USING fts5(
    uid UNINDEXED, title_tok, body_tok, tokenize='unicode61'
);
CREATE TABLE IF NOT EXISTS assets (
    uid TEXT PRIMARY KEY, bundle TEXT NOT NULL, concept_uid TEXT NOT NULL, rel_path TEXT NOT NULL,
    abs_path TEXT NOT NULL, page_no INTEGER NOT NULL DEFAULT 0, content TEXT NOT NULL, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS assets_fts USING fts5(uid UNINDEXED, tokens, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS log_entries (
    uid TEXT PRIMARY KEY, bundle TEXT NOT NULL, project TEXT NOT NULL, rel_path TEXT NOT NULL,
    abs_path TEXT NOT NULL, date_str TEXT NOT NULL, kind TEXT NOT NULL, line_no INTEGER NOT NULL, text TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS log_entries_fts USING fts5(uid UNINDEXED, tokens, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS edges (src_uid TEXT NOT NULL, dst_ref TEXT NOT NULL, kind TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_uid);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_ref);
CREATE TABLE IF NOT EXISTS path_rules (
    concept_uid TEXT NOT NULL, bundle TEXT NOT NULL, project TEXT NOT NULL, type TEXT NOT NULL,
    pattern TEXT NOT NULL, rule TEXT NOT NULL, error_substr TEXT NOT NULL, title TEXT NOT NULL, abs_path TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_concepts_proj ON concepts(bundle, project, type, status);
CREATE INDEX IF NOT EXISTS idx_assets_file ON assets(bundle, rel_path);
CREATE INDEX IF NOT EXISTS idx_logs_file ON log_entries(bundle, rel_path);
CREATE INDEX IF NOT EXISTS idx_path_rules_uid ON path_rules(concept_uid);
"""


def _is_log_file(rel_parts: tuple[str, ...]) -> bool:
    if not rel_parts:
        return False
    name = rel_parts[-1]
    if name == "log.md":
        return True
    return len(rel_parts) >= 2 and rel_parts[-2] == "log" and bool(re.match(r"^\d{4}-\d{2}\.md$", name))


class MemoIndex:
    """Host-local disposable SQLite index built strictly from OKF bundles."""

    def __init__(self, cfg: LabmemoConfig) -> None:
        self.cfg = cfg
        ensure_private_dir(cfg.cache_dir)
        key = "|".join(sorted(f"{b.name}:{b.path}" for b in cfg.bundles)) or "empty"
        self.db_path = cfg.cache_dir / f"okf-{short_hash(key, 12)}-v{SCHEMA_VERSION}.sqlite"
        self._lock_path = cfg.cache_dir / f"okf-{short_hash(key, 12)}-v{SCHEMA_VERSION}.lock"
        self.conn = self._open()

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        with open(self._lock_path, "a+b") as fh:
            if not acquire_flock(fh.fileno(), timeout=30.0):
                raise ConfigError(f"Timed out waiting for index cache lock {self._lock_path}")
            try:
                yield
            finally:
                release_flock(fh.fileno())

    def _open(self) -> sqlite3.Connection:
        with self._locked():
            conn: sqlite3.Connection | None = None
            try:
                conn = sqlite3.connect(str(self.db_path), timeout=15.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout=15000")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                with contextlib.suppress(OSError):
                    os.chmod(self.db_path, 0o600)
                ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if not ver or ver["value"] != str(SCHEMA_VERSION):
                    raise sqlite3.DatabaseError("schema mismatch")
            except sqlite3.DatabaseError:
                if conn is not None:
                    with contextlib.suppress(Exception):
                        conn.close()
                for suffix in ("", "-wal", "-shm"):
                    with contextlib.suppress(OSError):
                        Path(str(self.db_path) + suffix).unlink()
                conn = sqlite3.connect(str(self.db_path), timeout=15.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout=15000")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.executescript(_SCHEMA_SQL)
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
                conn.commit()
                with contextlib.suppress(OSError):
                    os.chmod(self.db_path, 0o600)
            return conn

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> MemoIndex:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def sync(self, *, force: bool = False) -> dict[str, int]:
        with self._locked():
            return self._sync_locked(force=force)

    def sync_incidents(self, *, projects: set[str] | None = None) -> dict[str, int]:
        """Targeted sync of only incidents/ directories (keeps PreToolUse/PostToolUse fast on large bundles)."""
        with self._locked():
            updated = removed = 0
            active_bundles = {b.name: b for b in self.cfg.bundles}
            existing = {r["bundle"] for r in self.conn.execute("SELECT DISTINCT bundle FROM files")}
            for gone in existing - set(active_bundles):
                self._purge_bundle(gone)

            for bundle in self.cfg.bundles:
                if not bundle.path.is_dir():
                    self._purge_bundle(bundle.name)
                    continue
                target_dirs: list[tuple[Path, str]] = [(bundle.path / "incidents", "incidents/")]
                if projects is None:
                    p_root = bundle.path / "projects"
                    if p_root.is_dir() and not p_root.is_symlink():
                        for pd in sorted(p_root.iterdir()):
                            if pd.is_dir() and not pd.name.startswith(".") and not pd.is_symlink():
                                target_dirs.append((pd / "incidents", f"projects/{pd.name}/incidents/"))
                else:
                    for pname in sorted(p for p in projects if p):
                        target_dirs.append((bundle.path / "projects" / pname / "incidents", f"projects/{pname}/incidents/"))

                prefixes = tuple(pfx for _, pfx in target_dirs)
                cached = {
                    r["rel_path"]: (r["mtime_ns"], r["size"])
                    for r in self.conn.execute("SELECT rel_path, mtime_ns, size FROM files WHERE bundle=?", (bundle.name,))
                    if r["rel_path"].startswith(prefixes)
                }
                seen: set[str] = set()
                for idir, _ in target_dirs:
                    if not idir.is_dir() or idir.is_symlink() or not is_safe_bundle_path(idir, bundle.path):
                        continue
                    for root_s, dirnames, filenames in os.walk(idir, followlinks=False):
                        rp = Path(root_s)
                        dirnames[:] = sorted(
                            dn for dn in dirnames if not dn.startswith(".") and not (rp / dn).is_symlink()
                        )
                        for fn in sorted(filenames):
                            if fn.startswith(".") or fn.lower() in ("index.md", "log.md") or not fn.lower().endswith(".md"):
                                continue
                            p = rp / fn
                            if not is_safe_bundle_path(p, bundle.path):
                                continue
                            rel = p.relative_to(bundle.path).as_posix()
                            try:
                                st = p.stat()
                            except OSError:
                                continue
                            seen.add(rel)
                            if cached.get(rel) == (st.st_mtime_ns, st.st_size):
                                continue
                            try:
                                self._upsert_concept(
                                    bundle, p, rel, st.st_mtime_ns, st.st_size, is_existing=(rel in cached)
                                )
                            except OSError:
                                continue
                            updated += 1
                for stale_rel in set(cached) - seen:
                    self._delete_file(bundle.name, stale_rel)
                    removed += 1
            self.conn.commit()
            return {"updated": updated, "removed": removed}

    def _sync_locked(self, *, force: bool = False) -> dict[str, int]:
        updated = removed = 0
        if force:
            for tbl in (
                "concepts", "concepts_fts", "assets", "assets_fts",
                "log_entries", "log_entries_fts", "edges", "path_rules", "files",
            ):
                self.conn.execute(f"DELETE FROM {tbl}")
        active_bundles = {b.name: b for b in self.cfg.bundles}
        existing = {r["bundle"] for r in self.conn.execute("SELECT DISTINCT bundle FROM files")}
        for gone in existing - set(active_bundles):
            self._purge_bundle(gone)

        for bundle in self.cfg.bundles:
            if not bundle.path.is_dir():
                self._purge_bundle(bundle.name)
                continue
            cached = {
                r["rel_path"]: (r["mtime_ns"], r["size"])
                for r in self.conn.execute("SELECT rel_path, mtime_ns, size FROM files WHERE bundle=?", (bundle.name,))
            }
            seen: set[str] = set()
            for root_s, dirnames, filenames in os.walk(bundle.path, followlinks=False):
                rp = Path(root_s)
                dirnames[:] = sorted(
                    dn for dn in dirnames if not dn.startswith(".") and not (rp / dn).is_symlink()
                )
                for fn in sorted(filenames):
                    if fn.startswith("."):
                        continue
                    p = rp / fn
                    if not is_safe_bundle_path(p, bundle.path):
                        continue
                    rel_obj = p.relative_to(bundle.path)
                    rel = rel_obj.as_posix()
                    in_shelf_asset = is_bookshelf_asset_file(bundle.path, p)
                    if in_shelf_asset:
                        is_log = False
                        is_md = False
                        is_asset = p.name == "pages.txt"
                    else:
                        is_log = _is_log_file(rel_obj.parts)
                        is_md = p.suffix.lower() == ".md" and p.name != "index.md" and not is_log
                        is_asset = p.name == "pages.txt" and rel.startswith("bookshelf/")
                    if not is_md and not is_asset and not is_log:
                        continue
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    seen.add(rel)
                    if not force and cached.get(rel) == (st.st_mtime_ns, st.st_size):
                        continue
                    is_existing = (not force) and (rel in cached)
                    try:
                        if is_log:
                            self._upsert_log(bundle, p, rel, st.st_mtime_ns, st.st_size, is_existing=is_existing)
                        elif is_md:
                            self._upsert_concept(bundle, p, rel, st.st_mtime_ns, st.st_size, is_existing=is_existing)
                        else:
                            self._upsert_asset(bundle, p, rel, st.st_mtime_ns, st.st_size, is_existing=is_existing)
                    except OSError:
                        continue
                    updated += 1
            for stale_rel in set(cached) - seen:
                self._delete_file(bundle.name, stale_rel)
                removed += 1
        self.conn.commit()
        return {"updated": updated, "removed": removed}

    def _purge_bundle(self, bname: str) -> None:
        for rid, u in self.conn.execute("SELECT rowid, uid FROM concepts WHERE bundle=?", (bname,)).fetchall():
            self.conn.execute("DELETE FROM concepts_fts WHERE rowid=?", (rid,))
            self.conn.execute("DELETE FROM edges WHERE src_uid=?", (u,))
            self.conn.execute("DELETE FROM path_rules WHERE concept_uid=?", (u,))
        for (rid,) in self.conn.execute("SELECT rowid FROM assets WHERE bundle=?", (bname,)).fetchall():
            self.conn.execute("DELETE FROM assets_fts WHERE rowid=?", (rid,))
        for (rid,) in self.conn.execute("SELECT rowid FROM log_entries WHERE bundle=?", (bname,)).fetchall():
            self.conn.execute("DELETE FROM log_entries_fts WHERE rowid=?", (rid,))
        for tbl in ("concepts", "assets", "log_entries", "files"):
            self.conn.execute(f"DELETE FROM {tbl} WHERE bundle=?", (bname,))

    def _delete_file(self, bname: str, rel: str) -> None:
        log_rids = self.conn.execute(
            "SELECT rowid FROM log_entries WHERE bundle=? AND rel_path=?", (bname, rel)
        ).fetchall()
        if log_rids:
            self.conn.executemany("DELETE FROM log_entries_fts WHERE rowid=?", [(r[0],) for r in log_rids])
            self.conn.execute("DELETE FROM log_entries WHERE bundle=? AND rel_path=?", (bname, rel))
        if rel.lower().endswith(".md"):
            uid = f"{bname}:{rel[:-3]}"
            row = self.conn.execute(
                "SELECT rowid FROM concepts WHERE uid=? AND rel_path=?", (uid, rel)
            ).fetchone()
            if row is not None:
                self.conn.execute("DELETE FROM concepts_fts WHERE rowid=?", (row[0],))
                self.conn.execute("DELETE FROM concepts WHERE rowid=?", (row[0],))
                self.conn.execute("DELETE FROM edges WHERE src_uid=?", (uid,))
                self.conn.execute("DELETE FROM path_rules WHERE concept_uid=?", (uid,))
        else:
            asset_rids = self.conn.execute(
                "SELECT rowid FROM assets WHERE bundle=? AND rel_path=?", (bname, rel)
            ).fetchall()
            if asset_rids:
                self.conn.executemany("DELETE FROM assets_fts WHERE rowid=?", [(r[0],) for r in asset_rids])
                self.conn.execute("DELETE FROM assets WHERE bundle=? AND rel_path=?", (bname, rel))
        self.conn.execute("DELETE FROM files WHERE bundle=? AND rel_path=?", (bname, rel))

    def _upsert_log(
        self, bundle: BundleConfig, path: Path, rel: str, mtime_ns: int, size: int, *, is_existing: bool = True
    ) -> None:
        if is_existing:
            self._delete_file(bundle.name, rel)
        self.conn.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?)", (bundle.name, rel, mtime_ns, size))
        proj = infer_project_from_rel(rel)
        for item in parse_log_entries(path):
            uid = f"{bundle.name}:log:{rel}:{item['line_no']}"
            cur = self.conn.execute(
                "INSERT INTO log_entries VALUES(?,?,?,?,?,?,?,?,?)",
                (uid, bundle.name, proj, rel, str(path), item["date"], item["kind"], item["line_no"], item["text"]),
            )
            self.conn.execute(
                "INSERT INTO log_entries_fts(rowid, uid, tokens) VALUES(?,?,?)",
                (cur.lastrowid, uid, fts_tokens(f"{proj} {item['date']} {item['kind']} {item['text']}")),
            )

    def _upsert_concept(
        self, bundle: BundleConfig, path: Path, rel: str, mtime_ns: int, size: int, *, is_existing: bool = True
    ) -> None:
        doc = parse_concept_file(bundle.name, bundle.path, path)
        uid = f"{bundle.name}:{rel[:-3]}"
        if is_existing:
            self._delete_file(bundle.name, rel)
        self.conn.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?)", (bundle.name, rel, mtime_ns, size))
        if doc is None:
            return
        # Guard against case-variant extension collisions (e.g. note.md and note.MD sharing the same uid)
        clash = self.conn.execute("SELECT rel_path FROM concepts WHERE uid=?", (uid,)).fetchone()
        if clash is not None and clash["rel_path"] != rel:
            return
        if clash is not None:
            self._delete_file(bundle.name, rel)
            self.conn.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?)", (bundle.name, rel, mtime_ns, size))
        cur = self.conn.execute(
            "INSERT INTO concepts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                uid, doc.bundle, doc.project, doc.concept_id, doc.rel_path, str(doc.path),
                doc.type, doc.title, doc.description, doc.resource, ",".join(doc.tags),
                doc.status, doc.superseded_by, doc.stale_after, doc.trust_tier,
                1 if doc.is_stale else 0, doc.quote, doc.reopen_when, doc.rule, doc.error_substr,
                doc.body, mtime_ns,
            ),
        )
        title_tok = fts_tokens(" ".join([doc.title, doc.description, doc.project, doc.concept_id, " ".join(doc.tags), doc.resource]))
        body_tok = fts_tokens(" ".join([doc.body, doc.quote, doc.rule, doc.error_substr, doc.reopen_when]))
        self.conn.execute(
            "INSERT INTO concepts_fts(rowid, uid, title_tok, body_tok) VALUES(?,?,?,?)",
            (cur.lastrowid, uid, title_tok, body_tok),
        )

        edges: set[tuple[str, str]] = set()
        for lk in doc.links:
            if dst := self._normalize_ref(bundle, path, lk):
                edges.add((dst, "link"))
        for dep in doc.depends:
            if dst := self._normalize_ref(bundle, path, dep):
                edges.add((dst, "depends"))
        if doc.superseded_by:
            if dst := self._normalize_ref(bundle, path, doc.superseded_by):
                edges.add((dst, "superseded_by"))
        for src in doc.sources:
            if res := str(src.get("resource") or "").strip():
                edges.add((self._normalize_ref(bundle, path, res) or res, "source"))
        if doc.resource:
            edges.add((doc.resource, "resource"))
        full = f"{doc.resource} {doc.body} " + " ".join(str(s.get("resource", "")) for s in doc.sources)
        for m in DOI_RE.finditer(full):
            edges.add((m.group(0).rstrip(".,;)"), "doi"))
        for m in ARXIV_RE.finditer(full):
            edges.add((f"arxiv:{m.group(1)}", "arxiv"))
        for dst, kind in edges:
            self.conn.execute("INSERT INTO edges VALUES(?,?,?)", (uid, dst, kind))

        if doc.type.lower() == "incident" and doc.status != "deprecated" and (doc.on_paths or doc.error_substr):
            rule_text = doc.rule or doc.description or doc.title
            for pat in doc.on_paths or [""]:
                self.conn.execute(
                    "INSERT INTO path_rules VALUES(?,?,?,?,?,?,?,?,?)",
                    (uid, doc.bundle, doc.project, doc.type, pat, rule_text, doc.error_substr, doc.title, str(doc.path)),
                )

    def _upsert_asset(
        self, bundle: BundleConfig, path: Path, rel: str, mtime_ns: int, size: int, *, is_existing: bool = True
    ) -> None:
        uid = f"{bundle.name}:asset:{rel}"
        if is_existing:
            self._delete_file(bundle.name, rel)
        self.conn.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?)", (bundle.name, rel, mtime_ns, size))
        content = path.read_text(encoding="utf-8", errors="replace")
        parent_concept = path.parent.with_suffix(".md")
        concept_uid = (
            f"{bundle.name}:{parent_concept.relative_to(bundle.path).as_posix()[:-3]}"
            if parent_concept.is_file()
            else f"{bundle.name}:{path.parent.relative_to(bundle.path).as_posix()}"
        )
        pages = _split_asset_pages(content)
        rows_to_insert: list[tuple[str, int, str]] = []
        if len(pages) > 1:
            for pno, ptxt in pages:
                rows_to_insert.append((f"{uid}#p{pno}", pno, ptxt))
            rows_to_insert.append((uid, 0, content))
        elif len(pages) == 1:
            rows_to_insert.append((uid, pages[0][0], content))
        else:
            rows_to_insert.append((uid, 0, content))
        for row_uid, pno, rcontent in rows_to_insert:
            cur = self.conn.execute(
                "INSERT INTO assets VALUES(?,?,?,?,?,?,?,?,?)",
                (row_uid, bundle.name, concept_uid, rel, str(path), pno, rcontent, mtime_ns, size),
            )
            self.conn.execute(
                "INSERT INTO assets_fts(rowid, uid, tokens) VALUES(?,?,?)",
                (cur.lastrowid, row_uid, fts_tokens(rcontent)),
            )

    def _normalize_ref(self, bundle: BundleConfig, src_file: Path, raw: str) -> str:
        s = raw.strip()
        if not s:
            return ""
        if ":" in s and not re.match(r"^(?:https?|file|mailto):", s, re.I) and not re.match(r"^[A-Za-z]:[\\/]", s):
            bname, rest = s.split(":", 1)
            rc = rest.strip().lstrip("/")
            return f"{bname.strip()}:{rc[:-3] if rc.endswith('.md') else rc}"
        resolved, kind = resolve_okf_path(bundle.path, src_file, s)
        if kind == "in-bundle" and resolved is not None:
            rel = resolved.relative_to(bundle.path.resolve()).as_posix()
            return f"{bundle.name}:{rel[:-3] if rel.endswith('.md') else rel}"
        return s

    @staticmethod
    def _refresh_stale(row_dict: dict[str, Any]) -> dict[str, Any]:
        if "stale_after" in row_dict:
            row_dict["is_stale"] = 1 if compute_is_stale(str(row_dict.get("stale_after") or "")) else 0
        return row_dict

    def search(
        self,
        query: str,
        *,
        bundle: str = "",
        project: str = "",
        topic: str = "",
        types: list[str] | None = None,
        status: str = "active",
        shelf_only: bool = False,
        include_logs: bool = True,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        where = ["1=1"]
        params: list[Any] = []
        topic_slug = (
            (shelf_topic_slug(topic) if shelf_only else slugify(topic, fallback="topic", max_len=36))
            if topic.strip()
            else ""
        )
        if bundle:
            where.append("c.bundle = ?")
            params.append(bundle)
        if project:
            where.append("c.project = ?")
            params.append(project)
        if shelf_only:
            where.append("c.rel_path LIKE 'bookshelf/%'")
            if topic_slug:
                where.append("c.rel_path LIKE ?")
                params.append(f"bookshelf/{topic_slug}/%")
        elif topic_slug:
            where.append("c.rel_path LIKE ?")
            params.append(f"%/{topic_slug}/%")
        if types:
            low = [t.lower() for t in types]
            where.append(f"lower(c.type) IN ({','.join('?' for _ in low)})")
            params.extend(low)
        if status == "active":
            where.append("c.status != 'deprecated'")
        elif status != "all":
            where.append("c.status = ?")
            params.append(status)

        if not query.strip():
            sql = f"SELECT c.* FROM concepts c WHERE {' AND '.join(where)} ORDER BY c.mtime_ns DESC LIMIT ?"
            results: list[dict[str, Any]] = []
            for r in self.conn.execute(sql, [*params, limit]).fetchall():
                d = self._refresh_stale(dict(r))
                d["snippet"] = snippet(r["description"] or r["body"], "")
                d["match_source"] = "concept"
                results.append(d)
            return results[:limit]

        results = []
        by_uid: dict[str, dict[str, Any]] = {}

        # Exact DOI lookup via edges(kind='doi') before FTS5 tokenization noise
        q_clean = re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", query.strip(), flags=re.I).strip()
        doi_matches = [m.group(0).rstrip(".,;)") for m in DOI_RE.finditer(q_clean)]
        exact_doi_only = bool(doi_matches) and DOI_RE.fullmatch(q_clean.rstrip(".,;)")) is not None
        if doi_matches:
            doi_lows = list(dict.fromkeys(d.lower() for d in doi_matches))
            dsql = (
                f"SELECT DISTINCT c.* FROM edges e JOIN concepts c ON c.uid = e.src_uid "
                f"WHERE e.kind = 'doi' AND lower(e.dst_ref) IN ({','.join('?' for _ in doi_lows)}) "
                f"AND {' AND '.join(where)} ORDER BY c.mtime_ns DESC LIMIT ?"
            )
            for r in self.conn.execute(dsql, [*doi_lows, *params, limit]).fetchall():
                if len(results) >= limit:
                    break
                if r["uid"] in by_uid:
                    continue
                d = self._refresh_stale(dict(r))
                d["snippet"] = d["description"] or snippet(r["body"], query)
                d["match_source"] = "doi"
                by_uid[d["uid"]] = d
                results.append(d)
            if exact_doi_only and results:
                return results[:limit]

        expr_and = fts_query(query, require_all=True)
        expr_or = fts_query(query, require_all=False)
        if not expr_and and not expr_or:
            return results[:limit]

        def _collect_pass(match_expr: str) -> None:
            if not match_expr or len(results) >= limit:
                return
            csql = (
                f"SELECT c.*, bm25(concepts_fts, 0.0, 2.0, 1.0) AS score FROM concepts_fts "
                f"JOIN concepts c ON c.uid = concepts_fts.uid WHERE concepts_fts MATCH ? AND {' AND '.join(where)} "
                f"ORDER BY score ASC LIMIT ?"
            )
            for r in self.conn.execute(csql, [match_expr, *params, limit]).fetchall():
                if len(results) >= limit:
                    break
                if r["uid"] in by_uid:
                    continue
                d = self._refresh_stale(dict(r))
                d["snippet"] = d["description"] or snippet(r["body"], query)
                if query and d["description"] and query.lower() not in d["description"].lower():
                    d["snippet"] = snippet(r["body"] or d["description"], query)
                d["match_source"] = "concept"
                by_uid[d["uid"]] = d
                results.append(d)

            # Bookshelf extracted text (pages.txt)
            if not project:
                aw = ["1=1"]
                ap: list[Any] = [match_expr]
                if bundle:
                    aw.append("a.bundle = ?")
                    ap.append(bundle)
                if topic_slug:
                    aw.append("a.rel_path LIKE ?")
                    ap.append(f"bookshelf/{topic_slug}/%")
                if status == "active":
                    aw.append("(c.status IS NULL OR c.status != 'deprecated')")
                elif status != "all":
                    aw.append("c.status = ?")
                    ap.append(status)
                if types:
                    low = [t.lower() for t in types]
                    aw.append(f"(c.type IS NULL OR lower(c.type) IN ({','.join('?' for _ in low)}))")
                    ap.extend(low)
                asql = (
                    f"SELECT a.*, c.title AS c_title, c.type AS c_type, c.abs_path AS c_abs, "
                    f"c.status AS c_status, c.trust_tier AS c_trust, bm25(assets_fts, 0.0, 1.0) AS score "
                    f"FROM assets_fts JOIN assets a ON a.uid = assets_fts.uid "
                    f"LEFT JOIN concepts c ON c.uid = a.concept_uid WHERE assets_fts MATCH ? AND {' AND '.join(aw)} "
                    f"ORDER BY score ASC, CASE WHEN a.page_no > 0 THEN 0 ELSE 1 END ASC LIMIT ?"
                )
                for ar in self.conn.execute(asql, [*ap, limit * 4]).fetchall():
                    cuid = ar["concept_uid"]
                    page = (
                        int(ar["page_no"])
                        if ar["page_no"] and int(ar["page_no"]) > 0
                        else _find_page_at(ar["content"], query)
                    )
                    snip = snippet(ar["content"], query)
                    if cuid in by_uid:
                        if page and not by_uid[cuid].get("page"):
                            by_uid[cuid]["page"] = page
                        continue
                    if len(results) >= limit:
                        break
                    item = {
                        "uid": cuid, "bundle": ar["bundle"], "project": "",
                        "rel_path": ar["rel_path"], "type": ar["c_type"] or "Document",
                        "title": ar["c_title"] or Path(ar["rel_path"]).parent.name,
                        "description": "", "abs_path": ar["c_abs"] or ar["abs_path"],
                        "asset_path": ar["abs_path"], "status": ar["c_status"] or "stable",
                        "trust_tier": ar["c_trust"] or "unverified", "page": page,
                        "snippet": snip, "match_source": "asset", "score": ar["score"],
                    }
                    by_uid[cuid] = item
                    results.append(item)

            # Log entries (zero-loss safety net for items kept in log.md; deduplicate auto-linked concepts)
            if include_logs and not shelf_only and not types and len(results) < limit:
                lw = ["1=1"]
                lp: list[Any] = [match_expr]
                if bundle:
                    lw.append("l.bundle = ?")
                    lp.append(bundle)
                if project:
                    lw.append("l.project = ?")
                    lp.append(project)
                lsql = (
                    f"SELECT l.*, bm25(log_entries_fts, 0.0, 1.0) AS score FROM log_entries_fts "
                    f"JOIN log_entries l ON l.uid = log_entries_fts.uid WHERE log_entries_fts MATCH ? AND {' AND '.join(lw)} "
                    f"ORDER BY score ASC, l.date_str DESC LIMIT ?"
                )
                for lr in self.conn.execute(lsql, [*lp, limit * 2]).fetchall():
                    if len(results) >= limit:
                        break
                    if lr["uid"] in by_uid:
                        continue
                    if m_lk := MD_LINK_RE.fullmatch(lr["text"].strip()):
                        tgt = m_lk.group(1).strip().lstrip("/")
                        tgt_uid = f"{lr['bundle']}:{tgt[:-3] if tgt.endswith('.md') else tgt}"
                        if tgt_uid in by_uid:
                            continue
                        if status == "active":
                            row_c = self.conn.execute("SELECT status FROM concepts WHERE uid=?", (tgt_uid,)).fetchone()
                            if row_c and row_c["status"] == "deprecated":
                                continue
                    entry = {
                        "uid": lr["uid"], "bundle": lr["bundle"], "project": lr["project"],
                        "rel_path": f"{lr['rel_path']}:{lr['line_no']}", "type": f"Log:{lr['kind']}",
                        "title": f"{lr['date_str']} {lr['kind']}", "description": lr["text"],
                        "abs_path": f"{lr['abs_path']}:{lr['line_no']}", "status": "stable",
                        "trust_tier": "log", "snippet": snippet(lr["text"], query),
                        "match_source": "log", "score": lr["score"],
                    }
                    by_uid[lr["uid"]] = entry
                    results.append(entry)

        # First pass: strict AND across all 3 tables (concepts, assets, logs)
        _collect_pass(expr_and)
        # Second pass: OR fallback only if strict AND returned fewer than limit
        if len(results) < limit and expr_or and expr_or != expr_and:
            _collect_pass(expr_or)
        return results[:limit]

    def get_concept(self, ref: str) -> dict[str, Any] | None:
        raw = ref.strip()
        clean = raw.lstrip("/")
        if clean.lower().endswith(".md"):
            clean = clean[:-3]
        resolved_abs = str(Path(raw).resolve()) if Path(raw).is_absolute() else raw
        row = self.conn.execute(
            "SELECT * FROM concepts WHERE uid=? OR concept_id=? OR abs_path=? OR abs_path=? OR rel_path=? LIMIT 1",
            (clean, clean, raw, resolved_abs, raw.lstrip("/")),
        ).fetchone()
        if row:
            return self._refresh_stale(dict(row))
        if ":" in raw or raw.startswith("/"):
            return None
        row2 = self.conn.execute(
            "SELECT * FROM concepts WHERE concept_id LIKE ? ORDER BY status='deprecated', mtime_ns DESC LIMIT 1",
            (f"%/{clean}",),
        ).fetchone()
        return self._refresh_stale(dict(row2)) if row2 else None

    def dependents(self, ref: str) -> list[dict[str, Any]]:
        cur = self.get_concept(ref)
        target = cur["uid"] if cur else ref.strip()
        rows = self.conn.execute(
            "SELECT DISTINCT c.* FROM edges e JOIN concepts c ON c.uid=e.src_uid "
            "WHERE e.dst_ref=? AND e.kind IN ('depends','link') AND c.status!='deprecated' ORDER BY c.uid",
            (target,),
        ).fetchall()
        return [self._refresh_stale(dict(r)) for r in rows]

    def broken_premises(self, bundle: str = "", *, project: str = "") -> list[dict[str, Any]]:
        where = ["e.kind='depends'", "src.status!='deprecated'", "dst.status='deprecated'"]
        params: list[Any] = []
        if bundle:
            where.append("src.bundle=?")
            params.append(bundle)
        if project:
            where.append("src.project=?")
            params.append(project)
        rows = self.conn.execute(
            f"SELECT src.uid AS dependent_uid, src.title AS dependent_title, src.abs_path AS dependent_path, "
            f"dst.uid AS premise_uid, dst.superseded_by AS superseded_by "
            f"FROM edges e JOIN concepts src ON src.uid=e.src_uid JOIN concepts dst ON dst.uid=e.dst_ref "
            f"WHERE {' AND '.join(where)}",
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def refs_cites(self, ref: str) -> list[dict[str, Any]]:
        cur = self.get_concept(ref)
        if not cur:
            return []
        return [
            dict(r)
            for r in self.conn.execute("SELECT dst_ref, kind FROM edges WHERE src_uid=? ORDER BY kind, dst_ref", (cur["uid"],)).fetchall()
        ]

    def rules_for_path(
        self,
        target_path: str,
        *,
        bundle: str = "",
        project: str = "",
        error_text: str = "",
        shared_only: bool = False,
    ) -> list[dict[str, Any]]:
        norm = target_path.replace("\\", "/").strip().rstrip("/")
        while norm.startswith("./"):
            norm = norm[2:]
        name = Path(norm).name if norm else ""
        where = ["1=1"]
        params: list[Any] = []
        if bundle:
            where.append("pr.bundle = ?")
            params.append(bundle)
        if project:
            where.append("(pr.project = '' OR pr.project = ?)")
            params.append(project)
        elif shared_only:
            where.append("pr.project = ''")
        matched: list[dict[str, Any]] = []
        seen: set[str] = set()
        sql = (
            "SELECT pr.*, COALESCE(c.trust_tier, 'unverified') AS trust_tier "
            "FROM path_rules pr LEFT JOIN concepts c ON c.uid = pr.concept_uid "
            f"WHERE {' AND '.join(where)}"
        )
        for r in self.conn.execute(sql, params).fetchall():
            pat = (r["pattern"] or "").replace("\\", "/").strip().rstrip("/")
            while pat.startswith("./"):
                pat = pat[2:]
            err_sub = (r["error_substr"] or "").strip()
            hit = False
            if pat and norm:
                has_glob = any(ch in pat for ch in "*?[")
                if (
                    norm == pat
                    or norm.endswith("/" + pat)
                    or norm.startswith(pat + "/")
                    or f"/{pat}/" in norm
                ):
                    hit = True
                elif has_glob:
                    variants = [pat]
                    if "/**/" in pat:
                        variants.append(pat.replace("/**/", "/"))
                    if pat.startswith("**/"):
                        variants.append(pat[3:])
                    for vpat in dict.fromkeys(variants):
                        if "/" in vpat:
                            if fnmatch.fnmatch(norm, vpat) or fnmatch.fnmatch(norm, "*/" + vpat):
                                hit = True
                                break
                        elif name and fnmatch.fnmatch(name, vpat):
                            hit = True
                            break
            if err_sub and error_text and err_sub.lower() in error_text.lower():
                hit = True
            if hit and r["concept_uid"] not in seen:
                seen.add(r["concept_uid"])
                matched.append(dict(r))
        return matched
