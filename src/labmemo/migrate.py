"""Non-destructive migration from legacy labmemo (AGENTS.md/DECISIONS.md/LOG.md/bookshelf/knowledge) to OKF v0.3."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .config import (
    ConfigError,
    _default_file_mode,
    atomic_write,
    ensure_safe_bundle_path,
    is_within,
    locked_bundle,
    validate_project_name,
)
from .okf import (
    BULLET_TRUST_KEY,
    BULLET_TRUST_PER_BULLET,
    MD_LINK_RE,
    RESERVED_STEMS,
    dump_frontmatter,
    format_decision_body,
    format_incident_body,
    format_rejected_body,
    format_unverified_bullet_line,
    init_bundle,
    init_project,
    regenerate_indexes,
    resolve_okf_path,
    split_frontmatter,
    utc_now_iso,
    validate_bundle,
)
from .shelf import ensure_no_shelf_asset_collision, format_shelf_body, normalize_shelf_type
from .text import shelf_topic_slug, short_hash, slugify, split_lines

_DEC_LINE_RE = re.compile(r"^(?:[-*]\s+)?(D\d+)\s+(\d{4}-\d{2}-\d{2})\s+(.*)$")
_REJ_LINE_RE = re.compile(r"^(?:[-*]\s+)?×\s+(\d{4}-\d{2}-\d{2})(?:〜\d{2})?\s*(?:·\s*)?(.*)$")
_BODY_DOI_LINE_RE = re.compile(
    r"^(?:[-*]\s+)?(?:\*\*)?DOI(?:\s*/\s*URL)?(?:\*\*)?\s*[:：]\s*(.+)$",
    re.I,
)
_BODY_URL_LINE_RE = re.compile(
    r"^(?:[-*]\s+)?(?:\*\*)?(?:URL|原典|Source|Link)(?:\*\*)?\s*[:：]\s*(https?://[^\s)\]>\"`]+)",
    re.I,
)
_DOI_EXTRACT_RE = re.compile(r"\b(10\.\d{4,9}/[^\s)\]>\"`]+)")
_REP_HEAD_JA_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\s+(D\d+)(?:[・,、/\s]+D\d+)*\s*で置き換え")
_REP_HEAD_EN_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\s+replaced\s+by\s+(D\d+)\b", re.I)
_RULE_LINE_RE = re.compile(r"^(?:[-*]\s+)?(S\d+)(?:[:：]|\s+)\s*(.+)$")
_LOG_HEAD_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\s*(.*)$")
_LEGACY_ID_RE = re.compile(r"(?<![A-Za-z0-9_-])D\d+(?![A-Za-z0-9_])")
_PAGE_NUM_RE = re.compile(r"(\d+)")


def _copy_shared_file(src: Path, dst: Path) -> None:
    shutil.copyfile(src, dst)
    if os.name != "nt":
        with contextlib.suppress(OSError):
            os.chmod(dst, _default_file_mode())


def _extract_quote(rest: str) -> tuple[str, str, str]:
    """Return (title_hint, body, quote) from a legacy DECISIONS.md line payload."""
    raw = rest.strip()
    cleaned_raw = re.sub(r"^·\s*(?:決定\s*·\s*)?", "", raw).strip()
    cleaned_raw = re.sub(r"^D\d+(?:[・,、\s]+D\d+)*\s*を置き換え[:：。.]?\s*", "", cleaned_raw).strip()

    text = cleaned_raw
    quote = ""
    # Case 1: trailing attribution after the last ` · ` separator, only when non-empty body precedes it.
    sep_matches = list(re.finditer(r"\s*·\s+", text))
    for m_sep in reversed(sep_matches):
        lhs = text[: m_sep.start()].strip()
        rhs = text[m_sep.end() :].strip()
        if lhs and lhs not in {"。", ".", "、", "：", ":"} and re.match(
            r'^(?:「|質問への回答|質問への答え|大村さん|ユーザー|"[^"]+")', rhs
        ):
            text = lhs
            quote = rhs
            break

    # Case 2: leading user quotes followed by decision body (`「...」。決定本文`).
    if not quote:
        m_lead = re.match(r'^((?:「[^」]+」\s*)+)[。.]\s*(.+)$', text)
        if m_lead:
            cand_body = m_lead.group(2).strip()
            if len(cand_body) >= 4 and not cand_body.startswith("」"):
                quote = m_lead.group(1).strip()
                text = cand_body

    # Case 3: trailing single quote with optional parenthetical note, only when meaningful body precedes it.
    if not quote:
        m_trail = re.search(r'(?:^|\s|。)(「[^」]+」(?:\s*[（(][^）)]+[）)])?)\s*$', text)
        if m_trail:
            lhs = text[: m_trail.start()].strip()
            if len(lhs) >= 8:
                quote = m_trail.group(1).strip()
                text = lhs

    if not text or text in {"。", ".", "、", "：", ":"}:
        text = cleaned_raw or raw
        quote = ""

    title = ""
    if m_t := re.match(r"^【([^】]+)】\s*(.*)$", text):
        title = m_t.group(1).strip()
        text = m_t.group(2).strip() or title
    elif m_t2 := re.match(r"^\[([^\]]+)\]\s*(.*)$", text):
        title = m_t2.group(1).strip()
        text = m_t2.group(2).strip() or title
    if not title:
        first = re.split(r"(?:。|\.(?:\s|$)|\n)", text, maxsplit=1)[0].strip()
        title = first.lstrip("「『").rstrip("、,・ 」』")[:60].strip()
    if not title:
        title = text.lstrip("「『")[:60].strip()
    return title, text, quote


def _parse_legacy_agents(path: Path) -> dict[str, Any]:
    """Parse legacy AGENTS.md into purpose, status, open_work, constraints, references."""
    if not path.is_file():
        return {"purpose": "", "status": [], "open_work": [], "constraints": [], "references": []}
    sections: list[tuple[str, list[str]]] = []
    cur_name = "header"
    cur_lines: list[str] = []
    for ln in split_lines(path.read_text(encoding="utf-8", errors="replace")):
        if ln.startswith("## "):
            sections.append((cur_name, cur_lines))
            cur_name = ln[3:].strip()
            cur_lines = []
        else:
            cur_lines.append(ln)
    sections.append((cur_name, cur_lines))

    def _match_heading(heading: str, patterns: tuple[str, ...]) -> bool:
        h = heading.strip().lower()
        return any(re.search(pat, h) for pat in patterns)

    def _get_first(patterns: tuple[str, ...]) -> list[str]:
        for k, v in sections:
            if _match_heading(k, patterns):
                return [x for x in v if x.strip()]
        return []

    def _get_all(patterns: tuple[str, ...]) -> list[str]:
        out: list[str] = []
        for k, v in sections:
            if _match_heading(k, patterns):
                out.extend(x for x in v if x.strip())
        return out

    purpose = "\n".join(_get_first((r"目的", r"\bpurpose\b", r"\bgoal\b"))).strip()
    status_lines = [
        ln
        for ln in _get_first((r"現状", r"現在の状態", r"\bcurrent\s+state\b", r"\bstatus\b"))
        if not ln.startswith("各項目は先頭の 1 文")
    ]
    open_lines = _get_first((r"今後の作業", r"残課題", r"\bopen\s+work\b", r"\bopen\s+items\b", r"\btodo\b"))
    ref_lines = _get_all((r"参照先", r"正本", r"\breferences?\b", r"\bsources?\b"))

    constraints: list[tuple[str, str]] = []
    for ln in _get_all((r"固有の制約", r"制約", r"\bconstraints?\b")):
        s = ln.strip()
        if m := _RULE_LINE_RE.match(s):
            constraints.append((m.group(1), m.group(2).strip()))
        elif s.startswith(("- ", "* ")):
            constraints.append(("", s[2:].strip()))
    return {
        "purpose": purpose,
        "status": status_lines,
        "open_work": open_lines,
        "constraints": constraints,
        "references": ref_lines,
    }


def _parse_legacy_decisions(dec_path: Path, rep_path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    active: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    replaced: list[dict[str, Any]] = []

    if dec_path.is_file():
        topic = "general"
        in_index_comment = False
        for raw in split_lines(dec_path.read_text(encoding="utf-8", errors="replace")):
            line = raw.strip()
            if line.startswith("<!--"):
                in_index_comment = True
            if in_index_comment:
                if "-->" in line:
                    in_index_comment = False
                continue
            if line.startswith("## "):
                topic = line[3:].strip()
                continue
            if m_rej := _REJ_LINE_RE.match(line):
                rest = m_rej.group(2).strip()
                parts = [p.strip() for p in rest.split("·", 1)]
                proposal = parts[0].rstrip("：:")
                reason = parts[1] if len(parts) > 1 else rest
                rejected.append({"date": m_rej.group(1), "proposal": proposal, "reason": reason})
            elif m := _DEC_LINE_RE.match(line):
                title, body, quote = _extract_quote(m.group(3))
                active.append(
                    {
                        "id": m.group(1),
                        "date": m.group(2),
                        "topic": topic,
                        "title": title,
                        "body": body,
                        "quote": quote,
                        "status": "stable",
                        "replaced_by": "",
                    }
                )

    if rep_path.is_file():
        cur_replacer = ""
        for raw in split_lines(rep_path.read_text(encoding="utf-8", errors="replace")):
            line = raw.strip()
            if line.startswith("## "):
                if m_ja := _REP_HEAD_JA_RE.match(line):
                    cur_replacer = m_ja.group(2)
                elif m_en := _REP_HEAD_EN_RE.match(line):
                    cur_replacer = m_en.group(2)
                else:
                    cur_replacer = ""
                continue
            if m_rej := _REJ_LINE_RE.match(line):
                rest = m_rej.group(2).strip()
                parts = [p.strip() for p in rest.split("·", 1)]
                proposal = parts[0].rstrip("：:")
                reason = parts[1] if len(parts) > 1 else rest
                rejected.append({"date": m_rej.group(1), "proposal": proposal, "reason": reason})
            elif m := _DEC_LINE_RE.match(line):
                title, body, quote = _extract_quote(m.group(3))
                replaced.append(
                    {
                        "id": m.group(1),
                        "date": m.group(2),
                        "topic": "",
                        "title": title,
                        "body": body,
                        "quote": quote,
                        "status": "deprecated",
                        "replaced_by": cur_replacer,
                    }
                )
    return active, replaced, rejected


def _parse_legacy_logs(log_files: list[Path]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract (log_items, incidents) from LOG.md and log/YYYY-MM.md preserving full multi-line entries."""
    log_items: list[dict[str, Any]] = []
    incidents: list[dict[str, Any]] = []

    for lf in log_files:
        if not lf.is_file():
            continue
        blocks: list[tuple[str, str, list[str]]] = []
        cur_date = cur_head = ""
        cur_lines: list[str] = []
        for ln in split_lines(lf.read_text(encoding="utf-8", errors="replace")):
            if m := _LOG_HEAD_RE.match(ln.strip()):
                if cur_date:
                    blocks.append((cur_date, cur_head, cur_lines))
                cur_date, cur_head, cur_lines = m.group(1), m.group(2).strip(), []
            elif cur_date:
                cur_lines.append(ln)
        if cur_date:
            blocks.append((cur_date, cur_head, cur_lines))

        for day, head, body_lines in blocks:
            non_empty = [x.strip() for x in body_lines if x.strip()]
            body_text = "\n".join(non_empty).strip()
            is_minor = "軽微" in head or "minor" in head.lower()
            is_inc = head.lower().startswith("incident") and not is_minor
            rule = ""
            on_paths: list[str] = []
            for bl in body_lines:
                s = bl.strip().lstrip("-* ").strip()
                if m_r := re.match(r"^(?:指示|rule)[:：]\s*(.+)$", s, re.I):
                    rule = m_r.group(1).strip()
                elif m_o := re.match(r"^(?:対象|on)[:：]\s*(.+)$", s, re.I):
                    raw_on = m_o.group(1).strip()
                    if raw_on and raw_on not in ("なし", "none", "-"):
                        on_paths.extend(p.strip() for p in re.split(r"[、,\s]+", raw_on) if p.strip())
            if is_inc and (rule or on_paths):
                title = re.sub(r"^incident[:：]?\s*", "", head, flags=re.I).strip() or "Incident"
                incidents.append(
                    {
                        "date": day,
                        "title": title,
                        "what": body_text or title,
                        "rule": rule or title,
                        "on": on_paths,
                    }
                )
            else:
                kind = "Incident" if head.lower().startswith("incident") else ("Done" if "完了" in head else "Note")
                cleaned_parts = [ln.lstrip("-* ").strip() for ln in non_empty if ln.lstrip("-* ").strip()]
                if head and cleaned_parts:
                    joined = " / ".join(p for p in cleaned_parts if p != head)
                    summary = f"{head}: {joined}" if joined else head
                elif head:
                    summary = head
                elif cleaned_parts:
                    summary = " / ".join(cleaned_parts)
                else:
                    summary = "Entry"
                log_items.append({"date": day, "kind": kind, "summary": summary})
    return log_items, incidents


def _sanitize_markdown_links(
    body: str,
    bundle_root: Path,
    out_md: Path,
    *,
    src_file: Path | None = None,
    remap: dict[Path, Path] | None = None,
    valid_bundle_rels: set[str] | None = None,
) -> str:
    """Rewrite remapped internal links and backtick broken/escaping relative links in migrated prose."""
    def _replace(m: re.Match[str]) -> str:
        raw_target = m.group(1).strip()
        base_target, frag = (raw_target.split("#", 1) + [""])[:2]
        label = m.group(0)[1 : m.group(0).find("](")]
        if remap and src_file is not None and base_target and not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", base_target):
            cand = (src_file.parent / base_target).resolve()
            if cand in remap:
                rel_new = os.path.relpath(remap[cand], out_md.parent).replace(os.sep, "/")
                suffix = f"#{frag}" if frag else ""
                return f"[{label}]({rel_new}{suffix})"
        resolved, kind = resolve_okf_path(bundle_root, out_md, raw_target)
        if kind == "outside":
            return f"{label} (`{raw_target}`)"
        if kind == "in-bundle" and resolved is not None and not resolved.exists():
            rel_posix = resolved.relative_to(bundle_root).as_posix() if is_within(resolved, bundle_root) else ""
            if not (valid_bundle_rels and rel_posix in valid_bundle_rels):
                return f"{label} (`{raw_target}`)"
        return m.group(0)

    return MD_LINK_RE.sub(_replace, body)


def _extract_body_resource(body: str) -> str:
    """Extract DOI or URL from the metadata header block of a legacy ABSTRACT.md."""
    header_lines: list[str] = []
    for ln in split_lines(body)[:30]:
        s = ln.strip()
        if s.startswith("## "):
            break
        header_lines.append(s)
    url_fallback = ""
    for s in header_lines:
        if m_doi_ln := _BODY_DOI_LINE_RE.match(s):
            if m_doi := _DOI_EXTRACT_RE.search(m_doi_ln.group(1)):
                return f"https://doi.org/{m_doi.group(1).rstrip('.,;:')}"
        if not url_fallback:
            if m_url := _BODY_URL_LINE_RE.match(s):
                url_fallback = m_url.group(1).rstrip(".,;:")
    for s in header_lines:
        if "doi.org/" in s.lower():
            if m_doi := _DOI_EXTRACT_RE.search(s):
                return f"https://doi.org/{m_doi.group(1).rstrip('.,;:')}"
    return url_fallback


def _read_legacy_pages(item_dir: Path, ext_pages_dir: Path | None = None) -> str:
    direct = item_dir / "pages.txt"
    if direct.is_file():
        return direct.read_text(encoding="utf-8", errors="replace").strip()

    def _page_sort_key(p: Path) -> tuple[int, str]:
        m = _PAGE_NUM_RE.search(p.stem)
        return (int(m.group(1)) if m else 10**9, p.name)

    pages_dir = item_dir / ".pages"
    if pages_dir.is_dir():
        parts: list[str] = []
        for idx_p, pf in enumerate(sorted(pages_dir.glob("*.txt"), key=_page_sort_key), start=1):
            txt = pf.read_text(encoding="utf-8", errors="replace").strip()
            if not txt:
                continue
            if re.match(r"^(?:\[Page \d+\]|\[Slide \d+\]|=== Page \d+ ===)", txt, re.I):
                parts.append(txt)
            else:
                m = _PAGE_NUM_RE.search(pf.stem)
                pnum = int(m.group(1)) if m else idx_p
                parts.append(f"[Page {pnum}] {txt}")
        if parts:
            return "\n".join(parts)

    if ext_pages_dir is not None and ext_pages_dir.is_dir():
        txts = sorted(ext_pages_dir.glob("*.txt"), key=lambda p: p.name)
        parts = []
        multi = len(txts) > 1
        for tf in txts:
            raw = tf.read_text(encoding="utf-8", errors="replace")
            lines = [ln.strip() for ln in split_lines(raw) if ln.strip()]
            if not lines:
                continue
            if multi:
                parts.append(f"=== {tf.name} ===")
            for idx_p, ln in enumerate(lines, start=1):
                if re.match(r"^(?:\[Page \d+\]|\[Slide \d+\]|=== Page \d+ ===)", ln, re.I):
                    parts.append(ln)
                else:
                    parts.append(f"[Page {idx_p}] {ln}")
        if parts:
            return "\n".join(parts)
    return ""


def _migrate_bookshelf(
    shelf_src: Path,
    bundle_root: Path,
    *,
    pages_root: Path | None = None,
    copy_assets: bool,
    user: str,
    language: str = "ja",
    dry_run: bool,
    force: bool = False,
) -> dict[str, int]:
    count = verified_cnt = unverified_cnt = pages_cnt = skipped_cnt = 0
    if not shelf_src.is_dir():
        return {"items": 0, "verified": 0, "unverified": 0, "pages": 0, "skipped": 0}
    seen_slugs: set[tuple[str, str]] = set()
    for meta in sorted(shelf_src.rglob("*.md")):
        if meta.name not in ("ABSTRACT.md", "SUMMARY.md"):
            continue
        item_dir = meta.parent
        rel_dir = item_dir.relative_to(shelf_src)
        parts = rel_dir.parts
        raw_topic = "/".join(parts[:-1]) if len(parts) >= 2 else shelf_src.name
        topic = shelf_topic_slug(raw_topic)
        topic_parts = topic.split("/")
        out_dir = bundle_root / "bookshelf" / Path(*topic_parts)
        item_slug = slugify(item_dir.name, fallback="item", max_len=48)
        while (
            item_slug.lower() in RESERVED_STEMS
            or (topic, item_slug) in seen_slugs
            or (not dry_run and (out_dir / item_slug).is_dir() and not (out_dir / f"{item_slug}.md").is_file())
        ):
            item_slug = f"{item_slug}-{short_hash(str(rel_dir), 4)}"
        seen_slugs.add((topic, item_slug))

        out_md = out_dir / f"{item_slug}.md"
        if not force and out_md.exists():
            skipped_cnt += 1
            continue

        raw_text = meta.read_text(encoding="utf-8", errors="replace")
        fm_old, body_old, _ = split_frontmatter(raw_text)
        fm_old = fm_old or {}
        first_h1 = next((ln[2:].strip() for ln in split_lines(body_old) if ln.startswith("# ")), "")
        title = str(fm_old.get("title") or first_h1 or item_dir.name).strip()
        try:
            stype = normalize_shelf_type(str(fm_old.get("type") or fm_old.get("category") or "paper"))
        except ConfigError:
            stype = "Paper"
        count += 1
        unverified_cnt += 1

        ext_pages_dir = (pages_root / rel_dir) if pages_root is not None else None
        pages_text = _read_legacy_pages(item_dir, ext_pages_dir=ext_pages_dir)
        if pages_text:
            pages_cnt += 1
        if dry_run:
            continue

        ensure_safe_bundle_path(out_dir, bundle_root, label="migrated bookshelf topic")
        ensure_no_shelf_asset_collision(bundle_root, out_dir, topic)
        out_dir.mkdir(parents=True, exist_ok=True)
        sources: list[dict[str, Any]] = []
        resource = str(fm_old.get("doi") or fm_old.get("resource") or fm_old.get("url") or "").strip()
        if not resource:
            resource = _extract_body_resource(body_old)
        if resource and resource.startswith("10."):
            resource = f"https://doi.org/{resource}"
        if resource:
            sources.append({"id": "source", "resource": resource, "title": title})
        asset_dir = ensure_safe_bundle_path(out_dir / item_slug, bundle_root, label="migrated bookshelf asset dir")
        if pages_text:
            asset_dir.mkdir(parents=True, exist_ok=True)
            pages_out = ensure_safe_bundle_path(asset_dir / "pages.txt", bundle_root, label="migrated pages.txt")
            atomic_write(pages_out, pages_text.rstrip() + "\n")
            sources.append({"id": "pages", "resource": f"./{item_slug}/pages.txt", "title": "Extracted text"})
        for bin_f in sorted(item_dir.iterdir()):
            if bin_f.is_file() and bin_f.suffix.lower() in (".pdf", ".pptx", ".docx", ".xlsx"):
                if copy_assets:
                    asset_dir.mkdir(parents=True, exist_ok=True)
                    dst_bin = ensure_safe_bundle_path(asset_dir / bin_f.name, bundle_root, label="migrated bookshelf asset")
                    _copy_shared_file(bin_f, dst_bin)
                    sources.append({"id": "file", "resource": f"./{item_slug}/{bin_f.name}", "title": bin_f.name})
                else:
                    ext_uri = bin_f.resolve().as_uri()
                    if not resource:
                        resource = ext_uri
                    sources.append({"id": "file", "resource": ext_uri, "title": bin_f.name})

        now_iso = utc_now_iso()
        fm_new: dict[str, Any] = {
            "type": stype,
            "title": title,
            "description": str(fm_old.get("description") or title).strip()[:160],
            "tags": list(dict.fromkeys([stype.lower(), *topic_parts])),
            "status": "stable",
            "generated": {"by": "agent/labmemo-migrate", "at": now_iso},
        }
        if resource:
            fm_new["resource"] = resource
        if sources:
            fm_new["sources"] = sources
        body_clean = body_old.strip() or format_shelf_body(title, language=language)
        body_clean = _sanitize_markdown_links(body_clean, bundle_root, out_md)
        ensure_safe_bundle_path(out_md, bundle_root, label="migrated bookshelf record")
        atomic_write(out_md, dump_frontmatter(fm_new, body_clean))
    return {"items": count, "verified": verified_cnt, "unverified": unverified_cnt, "pages": pages_cnt, "skipped": skipped_cnt}


def _migrate_knowledge(know_src: Path, bundle_root: Path, *, dry_run: bool, force: bool = False) -> tuple[int, int]:
    if not know_src.is_dir():
        return 0, 0
    cnt = skipped = 0
    used_paths: set[Path] = set()
    planned: list[tuple[Path, str, Path]] = []
    remap: dict[Path, Path] = {}
    for md in sorted(know_src.rglob("*.md")):
        if md.name.upper() == "INDEX.MD" or any(p.startswith(".") for p in md.relative_to(know_src).parts):
            continue
        rel_parts = md.relative_to(know_src).parts
        sub = slugify(rel_parts[0], fallback="general", max_len=36) if len(rel_parts) >= 2 else ""
        base_slug = slugify(md.stem, fallback="note", max_len=48)
        out_dir = (bundle_root / "notes" / sub) if sub else (bundle_root / "notes")
        slug = base_slug
        i = 2
        while slug.lower() in RESERVED_STEMS or (out_dir / f"{slug}.md") in used_paths:
            slug = f"{base_slug}-{i}"
            i += 1
        out_md = out_dir / f"{slug}.md"
        used_paths.add(out_md)
        remap[md.resolve()] = out_md
        planned.append((md, sub, out_md))

    for md, sub, out_md in planned:
        if not force and out_md.exists():
            skipped += 1
            continue
        cnt += 1
        if dry_run:
            continue
        raw = md.read_text(encoding="utf-8", errors="replace")
        fm_old, body_old, _ = split_frontmatter(raw)
        first_h1 = next((ln[2:].strip() for ln in split_lines(body_old) if ln.startswith("# ")), "")
        title = str((fm_old or {}).get("title") or first_h1 or md.stem).strip()
        ensure_safe_bundle_path(out_md, bundle_root, label="migrated note")
        out_md.parent.mkdir(parents=True, exist_ok=True)
        fm_new = {
            "type": "Note",
            "title": title,
            "description": str((fm_old or {}).get("description") or title).strip()[:160],
            "tags": [sub] if sub else [],
            "status": "stable",
            "generated": {"by": "agent/labmemo-migrate", "at": utc_now_iso()},
        }
        body_clean = _sanitize_markdown_links(
            body_old.strip() or title, bundle_root, out_md, src_file=md, remap=remap
        )
        atomic_write(out_md, dump_frontmatter(fm_new, body_clean))
    return cnt, skipped


def migrate_project(
    old_root: str | Path,
    dest_bundle: str | Path,
    *,
    project_name: str = "",
    bookshelf_dir: str | Path | None = None,
    pages_dir: str | Path | None = None,
    knowledge_dir: str | Path | None = None,
    copy_assets: bool = False,
    user: str = "user",
    language: str = "ja",
    dry_run: bool = False,
    force: bool = False,
    reindex: bool = True,
) -> dict[str, Any]:
    """Read-only migration of one legacy labmemo project into an OKF v0.3 bundle."""
    src = Path(old_root).expanduser().resolve()
    if not src.is_dir():
        raise ConfigError(f"Source project directory not found: {src}")
    proj = validate_project_name(project_name.strip() or src.name)
    bundle_root = Path(dest_bundle).expanduser().resolve()
    if is_within(bundle_root, src) or is_within(src, bundle_root):
        raise ConfigError(f"Destination bundle {bundle_root} must not overlap source directory {src}")
    if not dry_run and not force and (bundle_root / "projects" / proj / "index.md").exists():
        raise ConfigError(
            f"Project {proj!r} already exists in {bundle_root}; pass --force to overwrite"
        )

    agents = _parse_legacy_agents(src / "AGENTS.md")
    active_dec, replaced_dec, rejected = _parse_legacy_decisions(
        src / "DECISIONS.md", src / "log" / "decisions_replaced.md"
    )
    log_files = [src / "LOG.md"] + sorted((src / "log").glob("20??-??.md")) if (src / "log").is_dir() else [src / "LOG.md"]
    log_items, incidents = _parse_legacy_logs(log_files)

    # Pre-assign deterministic relative paths per item (active IDs take precedence in id_to_rel)
    id_to_topic: dict[str, str] = {}
    id_to_rel: dict[str, str] = {}
    used_paths: set[str] = set()

    def _assign_slug(topic_slug: str, item: dict[str, Any]) -> str:
        base = slugify(f"{item['id'].lower()}-{item['title']}", fallback=item["id"].lower(), max_len=48)
        cand = f"projects/{proj}/decisions/{topic_slug}/{base}.md"
        i = 2
        while base.lower() in RESERVED_STEMS or cand in used_paths:
            cand = f"projects/{proj}/decisions/{topic_slug}/{base}-{i}.md"
            i += 1
        used_paths.add(cand)
        return cand

    topic_titles: dict[str, str] = {}
    for item in active_dec:
        tslug = slugify(item["topic"], fallback="general", max_len=36)
        rel = _assign_slug(tslug, item)
        item["topic_slug"] = tslug
        item["rel"] = rel
        id_to_topic.setdefault(item["id"], tslug)
        id_to_rel.setdefault(item["id"], rel)
        if item["topic"] and item["topic"] != "general":
            topic_titles.setdefault(tslug, item["topic"])

    rep_map = {r["id"]: r for r in replaced_dec}
    for item in replaced_dec:
        cur_id = item["replaced_by"]
        seen = {item["id"]}
        resolved_topic = "replaced"
        while cur_id and cur_id not in seen:
            seen.add(cur_id)
            if cur_id in id_to_topic:
                resolved_topic = id_to_topic[cur_id]
                break
            nxt = rep_map.get(cur_id)
            cur_id = nxt["replaced_by"] if nxt else ""
        rel = _assign_slug(resolved_topic, item)
        item["topic_slug"] = resolved_topic
        item["rel"] = rel
        id_to_topic.setdefault(item["id"], resolved_topic)
        id_to_rel.setdefault(item["id"], rel)

    def _run_write() -> tuple[dict[str, int], tuple[int, int]]:
        shelf_stats_inner = _migrate_bookshelf(
            Path(bookshelf_dir).expanduser().resolve() if bookshelf_dir else Path("__nonexistent__"),
            bundle_root,
            pages_root=Path(pages_dir).expanduser().resolve() if pages_dir else None,
            copy_assets=copy_assets,
            user=user,
            language=language,
            dry_run=dry_run,
            force=force,
        )
        know_stats_inner = _migrate_knowledge(
            Path(knowledge_dir).expanduser().resolve() if knowledge_dir else Path("__nonexistent__"),
            bundle_root,
            dry_run=dry_run,
            force=force,
        )
        return shelf_stats_inner, know_stats_inner

    if dry_run:
        shelf_stats, (know_count, know_skipped) = _run_write()
        return {
            "project": proj,
            "source": str(src),
            "destination": str(bundle_root),
            "dry_run": True,
            "counts": {
                "active_decisions": len(active_dec),
                "replaced_decisions": len(replaced_dec),
                "rejected": len(rejected),
                "constraints": len(agents["constraints"]),
                "incidents": len(incidents),
                "log_entries": len(log_items),
                "bookshelf": shelf_stats,
                "notes": know_count,
                "skipped": shelf_stats["skipped"] + know_skipped,
            },
            "validation": None,
        }

    with locked_bundle(bundle_root):
        init_bundle(bundle_root, language=language, reindex=False)
        init_project(bundle_root, proj, purpose=agents["purpose"], repo_link="", language=language, reindex=False)
        shelf_stats, (know_count, know_skipped) = _run_write()

        # Write projects/<proj>/index.md (1-screen summary; older status lines go to searchable log/0000-00.md if > 6)
        is_ja = language.startswith("ja")
        status_keep = agents["status"][:6]
        status_arch = agents["status"][6:]
        if status_arch:
            arch_dir = ensure_safe_bundle_path(bundle_root / "projects" / proj / "log", bundle_root, label="migrated log archive")
            arch_dir.mkdir(parents=True, exist_ok=True)
            arch_bullets = [f"* **Status**: {ln.lstrip('-* ').strip()}" for ln in status_arch if ln.strip()]
            atomic_write(
                ensure_safe_bundle_path(arch_dir / "0000-00.md", bundle_root, label="migrated log archive file"),
                "# Migrated Historical Status\n\n## 0000-00-00\n" + "\n".join(arch_bullets) + "\n",
            )

        if is_ja:
            idx_lines = [
                f"# {proj}",
                "",
                "## 目的と結論",
                "",
                agents["purpose"] or "（移行元 AGENTS.md から抽出）",
                "",
                "## 現在の状態",
                "",
                *([ln if ln.startswith(("- ", "* ")) else f"- {ln}" for ln in status_keep] or ["- 移行済み。"]),
                "",
                "## 残課題",
                "",
                *(agents["open_work"] or ["- なし"]),
                "",
                "## 正本・関連リンク",
                "",
                *([ln if ln.startswith(("- ", "* ")) else f"- {ln}" for ln in agents["references"]] or ["- なし"]),
                "",
                "## 目次",
                "",
            ]
        else:
            idx_lines = [
                f"# {proj}",
                "",
                "## Purpose and Conclusion",
                "",
                agents["purpose"] or "(Extracted from legacy AGENTS.md)",
                "",
                "## Current State",
                "",
                *([ln if ln.startswith(("- ", "* ")) else f"- {ln}" for ln in status_keep] or ["- Migrated."]),
                "",
                "## Open Work",
                "",
                *(agents["open_work"] or ["- None"]),
                "",
                "## Sources and Links",
                "",
                *([ln if ln.startswith(("- ", "* ")) else f"- {ln}" for ln in agents["references"]] or ["- None"]),
                "",
                "## Contents",
                "",
            ]
        atomic_write(
            ensure_safe_bundle_path(bundle_root / "projects" / proj / "index.md", bundle_root, label="migrated project index"),
            "\n".join(idx_lines) + "\n",
        )

        # Write projects/<proj>/rules/constraints.md (imported records stay unverified until human review)
        if agents["constraints"]:
            now_iso = utc_now_iso()
            c_fm = {
                "type": "Rule",
                "title": f"{proj} プロジェクト固有の制約" if is_ja else f"{proj} project constraints",
                "description": (
                    f"圧縮後も常に守る {proj} の不変条件（{len(agents['constraints'])} 件）。"
                    if is_ja
                    else f"Invariant constraints for {proj} preserved across compaction ({len(agents['constraints'])} items)."
                ),
                "status": "stable",
                "generated": {"by": "agent/labmemo-migrate", "at": now_iso},
                BULLET_TRUST_KEY: BULLET_TRUST_PER_BULLET,
            }
            c_lines = [
                format_unverified_bullet_line(f"- {txt} <!-- legacy: {sid} -->" if sid else f"- {txt}")
                for sid, txt in agents["constraints"]
            ]
            atomic_write(
                ensure_safe_bundle_path(
                    bundle_root / "projects" / proj / "rules" / "constraints.md", bundle_root, label="migrated constraints"
                ),
                dump_frontmatter(c_fm, "\n".join(c_lines)),
            )

        # Map each replacer ID to the set of legacy IDs it superseded (to avoid false self-dependency)
        superseded_by_id: dict[str, set[str]] = {}
        for r_item in replaced_dec:
            if r_item["replaced_by"]:
                superseded_by_id.setdefault(r_item["replaced_by"], set()).add(r_item["id"])

        # Write decisions (active + replaced with superseded_by)
        valid_dec_rels = set(id_to_rel.values())
        for item in active_dec + replaced_dec:
            rel = item["rel"]
            out_p = ensure_safe_bundle_path(bundle_root / rel, bundle_root, label="migrated decision")
            out_p.parent.mkdir(parents=True, exist_ok=True)
            ts = f"{item['date']}T00:00:00Z"
            own_replaced = superseded_by_id.get(item["id"], set())
            depends: list[str] = []
            for ref_id in dict.fromkeys(_LEGACY_ID_RE.findall(item["body"])):
                if (
                    ref_id != item["id"]
                    and ref_id != item["replaced_by"]
                    and ref_id not in own_replaced
                    and ref_id in id_to_rel
                ):
                    depends.append("/" + id_to_rel[ref_id])
            fm: dict[str, Any] = {
                "type": "Decision",
                "title": item["title"],
                "description": item["title"],
                "tags": [item["topic_slug"], item["id"].lower()],
                "status": item["status"],
                "generated": {"by": "agent/labmemo-migrate", "at": ts},
            }
            if item["status"] == "deprecated" and item["replaced_by"] in id_to_rel:
                fm["superseded_by"] = "/" + id_to_rel[item["replaced_by"]]
            if item["quote"]:
                fm["x-labmemo-quote"] = item["quote"]
            if depends:
                fm["x-labmemo-depends"] = depends[:12]
            body = format_decision_body(
                item["body"],
                depends=depends[:12],
                quote=item["quote"],
                language=language,
            )
            body = _sanitize_markdown_links(body, bundle_root, out_p, valid_bundle_rels=valid_dec_rels)
            atomic_write(out_p, dump_frontmatter(fm, body))

        # Write rejected (collision-safe)
        rej_dir = ensure_safe_bundle_path(
            bundle_root / "projects" / proj / "decisions" / "rejected", bundle_root, label="migrated rejected dir"
        )
        if rejected:
            rej_dir.mkdir(parents=True, exist_ok=True)
            used_rej: set[Path] = set()
            for idx_i, item in enumerate(rejected, start=1):
                base_r = slugify(f"rej-{idx_i}-{item['proposal']}", fallback=f"rejected-{idx_i}", max_len=48)
                rslug = base_r
                k = 2
                while rslug.lower() in RESERVED_STEMS or (rej_dir / f"{rslug}.md") in used_rej:
                    rslug = f"{base_r}-{k}"
                    k += 1
                out_r = ensure_safe_bundle_path(rej_dir / f"{rslug}.md", bundle_root, label="migrated rejected")
                used_rej.add(out_r)
                ts = f"{item['date']}T00:00:00Z"
                fm = {
                    "type": "Rejected",
                    "title": item["proposal"][:80],
                    "description": item["proposal"][:120],
                    "tags": ["rejected"],
                    "status": "stable",
                    "generated": {"by": "agent/labmemo-migrate", "at": ts},
                }
                body = format_rejected_body(item["proposal"], item["reason"], language=language)
                atomic_write(out_r, dump_frontmatter(fm, body))

        # Write incidents (collision-safe for same-day non-ASCII titles)
        inc_dir = ensure_safe_bundle_path(
            bundle_root / "projects" / proj / "incidents", bundle_root, label="migrated incidents dir"
        )
        if incidents:
            inc_dir.mkdir(parents=True, exist_ok=True)
            used_inc: set[Path] = set()
            for idx_i, item in enumerate(incidents, start=1):
                base_i = slugify(f"{item['date']}-{item['title']}", fallback=f"incident-{idx_i}", max_len=48)
                if base_i == item["date"]:
                    base_i = f"{item['date']}-{short_hash(item['title'], 6)}"
                islug = base_i
                k = 2
                while islug.lower() in RESERVED_STEMS or (inc_dir / f"{islug}.md") in used_inc:
                    islug = f"{base_i}-{k}"
                    k += 1
                out_i = ensure_safe_bundle_path(inc_dir / f"{islug}.md", bundle_root, label="migrated incident")
                used_inc.add(out_i)
                ts = f"{item['date']}T00:00:00Z"
                fm = {
                    "type": "Incident",
                    "title": item["title"][:80],
                    "description": item["rule"][:120],
                    "tags": ["incident"],
                    "status": "stable",
                    "generated": {"by": "agent/labmemo-migrate", "at": ts},
                    "x-labmemo-rule": item["rule"],
                }
                if item["on"]:
                    fm["x-labmemo-on"] = item["on"]
                body = format_incident_body(item["what"], "", item["rule"], language=language)
                atomic_write(out_i, dump_frontmatter(fm, body))

        # Write newest-first log.md (current month) + log/YYYY-MM.md (older months)
        by_day: dict[str, list[dict[str, Any]]] = {}
        for li in log_items:
            by_day.setdefault(li["date"], []).append(li)
        if by_day:
            latest_ym = max(by_day)[:7]
            cur_lines = [f"# {proj} Update Log", ""]
            old_by_ym: dict[str, list[str]] = {}
            for day in sorted(by_day.keys(), reverse=True):
                ym = day[:7]
                block = [f"## {day}"] + [f"* **{x['kind']}**: {x['summary']}" for x in by_day[day]] + [""]
                if ym == latest_ym:
                    cur_lines.extend(block)
                else:
                    old_by_ym.setdefault(ym, [f"# {proj} Update Log ({ym})", ""]).extend(block)
            atomic_write(bundle_root / "projects" / proj / "log.md", "\n".join(cur_lines).rstrip() + "\n")
            if old_by_ym:
                arch_dir = bundle_root / "projects" / proj / "log"
                arch_dir.mkdir(parents=True, exist_ok=True)
                for ym, bl in old_by_ym.items():
                    atomic_write(arch_dir / f"{ym}.md", "\n".join(bl).rstrip() + "\n")

        # Seed human-readable topic headings before regenerate_indexes so Level-1 TOC preserves them
        dec_root = bundle_root / "projects" / proj / "decisions"
        for tslug, orig_title in topic_titles.items():
            tidx = dec_root / tslug / "index.md"
            if tidx.parent.is_dir() and not tidx.exists():
                atomic_write(tidx, f"# {orig_title}\n")
        if rejected and rej_dir.is_dir() and not (rej_dir / "index.md").exists():
            atomic_write(rej_dir / "index.md", f"# {'却下した案' if is_ja else 'Rejected proposals'}\n")

        validation: dict[str, Any] | None = None
        if reindex:
            regenerate_indexes(bundle_root, language=language)
            validation = validate_bundle(bundle_root)

    return {
        "project": proj,
        "source": str(src),
        "destination": str(bundle_root),
        "dry_run": False,
        "counts": {
            "active_decisions": len(active_dec),
            "replaced_decisions": len(replaced_dec),
            "rejected": len(rejected),
            "constraints": len(agents["constraints"]),
            "incidents": len(incidents),
            "log_entries": len(log_items),
            "bookshelf": shelf_stats,
            "notes": know_count,
            "skipped": shelf_stats["skipped"] + know_skipped,
        },
        "validation": validation,
    }
