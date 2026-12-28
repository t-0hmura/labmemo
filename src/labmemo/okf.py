"""OKF v0.3 parser, writer, index generator, and validator for unified memory bundles."""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import os
import re
from pathlib import Path
from typing import Any

import yaml

from .config import ConfigError, atomic_write, is_within, locked_bundle
from .text import detect_secret, slugify, split_lines

OKF_VERSION = "0.3"
RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))?$"
)
MD_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)\s]+)\)")
DATE_HEADING_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\b")
LOG_ITEM_RE = re.compile(r"^\*\s+\*\*([^*]+)\*\*:\s*(.+)$")

BUNDLE_FOLDERS = ("rules", "notes", "incidents", "bookshelf", "projects")
PROJECT_FOLDERS = ("rules", "decisions", "incidents")


@dataclasses.dataclass
class ConceptDoc:
    bundle: str
    bundle_root: Path
    project: str  # "" for bundle-wide (rules/, notes/, incidents/, bookshelf/)
    path: Path
    rel_path: str
    concept_id: str
    type: str
    title: str
    description: str
    resource: str
    tags: list[str]
    status: str
    superseded_by: str
    stale_after: str
    generated: dict[str, str]
    verified: list[dict[str, str]]
    sources: list[dict[str, Any]]
    quote: str
    depends: list[str]
    reopen_when: str
    on_paths: list[str]
    rule: str
    error_substr: str
    retracted_reason: str
    raw_frontmatter: dict[str, Any]
    body: str
    links: list[str]
    trust_tier: str
    is_stale: bool


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def utc_today() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def parse_timestamp(val: Any) -> dt.datetime | None:
    if val is None or val == "":
        return None
    if isinstance(val, dt.datetime):
        return val if val.tzinfo else None
    if isinstance(val, dt.date):
        return dt.datetime(val.year, val.month, val.day, tzinfo=dt.timezone.utc)
    s = str(val).strip()
    if not RFC3339_RE.match(s):
        return None
    if len(s) == 10:
        return dt.datetime.fromisoformat(s + "T00:00:00+00:00")
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def split_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return None, text, None
    norm = text.replace("\r\n", "\n")
    end = norm.find("\n---\n", 4)
    if end == -1:
        if norm.endswith("\n---"):
            end = len(norm) - 4
            body = ""
        else:
            return None, text, "unterminated YAML frontmatter"
    else:
        body = norm[end + 5 :]
    try:
        data = yaml.safe_load(norm[4:end])
    except yaml.YAMLError as exc:
        return None, body, f"invalid YAML frontmatter: {exc}"
    if data is None:
        return {}, body, None
    if not isinstance(data, dict):
        return None, body, "frontmatter must be a YAML mapping"
    return data, body, None


def dump_frontmatter(fm: dict[str, Any], body: str) -> str:
    clean = {k: v for k, v in fm.items() if v is not None and v != "" and v != []}
    yaml_str = yaml.safe_dump(
        clean, allow_unicode=True, sort_keys=False, default_flow_style=False, width=1000
    ).strip()
    body_clean = body.strip()
    return f"---\n{yaml_str}\n---\n\n{body_clean}\n" if body_clean else f"---\n{yaml_str}\n---\n"


def _as_str_list(val: Any) -> list[str]:
    if val is None or val == "":
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if x is not None and str(x).strip()]
    return [str(val).strip()]


def _as_verified_list(val: Any) -> list[dict[str, str]]:
    if not val:
        return []
    items = [val] if isinstance(val, dict) else (val if isinstance(val, list) else [])
    return [
        {"by": str(ev["by"]).strip(), "at": str(ev["at"]).strip()}
        for ev in items
        if isinstance(ev, dict) and ev.get("by") and ev.get("at")
    ]


def compute_trust_tier(generated: dict[str, str], verified: list[dict[str, str]]) -> str:
    gen_at = parse_timestamp(generated.get("at")) if generated else None
    current = [
        ev
        for ev in verified
        if (vat := parse_timestamp(ev.get("at"))) is not None and (gen_at is None or vat >= gen_at)
    ]
    if any(ev["by"].startswith("human:") for ev in current):
        return "human-reviewed"
    if current:
        return "machine-confirmed"
    return "unverified"


def compute_is_stale(stale_after: str, now: dt.datetime | None = None) -> bool:
    if not stale_after:
        return False
    ts = parse_timestamp(stale_after)
    return True if ts is None else (now or dt.datetime.now(dt.timezone.utc)) >= ts


def resolve_okf_path(bundle_root: Path, src_file: Path, target: str) -> tuple[Path | None, str]:
    clean = target.split("#", 1)[0].strip()
    if not clean:
        return None, "fragment"
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", clean):
        return None, "uri"
    resolved = (
        (bundle_root / clean.lstrip("/")).resolve() if clean.startswith("/") else (src_file.parent / clean).resolve()
    )
    return (resolved, "in-bundle") if is_within(resolved, bundle_root) else (resolved, "outside")


def infer_project_from_rel(rel_path: str) -> str:
    parts = Path(rel_path).parts
    return parts[1] if len(parts) >= 3 and parts[0] == "projects" else ""


def parse_concept_file(bundle_name: str, bundle_root: Path, path: Path) -> ConceptDoc | None:
    rel_parts = path.relative_to(bundle_root).parts
    if path.name in ("index.md", "log.md") or path.suffix.lower() != ".md":
        return None
    if any(part.startswith(".") for part in rel_parts):
        return None
    if len(rel_parts) >= 2 and rel_parts[-2] == "log" and re.match(r"^\d{4}-\d{2}\.md$", path.name):
        return None
    if path.is_symlink() and not is_within(path.resolve(), bundle_root):
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    fm, body, err = split_frontmatter(text)
    if err or not fm or not str(fm.get("type") or "").strip():
        return None

    rel = path.relative_to(bundle_root).as_posix()
    gen_raw = fm.get("generated")
    generated = (
        {k: str(v).strip() for k, v in gen_raw.items() if k in ("by", "at") and v is not None}
        if isinstance(gen_raw, dict)
        else {}
    )
    verified = _as_verified_list(fm.get("verified"))
    src_raw = fm.get("sources")
    sources = (
        [src_raw]
        if isinstance(src_raw, dict)
        else ([s for s in src_raw if isinstance(s, dict)] if isinstance(src_raw, list) else [])
    )
    stale_after = str(fm.get("stale_after") or "").strip()
    return ConceptDoc(
        bundle=bundle_name,
        bundle_root=bundle_root,
        project=infer_project_from_rel(rel),
        path=path,
        rel_path=rel,
        concept_id=rel[:-3],
        type=str(fm["type"]).strip(),
        title=str(fm.get("title") or path.stem).strip(),
        description=str(fm.get("description") or "").strip(),
        resource=str(fm.get("resource") or "").strip(),
        tags=_as_str_list(fm.get("tags")),
        status=str(fm.get("status") or "stable").strip(),
        superseded_by=str(fm.get("superseded_by") or "").strip(),
        stale_after=stale_after,
        generated=generated,
        verified=verified,
        sources=sources,
        quote=str(fm.get("x-labmemo-quote") or "").strip(),
        depends=_as_str_list(fm.get("x-labmemo-depends")),
        reopen_when=str(fm.get("x-labmemo-reopen-when") or "").strip(),
        on_paths=_as_str_list(fm.get("x-labmemo-on")),
        rule=str(fm.get("x-labmemo-rule") or "").strip(),
        error_substr=str(fm.get("x-labmemo-error") or "").strip(),
        retracted_reason=str(fm.get("x-labmemo-retracted-reason") or "").strip(),
        raw_frontmatter=fm,
        body=body,
        links=[m.group(1) for m in MD_LINK_RE.finditer(body)],
        trust_tier=compute_trust_tier(generated, verified),
        is_stale=compute_is_stale(stale_after),
    )


def parse_log_entries(path: Path) -> list[dict[str, Any]]:
    """Parse OKF log.md (or log/YYYY-MM.md) into structured entries for FTS5 indexing."""
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    cur_date = ""
    for lineno, line in enumerate(split_lines(path.read_text(encoding="utf-8", errors="replace")), start=1):
        if m_date := DATE_HEADING_RE.match(line):
            cur_date = m_date.group(1)
            continue
        if m_item := LOG_ITEM_RE.match(line):
            out.append({"date": cur_date, "kind": m_item.group(1).strip(), "line_no": lineno, "text": m_item.group(2).strip()})
    return out


def iter_concepts(bundle_name: str, bundle_root: Path) -> list[ConceptDoc]:
    if not bundle_root.is_dir():
        return []
    out: list[ConceptDoc] = []
    for p in sorted(bundle_root.rglob("*.md")):
        if p.name in ("index.md", "log.md"):
            continue
        if any(part.startswith(".") for part in p.relative_to(bundle_root).parts):
            continue
        if doc := parse_concept_file(bundle_name, bundle_root, p):
            out.append(doc)
    return out


def format_decision_body(
    decision: str,
    *,
    evidence: str = "",
    depends: list[str] | None = None,
    quote: str = "",
    language: str = "en",
) -> str:
    is_ja = language.startswith("ja")
    parts = [f"# {'決定' if is_ja else 'Decision'}\n\n{decision.strip()}"]
    ev_lines: list[str] = []
    if evidence:
        ev_lines.append(f"- {evidence.strip()}")
    for dep in depends or []:
        ev_lines.append(f"- {'前提' if is_ja else 'Depends on'}: [{Path(dep).stem}]({dep})")
    if ev_lines:
        parts.append(f"# {'根拠と前提' if is_ja else 'Basis and Premises'}\n\n" + "\n".join(ev_lines))
    if quote:
        quoted = "\n".join(f"> {ln}" for ln in split_lines(quote.strip()))
        parts.append(f"# {'ユーザーの言葉' if is_ja else 'User Words'}\n\n{quoted}")
    return "\n\n".join(parts)


def format_rejected_body(
    proposal: str,
    reason: str,
    *,
    reopen_when: str = "",
    quote: str = "",
    language: str = "en",
) -> str:
    is_ja = language.startswith("ja")
    parts = [
        f"# {'却下した案' if is_ja else 'Rejected Proposal'}\n\n{proposal.strip()}",
        f"# {'却下理由' if is_ja else 'Reason'}\n\n{reason.strip()}",
    ]
    if reopen_when:
        parts.append(f"# {'再検討条件' if is_ja else 'Reopen When'}\n\n{reopen_when.strip()}")
    if quote:
        quoted = "\n".join(f"> {ln}" for ln in split_lines(quote.strip()))
        parts.append(f"# {'ユーザーの言葉' if is_ja else 'User Words'}\n\n{quoted}")
    return "\n\n".join(parts)


def format_incident_body(what: str, cause: str, resolution: str, *, language: str = "en") -> str:
    is_ja = language.startswith("ja")
    parts = [f"# {'何が起きたか' if is_ja else 'What Happened'}\n\n{what.strip()}"]
    if cause:
        parts.append(f"# {'原因' if is_ja else 'Root Cause'}\n\n{cause.strip()}")
    if resolution:
        parts.append(f"# {'対処と確認手順' if is_ja else 'Resolution and Verification'}\n\n{resolution.strip()}")
    return "\n\n".join(parts)


def format_note_body(summary: str, details: str = "", *, language: str = "en") -> str:
    is_ja = language.startswith("ja")
    parts = [f"# {'要点' if is_ja else 'Key Points'}\n\n{summary.strip()}"]
    if details:
        parts.append(f"# {'詳細' if is_ja else 'Details'}\n\n{details.strip()}")
    return "\n\n".join(parts)


def init_bundle(bundle_root: Path, *, title: str = "", description: str = "", language: str = "en") -> Path:
    bundle_root = bundle_root.resolve()
    with locked_bundle(bundle_root):
        for folder in BUNDLE_FOLDERS:
            (bundle_root / folder).mkdir(parents=True, exist_ok=True)
        idx_path = bundle_root / "index.md"
        is_ja = language.startswith("ja")
        if not idx_path.exists():
            label = title or bundle_root.name.lstrip(".") or "labmemo"
            fm = {
                "okf_version": OKF_VERSION,
                "title": label,
                "description": description
                or (
                    f"{label} のプロジェクト記憶・共通制約・横断ノウハウ・失敗記録・本棚。"
                    if is_ja
                    else f"Cross-project memory, shared constraints, notes, incidents, and bookshelf for {label}."
                ),
            }
            body = (
                "# プロジェクト一覧\n\n# 共通領域\n\n"
                "* [共通制約](rules/index.md) - 0 件\n* [横断ノウハウ](notes/index.md) - 0 件\n"
                "* [共通の失敗記録](incidents/index.md) - 0 件\n* [本棚](bookshelf/index.md) - 0 資料\n* [更新履歴](log.md)\n"
                if is_ja
                else "# Projects\n\n# Shared\n\n"
                "* [Shared Rules](rules/index.md) - 0 active\n* [Notes](notes/index.md) - 0 active\n"
                "* [Shared Incidents](incidents/index.md) - 0 active\n* [Bookshelf](bookshelf/index.md) - 0 items\n* [Update Log](log.md)\n"
            )
            atomic_write(idx_path, dump_frontmatter(fm, body))
        log_path = bundle_root / "log.md"
        if not log_path.exists():
            atomic_write(log_path, f"# Update Log\n\n## {utc_today()}\n* **Creation**: Initialized OKF v0.3 bundle.\n")
        gi_path = bundle_root / ".gitignore"
        if not gi_path.exists():
            atomic_write(gi_path, ".labmemo.lock\n.tmp-*\n")
        ga_path = bundle_root / ".gitattributes"
        if not ga_path.exists():
            atomic_write(ga_path, "log.md merge=union\n**/log.md merge=union\n")
        regenerate_indexes(bundle_root, language=language)
    return bundle_root


def init_project(
    bundle_root: Path,
    project: str,
    *,
    purpose: str = "",
    repo_link: str = "",
    language: str = "en",
) -> Path:
    pdir = bundle_root / "projects" / project
    with locked_bundle(bundle_root):
        for folder in PROJECT_FOLDERS:
            (pdir / folder).mkdir(parents=True, exist_ok=True)
        is_ja = language.startswith("ja")
        idx = pdir / "index.md"
        if not idx.exists():
            if is_ja:
                body = (
                    f"# {project}\n\n"
                    f"## 目的と結論\n\n{purpose or '目的を 2〜4 文で記載する。'}\n\n"
                    "## 現在の状態\n\n- 初期登録済み。\n\n"
                    "## 残課題\n\n"
                    f"## 正本・関連リンク\n\n{f'- リポジトリ：{repo_link}' if repo_link else ''}\n\n"
                    "## 目次\n\n* [制約](rules/constraints.md)\n* [決定と却下](decisions/index.md)\n* [失敗記録](incidents/index.md)\n* [更新履歴](log.md)\n"
                )
            else:
                body = (
                    f"# {project}\n\n"
                    f"## Purpose and Conclusion\n\n{purpose or 'Describe the goal and current conclusion in 2-4 sentences.'}\n\n"
                    "## Current State\n\n- Initialized.\n\n"
                    "## Open Work\n\n"
                    f"## Sources and Links\n\n{f'- Repository: {repo_link}' if repo_link else ''}\n\n"
                    "## Contents\n\n* [Constraints](rules/constraints.md)\n* [Decisions](decisions/index.md)\n* [Incidents](incidents/index.md)\n* [Update Log](log.md)\n"
                )
            atomic_write(idx, body)
        constraints_path = pdir / "rules" / "constraints.md"
        if not constraints_path.exists():
            now_iso = utc_now_iso()
            fm = {
                "type": "Rule",
                "title": f"{project} プロジェクト固有の制約" if is_ja else f"{project} project constraints",
                "description": (
                    f"圧縮後も常に守る {project} の不変条件。"
                    if is_ja
                    else f"Invariant constraints for {project} preserved across compaction."
                ),
                "status": "stable",
                "generated": {"by": "agent/labmemo", "at": now_iso},
            }
            atomic_write(constraints_path, dump_frontmatter(fm, ""))
        log_path = pdir / "log.md"
        if not log_path.exists():
            atomic_write(log_path, f"# {project} Update Log\n\n## {utc_today()}\n* **Creation**: Registered project `{project}`.\n")
        regenerate_indexes(bundle_root, language=language)
    return pdir


def append_rule(
    bundle_root: Path,
    rule_text: str,
    *,
    project: str = "",
    label: str = "",
    quote: str = "",
    topic: str = "core",
    actor: str = "agent/labmemo",
    verified_by: str = "",
    date_str: str | None = None,
    language: str = "en",
) -> Path:
    """Append one invariant constraint bullet to rules/constraints.md (or shared rules/<topic>.md)."""
    for val in (rule_text, label, quote):
        if sec := detect_secret(val):
            raise ConfigError(f"Refused to store potential secret ({sec})")

    if project and not (bundle_root / "projects" / project / "index.md").exists():
        init_project(bundle_root, project, language=language)

    is_ja = language.startswith("ja")
    target = (
        bundle_root / "projects" / project / "rules" / "constraints.md"
        if project
        else bundle_root / "rules" / f"{slugify(topic or 'core', fallback='core', max_len=36)}.md"
    )
    now_iso = utc_now_iso()
    day = date_str or utc_today()
    prefix = f"**{label.strip()}**：" if (label.strip() and is_ja) else (f"**{label.strip()}**: " if label.strip() else "")
    q_part = f'「{quote.strip()}」' if (quote.strip() and is_ja) else (f' "{quote.strip()}"' if quote.strip() else "")
    bullet = f"- {prefix}{rule_text.strip()}（{day}{q_part}）" if is_ja else f"- {prefix}{rule_text.strip()} ({day}{q_part})"

    with locked_bundle(bundle_root):
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file():
            fm, body, err = split_frontmatter(target.read_text(encoding="utf-8"))
            if err or fm is None:
                fm, body = {"type": "Rule", "title": target.stem, "status": "stable"}, target.read_text(encoding="utf-8")
        else:
            fm = {
                "type": "Rule",
                "title": (
                    f"{project} プロジェクト固有の制約"
                    if (project and is_ja)
                    else (f"{project} project constraints" if project else f"Shared constraints ({topic})")
                ),
                "description": (
                    f"圧縮後も常に守る {project or '共通'} の不変条件。"
                    if is_ja
                    else f"Invariant constraints for {project or 'all projects'} preserved across compaction."
                ),
                "status": "stable",
            }
            body = ""
        fm["generated"] = {"by": actor, "at": now_iso}
        if verified_by:
            v_actor = verified_by if ":" in verified_by or "/" in verified_by else f"human:{verified_by}"
            fm["verified"] = {"by": v_actor, "at": now_iso}
        lines = split_lines(body)
        if bullet not in lines:
            lines.append(bullet)
        atomic_write(target, dump_frontmatter(fm, "\n".join(lines)))
        regenerate_indexes(bundle_root, language=language)

    rel = target.relative_to(bundle_root).as_posix()
    log_target = (bundle_root / "projects" / project / "log.md") if project else (bundle_root / "log.md")
    append_log(log_target, bundle_root, "Rule", f"[{label.strip() or rule_text.strip()[:40]}](/{rel})")
    return target


def append_log(log_path: Path, bundle_root: Path, kind: str, message: str, date_str: str | None = None) -> Path:
    if sec := detect_secret(message):
        raise ConfigError(f"Refused to store potential secret ({sec})")
    day = date_str or utc_today()
    entry = f"* **{kind.strip()}**: {message.strip()}"
    with locked_bundle(bundle_root):
        if not log_path.exists():
            atomic_write(log_path, f"# Update Log\n\n## {day}\n{entry}\n")
            return log_path
        lines = split_lines(log_path.read_text(encoding="utf-8"))
        heading_idx = insert_idx = None
        for i, ln in enumerate(lines):
            if m := DATE_HEADING_RE.match(ln):
                found_day = m.group(1)
                if found_day == day:
                    heading_idx = i
                    break
                if found_day < day and insert_idx is None:
                    insert_idx = i
        if heading_idx is not None:
            lines.insert(heading_idx + 1, entry)
        elif insert_idx is not None:
            lines[insert_idx:insert_idx] = [f"## {day}", entry, ""]
        else:
            lines.extend(["", f"## {day}", entry])
        atomic_write(log_path, "\n".join(lines).rstrip() + "\n")
    return log_path


def rotate_log(log_path: Path, bundle_root: Path, *, keep_month: str | None = None, apply: bool = False) -> dict[str, int]:
    if not log_path.exists():
        return {"moved_sections": 0, "months": 0}
    cur_month = keep_month or utc_today()[:7]
    lines = split_lines(log_path.read_text(encoding="utf-8"))
    header: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    cur_date: str | None = None
    cur_buf: list[str] = []
    for ln in lines:
        if m := DATE_HEADING_RE.match(ln):
            if cur_date is not None:
                sections.append((cur_date, cur_buf))
            cur_date, cur_buf = m.group(1), [ln]
        elif cur_date is None:
            header.append(ln)
        else:
            cur_buf.append(ln)
    if cur_date is not None:
        sections.append((cur_date, cur_buf))

    kept: list[tuple[str, list[str]]] = []
    moved: dict[str, list[list[str]]] = {}
    for d, buf in sections:
        if d[:7] < cur_month:
            moved.setdefault(d[:7], []).append(buf)
        else:
            kept.append((d, buf))

    moved_count = sum(len(v) for v in moved.values())
    if not apply or moved_count == 0:
        return {"moved_sections": moved_count, "months": len(moved)}

    with locked_bundle(bundle_root):
        archive_dir = log_path.parent / "log"
        archive_dir.mkdir(parents=True, exist_ok=True)
        for ym, blocks in sorted(moved.items()):
            arch = archive_dir / f"{ym}.md"
            existing = arch.read_text(encoding="utf-8").strip() if arch.exists() else f"# Update Log ({ym})"
            joined = "\n\n".join("\n".join(b).strip() for b in blocks)
            atomic_write(arch, f"{existing}\n\n{joined}\n")
        new_body = "\n".join(header).rstrip()
        if kept:
            new_body += "\n\n" + "\n\n".join("\n".join(b).strip() for _, b in kept)
        atomic_write(log_path, new_body.rstrip() + "\n")
    return {"moved_sections": moved_count, "months": len(moved)}


def _unique_path(directory: Path, base_slug: str) -> Path:
    cand = directory / f"{base_slug}.md"
    if not cand.exists():
        return cand
    i = 2
    while (directory / f"{base_slug}-{i}.md").exists():
        i += 1
    return directory / f"{base_slug}-{i}.md"


def resolve_target_concept(bundle_root: Path, ref: str, *, project: str = "") -> Path:
    clean = ref.strip().lstrip("/")
    if not clean.endswith(".md"):
        clean += ".md"
    cands = [bundle_root / clean]
    if project:
        cands.insert(0, bundle_root / "projects" / project / clean)
    for c in cands:
        rc = c.resolve()
        if rc.is_file() and is_within(rc, bundle_root):
            return rc
    root = (bundle_root / "projects" / project) if project and (bundle_root / "projects" / project).is_dir() else bundle_root
    matches = [p for p in root.rglob("*.md") if p.stem == Path(ref).stem]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ConfigError(f"Ambiguous concept {ref!r}: {[m.relative_to(bundle_root).as_posix() for m in matches]}")
    raise ConfigError(f"Concept not found: {ref!r}")


def _target_dir_for(bundle_root: Path, project: str, concept_type: str, topic: str, *, shelf: bool = False) -> Path:
    ct = concept_type.lower()
    if shelf or ct in ("paper", "thesis", "slides", "poster", "document", "form"):
        base = bundle_root / "bookshelf"
    elif project:
        pbase = bundle_root / "projects" / project
        if ct == "decision":
            base = pbase / "decisions"
        elif ct == "rejected":
            base = pbase / "decisions" / "rejected"
        elif ct == "incident":
            base = pbase / "incidents"
        elif ct == "rule":
            base = pbase / "rules"
        else:
            base = pbase / "notes"
    else:
        if ct == "rule":
            base = bundle_root / "rules"
        elif ct == "incident":
            base = bundle_root / "incidents"
        else:
            base = bundle_root / "notes"
    return base / slugify(topic, fallback="topic", max_len=36) if topic else base


def normalize_depends(bundle_root: Path, depends: list[str] | None, *, project: str = "") -> list[str]:
    """Normalize local concept references to bundle-root `/path.md` paths (validating existence)."""
    out: list[str] = []
    for raw in depends or []:
        s = raw.strip()
        if not s:
            continue
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", s):
            out.append(s)
            continue
        resolved = resolve_target_concept(bundle_root, s, project=project)
        out.append("/" + resolved.relative_to(bundle_root).as_posix())
    return list(dict.fromkeys(out))


def write_concept(
    bundle_root: Path,
    *,
    concept_type: str,
    title: str,
    body: str,
    project: str = "",
    description: str = "",
    topic: str = "",
    slug: str = "",
    tags: list[str] | None = None,
    resource: str = "",
    sources: list[dict[str, Any]] | None = None,
    quote: str = "",
    depends: list[str] | None = None,
    reopen_when: str = "",
    on_paths: list[str] | None = None,
    rule: str = "",
    error_substr: str = "",
    stale_after: str = "",
    actor: str = "agent/labmemo",
    verified_by: str = "",
    supersedes: str = "",
    status: str = "stable",
    shelf: bool = False,
    check_secrets: bool = True,
    language: str = "en",
) -> Path:
    if check_secrets:
        for val in (title, description, body, quote, rule):
            if sec := detect_secret(val):
                raise ConfigError(f"Refused to store potential secret ({sec})")

    if project and not (bundle_root / "projects" / project / "index.md").exists():
        init_project(bundle_root, project, language=language)

    norm_depends = normalize_depends(bundle_root, depends, project=project) if depends else []
    target_dir = _target_dir_for(bundle_root, project, concept_type, topic, shelf=shelf)
    file_slug = slugify(slug or title, fallback=concept_type.lower(), max_len=48)
    now_iso = utc_now_iso()

    fm: dict[str, Any] = {
        "type": concept_type,
        "title": title.strip(),
        "description": (description or title).strip(),
    }
    if resource:
        fm["resource"] = resource.strip()
    if tags:
        fm["tags"] = tags
    fm["status"] = status
    fm["generated"] = {"by": actor, "at": now_iso}
    if verified_by:
        v_actor = verified_by if ":" in verified_by or "/" in verified_by else f"human:{verified_by}"
        fm["verified"] = {"by": v_actor, "at": now_iso}
    if stale_after:
        fm["stale_after"] = stale_after.strip()
    if sources:
        fm["sources"] = sources
    if quote:
        fm["x-labmemo-quote"] = quote.strip()
    if norm_depends:
        fm["x-labmemo-depends"] = norm_depends
    if reopen_when:
        fm["x-labmemo-reopen-when"] = reopen_when.strip()
    if on_paths:
        fm["x-labmemo-on"] = on_paths
    if rule:
        fm["x-labmemo-rule"] = rule.strip()
    if error_substr:
        fm["x-labmemo-error"] = error_substr.strip()

    with locked_bundle(bundle_root):
        old_path = resolve_target_concept(bundle_root, supersedes, project=project) if supersedes else None
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = _unique_path(target_dir, file_slug)
        atomic_write(out_path, dump_frontmatter(fm, body))
        if old_path is not None:
            old_fm, old_body, err = split_frontmatter(old_path.read_text(encoding="utf-8"))
            if err or not old_fm:
                raise ConfigError(f"Cannot supersede malformed concept {old_path}: {err}")
            old_fm["status"] = "deprecated"
            old_fm["superseded_by"] = "/" + out_path.relative_to(bundle_root).as_posix()
            atomic_write(old_path, dump_frontmatter(old_fm, old_body))
        regenerate_indexes(bundle_root, language=language)

    rel_new = out_path.relative_to(bundle_root).as_posix()
    log_target = (bundle_root / "projects" / project / "log.md") if project else (bundle_root / "log.md")
    append_log(log_target, bundle_root, concept_type, f"[{title.strip()}](/{rel_new})")
    return out_path


def verify_concept(bundle_root: Path, ref: str, verified_by: str, *, project: str = "") -> Path:
    with locked_bundle(bundle_root):
        path = resolve_target_concept(bundle_root, ref, project=project)
        fm, body, err = split_frontmatter(path.read_text(encoding="utf-8"))
        if err or not fm:
            raise ConfigError(f"Malformed concept {path}: {err}")
        v_actor = verified_by if ":" in verified_by or "/" in verified_by else f"human:{verified_by}"
        fm["verified"] = {"by": v_actor, "at": utc_now_iso()}
        atomic_write(path, dump_frontmatter(fm, body))
    return path


def retract_concept(bundle_root: Path, ref: str, reason: str, *, project: str = "", language: str = "en") -> Path:
    with locked_bundle(bundle_root):
        path = resolve_target_concept(bundle_root, ref, project=project)
        fm, body, err = split_frontmatter(path.read_text(encoding="utf-8"))
        if err or not fm:
            raise ConfigError(f"Malformed concept {path}: {err}")
        fm["status"] = "deprecated"
        fm["x-labmemo-retracted-reason"] = reason.strip()
        body = body.rstrip() + f"\n\n# Retracted ({utc_today()})\n\n{reason.strip()}\n"
        atomic_write(path, dump_frontmatter(fm, body))
        regenerate_indexes(bundle_root, language=language)
    rel = path.relative_to(bundle_root).as_posix()
    proj = project or infer_project_from_rel(rel)
    log_target = (bundle_root / "projects" / proj / "log.md") if proj else (bundle_root / "log.md")
    append_log(log_target, bundle_root, "Deprecation", f"Retracted [{fm.get('title', path.stem)}](/{rel}): {reason.strip()}")
    return path


def _count_rule_bullets(path: Path) -> int:
    if not path.is_file():
        return 0
    _, body, _ = split_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
    return sum(1 for ln in split_lines(body) if ln.lstrip().startswith(("- ", "* ")))


def _read_custom_index_heading(idx_path: Path, default_rel: str) -> str:
    if not idx_path.is_file():
        return ""
    for ln in split_lines(idx_path.read_text(encoding="utf-8", errors="replace"))[:5]:
        s = ln.strip()
        if s.startswith("# "):
            head = s[2:].strip()
            if head and head != default_rel:
                return head
            return ""
    return ""


def _write_if_changed(path: Path, text: str) -> bool:
    if path.is_file():
        with contextlib.suppress(OSError):
            if path.read_text(encoding="utf-8", errors="replace") == text:
                return False
    atomic_write(path, text)
    return True


def extract_project_one_liner(pidx: Path, max_chars: int = 100) -> str:
    """Extract a concise one-line purpose from projects/<name>/index.md (O(1) single-file read)."""
    if not pidx.is_file():
        return ""
    text = pidx.read_text(encoding="utf-8", errors="replace")
    _, body, _ = split_frontmatter(text)
    in_purpose = False
    for raw in split_lines(body):
        s = raw.strip()
        if s.startswith("## "):
            h = s[3:].strip().lower()
            if in_purpose:
                break
            if any(k in h for k in ("目的", "purpose", "goal", "overview")):
                in_purpose = True
            continue
        if not in_purpose or not s or s.startswith("#"):
            continue
        if s.startswith(("出典：", "出典:", "Sources:", "目的を 2〜4 文", "Describe the goal", "（移行元", "(Extracted from")):
            continue
        s = s.lstrip("-* ").strip()
        if not s:
            continue
        # Split on sentence end only outside parentheses
        depth = 0
        end_pos = len(s)
        for i, ch in enumerate(s):
            if ch in "(（[":
                depth += 1
            elif ch in ")）]":
                depth = max(0, depth - 1)
            elif depth == 0 and ch in "。.!?" and (ch == "。" or i + 1 == len(s) or s[i + 1].isspace()):
                end_pos = i + 1
                break
        first_sent = s[:end_pos].strip() or s
        return first_sent if len(first_sent) <= max_chars else first_sent[: max_chars - 1].rstrip() + "…"
    return ""


def regenerate_indexes(bundle_root: Path, *, language: str = "en") -> int:
    """Regenerate subdirectory index.md files (no frontmatter per OKF §8) and root/project TOC sections in O(N)."""
    is_ja = language.startswith("ja")
    updated = 0
    concepts = iter_concepts(bundle_root.name, bundle_root)
    by_dir: dict[Path, list[ConceptDoc]] = {}
    active_counts: dict[Path, int] = {}
    proj_dec_counts: dict[str, int] = {}
    proj_rej_counts: dict[str, int] = {}
    proj_inc_counts: dict[str, int] = {}
    proj_note_counts: dict[str, int] = {}
    non_empty_dirs: set[Path] = set()

    for doc in concepts:
        parent = doc.path.parent
        by_dir.setdefault(parent, []).append(doc)
        cur = parent
        while True:
            non_empty_dirs.add(cur)
            if doc.status != "deprecated":
                active_counts[cur] = active_counts.get(cur, 0) + 1
            if cur == bundle_root or cur.parent == cur:
                break
            cur = cur.parent
        if doc.status != "deprecated" and doc.project:
            parts = Path(doc.rel_path).parts
            sec = parts[2] if len(parts) >= 4 and parts[0] == "projects" else ""
            if sec == "decisions":
                if doc.type.lower() == "decision":
                    proj_dec_counts[doc.project] = proj_dec_counts.get(doc.project, 0) + 1
                elif doc.type.lower() == "rejected":
                    proj_rej_counts[doc.project] = proj_rej_counts.get(doc.project, 0) + 1
            elif sec == "incidents":
                proj_inc_counts[doc.project] = proj_inc_counts.get(doc.project, 0) + 1
            elif sec == "notes":
                proj_note_counts[doc.project] = proj_note_counts.get(doc.project, 0) + 1

    project_roots: set[Path] = set()
    p_base = bundle_root / "projects"
    if p_base.is_dir():
        for pd in sorted(p_base.iterdir()):
            if pd.is_dir() and not pd.name.startswith("."):
                project_roots.add(pd)

    subdirs: set[Path] = set()
    for folder in BUNDLE_FOLDERS:
        rf = bundle_root / folder
        if rf.is_dir():
            subdirs.add(rf)
            for root_s, dirnames, _ in os.walk(rf):
                dirnames[:] = [dn for dn in dirnames if not dn.startswith(".")]
                rp = Path(root_s)
                for dn in list(dirnames):
                    p = rp / dn
                    if p in project_roots or dn == "log":
                        if dn == "log":
                            dirnames.remove(dn)
                        continue
                    if p in non_empty_dirs or p.parent in project_roots or (p / "index.md").is_file():
                        subdirs.add(p)

    custom_headings: dict[Path, str] = {}
    for d in subdirs:
        rel = d.relative_to(bundle_root).as_posix()
        if heading := _read_custom_index_heading(d / "index.md", rel):
            custom_headings[d] = heading

    for d in sorted(subdirs):
        rel = d.relative_to(bundle_root).as_posix()
        direct = sorted(by_dir.get(d, []), key=lambda c: c.rel_path)
        child_dirs = sorted(
            c for c in d.iterdir()
            if c.is_dir() and not c.name.startswith(".") and (c in subdirs or c in project_roots)
        )
        lines = [f"# {custom_headings.get(d) or rel}", ""]
        if child_dirs:
            lines.extend(["## サブフォルダ" if is_ja else "## Subdirectories", ""])
            for cdir in child_dirs:
                cnt = active_counts.get(cdir, 0)
                label = custom_headings.get(cdir) or cdir.name
                lines.append(f"* [{label}]({cdir.name}/index.md) - {cnt} {'件' if is_ja else 'active'}")
            lines.append("")
        active = [c for c in direct if c.status != "deprecated"]
        deprecated = [c for c in direct if c.status == "deprecated"]
        if active:
            lines.extend(["## 有効な項目" if is_ja else "## Active", ""])
            for c in active:
                desc = f" - {c.description}" if c.description and c.description != c.title else ""
                lines.append(f"* [{c.title}]({c.path.name}){desc}")
            lines.append("")
        if deprecated:
            lines.extend(["## 置き換え・撤回済み（deprecated）" if is_ja else "## Deprecated", ""])
            for c in deprecated:
                sup = f" -> `{c.superseded_by}`" if c.superseded_by else ""
                lines.append(f"* [{c.title}]({c.path.name}){sup}")
            lines.append("")
        if _write_if_changed(d / "index.md", "\n".join(lines).rstrip() + "\n"):
            updated += 1

    for pd in sorted(project_roots):
        pidx = pd / "index.md"
        if not pidx.is_file():
            continue
        pbody = pidx.read_text(encoding="utf-8")
        n_rules = _count_rule_bullets(pd / "rules" / "constraints.md")
        n_dec = proj_dec_counts.get(pd.name, 0)
        n_rej = proj_rej_counts.get(pd.name, 0)
        n_inc = proj_inc_counts.get(pd.name, 0)
        n_notes = proj_note_counts.get(pd.name, 0)
        toc = (
            [
                "## 目次",
                "",
                f"* [制約](rules/constraints.md) - {n_rules} 件",
                f"* [決定と却下](decisions/index.md) - 有効 {n_dec} 件・却下 {n_rej} 件",
                f"* [失敗記録](incidents/index.md) - {n_inc} 件",
                *([f"* [技術メモ](notes/index.md) - {n_notes} 件"] if n_notes or (pd / "notes").is_dir() else []),
                "* [更新履歴](log.md)",
            ]
            if is_ja
            else [
                "## Contents",
                "",
                f"* [Constraints](rules/constraints.md) - {n_rules} items",
                f"* [Decisions](decisions/index.md) - {n_dec} active, {n_rej} rejected",
                f"* [Incidents](incidents/index.md) - {n_inc} active",
                *([f"* [Notes](notes/index.md) - {n_notes} active"] if n_notes or (pd / "notes").is_dir() else []),
                "* [Update Log](log.md)",
            ]
        )
        toc_re = re.compile(r"(?ms)^##\s+(?:目次|Contents)\b.*?(?=^##\s|\Z)")
        if m_toc := toc_re.search(pbody):
            trailing = pbody[m_toc.end() :]
            replacement = "\n".join(toc) + ("\n\n" if trailing.strip() else "\n")
            new_pbody = pbody[: m_toc.start()] + replacement + trailing
        else:
            new_pbody = pbody.rstrip() + "\n\n" + "\n".join(toc)
        if _write_if_changed(pidx, new_pbody.rstrip() + "\n"):
            updated += 1

    root_idx = bundle_root / "index.md"
    if root_idx.is_file():
        fm, body, err = split_frontmatter(root_idx.read_text(encoding="utf-8"))
        if not err:
            n_rules = sum(1 for c in concepts if c.rel_path.startswith("rules/") and c.status != "deprecated")
            n_notes = sum(1 for c in concepts if c.rel_path.startswith("notes/") and c.status != "deprecated")
            n_inc = sum(1 for c in concepts if c.rel_path.startswith("incidents/") and c.status != "deprecated")
            n_shelf = sum(1 for c in concepts if c.rel_path.startswith("bookshelf/") and c.status != "deprecated")
            proj_lines = []
            for pd in sorted(project_roots):
                one = extract_project_one_liner(pd / "index.md")
                proj_lines.append(f"* [{pd.name}](projects/{pd.name}/index.md)" + (f" - {one}" if one else ""))
            sec = (
                [
                    "# プロジェクト一覧",
                    "",
                    *(proj_lines or ["（未登録）"]),
                    "",
                    "# 共通領域",
                    "",
                    f"* [共通制約](rules/index.md) - {n_rules} 件",
                    f"* [横断ノウハウ](notes/index.md) - {n_notes} 件",
                    f"* [共通の失敗記録](incidents/index.md) - {n_inc} 件",
                    f"* [本棚](bookshelf/index.md) - {n_shelf} 資料",
                    "* [更新履歴](log.md)",
                ]
                if is_ja
                else [
                    "# Projects",
                    "",
                    *(proj_lines or ["(none)"]),
                    "",
                    "# Shared",
                    "",
                    f"* [Shared Rules](rules/index.md) - {n_rules} active",
                    f"* [Notes](notes/index.md) - {n_notes} active",
                    f"* [Shared Incidents](incidents/index.md) - {n_inc} active",
                    f"* [Bookshelf](bookshelf/index.md) - {n_shelf} items",
                    "* [Update Log](log.md)",
                ]
            )
            # Replace managed sections while preserving any manual intro above first heading
            m_first = re.search(r"(?m)^#\s+(?:プロジェクト一覧|共通領域|目次|Projects|Shared|Contents)\b", body)
            prefix = body[: m_first.start()].rstrip() if m_first else body.rstrip()
            new_body = (prefix + "\n\n" if prefix else "") + "\n".join(sec)
            if _write_if_changed(root_idx, dump_frontmatter(fm or {}, new_body)):
                updated += 1
    return updated


def validate_bundle(bundle_root: Path, *, max_topic_files: int = 20) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    concepts: dict[Path, ConceptDoc] = {}
    indexes = logs = assets = 0
    stale: list[str] = []
    dir_counts: dict[Path, int] = {}

    for p in sorted(bundle_root.rglob("*")):
        if p.is_dir():
            continue
        rel = p.relative_to(bundle_root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if p.is_symlink() and not is_within(p.resolve(), bundle_root):
            errors.append(f"{rel.as_posix()}: symlink escapes bundle root")
            continue
        if p.suffix.lower() != ".md":
            assets += 1
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        fm, body, err = split_frontmatter(text)
        if err:
            errors.append(f"{rel.as_posix()}: {err}")
            continue
        if p.name == "index.md":
            indexes += 1
            if p.parent != bundle_root and fm is not None:
                errors.append(f"{rel.as_posix()}: subdirectory index.md must not have frontmatter (OKF §8)")
            if p.parent == bundle_root:
                if fm is None or "okf_version" not in fm:
                    errors.append(f"{rel.as_posix()}: root index.md missing required okf_version (OKF §8.1)")
                elif not isinstance(fm["okf_version"], str):
                    errors.append(f"{rel.as_posix()}: okf_version must be a quoted string (OKF §4)")
            continue
        if p.name == "log.md":
            logs += 1
            if fm is not None:
                errors.append(f"{rel.as_posix()}: log.md must not have frontmatter (OKF §9)")
            dates = [m.group(1) for ln in split_lines(body) if (m := DATE_HEADING_RE.match(ln))]
            if dates != sorted(dates, reverse=True):
                errors.append(f"{rel.as_posix()}: log.md date headings must be newest-first (OKF §9)")
            continue
        if rel.parent.name == "log" and re.match(r"^\d{4}-\d{2}\.md$", p.name):
            logs += 1
            continue
        if fm is None or not str(fm.get("type") or "").strip():
            warnings.append(f"{rel.as_posix()}: non-concept markdown (missing type)")
            continue
        doc = parse_concept_file(bundle_root.name, bundle_root, p)
        if doc is None:
            continue
        concepts[p.resolve()] = doc
        dir_counts[p.parent] = dir_counts.get(p.parent, 0) + 1
        if doc.is_stale:
            stale.append(doc.rel_path)
        if "generated" in fm and isinstance(fm["generated"], dict):
            if not fm["generated"].get("by"):
                errors.append(f"{doc.rel_path}: generated missing required key 'by'")
            if fm["generated"].get("at") and parse_timestamp(fm["generated"]["at"]) is None:
                errors.append(f"{doc.rel_path}: invalid RFC 3339 generated.at")
        src_targets = [
            ("source", str(s.get("resource") or "").strip())
            for s in doc.sources
            if str(s.get("resource") or "").strip() and not Path(str(s.get("resource") or "").strip()).is_absolute()
        ]
        if doc.resource and not Path(doc.resource).is_absolute():
            src_targets.append(("resource", doc.resource))
        targets = (
            ([("superseded_by", doc.superseded_by)] if doc.superseded_by else [])
            + [("depends", d) for d in doc.depends]
            + src_targets
            + [("link", lk) for lk in doc.links]
        )
        for field_name, target in targets:
            resolved, kind = resolve_okf_path(bundle_root, p, target)
            if kind == "outside":
                errors.append(f"{doc.rel_path} ({field_name}): escapes bundle root: {target}")
            elif kind == "in-bundle" and resolved is not None and not resolved.exists():
                warnings.append(f"{doc.rel_path} ({field_name}): broken link target {target}")

    oversized: list[tuple[str, int]] = []
    for d, cnt in sorted(dir_counts.items()):
        rel_d = d.relative_to(bundle_root).as_posix()
        if "/decisions" in ("/" + rel_d) and cnt > max_topic_files:
            oversized.append((rel_d, cnt))
            warnings.append(f"{rel_d}: {cnt} files exceed guideline ({max_topic_files}); split into topic subfolders")

    return {
        "concepts": len(concepts),
        "indexes": indexes,
        "logs": logs,
        "assets": assets,
        "stale": stale,
        "oversized_dirs": oversized,
        "errors": errors,
        "warnings": warnings,
    }
