"""Atomic Markdown writers, 2-mode `inbox/` & `--direct` promotion, 5-type bookshelf filing, and `check --tidy`."""

from __future__ import annotations

from datetime import datetime
import json
import os
import re
import shutil
import time
from typing import Any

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
)
from .db import MemoDB, prune_stale_dbs
from .parse import (
    DECISION_LINE_RE,
    H2_RE,
    IND_ATTR_RE,
    LOG_H2_RE,
    REJECT_HEAD_RE,
    STATE_HEAD_RE,
    TODO_HEAD_RE,
    normalize_rule_target,
)
from .shelf import (
    EXTRACTABLE_EXTS,
    SHELF_META_NAMES,
    SHELF_TYPES,
    extract_document_text,
    extract_shelf_directory,
    normalize_shelf_type,
)
from .text import normalize, short_hash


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


def _next_sequential_d(*texts: str) -> int:
    best = 0
    for txt in texts:
        for line in txt.splitlines():
            m = re.match(r"^(?:-\s+)?D(\d+)\b", line.strip())
            if m:
                best = max(best, int(m.group(1)))
    return best + 1


def _extract_entry_span(lines: list[str], target_did: str) -> tuple[int, int] | None:
    pat = re.compile(rf"^(?:-\s+)?{re.escape(target_did)}\s+\d{{4}}-\d{{2}}-\d{{2}}\b")
    for idx, ln in enumerate(lines):
        if pat.match(ln.strip()):
            end = idx + 1
            while end < len(lines):
                nxt = lines[end]
                if not nxt.strip():
                    break
                if IND_ATTR_RE.match(nxt) or (nxt.startswith(("  ", "\t")) and not DECISION_LINE_RE.match(nxt.strip())):
                    end += 1
                else:
                    break
            return idx, end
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
    for fpath, content in templates.items():
        if not os.path.exists(fpath):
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
        proj = self.ws.resolve_project(project, space=space)
        sp = self.ws.spaces[proj.space]
        return sp, proj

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
        evidence_1 = _one_line(evidence)
        reopen_1 = _one_line(reopen_when)
        if not summary_1:
            raise WriteError("Decision summary cannot be empty")
        if not quote_1 and not by_agent:
            raise WriteError("Provide the user's words as quote or pass --by-agent for an agent choice")

        rep_ids = [x.strip() for x in (replaces or ()) if x.strip()]
        cor_ids = [x.strip() for x in (corrects or ()) if x.strip()]
        dep_ids = [x.strip() for x in (depends or ()) if x.strip()]

        # Shared/team vaults default to collision-free distributed Git IDs (`D-YYYYMMDD-user-hash`)
        use_git_id = False if sequential_id else (bool(git_id) if git_id is not None else sp.shared)

        check_blob = "\n".join([summary_1, quote_1, title_1, evidence_1, reopen_1, *rep_ids, *cor_ids, *dep_ids])
        self.ws.check_shared_write(sp, check_blob)

        dec_path = os.path.join(proj.root, "DECISIONS.md")
        arch_path = os.path.join(proj.root, "log", "decisions_replaced.md")
        dt = self.today()
        recorder = author_override.strip() or self.ws.user

        with locked_dir(proj.root, shared=sp.shared):
            cur_text = _read_text(dec_path)
            arch_text = _read_text(arch_path)
            if not cur_text:
                cur_text = f"# {proj.name} — {L['decisions_title']}\n\n## {L['default_topic']}\n"

            if use_git_id:
                seed = short_hash(f"{dt}:{recorder}:{summary_1}:{time.time_ns()}", 4)
                safe_u = re.sub(r"[^A-Za-z0-9_-]", "", recorder)[:12] or "user"
                local_did = f"D-{dt.replace('-', '')}-{safe_u}-{seed}"
            else:
                num = _next_sequential_d(cur_text, arch_text)
                local_did = f"D{num}"

            lines = cur_text.splitlines()
            moved_blocks: list[str] = []
            for target_old in [*rep_ids, *cor_ids]:
                short_old = target_old.split(":")[-1]
                span = _extract_entry_span(lines, short_old)
                if span is None:
                    raise WriteError(f"{short_old} was not found as an active decision in {dec_path}")
                s_i, e_i = span
                moved_blocks.append("\n".join(lines[s_i:e_i]))
                del lines[s_i:e_i]

            head_prefix = f"[{title_1}] " if title_1 else ""
            attr_tail = "(agent)" if by_agent and not quote_1 else f'"{quote_1}"'
            entry_lines = [f"{local_did} {dt} · {head_prefix}{summary_1} · {attr_tail}"]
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
            if promoted_from:
                entry_lines.append(f"  - promoted_from: {promoted_from}")
            if recorder:
                entry_lines.append(f"  - by: {recorder}")

            lines = _insert_under_topic(lines, entry_lines, topic=topic, default_topic=L["default_topic"])
            atomic_write(dec_path, "\n".join(lines).rstrip() + "\n", shared=sp.shared)

            if moved_blocks:
                arch_out = (arch_text.rstrip() + "\n\n" if arch_text.strip() else f"# {proj.name} — Replaced\n\n")
                arch_out += "\n".join(moved_blocks) + "\n"
                atomic_write(arch_path, arch_out, shared=sp.shared)

        full_id = f"{proj.qualified}:{local_did}"
        if keywords:
            self._append_keywords(sp, full_id, keywords)

        self.db.refresh(space=sp.name)
        self.db.refresh()
        impacted: list[dict[str, Any]] = []
        for old_id in [*rep_ids, *cor_ids]:
            q_old = old_id if ":" in old_id else f"{proj.qualified}:{old_id}"
            for dep in self.db.refs_of(q_old)["active_impact"]:
                if dep["id"] != full_id and all(x["id"] != dep["id"] for x in impacted):
                    impacted.append(dep)

        related = [
            r for r in self.db.search(f"{title_1} {summary_1}", kind="decision", limit=5) if r["id"] != full_id
        ][:4]

        return {
            "id": full_id,
            "path": dec_path,
            "entry": "\n".join(entry_lines),
            "archived": moved_blocks,
            "impacted": impacted,
            "related": related,
        }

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
        self.ws.check_shared_write(sp, f"{prop_1}\n{reas_1}\n{reop_1}")

        dec_path = os.path.join(proj.root, "DECISIONS.md")
        dt = self.today()
        block = [f"× {dt} · {prop_1} · {reas_1}"]
        if reop_1:
            block.append(f"  - reopen_when: {reop_1}")
        if self.ws.user:
            block.append(f"  - by: {self.ws.user}")

        with locked_dir(proj.root, shared=sp.shared):
            cur_text = _read_text(dec_path) or f"# {proj.name} — {L['decisions_title']}\n"
            lines = _insert_under_rejected(cur_text.splitlines(), block, rejected_heading=L["rejected"])
            atomic_write(dec_path, "\n".join(lines).rstrip() + "\n", shared=sp.shared)

        self.db.refresh(space=sp.name)
        return {"project": proj.qualified, "path": dec_path, "entry": "\n".join(block)}

    def retract(self, project: str, did: str, reason: str, *, space: str | None = None) -> dict[str, Any]:
        sp, proj = self._target_for_project(project, space=space)
        short_did = did.strip().split(":")[-1]
        reas_1 = _one_line(reason)
        if not short_did or not reas_1:
            raise WriteError("Both decision ID and reason are required for `record retract`")
        self.ws.check_shared_write(sp, reas_1)

        dec_path = os.path.join(proj.root, "DECISIONS.md")
        arch_path = os.path.join(proj.root, "log", "decisions_replaced.md")
        dt = self.today()

        with locked_dir(proj.root, shared=sp.shared):
            lines = _read_text(dec_path).splitlines()
            span = _extract_entry_span(lines, short_did)
            if span is None:
                raise WriteError(f"{short_did} was not found in {dec_path}")
            s_i, e_i = span
            entry = list(lines[s_i:e_i])
            entry[0] = f"{entry[0]} [retracted {dt}: {reas_1}]"
            entry.append("  - status: retracted")
            del lines[s_i:e_i]
            atomic_write(dec_path, "\n".join(lines).rstrip() + "\n", shared=sp.shared)

            arch_text = _read_text(arch_path)
            arch_out = (arch_text.rstrip() + "\n\n" if arch_text.strip() else f"# {proj.name} — Replaced\n\n")
            arch_out += "\n".join(entry) + "\n"
            atomic_write(arch_path, arch_out, shared=sp.shared)

        full_id = f"{proj.qualified}:{short_did}"
        self.db.refresh(space=sp.name)
        self.db.refresh()
        impacted = self.db.refs_of(full_id)["active_impact"]
        return {"id": full_id, "path": arch_path, "retracted": "\n".join(entry), "impacted": impacted}

    # --- LOG.md, AGENTS.md, Notes & 5-type Bookshelf ------------------------------------------------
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

        with locked_dir(proj.root, shared=sp.shared):
            cur = _read_text(log_path)
            updated = _prepend_log_entry(cur, section_lines, default_header=f"# {proj.name} — {L['log_title']}")
            atomic_write(log_path, updated, shared=sp.shared)

        self.db.refresh(space=sp.name)
        return {"project": proj.qualified, "path": log_path, "entry": "\n".join(section_lines)}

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
                rel_p, abs_p, _ = normalize_rule_target(rt, proj.root, sp.root)
                if is_within(abs_p, proj.root):
                    rel_targets.append(rel_p or ".")
                elif is_within(abs_p, sp.root):
                    rel_targets.append(os.path.relpath(abs_p, sp.root).replace(os.sep, "/"))
                else:
                    rel_targets.append(rt)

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

        with locked_dir(proj.root, shared=sp.shared):
            raw = _read_text(track_path)
            if not raw:
                raise WriteError(f"Project status file does not exist: {track_path}")
            lines = raw.splitlines()
            sec_start, sec_end = _find_h2_bounds(lines, TODO_HEAD_RE)
            if sec_start < 0:
                raise WriteError(f"Open-work section not found in {track_path}")

            pat = re.compile(rf"^{item_number}\.\s+(.+)$")
            hit_idx = -1
            for k in range(sec_start + 1, sec_end):
                if pat.match(lines[k].strip()):
                    if hit_idx >= 0:
                        raise WriteError(f"Ambiguous item #{item_number} in {track_path}")
                    hit_idx = k
            if hit_idx < 0:
                raise WriteError(f"Item #{item_number} not found in {track_path}")

            end_idx = hit_idx + 1
            while end_idx < sec_end and lines[end_idx].startswith(("  ", "\t")):
                end_idx += 1
            moved = [ln.strip() for ln in lines[hit_idx:end_idx] if ln.strip()]
            del lines[hit_idx:end_idx]

            log_cur = _read_text(log_path)
            log_sec = [f"## {dt} {L['done_prefix']}#{item_number}", *[f"- {m}" for m in moved]]
            atomic_write(
                log_path,
                _prepend_log_entry(log_cur, log_sec, default_header=f"# {proj.name} — {L['log_title']}"),
                shared=sp.shared,
            )
            atomic_write(track_path, "\n".join(lines).rstrip() + "\n", shared=sp.shared)

        self.db.refresh(space=sp.name)
        return {"project": proj.qualified, "track": track_path, "log": log_path, "moved": moved}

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
        sp = self.ws.spaces[sp_name]

        t1 = _one_line(title)
        b_clean = (body or "").strip()
        if not t1:
            raise WriteError("Note title cannot be empty")
        self.ws.check_shared_write(sp, f"{t1}\n{b_clean}\n{on}")

        kdir = sp.default_knowledge_dir
        makedirs_for(kdir, shared=sp.shared)
        dt = self.today()
        digest = short_hash(f"{dt}:{t1}:{b_clean}", 6)
        fname = f"{kind}-{dt.replace('-', '')}-{digest}.md"
        fpath = os.path.join(kdir, fname)
        local_id = f"doc:{os.path.splitext(fname)[0]}"
        full_id = f"{sp.name}/{local_id}" if sp.shared else local_id

        fm = [
            "---",
            f"id: {local_id}",
            f"kind: {kind}",
            "status: active",
            f"date: {dt}",
            f"by: {self.ws.user}",
        ]
        if project:
            fm.append(f"project: {project}")
        if on:
            rel_p, _, _ = normalize_rule_target(on, "", sp.root)
            fm.append(f"on: {rel_p}")
        fm.extend(["---", "", f"# {t1}", ""])
        if b_clean:
            fm.append(b_clean)
        content = "\n".join(fm).rstrip() + "\n"

        with locked_dir(kdir, shared=sp.shared):
            atomic_write(fpath, content, shared=sp.shared)

        self.db.refresh(space=sp.name)
        return {"id": full_id, "path": fpath, "title": t1}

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

        stem = os.path.splitext(os.path.basename(src_abs))[0]
        clean_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", (slug.strip() or stem)).strip("_")[:48] or "doc"
        doc_title = _one_line(title) or stem
        sum_body = (summary or "").strip()

        shelf_root = sp.default_bookshelf_dir
        if shelf_root not in sp.bookshelves:
            sp.bookshelves.append(shelf_root)
        item_dir = os.path.join(shelf_root, doc_type, clean_slug)
        dt = self.today()

        ext_ptr = ""
        if external_only:
            ext_ptr = os.path.relpath(src_abs, item_dir).replace(os.sep, "/") if is_within(src_abs, sp.root) else src_abs

        self.ws.check_shared_write(sp, f"{doc_title}\n{sum_body}")
        makedirs_for(item_dir, shared=sp.shared)

        with locked_dir(item_dir, shared=sp.shared):
            copied_dst = ""
            if not external_only:
                copied_dst = os.path.join(item_dir, os.path.basename(src_abs))
                if os.path.realpath(src_abs) != os.path.realpath(copied_dst):
                    shutil.copy2(src_abs, copied_dst)
                    if sp.shared:
                        try:
                            os.chmod(copied_dst, 0o664)
                        except OSError:
                            pass

            fm = [
                "---",
                f"type: {doc_type}",
                f"date: {dt}",
                f"by: {self.ws.user}",
            ]
            if ext_ptr:
                fm.append(f"source_path: {ext_ptr}")
            fm.extend(["---", "", f"# {doc_title}", ""])
            if sum_body:
                fm.append(sum_body)
            summary_md = os.path.join(item_dir, "SUMMARY.md")
            atomic_write(summary_md, "\n".join(fm).rstrip() + "\n", shared=sp.shared)

            extracted_txt = extract_document_text(src_abs)
            pages_file = ""
            if extracted_txt:
                pdir = os.path.join(item_dir, ".pages")
                makedirs_for(pdir, shared=sp.shared)
                pages_file = os.path.join(pdir, f"{stem}.txt")
                atomic_write(pages_file, extracted_txt.rstrip() + "\n", shared=sp.shared)

        rel_slug = f"{doc_type}/{clean_slug}"
        rid = f"{sp.name}/{doc_type}:{rel_slug}" if sp.shared else f"{doc_type}:{rel_slug}"
        self.db.refresh(space=sp.name)
        return {
            "id": rid,
            "type": doc_type,
            "summary_path": summary_md,
            "copied_file": copied_dst,
            "extracted_text": pages_file,
            "external_only": external_only,
        }

    # --- 2-Mode Promotion: Proposal (`inbox/`) + Admin `--accept` + `--direct` ----------------------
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
        - Always dry-run unless `apply=True`.
        """
        if to_space not in self.ws.shared_spaces:
            raise WriteError(
                f"Target space {to_space!r} is not a mounted shared vault "
                f"(mounted: {', '.join(self.ws.shared_spaces) or 'none'})"
            )
        dest_sp = self.ws.shared_spaces[to_space]
        if self.ws.spaces[self.ws.active_space].isolated and self.ws.active_space != dest_sp.name:
            raise ConfigError(
                f"Clearance boundary: active vault '{self.ws.active_space}' is isolated and cannot promote to '{dest_sp.name}'"
            )
        self.db.refresh()

        payload = self._build_promotion_payload(target, dest_sp, to_project=to_project)
        payload["applied"] = apply
        payload["delivery"] = "direct" if direct else "proposal"

        if not apply:
            return payload

        if direct:
            return self._apply_promotion_payload(dest_sp, payload)

        # Proposal mode: deposit self-contained JSON+Markdown bundle into `<shared>/inbox/` (`03775` sticky)
        inbox_d = dest_sp.inbox_dir
        makedirs_for(inbox_d, shared=True, sticky=True)
        dt = self.today().replace("-", "")
        safe_u = re.sub(r"[^A-Za-z0-9_-]", "", self.ws.user)[:12] or "user"
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", payload.get("slug") or "item").strip("-")[:28] or "item"
        prop_id = f"{dt}_{safe_u}_{slug}_{short_hash(json.dumps(payload, sort_keys=True), 4)}"
        prop_path = os.path.join(inbox_d, f"{prop_id}.md")

        bundle_doc = "\n".join(
            [
                "---",
                f"proposal_id: {prop_id}",
                f"mode: {payload['mode']}",
                f"target_space: {dest_sp.name}",
                f"target_project: {payload.get('target_project_short', '')}",
                f"source_id: {payload.get('source_id') or payload.get('source_project', '')}",
                f"by: {self.ws.user}",
                f"date: {self.today()}",
                "---",
                "",
                f"# Promotion Proposal: {payload.get('title', prop_id)}",
                "",
                payload.get("preview", ""),
                "",
                "<!-- LABMEMO_PROPOSAL_JSON",
                json.dumps(payload, ensure_ascii=False, indent=2),
                "-->",
            ]
        )
        with locked_dir(inbox_d, lock_name=".inbox.lock", shared=True):
            atomic_write(prop_path, bundle_doc + "\n", shared=True)

        return {
            **payload,
            "proposal_id": prop_id,
            "proposal_path": prop_path,
        }

    def list_proposals(self, to_space: str) -> list[dict[str, Any]]:
        if to_space not in self.ws.shared_spaces:
            raise WriteError(f"Unknown shared vault: {to_space!r}")
        inbox_d = self.ws.shared_spaces[to_space].inbox_dir
        if not os.path.isdir(inbox_d):
            return []
        items: list[dict[str, Any]] = []
        for fn in sorted(os.listdir(inbox_d)):
            if not fn.endswith(".md"):
                continue
            fp = os.path.join(inbox_d, fn)
            data = _parse_proposal_bundle(fp)
            if data is not None:
                items.append(
                    {
                        "proposal_id": data.get("proposal_id") or os.path.splitext(fn)[0],
                        "mode": data.get("mode", ""),
                        "source": data.get("source_id") or data.get("source_project", ""),
                        "by": data.get("by", ""),
                        "date": data.get("date", ""),
                        "title": data.get("title", ""),
                        "path": fp,
                    }
                )
        return items

    def accept_proposal(self, to_space: str, proposal_ref: str, *, apply: bool = False) -> dict[str, Any]:
        """Preview or accept a pending `inbox/` proposal into the canonical shared Vault."""
        if to_space not in self.ws.shared_spaces:
            raise WriteError(f"Unknown shared vault: {to_space!r}")
        dest_sp = self.ws.shared_spaces[to_space]
        inbox_d = dest_sp.inbox_dir
        cand_paths = [
            expand(proposal_ref),
            os.path.join(inbox_d, proposal_ref),
            os.path.join(inbox_d, f"{proposal_ref}.md"),
        ]
        prop_path = next((p for p in cand_paths if os.path.isfile(p)), "")
        if not prop_path:
            raise WriteError(f"Proposal not found in {inbox_d}: {proposal_ref!r}")
        payload = _parse_proposal_bundle(prop_path)
        if payload is None:
            raise WriteError(f"Invalid proposal bundle format: {prop_path}")

        if not apply:
            return {**payload, "applied": False, "delivery": "accept", "proposal_path": prop_path}

        applied_res = self._apply_promotion_payload(dest_sp, payload)
        acc_dir = os.path.join(inbox_d, "accepted")
        makedirs_for(acc_dir, shared=True)
        archived_prop = os.path.join(acc_dir, os.path.basename(prop_path))
        os.replace(prop_path, archived_prop)
        return {**applied_res, "delivery": "accept", "accepted_proposal": archived_prop}

    def _build_promotion_payload(self, target: str, dest_sp: Space, *, to_project: str = "") -> dict[str, Any]:
        if not target or not target.strip():
            raise WriteError("Specify a personal record ID or project name to promote")

        # Case 1: Promoting an entire personal project
        if target in self.ws.personal.projects or (os.path.isdir(expand(target)) and expand(target) in {p.root for p in self.ws.personal.projects.values()}):
            src_proj = self.ws.resolve_project(target, space="personal")
            new_name = to_project or src_proj.name
            dest_root = os.path.join(dest_sp.root, new_name)
            file_blobs: dict[str, str] = {}
            for rel_fn in ("AGENTS.md", "DECISIONS.md", "LOG.md"):
                src_f = os.path.join(src_proj.root, rel_fn)
                if os.path.isfile(src_f):
                    txt = _read_text(src_f)
                    for prefix in (os.path.realpath(src_proj.root), src_proj.root):
                        txt = txt.replace(prefix.rstrip(os.sep) + os.sep, "")
                        txt = txt.replace(prefix, ".")
                    self.ws.check_shared_write(dest_sp, txt, source_space="personal")
                    file_blobs[rel_fn] = txt

            return {
                "mode": "project",
                "slug": new_name,
                "title": f"Project {new_name}",
                "by": self.ws.user,
                "date": self.today(),
                "source_project": src_proj.name,
                "target_space": dest_sp.name,
                "target_project": f"{dest_sp.name}/{new_name}",
                "target_project_short": new_name,
                "target_dir": dest_root,
                "files": [os.path.join(dest_root, fn) for fn in file_blobs],
                "file_blobs": file_blobs,
                "preview": f"Promote project '{src_proj.name}' ({', '.join(file_blobs)}) -> {dest_root}",
            }

        # Case 2: Individual record (decision, note/knowhow/rule, or bookshelf item)
        rec = self.db.get_record(target, space="all")
        if rec is None:
            raise WriteError(f"Record or personal project not found: {target!r}")
        if rec["space"] == dest_sp.name:
            raise WriteError(f"{rec['id']} already belongs to shared vault '{dest_sp.name}'")

        self.ws.check_shared_write(dest_sp, "", source_space=rec["space"])
        src_proj_spec = self.ws.personal.projects.get(rec["project"]) if rec["project"] else None
        clean_body = rec["body"]
        clean_ev = rec.get("evidence") or ""
        if src_proj_spec:
            for prefix in (os.path.realpath(src_proj_spec.root), src_proj_spec.root):
                clean_body = clean_body.replace(prefix.rstrip(os.sep) + os.sep, "")
                clean_ev = clean_ev.replace(prefix.rstrip(os.sep) + os.sep, "")

        self.ws.check_shared_write(dest_sp, f"{rec['title']}\n{clean_body}\n{clean_ev}", source_space=rec["space"])

        if rec["kind"] == "decision" and (to_project or rec["project"] in dest_sp.projects):
            dest_pname = to_project or rec["project"]
            if dest_pname not in dest_sp.projects:
                raise WriteError(
                    f"Shared vault '{dest_sp.name}' has no project '{dest_pname}' "
                    f"(pass `--project <shared_project>` or promote the project first)"
                )
            dest_proj = dest_sp.projects[dest_pname]
            dec_path = os.path.join(dest_proj.root, "DECISIONS.md")
            author = rec.get("author") or self.ws.user
            preview_block = (
                f"D-<git-id> {self.today()} · [{rec['title']}] {clean_body}\n"
                f"  - promoted_from: {rec['id']}\n"
                f"  - by: {author}"
            )
            return {
                "mode": "decision",
                "slug": rec["title"],
                "title": rec["title"],
                "by": author,
                "date": self.today(),
                "source_id": rec["id"],
                "target_space": dest_sp.name,
                "target_project_short": dest_pname,
                "target_path": dec_path,
                "clean_body": clean_body,
                "clean_evidence": clean_ev,
                "reopen_when": rec.get("reopen_when") or "",
                "preview": preview_block,
            }

        if os.path.isfile(rec["path"]) and os.path.basename(rec["path"]) in SHELF_META_NAMES:
            src_item_dir = os.path.dirname(rec["path"])
            meta_name = os.path.basename(rec["path"])
            item_slug = os.path.basename(src_item_dir.rstrip(os.sep)) or "doc"
            meta_text = _read_text(rec["path"])
            pages_blobs: dict[str, str] = {}
            pdir = os.path.join(src_item_dir, ".pages")
            if os.path.isdir(pdir):
                for fn in sorted(os.listdir(pdir)):
                    if fn.endswith(".txt"):
                        pages_blobs[fn] = _read_text(os.path.join(pdir, fn))
            self.ws.check_shared_write(
                dest_sp,
                "\n".join([meta_text, *pages_blobs.values()]),
                source_space=rec["space"],
            )
            binary_files = [
                os.path.join(src_item_dir, fn)
                for fn in sorted(os.listdir(src_item_dir))
                if not fn.startswith(".")
                and fn != meta_name
                and os.path.isfile(os.path.join(src_item_dir, fn))
            ]
            dest_item_dir = os.path.join(dest_sp.default_bookshelf_dir, rec["kind"], item_slug)
            return {
                "mode": "shelf",
                "shelf_type": rec["kind"],
                "slug": item_slug,
                "title": rec["title"],
                "by": rec.get("author") or self.ws.user,
                "date": self.today(),
                "source_id": rec["id"],
                "target_space": dest_sp.name,
                "target_dir": dest_item_dir,
                "meta_name": meta_name,
                "meta_text": meta_text,
                "pages_blobs": pages_blobs,
                "binary_files": binary_files,
                "preview": f"Promote [{rec['kind']}] '{rec['title']}' -> {dest_item_dir}",
            }

        note_kind = rec["kind"] if rec["kind"] in ("knowhow", "rule", "note") else "knowhow"
        kdir = dest_sp.default_knowledge_dir
        preview_body = f"{clean_body}\n\nPromoted from `{rec['id']}`."
        return {
            "mode": "knowledge",
            "note_kind": note_kind,
            "slug": rec["title"],
            "title": rec["title"],
            "by": rec.get("author") or self.ws.user,
            "date": self.today(),
            "source_id": rec["id"],
            "target_space": dest_sp.name,
            "target_project_short": to_project,
            "target_dir": kdir,
            "clean_body": preview_body,
            "preview": f"# {rec['title']}\n\n{preview_body}",
        }

    def _apply_promotion_payload(self, dest_sp: Space, payload: dict[str, Any]) -> dict[str, Any]:
        mode = payload["mode"]
        if mode == "project":
            new_name = payload["target_project_short"]
            dest_root = os.path.join(dest_sp.root, new_name)
            file_blobs: dict[str, str] = payload["file_blobs"]
            if os.path.exists(dest_root) and any(os.path.exists(os.path.join(dest_root, fn)) for fn in file_blobs):
                raise WriteError(f"Destination {dest_root} already contains project record files")
            makedirs_for(dest_root, shared=True)
            with locked_dir(dest_root, shared=True):
                for rel_fn, txt in file_blobs.items():
                    atomic_write(os.path.join(dest_root, rel_fn), txt, shared=True)
            from .setup import register_project_in_config

            register_project_in_config(dest_sp, new_name, dest_root)
            # Reload dest_sp project spec in memory so immediate queries see it
            dest_sp.projects[new_name] = ProjectSpec(new_name, dest_sp.name, dest_root)
            self.db.refresh(space=dest_sp.name)
            return {**payload, "applied": True}

        if mode == "decision":
            dest_pname = payload["target_project_short"]
            res = self.decide(
                f"{dest_sp.name}/{dest_pname}",
                payload["clean_body"],
                by_agent=True,
                title=payload["title"],
                evidence=payload.get("clean_evidence", ""),
                reopen_when=payload.get("reopen_when", ""),
                promoted_from=payload["source_id"],
                author_override=payload.get("by", ""),
                space=dest_sp.name,
            )
            return {
                **payload,
                "applied": True,
                "promoted_id": res["id"],
                "target_path": res["path"],
                "preview": res["entry"],
            }

        if mode == "shelf":
            stype = payload["shelf_type"]
            islug = payload["slug"]
            shelf_root = dest_sp.default_bookshelf_dir
            if shelf_root not in dest_sp.bookshelves:
                dest_sp.bookshelves.append(shelf_root)
            dest_item_dir = os.path.join(shelf_root, stype, islug)
            makedirs_for(dest_item_dir, shared=True)
            meta_dst = os.path.join(dest_item_dir, payload.get("meta_name") or "SUMMARY.md")
            with locked_dir(dest_item_dir, shared=True):
                atomic_write(meta_dst, payload["meta_text"].rstrip() + "\n", shared=True)
                pblobs: dict[str, str] = payload.get("pages_blobs") or {}
                if pblobs:
                    pdir = os.path.join(dest_item_dir, ".pages")
                    makedirs_for(pdir, shared=True)
                    for fn, txt in pblobs.items():
                        atomic_write(os.path.join(pdir, fn), txt.rstrip() + "\n", shared=True)
                for bsrc in payload.get("binary_files") or ():
                    if os.path.isfile(bsrc):
                        bdst = os.path.join(dest_item_dir, os.path.basename(bsrc))
                        if os.path.realpath(bsrc) != os.path.realpath(bdst):
                            shutil.copy2(bsrc, bdst)
                            try:
                                os.chmod(bdst, 0o664)
                            except OSError:
                                pass
            self.db.refresh(space=dest_sp.name)
            return {
                **payload,
                "applied": True,
                "promoted_id": f"{dest_sp.name}/{stype}:{stype}/{islug}",
                "target_path": meta_dst,
            }

        res_note = self.note(
            payload.get("note_kind", "knowhow"),
            payload["title"],
            payload["clean_body"],
            project=payload.get("target_project_short", ""),
            space=dest_sp.name,
        )
        return {
            **payload,
            "applied": True,
            "promoted_id": res_note["id"],
            "target_path": res_note["path"],
        }

    def _append_keywords(self, sp: Space, rec_id: str, kws: list[str]) -> None:
        cleaned = [_one_line(k) for k in kws if _one_line(k)]
        if not cleaned:
            return
        kw_path = sp.keyword_files[0] if sp.keyword_files else os.path.join(sp.default_knowledge_dir, "keywords.tsv")
        parent = os.path.dirname(kw_path)
        makedirs_for(parent, shared=sp.shared)
        local_id = rec_id[len(sp.name) + 1 :] if sp.shared and rec_id.startswith(f"{sp.name}/") else rec_id
        with locked_dir(parent, lock_name=".keywords.lock", shared=sp.shared):
            cur = _read_text(kw_path)
            lines = cur.splitlines()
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
            atomic_write(kw_path, "\n".join(lines).rstrip() + "\n", shared=sp.shared)


def _parse_proposal_bundle(path: str) -> dict[str, Any] | None:
    txt = _read_text(path)
    m = re.search(r"<!-- LABMEMO_PROPOSAL_JSON\s*(\{.*?\})\s*-->", txt, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(1))
        if isinstance(d, dict):
            m_id = re.search(r"^proposal_id:\s*(.+)$", txt, re.M)
            if m_id:
                d["proposal_id"] = m_id.group(1).strip()
            return d
    except ValueError:
        return None
    return None


# --- Mechanical upkeep (`labmemo check --tidy`) -----------------------------------------------------
def tidy_workspace(ws: Workspace, db: MemoDB, *, today: str | None = None) -> dict[str, Any]:
    cur_month = (today or today_iso())[:7]
    rotated_logs: list[str] = []
    trimmed_tracks: list[str] = []
    extracted_docs: list[str] = []

    for sp in ws.visible_spaces():
        for proj in sp.projects.values():
            if not os.path.isdir(proj.root):
                continue
            with locked_dir(proj.root, shared=sp.shared):
                log_p = os.path.join(proj.root, "LOG.md")
                if os.path.isfile(log_p):
                    rotated_logs.extend(_rotate_project_log(proj.root, log_p, cur_month, shared=sp.shared))
                tr_p = proj.status_path
                if os.path.isfile(tr_p) and os.path.getsize(tr_p) > 8192:
                    if _trim_track_to_8kb(proj, tr_p, log_p, today or today_iso(), shared=sp.shared):
                        trimmed_tracks.append(tr_p)

        for shelf in sp.bookshelves:
            if os.path.isdir(shelf):
                extracted_docs.extend(extract_shelf_directory(shelf, shared=sp.shared))

    pruned_dbs = prune_stale_dbs()
    pruned_sessions = _prune_session_files(ws.state_dir, max_age_days=30)
    db.refresh()
    return {
        "rotated_logs": rotated_logs,
        "trimmed_tracks": trimmed_tracks,
        "extracted_docs": extracted_docs,
        "pruned_sqlite": pruned_dbs,
        "pruned_sessions": pruned_sessions,
    }


def _rotate_project_log(proj_root: str, log_path: str, cur_month: str, *, shared: bool) -> list[str]:
    text = _read_text(log_path)
    lines = text.splitlines()
    header: list[str] = []
    entries: list[tuple[str, list[str]]] = []
    cur_m = ""
    cur_blk: list[str] = []

    for ln in lines:
        mh = LOG_H2_RE.match(ln)
        if mh:
            if cur_m:
                entries.append((cur_m, cur_blk))
            cur_m = mh.group(1)[:7]
            cur_blk = [ln]
        elif cur_m:
            cur_blk.append(ln)
        else:
            header.append(ln)
    if cur_m:
        entries.append((cur_m, cur_blk))

    keep: list[list[str]] = []
    by_month: dict[str, list[list[str]]] = {}
    for ym, blk in entries:
        if ym < cur_month:
            by_month.setdefault(ym, []).append(blk)
        else:
            keep.append(blk)
    if not by_month:
        return []

    written: list[str] = []
    log_dir = os.path.join(proj_root, "log")
    makedirs_for(log_dir, shared=shared)
    for ym, blks in sorted(by_month.items()):
        mp = os.path.join(log_dir, f"{ym}.md")
        existing = _read_text(mp).strip()
        chunk = "\n\n".join("\n".join(b).rstrip() for b in blks)
        new_m = (existing + "\n\n" + chunk if existing else f"# {ym}\n\n{chunk}").rstrip() + "\n"
        atomic_write(mp, new_m, shared=shared)
        written.append(mp)

    head_str = "\n".join(header).rstrip() or "# Log"
    rem_str = "\n\n".join("\n".join(b).rstrip() for b in keep)
    new_log = (head_str + ("\n\n" + rem_str if rem_str else "")).rstrip() + "\n"
    atomic_write(log_path, new_log, shared=shared)
    return written


def _trim_track_to_8kb(proj: ProjectSpec, track_path: str, log_path: str, dt: str, *, shared: bool) -> bool:
    raw = _read_text(track_path)
    lines = raw.splitlines()
    s_start, s_end = _find_h2_bounds(lines, STATE_HEAD_RE)
    t_start, t_end = _find_h2_bounds(lines, TODO_HEAD_RE)
    if s_start < 0:
        return False
    todo_text = "\n".join(lines[t_start:t_end]) if t_start >= 0 else ""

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
    for s_i, e_i, btxt in reversed(bullets[1:]):
        if cur_bytes <= 8192:
            break
        tokens = re.findall(r"(?:D\d+|S\d+|\d{8}_[A-Za-z0-9_-]+)", btxt)
        if any(tok in todo_text for tok in tokens):
            continue
        to_remove.append((s_i, e_i, btxt))
        cur_bytes -= len(btxt.encode("utf-8")) + 1

    if not to_remove:
        return False
    for s_i, e_i, _ in to_remove:
        del lines[s_i:e_i]
    moved_lines = [b.lstrip("-* ").strip() for _, _, b in reversed(to_remove)]
    log_cur = _read_text(log_path)
    log_sec = [f"## {dt} Archived state from AGENTS.md", *[f"- {m}" for m in moved_lines]]
    atomic_write(log_path, _prepend_log_entry(log_cur, log_sec, default_header=f"# {proj.name} — Log"), shared=shared)
    atomic_write(track_path, "\n".join(lines).rstrip() + "\n", shared=shared)
    return True


def _prune_session_files(state_dir: str, max_age_days: int = 30) -> list[str]:
    sess_dir = os.path.join(state_dir, "sessions")
    if not os.path.isdir(sess_dir):
        return []
    cutoff = time.time() - max_age_days * 86400
    removed: list[str] = []
    try:
        for fn in os.listdir(sess_dir):
            fp = os.path.join(sess_dir, fn)
            if os.path.isfile(fp) and os.path.getmtime(fp) < cutoff:
                os.unlink(fp)
                removed.append(fp)
    except OSError:
        pass
    return removed


def _find_h2_bounds(lines: list[str], heading_re: re.Pattern[str]) -> tuple[int, int]:
    for idx, ln in enumerate(lines):
        m = H2_RE.match(ln)
        if m and heading_re.match(m.group(1).strip()):
            end = idx + 1
            while end < len(lines) and not H2_RE.match(lines[end]):
                end += 1
            return idx, end
    return -1, -1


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
        t_low = topic.strip().lower()
        for i, h in non_rej:
            if h.lower() == t_low or t_low in h.lower():
                target_idx = i
                break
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


def _prepend_log_entry(cur_text: str, section_lines: list[str], *, default_header: str) -> str:
    if not cur_text.strip():
        return f"{default_header}\n\n" + "\n".join(section_lines) + "\n"
    lines = cur_text.splitlines()
    first_h2 = next((i for i, l in enumerate(lines) if LOG_H2_RE.match(l) or H2_RE.match(l)), len(lines))
    head = "\n".join(lines[:first_h2]).rstrip() or default_header
    rest = "\n".join(lines[first_h2:]).strip()
    body = "\n".join(section_lines)
    return f"{head}\n\n{body}\n\n{rest}\n" if rest else f"{head}\n\n{body}\n"


def with_index(lines: list[str], force: bool = False) -> list[str]:
    """Legacy no-op compatibility helper for DECISIONS.md fixtures."""
    return list(lines)
