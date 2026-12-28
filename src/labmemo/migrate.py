"""Non-destructive migration from legacy labmemo (AGENTS.md/DECISIONS.md/LOG.md/bookshelf/knowledge) to OKF v0.3."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from .config import ConfigError, atomic_write
from .okf import (
    MD_LINK_RE,
    dump_frontmatter,
    format_decision_body,
    format_incident_body,
    format_rejected_body,
    init_bundle,
    init_project,
    regenerate_indexes,
    resolve_okf_path,
    split_frontmatter,
    utc_now_iso,
    utc_today,
    validate_bundle,
)
from .shelf import format_shelf_body, normalize_shelf_type
from .text import short_hash, slugify, split_lines

_DEC_LINE_RE = re.compile(r"^(D\d+)\s+(\d{4}-\d{2}-\d{2})\s+(.*)$")
_REJ_LINE_RE = re.compile(r"^×\s+(\d{4}-\d{2}-\d{2})(?:〜\d{2})?\s*(?:·\s*)?(.*)$")
_REP_HEAD_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\s+(D\d+)\s*(?:で置き換え|replaced by)", re.I)
_RULE_LINE_RE = re.compile(r"^(S\d+)\s+(.+)$")
_LOG_HEAD_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\s*(.*)$")
_LEGACY_ID_RE = re.compile(r"\bD\d+\b")
_UNREAD_RE = re.compile(r"(?:未読|abstract\s*only|unread|要本文確認)", re.I)


def _extract_quote(rest: str) -> tuple[str, str, str]:
    """Return (title_hint, body, quote) from a legacy DECISIONS.md line payload."""
    text = rest.strip()
    quote = ""
    if m_q := re.search(r"·\s*(「.*」|質問への回答.*|質問への答え.*|\"[^\"]+\")\s*$", text):
        quote = m_q.group(1).strip()
        text = text[: m_q.start()].strip()
    elif m_q2 := re.search(r"(「[^」]+」(?:\s*[「（(].*)?)\s*$", text):
        quote = m_q2.group(1).strip()
        text = text[: m_q2.start()].strip()
    text = re.sub(r"^·\s*(?:決定\s*·\s*)?", "", text).strip()
    text = re.sub(r"^D\d+(?:[・,、\s]+D\d+)*\s*を置き換え[:：]?\s*", "", text).strip()
    title = ""
    if m_t := re.match(r"^【([^】]+)】\s*(.*)$", text):
        title = m_t.group(1).strip()
        text = m_t.group(2).strip() or title
    elif m_t2 := re.match(r"^\[([^\]]+)\]\s*(.*)$", text):
        title = m_t2.group(1).strip()
        text = m_t2.group(2).strip() or title
    if not title:
        first = re.split(r"[。.\n]", text, maxsplit=1)[0].strip()
        title = first[:60].rstrip("、,・ ")
    return title, text, quote


def _parse_legacy_agents(path: Path) -> dict[str, Any]:
    """Parse legacy AGENTS.md into purpose, status, open_work, constraints, references."""
    if not path.is_file():
        return {"purpose": "", "status": [], "open_work": [], "constraints": [], "references": []}
    sections: dict[str, list[str]] = {}
    cur = "header"
    for ln in split_lines(path.read_text(encoding="utf-8", errors="replace")):
        if ln.startswith("## "):
            cur = ln[3:].strip()
            sections.setdefault(cur, [])
        else:
            sections.setdefault(cur, []).append(ln)

    def _get(*names: str) -> list[str]:
        for k, v in sections.items():
            if any(n.lower() in k.lower() for n in names):
                return [x for x in v if x.strip()]
        return []

    purpose = "\n".join(_get("目的", "purpose")).strip()
    status_lines = [
        ln for ln in _get("現状", "status") if not ln.startswith("各項目は先頭の 1 文")
    ]
    open_lines = _get("今後の作業", "open", "todo")
    ref_lines = _get("参照先", "正本", "reference", "source")

    constraints: list[tuple[str, str]] = []
    for ln in _get("固有の制約", "制約", "constraint"):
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
            if topic in ("却下", "Rejected"):
                if m := _REJ_LINE_RE.match(line):
                    rest = m.group(2).strip()
                    parts = [p.strip() for p in rest.split("·", 1)]
                    proposal = parts[0].rstrip("：:")
                    reason = parts[1] if len(parts) > 1 else rest
                    rejected.append({"date": m.group(1), "proposal": proposal, "reason": reason})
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
            if m_h := _REP_HEAD_RE.match(line):
                cur_replacer = m_h.group(2)
                continue
            if m := _DEC_LINE_RE.match(line):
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
    """Extract (log_items, incidents) from LOG.md and log/YYYY-MM.md."""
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
            body_text = "\n".join(x.strip() for x in body_lines if x.strip()).strip()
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
                summary = head or (body_text[:140] if body_text else "Entry")
                if body_text and len(summary) < 80:
                    first_b = body_text.splitlines()[0].lstrip("-* ").strip()
                    if first_b and first_b not in summary:
                        summary = f"{summary}: {first_b[:140]}"
                log_items.append({"date": day, "kind": kind, "summary": summary})
    return log_items, incidents


def _migrate_bookshelf(
    shelf_src: Path,
    bundle_root: Path,
    *,
    copy_assets: bool,
    user: str,
    language: str = "ja",
    dry_run: bool,
) -> dict[str, int]:
    count = verified_cnt = unverified_cnt = pages_cnt = 0
    if not shelf_src.is_dir():
        return {"items": 0, "verified": 0, "unverified": 0, "pages": 0}
    seen_slugs: set[tuple[str, str]] = set()
    for meta in sorted(shelf_src.rglob("*.md")):
        if meta.name not in ("ABSTRACT.md", "SUMMARY.md"):
            continue
        item_dir = meta.parent
        rel_dir = item_dir.relative_to(shelf_src)
        parts = rel_dir.parts
        topic = slugify(parts[0] if len(parts) >= 2 else shelf_src.name, fallback="general", max_len=36)
        item_slug = slugify(item_dir.name, fallback="item", max_len=48)
        while (topic, item_slug) in seen_slugs:
            item_slug = f"{item_slug}-{short_hash(str(rel_dir), 4)}"
        seen_slugs.add((topic, item_slug))

        raw_text = meta.read_text(encoding="utf-8", errors="replace")
        fm_old, body_old, _ = split_frontmatter(raw_text)
        fm_old = fm_old or {}
        first_h1 = next((ln[2:].strip() for ln in split_lines(body_old) if ln.startswith("# ")), "")
        title = str(fm_old.get("title") or first_h1 or item_dir.name).strip()
        stype = normalize_shelf_type(str(fm_old.get("type") or fm_old.get("category") or "paper"))
        is_unread = bool(_UNREAD_RE.search(raw_text))
        count += 1
        if is_unread:
            unverified_cnt += 1
        else:
            verified_cnt += 1

        pages_cands = [item_dir / "pages.txt"]
        if (item_dir / ".pages").is_dir():
            pages_cands.extend(sorted((item_dir / ".pages").glob("*.txt")))
        pages_src = next((p for p in pages_cands if p.is_file()), None)
        if pages_src:
            pages_cnt += 1
        if dry_run:
            continue

        out_dir = bundle_root / "bookshelf" / topic
        out_dir.mkdir(parents=True, exist_ok=True)
        sources: list[dict[str, Any]] = []
        resource = str(fm_old.get("doi") or fm_old.get("resource") or fm_old.get("url") or "").strip()
        if resource and resource.startswith("10."):
            resource = f"https://doi.org/{resource}"
        if resource:
            sources.append({"id": "source", "resource": resource, "title": title})
        asset_dir = out_dir / item_slug
        if pages_src:
            asset_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pages_src, asset_dir / "pages.txt")
            sources.append({"id": "pages", "resource": f"./{item_slug}/pages.txt", "title": "Extracted text"})
        if copy_assets:
            for bin_f in sorted(item_dir.iterdir()):
                if bin_f.is_file() and bin_f.suffix.lower() in (".pdf", ".pptx", ".docx", ".xlsx"):
                    asset_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(bin_f, asset_dir / bin_f.name)
                    sources.append({"id": "file", "resource": f"./{item_slug}/{bin_f.name}", "title": bin_f.name})

        now_iso = utc_now_iso()
        fm_new: dict[str, Any] = {
            "type": stype,
            "title": title,
            "description": str(fm_old.get("description") or title).strip()[:160],
            "tags": [stype.lower(), topic],
            "status": "stable",
            "generated": {"by": "agent/labmemo-migrate", "at": now_iso},
        }
        if resource:
            fm_new["resource"] = resource
        if not is_unread:
            fm_new["verified"] = {"by": f"human:{user}", "at": now_iso}
        if sources:
            fm_new["sources"] = sources
        body_clean = body_old.strip() or format_shelf_body(title, language=language)
        out_md = out_dir / f"{item_slug}.md"

        def _sanitize_link(m: re.Match[str]) -> str:
            target = m.group(1).strip()
            resolved, kind = resolve_okf_path(bundle_root, out_md, target)
            if kind == "outside" or (kind == "in-bundle" and resolved is not None and not resolved.exists()):
                label = m.group(0)[1 : m.group(0).find("](")]
                return f"{label} (`{target}`)"
            return m.group(0)

        body_clean = MD_LINK_RE.sub(_sanitize_link, body_clean)
        atomic_write(out_md, dump_frontmatter(fm_new, body_clean))
    return {"items": count, "verified": verified_cnt, "unverified": unverified_cnt, "pages": pages_cnt}


def _migrate_knowledge(know_src: Path, bundle_root: Path, *, dry_run: bool) -> int:
    if not know_src.is_dir():
        return 0
    cnt = 0
    for md in sorted(know_src.rglob("*.md")):
        if md.name.upper() == "INDEX.MD" or any(p.startswith(".") for p in md.relative_to(know_src).parts):
            continue
        cnt += 1
        if dry_run:
            continue
        raw = md.read_text(encoding="utf-8", errors="replace")
        fm_old, body_old, _ = split_frontmatter(raw)
        first_h1 = next((ln[2:].strip() for ln in split_lines(body_old) if ln.startswith("# ")), "")
        title = str((fm_old or {}).get("title") or first_h1 or md.stem).strip()
        rel_parts = md.relative_to(know_src).parts
        sub = slugify(rel_parts[0], fallback="general", max_len=36) if len(rel_parts) >= 2 else ""
        slug = slugify(md.stem, fallback="note", max_len=48)
        out_dir = (bundle_root / "notes" / sub) if sub else (bundle_root / "notes")
        out_dir.mkdir(parents=True, exist_ok=True)
        fm_new = {
            "type": "Note",
            "title": title,
            "description": str((fm_old or {}).get("description") or title).strip()[:160],
            "tags": [sub] if sub else [],
            "status": "stable",
            "generated": {"by": "agent/labmemo-migrate", "at": utc_now_iso()},
        }
        atomic_write(out_dir / f"{slug}.md", dump_frontmatter(fm_new, body_old.strip() or title))
    return cnt


def migrate_project(
    old_root: str | Path,
    dest_bundle: str | Path,
    *,
    project_name: str = "",
    bookshelf_dir: str | Path | None = None,
    knowledge_dir: str | Path | None = None,
    copy_assets: bool = False,
    user: str = "user",
    language: str = "ja",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Read-only migration of one legacy labmemo project into an OKF v0.3 bundle."""
    src = Path(old_root).expanduser().resolve()
    if not src.is_dir():
        raise ConfigError(f"Source project directory not found: {src}")
    proj = project_name.strip() or src.name
    bundle_root = Path(dest_bundle).expanduser().resolve()

    agents = _parse_legacy_agents(src / "AGENTS.md")
    active_dec, replaced_dec, rejected = _parse_legacy_decisions(
        src / "DECISIONS.md", src / "log" / "decisions_replaced.md"
    )
    log_files = [src / "LOG.md"] + sorted((src / "log").glob("20??-??.md")) if (src / "log").is_dir() else [src / "LOG.md"]
    log_items, incidents = _parse_legacy_logs(log_files)

    # Pre-assign deterministic relative paths for every decision ID (active + replaced)
    id_to_topic: dict[str, str] = {}
    id_to_rel: dict[str, str] = {}
    used_paths: set[str] = set()

    def _assign_slug(topic_slug: str, item: dict[str, Any]) -> str:
        base = slugify(f"{item['id'].lower()}-{item['title']}", fallback=item["id"].lower(), max_len=48)
        cand = f"projects/{proj}/decisions/{topic_slug}/{base}.md"
        i = 2
        while cand in used_paths:
            cand = f"projects/{proj}/decisions/{topic_slug}/{base}-{i}.md"
            i += 1
        used_paths.add(cand)
        return cand

    topic_titles: dict[str, str] = {}
    for item in active_dec:
        tslug = slugify(item["topic"], fallback="general", max_len=36)
        id_to_topic[item["id"]] = tslug
        id_to_rel[item["id"]] = _assign_slug(tslug, item)
        if item["topic"] and item["topic"] != "general":
            topic_titles.setdefault(tslug, item["topic"])

    # Resolve replaced decisions' topics by walking replacement chain to active decision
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
        id_to_topic[item["id"]] = resolved_topic
        id_to_rel[item["id"]] = _assign_slug(resolved_topic, item)

    shelf_stats = _migrate_bookshelf(
        Path(bookshelf_dir).expanduser().resolve() if bookshelf_dir else Path("__nonexistent__"),
        bundle_root,
        copy_assets=copy_assets,
        user=user,
        language=language,
        dry_run=dry_run,
    )
    know_count = _migrate_knowledge(
        Path(knowledge_dir).expanduser().resolve() if knowledge_dir else Path("__nonexistent__"),
        bundle_root,
        dry_run=dry_run,
    )

    report: dict[str, Any] = {
        "project": proj,
        "source": str(src),
        "destination": str(bundle_root),
        "dry_run": dry_run,
        "counts": {
            "active_decisions": len(active_dec),
            "replaced_decisions": len(replaced_dec),
            "rejected": len(rejected),
            "constraints": len(agents["constraints"]),
            "incidents": len(incidents),
            "log_entries": len(log_items),
            "bookshelf": shelf_stats,
            "notes": know_count,
            "skipped": 0,
        },
        "validation": None,
    }
    if dry_run:
        return report

    init_bundle(bundle_root, language=language)
    init_project(bundle_root, proj, purpose=agents["purpose"], repo_link="", language=language)

    # Write projects/<proj>/index.md (1-screen summary; older status lines go to log/0000-00.md if > 6)
    is_ja = language.startswith("ja")
    status_keep = agents["status"][:6]
    status_arch = agents["status"][6:]
    if status_arch:
        arch_dir = bundle_root / "projects" / proj / "log"
        arch_dir.mkdir(parents=True, exist_ok=True)
        atomic_write(arch_dir / "0000-00.md", "# Migrated Historical Status\n\n" + "\n".join(status_arch) + "\n")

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
            *([ln if ln.startswith(("- ", "* ")) else f"- {ln}" for ln in agents["references"][:8]] or ["- なし"]),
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
            *([ln if ln.startswith(("- ", "* ")) else f"- {ln}" for ln in agents["references"][:8]] or ["- None"]),
            "",
            "## Contents",
            "",
        ]
    atomic_write(bundle_root / "projects" / proj / "index.md", "\n".join(idx_lines) + "\n")

    # Write projects/<proj>/rules/constraints.md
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
            "verified": {"by": f"human:{user}", "at": now_iso},
        }
        c_lines = [
            f"- {txt} <!-- legacy: {sid} -->" if sid else f"- {txt}"
            for sid, txt in agents["constraints"]
        ]
        atomic_write(bundle_root / "projects" / proj / "rules" / "constraints.md", dump_frontmatter(c_fm, "\n".join(c_lines)))

    # Map each replacer ID to the set of legacy IDs it superseded (to avoid false self-dependency)
    superseded_by_id: dict[str, set[str]] = {}
    for r_item in replaced_dec:
        if r_item["replaced_by"]:
            superseded_by_id.setdefault(r_item["replaced_by"], set()).add(r_item["id"])

    # Write decisions (active + replaced with superseded_by)
    for item in active_dec + replaced_dec:
        rel = id_to_rel[item["id"]]
        out_p = bundle_root / rel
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
            "tags": [id_to_topic[item["id"]], item["id"].lower()],
            "status": item["status"],
            "generated": {"by": "agent/labmemo-migrate", "at": ts},
            "verified": {"by": f"human:{user}", "at": ts},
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
        atomic_write(out_p, dump_frontmatter(fm, body))

    # Write rejected
    rej_dir = bundle_root / "projects" / proj / "decisions" / "rejected"
    if rejected:
        rej_dir.mkdir(parents=True, exist_ok=True)
        for idx_i, item in enumerate(rejected, start=1):
            rslug = slugify(f"rej-{idx_i}-{item['proposal']}", fallback=f"rejected-{idx_i}", max_len=48)
            ts = f"{item['date']}T00:00:00Z"
            fm = {
                "type": "Rejected",
                "title": item["proposal"][:80],
                "description": item["proposal"][:120],
                "tags": ["rejected"],
                "status": "stable",
                "generated": {"by": "agent/labmemo-migrate", "at": ts},
                "verified": {"by": f"human:{user}", "at": ts},
            }
            body = format_rejected_body(item["proposal"], item["reason"], language=language)
            atomic_write(rej_dir / f"{rslug}.md", dump_frontmatter(fm, body))

    # Write incidents
    inc_dir = bundle_root / "projects" / proj / "incidents"
    if incidents:
        inc_dir.mkdir(parents=True, exist_ok=True)
        for idx_i, item in enumerate(incidents, start=1):
            islug = slugify(f"{item['date']}-{item['title']}", fallback=f"incident-{idx_i}", max_len=48)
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
            atomic_write(inc_dir / f"{islug}.md", dump_frontmatter(fm, body))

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

    regenerate_indexes(bundle_root, language=language)
    report["validation"] = validate_bundle(bundle_root)
    return report
