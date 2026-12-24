"""Per-Vault host-local SQLite WAL + FTS5 + graph index enforcing 3-tier clearance separation."""

from __future__ import annotations

import os
import re
import sqlite3
import time

from .config import ProjectSpec, Space, Workspace, local_index_dir, locked_dir
from .shelf import SHELF_TYPES
from .text import fts_query, fts_tokens, normalize, snippet

TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any
    from .parse import ParsedFile

SCHEMA_VERSION = "3"
STALE_DB_DAYS = 7

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    file_id   INTEGER PRIMARY KEY,
    space     TEXT NOT NULL,
    project   TEXT NOT NULL,
    role      TEXT NOT NULL,
    path      TEXT NOT NULL,
    mtime_ns  INTEGER NOT NULL,
    size      INTEGER NOT NULL,
    UNIQUE(space, path)
);

CREATE TABLE IF NOT EXISTS records (
    rec_num       INTEGER PRIMARY KEY,
    id            TEXT NOT NULL UNIQUE,
    space         TEXT NOT NULL,
    project       TEXT NOT NULL,
    kind          TEXT NOT NULL,
    base_status   TEXT NOT NULL,
    status        TEXT NOT NULL,
    date          TEXT NOT NULL,
    author        TEXT NOT NULL,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    evidence      TEXT NOT NULL,
    reopen_when   TEXT NOT NULL,
    file_id       INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
    path          TEXT NOT NULL,
    line          INTEGER NOT NULL,
    end_line      INTEGER NOT NULL,
    stale_premise INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_records_filter ON records(space, project, kind, status);
CREATE INDEX IF NOT EXISTS idx_records_file ON records(file_id);

CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(
    id_tok,
    title_tok,
    body_tok,
    tokenize = 'unicode61'
);

CREATE TABLE IF NOT EXISTS edges (
    src_id   TEXT NOT NULL,
    rel      TEXT NOT NULL,
    dst_id   TEXT NOT NULL,
    file_id  INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_id, rel);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_id, rel);
CREATE INDEX IF NOT EXISTS idx_edges_file ON edges(file_id);

CREATE TABLE IF NOT EXISTS rules (
    rule_id   INTEGER PRIMARY KEY,
    rec_id    TEXT NOT NULL,
    space     TEXT NOT NULL,
    project   TEXT NOT NULL,
    rel_path  TEXT NOT NULL,
    abs_path  TEXT NOT NULL,
    is_dir    INTEGER NOT NULL,
    rule_text TEXT NOT NULL,
    file_id   INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_rules_abs ON rules(abs_path);
CREATE INDEX IF NOT EXISTS idx_rules_rel ON rules(project, rel_path);
CREATE INDEX IF NOT EXISTS idx_rules_file ON rules(file_id);

CREATE TABLE IF NOT EXISTS names (
    norm_key  TEXT NOT NULL,
    kind      TEXT NOT NULL,
    target_id TEXT NOT NULL,
    space     TEXT NOT NULL,
    label     TEXT NOT NULL,
    path      TEXT NOT NULL,
    file_id   INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_names_key ON names(norm_key);
CREATE INDEX IF NOT EXISTS idx_names_file ON names(file_id);

CREATE TABLE IF NOT EXISTS keywords (
    rec_id   TEXT NOT NULL,
    space    TEXT NOT NULL,
    kw_norm  TEXT NOT NULL,
    kw_raw   TEXT NOT NULL,
    file_id  INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_kw_norm ON keywords(kw_norm);
CREATE INDEX IF NOT EXISTS idx_kw_file ON keywords(file_id);

CREATE TABLE IF NOT EXISTS scenes (
    scene_id     INTEGER PRIMARY KEY,
    space        TEXT NOT NULL,
    name         TEXT NOT NULL,
    prompt_re    TEXT NOT NULL,
    cmd_re       TEXT NOT NULL,
    path_globs   TEXT NOT NULL,
    scope_filter TEXT NOT NULL,
    source_path  TEXT NOT NULL,
    section_name TEXT NOT NULL,
    file_id      INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_scenes_file ON scenes(file_id);
"""


def _discard_sqlite_files(db_path: str) -> None:
    for suffix in ("", "-wal", "-shm"):
        p = db_path + suffix
        if os.path.exists(p):
            try:
                os.unlink(p)
            except OSError:
                pass


def _open_single_vault_db(db_path: str) -> sqlite3.Connection:
    parent = os.path.dirname(db_path)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    lock_name = f".{os.path.basename(db_path)}.lock"

    for attempt in range(2):
        try:
            # Fast lock-free read check when the WAL database is already initialized
            if os.path.isfile(db_path) and os.path.getsize(db_path) > 0:
                conn = sqlite3.connect(db_path, timeout=30.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout = 30000")
                conn.execute("PRAGMA foreign_keys = ON")
                cur_v = conn.execute(
                    "SELECT v FROM meta WHERE k='schema_version'"
                ).fetchone()
                if cur_v and cur_v["v"] == SCHEMA_VERSION:
                    conn.execute("PRAGMA synchronous = NORMAL")
                    return conn
                conn.close()

            # Serialize first-time WAL header transition & schema DDL across concurrent processes
            with locked_dir(parent, lock_name=lock_name, shared=False):
                if os.path.isfile(db_path) and os.path.getsize(db_path) > 0:
                    probe = sqlite3.connect(db_path, timeout=30.0)
                    probe.row_factory = sqlite3.Row
                    probe.execute("PRAGMA busy_timeout = 30000")
                    ver_tbl = probe.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
                    ).fetchone()
                    if ver_tbl:
                        cur_v = probe.execute("SELECT v FROM meta WHERE k='schema_version'").fetchone()
                        if cur_v and cur_v["v"] == SCHEMA_VERSION:
                            probe.execute("PRAGMA foreign_keys = ON")
                            probe.execute("PRAGMA synchronous = NORMAL")
                            return probe
                    probe.close()
                    _discard_sqlite_files(db_path)

                conn = sqlite3.connect(db_path, timeout=30.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout = 30000")
                conn.execute("PRAGMA foreign_keys = ON")
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = NORMAL")
                conn.executescript(SCHEMA_SQL)
                conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
                conn.commit()
                try:
                    os.chmod(db_path, 0o600)
                except OSError:
                    pass
                return conn
        except sqlite3.DatabaseError:
            if attempt == 0:
                with locked_dir(parent, lock_name=lock_name, shared=False):
                    _discard_sqlite_files(db_path)
                continue
            raise
    raise RuntimeError(f"Unable to initialize SQLite index at {db_path}")


class MemoDB:
    """Clearance-isolated per-Vault SQLite WAL + FTS5 + graph index coordinator."""

    def __init__(self, ws: Workspace, db_path: str | None = None) -> None:
        self.ws = ws
        self._override_path = db_path
        self.path = db_path or ws.index_db_path()
        self._conns: dict[str, sqlite3.Connection] = {}

    def _db_path_for(self, sp_name: str) -> str:
        if self._override_path:
            return self._override_path
        return self.ws.space_db_path(sp_name)

    def connect(self, space_name: str | None = None) -> sqlite3.Connection:
        sp_key = space_name or (self.ws.active_space if self.ws.active_space in self.ws.spaces else "personal")
        if self._override_path:
            sp_key = "__override__"
        if sp_key not in self._conns:
            self._conns[sp_key] = _open_single_vault_db(self._db_path_for(space_name or sp_key))
        return self._conns[sp_key]

    def _visible_conns(self, space_filter: str | None = None) -> list[tuple[Space, sqlite3.Connection]]:
        spaces = self.ws.visible_spaces(space_filter)
        if self._override_path:
            c = self.connect()
            return [(spaces[0], c)] if spaces else []
        return [(sp, self.connect(sp.name)) for sp in spaces]

    def close(self) -> None:
        for conn in list(self._conns.values()):
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._conns.clear()

    def __enter__(self) -> MemoDB:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def total_counts(self, *, space: str | None = None) -> tuple[int, int]:
        recs, edges = 0, 0
        seen: set[int] = set()
        for _, conn in self._visible_conns(space):
            if id(conn) in seen:
                continue
            seen.add(id(conn))
            recs += int(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0])
            edges += int(conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0])
        return recs, edges

    # --- incremental per-vault sync -----------------------------------------------------------------
    def refresh(self, *, min_interval_sec: float = 0.0, space: str | None = None) -> dict[str, int]:
        """Incrementally synchronize each visible vault into its own physically isolated SQLite DB."""
        totals = {"added": 0, "updated": 0, "removed": 0}
        target_spaces = self.ws.visible_spaces(space)
        if self._override_path:
            st = self._refresh_vault_group(target_spaces, self.connect(), self.path, min_interval_sec)
            for k in totals:
                totals[k] += st[k]
            return totals

        for sp in target_spaces:
            conn = self.connect(sp.name)
            db_p = self._db_path_for(sp.name)
            st = self._refresh_vault_group([sp], conn, db_p, min_interval_sec)
            for k in totals:
                totals[k] += st[k]

        # Reconcile cross-vault `depends` edges in personal DB against active records in visible shared vaults
        if any(sp.name == "personal" for sp in target_spaces) and len(target_spaces) > 1:
            self._reconcile_cross_vault_premises(target_spaces)
        return totals

    def _refresh_vault_group(
        self,
        spaces: list[Space],
        conn: sqlite3.Connection,
        db_path: str,
        min_interval_sec: float,
    ) -> dict[str, int]:
        if min_interval_sec > 0:
            row = conn.execute("SELECT v FROM meta WHERE k='last_sync'").fetchone()
            if row:
                try:
                    if time.time() - float(row["v"]) < min_interval_sec:
                        return {"added": 0, "updated": 0, "removed": 0}
                except ValueError:
                    pass

        from .parse import discover_candidate_files, parse_discovered_file

        discovered = discover_candidate_files(self.ws, spaces=spaces)

        # Quick lock-free check whether anything changed
        existing_rows = conn.execute("SELECT file_id, space, path, mtime_ns, size FROM files").fetchall()
        existing_quick = {(r["space"], r["path"]): (r["file_id"], r["mtime_ns"], r["size"]) for r in existing_rows}
        dirty_probe = False
        seen_quick: set[tuple[str, str]] = set()
        for sp, _, _, fpath in discovered:
            try:
                st = os.stat(fpath)
            except OSError:
                continue
            key = (sp.name, fpath)
            seen_quick.add(key)
            prev = existing_quick.get(key)
            if prev is None or prev[1] != st.st_mtime_ns or prev[2] != st.st_size:
                dirty_probe = True
        if not dirty_probe and len(seen_quick) == len(existing_quick):
            return {"added": 0, "updated": 0, "removed": 0}

        # Serialize concurrent writers to the same vault SQLite file via host-local fcntl lock
        lock_parent = os.path.dirname(db_path)
        lock_name = f".{os.path.basename(db_path)}.lock"
        with locked_dir(lock_parent, lock_name=lock_name, shared=False):
            existing_rows = conn.execute("SELECT file_id, space, path, mtime_ns, size FROM files").fetchall()
            existing: dict[tuple[str, str], tuple[int, int, int]] = {
                (r["space"], r["path"]): (r["file_id"], r["mtime_ns"], r["size"]) for r in existing_rows
            }
            seen_keys: set[tuple[str, str]] = set()
            to_parse: list[tuple[Space, ProjectSpec | None, str, str, int, int, int | None]] = []

            for sp, proj, role, fpath in discovered:
                try:
                    st = os.stat(fpath)
                except OSError:
                    continue
                key = (sp.name, fpath)
                seen_keys.add(key)
                prev = existing.get(key)
                if prev is None:
                    to_parse.append((sp, proj, role, fpath, st.st_mtime_ns, st.st_size, None))
                elif prev[1] != st.st_mtime_ns or prev[2] != st.st_size:
                    to_parse.append((sp, proj, role, fpath, st.st_mtime_ns, st.st_size, prev[0]))

            removed_ids = [fid for key, (fid, _, _) in existing.items() if key not in seen_keys]
            if not to_parse and not removed_ids:
                conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_sync', ?)", (str(time.time()),))
                conn.commit()
                return {"added": 0, "updated": 0, "removed": 0}

            parsed_batches: list[tuple[ParsedFile, int, int, int | None]] = []
            for sp, proj, role, fpath, mtime_ns, sz, old_fid in to_parse:
                pf = parse_discovered_file(sp, proj, role, fpath)
                parsed_batches.append((pf, mtime_ns, sz, old_fid))

            added_cnt = sum(1 for _, _, _, fid in parsed_batches if fid is None)
            updated_cnt = sum(1 for _, _, _, fid in parsed_batches if fid is not None)

            with conn:
                for fid in removed_ids:
                    self._delete_file_rows(conn, fid)
                for pf, mtime_ns, sz, old_fid in parsed_batches:
                    if old_fid is not None:
                        self._delete_file_rows(conn, old_fid)
                    cur = conn.execute(
                        "INSERT INTO files(space, project, role, path, mtime_ns, size) VALUES (?,?,?,?,?,?)",
                        (pf.space, pf.project, pf.role, pf.path, mtime_ns, sz),
                    )
                    fid = int(cur.lastrowid)
                    self._insert_parsed_file(conn, fid, pf)
                self._recompute_graph_statuses(conn)
                conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_sync', ?)", (str(time.time()),))

        return {"added": added_cnt, "updated": updated_cnt, "removed": len(removed_ids)}

    def _reconcile_cross_vault_premises(self, visible_spaces: list[Space]) -> None:
        """Resolve ``depends`` edges from ``personal`` records pointing to records in mounted shared vaults."""
        p_conn = self.connect("personal")
        cross_deps = p_conn.execute(
            """
            SELECT r.id AS src_id, e.dst_id
            FROM edges e
            JOIN records r ON r.id = e.src_id
            WHERE r.status = 'active' AND e.rel = 'depends'
            """
        ).fetchall()
        if not cross_deps:
            return

        active_ids: set[str] = set()
        for sp in visible_spaces:
            c = self.connect(sp.name)
            for row in c.execute("SELECT lower(id) FROM records WHERE status = 'active'").fetchall():
                active_ids.add(row[0])

        by_src: dict[str, list[str]] = {}
        for row in cross_deps:
            by_src.setdefault(row["src_id"], []).append(row["dst_id"].lower())

        db_p = self._db_path_for("personal")
        with locked_dir(os.path.dirname(db_p), lock_name=f".{os.path.basename(db_p)}.lock", shared=False):
            with p_conn:
                for src_id, dsts in by_src.items():
                    stale = 1 if any(d not in active_ids for d in dsts) else 0
                    p_conn.execute("UPDATE records SET stale_premise = ? WHERE id = ?", (stale, src_id))

    def _delete_file_rows(self, conn: sqlite3.Connection, file_id: int) -> None:
        rec_nums = [
            r[0] for r in conn.execute("SELECT rec_num FROM records WHERE file_id = ?", (file_id,)).fetchall()
        ]
        if rec_nums:
            conn.executemany("DELETE FROM records_fts WHERE rowid = ?", [(rn,) for rn in rec_nums])
        conn.execute("DELETE FROM files WHERE file_id = ?", (file_id,))

    def _insert_parsed_file(self, conn: sqlite3.Connection, file_id: int, pf: ParsedFile) -> None:
        for rec in pf.records:
            existing = conn.execute("SELECT rec_num, base_status FROM records WHERE id = ?", (rec.id,)).fetchone()
            if existing is not None:
                if existing["base_status"] != "active" and rec.status == "active":
                    conn.execute("DELETE FROM records_fts WHERE rowid = ?", (existing["rec_num"],))
                    conn.execute("DELETE FROM records WHERE rec_num = ?", (existing["rec_num"],))
                else:
                    continue
            cur = conn.execute(
                """
                INSERT INTO records(
                    id, space, project, kind, base_status, status, date, author,
                    title, body, evidence, reopen_when, file_id, path, line, end_line, stale_premise
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)
                """,
                (
                    rec.id,
                    rec.space,
                    rec.project,
                    rec.kind,
                    rec.status,
                    rec.status,
                    rec.date,
                    rec.author,
                    rec.title,
                    rec.body,
                    rec.evidence,
                    rec.reopen_when,
                    file_id,
                    rec.path,
                    rec.line,
                    rec.end_line,
                ),
            )
            rn = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO records_fts(rowid, id_tok, title_tok, body_tok) VALUES (?,?,?,?)",
                (
                    rn,
                    fts_tokens(f"{rec.id} {rec.project}"),
                    fts_tokens(rec.title),
                    fts_tokens(f"{rec.body}\n{rec.evidence}\n{rec.reopen_when}"),
                ),
            )

        if pf.edges:
            conn.executemany(
                "INSERT INTO edges(src_id, rel, dst_id, file_id) VALUES (?,?,?,?)",
                [(e.src_id, e.rel, e.dst_id, file_id) for e in pf.edges],
            )
        if pf.rules:
            conn.executemany(
                "INSERT INTO rules(rec_id, space, project, rel_path, abs_path, is_dir, rule_text, file_id) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [
                    (r.rec_id, r.space, r.project, r.rel_path, r.abs_path, int(r.is_dir), r.rule_text, file_id)
                    for r in pf.rules
                ],
            )
        if pf.names:
            conn.executemany(
                "INSERT INTO names(norm_key, kind, target_id, space, label, path, file_id) VALUES (?,?,?,?,?,?,?)",
                [(n.norm_key, n.kind, n.target_id, n.space, n.label, n.path, file_id) for n in pf.names],
            )
        if pf.keywords:
            conn.executemany(
                "INSERT INTO keywords(rec_id, space, kw_norm, kw_raw, file_id) VALUES (?,?,?,?,?)",
                [(rid, pf.space, kn, kr, file_id) for rid, kn, kr in pf.keywords],
            )
        if pf.scenes:
            conn.executemany(
                "INSERT INTO scenes(space, name, prompt_re, cmd_re, path_globs, scope_filter, source_path, section_name, file_id) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    (
                        s["space"],
                        s["name"],
                        s["prompt_re"],
                        s["cmd_re"],
                        s["path_globs"],
                        s["scope_filter"],
                        s["source_path"],
                        s["section_name"],
                        file_id,
                    )
                    for s in pf.scenes
                ],
            )

    def _recompute_graph_statuses(self, conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE records SET status = base_status, stale_premise = 0")
        conn.execute(
            """
            UPDATE records
            SET status = 'superseded'
            WHERE status = 'active'
              AND id IN (
                  SELECT e.dst_id
                  FROM edges e
                  JOIN records src ON src.id = e.src_id
                  WHERE e.rel IN ('replaces', 'corrects')
                    AND src.base_status != 'retracted'
              )
            """
        )
        conn.execute(
            """
            UPDATE records
            SET stale_premise = 1
            WHERE status = 'active'
              AND id IN (
                  SELECT e.src_id
                  FROM edges e
                  LEFT JOIN records dst ON dst.id = e.dst_id
                  WHERE e.rel = 'depends'
                    AND (dst.id IS NULL OR dst.status != 'active')
              )
            """
        )

    # --- unified retrieval across clearance-visible vaults ------------------------------------------
    def _filter_hidden(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not self.ws.is_worker:
            return rows
        return [r for r in rows if not self.ws.is_hidden_for_caller(r.get("path", ""))]

    def search(
        self,
        query: str = "",
        *,
        project: str | None = None,
        kind: str | None = None,
        status: str = "active",
        space: str | None = None,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """BM25 full-text search across clearance-visible per-vault SQLite indexes."""
        q_clean = (query or "").strip()
        expr = fts_query(q_clean) if q_clean else ""
        if q_clean and not expr:
            return []

        pspec_target: ProjectSpec | None = None
        if project:
            try:
                pspec_target = self.ws.resolve_project(project, space=space if space != "all" else None)
            except Exception:
                pass

        combined: list[dict[str, Any]] = []
        seen_conns: set[int] = set()
        for sp, conn in self._visible_conns(space):
            if id(conn) in seen_conns:
                continue
            seen_conns.add(id(conn))
            if pspec_target is not None and not self._override_path and sp.name != pspec_target.space:
                continue

            where: list[str] = ["1=1"]
            params: list[Any] = []
            if pspec_target is not None:
                where.append("(r.project = ? AND r.space = ?)")
                params.extend([pspec_target.name, pspec_target.space])
            elif project:
                where.append("r.project = ?")
                params.append(project)

            if kind == "shelf":
                ph = ",".join("?" for _ in SHELF_TYPES)
                where.append(f"r.kind IN ({ph})")
                params.extend(SHELF_TYPES)
            elif kind:
                where.append("r.kind = ?")
                params.append(kind)

            if status and status != "all":
                where.append("r.status = ?")
                params.append(status)

            where_sql = " AND ".join(where)
            if not q_clean:
                sql = f"SELECT r.*, 0.0 AS score FROM records r WHERE {where_sql} ORDER BY r.date DESC, r.rec_num DESC LIMIT ?"
                rows = [dict(x) for x in conn.execute(sql, (*params, limit * 2)).fetchall()]
            else:
                sql = f"""
                    SELECT r.*, bm25(records_fts, 8.0, 4.0, 1.0) AS score
                    FROM records_fts f
                    JOIN records r ON r.rec_num = f.rowid
                    WHERE records_fts MATCH ? AND {where_sql}
                    ORDER BY score ASC
                    LIMIT ?
                """
                rows = [dict(x) for x in conn.execute(sql, (expr, *params, limit * 2)).fetchall()]
            combined.extend(rows)

        if q_clean:
            combined.sort(
                key=lambda r: (
                    0 if r["id"].lower() == q_clean.lower() else 1,
                    0 if r["kind"] in ("decision", "constraint", "rule", "incident") else 1,
                    float(r.get("score") or 0.0),
                )
            )
        else:
            combined.sort(key=lambda r: (r.get("date") or "", int(r.get("rec_num") or 0)), reverse=True)

        filtered = self._filter_hidden(combined)[:limit]
        for item in filtered:
            item["snippet"] = snippet(item.get("body", ""), q_clean)
            item["display_path"] = self.ws.display_path(item.get("path", ""))
        return filtered

    def get_record(self, rec_id: str, *, space: str | None = None) -> dict[str, Any] | None:
        rid = rec_id.strip()
        conns = self._visible_conns(space)
        for _, conn in conns:
            row = conn.execute("SELECT * FROM records WHERE lower(id) = lower(?)", (rid,)).fetchone()
            if row is not None:
                d = dict(row)
                if self.ws.is_hidden_for_caller(d.get("path", "")):
                    return None
                d["display_path"] = self.ws.display_path(d.get("path", ""))
                return d

        if ":" in rid and "/" not in rid.split(":", 1)[0]:
            for sp, conn in conns:
                if sp.name != "personal":
                    cand = f"{sp.name}/{rid}"
                    row = conn.execute("SELECT * FROM records WHERE lower(id) = lower(?)", (cand,)).fetchone()
                    if row is not None:
                        d = dict(row)
                        if self.ws.is_hidden_for_caller(d.get("path", "")):
                            return None
                        d["display_path"] = self.ws.display_path(d.get("path", ""))
                        return d
        return None

    def history_chain(self, rec_id: str, *, space: str | None = None) -> list[dict[str, Any]]:
        rec = self.get_record(rec_id, space=space)
        canonical = rec["id"] if rec else rec_id.strip()
        target_sp = rec["space"] if rec else None
        conn = self.connect(target_sp) if (target_sp and not self._override_path) else self.connect()
        rows = conn.execute(
            """
            WITH RECURSIVE
            ancestors(id, depth) AS (
                SELECT ?, 0
                UNION
                SELECT e.dst_id, a.depth - 1
                FROM edges e JOIN ancestors a ON e.src_id = a.id
                WHERE e.rel IN ('replaces', 'corrects') AND a.depth > -20
            ),
            descendants(id, depth) AS (
                SELECT ?, 0
                UNION
                SELECT e.src_id, d.depth + 1
                FROM edges e JOIN descendants d ON e.dst_id = d.id
                WHERE e.rel IN ('replaces', 'corrects') AND d.depth < 20
            ),
            lineage(id, depth) AS (
                SELECT id, depth FROM ancestors
                UNION
                SELECT id, depth FROM descendants
            )
            SELECT DISTINCT r.*, l.depth
            FROM lineage l
            JOIN records r ON r.id = l.id
            ORDER BY l.depth ASC, r.date ASC, r.line ASC
            """,
            (canonical, canonical),
        ).fetchall()
        out = self._filter_hidden([dict(r) for r in rows])
        for item in out:
            item["display_path"] = self.ws.display_path(item.get("path", ""))
        return out

    def refs_of(self, target: str, *, space: str | None = None) -> dict[str, list[dict[str, Any]]]:
        """Collect outgoing edges, incoming citations, and active dependents across visible per-vault DBs."""
        rec = self.get_record(target, space=space)
        canonical = rec["id"] if rec else target.strip()
        conns = self._visible_conns(space)

        outgoing: list[dict[str, Any]] = []
        incoming: list[dict[str, Any]] = []
        seen_conns: set[int] = set()
        for _, conn in conns:
            if id(conn) in seen_conns:
                continue
            seen_conns.add(id(conn))
            for o in conn.execute("SELECT rel, dst_id FROM edges WHERE src_id = ? ORDER BY rel, dst_id", (canonical,)).fetchall():
                dst_rec = self.get_record(o["dst_id"], space=space)
                outgoing.append(
                    {
                        "rel": o["rel"],
                        "dst_id": o["dst_id"],
                        "dst_status": dst_rec["status"] if dst_rec else None,
                        "dst_title": dst_rec["title"] if dst_rec else None,
                        "dst_path": dst_rec["path"] if dst_rec else None,
                        "dst_line": dst_rec["line"] if dst_rec else None,
                    }
                )
            for inc in conn.execute(
                "SELECT e.rel, r.* FROM edges e JOIN records r ON r.id = e.src_id WHERE lower(e.dst_id) = lower(?)",
                (canonical,),
            ).fetchall():
                incoming.append(dict(inc))

        # 3-hop BFS across visible vaults for active dependents
        impact_map: dict[str, dict[str, Any]] = {}
        frontier = [canonical.lower()]
        visited = {canonical.lower()}
        for depth in range(1, 4):
            next_frontier: list[str] = []
            for cur_low in frontier:
                seen_c2: set[int] = set()
                for _, conn in conns:
                    if id(conn) in seen_c2:
                        continue
                    seen_c2.add(id(conn))
                    rows = conn.execute(
                        """
                        SELECT r.id, r.project, r.kind, r.status, r.title, r.path, r.line
                        FROM edges e
                        JOIN records r ON r.id = e.src_id
                        WHERE lower(e.dst_id) = ? AND e.rel IN ('depends', 'mentions') AND r.status = 'active'
                        """,
                        (cur_low,),
                    ).fetchall()
                    for r in rows:
                        rl = r["id"].lower()
                        if rl not in visited:
                            visited.add(rl)
                            d = dict(r)
                            d["depth"] = depth
                            impact_map[r["id"]] = d
                            next_frontier.append(rl)
            frontier = next_frontier
            if not frontier:
                break

        incoming.sort(key=lambda r: (0 if r["status"] == "active" else 1, r.get("date") or ""))
        impact = sorted(impact_map.values(), key=lambda r: (r["depth"], r["id"]))
        return {
            "outgoing": outgoing,
            "incoming": self._filter_hidden(incoming),
            "active_impact": self._filter_hidden(impact),
        }

    def rules_for_paths(self, paths: list[str], *, space: str | None = None) -> list[dict[str, Any]]:
        if not paths:
            return []
        all_rules: list[sqlite3.Row] = []
        seen_c: set[int] = set()
        for _, conn in self._visible_conns(space):
            if id(conn) in seen_c:
                continue
            seen_c.add(id(conn))
            all_rules.extend(
                conn.execute(
                    """
                    SELECT rl.*, r.date, r.title, r.path AS source_path, r.line AS source_line
                    FROM rules rl
                    JOIN records r ON r.id = rl.rec_id
                    WHERE r.status = 'active'
                    """
                ).fetchall()
            )
        if not all_rules:
            return []

        probes: list[tuple[str, list[tuple[str, str]]]] = []
        vis_projects = [p for sp in self.ws.visible_spaces(space) for p in sp.projects.values()]
        for raw_p in paths:
            rp = os.path.realpath(os.path.abspath(raw_p))
            rels: list[tuple[str, str]] = []
            for pspec in vis_projects:
                pr_real = os.path.realpath(pspec.root)
                if rp == pr_real or rp.startswith(pr_real.rstrip(os.sep) + os.sep):
                    rel = os.path.relpath(rp, pr_real).replace(os.sep, "/")
                    rels.append((pspec.name, "" if rel == "." else rel))
            probes.append((rp, rels))

        matched: list[dict[str, Any]] = []
        seen_rules: set[tuple[str, str]] = set()
        for row in all_rules:
            if self.ws.is_hidden_for_caller(row["source_path"]):
                continue
            r_abs, r_proj, r_rel, is_dir = row["abs_path"], row["project"], row["rel_path"], bool(row["is_dir"])
            hit = False
            for rp, rels in probes:
                if r_proj and r_rel:
                    for p_name, p_rel in rels:
                        if p_name == r_proj and (p_rel == r_rel or (is_dir and p_rel.startswith(r_rel.rstrip("/") + "/"))):
                            hit = True
                            break
                elif r_proj and not r_rel and is_dir:
                    if any(p_name == r_proj for p_name, _ in rels):
                        hit = True
                if not hit and r_abs and (rp == r_abs or (is_dir and rp.startswith(r_abs.rstrip(os.sep) + os.sep))):
                    hit = True
                if hit:
                    break
            if hit:
                key = (row["project"], row["rule_text"])
                if key not in seen_rules:
                    seen_rules.add(key)
                    d = dict(row)
                    d["display_source"] = self.ws.display_path(row["source_path"])
                    matched.append(d)
        return matched

    def match_prompt_references(
        self,
        text: str,
        *,
        current_project: str = "",
        space: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        if not text or not text.strip():
            return []
        norm_text = normalize(text)
        conns = self._visible_conns(space)
        pointers: list[dict[str, Any]] = []
        seen_targets: set[str] = set()

        def add_ptr(kind: str, target_id: str, label: str, path: str, line: int = 1) -> None:
            if len(pointers) >= limit or target_id in seen_targets or self.ws.is_hidden_for_caller(path):
                return
            seen_targets.add(target_id)
            pointers.append({"kind": kind, "id": target_id, "label": label, "path": self.ws.display_path(path), "line": line})

        for m in re.finditer(r"(?:([A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)?):)?(D(?:\d+|-\d{8}-[A-Za-z0-9_-]+)|S\d+)\b", text):
            proj_part, item_part = m.group(1), m.group(2)
            cand_id = f"{proj_part}:{item_part}" if proj_part else (f"{current_project}:{item_part}" if current_project else "")
            if cand_id:
                rec = self.get_record(cand_id, space=space)
                if rec:
                    add_ptr(rec["kind"], rec["id"], rec["title"], rec["path"], rec["line"])

        for m in re.finditer(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)", text):
            doi = m.group(1).rstrip(".,;:)]}>\"'").lower()
            for _, conn in conns:
                for r in conn.execute("SELECT * FROM names WHERE norm_key = ?", (doi,)).fetchall():
                    add_ptr("paper", r["target_id"], r["label"], r["path"])

        tokens = set(re.findall(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", norm_text))
        for p_sp, _ in conns:
            for p in p_sp.projects.values():
                if p.name == current_project or p.qualified == current_project:
                    continue
                for cand in (p.name, *p.aliases):
                    cn = normalize(cand)
                    if not cn:
                        continue
                    matched = (cn in tokens) if re.fullmatch(r"[a-z0-9_-]+", cn) else (len(cn) >= 2 and cn in norm_text)
                    if matched:
                        add_ptr("project", p.qualified, p.summary or p.name, p.status_path, 1)
                        break

        hits_by_rec: dict[str, set[str]] = {}
        seen_c: set[int] = set()
        for _, conn in conns:
            if id(conn) in seen_c:
                continue
            seen_c.add(id(conn))
            for kr in conn.execute("SELECT rec_id, kw_norm FROM keywords").fetchall():
                kn = kr["kw_norm"]
                if not kn:
                    continue
                ok = (kn in tokens) if re.fullmatch(r"[a-z0-9_.-]+", kn) else (kn in norm_text)
                if ok:
                    hits_by_rec.setdefault(kr["rec_id"], set()).add(kn)
        for rid, matched_kws in sorted(hits_by_rec.items(), key=lambda kv: -len(kv[1])):
            if len(matched_kws) >= 2:
                rec = self.get_record(rid, space=space)
                if rec and rec["status"] == "active":
                    add_ptr(rec["kind"], rec["id"], rec["title"], rec["path"], rec["line"])

        return pointers

    def match_scenes(
        self,
        *,
        prompt: str = "",
        command: str = "",
        paths: list[str] | None = None,
        active_project: ProjectSpec | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[sqlite3.Row] = []
        seen_c: set[int] = set()
        for _, conn in self._visible_conns():
            if id(conn) in seen_c:
                continue
            seen_c.add(id(conn))
            rows.extend(conn.execute("SELECT * FROM scenes").fetchall())
        if not rows:
            return []

        out: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for r in rows:
            sname = r["name"]
            if sname in seen_names:
                continue
            scope = r["scope_filter"].strip()
            if scope and scope != "*":
                if active_project is None:
                    continue
                if scope.startswith(("分野=", "domain=")):
                    if scope.split("=", 1)[1].strip() not in active_project.domains:
                        continue
                else:
                    allowed = {x.strip() for x in scope.split(",") if x.strip()}
                    if active_project.name not in allowed:
                        continue

            triggered = False
            if prompt and r["prompt_re"]:
                try:
                    if re.search(r["prompt_re"], prompt, re.I):
                        triggered = True
                except re.error:
                    pass
            if not triggered and command and r["cmd_re"]:
                try:
                    if re.search(r["cmd_re"], command, re.I):
                        triggered = True
                except re.error:
                    pass
            if not triggered and paths and r["path_globs"]:
                import fnmatch

                globs = r["path_globs"].split()
                for p in paths:
                    bn = os.path.basename(p)
                    if any(fnmatch.fnmatch(bn, g) or fnmatch.fnmatch(p, g) for g in globs):
                        triggered = True
                        break
            if triggered and os.path.isfile(r["source_path"]):
                seen_names.add(sname)
                out.append(
                    {
                        "name": sname,
                        "source_path": r["source_path"],
                        "display_source": self.ws.display_path(r["source_path"]),
                        "section_name": r["section_name"],
                    }
                )
        return out

    def integrity_check(self, *, space: str | None = None) -> dict[str, list[str]]:
        conns = self._visible_conns(space)
        active_ids: set[str] = set()
        all_records: dict[str, dict[str, Any]] = {}
        seen_c: set[int] = set()
        for _, conn in conns:
            if id(conn) in seen_c:
                continue
            seen_c.add(id(conn))
            for r in conn.execute("SELECT id, status, kind, path, line FROM records").fetchall():
                low = r["id"].lower()
                all_records[low] = dict(r)
                if r["status"] == "active":
                    active_ids.add(low)

        stale_premises: list[str] = []
        superseded_citations: list[str] = []
        broken_rules: list[str] = []
        seen_c2: set[int] = set()
        for _, conn in conns:
            if id(conn) in seen_c2:
                continue
            seen_c2.add(id(conn))
            for e in conn.execute(
                "SELECT r.id AS src_id, r.kind AS src_kind, r.path, r.line, e.rel, e.dst_id "
                "FROM edges e JOIN records r ON r.id = e.src_id WHERE r.status = 'active'"
            ).fetchall():
                dst_low = e["dst_id"].lower()
                dst_info = all_records.get(dst_low)
                if e["rel"] == "depends" and dst_low not in active_ids:
                    st_lbl = dst_info["status"] if dst_info else "missing"
                    stale_premises.append(
                        f"{e['src_id']} ({self.ws.display_path(e['path'])}:{e['line']}) depends on {e['dst_id']} ({st_lbl})"
                    )
                elif e["rel"] == "mentions" and e["src_kind"] in ("decision", "constraint") and dst_info and dst_info["status"] != "active":
                    superseded_citations.append(
                        f"{e['src_id']} ({self.ws.display_path(e['path'])}:{e['line']}) cites {e['dst_id']} ({dst_info['status']})"
                    )
            for rl in conn.execute("SELECT rec_id, rel_path, abs_path FROM rules").fetchall():
                if rl["abs_path"] and not os.path.exists(rl["abs_path"]):
                    broken_rules.append(f"{rl['rec_id']}: rule target does not exist: {rl['rel_path'] or rl['abs_path']}")

        return {
            "stale_premises": stale_premises,
            "superseded_citations": superseded_citations,
            "broken_rule_paths": broken_rules,
        }


def prune_stale_dbs(max_age_days: int = STALE_DB_DAYS) -> list[str]:
    idx_dir = local_index_dir()
    cutoff = time.time() - max_age_days * 86400
    removed: list[str] = []
    try:
        names = os.listdir(idx_dir)
    except OSError:
        return removed
    for fn in names:
        if not (fn.startswith(("index-", "vault-")) and fn.endswith(".sqlite")):
            continue
        full = os.path.join(idx_dir, fn)
        try:
            if os.path.getmtime(full) < cutoff:
                _discard_sqlite_files(full)
                removed.append(full)
        except OSError:
            pass
    return removed
