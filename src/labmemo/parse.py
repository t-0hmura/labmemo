"""Canonical bilingual Markdown, bookshelf, keywords, and scene-rule parsers."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
from typing import Iterable

from .config import ProjectSpec, Space, Workspace, expand, is_within
from .shelf import SHELF_META_NAMES, SHELF_TYPES, infer_shelf_type
from .text import normalize, short_hash

DATE_DIR_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:[_-].*)?$")
H1_RE = re.compile(r"^#\s+(.+?)\s*$")
H2_RE = re.compile(r"^##\s+(.+?)\s*$")
H3_RE = re.compile(r"^###\s+(.+?)\s*$")

# Heading classifiers (language-independent: both EN and JA always recognized)
PURPOSE_HEAD_RE = re.compile(r"^(?:purpose(?:\s+and\s+conclusions?)?|objective|目的(?:と結論)?|概要)\b", re.I)
STATE_HEAD_RE = re.compile(r"^(?:state|status|current\s+state|progress|現状)\b", re.I)
TODO_HEAD_RE = re.compile(r"^(?:open\s+work|to-?dos?|next\s+steps?|future\s+work|今後の作業|課題)\b", re.I)
CONSTR_HEAD_RE = re.compile(r"^(?:constraints?|project\s+constraints?|rules?|本\s*project\s*固有の制約|固有の制約|制約)\b", re.I)
REJECT_HEAD_RE = re.compile(r"^(?:rejected|rejections?|却下)\b", re.I)
MUST_HEAD_RE = re.compile(r"^(?:required|must|必須)\b", re.I)

# Decision line: supports sequential D12 and distributed Git IDs D-20261225-sato-1 (or bullet prefix "- D12 ...")
DECISION_LINE_RE = re.compile(
    r"^(?:-\s+)?(D(?:\d+|-\d{8}-[A-Za-z0-9_-]+))\s+(\d{4}-\d{2}-\d{2})\s*(?:[·・:：]\s*|\s+)(.+)$"
)
REJECT_LINE_RE = re.compile(r"^(?:-\s+)?[×xX]\s+(\d{4}-\d{2}-\d{2})\s*(?:[·・:：]\s*|\s+)(.+)$")
CONSTR_LINE_RE = re.compile(r"^(?:-\s+)?(S\d+)\b[:：.\s]+(.+)$")
LOG_H2_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})(?:\s+(.+?))?\s*$")
IND_ATTR_RE = re.compile(r"^[ \t]{2,}[-*]\s+([A-Za-z_\u3040-\u9FFF ]+?)\s*[:：]\s*(.+?)\s*$")
RULE_BULLET_RE = re.compile(r"^\s*[-*]\s*(?:Rule|指示)\s*[:：]\s*(.+?)\s*$", re.I)
ON_BULLET_RE = re.compile(r"^\s*[-*]\s*(?:On|対象)\s*[:：]\s*(.+?)\s*$", re.I)

# Legacy inline markers inside a decision line
TITLE_BRACKET_RE = re.compile(r"^(?:【([^】]+)】|\[([^\]]+)\])\s*[:：]?\s*")
REPLACES_EN_RE = re.compile(r"\breplaces\s+(D[-\w]+(?:\s*[,、・/&\s]\s*D[-\w]+)*)\s*[:：·・]?\s*", re.I)
REPLACES_JA_RE = re.compile(r"(D[-\w]+(?:\s*[・,、]\s*D[-\w]+)*)\s*を置き換え\s*[:：·・]?\s*")
CORRECTS_EN_RE = re.compile(r"\bcorrects\s+(D[-\w]+(?:\s*[,、・/&\s]\s*D[-\w]+)*)\s*[:：·・]?\s*", re.I)
CORRECTS_JA_RE = re.compile(r"(D[-\w]+(?:\s*[・,、]\s*D[-\w]+)*)\s*を訂正\s*[:：·・]?\s*")
RESTS_INLINE_RE = re.compile(r"[（(]\s*(?:rests\s+on|depends\s+on|前提)\s*[:：]?\s*([^)）]+)[)）]", re.I)
DETAILS_INLINE_RE = re.compile(
    r"[（(]\s*((?:recorded\s+by|記録者|evidence|根拠|reopen\s+when|見直す条件|再検討条件)\s*[:：][^()（）]+)[)）]",
    re.I,
)
RETRACTED_MARK_RE = re.compile(r"(?:\[retracted\b|〔撤回|【撤回)", re.I)
SUPERSEDED_MARK_RE = re.compile(r"(?:\[(?:replaced|superseded|corrected)\b|〔(?:置き換え|置換済み|訂正))", re.I)

# Cross-reference extractors with scientific false-positive exclusion (e.g. DFT-D3, D3(BJ), vitamin D3, S1 state)
QUALIFIED_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:([A-Za-z0-9_-]+)/)?([A-Za-z0-9_-]+):(D(?:\d+|-\d{8}-[A-Za-z0-9_-]+)|S\d+)\b"
)
BARE_DEC_REF_RE = re.compile(r"(?<![A-Za-z0-9_.-])(D(?:\d+|-\d{8}-[A-Za-z0-9_-]+))\b(?!\s*\(BJ\))")
CHEM_BEFORE_RE = re.compile(r"(?:DFT-|B3LYP-|PBE0?-|ωB97[A-Za-z0-9-]*-|M06-|vitamin\s+|ビタミン)\s*$", re.I)
CHEM_AFTER_RE = re.compile(r"^\s*(?:\(BJ\)|分散|dispersion|補正|-BJ\b)", re.I)
GRADE_AFTER_RE = re.compile(r"^\s*(?:在籍|進学|修了|課程|学年)")

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)")
ARXIV_RE = re.compile(r"\barxiv\s*[:/]\s*(\d{4}\.\d{4,5}(?:v\d+)?)\b", re.I)


@dataclass
class EdgeRow:
    src_id: str
    rel: str  # replaces | corrects | depends | mentions | cites_doi | rule_on
    dst_id: str


@dataclass
class RuleRow:
    rec_id: str
    space: str
    project: str
    rel_path: str
    abs_path: str
    is_dir: bool
    rule_text: str


@dataclass
class NameRow:
    norm_key: str
    kind: str  # project | decision | paper | doi | arxiv | knowledge
    target_id: str
    space: str
    label: str
    path: str


@dataclass
class RecordRow:
    id: str
    space: str
    project: str
    kind: str  # decision | rejection | constraint | status | todo | log | incident | note | knowhow | rule | paper
    status: str  # active | superseded | retracted | candidate | retired
    date: str
    author: str
    title: str
    body: str
    evidence: str = ""
    reopen_when: str = ""
    path: str = ""
    line: int = 1
    end_line: int = 1


@dataclass
class ParsedFile:
    space: str
    project: str
    role: str
    path: str
    records: list[RecordRow] = field(default_factory=list)
    edges: list[EdgeRow] = field(default_factory=list)
    rules: list[RuleRow] = field(default_factory=list)
    names: list[NameRow] = field(default_factory=list)
    keywords: list[tuple[str, str, str]] = field(default_factory=list)  # (rec_id, kw_norm, kw_raw)
    scenes: list[dict[str, str]] = field(default_factory=list)


def _read_lines(path: str) -> list[str] | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return None


def _qualify_id(space: str, project: str, local_id: str) -> str:
    prefix = f"{space}/{project}" if space != "personal" and project else project
    return f"{prefix}:{local_id}" if prefix else local_id


def _resolve_ref_target(
    raw_ref: str,
    default_space: str,
    default_project: str,
    decisions_project: str = "",
) -> str:
    s = raw_ref.strip()
    if ":" in s:
        lhs, _, rhs = s.partition(":")
        if "/" in lhs:
            return f"{lhs}:{rhs}"
        if default_space != "personal":
            return f"{default_space}/{lhs}:{rhs}"
        return f"{lhs}:{rhs}"
    proj = default_project or decisions_project
    if not proj:
        return s
    return _qualify_id(default_space, proj, s)


def extract_text_edges(
    src_id: str,
    text: str,
    space: str,
    project: str,
    decisions_project: str = "",
) -> list[EdgeRow]:
    """Extract outgoing record mentions, DOIs, and arXiv citations while filtering chemical/grade tokens."""
    edges: list[EdgeRow] = []
    seen: set[tuple[str, str]] = set()

    def add(rel: str, dst: str) -> None:
        if dst and dst != src_id and (rel, dst) not in seen:
            seen.add((rel, dst))
            edges.append(EdgeRow(src_id, rel, dst))

    for m in QUALIFIED_REF_RE.finditer(text):
        sp_part, pr_part, item_part = m.group(1), m.group(2), m.group(3)
        if pr_part.lower() in ("http", "https", "arxiv", "doi", "file"):
            continue
        target = f"{sp_part}/{pr_part}:{item_part}" if sp_part else _resolve_ref_target(
            f"{pr_part}:{item_part}", space, project, decisions_project
        )
        add("mentions", target)

    proj_for_bare = project or decisions_project
    if proj_for_bare:
        for m in BARE_DEC_REF_RE.finditer(text):
            start, end = m.span(1)
            if start > 0 and text[start - 1] == ":":
                continue
            before = text[max(0, start - 20) : start]
            after = text[end : min(len(text), end + 20)]
            if CHEM_BEFORE_RE.search(before) or CHEM_AFTER_RE.match(after) or GRADE_AFTER_RE.match(after):
                continue
            add("mentions", _qualify_id(space, proj_for_bare, m.group(1)))

    for m in DOI_RE.finditer(text):
        doi = m.group(1).rstrip(".,;:)]}>\"'")
        add("cites_doi", doi.lower())
    for m in ARXIV_RE.finditer(text):
        add("cites_doi", f"arxiv:{m.group(1).lower()}")
    return edges


def normalize_rule_target(raw_target: str, project_root: str, space_root: str) -> tuple[str, str, bool]:
    """Return ``(rel_path, abs_path, is_dir)`` for a rule ``On:`` target, preferring project-relative paths."""
    t = raw_target.strip()
    base = project_root or space_root
    abs_p = expand(t, base) if base else expand(t)
    rel_p = t.replace(os.sep, "/")
    if project_root and is_within(abs_p, project_root):
        rel_p = os.path.relpath(abs_p, project_root).replace(os.sep, "/")
        if rel_p == ".":
            rel_p = ""
    elif space_root and is_within(abs_p, space_root):
        rel_p = os.path.relpath(abs_p, space_root).replace(os.sep, "/")
    is_dir = os.path.isdir(abs_p) or raw_target.endswith("/") or rel_p == ""
    return rel_p, os.path.realpath(abs_p), is_dir


def parse_track_file(space: str, proj: ProjectSpec, path: str, decisions_project: str = "") -> ParsedFile:
    pf = ParsedFile(space=space, project=proj.name, role="track", path=path)
    lines = _read_lines(path)
    if not lines:
        return pf

    # Register project names and aliases
    pf.names.append(NameRow(normalize(proj.name), "project", proj.qualified, space, proj.name, path))
    for alias in proj.aliases:
        na = normalize(alias)
        if na:
            pf.names.append(NameRow(na, "project", proj.qualified, space, proj.name, path))

    title = proj.name
    sections: list[tuple[str, int, int, list[str]]] = []
    cur_head = ""
    cur_start = 1
    cur_lines: list[str] = []

    for idx, line in enumerate(lines, start=1):
        m1 = H1_RE.match(line)
        if m1 and idx <= 3:
            title = m1.group(1).strip()
            continue
        m2 = H2_RE.match(line)
        if m2:
            if cur_head:
                sections.append((cur_head, cur_start, idx - 1, cur_lines))
            cur_head = m2.group(1).strip()
            cur_start = idx
            cur_lines = []
        elif cur_head:
            cur_lines.append(line)
    if cur_head:
        sections.append((cur_head, cur_start, len(lines), cur_lines))

    summary_parts: list[str] = []
    for head, s_line, e_line, body in sections:
        text_body = "\n".join(l for l in body if l.strip()).strip()
        if not text_body:
            continue
        if CONSTR_HEAD_RE.match(head):
            c_idx = 0
            for offset, bline in enumerate(body, start=1):
                stripped = bline.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                mc = CONSTR_LINE_RE.match(stripped)
                if mc:
                    cid_local, ctext = mc.group(1), mc.group(2).strip()
                elif stripped.startswith(("- ", "* ")):
                    c_idx += 1
                    cid_local, ctext = f"C{c_idx}", stripped[2:].strip()
                else:
                    continue
                rid = _qualify_id(space, proj.name, cid_local)
                lno = s_line + offset
                pf.records.append(
                    RecordRow(
                        id=rid,
                        space=space,
                        project=proj.name,
                        kind="constraint",
                        status="active",
                        date="",
                        author="",
                        title=f"{proj.name} {cid_local}",
                        body=ctext,
                        path=path,
                        line=lno,
                        end_line=lno,
                    )
                )
                pf.edges.extend(extract_text_edges(rid, ctext, space, proj.name, decisions_project))
        elif TODO_HEAD_RE.match(head):
            rid = _qualify_id(space, proj.name, "todo")
            pf.records.append(
                RecordRow(
                    id=rid,
                    space=space,
                    project=proj.name,
                    kind="todo",
                    status="active",
                    date="",
                    author="",
                    title=f"{proj.name}: {head}",
                    body=text_body,
                    path=path,
                    line=s_line,
                    end_line=e_line,
                )
            )
            pf.edges.extend(extract_text_edges(rid, text_body, space, proj.name, decisions_project))
        elif PURPOSE_HEAD_RE.match(head) or STATE_HEAD_RE.match(head):
            summary_parts.append(f"## {head}\n{text_body}")

    if summary_parts:
        rid = _qualify_id(space, proj.name, "status")
        joined = "\n\n".join(summary_parts)
        pf.records.append(
            RecordRow(
                id=rid,
                space=space,
                project=proj.name,
                kind="status",
                status="active",
                date="",
                author="",
                title=title,
                body=joined,
                path=path,
                line=1,
                end_line=len(lines),
            )
        )
        pf.edges.extend(extract_text_edges(rid, joined, space, proj.name, decisions_project))
    return pf


def _split_id_list(raw: str) -> list[str]:
    return [tok.strip() for tok in re.split(r"[,、・;；&\s]+", raw) if tok.strip()]


def parse_decisions_file(
    space: str,
    project: str,
    path: str,
    *,
    archived_file: bool = False,
    decisions_project: str = "",
) -> ParsedFile:
    pf = ParsedFile(space=space, project=project, role="decisions_archive" if archived_file else "decisions", path=path)
    lines = _read_lines(path)
    if not lines:
        return pf

    in_rejected = False
    i = 0
    n = len(lines)
    rej_counter = 0

    while i < n:
        line = lines[i]
        m2 = H2_RE.match(line)
        if m2:
            in_rejected = bool(REJECT_HEAD_RE.match(m2.group(1).strip()))
            i += 1
            continue

        stripped = line.strip()
        if not stripped or stripped.startswith("<!--"):
            if stripped.startswith("<!--") and "-->" not in stripped:
                while i < n and "-->" not in lines[i]:
                    i += 1
            i += 1
            continue

        # 1. Rejection entry (under ## Rejected / ## 却下 or starting with × YYYY-MM-DD)
        mr = REJECT_LINE_RE.match(stripped)
        if mr or (in_rejected and stripped.startswith(("- ", "* "))):
            start_line = i + 1
            if mr:
                dt, rest = mr.group(1), mr.group(2).strip()
            else:
                dt, rest = "", stripped[2:].strip()
            rej_counter += 1
            attrs: dict[str, str] = {}
            j = i + 1
            while j < n:
                ma = IND_ATTR_RE.match(lines[j])
                if not ma:
                    break
                attrs[ma.group(1).strip().lower()] = ma.group(2).strip()
                j += 1
            rid = _qualify_id(space, project, f"R{rej_counter}-{short_hash(rest, 6)}")
            reopen = attrs.get("reopen_when") or attrs.get("再検討条件") or attrs.get("見直す条件") or ""
            author = attrs.get("by") or attrs.get("記録者") or ""
            title = rest.split("·", 1)[0].strip()[:80]
            pf.records.append(
                RecordRow(
                    id=rid,
                    space=space,
                    project=project,
                    kind="rejection",
                    status="superseded" if archived_file else "active",
                    date=dt,
                    author=author,
                    title=title,
                    body=rest,
                    reopen_when=reopen,
                    path=path,
                    line=start_line,
                    end_line=j,
                )
            )
            pf.edges.extend(extract_text_edges(rid, rest, space, project, decisions_project))
            i = j
            continue

        # 2. Decision entry (v0.2 indented-bullet format AND v0.1 single-line format)
        md = DECISION_LINE_RE.match(stripped)
        if md:
            start_line = i + 1
            local_did, dt, rest = md.group(1), md.group(2), md.group(3).strip()
            rid = _qualify_id(space, project, local_did)

            status = "superseded" if archived_file else "active"
            if RETRACTED_MARK_RE.search(rest):
                status = "retracted"
            elif SUPERSEDED_MARK_RE.search(rest):
                status = "superseded"

            replaces_targets: list[str] = []
            corrects_targets: list[str] = []
            depends_targets: list[str] = []
            author = ""
            evidence = ""
            reopen_when = ""

            # Parse legacy inline replaces/corrects prefixes
            for pat, bucket in (
                (REPLACES_JA_RE, replaces_targets),
                (REPLACES_EN_RE, replaces_targets),
                (CORRECTS_JA_RE, corrects_targets),
                (CORRECTS_EN_RE, corrects_targets),
            ):
                m_rep = pat.search(rest)
                if m_rep:
                    bucket.extend(_split_id_list(m_rep.group(1)))
                    if m_rep.start() == 0:
                        rest = rest[m_rep.end() :].strip()

            # Parse legacy inline (rests on ...) / （前提：...）
            for m_prem in RESTS_INLINE_RE.finditer(rest):
                depends_targets.extend(_split_id_list(m_prem.group(1)))

            # Parse legacy inline (recorded by: ...; evidence: ...; reopen when: ...)
            for m_det in DETAILS_INLINE_RE.finditer(rest):
                for chunk in re.split(r"[;；]", m_det.group(1)):
                    k, sep, val = chunk.partition(":")
                    if not sep:
                        k, sep, val = chunk.partition("：")
                    if not sep:
                        continue
                    kl, vclean = k.strip().lower(), val.strip()
                    if kl in ("recorded by", "by", "記録者"):
                        author = vclean
                    elif kl in ("evidence", "根拠"):
                        evidence = vclean
                    elif kl in ("reopen when", "reopen_when", "見直す条件", "再検討条件"):
                        reopen_when = vclean

            # Extract optional bracketed title [Title] or 【題】
            title = ""
            mt = TITLE_BRACKET_RE.match(rest)
            if mt:
                title = (mt.group(1) or mt.group(2) or "").strip()
                body_main = rest[mt.end() :].strip()
            else:
                body_main = rest
                title = body_main.split("·", 1)[0].strip()[:80]

            # Parse v0.2 indented attribute bullets (no character restrictions on parentheses or semicolons!)
            j = i + 1
            extra_lines: list[str] = []
            while j < n:
                nxt = lines[j]
                if not nxt.strip():
                    break
                ma = IND_ATTR_RE.match(nxt)
                if ma:
                    akey = ma.group(1).strip().lower().replace(" ", "_")
                    aval = ma.group(2).strip()
                    if akey in ("replaces", "置き換え"):
                        replaces_targets.extend(_split_id_list(aval))
                    elif akey in ("corrects", "訂正"):
                        corrects_targets.extend(_split_id_list(aval))
                    elif akey in ("depends", "depends_on", "rests_on", "前提"):
                        depends_targets.extend(_split_id_list(aval))
                    elif akey in ("evidence", "根拠"):
                        evidence = aval
                    elif akey in ("reopen_when", "reopen", "再検討条件", "見直す条件"):
                        reopen_when = aval
                    elif akey in ("by", "author", "recorded_by", "記録者"):
                        author = aval
                    elif akey in ("status", "状態") and aval.lower() in ("retracted", "撤回"):
                        status = "retracted"
                    else:
                        extra_lines.append(nxt.strip())
                    j += 1
                elif nxt.startswith(("  ", "\t")) and not DECISION_LINE_RE.match(nxt.strip()):
                    extra_lines.append(nxt.strip())
                    j += 1
                else:
                    break

            full_body = body_main if not extra_lines else (body_main + "\n" + "\n".join(extra_lines))
            pf.records.append(
                RecordRow(
                    id=rid,
                    space=space,
                    project=project,
                    kind="decision",
                    status=status,
                    date=dt,
                    author=author,
                    title=title or local_did,
                    body=full_body,
                    evidence=evidence,
                    reopen_when=reopen_when,
                    path=path,
                    line=start_line,
                    end_line=j,
                )
            )
            pf.names.append(NameRow(normalize(rid), "decision", rid, space, title or local_did, path))
            if project:
                pf.names.append(
                    NameRow(normalize(f"{project}:{local_did}"), "decision", rid, space, title or local_did, path)
                )

            for t in replaces_targets:
                pf.edges.append(EdgeRow(rid, "replaces", _resolve_ref_target(t, space, project, decisions_project)))
            for t in corrects_targets:
                pf.edges.append(EdgeRow(rid, "corrects", _resolve_ref_target(t, space, project, decisions_project)))
            for t in depends_targets:
                pf.edges.append(EdgeRow(rid, "depends", _resolve_ref_target(t, space, project, decisions_project)))
            pf.edges.extend(
                extract_text_edges(rid, f"{full_body} {evidence}", space, project, decisions_project)
            )
            i = j
            continue

        i += 1
    return pf


def parse_log_file(
    space: str,
    proj: ProjectSpec,
    path: str,
    space_root: str,
    decisions_project: str = "",
) -> ParsedFile:
    pf = ParsedFile(space=space, project=proj.name, role="log", path=path)
    lines = _read_lines(path)
    if not lines:
        return pf

    entries: list[tuple[str, str, int, int, list[str]]] = []
    cur_dt = ""
    cur_title = ""
    cur_start = 1
    cur_body: list[str] = []

    for idx, line in enumerate(lines, start=1):
        mh = LOG_H2_RE.match(line)
        if mh:
            if cur_dt:
                entries.append((cur_dt, cur_title, cur_start, idx - 1, cur_body))
            cur_dt = mh.group(1)
            cur_title = (mh.group(2) or "").strip()
            cur_start = idx
            cur_body = []
        elif cur_dt:
            cur_body.append(line)
    if cur_dt:
        entries.append((cur_dt, cur_title, cur_start, len(lines), cur_body))

    for dt, head_rest, s_line, e_line, body_lines in entries:
        low_head = head_rest.lower()
        is_inc = low_head.startswith(("incident", "失敗"))
        kind = "incident" if is_inc else "log"
        digest = short_hash(f"{dt}:{s_line}:{head_rest}", 6)
        rid = _qualify_id(space, proj.name, f"log:{dt}:{digest}")
        body_str = "\n".join(l for l in body_lines if l.strip()).strip()

        rule_text = ""
        on_targets: list[str] = []
        for bl in body_lines:
            mr = RULE_BULLET_RE.match(bl)
            if mr:
                rule_text = mr.group(1).strip()
            mo = ON_BULLET_RE.match(bl)
            if mo:
                raw_on = mo.group(1).strip()
                if raw_on.lower() not in ("none", "なし", "-"):
                    on_targets.extend(x.strip() for x in re.split(r"[,、]+", raw_on) if x.strip())

        pf.records.append(
            RecordRow(
                id=rid,
                space=space,
                project=proj.name,
                kind=kind,
                status="active",
                date=dt,
                author="",
                title=head_rest or dt,
                body=body_str,
                path=path,
                line=s_line,
                end_line=e_line,
            )
        )
        pf.edges.extend(extract_text_edges(rid, f"{head_rest}\n{body_str}", space, proj.name, decisions_project))

        if rule_text and on_targets:
            for raw_t in on_targets:
                rel_p, abs_p, is_dir = normalize_rule_target(raw_t, proj.root, space_root)
                pf.rules.append(
                    RuleRow(
                        rec_id=rid,
                        space=space,
                        project=proj.name,
                        rel_path=rel_p,
                        abs_path=abs_p,
                        is_dir=is_dir,
                        rule_text=rule_text,
                    )
                )
                pf.edges.append(EdgeRow(rid, "rule_on", rel_p or abs_p))
    return pf


def parse_dated_note(
    space: str,
    proj: ProjectSpec,
    path: str,
    date_str: str,
    decisions_project: str = "",
) -> ParsedFile:
    pf = ParsedFile(space=space, project=proj.name, role="dated", path=path)
    lines = _read_lines(path)
    if not lines:
        return pf
    rel = os.path.relpath(path, proj.root).replace(os.sep, "/")
    title = rel
    for ln in lines[:10]:
        m1 = H1_RE.match(ln)
        if m1:
            title = m1.group(1).strip()
            break
    body = "\n".join(lines).strip()
    if not body:
        return pf
    rid = _qualify_id(space, proj.name, f"note:{short_hash(rel, 8)}")
    pf.records.append(
        RecordRow(
            id=rid,
            space=space,
            project=proj.name,
            kind="note",
            status="active",
            date=date_str,
            author="",
            title=title,
            body=body[:12000],
            path=path,
            line=1,
            end_line=len(lines),
        )
    )
    pf.edges.extend(extract_text_edges(rid, body[:12000], space, proj.name, decisions_project))
    return pf


def _parse_front_matter(lines: list[str]) -> tuple[dict[str, str], int]:
    """Parse simple ``---`` YAML-subset front matter (``key: value``), returning ``(meta, body_start_idx)``."""
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta: dict[str, str] = {}
    for idx in range(1, min(len(lines), 40)):
        if lines[idx].strip() == "---":
            return meta, idx + 1
        k, sep, v = lines[idx].partition(":")
        if sep:
            meta[k.strip().lower()] = v.strip().strip("\"'")
    return {}, 0


def parse_knowledge_markdown(
    space: str,
    path: str,
    base_dir: str,
    space_root: str,
    *,
    is_rules_file: bool = False,
    decisions_project: str = "",
) -> ParsedFile:
    pf = ParsedFile(space=space, project="", role="rules" if is_rules_file else "knowledge", path=path)
    lines = _read_lines(path)
    if not lines:
        return pf

    meta, start_idx = _parse_front_matter(lines)
    stem = os.path.splitext(os.path.basename(path))[0]
    rel = os.path.relpath(path, base_dir).replace(os.sep, "/") if is_within(path, base_dir) else stem
    prefix = f"{space}/doc:{rel}" if space != "personal" else f"doc:{rel}"

    # Front-matter standalone note / knowhow / rule file (supports both new notes/*.md and legacy store/*.md)
    if meta and ("kind" in meta or "id" in meta):
        rid = meta.get("id") or prefix
        if space != "personal" and not rid.startswith(f"{space}/"):
            rid = f"{space}/{rid}"
        kind = meta.get("kind") or ("rule" if is_rules_file else "knowhow")
        if kind not in ("knowhow", "rule", "note", "decision", "incident"):
            kind = "knowhow"
        status = meta.get("status") or "active"
        dt = meta.get("date") or meta.get("created") or ""
        author = meta.get("by") or meta.get("author") or ""
        proj = meta.get("project") or ""
        body_lines = lines[start_idx:]
        title = meta.get("title") or stem
        for bl in body_lines[:5]:
            m1 = H1_RE.match(bl)
            if m1:
                title = m1.group(1).strip()
                break
        body_text = "\n".join(body_lines).strip()
        pf.records.append(
            RecordRow(
                id=rid,
                space=space,
                project=proj,
                kind=kind,
                status=status,
                date=dt,
                author=author,
                title=title,
                body=body_text,
                path=path,
                line=start_idx + 1,
                end_line=len(lines),
            )
        )
        pf.names.append(NameRow(normalize(title), "knowledge", rid, space, title, path))
        pf.edges.extend(extract_text_edges(rid, body_text, space, proj, decisions_project))
        on_val = meta.get("on") or ""
        if on_val and status == "active":
            rel_p, abs_p, is_dir = normalize_rule_target(on_val, "", space_root)
            pf.rules.append(RuleRow(rid, space, proj, rel_p, abs_p, is_dir, title))
        return pf

    # Standard multi-section Markdown document (knowledge/*, skills/*/SKILL.md, RULES.md, RESEARCH.md)
    doc_title = stem
    if stem.upper() == "SKILL":
        doc_title = os.path.basename(os.path.dirname(path))
    pf.names.append(NameRow(normalize(doc_title), "knowledge", f"{prefix}:lead", space, doc_title, path))

    sections: list[tuple[str, int, int, list[str]]] = []
    cur_h = doc_title
    cur_s = start_idx + 1
    cur_b: list[str] = []
    for idx in range(start_idx, len(lines)):
        ln = lines[idx]
        m1 = H1_RE.match(ln)
        m2 = H2_RE.match(ln)
        if m1 and idx == start_idx:
            cur_h = m1.group(1).strip()
            continue
        if m2:
            if cur_b:
                sections.append((cur_h, cur_s, idx, cur_b))
            cur_h = m2.group(1).strip()
            cur_s = idx + 1
            cur_b = []
        else:
            cur_b.append(ln)
    if cur_b:
        sections.append((cur_h, cur_s, len(lines), cur_b))

    slug_counts: dict[str, int] = {}
    for idx_sec, (head, s_line, e_line, b_lines) in enumerate(sections):
        text_sec = "\n".join(b_lines).strip()
        if not text_sec:
            continue
        is_must = bool(MUST_HEAD_RE.match(head)) or is_rules_file
        slug = "lead" if idx_sec == 0 and s_line <= start_idx + 2 else (
            re.sub(r"\W+", "-", head).strip("-")[:32] or f"sec{idx_sec}"
        )
        cnt = slug_counts[slug] = slug_counts.get(slug, 0) + 1
        rid = f"{prefix}:{slug}" if cnt == 1 else f"{prefix}:{slug}~{cnt}"
        pf.records.append(
            RecordRow(
                id=rid,
                space=space,
                project="",
                kind="rule" if is_must else "knowhow",
                status="active",
                date="",
                author="",
                title=f"{doc_title} — {head}" if head != doc_title else doc_title,
                body=text_sec[:12000],
                path=path,
                line=s_line,
                end_line=e_line,
            )
        )
        pf.edges.extend(extract_text_edges(rid, text_sec[:12000], space, "", decisions_project))
    return pf


def parse_paper_abstract(space: str, path: str, shelf_root: str, decisions_project: str = "") -> ParsedFile:
    pf = ParsedFile(space=space, project="", role="paper", path=path)
    lines = _read_lines(path)
    if not lines:
        return pf
    meta, start_idx = _parse_front_matter(lines)
    paper_dir = os.path.dirname(path)
    slug = os.path.relpath(paper_dir, shelf_root).replace(os.sep, "/")
    shelf_kind = infer_shelf_type(meta, slug)
    rid_local = f"{shelf_kind}:{slug}"
    rid = f"{space}/{rid_local}" if space != "personal" else rid_local
    title = meta.get("title") or os.path.basename(paper_dir)
    body_lines = lines[start_idx:]
    for ln in body_lines[:10]:
        m1 = H1_RE.match(ln)
        if m1:
            title = m1.group(1).strip()
            break
    body = "\n".join(body_lines).strip()
    ext_src = meta.get("source_path") or ""
    if ext_src:
        body = (body + f"\nSource file: {ext_src}").strip()

    # Attach extracted page/slide/sheet text if present (.pages/*.txt or pages/*.txt)
    page_snippets: list[str] = []
    for pdir_name in (".pages", "pages"):
        pdir = os.path.join(paper_dir, pdir_name)
        if os.path.isdir(pdir):
            try:
                for fn in sorted(os.listdir(pdir)):
                    if fn.endswith(".txt"):
                        ptxt = _read_lines(os.path.join(pdir, fn))
                        if ptxt:
                            page_snippets.append("\n".join(ptxt)[:20000])
            except OSError:
                pass
    full_body = body if not page_snippets else (body + "\n\n" + "\n".join(page_snippets))[:32000]

    pf.records.append(
        RecordRow(
            id=rid,
            space=space,
            project="",
            kind=shelf_kind,
            status="active",
            date=meta.get("date") or "",
            author=meta.get("by") or meta.get("author") or "",
            title=title,
            body=full_body,
            path=path,
            line=start_idx + 1,
            end_line=len(lines),
        )
    )
    pf.names.append(NameRow(normalize(os.path.basename(paper_dir)), shelf_kind, rid, space, title, path))
    for m in DOI_RE.finditer(body):
        doi = m.group(1).rstrip(".,;:)]}>\"'").lower()
        pf.names.append(NameRow(doi, "doi", rid, space, title, path))
    for m in ARXIV_RE.finditer(body):
        aid = m.group(1).lower()
        pf.names.append(NameRow(aid, "arxiv", rid, space, title, path))
        pf.names.append(NameRow(f"arxiv:{aid}", "arxiv", rid, space, title, path))
    pf.edges.extend(extract_text_edges(rid, body, space, "", decisions_project))
    return pf


def parse_catalog_tsv(space: str, path: str) -> ParsedFile:
    """Compatibility parser for ``bookshelf/CATALOG.tsv`` entries without ``ABSTRACT.md``."""
    pf = ParsedFile(space=space, project="", role="catalog", path=path)
    lines = _read_lines(path)
    if not lines:
        return pf
    headers = [h.strip().lower() for h in lines[0].split("\t")]

    def col(*cands: str) -> int:
        for c in cands:
            for idx, h in enumerate(headers):
                if h == c or h.startswith(c):
                    return idx
        return -1

    i_id = col("id", "slug", "key")
    i_title = col("title", "題")
    i_doi = col("doi")
    i_path = col("path", "file")
    shelf_dir = os.path.dirname(path)

    for lno, row in enumerate(lines[1:], start=2):
        if not row.strip() or row.lstrip().startswith("#"):
            continue
        cols = row.split("\t")
        slug = cols[i_id].strip() if 0 <= i_id < len(cols) else f"row{lno}"
        if not slug:
            continue
        rel_p = cols[i_path].strip() if 0 <= i_path < len(cols) else ""
        abs_target = expand(rel_p, shelf_dir) if rel_p else ""
        # Skip if ABSTRACT.md already exists so we do not create duplicate paper records
        if abs_target:
            cand_dir = abs_target if os.path.isdir(abs_target) else os.path.dirname(abs_target)
            if any(os.path.isfile(os.path.join(cand_dir, mn)) for mn in SHELF_META_NAMES):
                continue
        title = cols[i_title].strip() if 0 <= i_title < len(cols) and cols[i_title].strip() else slug
        doi = cols[i_doi].strip().lower() if 0 <= i_doi < len(cols) else ""
        rid = f"{space}/paper:{slug}" if space != "personal" else f"paper:{slug}"
        pf.records.append(
            RecordRow(
                id=rid,
                space=space,
                project="",
                kind="paper",
                status="active",
                date="",
                author="",
                title=title,
                body="\t".join(cols),
                path=path,
                line=lno,
                end_line=lno,
            )
        )
        pf.names.append(NameRow(normalize(slug), "paper", rid, space, title, path))
        if doi:
            pf.names.append(NameRow(doi, "doi", rid, space, title, path))
    return pf


def parse_keywords_tsv(space: str, path: str) -> ParsedFile:
    """Parse ``keywords*.tsv`` (`<record_id>\\t<kw1, kw2, ...>`) for 2-keyword prompt recall."""
    pf = ParsedFile(space=space, project="", role="keywords", path=path)
    lines = _read_lines(path)
    if not lines:
        return pf
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("#") or "\t" not in s:
            continue
        rid, _, kw_part = s.partition("\t")
        rid = rid.strip()
        if not rid or rid.lower() in ("id", "record"):
            continue
        if space != "personal" and "/" not in rid.split(":", 1)[0]:
            rid = f"{space}/{rid}"
        for kw in re.split(r"[,、]+", kw_part):
            raw_kw = kw.strip()
            norm_kw = normalize(raw_kw)
            if norm_kw:
                pf.keywords.append((rid, norm_kw, raw_kw))
    return pf


def parse_scenes_tsv(space: str, path: str, space_root: str) -> ParsedFile:
    """Parse ``scenes.tsv`` task-rule triggers (`scene | prompt_re | cmd_re | path_globs | scope | source`)."""
    pf = ParsedFile(space=space, project="", role="scenes", path=path)
    lines = _read_lines(path)
    if not lines:
        return pf
    for ln in lines:
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        cols = ln.split("\t")
        if len(cols) < 6 or cols[0].strip() in ("場面", "scene", "name"):
            continue
        sname = cols[0].strip()
        prompt_re = cols[1].strip()
        cmd_re = cols[2].strip()
        path_globs = cols[3].strip()
        scope_flt = cols[4].strip()
        raw_src = cols[5].strip()
        src_file, _, sec_name = raw_src.partition("#")
        full_src = expand(src_file, space_root)
        pf.scenes.append(
            {
                "space": space,
                "name": sname,
                "prompt_re": prompt_re,
                "cmd_re": cmd_re,
                "path_globs": path_globs,
                "scope_filter": scope_flt,
                "source_path": full_src,
                "section_name": sec_name.strip(),
            }
        )
    return pf


def discover_candidate_files(
    ws: Workspace,
    spaces: Iterable[Space] | None = None,
) -> list[tuple[Space, ProjectSpec | None, str, str]]:
    """Discover authoritative files for ``spaces`` (defaults to ``ws.all_indexed_spaces()``)."""
    found: list[tuple[Space, ProjectSpec | None, str, str]] = []
    seen_paths: set[tuple[str, str]] = set()
    skip_dirs = {"synced", "__pycache__", "tracks_snapshot", "cache", "state", "sessions", "inbox", "node_modules", "venv"}

    def emit(sp: Space, proj: ProjectSpec | None, role: str, fpath: str) -> None:
        ap = os.path.abspath(fpath)
        if not os.path.isfile(ap):
            return
        rp = os.path.realpath(ap)
        key = (sp.name, rp)
        if key in seen_paths or ws.is_excluded(rp):
            return
        seen_paths.add(key)
        found.append((sp, proj, role, ap))

    target_spaces = list(spaces) if spaces is not None else ws.all_indexed_spaces()
    for sp in target_spaces:
        # 1. Projects
        for proj in sp.projects.values():
            if not os.path.isdir(proj.root) or ws.is_excluded(proj.root):
                continue
            emit(sp, proj, "track", proj.status_path)
            emit(sp, proj, "decisions", os.path.join(proj.root, "DECISIONS.md"))
            emit(sp, proj, "decisions_archive", os.path.join(proj.root, "log", "decisions_replaced.md"))
            emit(sp, proj, "log", os.path.join(proj.root, "LOG.md"))
            log_dir = os.path.join(proj.root, "log")
            if os.path.isdir(log_dir):
                try:
                    for fn in sorted(os.listdir(log_dir)):
                        if re.fullmatch(r"\d{4}-\d{2}\.md", fn):
                            emit(sp, proj, "log", os.path.join(log_dir, fn))
                except OSError:
                    pass
            try:
                with os.scandir(proj.root) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                entries = []
            for ent in entries:
                if ent.name.startswith(".") or not DATE_DIR_RE.match(ent.name):
                    continue
                if not ent.is_dir():
                    continue
                for dated_fn in ("README.md", "REPORT.md", "report.md", "PLAN.md"):
                    emit(sp, proj, "dated", os.path.join(ent.path, dated_fn))

        # 2. Rules & Knowledge Markdown trees (excluding unaccepted inbox proposals & cache dirs)
        for rf in sp.rules_files:
            emit(sp, None, "rules", rf)
        for kp in sp.knowledge:
            if os.path.isfile(kp) and kp.endswith(".md"):
                emit(sp, None, "knowledge", kp)
            elif os.path.isdir(kp):
                for root_d, dirs, files in os.walk(kp):
                    dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in skip_dirs)
                    for fn in sorted(files):
                        if fn.endswith(".md") and fn != "reviews.md":
                            emit(sp, None, "knowledge", os.path.join(root_d, fn))

        # 3. 5-Category Bookshelves (`SUMMARY.md`, `ABSTRACT.md`, or legacy `CATALOG.tsv`)
        for shelf in sp.bookshelves:
            if not os.path.isdir(shelf):
                continue
            emit(sp, None, "catalog", os.path.join(shelf, "CATALOG.tsv"))
            for root_d, dirs, files in os.walk(shelf):
                fset = set(files)
                matched_meta = False
                for meta_fn in SHELF_META_NAMES:
                    if meta_fn in fset:
                        emit(sp, None, "paper", os.path.join(root_d, meta_fn))
                        matched_meta = True
                        break
                if matched_meta:
                    dirs[:] = []
                else:
                    dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "pages" and d not in skip_dirs)

        # 4. Keywords & Scenes tables
        for kwf in sp.keyword_files:
            emit(sp, None, "keywords", kwf)
        for scf in sp.scenes_files:
            emit(sp, None, "scenes", scf)

    return found


def parse_discovered_file(
    sp: Space,
    proj: ProjectSpec | None,
    role: str,
    path: str,
) -> ParsedFile:
    """Dispatch a single discovered file to its canonical parser."""
    dp = sp.decisions_project
    if role == "track" and proj is not None:
        return parse_track_file(sp.name, proj, path, dp)
    if role == "decisions" and proj is not None:
        return parse_decisions_file(sp.name, proj.name, path, archived_file=False, decisions_project=dp)
    if role == "decisions_archive" and proj is not None:
        return parse_decisions_file(sp.name, proj.name, path, archived_file=True, decisions_project=dp)
    if role == "log" and proj is not None:
        return parse_log_file(sp.name, proj, path, sp.root, dp)
    if role == "dated" and proj is not None:
        rel = os.path.relpath(path, proj.root).replace(os.sep, "/")
        folder = rel.split("/", 1)[0]
        m = DATE_DIR_RE.match(folder)
        dt = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""
        return parse_dated_note(sp.name, proj, path, dt, dp)
    if role in ("knowledge", "rules"):
        base_d = next((k for k in sp.knowledge if is_within(path, k)), sp.root)
        return parse_knowledge_markdown(
            sp.name, path, base_d, sp.root, is_rules_file=(role == "rules"), decisions_project=dp
        )
    if role == "paper":
        shelf_d = next((b for b in sp.bookshelves if is_within(path, b)), sp.root)
        return parse_paper_abstract(sp.name, path, shelf_d, dp)
    if role == "catalog":
        return parse_catalog_tsv(sp.name, path)
    if role == "keywords":
        return parse_keywords_tsv(sp.name, path)
    if role == "scenes":
        return parse_scenes_tsv(sp.name, path, sp.root)
    return ParsedFile(space=sp.name, project=proj.name if proj else "", role=role, path=path)
