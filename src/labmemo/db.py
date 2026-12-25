"""Per-Vault host-local SQLite WAL + FTS5 + graph index enforcing 3-tier clearance separation."""

from __future__ import annotations

import contextlib
import copy
import os
import re
import sqlite3
import stat
import sys
import threading
import time

from .config import ConfigError, ProjectSpec, Space, Workspace, locked_dir
from .shelf import SHELF_META_NAMES
from .text import fts_query, fts_tokens, normalize, short_hash, snippet

TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any, Iterator
    from .parse import ParsedFile

SCHEMA_VERSION = "11"
STALE_DB_DAYS = 7

# Search order: BM25, with this factor for the kinds that state what to do, so that they win near ties only
KIND_BOOST = 1.15
BOOSTED_KINDS = frozenset({"decision", "constraint", "rule", "incident"})
# A query that is one complete DOI, bare, as a URL, or after "doi:"
DOI_QUERY_RE = re.compile(r"(?:https?://(?:dx\.)?doi\.org/|doi\s*[:：]\s*)?(10\.\d{4,9}/\S+)", re.I)

# Record IDs compare without regard to letter case (``COLLATE NOCASE`` on every ID column)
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
    sig       TEXT NOT NULL,
    not_utf8  INTEGER NOT NULL DEFAULT 0,
    original  TEXT NOT NULL DEFAULT '',
    UNIQUE(space, path)
);

CREATE TABLE IF NOT EXISTS records (
    rec_num       INTEGER PRIMARY KEY,
    id            TEXT NOT NULL COLLATE NOCASE UNIQUE,
    space         TEXT NOT NULL,
    project       TEXT NOT NULL,
    kind          TEXT NOT NULL,
    base_status   TEXT NOT NULL,
    status        TEXT NOT NULL,
    date          TEXT NOT NULL,
    author        TEXT NOT NULL,
    title         TEXT NOT NULL,
    file_id       INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
    path          TEXT NOT NULL,
    line          INTEGER NOT NULL,
    end_line      INTEGER NOT NULL,
    stale_premise INTEGER NOT NULL DEFAULT 0,
    body          TEXT NOT NULL,
    evidence      TEXT NOT NULL,
    reopen_when   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_records_filter ON records(space, project, kind, status);
CREATE INDEX IF NOT EXISTS idx_records_file ON records(file_id);

-- Pieces of the extracted text of a bookshelf record or of a long note, and the words that a keyword table (path)
-- gives a record (is_words); piece N is the records_fts row -N
CREATE TABLE IF NOT EXISTS pages (
    page_num INTEGER PRIMARY KEY,
    rec_num  INTEGER NOT NULL REFERENCES records(rec_num) ON DELETE CASCADE,
    is_words INTEGER NOT NULL DEFAULT 0,
    label    TEXT NOT NULL,
    path     TEXT NOT NULL,
    line     INTEGER NOT NULL,
    body     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pages_rec ON pages(rec_num);
CREATE INDEX IF NOT EXISTS idx_pages_words ON pages(is_words) WHERE is_words = 1;

-- Entries left out of records because another entry uses the same ID; is_copy: a log entry with the same text
CREATE TABLE IF NOT EXISTS duplicates (
    rec_id  TEXT NOT NULL COLLATE NOCASE,
    line    INTEGER NOT NULL,
    is_copy INTEGER NOT NULL DEFAULT 0,
    file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_dup_rec ON duplicates(rec_id);
CREATE INDEX IF NOT EXISTS idx_dup_file ON duplicates(file_id);

CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(
    id_tok,
    title_tok,
    kw_tok,
    body_tok,
    tokenize = 'unicode61'
);

CREATE TABLE IF NOT EXISTS edges (
    src_id   TEXT NOT NULL COLLATE NOCASE,
    rel      TEXT NOT NULL,
    dst_id   TEXT NOT NULL COLLATE NOCASE,
    file_id  INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_id, rel);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_id, rel);
CREATE INDEX IF NOT EXISTS idx_edges_file ON edges(file_id);

CREATE TABLE IF NOT EXISTS rules (
    rule_id   INTEGER PRIMARY KEY,
    rec_id    TEXT NOT NULL COLLATE NOCASE,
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
    target_id TEXT NOT NULL COLLATE NOCASE,
    space     TEXT NOT NULL,
    label     TEXT NOT NULL,
    path      TEXT NOT NULL,
    file_id   INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_names_key ON names(norm_key);
CREATE INDEX IF NOT EXISTS idx_names_file ON names(file_id);

CREATE TABLE IF NOT EXISTS keywords (
    rec_id   TEXT NOT NULL COLLATE NOCASE,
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


_THREAD_LOCK = threading.RLock()


@contextlib.contextmanager
def _index_lock(db_path: str) -> Iterator[None]:
    """Hold the writer lock of one index file against other processes and against threads of this process."""
    with _THREAD_LOCK, locked_dir(os.path.dirname(db_path), lock_name=f".{os.path.basename(db_path)}.lock", shared=False):
        yield


def _discard_sqlite_files(db_path: str) -> None:
    for suffix in ("", "-wal", "-shm"):
        p = db_path + suffix
        if os.path.exists(p):
            try:
                os.unlink(p)
            except OSError:
                pass


# SQLite result codes that say the file holds no usable index: no such table, corrupt, not a database.
# Any other error (busy, disk full, I/O) leaves the file alone.
_REBUILD_CODES = frozenset({1, 11, 26})


def _schema_version(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT v FROM meta WHERE k='schema_version'").fetchone()
    return row["v"] if row else ""


def _open_current_db(db_path: str) -> sqlite3.Connection | None:
    """Open ``db_path`` if it holds an index of the current schema; None if it has to be (re)built."""
    if not os.path.isfile(db_path) or os.path.getsize(db_path) == 0:
        return None
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA foreign_keys = ON")
        if _schema_version(conn) == SCHEMA_VERSION:
            conn.execute("PRAGMA synchronous = NORMAL")
            return conn
    except sqlite3.DatabaseError as exc:
        conn.close()
        if getattr(exc, "sqlite_errorcode", 1) & 0xFF not in _REBUILD_CODES:
            raise
        return None
    conn.close()
    return None


def _open_read_only(db_path: str) -> sqlite3.Connection | None:
    """Open a filled index of the current schema without writing beside it; None if there is none.

    A WAL database without its -wal and -shm files can be read in a directory that cannot be written only as an
    immutable file; with them, a plain read-only connection also sees what they hold."""
    for options in ("mode=ro", "mode=ro&immutable=1"):
        if not os.path.isfile(db_path):
            return None
        try:
            conn = _connect_existing(db_path, options)
        except sqlite3.Error:
            continue
        try:
            conn.row_factory = sqlite3.Row
            if _schema_version(conn) == SCHEMA_VERSION and _meta(conn, "last_sync"):
                return conn
        except sqlite3.Error:
            pass
        conn.close()
    return None


def _open_single_vault_db(db_path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), mode=0o700, exist_ok=True)

    with _THREAD_LOCK:
        conn = _open_current_db(db_path)
    if conn is not None:
        return conn
    # One caller builds the file; the others wait for the lock and then find it complete
    with _index_lock(db_path):
        conn = _open_current_db(db_path)
        if conn is not None:
            return conn
        _discard_sqlite_files(db_path)
        # SQLite gives the -wal and -shm files the mode of the database file, so that file is private from the start
        fd = os.open(db_path, os.O_CREAT | os.O_RDWR, 0o600)
        os.fchmod(fd, 0o600)
        os.close(fd)
        conn = sqlite3.connect(db_path, timeout=30.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.executescript(SCHEMA_SQL)
            conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
            conn.commit()
        except sqlite3.Error:
            conn.close()
            raise
        return conn


def _meta(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
    return row["v"] if row else ""


def _file_stamp(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _set_meta(conn: sqlite3.Connection, **values: str) -> None:
    conn.executemany("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", list(values.items()))


class MemoDB:
    """Clearance-isolated per-Vault SQLite WAL + FTS5 + graph index coordinator."""

    def __init__(self, ws: Workspace, db_path: str | None = None, *, allow_stale: bool = False) -> None:
        """``allow_stale``: for commands that only read. An index that cannot be written is then used as it is."""
        self.ws = ws
        self._override_path = db_path
        self._allow_stale = allow_stale
        self._read_only: set[str] = set()  # vaults whose index is used without an update
        self._conns: dict[str, tuple[str, str, sqlite3.Connection]] = {}  # vault: (signature, index path, connection)

    @property
    def path(self) -> str:
        return self._override_path or self.ws.index_db_path()

    def _db_path_for(self, sp_name: str) -> str:
        if self._override_path:
            return self._override_path
        return self.ws.space_db_path(sp_name)

    def _open(self, space_name: str | None = None) -> tuple[str, sqlite3.Connection]:
        """``(index path, connection)`` of a vault.

        The index path follows the vault's projects and directories; when these change, the new index is opened."""
        name = space_name or (self.ws.active_space if self.ws.active_space in self.ws.spaces else "personal")
        if self._override_path:
            name, signature = "__override__", self._override_path
        else:
            signature = self.ws.spaces[name].db_signature()
        cached = self._conns.get(name)
        if cached is not None and cached[0] == signature:
            return cached[1], cached[2]
        if cached is not None:
            del self._conns[name]
            cached[2].close()
        try:
            path = self._db_path_for(name)
            conn = _open_single_vault_db(path)
        except (ConfigError, OSError, sqlite3.Error):
            found = self._open_as_it_is(name) if self._allow_stale and not self._override_path else None
            if found is None:
                raise
            path, conn = found
            self._use_as_it_is(name, path, conn)
        self._conns[name] = (signature, path, conn)
        return path, conn

    def _open_as_it_is(self, name: str) -> tuple[str, sqlite3.Connection] | None:
        """The index of a vault in a directory that can be read but not written."""
        view = copy.copy(self.ws)
        try:
            readable = self.ws.local_index_dir(need_write=False)
        except ConfigError:
            return None
        view.local_index_dir = lambda **_: readable  # type: ignore[method-assign]
        path = view.space_db_path(name)
        conn = _open_read_only(path)
        return None if conn is None else (path, conn)

    def _use_as_it_is(self, name: str, path: str, conn: sqlite3.Connection) -> None:
        if not self._read_only:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(_meta(conn, "last_sync"))))
            sys.stderr.write(
                f"labmemo: the index {path} cannot be updated here; results may be out of date (last update {when})\n"
            )
        self._read_only.add(name)

    def connect(self, space_name: str | None = None) -> sqlite3.Connection:
        return self._open(space_name)[1]

    def _visible_conns(self, space_filter: str | None = None) -> list[tuple[Space, sqlite3.Connection]]:
        spaces = self.ws.visible_spaces(space_filter)
        if self._override_path:
            c = self.connect()
            return [(spaces[0], c)] if spaces else []
        return [(sp, self.connect(sp.name)) for sp in spaces]

    def close(self) -> None:
        for _, _, conn in list(self._conns.values()):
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
        """Records and references in the visible vaults; a worker's totals leave out files hidden from it."""
        recs, edges = 0, 0
        seen: set[int] = set()
        for _, conn in self._visible_conns(space):
            if id(conn) in seen:
                continue
            seen.add(id(conn))
            per_file = conn.execute("SELECT path, COUNT(*) FROM records GROUP BY path").fetchall()
            recs += sum(n for path, n in per_file if not self.ws.is_hidden_for_caller(path))
            per_file = conn.execute("SELECT f.path, COUNT(*) FROM edges JOIN files f USING (file_id) GROUP BY f.path").fetchall()
            edges += sum(n for path, n in per_file if not self.ws.is_hidden_for_caller(path))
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
            db_p, conn = self._open(sp.name)
            if sp.name in self._read_only:
                continue
            try:
                st = self._refresh_vault_group([sp], conn, db_p, min_interval_sec)
            except (ConfigError, OSError, sqlite3.Error):
                if not (self._allow_stale and _meta(conn, "last_sync")):
                    raise
                self._use_as_it_is(sp.name, db_p, conn)
                continue
            for k in totals:
                totals[k] += st[k]

        if any(sp.name == "personal" for sp in target_spaces) and not self._read_only:
            self._reconcile_cross_vault_premises()
        return totals

    def _policy_key(self, spaces: list[Space]) -> str:
        """Hash of the configuration that decides which files an index holds, besides what names the index file."""
        return short_hash(
            repr(
                [
                    self.ws.personal_excludes,
                    [(sp.name, sp.root, sp.isolated, sp.excludes) for sp in self.ws.shared_spaces.values()],
                    [(sp.name, p.name, p.root, p.track_file, p.aliases) for sp in spaces for p in sp.projects.values()],
                ]
            ),
            16,
        )

    def _refresh_vault_group(
        self,
        spaces: list[Space],
        conn: sqlite3.Connection,
        db_path: str,
        min_interval_sec: float,
    ) -> dict[str, int]:
        policy = self._policy_key(spaces)
        if min_interval_sec > 0 and _meta(conn, "policy") == policy:
            try:
                if time.time() - float(_meta(conn, "last_sync") or 0) < min_interval_sec:
                    return {"added": 0, "updated": 0, "removed": 0}
            except ValueError:
                pass

        from .parse import clashing_id_tags, discover_candidate_files, page_files, parse_discovered_file

        # Rows read before the walk: a row that another process adds during the walk is not taken for a removed file
        before = self._indexed_files(conn)
        discovered = discover_candidate_files(self.ws, spaces=spaces)
        id_tags = clashing_id_tags(discovered)
        found: dict[tuple[str, str], tuple[Any, ...]] = {}
        for sp, proj, role, fpath in discovered:
            stamp = _file_stamp(fpath)
            if stamp is None:
                continue
            pages = page_files(self.ws, sp, fpath) if role == "paper" else []
            tag = id_tags.get((sp.name, fpath), "")
            # What the records depend on besides the file itself: its role, project and ID tag, and its page texts
            deps = [role, proj.name if proj else "", tag, [(os.path.basename(pp), _file_stamp(pp)) for pp in pages]]
            found[(sp.name, fpath)] = (sp, proj, role, pages, tag, (*stamp, short_hash(repr(deps), 16)))

        def differences(rows: dict[tuple[str, str], tuple[int, tuple[Any, ...]]]) -> tuple[list[Any], list[Any]]:
            changed = [key for key, item in found.items() if key not in rows or rows[key][1] != item[-1]]
            removed = [key for key in rows if key not in found and before.get(key) == rows[key]]
            return changed, removed

        if not any(differences(before)):
            with conn:
                _set_meta(conn, last_sync=str(time.time()), policy=policy)
            return {"added": 0, "updated": 0, "removed": 0}

        # Serialize concurrent writers to the same vault SQLite file via host-local fcntl lock
        with _index_lock(db_path):
            rows = self._indexed_files(conn)
            changed, removed = differences(rows)
            old_ids = [rows[key][0] for key in (*changed, *removed) if key in rows]
            # An entry left out as a duplicate is read again once the file holding the used entry changes
            for fid in old_ids:
                for dup in conn.execute(
                    "SELECT DISTINCT f.file_id, f.space, f.path FROM records r JOIN duplicates d ON d.rec_id = r.id "
                    "JOIN files f ON f.file_id = d.file_id WHERE r.file_id = ?",
                    (fid,),
                ).fetchall():
                    key = (dup["space"], dup["path"])
                    if key in found and key not in changed:
                        changed.append(key)
                        old_ids.append(dup["file_id"])

            wanted = set(changed)
            parsed: list[tuple[ParsedFile, tuple[Any, ...]]] = []
            for key, (sp, proj, role, pages, tag, stamp) in found.items():
                if key in wanted:
                    parsed.append((parse_discovered_file(sp, proj, role, key[1], pages=pages, id_tag=tag), stamp))

            with conn:
                for fid in old_ids:
                    self._delete_file_rows(conn, fid)
                for pf, stamp in parsed:
                    cur = conn.execute(
                        "INSERT INTO files(space, project, role, path, mtime_ns, size, sig, not_utf8, original) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (pf.space, pf.project, pf.role, pf.path, *stamp, int(pf.undecodable), pf.original),
                    )
                    self._insert_parsed_file(conn, int(cur.lastrowid), pf)
                if parsed or old_ids:
                    self._attach_keywords(conn)
                    self._recompute_graph_statuses(conn)
                    _set_meta(conn, changed_at=str(time.time_ns()))
                _set_meta(conn, last_sync=str(time.time()), policy=policy)

        updated_cnt = sum(1 for key in changed if key in rows)
        return {"added": len(changed) - updated_cnt, "updated": updated_cnt, "removed": len(removed)}

    def _indexed_files(self, conn: sqlite3.Connection) -> dict[tuple[str, str], tuple[int, tuple[Any, ...]]]:
        """``{(space, path): (file_id, (mtime_ns, size, sig))}`` of the files in the index."""
        rows = conn.execute("SELECT file_id, space, path, mtime_ns, size, sig FROM files").fetchall()
        return {(r["space"], r["path"]): (r["file_id"], (r["mtime_ns"], r["size"], r["sig"])) for r in rows}

    def _reconcile_cross_vault_premises(self) -> None:
        """Set ``stale_premise`` of personal records from the active records of the mounted, non-isolated vaults.

        Runs again when one of these indexes or the set of mounted vaults changed since the last run."""
        p_path, p_conn = self._open("personal")
        vaults = [self.ws.personal, *(sp for sp in self.ws.shared_spaces.values() if not sp.isolated)]
        # An index that was never filled says nothing about its vault's records
        for sp in vaults:
            path, conn = self._open(sp.name)
            if not _meta(conn, "last_sync"):
                self._refresh_vault_group([sp], conn, path, 0.0)
        state = " ".join(f"{sp.name}={_meta(self.connect(sp.name), 'changed_at')}" for sp in vaults)
        if _meta(p_conn, "premise_state") == state:
            return

        active_ids: set[str] = set()
        for sp in vaults:
            rows = self.connect(sp.name).execute("SELECT id FROM records WHERE status = 'active'")
            active_ids.update(row["id"].lower() for row in rows)

        with _index_lock(p_path):
            with p_conn:
                stale: dict[str, tuple[int, int]] = {}
                for row in p_conn.execute(
                    "SELECT r.id, r.stale_premise, e.dst_id FROM edges e JOIN records r ON r.id = e.src_id "
                    "WHERE r.status = 'active' AND e.rel = 'depends'"
                ).fetchall():
                    missing = int(row["dst_id"].lower() not in active_ids)
                    stale[row["id"]] = (row["stale_premise"], max(missing, stale.get(row["id"], (0, 0))[1]))
                p_conn.executemany(
                    "UPDATE records SET stale_premise = ? WHERE id = ?",
                    [(now, rid) for rid, (was, now) in stale.items() if was != now],
                )
                _set_meta(p_conn, premise_state=state)

    def _delete_file_rows(self, conn: sqlite3.Connection, file_id: int) -> None:
        rec_nums = [
            r[0] for r in conn.execute("SELECT rec_num FROM records WHERE file_id = ?", (file_id,)).fetchall()
        ]
        for rn in rec_nums:
            self._delete_fts_rows(conn, rn)
        conn.execute("DELETE FROM files WHERE file_id = ?", (file_id,))

    def _delete_fts_rows(self, conn: sqlite3.Connection, rec_num: int) -> None:
        pages = conn.execute("SELECT -page_num FROM pages WHERE rec_num = ?", (rec_num,)).fetchall()
        conn.executemany("DELETE FROM records_fts WHERE rowid = ?", [(rec_num,), *(tuple(r) for r in pages)])

    def _insert_parsed_file(self, conn: sqlite3.Connection, file_id: int, pf: ParsedFile) -> None:
        from .parse import id_rank

        left_out: set[str] = set()
        rec_nums: dict[str, int] = {}
        duplicates = [(rid, line, 0, file_id) for rid, line in pf.duplicates]
        for rec in pf.records:
            existing = conn.execute(
                "SELECT rec_num, base_status, path, line, body, file_id FROM records WHERE id = ?", (rec.id,)
            ).fetchone()
            if existing is not None:
                is_copy = int(pf.role == "log" and rec.body == existing["body"])
                # Equal ranks go by path, so that the result does not depend on the order of updates
                if (-id_rank(rec.status), rec.path) < (-id_rank(existing["base_status"]), existing["path"]):
                    duplicates.append((rec.id, existing["line"], is_copy, existing["file_id"]))
                    self._delete_fts_rows(conn, existing["rec_num"])
                    conn.execute("DELETE FROM records WHERE rec_num = ?", (existing["rec_num"],))
                    for table, col in (("edges", "src_id"), ("rules", "rec_id"), ("names", "target_id")):
                        conn.execute(
                            f"DELETE FROM {table} WHERE {col} = ? AND file_id = ?", (rec.id, existing["file_id"])
                        )
                else:
                    duplicates.append((rec.id, rec.line, is_copy, file_id))
                    left_out.add(rec.id)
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
            rn = rec_nums[rec.id] = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO records_fts(rowid, id_tok, title_tok, kw_tok, body_tok) VALUES (?,?,?,'',?)",
                (
                    rn,
                    fts_tokens(f"{rec.id} {rec.project}"),
                    fts_tokens(rec.title),
                    fts_tokens(f"{rec.body}\n{rec.evidence}\n{rec.reopen_when}"),
                ),
            )

        for pg in pf.pages:
            if pg.rec_id not in rec_nums:
                continue
            cur = conn.execute(
                "INSERT INTO pages(rec_num, label, path, line, body) VALUES (?,?,?,?,?)",
                (rec_nums[pg.rec_id], pg.label, pg.path, pg.line, pg.body),
            )
            conn.execute(
                "INSERT INTO records_fts(rowid, id_tok, title_tok, kw_tok, body_tok) VALUES (?,'','','',?)",
                (-int(cur.lastrowid), fts_tokens(pg.body)),
            )

        if duplicates:
            conn.executemany("INSERT INTO duplicates(rec_id, line, is_copy, file_id) VALUES (?,?,?,?)", duplicates)
        if pf.edges:
            conn.executemany(
                "INSERT INTO edges(src_id, rel, dst_id, file_id) VALUES (?,?,?,?)",
                [(e.src_id, e.rel, e.dst_id, file_id) for e in pf.edges if e.src_id not in left_out],
            )
        if pf.rules:
            conn.executemany(
                "INSERT INTO rules(rec_id, space, project, rel_path, abs_path, is_dir, rule_text, file_id) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [
                    (r.rec_id, r.space, r.project, r.rel_path, r.abs_path, int(r.is_dir), r.rule_text, file_id)
                    for r in pf.rules
                    if r.rec_id not in left_out
                ],
            )
        if pf.names:
            conn.executemany(
                "INSERT INTO names(norm_key, kind, target_id, space, label, path, file_id) VALUES (?,?,?,?,?,?,?)",
                [(n.norm_key, n.kind, n.target_id, n.space, n.label, n.path, file_id) for n in pf.names if n.target_id not in left_out],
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

    def _attach_keywords(self, conn: sqlite3.Connection) -> None:
        """Make the words of the keyword tables find their records: one piece per record and table.

        A piece keeps the path of its table, so that a query leaves out the words of a table hidden from its caller."""
        words: dict[tuple[int, str], set[str]] = {}
        for r in conn.execute(
            "SELECT r.rec_num, f.path, k.kw_raw FROM keywords k JOIN files f ON f.file_id = k.file_id "
            "JOIN records r ON r.id = k.rec_id"
        ).fetchall():
            words.setdefault((r["rec_num"], r["path"]), set()).add(r["kw_raw"])
        wanted = {key: ", ".join(sorted(found)) for key, found in words.items()}
        for r in conn.execute("SELECT page_num, rec_num, path, body FROM pages WHERE is_words = 1").fetchall():
            key = (r["rec_num"], r["path"])
            if wanted.get(key) == r["body"]:
                del wanted[key]
                continue
            conn.execute("DELETE FROM records_fts WHERE rowid = ?", (-r["page_num"],))
            conn.execute("DELETE FROM pages WHERE page_num = ?", (r["page_num"],))
        for (rec_num, path), text in wanted.items():
            cur = conn.execute(
                "INSERT INTO pages(rec_num, is_words, label, path, line, body) VALUES (?,1,'',?,1,?)", (rec_num, path, text)
            )
            conn.execute(
                "INSERT INTO records_fts(rowid, id_tok, title_tok, kw_tok, body_tok) VALUES (?,'','',?,'')",
                (-int(cur.lastrowid), fts_tokens(text)),
            )

    def _recompute_graph_statuses(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "UPDATE records SET status = base_status, stale_premise = 0 WHERE status != base_status OR stale_premise != 0"
        )
        conn.execute(
            """
            UPDATE records
            SET status = 'superseded'
            WHERE status IN ('active', 'pending')
              AND id IN (
                  SELECT e.dst_id
                  FROM edges e
                  JOIN records src ON src.id = e.src_id
                  WHERE e.rel IN ('replaces', 'corrects')
                    AND src.base_status NOT IN ('retracted', 'pending')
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
    def _is_hidden(self, path: str, space: str) -> bool:
        """Whether a record of ``path`` is hidden from the caller. A bookshelf entry is hidden together with its
        folder and with its original, which lies in that folder or where ``source_path`` points."""
        if self.ws.is_hidden_for_caller(path):
            return True
        if os.path.basename(path) not in SHELF_META_NAMES:
            return False
        row = self.connect(space).execute("SELECT role, original FROM files WHERE space = ? AND path = ?", (space, path)).fetchone()
        if row is None or row["role"] != "paper":
            return False
        folder = os.path.dirname(path)
        try:
            related = [folder, *(os.path.join(folder, name) for name in os.listdir(folder))]
        except OSError:
            related = [folder]
        return any(self.ws.is_hidden_for_caller(p) for p in (*related, *filter(None, [row["original"]])))

    def _filter_hidden(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [r for r in rows if not self._is_hidden(r["path"], r["space"])]

    def _best_rows(
        self,
        conn: sqlite3.Connection,
        sql: str,
        params: list[Any],
        limit: int,
        spaces: set[str],
        must_hold: re.Pattern[str] | None = None,
    ) -> list[dict[str, Any]]:
        """The first ``limit`` records of an ordered hit query that the caller may see, one row per record.

        A hit on extracted page text gives its record with the page's ``path``, ``line``, ``page`` label and text.
        With ``must_hold``, only text that matches the pattern counts as a hit."""
        out: list[dict[str, Any]] = []
        taken: set[int] = set()
        conn.execute("BEGIN")  # one snapshot for the hits and the rows read for them
        try:
            for hit in conn.execute(sql, params):
                if hit["rec_num"] in taken or hit["space"] not in spaces or self._is_hidden(hit["path"], hit["space"]):
                    continue
                page = None
                if hit["page_num"] is not None:
                    page = conn.execute("SELECT * FROM pages WHERE page_num = ?", (hit["page_num"],)).fetchone()
                    if self.ws.is_hidden_for_caller(page["path"]):
                        continue
                rec = dict(conn.execute("SELECT * FROM records WHERE rec_num = ?", (hit["rec_num"],)).fetchone())
                if must_hold is not None:
                    fields = ("id", "title", "body", "evidence", "reopen_when")
                    if not must_hold.search(normalize(page["body"] if page is not None else "\n".join(rec[k] for k in fields))):
                        continue
                taken.add(hit["rec_num"])
                rec["score"] = hit["score"]
                rec["match_text"] = rec["body"]
                if page is not None and not page["is_words"]:
                    rec.update(path=page["path"], line=page["line"], end_line=page["line"], page=page["label"])
                    rec["match_text"] = page["body"]
                out.append(rec)
                if len(out) >= limit:
                    break
        finally:
            conn.rollback()
        return out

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
        # A complete DOI is found as a whole, never by its fragments
        must_hold = None
        if doi := DOI_QUERY_RE.fullmatch(q_clean):
            q_clean = doi.group(1).rstrip(".,;:)]}>\"'").lower()
            must_hold = re.compile(re.escape(q_clean) + r"(?![a-z0-9])")
        expr = fts_query(q_clean, require_all=must_hold is not None) if q_clean else ""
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
        space_names = {sp.name for sp in self.ws.visible_spaces(space)}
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
                where.append("r.file_id IN (SELECT file_id FROM files WHERE role IN ('paper', 'catalog'))")
            elif kind:
                where.append("r.kind = ?")
                params.append(kind)

            if status and status != "all":
                where.append("r.status = ?")
                params.append(status)

            where_sql = " AND ".join(where)
            if not q_clean:
                sql = f"""
                    SELECT r.rec_num, r.space, r.path, NULL AS page_num, 0.0 AS score
                    FROM records r WHERE {where_sql} ORDER BY r.date DESC, r.rec_num DESC
                """
            else:
                sql = f"""
                    SELECT r.rec_num, r.space, r.path, p.page_num, bm25(records_fts, 8.0, 4.0, 4.0, 1.0) AS score
                    FROM records_fts f
                    LEFT JOIN pages p ON p.page_num = -f.rowid
                    JOIN records r ON r.rec_num = COALESCE(p.rec_num, f.rowid)
                    WHERE records_fts MATCH ? AND {where_sql}
                    ORDER BY score ASC
                """
                params.insert(0, expr)
            combined.extend(self._best_rows(conn, sql, params, limit * 2, space_names, must_hold))

        if q_clean:
            q_norm = normalize(q_clean)
            combined.sort(
                key=lambda r: (
                    0 if r["id"].lower() == q_clean.lower() else 1 if normalize(r["title"]) == q_norm else 2,
                    r["score"] * (KIND_BOOST if r["kind"] in BOOSTED_KINDS else 1.0),
                )
            )
        else:
            combined.sort(key=lambda r: (r.get("date") or "", int(r.get("rec_num") or 0)), reverse=True)

        hits = combined[:limit]
        for item in hits:
            item["snippet"] = snippet(item.pop("match_text"), q_clean)
            if item.get("page"):
                item["snippet"] = f"[{item['page']}] {item['snippet'].removeprefix('[' + item['page'] + ']').strip()}"
            item["display_path"] = self.ws.display_path(item.get("path", ""))
        return hits

    def get_record(self, rec_id: str, *, space: str | None = None) -> dict[str, Any] | None:
        rid = rec_id.strip()
        conns = self._visible_conns(space)
        candidates = [(conn, rid) for _, conn in conns]
        if ":" in rid and "/" not in rid.split(":", 1)[0]:
            candidates += [(conn, f"{sp.name}/{rid}") for sp, conn in conns if sp.name != "personal"]
        space_names = {sp.name for sp in self.ws.visible_spaces(space)}
        for conn, cand in candidates:
            row = conn.execute("SELECT * FROM records WHERE id = ?", (cand,)).fetchone()
            if row is not None and row["space"] in space_names:
                d = dict(row)
                if self._is_hidden(d["path"], d["space"]):
                    return None
                d["display_path"] = self.ws.display_path(d.get("path", ""))
                return d
        return None

    def history_chain(self, rec_id: str, *, space: str | None = None) -> list[dict[str, Any]]:
        rec = self.get_record(rec_id, space=space)
        canonical = rec["id"] if rec else rec_id.strip()
        target_sp = rec["space"] if rec else None
        conn = self.connect(target_sp) if (target_sp and not self._override_path) else self.connect()
        # Steps from the record: older decisions below zero, newer ones above; each is visited once, so cycles end
        found: dict[str, tuple[str, int]] = {canonical.lower(): (canonical, 0)}
        for col, other, step in (("dst_id", "src_id", -1), ("src_id", "dst_id", 1)):
            frontier, level = [canonical], 0
            while frontier:
                level += step
                reached: list[str] = []
                for cur in frontier:
                    for (rid,) in conn.execute(
                        f"SELECT {col} FROM edges WHERE {other} = ? AND rel IN ('replaces', 'corrects')", (cur,)
                    ):
                        if rid.lower() not in found:
                            found[rid.lower()] = (rid, level)
                            reached.append(rid)
                frontier = reached
        rows = []
        for rid, level in found.values():
            row = conn.execute("SELECT * FROM records WHERE id = ?", (rid,)).fetchone()
            if row is not None:
                rows.append({**dict(row), "depth": level})
        rows.sort(key=lambda r: (r["depth"], r["date"], r["line"]))
        out = self._filter_hidden(rows)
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
                "SELECT e.rel, r.* FROM edges e JOIN records r ON r.id = e.src_id WHERE e.dst_id = ?",
                (canonical,),
            ).fetchall():
                incoming.append(dict(inc))

        # 3-hop BFS across visible vaults for active dependents
        impact_map: dict[str, dict[str, Any]] = {}
        frontier = [canonical]
        visited = {canonical.lower()}
        for depth in range(1, 4):
            next_frontier: list[str] = []
            for cur in frontier:
                seen_c2: set[int] = set()
                for _, conn in conns:
                    if id(conn) in seen_c2:
                        continue
                    seen_c2.add(id(conn))
                    rows = conn.execute(
                        """
                        SELECT r.id, r.space, r.project, r.kind, r.status, r.title, r.path, r.line
                        FROM edges e
                        JOIN records r ON r.id = e.src_id
                        WHERE e.dst_id = ? AND e.rel = 'depends' AND r.status = 'active'
                        """,
                        (cur,),
                    ).fetchall()
                    for r in rows:
                        rl = r["id"].lower()
                        if rl not in visited:
                            visited.add(rl)
                            d = dict(r)
                            d["depth"] = depth
                            impact_map[r["id"]] = d
                            next_frontier.append(r["id"])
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

        def below(path: str, top: str) -> bool:
            return path == top or path.startswith(top.rstrip(os.sep) + os.sep)

        # Each target as written and with its links resolved, with (space, project, path below the project root)
        probes: list[tuple[set[str], set[tuple[str, str, str]]]] = []
        vis_projects = [p for sp in self.ws.visible_spaces(space) for p in sp.projects.values()]
        for raw_p in paths:
            places = {os.path.abspath(raw_p), os.path.realpath(raw_p)}
            rels: set[tuple[str, str, str]] = set()
            for pspec in vis_projects:
                for root in {pspec.root, os.path.realpath(pspec.root)}:
                    for place in places:
                        if below(place, root):
                            rel = os.path.relpath(place, root).replace(os.sep, "/")
                            rels.add((pspec.space, pspec.name, "" if rel == "." else rel))
            probes.append((places, rels))

        matched: list[dict[str, Any]] = []
        seen_rules: set[tuple[str, str]] = set()
        for row in all_rules:
            if self.ws.is_hidden_for_caller(row["source_path"]):
                continue
            # A target covers what lies below it, also when the directory was created after the rule was indexed
            r_abs, r_proj, r_rel = row["abs_path"], row["project"], row["rel_path"]
            hit = False
            for places, rels in probes:
                # A rule covers its own vault's project and personal working copies of that project
                hit = (bool(r_abs) and any(below(place, r_abs) for place in places)) or any(
                    sp_name in (row["space"], "personal") and name == r_proj and (not r_rel or below(rel, r_rel.rstrip("/")))
                    for sp_name, name, rel in rels
                )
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

        def add_ptr(kind: str, target_id: str, label: str, path: str, line: int = 1, *, space_name: str) -> None:
            if len(pointers) >= limit or target_id in seen_targets or self._is_hidden(path, space_name):
                return
            seen_targets.add(target_id)
            pointers.append({"kind": kind, "id": target_id, "label": label, "path": self.ws.display_path(path), "line": line})

        # An ID after a colon belongs to the project named before it, whatever characters that name holds
        projects = [p for p_sp, _ in conns for p in p_sp.projects.values()]
        known = sorted(((w.lower(), p.qualified) for p in projects for w in (p.name, p.qualified, *p.aliases) if w), key=lambda x: -len(x[0]))

        def named_project(before: str) -> str:
            low = before.lower()
            for word, qualified in known:
                at = len(low) - len(word)
                if low.endswith(word) and not (at and word[0].isascii() and re.match(r"[a-z0-9_.&/-]", low[at - 1])):
                    return qualified
            return ""

        for m in re.finditer(r"(?<![A-Za-z0-9_.-])(D(?:\d+|-\d{8}-[A-Za-z0-9_-]+)|S\d+)\b", text):
            if text[: m.start()].endswith(":"):
                owner = named_project(text[: m.start() - 1])
            else:
                from .parse import is_chem_or_grade_token

                owner = "" if is_chem_or_grade_token(text, *m.span()) else current_project
            rec = self.get_record(f"{owner}:{m.group(1)}", space=space) if owner else None
            if rec:
                add_ptr(rec["kind"], rec["id"], rec["title"], rec["path"], rec["line"], space_name=rec["space"])

        for m in re.finditer(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)", text):
            doi = m.group(1).rstrip(".,;:)]}>\"'").lower()
            for _, conn in conns:
                for r in conn.execute("SELECT * FROM names WHERE norm_key = ?", (doi,)).fetchall():
                    add_ptr("paper", r["target_id"], r["label"], r["path"], space_name=r["space"])

        for m in re.finditer(r"\barxiv\s*[:/]\s*(\d{4}\.\d{4,5})", text, re.I):
            for _, conn in conns:
                for r in conn.execute("SELECT * FROM names WHERE norm_key GLOB ?", (f"arxiv:{m.group(1)}*",)).fetchall():
                    add_ptr("paper", r["target_id"], r["label"], r["path"], space_name=r["space"])

        tokens = set(re.findall(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", norm_text))
        # Bookshelf entries by folder name; a plain word ("review") is no reference
        for tok in sorted(t for t in tokens if len(t) >= 5 and re.search(r"[a-z]", t) and re.search(r"[0-9_-]", t)):
            for _, conn in conns:
                for r in conn.execute(
                    "SELECT * FROM names WHERE norm_key = ? AND kind NOT IN ('project', 'decision', 'knowledge')", (tok,)
                ).fetchall():
                    add_ptr(r["kind"], r["target_id"], r["label"], r["path"], space_name=r["space"])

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
                        row = self.connect(p.space).execute(
                            "SELECT label FROM names WHERE norm_key = ? AND kind = 'project' AND target_id = ?",
                            (normalize(p.name), p.qualified),
                        ).fetchone()
                        add_ptr("project", p.qualified, p.summary or (row["label"] if row else p.name), p.status_path, 1, space_name=p.space)
                        break

        hits_by_rec: dict[str, set[str]] = {}
        seen_c: set[int] = set()
        for _, conn in conns:
            if id(conn) in seen_c:
                continue
            seen_c.add(id(conn))
            hidden_tables = {
                r["path"]
                for r in conn.execute("SELECT path FROM files WHERE role = 'keywords'").fetchall()
                if self.ws.is_hidden_for_caller(r["path"])
            }
            for kr in conn.execute(
                "SELECT k.rec_id, k.kw_norm, f.path FROM keywords k JOIN files f ON f.file_id = k.file_id"
            ).fetchall():
                kn = kr["kw_norm"]
                if not kn or kr["path"] in hidden_tables:
                    continue
                ok = (kn in tokens) if re.fullmatch(r"[a-z0-9_.-]+", kn) else (kn in norm_text)
                if ok:
                    hits_by_rec.setdefault(kr["rec_id"], set()).add(kn)
        for rid, matched_kws in sorted(hits_by_rec.items(), key=lambda kv: -len(kv[1])):
            if len(matched_kws) >= 2:
                rec = self.get_record(rid, space=space)
                if rec and rec["status"] == "active":
                    add_ptr(rec["kind"], rec["id"], rec["title"], rec["path"], rec["line"], space_name=rec["space"])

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
            if triggered and self._scene_source_allowed(r["space"], r["source_path"]):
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

    def _scene_source_allowed(self, space_name: str, path: str) -> bool:
        """Whether a scene of vault ``space_name`` may show ``path`` now (links are followed at the time of use)."""
        sp = self.ws.spaces.get(space_name)
        return (
            sp is not None
            and os.path.isfile(path)
            and self.ws.may_index(sp, path)
            and not self.ws.is_excluded(path)
            and not self.ws.is_hidden_for_caller(path)
        )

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
        duplicate_ids: list[str] = []
        undecodable: list[str] = []
        seen_c2: set[int] = set()
        for _, conn in conns:
            if id(conn) in seen_c2:
                continue
            seen_c2.add(id(conn))
            for e in conn.execute(
                "SELECT r.id AS src_id, r.kind AS src_kind, r.path, r.line, e.rel, e.dst_id "
                "FROM edges e JOIN records r ON r.id = e.src_id WHERE r.status = 'active'"
            ).fetchall():
                if self.ws.is_hidden_for_caller(e["path"]):
                    continue
                dst_low = e["dst_id"].lower()
                dst_info = all_records.get(dst_low)
                if e["rel"] == "depends" and dst_low not in active_ids:
                    st_lbl = dst_info["status"] if dst_info else "missing"
                    stale_premises.append(
                        f"{e['src_id']} ({self.ws.display_path(e['path'])}:{e['line']}) depends on {e['dst_id']} ({st_lbl})"
                    )
                elif e["rel"] == "mentions" and e["src_kind"] in ("decision", "constraint") and dst_info and dst_info["status"] not in ("active", "pending"):
                    superseded_citations.append(
                        f"{e['src_id']} ({self.ws.display_path(e['path'])}:{e['line']}) cites {e['dst_id']} ({dst_info['status']})"
                    )
            for rl in conn.execute(
                "SELECT rl.rec_id, rl.rel_path, rl.abs_path, r.path FROM rules rl JOIN records r ON r.id = rl.rec_id"
            ).fetchall():
                if rl["abs_path"] and not os.path.exists(rl["abs_path"]) and not self.ws.is_hidden_for_caller(rl["path"]):
                    broken_rules.append(f"{rl['rec_id']}: rule target does not exist: {rl['rel_path'] or rl['abs_path']}")

            for path, space_name in conn.execute("SELECT path, space FROM files WHERE not_utf8 = 1 ORDER BY path").fetchall():
                if not self._is_hidden(path, space_name):
                    undecodable.append(
                        f"{self.ws.display_path(path)} is not valid UTF-8, so its records may not be found: convert it to UTF-8"
                    )

            # An interrupted rotation leaves copies of log entries; a catalog row may repeat the ID of an entry with
            # its own folder, but not that of another row
            for d in conn.execute(
                "SELECT d.rec_id, d.line, f.space, f.path, r.path AS used_path, r.line AS used_line "
                "FROM duplicates d JOIN files f ON f.file_id = d.file_id JOIN records r ON r.id = d.rec_id "
                "WHERE d.is_copy = 0 AND (f.role != 'catalog' OR r.file_id = d.file_id) ORDER BY f.path, d.line"
            ).fetchall():
                if self._is_hidden(d["path"], d["space"]) or self._is_hidden(d["used_path"], d["space"]):
                    continue
                duplicate_ids.append(
                    f"Duplicate ID {d['rec_id']}: {self.ws.display_path(d['path'])}:{d['line']} is not indexed because "
                    f"{self.ws.display_path(d['used_path'])}:{d['used_line']} uses the same ID"
                )

        return {
            "undecodable_files": undecodable,
            "duplicate_ids": duplicate_ids,
            "stale_premises": stale_premises,
            "superseded_citations": superseded_citations,
            "broken_rule_paths": broken_rules,
        }


# Index files labmemo writes: the name, the ``meta`` key that states the version, and tables that must be there.
# First :meth:`Workspace.space_db_path`, then the single index per configuration of labmemo 0.1.
_INDEX_SCHEMES = (
    (re.compile(r"vault-[A-Za-z0-9_-]{1,24}-[0-9a-f]{10}-v2\.sqlite"), "schema_version", {"files", "records", "records_fts"}),
    (re.compile(r"index-[0-9a-f]{6}-v\d+\.sqlite"), "version", {"src", "rec", "term"}),
)


def _connect_existing(path: str, options: str) -> sqlite3.Connection:
    from urllib.parse import quote

    return sqlite3.connect(f"file:{quote(path)}?{options}", uri=True, timeout=0)


def _is_own_index(path: str) -> bool:
    """Whether ``path`` is an index file labmemo wrote, by its exact name and its content.

    The file is read as immutable: SQLite takes no lock and creates no ``-wal`` / ``-shm`` beside it."""
    for name_re, key, tables in _INDEX_SCHEMES:
        if name_re.fullmatch(os.path.basename(path)):
            break
    else:
        return False
    try:
        with contextlib.closing(_connect_existing(path, "mode=ro&immutable=1")) as conn:
            present = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            row = conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
    except sqlite3.Error:
        return False
    return tables <= present and row is not None and re.match(r"\d+(?: |$)", str(row[0])) is not None


def _remove_unused_index(path: str) -> bool:
    """Delete one of labmemo's own index files unless a connection to it is open anywhere."""
    with contextlib.closing(_connect_existing(path, "mode=rw")) as conn:
        try:
            # SQLite leaves WAL mode only when no other connection has the file open
            if conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0] != "delete":
                return False
            conn.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error:
            return False
        _discard_sqlite_files(path)
    return not os.path.lexists(path)


def prune_stale_dbs(ws: Workspace, max_age_days: int = STALE_DB_DAYS) -> list[str]:
    """Remove labmemo's index files unused for ``max_age_days``, never those of the current configuration.

    Files of other programs, symbolic links and indexes that are open stay as they are."""
    idx_dir = ws.local_index_dir()
    current = {ws.space_db_path(name) for name in ws.spaces}
    cutoff = time.time() - max_age_days * 86400

    def is_stale(path: str) -> bool:
        # An open WAL database keeps its -wal and -shm files, which change while the main file does not
        companions = [path + sfx for sfx in ("-wal", "-shm") if os.path.lexists(path + sfx)]
        return all(stat.S_ISREG(st.st_mode) and st.st_mtime < cutoff for st in map(os.lstat, (path, *companions)))

    removed: list[str] = []
    try:
        names = sorted(os.listdir(idx_dir))
    except OSError:
        return removed
    for fn in names:
        full = os.path.join(idx_dir, fn)
        try:
            if full in current or not is_stale(full) or not _is_own_index(full):
                continue
            with _index_lock(full):
                if is_stale(full) and _remove_unused_index(full):
                    removed.append(full)
        except (OSError, ValueError, sqlite3.Error):
            pass
    return removed
