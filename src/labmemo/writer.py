"""Atomic Markdown writers, 2-mode `inbox/` & `--direct` promotion, bookshelf filing, and `check --tidy`."""

from __future__ import annotations

import contextlib
from datetime import datetime
import hashlib
import itertools
import json
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
from typing import Any, Iterator

from .config import (
    LABELS,
    ConfigError,
    ProjectSpec,
    Space,
    Workspace,
    atomic_write,
    expand,
    is_within,
    locked_dir,
    makedirs_for,
    new_entry_mode,
)
from .db import MemoDB, prune_stale_dbs
from .parse import (
    DECISION_LINE_RE,
    DETAILS_INLINE_RE,
    H1_RE,
    H2_RE,
    IND_ATTR_RE,
    LOG_H2_RE,
    REJECT_HEAD_RE,
    RESTS_INLINE_RE,
    STATE_HEAD_RE,
    STATUS_FIELD_RE,
    TODO_HEAD_RE,
    _parse_front_matter,
    _rel_inside,
    _resolve_ref_target,
    entry_status,
    extract_text_edges,
)
from .shelf import (
    EXTRACTABLE_EXTS,
    OFFICE_EXTS,
    SHELF_META_NAMES,
    SHELF_TYPES,
    UNINDEXED_DIR_NAMES,
    extract_document_text,
    extract_shelf_directory,
    infer_shelf_type,
    normalize_shelf_type,
    office_package_text,
)
from .text import detect_secret, normalize, short_hash


class WriteError(ValueError):
    """Raised when a record write or promotion fails validation."""


def today_iso() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def _one_line(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def _read_text(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _is_crlf(raw: str) -> bool:
    return "\r\n" in raw and raw.count("\n") == raw.count("\r\n")


def _read_for_update(path: str) -> str:
    """Return the text of a file about to be rewritten, or "" if it is missing; a file that is not UTF-8 is refused.

    The line ends of a CRLF file are returned as newlines, and :func:`_write_record` restores them.
    """
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            raw = fh.read()
    except UnicodeDecodeError as exc:
        raise WriteError(f"{path} is not valid UTF-8 and was left unchanged: convert it to UTF-8 first") from exc
    if _is_crlf(raw):
        return raw.replace("\r\n", "\n")
    return raw if "\n" in raw else raw.replace("\r", "\n")


def _write_record(path: str, text: str, *, shared: bool) -> None:
    """Write a record file; an existing CRLF file keeps its line ends."""
    if os.path.isfile(path):
        with open(path, encoding="utf-8", newline="") as fh:
            if _is_crlf(fh.read()):
                text = re.sub(r"\r?\n", "\r\n", text)
    atomic_write(path, text, shared=shared)


def _split_lines(text: str) -> list[str]:
    """Lines of a record file. Only a newline ends a line: U+2028, form feeds and the like stay inside it."""
    lines = text.split("\n")
    return lines if lines[-1] else lines[:-1]


_THREAD_LOCKS: dict[tuple[str, str], threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


@contextlib.contextmanager
def _record_lock(directory: str, *, shared: bool, lock_name: str = ".record.lock") -> Iterator[None]:
    """Serialize writers of ``directory``: threads by a per-path lock, processes by :func:`locked_dir`."""
    with _THREAD_LOCKS_GUARD:
        thread_lock = _THREAD_LOCKS.setdefault((os.path.realpath(directory), lock_name), threading.RLock())
    with thread_lock, locked_dir(directory, lock_name, shared=shared):
        yield


@contextlib.contextmanager
def _after_commit(result: dict[str, Any], step: str) -> Iterator[None]:
    """Run a step that follows a committed write: the record is on disk, so a failure is added to ``write_warnings``."""
    try:
        yield
    except (OSError, ValueError, sqlite3.Error) as exc:
        result.setdefault("write_warnings", []).append(f"The record is saved, but {step} failed: {exc}")


def _require_own(ws: Workspace, sp: Space, *paths: str, home: str = "") -> None:
    """Refuse record paths that lead out of vault ``sp``, before any of them is read or written.

    A personal path must not resolve inside a mounted vault, unless that vault is open and also holds ``home``, the
    root of the project. In a shared vault a linked file must sit in the link's own directory, as `atomic_write` asks.
    """
    for path in paths:
        own = ws.may_index(sp, path)
        if own and not sp.shared:
            own = not any(
                is_within(path, v.root) and not (home and is_within(home, v.root)) for v in ws.shared_spaces.values()
            )
        if not own:
            raise WriteError(f"{path} leads out of vault '{sp.name}'; nothing was changed")
        if sp.shared and os.path.islink(path) and not os.path.isdir(path):
            if os.path.dirname(os.path.realpath(path)) != os.path.realpath(os.path.dirname(path)):
                raise WriteError(f"{path} is a link to another directory of vault '{sp.name}'; nothing was changed")


@contextlib.contextmanager
def _project_lock(ws: Workspace, sp: Space, proj: ProjectSpec, *paths: str) -> Iterator[None]:
    """Hold the record lock of ``proj``, entered only if its root and ``paths`` belong to its own vault."""
    _require_own(ws, sp, proj.root, home=proj.root)
    with _record_lock(proj.root, shared=sp.shared):
        _require_own(ws, sp, *paths, home=proj.root)
        yield


def _rel_below_link(path: str, root: str) -> str | None:
    """``path`` relative to ``root`` through a link in ``root`` or in one of its direct subdirectories, else None."""
    real = os.path.realpath(path)
    best: tuple[int, str] | None = None
    dirs = [root]
    for depth in range(2):
        below: list[str] = []
        for top in dirs:
            with contextlib.suppress(OSError), os.scandir(top) as entries:
                for ent in entries:
                    if ent.is_symlink():
                        place = os.path.realpath(ent.path)
                        if is_within(real, place) and (best is None or len(place) > best[0]):
                            best = len(place), os.path.join(ent.path, os.path.relpath(real, place))
                    elif depth == 0 and not ent.name.startswith(".") and ent.is_dir():
                        below.append(ent.path)
        dirs = below
    return os.path.relpath(best[1], root).replace(os.sep, "/") if best else None


def _is_status_word(title: str) -> bool:
    """Whether ``title`` in brackets is a status mark of the decision parser, in either language, dated or not."""
    for left, right in ("[]", "【】", "〔〕"):
        mark = STATUS_FIELD_RE.fullmatch(f"{left}{title}{right}")
        # 〔保留中の化合物〕 is a mark as well, but as a title it is no status word
        if mark and (left != "〔" or title in mark.groups()):
            return True
    return False


def _ensure_log_dir(proj_root: str, *, shared: bool) -> str:
    """Return the project's ``log/`` directory, created if missing; refuse one that cannot take a new file."""
    log_dir = os.path.join(proj_root, "log")
    makedirs_for(log_dir, shared=shared)
    if not os.path.isdir(log_dir) or not os.access(log_dir, os.W_OK | os.X_OK):
        raise WriteError(f"{log_dir} is not a writable directory; nothing was changed")
    return log_dir


def _archive_entry(arch_text: str, original: list[str], archived: list[str]) -> str:
    """Return the archive text with ``archived`` in it once.

    ``original`` is the entry as it stands in ``DECISIONS.md``. A copy of it that an interrupted move left in the
    archive is replaced.
    """
    lines = _split_lines(arch_text)
    plain = [ln.rstrip() for ln in lines]
    head, attrs = original[0].rstrip(), [ln.rstrip() for ln in original[1:]]
    for i, ln in enumerate(plain):
        end = i + 1 + len(attrs)
        if (ln == head or ln.startswith(f"{head} [retracted ")) and plain[i + 1 : end] == attrs:
            if plain[end : end + 1] == ["  - status: retracted"]:
                end += 1
            lines[i:end] = archived
            return "\n".join(lines).rstrip() + "\n"
    return arch_text.rstrip() + "\n\n" + "\n".join(archived) + "\n"


def _title_prefix(title: str) -> str:
    """Return the bracketed title that opens a decision line; the bracket is one the title does not contain."""
    if not title:
        return ""
    if "]" not in title:
        return f"[{title}] "
    if "】" not in title:
        return f"【{title}】 "
    return f"[{title.replace('[', '［').replace(']', '］')}] "


def _next_sequential_d(*texts: str) -> int:
    best = 0
    for txt in texts:
        for line in _split_lines(txt):
            m = re.match(r"^(?:-\s+)?D(\d+)\b", line.strip())
            if m:
                best = max(best, int(m.group(1)))
    return best + 1


def _extract_entry_span(lines: list[str], target_did: str) -> tuple[int, int, str] | None:
    """Return ``(start, end, ID as written there)`` of a decision entry; the ID matches without regard to case."""
    pat = re.compile(rf"^(?:-\s+)?((?=D)(?i:{re.escape(target_did)}))\s+\d{{4}}-\d{{2}}-\d{{2}}\b")
    for idx, ln in enumerate(lines):
        if m := pat.match(ln.strip()):
            end = idx + 1
            while end < len(lines):
                nxt = lines[end]
                if not nxt.strip():
                    break
                if IND_ATTR_RE.match(nxt) or (nxt.startswith(("  ", "\t")) and not DECISION_LINE_RE.match(nxt.strip())):
                    end += 1
                else:
                    break
            return idx, end, m.group(1)
    return None


def scaffold_project_files(proj: ProjectSpec, *, language: str = "en", shared: bool = False) -> list[str]:
    """Create missing ``AGENTS.md``, ``DECISIONS.md``, and ``LOG.md`` for ``proj``."""
    L = LABELS["ja" if language == "ja" else "en"]
    makedirs_for(proj.root, shared=shared)
    created: list[str] = []
    templates = {
        proj.status_path: (
            f"# {proj.name}\n\n"
            f"## {L['purpose']}\n- Describe the project objective.\n\n"
            f"## {L['state']}\n- {today_iso()}: Initialized project records.\n\n"
            f"## {L['todo']}\n1. Define initial milestones.\n\n"
            f"## {L['constraints']}\n"
        ),
        os.path.join(proj.root, "DECISIONS.md"): (
            f"# {proj.name} — {L['decisions_title']}\n\n## {L['default_topic']}\n\n## {L['rejected']}\n"
        ),
        os.path.join(proj.root, "LOG.md"): f"# {proj.name} — {L['log_title']}\n",
    }
    if all(os.path.lexists(fpath) for fpath in templates):
        return created
    with _record_lock(proj.root, shared=shared):
        for fpath, content in templates.items():
            if not os.path.lexists(fpath):
                atomic_write(fpath, content, shared=shared)
                created.append(fpath)
    return created


class Writer:
    """Atomic writer for ``DECISIONS.md``, ``LOG.md``, ``AGENTS.md``, ``knowledge/*.md``, ``bookshelf/``, and ``promote``."""

    def __init__(self, ws: Workspace, db: MemoDB | None = None, *, today: str | None = None) -> None:
        self.ws = ws
        self.db = db or MemoDB(ws)
        self._today = today

    def today(self) -> str:
        return self._today or today_iso()

    def _target_for_project(self, project: str, *, space: str | None = None) -> tuple[Space, ProjectSpec]:
        proj = self.ws.resolve_project(project, space=None if space == "all" else space, for_write=True)
        sp = self.ws.spaces[proj.space]
        return sp, proj

    def _own_decision_id(self, proj: ProjectSpec, did: str) -> str:
        """Return ``did`` without its qualifier; an ID qualified with another project or vault is refused."""
        prefix, _, local = _one_line(did).rpartition(":")
        if prefix and prefix.lower() not in (proj.name.lower(), f"{proj.space}/{proj.name}".lower()):
            raise WriteError(f"{did.strip()} does not belong to {proj.qualified}: record the change in its own project")
        return local

    def _labels(self, sp: Space) -> dict[str, str]:
        return LABELS["ja" if sp.language == "ja" else "en"]

    # --- DECISIONS.md mutations ---------------------------------------------------------------------
    def decide(
        self,
        project: str,
        summary: str,
        quote: str = "",
        *,
        by_agent: bool = False,
        title: str = "",
        topic: str = "",
        replaces: list[str] | None = None,
        corrects: list[str] | None = None,
        depends: list[str] | None = None,
        evidence: str = "",
        reopen_when: str = "",
        keywords: list[str] | None = None,
        git_id: bool | None = None,
        sequential_id: bool = False,
        promoted_from: str = "",
        author_override: str = "",
        space: str | None = None,
    ) -> dict[str, Any]:
        sp, proj = self._target_for_project(project, space=space)
        L = self._labels(sp)
        summary_1 = _one_line(summary)
        quote_1 = _one_line(quote)
        title_1 = _one_line(title)
        topic_1 = _one_line(topic)
        evidence_1 = _one_line(evidence)
        reopen_1 = _one_line(reopen_when)
        if not summary_1:
            raise WriteError("Decision summary cannot be empty")
        if not quote_1 and not by_agent:
            raise WriteError("Provide the user's words as quote or pass --by-agent for an agent choice")

        rep_ids = [self._own_decision_id(proj, x) for x in (replaces or ()) if x.strip()]
        cor_ids = [self._own_decision_id(proj, x) for x in (corrects or ()) if x.strip()]
        # A reference inside the same vault omits the vault name, which each member chooses at `join`
        dep_ids = [_one_line(x).removeprefix(f"{sp.name}/") for x in (depends or ()) if x.strip()]
        kw_list = [_one_line(k) for k in (keywords or ()) if k.strip()]
        recorder = _one_line(author_override) or self.ws.user
        origin = _one_line(promoted_from)

        # Shared vaults default to distributed Git IDs (`D-YYYYMMDD-user-hash`), checked against this project under the lock
        use_git_id = False if sequential_id else (bool(git_id) if git_id is not None else sp.shared)

        check_blob = "\n".join(
            [summary_1, quote_1, title_1, topic_1, evidence_1, reopen_1, recorder, *kw_list, *rep_ids, *cor_ids, *dep_ids]
        )
        self.ws.check_shared_write(sp, check_blob)
        # The provenance line names a personal ID by design, so only the credential check applies to it
        if sec := detect_secret(origin):
            raise WriteError(f"Refusing write containing {sec}")

        if _is_status_word(title_1):
            raise WriteError(
                f"{title_1!r} is a status word: with this title the decision would not be listed as active. Pass another "
                f"title; to hold a decision, start its summary with `[Pending]` or `〔保留〕`"
            )
        attr_tail = " ".join(x for x in ("(agent)" if by_agent else "", f'"{quote_1}"' if quote_1 else "") if x)
        untitled = f"{summary_1} · {attr_tail}"
        entry_text = f"{_title_prefix(title_1)}{untitled}"
        if rep_ids or cor_ids:
            status = next((st for st in map(entry_status, (untitled, entry_text)) if st != "active"), "")
            if status:
                raise WriteError(
                    f"The new entry reads as {status}, so it cannot take the place of {', '.join([*rep_ids, *cor_ids])}: "
                    f"record it without `--replaces` / `--corrects`, and replace the old decision when the new one is decided"
                )
        if kw_list:
            self._keyword_table(sp)

        dec_path = os.path.join(proj.root, "DECISIONS.md")
        arch_path = os.path.join(proj.root, "log", "decisions_replaced.md")
        dt = self.today()

        with _project_lock(self.ws, sp, proj, dec_path, os.path.dirname(arch_path), arch_path):
            cur_text = _read_for_update(dec_path)
            arch_text = _read_for_update(arch_path)
            if not cur_text:
                cur_text = f"# {proj.name} — {L['decisions_title']}\n\n## {L['default_topic']}\n"

            if use_git_id:
                safe_u = re.sub(r"[^A-Za-z0-9_-]", "", recorder)[:12] or "user"
                for attempt in itertools.count():
                    seed = short_hash(f"{dt}:{recorder}:{summary_1}:{time.time_ns()}:{attempt}", 4)
                    local_did = f"D-{dt.replace('-', '')}-{safe_u}-{seed}"
                    if local_did.lower() not in f"{cur_text}\n{arch_text}".lower():
                        break
            else:
                num = _next_sequential_d(cur_text, arch_text)
                local_did = f"D{num}"

            lines = _split_lines(cur_text)
            moved_blocks: list[str] = []
            arch_out = arch_text if arch_text.strip() else f"# {proj.name} — Replaced\n"
            for ids in (rep_ids, cor_ids):
                for k, old_id in enumerate(ids):
                    span = _extract_entry_span(lines, old_id)
                    if span is None:
                        raise WriteError(f"{old_id} was not found as an active decision in {dec_path}")
                    s_i, e_i, ids[k] = span
                    arch_out = _archive_entry(arch_out, lines[s_i:e_i], lines[s_i:e_i])
                    moved_blocks.append("\n".join(lines[s_i:e_i]))
                    del lines[s_i:e_i]

            entry_lines = [f"{local_did} {dt} · {entry_text}"]
            if rep_ids:
                entry_lines.append(f"  - replaces: {', '.join(rep_ids)}")
            if cor_ids:
                entry_lines.append(f"  - corrects: {', '.join(cor_ids)}")
            if dep_ids:
                entry_lines.append(f"  - depends: {', '.join(dep_ids)}")
            if evidence_1:
                entry_lines.append(f"  - evidence: {evidence_1}")
            if reopen_1:
                entry_lines.append(f"  - reopen_when: {reopen_1}")
            if origin:
                entry_lines.append(f"  - promoted_from: {origin}")
            if recorder:
                entry_lines.append(f"  - by: {recorder}")

            lines = _insert_under_topic(lines, entry_lines, topic=topic_1, default_topic=L["default_topic"])
            # The archive is written first: a failure in between leaves the old decision active, never lost
            if moved_blocks:
                _ensure_log_dir(proj.root, shared=sp.shared)
                _write_record(arch_path, arch_out, shared=sp.shared)
            _write_record(dec_path, "\n".join(lines).rstrip() + "\n", shared=sp.shared)

        full_id = f"{proj.qualified}:{local_did}"
        impacted: list[dict[str, Any]] = []
        res: dict[str, Any] = {
            "id": full_id,
            "path": dec_path,
            "entry": "\n".join(entry_lines),
            "archived": moved_blocks,
            "impacted": impacted,
            "related": [],
        }
        with _after_commit(res, "saving its keywords"):
            self._append_keywords(sp, full_id, kw_list)
        with _after_commit(res, "the index refresh"):
            self.db.refresh(space=sp.name)
            self.db.refresh()
            for target in (_resolve_ref_target(x, sp.name, proj.name) for x in dep_ids):
                found = self.db.get_record(target, space=sp.name) or self.db.get_record(target)
                if found is None or found["id"].lower() != target.lower():
                    res.setdefault("write_warnings", []).append(
                        f"The decision is saved, but its premise {target} was not found: check the ID in `depends:`"
                    )
            for old_id in [*rep_ids, *cor_ids]:
                for dep in self.db.refs_of(f"{proj.qualified}:{old_id}")["active_impact"]:
                    if dep["id"] != full_id and all(x["id"] != dep["id"] for x in impacted):
                        impacted.append(dep)
            res["related"] = [
                r for r in self.db.search(f"{title_1} {summary_1}", kind="decision", limit=5) if r["id"] != full_id
            ][:4]
        return res

    def reject(
        self,
        project: str,
        proposal: str,
        reason: str,
        *,
        reopen_when: str = "",
        space: str | None = None,
    ) -> dict[str, Any]:
        sp, proj = self._target_for_project(project, space=space)
        L = self._labels(sp)
        prop_1, reas_1, reop_1 = _one_line(proposal), _one_line(reason), _one_line(reopen_when)
        if not prop_1 or not reas_1:
            raise WriteError("Both proposal and reason are required for `record reject`")
        self.ws.check_shared_write(sp, f"{prop_1}\n{reas_1}\n{reop_1}\n{self.ws.user}")

        dec_path = os.path.join(proj.root, "DECISIONS.md")
        dt = self.today()
        block = [f"× {dt} · {prop_1} · {reas_1}"]
        if reop_1:
            block.append(f"  - reopen_when: {reop_1}")
        if self.ws.user:
            block.append(f"  - by: {self.ws.user}")

        with _project_lock(self.ws, sp, proj, dec_path):
            cur_text = _read_for_update(dec_path) or f"# {proj.name} — {L['decisions_title']}\n"
            lines = _insert_under_rejected(_split_lines(cur_text), block, rejected_heading=L["rejected"])
            _write_record(dec_path, "\n".join(lines).rstrip() + "\n", shared=sp.shared)

        res = {"project": proj.qualified, "path": dec_path, "entry": "\n".join(block)}
        with _after_commit(res, "the index refresh"):
            self.db.refresh(space=sp.name)
        return res

    def retract(self, project: str, did: str, reason: str, *, space: str | None = None) -> dict[str, Any]:
        sp, proj = self._target_for_project(project, space=space)
        short_did = self._own_decision_id(proj, did)
        reas_1 = _one_line(reason)
        if not short_did or not reas_1:
            raise WriteError("Both decision ID and reason are required for `record retract`")
        self.ws.check_shared_write(sp, reas_1)

        dec_path = os.path.join(proj.root, "DECISIONS.md")
        arch_path = os.path.join(proj.root, "log", "decisions_replaced.md")
        dt = self.today()

        with _project_lock(self.ws, sp, proj, dec_path, os.path.dirname(arch_path), arch_path):
            lines = _split_lines(_read_for_update(dec_path))
            arch_text = _read_for_update(arch_path) or f"# {proj.name} — Replaced\n"
            span = _extract_entry_span(lines, short_did)
            if span is None:
                raise WriteError(f"{short_did} was not found in {dec_path}")
            s_i, e_i, short_did = span
            original = lines[s_i:e_i]
            entry = [f"{original[0].rstrip()} [retracted {dt}: {reas_1}]", *original[1:], "  - status: retracted"]
            del lines[s_i:e_i]
            _ensure_log_dir(proj.root, shared=sp.shared)
            _write_record(arch_path, _archive_entry(arch_text, original, entry), shared=sp.shared)
            _write_record(dec_path, "\n".join(lines).rstrip() + "\n", shared=sp.shared)

        full_id = f"{proj.qualified}:{short_did}"
        res: dict[str, Any] = {"id": full_id, "path": arch_path, "retracted": "\n".join(entry), "impacted": []}
        with _after_commit(res, "the index refresh"):
            self.db.refresh(space=sp.name)
            self.db.refresh()
            res["impacted"] = self.db.refs_of(full_id)["active_impact"]
        return res

    # --- LOG.md, AGENTS.md, Notes & Bookshelf -------------------------------------------------------
    def log(
        self,
        project: str,
        title: str,
        body_lines: list[str],
        *,
        space: str | None = None,
    ) -> dict[str, Any]:
        sp, proj = self._target_for_project(project, space=space)
        L = self._labels(sp)
        t1 = _one_line(title)
        cleaned = [_one_line(x) for x in body_lines if _one_line(x)]
        if not t1 or not cleaned:
            raise WriteError("Log title and at least one line are required")
        self.ws.check_shared_write(sp, "\n".join([t1, *cleaned]))

        log_path = os.path.join(proj.root, "LOG.md")
        dt = self.today()
        section_lines = [f"## {dt} {t1}", *[f"- {x}" for x in cleaned]]

        with _project_lock(self.ws, sp, proj, log_path):
            cur = _read_for_update(log_path)
            updated = _prepend_log_entry(cur, section_lines, default_header=f"# {proj.name} — {L['log_title']}")
            _write_record(log_path, updated, shared=sp.shared)

        res = {"project": proj.qualified, "path": log_path, "entry": "\n".join(section_lines)}
        with _after_commit(res, "the index refresh"):
            self.db.refresh(space=sp.name)
        return res

    def incident(
        self,
        project: str,
        title: str,
        body_lines: list[str],
        *,
        rule: str = "",
        on: list[str] | None = None,
        minor: bool = False,
        space: str | None = None,
    ) -> dict[str, Any]:
        sp, proj = self._target_for_project(project, space=space)
        L = self._labels(sp)
        t1 = _one_line(title)
        if not t1:
            raise WriteError("Incident title is required")
        if minor:
            if rule.strip() or any(x.strip().lower() not in ("", "none", "なし") for x in on or ()):
                raise WriteError(
                    "`--minor` records one line without a prevention rule: drop `--minor` to keep `--rule` and `--on`"
                )
            prefix = "incident（軽微）：" if sp.language == "ja" else "incident (minor): "
            head = t1 if t1.lower().startswith("incident") else f"{prefix}{t1}"
            return self.log(project, head, body_lines or [t1], space=space)

        rule_1 = _one_line(rule)
        raw_targets = [x.strip() for x in (on or ()) if x.strip()]
        if not rule_1 or not raw_targets:
            raise WriteError("Non-minor incidents require `--rule` and `--on <path|none>`")

        rel_targets: list[str] = []
        for rt in raw_targets:
            if rt.lower() in ("none", "なし"):
                rel_targets.append("none")
            else:
                path = expand(rt, proj.root)
                inside = _rel_inside(path, proj.root)
                if inside is None:
                    inside = _rel_below_link(path, proj.root)
                if inside is not None:
                    stored = inside or "."
                elif sp.shared and is_within(path, sp.root):
                    # `On:` targets are read relative to the project root
                    stored = os.path.relpath(os.path.realpath(path), os.path.realpath(proj.root)).replace(os.sep, "/")
                else:
                    stored = rt
                # The slash marks a directory that may not exist yet
                rel_targets.append(f"{stored}/" if rt.endswith("/") and stored != "." and stored[-1] != "/" else stored)

        lines_out = [_one_line(x) for x in body_lines if _one_line(x)]
        lines_out.append(f"{L['rule']}: {rule_1}")
        lines_out.append(f"{L['on']}: {', '.join(dict.fromkeys(rel_targets))}")
        head = t1 if t1.lower().startswith("incident") else f"{L['incident_prefix']}{t1}"
        return self.log(project, head, lines_out, space=space)

    def done(self, project: str, item_number: int, *, space: str | None = None) -> dict[str, Any]:
        sp, proj = self._target_for_project(project, space=space)
        L = self._labels(sp)
        track_path = proj.status_path
        log_path = os.path.join(proj.root, "LOG.md")
        dt = self.today()

        with _project_lock(self.ws, sp, proj, track_path, log_path):
            raw = _read_for_update(track_path)
            if not raw:
                raise WriteError(f"Project status file does not exist: {track_path}")
            lines = _split_lines(raw)
            sections = _all_h2_bounds(lines, TODO_HEAD_RE)
            if not sections:
                raise WriteError(f"Open-work section not found in {track_path}")

            pat = re.compile(rf"^{item_number}\.\s+(.+)$")
            hits = [
                (k, end)
                for start, end in sections
                for k in range(start + 1, end)
                if not lines[k].startswith(("  ", "\t")) and pat.match(lines[k].strip())
            ]
            if not hits:
                raise WriteError(f"Item #{item_number} not found in {track_path}")
            if len(hits) > 1:
                where = "; ".join(f"line {k + 1}: {lines[k].strip()}" for k, _ in hits)
                raise WriteError(f"Item #{item_number} is ambiguous in {track_path} ({where}): renumber one and retry")
            hit_idx, sec_end = hits[0]

            end_idx = hit_idx + 1
            while end_idx < sec_end and lines[end_idx].startswith(("  ", "\t")):
                end_idx += 1
            moved = [ln.strip() for ln in lines[hit_idx:end_idx] if ln.strip()]
            del lines[hit_idx:end_idx]

            log_cur = _read_for_update(log_path)
            log_sec = [f"## {dt} {L['done_prefix']}#{item_number}", *[f"- {m}" for m in moved]]
            if not _contains_lines(log_cur, log_sec):
                _write_record(
                    log_path,
                    _prepend_log_entry(log_cur, log_sec, default_header=f"# {proj.name} — {L['log_title']}"),
                    shared=sp.shared,
                )
            _write_record(track_path, "\n".join(lines).rstrip() + "\n", shared=sp.shared)

        res = {"project": proj.qualified, "track": track_path, "log": log_path, "moved": moved}
        with _after_commit(res, "the index refresh"):
            self.db.refresh(space=sp.name)
        return res

    def note(
        self,
        kind: str,
        title: str,
        body: str,
        *,
        project: str = "",
        on: str = "",
        space: str | None = None,
    ) -> dict[str, Any]:
        if kind not in ("knowhow", "rule", "note"):
            raise WriteError("Note kind must be one of: knowhow, rule, note")
        sp_name = space or self.ws.active_space
        if sp_name not in self.ws.spaces:
            raise WriteError(f"Unknown space: {sp_name!r}")
        sp = self.ws.visible_spaces(sp_name)[0]

        t1 = _one_line(title)
        b_clean = (body or "").strip()
        if not t1:
            raise WriteError("Note title cannot be empty")

        tag, proj = _one_line(project), self._note_project(sp, project)
        if proj is not None and proj.space == sp.name:
            tag = proj.name
        target = _one_line(on)
        if target.lower() in ("none", "なし"):
            target = ""
        if target:
            if tag and proj is None:
                raise WriteError(f"Unknown project {tag!r}: `--on` is resolved against a registered project")
            target = self._note_target(sp, target, proj.root if proj is not None else os.getcwd())
        self.ws.check_shared_write(sp, "\n".join([t1, b_clean, tag, target, self.ws.user]))

        kdir = sp.default_knowledge_dir
        _require_own(self.ws, sp, kdir)
        makedirs_for(kdir, shared=sp.shared)
        dt = self.today()
        with _record_lock(kdir, shared=sp.shared):
            # A file that already holds something else keeps its name; the new note takes the next free one
            for attempt in itertools.count():
                digest = short_hash("\0".join([dt, t1, b_clean, tag, target, self.ws.user, str(attempt)]), 6)
                stem = f"{kind}-{dt.replace('-', '')}-{digest}"
                fpath = os.path.join(kdir, f"{stem}.md")
                _require_own(self.ws, sp, fpath)
                local_id = f"doc:{stem}"
                fm = [
                    "---",
                    f"id: {local_id}",
                    f"kind: {kind}",
                    "status: active",
                    f"date: {dt}",
                    f"by: {self.ws.user}",
                ]
                if tag:
                    fm.append(f"project: {tag}")
                if target:
                    fm.append(f"on: {target}")
                fm.extend(["---", "", f"# {t1}", ""])
                if b_clean:
                    fm.append(b_clean)
                content = "\n".join(fm).rstrip() + "\n"
                if not os.path.exists(fpath) or _read_text(fpath) == content:
                    break
            atomic_write(fpath, content, shared=sp.shared)

        res = {"id": f"{sp.name}/{local_id}" if sp.shared else local_id, "path": fpath, "title": t1}
        with _after_commit(res, "the index refresh"):
            self.db.refresh(space=sp.name)
        return res

    def _note_project(self, sp: Space, project: str) -> ProjectSpec | None:
        """Return the project a note belongs to, looked up in the note's vault first, or None if it is not registered."""
        for scope in (sp.name, None) if project.strip() else ():
            with contextlib.suppress(ConfigError):
                return self.ws.resolve_project(project, space=scope)
        return None

    def _note_target(self, sp: Space, target: str, base: str) -> str:
        """Return the ``on:`` value for ``target``: relative to the vault root inside the vault, absolute elsewhere.

        A relative target starts at ``base``, or at the vault root if it exists only there.
        """
        if not os.path.exists(expand(target, base)) and os.path.exists(expand(target, sp.root)):
            base = sp.root
        path = expand(target, base)
        inside = _rel_inside(path, sp.root)
        if inside is not None:
            path = inside or "."
        return f"{path}/" if target.endswith("/") and not path.endswith("/") else path

    def record_shelf(
        self,
        source_file: str,
        *,
        doc_type: str = "paper",
        title: str = "",
        slug: str = "",
        summary: str = "",
        external_only: bool = False,
        space: str | None = None,
    ) -> dict[str, Any]:
        """Register a document on the bookshelf (6 standard categories + any user-defined custom category slug).

        Standard categories: ``paper``, ``thesis`` (PhD/master/bachelor), ``slides``, ``poster``,
        ``document`` (reports, seminar handouts, short memos), and ``form`` (administrative docs, applications, fellowship/grant proposals, SOPs).
        Custom categories (e.g. ``--type grant``, ``--type protocol``) are accepted automatically.
        """
        norm_type = normalize_shelf_type(doc_type)
        sp_name = space or self.ws.active_space
        if sp_name not in self.ws.spaces:
            raise WriteError(f"Unknown space: {sp_name!r}")
        sp = self.ws.spaces[sp_name]
        if norm_type not in sp.shelf_types:
            sp.shelf_types.append(norm_type)
        doc_type = norm_type

        src_abs = expand(source_file)
        if not os.path.isfile(src_abs):
            raise WriteError(f"Document file not found: {src_abs}")
        self._refuse_isolated_source(src_abs, sp)
        if os.path.splitext(src_abs)[1].lower() in TEXT_DOCUMENT_EXTS:
            _read_for_update(src_abs)

        src_stem = os.path.splitext(os.path.basename(src_abs))[0]
        clean_slug = _shelf_slug(slug.strip() or src_stem)

        shelf_root = sp.default_bookshelf_dir
        if shelf_root not in sp.bookshelves:
            sp.bookshelves.append(shelf_root)
        item_dir = os.path.join(shelf_root, doc_type, clean_slug)
        self._require_destination(sp, item_dir)

        ext_ptr = ""
        if external_only:
            ext_ptr = os.path.relpath(src_abs, item_dir).replace(os.sep, "/") if is_within(src_abs, sp.root) else src_abs
        digest = _sha256(src_abs)
        problems: list[str] = []
        extracted_txt = extract_document_text(src_abs, problems)
        if sp.shared:
            self._check_document_text(sp, extracted_txt, _whole_text(src_abs))

        with _record_lock(os.path.dirname(item_dir), shared=sp.shared):
            old_meta_name, old_text, stored_name, same_bytes = _same_source_item(item_dir, src_abs, digest)
            in_item = bool(stored_name) and os.path.samefile(src_abs, os.path.join(item_dir, stored_name))
            if external_only and stored_name and not in_item:
                raise WriteError(
                    f"{item_dir} keeps a copy of the original: remove {stored_name} there first to file it with `--external-only`"
                )
            copied_name = "" if external_only else stored_name or _stored_name(src_abs)
            copied_dst = os.path.join(item_dir, copied_name) if copied_name else ""
            page_stem = os.path.splitext(copied_name or os.path.basename(src_abs))[0]
            pages_file = os.path.join(item_dir, ".pages", f"{page_stem}.txt")

            old_page = _read_text(pages_file) if os.path.isfile(pages_file) else None
            new_page = extracted_txt.rstrip() + "\n" if extracted_txt else None
            if problems and old_page is not None:
                # The earlier page text stays only while it belongs to this revision of the original
                fresh = os.path.getmtime(pages_file) >= os.path.getmtime(src_abs)
                if (fresh if external_only or in_item else same_bytes):
                    new_page = old_page

            fields = {"type": doc_type, "date": self.today(), "by": self.ws.user, "source_path": ext_ptr}
            if not external_only and not in_item and copied_name == _stored_name(src_abs):
                fields["filed_from"] = f"{_source_id(src_abs)}-{digest[:12]}"
            old_fields = _shelf_fields(old_text)
            owner = old_fields.get("by") or old_fields.get("author") or ""
            meta_text = old_text
            notes: list[str] = []
            if old_text and sp.shared and owner != self.ws.user:
                # Text of another recorder is only added to
                owner = owner or "a member whose name is not recorded"
                if old_fields.get("source_path") and not external_only and not in_item:
                    raise WriteError(f"{item_dir} was filed by {owner} without a copy: pass `--external-only`")
                if fields.get("filed_from", "").partition("-")[0] == old_fields.get("filed_from", "").partition("-")[0] != "":
                    meta_text = _shelf_meta_text(old_text, {"filed_from": fields["filed_from"]}, "", "")
                old_title = _shelf_title(old_text) or clean_slug
                if _one_line(title) not in ("", old_title):
                    notes.append(f"Kept the title {old_title!r} of {owner}: --title {_one_line(title)!r} was not applied")
                with_summary = _with_added_summary(meta_text, summary, self.ws.user, self.today())
                if with_summary != meta_text:
                    notes.append(f"Added your summary below the text of {owner}, which is kept")
                elif summary.strip():
                    notes.append("Your summary is already there")
                meta_text = with_summary
            elif (
                not old_text
                or title.strip()
                or summary.strip()
                or new_page != old_page
                or not (external_only or same_bytes)
                or any(old_fields.get(k, "") != v for k, v in fields.items() if k not in ("date", "by"))
            ):
                doc_title = _one_line(title) or ("" if old_text else src_stem)
                meta_text = _shelf_meta_text(old_text, fields, doc_title, summary)
            self.ws.check_shared_write(sp, f"{clean_slug}\n{copied_name}\n{page_stem}\n{meta_text}")

            meta_name = old_meta_name or "SUMMARY.md"
            texts: dict[str, str | None] = {}
            if new_page != old_page:
                texts[f".pages/{page_stem}.txt"] = new_page
            if meta_text != old_text:
                texts[meta_name] = meta_text
            copies = {copied_name: (src_abs, digest)} if copied_name and not same_bytes else {}
            action = "Filed" if not old_text else "Updated" if texts or copies else "Unchanged"
            _write_shelf_item(item_dir, copies, texts, shared=sp.shared, within=sp.root if sp.shared else "")

        rel_slug = f"{doc_type}/{clean_slug}"
        res: dict[str, Any] = {
            "id": f"{sp.name}/{doc_type}:{rel_slug}" if sp.shared else f"{doc_type}:{rel_slug}",
            "type": doc_type,
            "summary_path": os.path.join(item_dir, meta_name),
            "copied_file": copied_dst,
            "extracted_text": pages_file if new_page is not None else "",
            "external_only": external_only,
            "action": action,
            "notes": notes,
            "warnings": problems,
        }
        with _after_commit(res, "the index refresh"):
            self.db.refresh(space=sp.name)
        return res

    def _refuse_isolated_source(self, path: str, dest_sp: Space) -> None:
        if root := self.ws.unjoined_isolated_root(path):
            raise ConfigError(
                f"Clearance boundary: {path} belongs to the isolated vault {root}, which is not joined here, "
                f"and cannot be copied into '{dest_sp.name}'"
            )
        iso = self.ws.isolated_space_containing(path)
        if iso is not None and iso.name != dest_sp.name:
            raise ConfigError(
                f"Clearance boundary: {path} belongs to isolated vault '{iso.name}' and cannot be copied into '{dest_sp.name}'"
            )

    def _require_destination(self, dest_sp: Space, path: str) -> None:
        """Refuse a destination that does not resolve inside ``dest_sp`` (or resolves inside an isolated vault)."""
        if not self.ws.may_index(dest_sp, path):
            raise ConfigError(f"Refusing to write {path}: it does not resolve inside vault '{dest_sp.name}'")

    def _check_document_text(self, dest_sp: Space, *texts: str) -> None:
        """Apply the shared-write check to document text. ``~/`` in a document means the reader's own home."""
        self.ws.check_shared_write(dest_sp, "\n".join(texts).replace("~/", ""))

    # --- 2-Mode Promotion: Proposal (`inbox/`) + Admin `--accept` + `--direct` ----------------------
    def _promotion_vault(self, to_space: str) -> Space:
        """Return the mounted, non-isolated shared vault this session may propose to, list, or accept for."""
        if to_space not in self.ws.shared_spaces:
            raise WriteError(
                f"Target space {to_space!r} is not a mounted shared vault "
                f"(mounted: {', '.join(self.ws.shared_spaces) or 'none'})"
            )
        dest_sp = self.ws.shared_spaces[to_space]
        active = self.ws.spaces[self.ws.active_space]
        if active.isolated and active.name != dest_sp.name:
            raise ConfigError(
                f"Clearance boundary: active vault '{active.name}' is isolated and cannot exchange records with '{dest_sp.name}'"
            )
        if dest_sp.isolated:
            raise ConfigError(f"Clearance boundary: isolated vault '{dest_sp.name}' takes no promoted records")
        self._require_destination(dest_sp, dest_sp.inbox_dir)
        return dest_sp

    def promote(
        self,
        target: str = "",
        to_space: str = "",
        *,
        to_project: str = "",
        direct: bool = False,
        apply: bool = False,
    ) -> dict[str, Any]:
        """Sanitize and promote a personal record/project/bookshelf item into a shared Vault.

        - Default (`direct=False`): writes a self-contained proposal bundle into `<shared_root>/inbox/` (`03775`)
          so a PI/maintainer (or Git PR review) can inspect and apply it with `promote --accept`.
        - Direct (`direct=True`): for maintainers or flat teams with write permissions, applies directly to
          the canonical shared destination.
        - Always dry-run unless `apply=True`. The dry run performs every check of the real run.
        """
        dest_sp = self._promotion_vault(to_space)
        if self.ws.personal not in self.ws.visible_spaces():
            raise ConfigError(
                f"Promotion reads personal records, which are not visible inside vault '{self.ws.active_space}': "
                f"run it from a personal directory or with `--space personal`"
            )
        self.db.refresh()

        built, sources = self._build_promotion_payload(target, dest_sp, to_project=to_project)
        payload = self._keep_known_premises(dest_sp, self._validated_payload(dest_sp, built))
        self._check_promotion(dest_sp, payload, sources)
        result = {
            **payload,
            **self._describe_promotion(dest_sp, payload, sources),
            "applied": apply,
            "delivery": "direct" if direct else "proposal",
        }
        if not apply:
            return result
        if direct:
            return {**result, **self._write_promotion(dest_sp, payload, sources)}
        return {**result, **self._stage_proposal(dest_sp, payload, sources)}

    def _stage_proposal(self, dest_sp: Space, payload: dict[str, Any], sources: dict[str, str]) -> dict[str, Any]:
        """Write the proposal and copies of its originals into ``<shared>/inbox/`` (`03775` sticky)."""
        inbox_d = dest_sp.inbox_dir
        makedirs_for(inbox_d, shared=True, sticky=True)
        dt = self.today().replace("-", "")
        safe_u = re.sub(r"[^A-Za-z0-9_-]", "", self.ws.user)[:12] or "user"
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", payload["slug"] or "item").strip("-")[:28] or "item"
        if payload["mode"] == "decision":
            # The inbox is shared: premises from outside the vault are counted, not named
            inside = [x for x in payload["omitted"] if x.startswith(f"depends on {dest_sp.name}/")]
            outside = len(payload["omitted"]) - len(inside)
            count = [f"{outside} premise{'' if outside == 1 else 's'} outside the vault"] if outside else []
            payload = {**payload, "omitted": [*inside, *count]}
        prop_id = f"{dt}_{safe_u}_{slug}_{_payload_hash(payload)}"
        prop_path = os.path.join(inbox_d, f"{prop_id}.md")
        # `<!--` and `-->` inside JSON strings are escaped so that the comment ends where the JSON ends
        blob = json.dumps(payload, ensure_ascii=False, indent=2).replace("<!--", "\\u003c!--").replace("-->", "--\\u003e")
        bundle_doc = "\n".join(
            [
                "---",
                f"proposal_id: {prop_id}",
                f"mode: {payload['mode']}",
                f"target_space: {payload['target_space']}",
                f"target_project: {payload.get('target_project_short', '')}",
                f"source_id: {payload.get('source_id') or payload.get('source_project', '')}",
                f"by: {self.ws.user}",
                f"date: {self.today()}",
                "---",
                "",
                f"# Promotion Proposal: {payload['title']}",
                "",
                self._describe_promotion(dest_sp, payload, sources, relative=True)["preview"],
                "",
                "<!-- LABMEMO_PROPOSAL_JSON",
                blob,
                "-->",
            ]
        )
        with locked_dir(inbox_d, lock_name=".inbox.lock", shared=True):
            if os.path.lexists(prop_path) or _claim_state(dest_sp, prop_id):
                raise WriteError(f"The same proposal is already in {inbox_d}: {prop_id}")
            with _discard_on_error() as created:
                for name, src in sources.items():
                    dst = os.path.join(inbox_d, prop_id, name)
                    self._require_destination(dest_sp, dst)
                    makedirs_for(os.path.dirname(dst), shared=True, sticky=True)
                    _copy_file(src, dst, shared=True)
                    created.append(dst)
                atomic_write(prop_path, bundle_doc + "\n", shared=True, within=dest_sp.root)
        return {"proposal_id": prop_id, "proposal_path": prop_path}

    def list_proposals(self, to_space: str, warnings: list[str] | None = None) -> list[dict[str, Any]]:
        """List the readable proposals of the inbox; the reason for skipping any other goes to ``warnings``."""
        dest_sp = self._promotion_vault(to_space)
        items: list[dict[str, Any]] = []
        for prop_id in pending_proposals(dest_sp):
            try:
                data = _read_proposal(dest_sp, prop_id)
            except WriteError as exc:
                if warnings is not None:
                    warnings.append(_visible(str(exc)))
                continue
            path = os.path.join(dest_sp.inbox_dir, f"{prop_id}.md")
            items.append(
                {
                    "proposal_id": _visible(prop_id),
                    "mode": _visible_line(data.get("mode")),
                    "source": _visible_line(data.get("source_id") or data.get("source_project")),
                    "by": _visible_line(data.get("by")),
                    "owner": _file_owner(path),
                    "date": _visible_line(data.get("date")),
                    "title": _visible_line(data.get("title")),
                    "path": _visible(path),
                }
            )
        return items

    def accept_proposal(self, to_space: str, proposal_ref: str, *, apply: bool = False) -> dict[str, Any]:
        """Preview or accept a pending `inbox/` proposal into the canonical shared Vault.

        The payload is rebuilt from known fields and checked like a direct promotion. An exclusive claim file
        `inbox/accepted/<id>.json` is created before anything is applied, so a proposal is applied at most once even
        when a sticky `inbox/` does not let the maintainer move it.
        """
        dest_sp = self._promotion_vault(to_space)
        inbox_d = dest_sp.inbox_dir
        ref_dir, ref_name = os.path.split(proposal_ref.strip())
        prop_id = ref_name[:-3] if ref_name.endswith(".md") else ref_name
        prop_path = os.path.join(inbox_d, f"{prop_id}.md")
        if ref_dir and os.path.realpath(expand(ref_dir)) != os.path.realpath(inbox_d):
            raise WriteError(f"Proposals are accepted only from {inbox_d}: {proposal_ref!r}")
        state = _claim_state(dest_sp, prop_id)
        if state:
            raise WriteError(_claim_message(dest_sp, prop_id, state))
        raw = _read_proposal(dest_sp, prop_id)

        self.db.refresh()
        self.db.refresh(space=dest_sp.name)
        payload = self._validated_payload(dest_sp, raw)
        # The source is visible here only when the proposer accepts; for others `source_status` records its state
        source = self.db.get_record(payload["source_id"], space="all") if payload.get("source_id") else None
        if source and source["space"] == "personal" and source["title"] == payload["title"]:
            _require_active(source)
        payload = self._keep_known_premises(dest_sp, payload)
        files_dir = os.path.join(inbox_d, prop_id)
        sources = _proposal_attachments(files_dir, payload)
        self._check_promotion(dest_sp, payload, sources)
        described = self._describe_promotion(dest_sp, payload, sources)
        proposer = f"Proposed by {_visible(payload['by'])} (file owner: {_file_owner(prop_path)})"
        result = {
            **payload,
            **described,
            "preview": f"{proposer}\n{described['preview']}",
            "applied": apply,
            "delivery": "accept",
            "proposal_id": prop_id,
            "proposal_path": prop_path,
        }
        if not apply:
            return result

        claim = _claim_path(dest_sp, prop_id)
        self._require_destination(dest_sp, claim)
        receipt = {"proposal_id": prop_id, "state": "applying", "by": self.ws.user, "date": self.today()}
        _create_claim(dest_sp, prop_id, receipt)
        try:
            written = self._write_promotion(dest_sp, payload, sources)
        except Exception:
            # Nothing was written. An interrupt (`KeyboardInterrupt`) keeps the claim, because the write may be complete
            with contextlib.suppress(OSError):
                os.unlink(claim)
            raise
        receipt.update(
            state="accepted",
            promoted_id=written.get("promoted_id", ""),
            target=os.path.relpath(written["target_path"], dest_sp.root).replace(os.sep, "/"),
        )
        atomic_write(claim, json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", shared=True)

        # In a sticky inbox only the owner can move a proposal; the claim already marks it as accepted
        acc_dir = os.path.dirname(claim)
        for src in (files_dir, prop_path):
            with contextlib.suppress(OSError):
                os.replace(src, os.path.join(acc_dir, os.path.basename(src)))
        archived_prop = os.path.join(acc_dir, os.path.basename(prop_path))
        return {
            **result,
            **written,
            "accepted_proposal": archived_prop if os.path.isfile(archived_prop) else prop_path,
        }

    def _build_promotion_payload(
        self, target: str, dest_sp: Space, *, to_project: str = ""
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Return the promotion payload and the local originals to copy, as ``{file name: absolute path}``."""
        if not target or not target.strip():
            raise WriteError("Specify a personal record ID or project name to promote")
        to_project = to_project.strip()
        common = {"by": self.ws.user, "date": self.today(), "target_space": dest_sp.name}

        # Case 1: Promoting an entire personal project
        src_proj = self._personal_project(target)
        if src_proj is not None:
            new_name = to_project or src_proj.name
            # An ID qualified with the project itself becomes a bare ID, which stays valid under any project name
            own_id = re.compile(
                rf"(?<![A-Za-z0-9_/-])(?:personal/)?{re.escape(src_proj.name)}:(?=(?:D\d+|D-\d{{8}}-[\w-]+|S\d+)\b)", re.I
            )
            file_blobs: dict[str, str] = {}
            for rel_fn in PROJECT_RECORD_FILES:
                src_f = os.path.join(src_proj.root, rel_fn)
                if os.path.isfile(src_f):
                    self._refuse_isolated_source(src_f, dest_sp)
                    txt = _read_for_update(src_f)
                    for prefix in (os.path.realpath(src_proj.root), src_proj.root):
                        txt = txt.replace(prefix.rstrip(os.sep) + os.sep, "")
                        txt = txt.replace(prefix, ".")
                    file_blobs[rel_fn] = _without_vault_name(dest_sp, own_id.sub("", txt))
            return {
                **common,
                "mode": "project",
                "slug": new_name,
                "title": f"Project {new_name}",
                "source_project": src_proj.name,
                "target_project_short": new_name,
                "file_blobs": file_blobs,
            }, {}

        # Case 2: Individual record (decision, note/knowhow/rule, or bookshelf item)
        rec = self.db.get_record(target, space="all")
        if rec is None:
            raise WriteError(f"Record or personal project not found: {target!r}")
        if rec["space"] == dest_sp.name:
            raise WriteError(f"{rec['id']} already belongs to shared vault '{dest_sp.name}'")
        if rec["space"] != "personal":
            raise WriteError(f"{rec['id']} belongs to vault '{rec['space']}'; only personal records can be promoted")
        _require_active(rec)
        self._refuse_isolated_source(rec["path"], dest_sp)

        common.update({"by": rec.get("author") or self.ws.user, "title": rec["title"], "source_id": rec["id"]})
        src_proj_spec = self.ws.personal.projects.get(rec["project"]) if rec["project"] else None
        clean_body = rec["body"]
        clean_ev = rec.get("evidence") or ""
        if src_proj_spec:
            for prefix in (os.path.realpath(src_proj_spec.root), src_proj_spec.root):
                clean_body = clean_body.replace(prefix.rstrip(os.sep) + os.sep, "")
                clean_ev = clean_ev.replace(prefix.rstrip(os.sep) + os.sep, "")

        if rec["kind"] == "decision" and (to_project or rec["project"] in dest_sp.projects):
            summary, quote, by_agent = _split_attribution(clean_body)
            if not quote and not by_agent:
                raise WriteError(
                    f"{rec['id']} has neither the user's words in quotes nor (agent) at the end of its line: "
                    f"add one in {rec['path']}:{rec['line']} before promoting it"
                )
            depends = [o["dst_id"] for o in self.db.refs_of(rec["id"])["outgoing"] if o["rel"] == "depends"]
            in_vault = [d for d in depends if d.startswith(f"{dest_sp.name}/")]
            return {
                **common,
                "mode": "decision",
                "source_status": rec["status"],
                "slug": rec["title"],
                "target_project_short": to_project or rec["project"],
                "summary": _without_vault_name(dest_sp, summary),
                "quote": quote,
                "by_agent": by_agent,
                "depends": [d.removeprefix(f"{dest_sp.name}/") for d in in_vault],
                "omitted": [f"depends on {d}" for d in depends if d not in in_vault],
                "evidence": _without_vault_name(dest_sp, clean_ev),
                "reopen_when": _without_vault_name(dest_sp, rec.get("reopen_when") or ""),
            }, {}

        if os.path.isfile(rec["path"]) and os.path.basename(rec["path"]) in SHELF_META_NAMES:
            return self._build_shelf_payload(rec, dest_sp, common)

        note_meta, _ = _parse_front_matter(_split_lines(_read_text(rec["path"])))
        return {
            **common,
            "mode": "knowledge",
            "source_status": rec["status"],
            "note_kind": rec["kind"] if rec["kind"] in ("knowhow", "rule", "note") else "knowhow",
            "slug": rec["title"],
            "target_project_short": to_project,
            "on": self._shared_rule_target(note_meta.get("on", ""), dest_sp, to_project) if note_meta.get("kind") else "",
            "clean_body": _without_vault_name(
                dest_sp, re.sub(rf"\A# {re.escape(rec['title'])}[ \t]*(?:\n+|\Z)", "", clean_body)
            ),
        }, {}

    def _personal_project(self, target: str) -> ProjectSpec | None:
        """Return the personal project with this name or alias (in any case), or with this directory."""
        try:
            proj = self.ws.resolve_project(target, space="personal")
        except ConfigError:
            return None
        name = target.strip().lower().removeprefix("personal/")
        if name in (proj.name.lower(), *(a.lower() for a in proj.aliases)):
            return proj
        # `resolve_project` also takes a path inside the project; that must not promote the whole project
        return proj if os.path.realpath(expand(target)) == os.path.realpath(proj.root) else None

    def _shared_rule_target(self, on: str, dest_sp: Space, to_project: str) -> str:
        """Express an absolute ``on:`` target relative to the shared vault root.

        A path inside a personal project moves to the shared project ``to_project`` (default: the one of the same name).
        """
        if not os.path.isabs(os.path.expanduser(on)):
            return on
        path = expand(on)
        if not is_within(path, dest_sp.root):
            owner = next((p for p in self.ws.personal.projects.values() if is_within(path, p.root)), None)
            dest_proj = dest_sp.projects.get(to_project or owner.name) if owner else None
            if owner is None or dest_proj is None:
                raise WriteError(
                    f"Rule target {on!r} has no counterpart in '{dest_sp.name}': pass `--project <shared_project>` for a path "
                    f"of a personal project, or set `on:` in the note to a path relative to the vault root"
                )
            path = os.path.join(dest_proj.root, os.path.relpath(os.path.realpath(path), os.path.realpath(owner.root)))
        rel = os.path.relpath(path, dest_sp.root).replace(os.sep, "/")
        return f"{rel}/" if on.endswith("/") else rel

    def _build_shelf_payload(
        self, rec: dict[str, Any], dest_sp: Space, common: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        src_item_dir = os.path.dirname(rec["path"])
        meta_name = os.path.basename(rec["path"])
        item_slug = os.path.basename(src_item_dir.rstrip(os.sep)) or "doc"
        meta_text = _read_for_update(rec["path"])
        source_path = _shelf_fields(meta_text).get("source_path", "")
        if source_path:
            original = expand(source_path, src_item_dir)
            self._refuse_isolated_source(original, dest_sp)
            if is_within(original, dest_sp.root):
                original = os.path.relpath(original, os.path.join(dest_sp.default_bookshelf_dir, rec["kind"], item_slug))
            meta_text = re.sub(
                r"(?mi)^(\s*source_path\s*:).*$", lambda m: f"{m.group(1)} {original}", meta_text, count=1
            )

        pages_blobs: dict[str, str] = {}
        pdir = os.path.join(src_item_dir, ".pages")
        if os.path.isdir(pdir):
            for fn in sorted(os.listdir(pdir)):
                if fn.endswith(".txt"):
                    self._refuse_isolated_source(os.path.join(pdir, fn), dest_sp)
                    pages_blobs[fn] = _read_text(os.path.join(pdir, fn))

        sources: dict[str, str] = {}
        omitted: list[str] = []
        for fn in sorted(os.listdir(src_item_dir)):
            path = os.path.join(src_item_dir, fn)
            if fn.startswith(".") or fn == meta_name:
                continue
            self._refuse_isolated_source(path, dest_sp)
            if os.path.isfile(path):
                sources[fn] = path
            else:
                omitted.append(fn)
        return {
            **common,
            "mode": "shelf",
            "shelf_type": rec["kind"],
            "slug": item_slug,
            "meta_name": meta_name,
            "meta_text": _without_vault_name(dest_sp, meta_text.rstrip()) + "\n",
            "pages_blobs": pages_blobs,
            "attachments": [{"name": fn, "sha256": _sha256(path)} for fn, path in sources.items()],
            "omitted": omitted,
        }, sources

    def _validated_payload(self, dest_sp: Space, raw: dict[str, Any]) -> dict[str, Any]:
        """Rebuild a payload from the known fields of its mode; raise ``WriteError`` for anything else.

        Every name that becomes part of a path is checked to be a single component here.
        """
        mode = raw.get("mode")
        fields = PROMOTION_FIELDS.get(mode) if isinstance(mode, str) else None
        if fields is None:
            raise WriteError(f"Unknown promotion mode: {mode!r}")
        fields = {**PROMOTION_COMMON_FIELDS, **fields}
        unknown = sorted(set(raw) - set(fields))
        if unknown:
            raise WriteError(f"Promotion payload has unknown fields: {', '.join(map(repr, unknown))}")
        data = {name: _payload_field(name, kind, raw.get(name)) for name, kind in fields.items()}

        if data.get("source_status", "active") != "active":
            raise WriteError("The proposal does not come from an active record: propose the record again once it is active")
        if not data["title"]:
            raise WriteError("Promotion payload has no title")
        pname = data.get("target_project_short", "")

        if mode == "project":
            from .setup import _check_project_name

            try:
                _check_project_name(pname)
            except ConfigError:
                raise WriteError(
                    f"{pname!r} cannot be a project name, because record IDs carry only ASCII letters, digits, '-' and '_': "
                    f"promote the project with `--project NAME`"
                ) from None
            _safe_name(pname, "project name")
            if pname in SHARED_VAULT_DIRS:
                raise WriteError(f"{pname!r} is a standard directory of a shared vault and cannot be a project name")
            if not data["file_blobs"] or not set(data["file_blobs"]) <= set(PROJECT_RECORD_FILES):
                raise WriteError(f"A promoted project consists of {', '.join(PROJECT_RECORD_FILES)} only")
        elif pname and pname not in dest_sp.projects:
            raise WriteError(
                f"Shared vault '{dest_sp.name}' has no project {pname!r} "
                f"(pass `--project <shared_project>` or promote the project first)"
            )

        if mode == "decision":
            if not pname or not data["summary"] or not (data["quote"] or data["by_agent"]):
                raise WriteError("A promoted decision needs a project, a summary, and the user's words or an agent mark")
            for dep in data["depends"]:
                if not re.fullmatch(r"[^\s/:,]+:(?:D[-\w]+|S\d+)", dep):
                    raise WriteError(f"Premise {dep!r} is not a decision or constraint of '{dest_sp.name}'")
        elif mode == "shelf":
            stype, slug = data["shelf_type"], _safe_name(data["slug"], "shelf item name")
            if normalize_shelf_type(stype) != stype:
                raise WriteError(f"Invalid bookshelf category: {stype!r}")
            if data["meta_name"] not in SHELF_META_NAMES:
                raise WriteError(f"Bookshelf metadata must be one of {', '.join(SHELF_META_NAMES)}")
            if infer_shelf_type(_shelf_fields(data["meta_text"]), f"{stype}/{slug}") != stype:
                raise WriteError(f"The `type` in {data['meta_name']} differs from the bookshelf category {stype!r}")
            for fn in data["pages_blobs"]:
                if not _safe_name(fn, "page text name").endswith(".txt"):
                    raise WriteError(f"Page text name must end with .txt: {fn!r}")
            names = [_safe_name(att["name"], "attachment name") for att in data["attachments"]]
            taken = {"summary.md", data["meta_name"].casefold()}
            if len(set(names)) != len(names) or any(fn.casefold() in taken for fn in names):
                raise WriteError("Attachment names must be unique and differ from the bookshelf metadata")
        elif mode == "knowledge":
            if data["note_kind"] not in ("knowhow", "rule", "note"):
                raise WriteError("Note kind must be one of: knowhow, rule, note")
            on = data["on"]
            if on.startswith("~") or not is_within(os.path.join(dest_sp.root, on), dest_sp.root):
                raise WriteError(f"Rule target {on!r} is outside '{dest_sp.name}'")
        return data

    def _keep_known_premises(self, dest_sp: Space, payload: dict[str, Any]) -> dict[str, Any]:
        """Move the premises that are no record of the destination vault to the parts that are not copied."""
        missing = [
            dep
            for dep in payload.get("depends", ())
            if self.db.get_record(f"{dest_sp.name}/{dep}", space=dest_sp.name) is None
        ]
        if not missing:
            return payload
        return {
            **payload,
            "depends": [dep for dep in payload["depends"] if dep not in missing],
            "omitted": [*payload["omitted"], *(f"depends on {dest_sp.name}/{dep}" for dep in missing)],
        }

    def _promotion_target(self, dest_sp: Space, payload: dict[str, Any]) -> str:
        """Return the file or directory a validated payload is written to."""
        mode = payload["mode"]
        if mode == "project":
            return os.path.join(dest_sp.root, payload["target_project_short"])
        if mode == "decision":
            return os.path.join(dest_sp.projects[payload["target_project_short"]].root, "DECISIONS.md")
        if mode == "shelf":
            return os.path.join(dest_sp.default_bookshelf_dir, payload["shelf_type"], payload["slug"])
        seed = "\n".join(payload[k] for k in ("source_id", "by", "title", "clean_body", "on"))
        fname = f"{payload['note_kind']}-{self.today().replace('-', '')}-{short_hash(seed, 6)}.md"
        return os.path.join(dest_sp.default_knowledge_dir, fname)

    def _earlier_promotion(self, dest_sp: Space, payload: dict[str, Any]) -> str:
        """ID of the record of the vault that came from the same source, or "". Members may use the same personal
        project name, so the author has to be the same as well."""
        rows = self.db.connect(dest_sp.name).execute(
            "SELECT id, kind, path, line, end_line FROM records WHERE space = ? AND author = ? "
            "AND status IN ('active', 'pending') AND kind IN ('decision', 'knowhow', 'rule', 'note')",
            (dest_sp.name, payload["by"]),
        )
        for row in rows.fetchall():
            lines = _split_lines(_read_text(row["path"]))
            # A decision carries its origin in its own lines, a note in the header above its text
            part = lines[row["line"] - 1 : row["end_line"]] if row["kind"] == "decision" else lines[: row["line"] - 1]
            origins = (re.match(r"\s*(?:-\s*)?(?:promoted_from|昇格元)\s*[:：]\s*(.+?)\s*$", ln) for ln in part)
            if any(m and m.group(1) == payload["source_id"] for m in origins):
                return row["id"]
        return ""

    def _refuse_existing(self, dest_sp: Space, payload: dict[str, Any]) -> None:
        """Refuse to replace a project, bookshelf item, or note that the shared vault already has."""
        mode, target = payload["mode"], self._promotion_target(dest_sp, payload)
        if mode == "project":
            name = payload["target_project_short"]
            for proj in dest_sp.projects.values():
                if name.casefold() in (word.casefold() for word in (proj.name, *proj.aliases)):
                    raise WriteError(f"'{name}' already names the project '{proj.name}' of shared vault '{dest_sp.name}'")
            if any(os.path.lexists(os.path.join(target, fn)) for fn in PROJECT_RECORD_FILES):
                raise WriteError(f"Destination {target} already contains project record files")
        elif mode == "shelf" and _shelf_item_files(target):
            raise WriteError(f"The shared bookshelf already has {target}: rename the personal item to file it separately")
        elif mode == "knowledge" and os.path.lexists(target):
            raise WriteError(f"The shared vault already has this note: {target}")

    def _check_promotion(self, dest_sp: Space, payload: dict[str, Any], sources: dict[str, str]) -> None:
        """Run the checks of the real write: destination, conflicts, and all content. ``source_id`` is provenance and
        may name a personal project; only its local part is checked."""
        self._require_destination(dest_sp, self._promotion_target(dest_sp, payload))
        if payload["mode"] in ("decision", "knowledge") and (earlier := self._earlier_promotion(dest_sp, payload)):
            raise WriteError(f"{payload['source_id']} was already promoted to '{dest_sp.name}' as {earlier}")
        self._refuse_existing(dest_sp, payload)
        strict = [payload["title"], payload["slug"], payload["by"], payload.get("source_id", "").partition(":")[2]]
        for key in ("target_project_short", "summary", "quote", "evidence", "reopen_when", "on", "clean_body", "meta_text"):
            strict.append(payload.get(key, ""))
        strict.extend(payload.get("depends", ()))
        strict.extend(payload.get("file_blobs", {}).values())
        strict.extend([*sources, *payload.get("pages_blobs", {})])
        self.ws.check_shared_write(dest_sp, "\n".join(strict))
        texts = list(payload.get("pages_blobs", {}).values())
        for path in sources.values():
            texts.extend([extract_document_text(path), _whole_text(path)])
        self._check_document_text(dest_sp, *texts)

    def _promoted_note_text(self, payload: dict[str, Any], path: str) -> str:
        fm = [
            "---",
            f"id: doc:{os.path.splitext(os.path.basename(path))[0]}",
            f"kind: {payload['note_kind']}",
            "status: active",
            f"date: {self.today()}",
            f"by: {payload['by']}",
        ]
        if payload["target_project_short"]:
            fm.append(f"project: {payload['target_project_short']}")
        if payload["on"]:
            fm.append(f"on: {payload['on']}")
        fm.extend([f"promoted_from: {payload['source_id']}", "---", "", f"# {payload['title']}", ""])
        return "\n".join([*fm, payload["clean_body"].strip()]).rstrip() + "\n"

    def _describe_promotion(
        self, dest_sp: Space, payload: dict[str, Any], sources: dict[str, str], *, relative: bool = False
    ) -> dict[str, Any]:
        """Render the preview from a validated payload, with real (or vault-``relative``) destination paths."""
        mode, target = payload["mode"], self._promotion_target(dest_sp, payload)

        def show(path: str) -> str:
            return os.path.relpath(path, dest_sp.root).replace(os.sep, "/") if relative else path

        def block(name: str, text: str, limit: int) -> list[str]:
            lines = _visible(text).rstrip("\n").split("\n")
            more = [f"... ({len(lines) - limit} more lines)"] if len(lines) > limit else []
            return [f"--- {show(name)} ({len(lines)} lines)", *lines[:limit], *more]

        out: list[str] = []
        extra: dict[str, Any] = {"target_space": dest_sp.name, "target_path": target, "title": _visible(payload["title"])}
        if mode == "project":
            extra["target_project"] = f"{dest_sp.name}/{payload['target_project_short']}"
            for fn, txt in payload["file_blobs"].items():
                out.extend(block(os.path.join(target, fn), txt, 40))
            out.append("Not copied: log/ (replaced decisions, rotated logs) and all other files of the project directory")
        elif mode == "decision":
            title = _decision_title(payload)
            words = f'"{payload["quote"]}"' if payload["quote"] else "(agent)"
            out.append(f"--- {show(target)}")
            out.append(f"D-<git-id> {self.today()} · {f'[{title}] ' if title else ''}{payload['summary']} · {words}")
            for key, value in (
                ("depends", ", ".join(payload["depends"])),
                ("evidence", payload["evidence"]),
                ("reopen_when", payload["reopen_when"]),
                ("promoted_from", payload["source_id"]),
                ("by", payload["by"]),
            ):
                if value:
                    out.append(f"  - {key}: {value}")
        elif mode == "shelf":
            out.extend(block(os.path.join(target, payload["meta_name"]), payload["meta_text"], 40))
            for fn, txt in payload["pages_blobs"].items():
                out.extend(block(os.path.join(target, ".pages", fn), txt, 5))
            for fn, path in sources.items():
                out.append(f"--- {show(os.path.join(target, fn))} ({os.path.getsize(path)} bytes)")
        else:
            out.extend(block(target, self._promoted_note_text(payload, target), 80))
        out.extend(_promotion_notes(dest_sp, payload))
        return {**extra, "preview": _visible("\n".join(out))}

    def _write_promotion(self, dest_sp: Space, payload: dict[str, Any], sources: dict[str, str]) -> dict[str, Any]:
        """Write a checked payload. An exception means that nothing of it was written."""
        writers = {
            "project": self._write_promoted_project,
            "decision": self._write_promoted_decision,
            "shelf": self._write_promoted_shelf_item,
            "knowledge": self._write_promoted_note,
        }
        try:
            written = writers[payload["mode"]](dest_sp, payload, sources)
        except OSError as exc:
            raise WriteError(f"Cannot write to vault '{dest_sp.name}': {exc}") from exc
        if "warnings" not in written:
            try:
                self.db.refresh(space=dest_sp.name)
            except Exception as exc:
                written["warnings"] = [_index_warning(exc)]
        return written

    def _write_promoted_project(self, dest_sp: Space, payload: dict[str, Any], _: dict[str, str]) -> dict[str, Any]:
        from .setup import register_project_in_config

        name = payload["target_project_short"]
        dest_root = self._promotion_target(dest_sp, payload)
        # The lock of the vault configuration, which the registration takes again, leaves no file in the new directory
        with locked_dir(os.path.dirname(dest_sp.config_path), lock_name=".config.lock", shared=True):
            self._refuse_existing(dest_sp, payload)
            new_dir = not os.path.isdir(dest_root)
            try:
                makedirs_for(dest_root, shared=True)
                with _discard_on_error() as created:
                    for rel_fn, txt in payload["file_blobs"].items():
                        path = os.path.join(dest_root, rel_fn)
                        atomic_write(path, txt, shared=True, within=dest_sp.root)
                        created.append(path)
                    register_project_in_config(dest_sp, name, dest_root)
            except BaseException:
                if new_dir:
                    with contextlib.suppress(OSError):
                        os.rmdir(dest_root)
                raise
        # Reload dest_sp project spec in memory so immediate queries see it
        dest_sp.projects[name] = ProjectSpec(name, dest_sp.name, dest_root)
        return {"target_path": dest_root}

    def _write_promoted_decision(self, dest_sp: Space, payload: dict[str, Any], _: dict[str, str]) -> dict[str, Any]:
        dec_path = self._promotion_target(dest_sp, payload)
        before = _read_text(dec_path).count(payload["source_id"])
        try:
            res = self.decide(
                f"{dest_sp.name}/{payload['target_project_short']}",
                payload["summary"],
                payload["quote"],
                by_agent=payload["by_agent"],
                title=_decision_title(payload),
                depends=payload["depends"],
                evidence=payload["evidence"],
                reopen_when=payload["reopen_when"],
                promoted_from=payload["source_id"],
                author_override=payload["by"],
                space=dest_sp.name,
            )
        except Exception as exc:
            if _read_text(dec_path).count(payload["source_id"]) == before:
                raise
            return {"target_path": dec_path, "warnings": [_index_warning(exc)]}
        preview = _visible("\n".join([res["entry"], *_promotion_notes(dest_sp, payload)]))
        written = {"promoted_id": res["id"], "target_path": res["path"], "preview": preview}
        if res.get("write_warnings"):
            written["warnings"] = res["write_warnings"]
        return written

    def _write_promoted_shelf_item(
        self, dest_sp: Space, payload: dict[str, Any], sources: dict[str, str]
    ) -> dict[str, Any]:
        shelf_root = dest_sp.default_bookshelf_dir
        if shelf_root not in dest_sp.bookshelves:
            dest_sp.bookshelves.append(shelf_root)
        item_dir = self._promotion_target(dest_sp, payload)
        meta_dst = os.path.join(item_dir, payload["meta_name"])
        copies = {att["name"]: (sources[att["name"]], att["sha256"]) for att in payload["attachments"]}
        texts = {f".pages/{fn}": txt.rstrip() + "\n" for fn, txt in payload["pages_blobs"].items()}
        texts[payload["meta_name"]] = payload["meta_text"]
        with _record_lock(os.path.dirname(item_dir), shared=True):
            self._refuse_existing(dest_sp, payload)
            _write_shelf_item(item_dir, copies, texts, shared=True, within=dest_sp.root)
        stype = payload["shelf_type"]
        return {"promoted_id": f"{dest_sp.name}/{stype}:{stype}/{payload['slug']}", "target_path": meta_dst}

    def _write_promoted_note(self, dest_sp: Space, payload: dict[str, Any], _: dict[str, str]) -> dict[str, Any]:
        path = self._promotion_target(dest_sp, payload)
        kdir = os.path.dirname(path)
        makedirs_for(kdir, shared=True)
        with locked_dir(kdir, shared=True):
            self._refuse_existing(dest_sp, payload)
            atomic_write(path, self._promoted_note_text(payload, path), shared=True, within=dest_sp.root)
        return {
            "promoted_id": f"{dest_sp.name}/doc:{os.path.splitext(os.path.basename(path))[0]}",
            "target_path": path,
        }

    def _keyword_table(self, sp: Space) -> str:
        """Path of the table that ``--keywords`` extends; a table that leads out of the vault is refused."""
        path = sp.keyword_files[0] if sp.keyword_files else os.path.join(sp.default_knowledge_dir, "keywords.tsv")
        _require_own(self.ws, sp, os.path.dirname(path), path)
        return path

    def _append_keywords(self, sp: Space, rec_id: str, kws: list[str]) -> None:
        cleaned = [_one_line(k) for k in kws if _one_line(k)]
        if not cleaned:
            return
        kw_path = self._keyword_table(sp)
        parent = os.path.dirname(kw_path)
        makedirs_for(parent, shared=sp.shared)
        local_id = rec_id[len(sp.name) + 1 :] if sp.shared and rec_id.startswith(f"{sp.name}/") else rec_id
        with _record_lock(parent, lock_name=".keywords.lock", shared=sp.shared):
            cur = _read_for_update(kw_path)
            lines = _split_lines(cur)
            updated = False
            for idx, ln in enumerate(lines):
                if ln.startswith(f"{local_id}\t"):
                    existing = {normalize(x) for x in ln.split("\t", 1)[1].split(",") if x.strip()}
                    add = [w for w in cleaned if normalize(w) not in existing]
                    if add:
                        lines[idx] = f"{ln.rstrip()}, {', '.join(add)}"
                    updated = True
                    break
            if not updated:
                lines.append(f"{local_id}\t{', '.join(cleaned)}")
            _write_record(kw_path, "\n".join(lines).rstrip() + "\n", shared=sp.shared)


# --- Bookshelf and promotion helpers ----------------------------------------------------------------
PROJECT_RECORD_FILES = ("AGENTS.md", "DECISIONS.md", "LOG.md")
TEXT_DOCUMENT_EXTS = (".md", ".txt", ".html", ".htm")
SHARED_VAULT_DIRS = frozenset({"inbox", "bookshelf", "papers", "knowledge", "skills"})

# Fields of a promotion payload (the JSON of an `inbox/` proposal): line, text, flag, or a list/dict of them
PROMOTION_COMMON_FIELDS = {k: "line" for k in ("mode", "title", "slug", "by", "date", "target_space")}
PROMOTION_FIELDS: dict[str, dict[str, str]] = {
    "project": {"source_project": "line", "target_project_short": "line", "file_blobs": "texts"},
    "decision": {
        "source_id": "line",
        "source_status": "line",
        "target_project_short": "line",
        "summary": "line",
        "quote": "line",
        "by_agent": "flag",
        "depends": "lines",
        "omitted": "lines",
        "evidence": "line",
        "reopen_when": "line",
    },
    "shelf": {
        "source_id": "line",
        "shelf_type": "line",
        "meta_name": "line",
        "meta_text": "text",
        "pages_blobs": "texts",
        "attachments": "files",
        "omitted": "lines",
    },
    "knowledge": {
        "source_id": "line",
        "source_status": "line",
        "target_project_short": "line",
        "note_kind": "line",
        "on": "line",
        "clean_body": "text",
    },
}


def _payload_field(name: str, kind: str, value: Any) -> Any:
    """Return ``value`` checked against its field kind; a missing field becomes the empty value of the kind."""
    empty: dict[str, Any] = {"line": "", "text": "", "flag": False, "lines": [], "texts": {}, "files": []}
    if value is None:
        return empty[kind]
    if isinstance(value, type(empty[kind])):
        if kind == "line":
            return _one_line(value)
        if kind == "lines" and all(isinstance(x, str) for x in value):
            return [_one_line(x) for x in value]
        if kind == "texts" and all(isinstance(x, str) for x in value.values()):
            return dict(value)
        if kind == "files" and all(
            isinstance(x, dict) and set(x) == {"name", "sha256"} and all(isinstance(v, str) for v in x.values())
            for x in value
        ):
            return [dict(x) for x in value]
        if kind in ("text", "flag"):
            return value
    raise WriteError(f"Promotion payload field {name!r} is malformed")


def _safe_name(value: str, what: str) -> str:
    """Return ``value`` if it is one visible path component that record discovery enters."""
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        size = 0
    if (
        not 0 < size <= 200
        or value != value.strip()
        or value.startswith((".", "~"))
        or re.search(r"[/\\]", value)
        or _visible(value) != value
        or "\t" in value
        or "\n" in value
        or value in UNINDEXED_DIR_NAMES
    ):
        raise WriteError(f"Invalid {what}: {value!r}")
    return value


def _stored_name(src: str) -> str:
    """File name of a copied original, distinct from dotfiles and from the generated metadata."""
    name = os.path.basename(src).lstrip(".") or "document"
    reserved = {m.casefold() for m in SHELF_META_NAMES}
    return f"original-{name}" if name.casefold() in reserved else name


def _shelf_slug(raw: str) -> str:
    """Directory name of a bookshelf item: Unicode letters and digits are kept, other characters become ``_``."""
    import unicodedata

    name = unicodedata.normalize("NFC", raw)
    slug = re.sub(r"[^\w-]+", "_", name).strip("_")[:48] or f"doc-{short_hash(name, 6)}"
    # Record discovery does not enter directories with these names
    return f"{slug}_doc" if slug in UNINDEXED_DIR_NAMES else slug


def _shelf_item_files(item_dir: str) -> list[str]:
    """Visible entries of an item directory, plus ``.pages``."""
    if not os.path.isdir(item_dir):
        return []
    return sorted(fn for fn in os.listdir(item_dir) if not fn.startswith(".") or fn == ".pages")


def _require_active(rec: dict[str, Any]) -> None:
    if rec["status"] != "active":
        raise WriteError(f"{rec['id']} is {rec['status']}: only active records can be promoted")


def _shelf_fields(text: str) -> dict[str, str]:
    """Header fields of a ``SUMMARY.md``."""
    return _parse_front_matter(_split_lines(text))[0]


def _shelf_title(text: str) -> str:
    """Title of a ``SUMMARY.md``: its first heading, or the ``title`` of its header."""
    lines = _split_lines(text)
    fields, start = _parse_front_matter(lines)
    heads = (H1_RE.match(ln) for ln in lines[start : start + 10])
    return next((m.group(1).strip() for m in heads if m), fields.get("title", ""))


def _with_added_summary(text: str, summary: str, recorder: str, date: str) -> str:
    """Return ``text`` with the summary of another recorder at the end, unless ``text`` already holds that summary."""
    summary = "\n".join(_split_lines(summary.strip()))
    if not summary:
        return text
    signed = rf"{re.escape(recorder)} \(\d{{4}}-\d{{2}}-\d{{2}}\): "
    if re.search(rf"\n\n(?:{signed})?{re.escape(summary)}\n\n", f"\n\n{text}\n\n"):
        return text
    gap = "\n\n" if "\n" in summary else " "
    return text.rstrip("\n") + f"\n\n{recorder} ({date}):{gap}{summary}\n"


def _shelf_meta_text(old: str, fields: dict[str, str], title: str, summary: str) -> str:
    """Return ``SUMMARY.md`` with the given header fields, title, and summary; everything else in ``old`` is kept.

    An empty field is removed. A new summary replaces the one that was filed before (`filed_summary` holds its hash);
    without such a summary it goes above the text that is there.
    """
    lines = _split_lines(old)
    old_fields, start = _parse_front_matter(lines)
    header, body = lines[1 : start - 1] if start else [], lines[start:]
    if not start and body and body[0].strip():
        body.insert(0, "")
    h1 = next((i for i, ln in enumerate(body[:10]) if H1_RE.match(ln)), -1)
    if title and h1 >= 0:
        body[h1] = f"# {title}"
    elif title:
        body[:0] = ["", f"# {title}"]
        h1 = 1
    summary = "\n".join(_split_lines(summary.strip()))
    if summary:
        rest = "\n".join(body[h1 + 1 :]).strip("\n")
        parts = rest.split("\n\n")
        filed = old_fields.get("filed_summary", "")
        known = (k for k in range(len(parts), 0, -1) if short_hash("\n\n".join(parts[:k]), 12) == filed)
        k = next(known, 0) if filed else 0
        if k or f"\n\n{summary}\n\n" not in f"\n\n{rest}\n\n":
            fields = {**fields, "filed_summary": short_hash(summary, 12)}
            rest = "\n\n".join([summary, *parts[k:]])
            body = [*body[: h1 + 1], "", *_split_lines(rest)]

    out: list[str] = []
    left = dict(fields)
    for ln in header:
        key = "" if ln[:1].isspace() else ln.partition(":")[0].strip().lower()
        if key not in fields:
            out.append(ln)
        elif value := left.pop(key, ""):
            out.append(f"{key}: {value}")
    out.extend(f"{key}: {value}" for key, value in left.items() if value)
    text = "\n".join(["---", *out, "---", *body]).rstrip() + "\n"
    if not _parse_front_matter(_split_lines(text))[1]:
        raise WriteError("The header of this item's summary is too long to take another field: move some fields into the text")
    return text


def _source_id(src: str) -> str:
    """Hash of the resolved path of an original, so that a shared vault does not hold the path itself."""
    return short_hash(os.path.realpath(src), 12)


def _same_source_item(item_dir: str, src: str, digest: str) -> tuple[str, str, str, bool]:
    """Find the item filed earlier from ``src``: its metadata name and text, the name of the stored copy, and whether
    that copy has the content ``digest``. All are empty for a new item.

    The source is the same when a stored file has the same content, when ``filed_from`` holds the hash of its path, or
    when ``source_path`` points to it. Raises ``WriteError`` for an item of another document, and for a stored copy that
    was changed after it was filed from ``src``.
    """
    entries = _shelf_item_files(item_dir)
    if not entries:
        return "", "", "", False
    meta_name = next((m for m in SHELF_META_NAMES if m in entries), "")
    meta_text = _read_for_update(os.path.join(item_dir, meta_name)) if meta_name else ""
    size = os.path.getsize(src)
    for fn in entries:
        path = os.path.join(item_dir, fn)
        if fn not in SHELF_META_NAMES and os.path.isfile(path) and os.path.getsize(path) == size and _sha256(path) == digest:
            return meta_name, meta_text, fn, True
    fields = _shelf_fields(meta_text)
    path_id, _, content_id = fields.get("filed_from", "").partition("-")
    if path_id == _source_id(src):
        stored = _stored_name(src)
        if stored not in entries:
            return meta_name, meta_text, "", False
        if _sha256(os.path.join(item_dir, stored))[:12] == content_id:
            return meta_name, meta_text, stored, False
        raise WriteError(
            f"{os.path.join(item_dir, stored)} was changed after it was filed from {src}: "
            f"bring both versions together in the stored file and file that one"
        )
    source_path = fields.get("source_path", "")
    if source_path and os.path.realpath(expand(source_path, item_dir)) == os.path.realpath(src):
        return meta_name, meta_text, "", False
    raise WriteError(
        f"{item_dir} already holds another document: pass `--slug <name>` to file this one separately. "
        f"To update that item, replace the original stored there and file the stored file "
        f"with `--slug {os.path.basename(item_dir)}`"
    )


def _write_shelf_item(
    item_dir: str,
    copies: dict[str, tuple[str, str]],
    texts: dict[str, str | None],
    *,
    shared: bool,
    within: str = "",
) -> None:
    """Write the files of a bookshelf item together: when one of them fails, the item stays as it was.

    ``copies`` maps a file name to its source and sha256, ``texts`` a relative name to its content (None removes the
    file). All files are first written to a temporary directory inside the item.
    """
    import tempfile

    if not copies and not texts:
        return
    parents = [item_dir]
    if any(rel.startswith(".pages/") and text is not None for rel, text in texts.items()):
        parents.append(os.path.join(item_dir, ".pages"))
    new_dirs = [d for d in parents if not os.path.isdir(d)]
    undo: list[tuple[str, str]] = []
    stage, done = "", False
    try:
        for d in parents:
            if within and not is_within(d, within):
                raise ConfigError(f"Refusing to write {d}: outside {within}")
            makedirs_for(d, shared=shared)
        stage = tempfile.mkdtemp(prefix=".tmp-", dir=item_dir)

        def target(rel: str) -> tuple[str, int]:
            """Final path of a file (a link to a neighbouring file is written through) and its mode."""
            final = os.path.join(item_dir, rel)
            if rel in texts and os.path.islink(final):
                real = os.path.realpath(final)
                if shared and os.path.dirname(real) != os.path.realpath(os.path.dirname(final)):
                    raise ConfigError(f"Refusing to write through symlink {final} -> {real} in a shared vault")
                final = real
            if os.path.isfile(final):
                return final, stat.S_IMODE(os.stat(final).st_mode)
            return final, new_entry_mode(os.path.dirname(final), is_dir=False)

        moves: list[tuple[str, str]] = []
        for name, (src, digest) in copies.items():
            final, mode = target(name)
            staged = os.path.join(stage, name)
            _copy_file(src, staged, shared=shared, sha256=digest)
            if shared or os.path.isfile(final):
                os.chmod(staged, mode)
            moves.append((staged, final))
        for rel, text in texts.items():
            final, mode = target(rel)
            staged = os.path.join(stage, rel) if text is not None else ""
            if text is not None:
                atomic_write(staged, text, mode=mode)
            moves.append((staged, final))

        for i, (staged, final) in enumerate(moves):
            backup = os.path.join(stage, f".old-{i}") if os.path.lexists(final) else ""
            undo.append((backup, final))
            if backup:
                try:
                    os.link(final, backup, follow_symlinks=False)
                except (OSError, NotImplementedError):
                    os.replace(final, backup)
            if staged:
                os.replace(staged, final)
            elif os.path.lexists(final):
                os.unlink(final)
        done = True
    finally:
        if not done:
            for backup, final in reversed(undo):
                with contextlib.suppress(OSError):
                    os.replace(backup, final) if backup else os.unlink(final)
        if stage:
            shutil.rmtree(stage, ignore_errors=True)
        if not done:
            for d in reversed(new_dirs):
                with contextlib.suppress(OSError):
                    os.rmdir(d)


def _whole_text(path: str) -> str:
    """Text of a document beyond its page text: a text file itself, or every part of an Office package."""
    import zipfile

    with open(path, "rb") as fh:
        head = fh.read(4096)
    if b"\0" not in head and not head.startswith((b"%PDF", b"PK")):
        return _read_text(path)
    if os.path.splitext(path)[1].lower() in OFFICE_EXTS:
        with contextlib.suppress(zipfile.BadZipFile):
            return office_package_text(path)
    return ""


def _sha256(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _copy_file(src: str, dst: str, *, shared: bool, sha256: str = "") -> None:
    """Copy ``src`` to ``dst`` through a temporary file in the same directory."""
    import tempfile

    parent = os.path.dirname(dst)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=parent)
    os.close(fd)
    try:
        shutil.copy2(src, tmp)
        if sha256 and _sha256(tmp) != sha256:
            raise WriteError(f"{src} changed while it was copied")
        if shared:
            os.chmod(tmp, new_entry_mode(parent, is_dir=False))
        os.replace(tmp, dst)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


@contextlib.contextmanager
def _discard_on_error() -> Iterator[list[str]]:
    """Yield a list for the paths of newly created files; they are removed when the block raises."""
    created: list[str] = []
    try:
        yield created
    except BaseException:
        for path in created:
            with contextlib.suppress(OSError):
                os.unlink(path)
        raise


def _split_attribution(body: str) -> tuple[str, str, bool]:
    """Split a decision body into its summary, the user's quoted words, and whether an agent made the choice."""
    head, *rest = _split_lines(body) or [""]
    quote, by_agent, tail = "", False, ""
    m_agent = re.match(r"^(.+?)\s*·\s*[(（]\s*(?:by\s+)?agent[^()（）]*[)）]\s*(.*)$", head, re.I)
    m_quote = re.match(r"^(.+?)\s*·\s*[\"“「](.*)[\"”」]\s*((?:[(（][^()（）]*[)）]\s*)*)$", head)
    if m_quote:
        head, quote, tail = m_quote.groups()
    elif m_agent:
        head, by_agent, tail = m_agent.group(1), True, m_agent.group(2)
    # Inline details of the v0.1 format are carried as separate attributes
    tail = RESTS_INLINE_RE.sub("", DETAILS_INLINE_RE.sub("", tail)).strip()
    notes = [ln.lstrip("- ") for ln in rest if not re.match(r"^-\s*(?:promoted_from|昇格元)\s*[:：]", ln)]
    return _one_line(" ".join([head, tail, *notes])), quote.strip(), by_agent


def _without_vault_name(sp: Space, text: str) -> str:
    """Drop the vault name from references to records of ``sp``: each member chooses that name at `join`."""
    record = r"[^\s/:,]+:(?:D\d|S\d|D-\d{8}-|R-[0-9a-f]|log:\d|note:[0-9a-f])|doc:|([\w-]+):\1/"
    return re.sub(rf"(?<![\w./~-]){re.escape(sp.name)}/(?={record})", "", text, flags=re.I)


def _decision_title(payload: dict[str, Any]) -> str:
    """Bracketed title of a promoted decision; empty when the title is just the start of the summary."""
    return "" if payload["summary"].startswith(payload["title"]) else payload["title"]


def _index_warning(exc: Exception) -> str:
    return f"The records were written, but the index was not refreshed ({exc}); run `labmemo check`"


def _visible(text: str) -> str:
    """Show control and text-direction characters as escapes, so that a terminal does not act on them."""

    def escape(m: re.Match[str]) -> str:
        code = ord(m.group())
        return f"\\x{code:02x}" if code < 256 else f"\\u{code:04x}"

    return re.sub("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u2028-\u202e\u2066-\u2069]", escape, text)


def _visible_line(value: Any) -> str:
    return _visible(re.sub(r"[ \t\n]+", " ", str(value or "")).strip())


def _file_owner(path: str) -> str:
    """User name of the owner of a file, or the number when the name is not known."""
    import pwd

    uid = os.stat(path).st_uid
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _promotion_notes(dest_sp: Space, payload: dict[str, Any]) -> list[str]:
    """Lines of the preview about parts that are not copied and bare IDs that lose their project."""
    notes = [f"Not copied: {', '.join(payload['omitted'])}"] if payload.get("omitted") else []
    if payload["mode"] != "project":
        text = "\n".join(payload.get(k, "") for k in ("summary", "quote", "evidence", "reopen_when", "clean_body", "meta_text"))
        edges = extract_text_edges("", text, "personal", "-")
        bare = sorted({e.dst_id.removeprefix("-:") for e in edges if e.rel == "mentions" and e.dst_id.startswith("-:")})
        if bare:
            notes.append(
                f"WARN: the text names {', '.join(bare)} without a project; "
                f"in '{dest_sp.name}' this is another record or none"
            )
    return notes


def _payload_hash(payload: dict[str, Any]) -> str:
    """Hash at the end of a proposal ID; it covers the payload and, through their sha256, the attached originals."""
    return short_hash(json.dumps(payload, sort_keys=True), 16)


def _read_proposal(sp: Space, prop_id: str) -> dict[str, Any]:
    """Return the payload of a proposal. Its content must match the hash at the end of its ID."""
    path = os.path.join(sp.inbox_dir, f"{prop_id}.md")
    if not prop_id or os.path.islink(path) or not os.path.isfile(path):
        raise WriteError(f"Proposal not found in {sp.inbox_dir}: {prop_id!r}")
    try:
        payload = _parse_proposal_bundle(path)
        digest = _payload_hash(payload) if payload is not None else ""
    except RecursionError:
        payload = None
    if payload is None:
        raise WriteError(f"{path} is not a readable proposal")
    if prop_id.rpartition("_")[2] != digest:
        raise WriteError(f"{path} was changed after it was proposed: its content does not match its ID")
    return payload


def _parse_proposal_bundle(path: str) -> dict[str, Any] | None:
    """Return the JSON payload at the end of a proposal file, or None when there is none."""
    txt = _read_text(path)
    start = txt.rfind("<!-- LABMEMO_PROPOSAL_JSON")
    m = re.match(r"<!-- LABMEMO_PROPOSAL_JSON\s*(\{.*\})\s*-->\s*\Z", txt[start:], re.S) if start >= 0 else None
    if not m:
        return None
    try:
        d = json.loads(m.group(1))
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def _proposal_attachments(files_dir: str, payload: dict[str, Any]) -> dict[str, str]:
    """Return ``{name: path}`` of the originals stored with a proposal; a missing or changed one raises."""
    out: dict[str, str] = {}
    for att in payload.get("attachments", ()):
        path = os.path.join(files_dir, att["name"])
        if os.path.islink(files_dir) or os.path.islink(path) or not os.path.isfile(path):
            raise WriteError(f"The proposal is incomplete: {path} is missing")
        if _sha256(path) != att["sha256"]:
            raise WriteError(f"{path} differs from the file that was proposed")
        out[att["name"]] = path
    return out


def _claim_path(sp: Space, prop_id: str) -> str:
    return os.path.join(sp.inbox_dir, "accepted", f"{prop_id}.json")


def _claim_state(sp: Space, prop_id: str) -> dict[str, Any]:
    """Return the acceptance claim of a proposal, ``{}`` when nobody has claimed it."""
    path = _claim_path(sp, prop_id)
    if not os.path.lexists(path):
        return {}
    try:
        data = json.loads(_read_text(path))
    except (ValueError, RecursionError):
        data = {}
    return data if isinstance(data, dict) and data else {"state": "applying"}


def _claim_message(sp: Space, prop_id: str, state: dict[str, Any]) -> str:
    who = _visible_line(f"by {state.get('by') or 'another session'} on {state.get('date') or 'an unknown date'}")
    if state.get("state") == "accepted":
        result = _visible_line(state.get("promoted_id") or state.get("target"))
        return f"Proposal {prop_id} was already accepted {who}: {result}"
    return (
        f"Proposal {prop_id} was claimed {who} and is not finished. If that run was interrupted, "
        f"check the destination and delete {_claim_path(sp, prop_id)} to retry"
    )


def _create_claim(sp: Space, prop_id: str, receipt: dict[str, Any]) -> None:
    """Create the claim file exclusively; only one session can succeed."""
    path = _claim_path(sp, prop_id)
    acc_dir = os.path.dirname(path)
    try:
        makedirs_for(acc_dir, shared=True, sticky=True)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise WriteError(_claim_message(sp, prop_id, _claim_state(sp, prop_id))) from None
    except OSError as exc:
        raise WriteError(f"Cannot record the acceptance in {acc_dir}: {exc}") from exc
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        with contextlib.suppress(OSError):
            os.fchmod(fd, new_entry_mode(acc_dir, is_dir=False))
        json.dump(receipt, fh, ensure_ascii=False)


def pending_proposals(sp: Space) -> list[str]:
    """IDs of the proposals in the vault's inbox that have not been accepted."""
    try:
        names = sorted(os.listdir(sp.inbox_dir))
    except OSError:
        return []
    return [
        fn[:-3]
        for fn in names
        if fn.endswith(".md")
        and os.path.isfile(os.path.join(sp.inbox_dir, fn))
        and not os.path.islink(os.path.join(sp.inbox_dir, fn))
        and _claim_state(sp, fn[:-3]).get("state") != "accepted"
    ]


# --- Mechanical upkeep (`labmemo check --tidy`) -----------------------------------------------------
def tidy_workspace(
    ws: Workspace, db: MemoDB, *, today: str | None = None, space: str | None = None
) -> dict[str, Any]:
    """Tidy the active vault, the vault ``space``, or with ``all`` every visible vault.

    A project or shelf that cannot be tidied is left as it is and listed in ``skipped``.
    """
    dt = today or today_iso()
    rotated_logs: list[str] = []
    trimmed_tracks: list[str] = []
    extracted_docs: list[str] = []
    skipped: list[str] = []
    shelf_failures: list[str] = []

    for sp in ws.visible_spaces(space or ws.active_space):
        for proj in sp.projects.values():
            if not os.path.isdir(proj.root) or ws.is_excluded(proj.root) or ws.is_hidden_for_caller(proj.root):
                continue
            log_p, tr_p = os.path.join(proj.root, "LOG.md"), proj.status_path
            try:
                with _project_lock(ws, sp, proj, log_p, os.path.join(proj.root, "log"), tr_p):
                    if os.path.isfile(log_p):
                        rotated_logs.extend(_rotate_project_log(ws, sp, proj, log_p, dt[:7]))
                    if os.path.isfile(tr_p) and os.path.getsize(tr_p) > 8192:
                        if _trim_track_to_8kb(proj, tr_p, log_p, dt, shared=sp.shared):
                            trimmed_tracks.append(tr_p)
            except (OSError, ValueError) as exc:
                skipped.append(f"Project '{proj.qualified}' was not tidied: {exc}")

        for shelf in sp.bookshelves:
            if os.path.isdir(shelf):
                try:
                    extracted_docs.extend(
                        extract_shelf_directory(
                            shelf, shared=sp.shared, allow=lambda p, s=sp: ws.may_index(s, p), failures=shelf_failures
                        )
                    )
                except (OSError, ValueError) as exc:
                    skipped.append(f"Bookshelf {shelf} was not tidied: {exc}")

    pruned_dbs = prune_stale_dbs(ws)
    pruned_sessions = _prune_session_files(ws.state_dir, max_age_days=30)
    db.refresh(space=space)
    return {
        "rotated_logs": rotated_logs,
        "trimmed_tracks": trimmed_tracks,
        "extracted_docs": extracted_docs,
        "shelf_failures": shelf_failures,
        "pruned_sqlite": pruned_dbs,
        "pruned_sessions": pruned_sessions,
        "skipped": skipped,
    }


def _fenced_lines(lines: list[str]) -> set[int]:
    """Indices of the lines of closed code fences. A fence that is never closed counts as plain text."""
    fenced: set[int] = set()
    i = 0
    while i < len(lines):
        end = i
        if m := re.match(r"\s*(`{3,}(?=[^`]*$)|~{3,})", lines[i]):
            closing = re.compile(rf"\s*{m.group(1)[0]}{{{len(m.group(1))},}}\s*")
            end = next((k for k in range(i + 1, len(lines)) if closing.fullmatch(lines[k])), i)
            if end > i:
                fenced.update(range(i, end + 1))
        i = end + 1
    return fenced


def _rotate_project_log(ws: Workspace, sp: Space, proj: ProjectSpec, log_path: str, cur_month: str) -> list[str]:
    """Move the dated entries of earlier months to ``log/YYYY-MM.md``; sections without a date stay in place."""
    lines = _split_lines(_read_for_update(log_path))
    fenced = _fenced_lines(lines)
    heads = [i for i, ln in enumerate(lines) if i not in fenced and H2_RE.match(ln)]
    header = lines[: heads[0]] if heads else lines

    keep: list[list[str]] = []
    by_month: dict[str, list[list[str]]] = {}
    for start, end in zip(heads, [*heads[1:], len(lines)]):
        dated = LOG_H2_RE.match(lines[start])
        if dated and dated.group(1)[:7] < cur_month:
            by_month.setdefault(dated.group(1)[:7], []).append(lines[start:end])
        else:
            keep.append(lines[start:end])
    if not by_month:
        return []

    month_files = {ym: os.path.join(proj.root, "log", f"{ym}.md") for ym in sorted(by_month)}
    _require_own(ws, sp, *month_files.values(), home=proj.root)
    month_texts = {ym: _read_for_update(mp).strip() for ym, mp in month_files.items()}
    _ensure_log_dir(proj.root, shared=sp.shared)
    written: list[str] = []
    for ym, mp in month_files.items():
        existing = month_texts[ym]
        # An entry that an interrupted rotation already copied is not added again
        chunks = ["\n".join(b).rstrip() for b in by_month[ym]]
        chunks = [c for c in chunks if not _contains_lines(existing, _split_lines(c))]
        if chunks:
            _write_record(mp, "\n\n".join([existing or f"# {ym}", *chunks]) + "\n", shared=sp.shared)
        written.append(mp)

    head_str = "\n".join(header).rstrip() or "# Log"
    rem_str = "\n\n".join("\n".join(b).rstrip() for b in keep)
    new_log = (head_str + ("\n\n" + rem_str if rem_str else "")).rstrip() + "\n"
    _write_record(log_path, new_log, shared=sp.shared)
    return written


_DATE_TOKEN_RE = re.compile(r"(?<!\d)(20\d{2})-?(0[1-9]|1[0-2])-?(0[1-9]|[12]\d|3[01])(?!\d)")
_REFERENCE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_-])(?:D-\d{8}-[A-Za-z0-9_-]+|D\d+|S\d+|\d{8}_[A-Za-z0-9_-]+)")


def _bullet_date(text: str) -> str:
    """Return the date of a state bullet as ``YYYYMMDD``: a leading date, else the latest one it mentions, else ""."""
    lead = _DATE_TOKEN_RE.match(text[2:].lstrip("*_([ "))
    if lead:
        return "".join(lead.groups())
    return max(("".join(m) for m in _DATE_TOKEN_RE.findall(text)), default="")


def _archive_order(texts: list[str]) -> list[int]:
    """Return indices of state bullets in the order they are archived; the newest bullet is left out.

    Dated bullets go first, from the oldest. Undated ones follow, from the bottom of the section.
    """
    dates = [_bullet_date(t) for t in texts]
    dated = [k for k, d in enumerate(dates) if d]
    undated = [k for k, d in enumerate(dates) if not d][::-1]
    if not dated:
        return undated[:-1]
    newest_on_top = dates[dated[0]] >= dates[dated[-1]]
    dated.sort(key=lambda k: (dates[k], -k if newest_on_top else k))
    return dated[:-1] + undated


def _trim_track_to_8kb(proj: ProjectSpec, track_path: str, log_path: str, dt: str, *, shared: bool) -> bool:
    raw = _read_for_update(track_path)
    lines = _split_lines(raw)
    s_start, s_end = _find_h2_bounds(lines, STATE_HEAD_RE)
    if s_start < 0:
        return False
    open_work = [ln for start, end in _all_h2_bounds(lines, TODO_HEAD_RE) for ln in lines[start:end]]
    todo_refs = set(_REFERENCE_TOKEN_RE.findall("\n".join(open_work)))

    bullets: list[tuple[int, int, str]] = []
    i = s_start + 1
    while i < s_end:
        if lines[i].startswith(("- ", "* ")):
            j = i + 1
            while j < s_end and lines[j].startswith(("  ", "\t")):
                j += 1
            bullets.append((i, j, "\n".join(lines[i:j])))
            i = j
        else:
            i += 1
    if len(bullets) <= 2:
        return False

    cur_bytes = len(raw.encode("utf-8"))
    to_remove: list[tuple[int, int, str]] = []
    for k in _archive_order([b[2] for b in bullets]):
        if cur_bytes <= 8192:
            break
        btxt = bullets[k][2]
        if todo_refs.intersection(_REFERENCE_TOKEN_RE.findall(btxt)):
            continue
        to_remove.append(bullets[k])
        cur_bytes -= len(btxt.encode("utf-8")) + 1

    if not to_remove:
        return False
    to_remove.sort()
    for s_i, e_i, _ in reversed(to_remove):
        del lines[s_i:e_i]
    log_cur = _read_for_update(log_path)
    moved_lines = _split_lines("\n".join(f"- {b[2:].strip()}" for _, _, b in to_remove))
    log_sec = [f"## {dt} Archived state from AGENTS.md", *moved_lines]
    if not _contains_lines(log_cur, log_sec):
        new_log = _prepend_log_entry(log_cur, log_sec, default_header=f"# {proj.name} — Log")
        _write_record(log_path, new_log, shared=shared)
    _write_record(track_path, "\n".join(lines).rstrip() + "\n", shared=shared)
    return True


_SESSION_NAME_RE = re.compile(r"(?:claude|codex|agy)-.+-[0-9a-f]{12}\.json")


def _prune_session_files(state_dir: str, max_age_days: int = 30) -> list[str]:
    """Delete idle hook session files with their lock files, and old lock files whose session file is gone."""
    sess_dir = os.path.join(state_dir, "sessions")
    if not os.path.isdir(sess_dir):
        return []
    cutoff = time.time() - max_age_days * 86400
    removed: list[str] = []
    try:
        names = sorted(os.listdir(sess_dir))
    except OSError:
        return removed
    for fn in names:
        fp = os.path.join(sess_dir, fn)
        with contextlib.suppress(OSError):
            if os.path.getmtime(fp) >= cutoff:
                continue
            if _is_session_state(fp):
                os.unlink(fp)
                removed.append(fp)
                os.unlink(os.path.join(sess_dir, f".{fn}.lock"))
            elif fn.startswith(".") and fn.endswith(".lock"):
                owner = fn[1 : -len(".lock")]
                if _SESSION_NAME_RE.fullmatch(owner) and not os.path.exists(os.path.join(sess_dir, owner)):
                    os.unlink(fp)
    return removed


def _is_session_state(path: str) -> bool:
    """Whether ``path`` is a session file of the labmemo hook: one with ``buckets``, or a flat one of earlier versions."""
    if not path.endswith(".json") or not os.path.isfile(path):
        return False
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    if _SESSION_NAME_RE.fullmatch(os.path.basename(path)) and isinstance(data.get("buckets"), dict):
        return True
    return {"shown_projects", "shown_rules"} <= data.keys()


def _all_h2_bounds(lines: list[str], heading_re: re.Pattern[str]) -> list[tuple[int, int]]:
    """Return ``(heading line, end)`` of every section whose heading matches, in file order."""
    heads = [(i, m.group(1).strip()) for i, ln in enumerate(lines) if (m := H2_RE.match(ln))]
    ends = [i for i, _ in heads[1:]] + [len(lines)]
    return [(i, end) for (i, head), end in zip(heads, ends) if heading_re.match(head)]


def _find_h2_bounds(lines: list[str], heading_re: re.Pattern[str]) -> tuple[int, int]:
    return next(iter(_all_h2_bounds(lines, heading_re)), (-1, -1))


def _insert_under_topic(
    lines: list[str],
    entry_lines: list[str],
    *,
    topic: str,
    default_topic: str,
) -> list[str]:
    out = list(lines)
    h2_positions = [(i, H2_RE.match(l).group(1).strip()) for i, l in enumerate(out) if H2_RE.match(l)]
    non_rej = [(i, h) for i, h in h2_positions if not REJECT_HEAD_RE.match(h)]

    target_idx = -1
    if topic:
        target_idx = next((i for i, h in non_rej if normalize(h) == normalize(topic)), -1)
        if target_idx < 0:
            rej_i, _ = _find_h2_bounds(out, REJECT_HEAD_RE)
            ins = rej_i if rej_i >= 0 else len(out)
            block = ["", f"## {topic.strip()}", *entry_lines, ""] if ins > 0 else [f"## {topic.strip()}", *entry_lines]
            out[ins:ins] = block
            return out
    elif non_rej:
        target_idx = non_rej[0][0]
    else:
        rej_i, _ = _find_h2_bounds(out, REJECT_HEAD_RE)
        ins = rej_i if rej_i >= 0 else len(out)
        out[ins:ins] = ["", f"## {default_topic}", *entry_lines, ""]
        return out

    end = target_idx + 1
    while end < len(out) and not H2_RE.match(out[end]):
        end += 1
    while end > target_idx + 1 and not out[end - 1].strip():
        end -= 1
    out[end:end] = entry_lines
    return out


def _insert_under_rejected(lines: list[str], block: list[str], *, rejected_heading: str) -> list[str]:
    out = list(lines)
    s_i, e_i = _find_h2_bounds(out, REJECT_HEAD_RE)
    if s_i < 0:
        if out and out[-1].strip():
            out.append("")
        out.append(f"## {rejected_heading}")
        out.extend(block)
        return out
    ins = e_i
    while ins > s_i + 1 and not out[ins - 1].strip():
        ins -= 1
    out[ins:ins] = block
    return out


def _contains_lines(text: str, block: list[str]) -> bool:
    """Whether ``block`` occurs in ``text`` as consecutive whole lines (trailing spaces ignored)."""
    lines, wanted = ([x.rstrip() for x in seq] for seq in (_split_lines(text), block))
    return any(lines[i : i + len(wanted)] == wanted for i in range(len(lines) - len(wanted) + 1))


def _prepend_log_entry(cur_text: str, section_lines: list[str], *, default_header: str) -> str:
    if not cur_text.strip():
        return f"{default_header}\n\n" + "\n".join(section_lines) + "\n"
    lines = _split_lines(cur_text)
    first_h2 = next((i for i, l in enumerate(lines) if LOG_H2_RE.match(l) or H2_RE.match(l)), len(lines))
    head = "\n".join(lines[:first_h2]).rstrip() or default_header
    rest = "\n".join(lines[first_h2:]).strip()
    body = "\n".join(section_lines)
    return f"{head}\n\n{body}\n\n{rest}\n" if rest else f"{head}\n\n{body}\n"


def with_index(lines: list[str], force: bool = False) -> list[str]:
    """Legacy no-op compatibility helper for DECISIONS.md fixtures."""
    return list(lines)
