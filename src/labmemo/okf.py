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

from .config import (
    ConfigError,
    atomic_write,
    ensure_safe_bundle_path,
    is_safe_bundle_path,
    is_within,
    locked_bundle,
    validate_project_name,
)
from .text import detect_secret, shelf_topic_slug, slugify, split_lines

OKF_VERSION = "0.3"
OVERFLOW_TRIGGER_CHARS = 10_000
OVERFLOW_TARGET_CHARS = 8_000
RESERVED_STEMS = frozenset({"index", "log"})
_DATE_STR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ROOT_MANAGED_HEADINGS = frozenset({"プロジェクト一覧", "共通領域", "projects", "shared"})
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


def local_today() -> str:
    """Return today's date in the system's local timezone for human-facing log and body dates."""
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d")


def _validate_date_str(day: str) -> str:
    clean = (day or "").strip()
    if not _DATE_STR_RE.match(clean):
        raise ConfigError(f"Invalid date {day!r}: expected YYYY-MM-DD")
    try:
        dt.date.fromisoformat(clean)
    except ValueError as exc:
        raise ConfigError(f"Invalid date {day!r}: {exc}") from exc
    return clean


def _timestamp_str(val: Any) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, dt.datetime):
        return val.isoformat().replace("+00:00", "Z")
    if isinstance(val, dt.date):
        return val.isoformat()
    return str(val).strip()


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
    try:
        if len(s) == 10:
            return dt.datetime.fromisoformat(s + "T00:00:00+00:00")
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def split_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return None, text, None
    norm = text.replace("\r\n", "\n")
    end = norm.find("\n---\n", 3)
    if end == -1:
        if norm.endswith("\n---") and len(norm) >= 7:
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


def _normalize_yaml_dates(obj: Any) -> Any:
    if isinstance(obj, (dt.datetime, dt.date)):
        return _timestamp_str(obj)
    if isinstance(obj, dict):
        return {k: _normalize_yaml_dates(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_normalize_yaml_dates(v) for v in obj]
    return obj


def dump_frontmatter(fm: dict[str, Any], body: str) -> str:
    clean = {k: _normalize_yaml_dates(v) for k, v in fm.items() if v is not None and v != "" and v != []}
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
        {"by": str(ev["by"]).strip(), "at": _timestamp_str(ev["at"])}
        for ev in items
        if isinstance(ev, dict) and ev.get("by") and ev.get("at") is not None and _timestamp_str(ev["at"])
    ]


def _append_verified(existing: Any, verified_by: str, at_iso: str) -> list[dict[str, str]]:
    clean = (verified_by or "").strip() or "agent/labmemo"
    v_actor = clean if (":" in clean or "/" in clean) else f"agent/{clean}"
    entries = _as_verified_list(existing)
    entries.append({"by": v_actor, "at": at_iso})
    return entries


def compute_trust_tier(generated: dict[str, str], verified: list[dict[str, str]]) -> str:
    gen_at = parse_timestamp(generated.get("at")) if generated else None
    current = [
        ev
        for ev in verified
        if (vat := parse_timestamp(ev.get("at"))) is not None and (gen_at is None or vat >= gen_at)
    ]
    return "verified" if current else "unverified"


def frontmatter_trust_tier(fm: dict[str, Any] | None) -> str:
    """Compute OKF trust tier directly from parsed frontmatter."""
    if not isinstance(fm, dict):
        return "unverified"
    raw_gen = fm.get("generated")
    generated: dict[str, str] = {}
    if isinstance(raw_gen, dict):
        if raw_gen.get("by"):
            generated["by"] = str(raw_gen["by"]).strip()
        if raw_gen.get("at") is not None:
            ts = _timestamp_str(raw_gen["at"])
            if ts:
                generated["at"] = ts
    verified = _as_verified_list(fm.get("verified"))
    return compute_trust_tier(generated, verified)


def compute_is_stale(stale_after: str, now: dt.datetime | None = None) -> bool:
    if not stale_after:
        return False
    ts = parse_timestamp(stale_after)
    return True if ts is None else (now or dt.datetime.now(dt.timezone.utc)) >= ts


_BULLET_PREFIX_RE = re.compile(r"^\s*[-*]\s+")
_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]+:")
_EXISTING_COUNT_RE = re.compile(r"^\*\s+\[.+?\]\(([^)\s]+)\)\s*-\s*(?:[^\d\n]*?)(\d+)\b")
BULLET_TRUST_KEY = "x-labmemo-bullet-trust"
BULLET_TRUST_PER_BULLET = "per-bullet"
_RULE_LINE_SPLIT_RE = re.compile(r"^(\s*[-*]\s+)(.+)$")
_UNVERIFIED_PREFIX_RE = re.compile(r"^\[unverified\]\s*", re.IGNORECASE)


def is_rule_bullet_line(line: str) -> bool:
    return bool(_RULE_LINE_SPLIT_RE.match(line)) and line.strip() not in ("-", "*")


def is_unverified_bullet_line(line: str) -> bool:
    m = _RULE_LINE_SPLIT_RE.match(line)
    return bool(m and _UNVERIFIED_PREFIX_RE.match(m.group(2)))


def format_unverified_bullet_line(line: str) -> str:
    m = _RULE_LINE_SPLIT_RE.match(line)
    if not m:
        return line
    prefix, rest = m.group(1), m.group(2)
    return line if _UNVERIFIED_PREFIX_RE.match(rest) else f"{prefix}[unverified] {rest}"


def strip_unverified_bullet_line(line: str) -> str:
    m = _RULE_LINE_SPLIT_RE.match(line)
    if not m:
        return line
    prefix, rest = m.group(1), m.group(2)
    cleaned = _UNVERIFIED_PREFIX_RE.sub("", rest, count=1)
    return f"{prefix}{cleaned}" if cleaned else line


def format_rule_body_for_display(fm: dict[str, Any] | None, body: str) -> str:
    per_bullet = isinstance(fm, dict) and str(fm.get(BULLET_TRUST_KEY) or "").strip().lower() == BULLET_TRUST_PER_BULLET
    if not per_bullet and frontmatter_trust_tier(fm) == "unverified":
        return "\n".join(
            format_unverified_bullet_line(ln) if is_rule_bullet_line(ln) else ln
            for ln in split_lines(body)
        )
    return body


def resolve_okf_path(bundle_root: Path, src_file: Path, target: str) -> tuple[Path | None, str]:
    clean = target.split("#", 1)[0].strip()
    if not clean:
        return None, "fragment"
    if _URI_SCHEME_RE.match(clean):
        return None, "uri"
    resolved = (
        (bundle_root / clean.lstrip("/")).resolve() if clean.startswith("/") else (src_file.parent / clean).resolve()
    )
    return (resolved, "in-bundle") if is_within(resolved, bundle_root) else (resolved, "outside")


def infer_project_from_rel(rel_path: str) -> str:
    parts = Path(rel_path).parts
    return parts[1] if len(parts) >= 3 and parts[0] == "projects" else ""


def _rel_to_bundle(path: Path, bundle_root: Path) -> Path:
    try:
        return path.relative_to(bundle_root)
    except ValueError:
        return path.resolve().relative_to(bundle_root.resolve())


def is_bookshelf_asset_dir(bundle_root: Path, directory: Path) -> bool:
    """Return True if directory is a bookshelf/<topic>/<item>/ asset folder alongside <item>.md."""
    try:
        rel = _rel_to_bundle(directory, bundle_root / "bookshelf")
    except ValueError:
        return False
    return len(rel.parts) >= 2 and directory.with_suffix(".md").is_file()


def is_bookshelf_asset_file(bundle_root: Path, path: Path) -> bool:
    """Return True if path lives inside a bookshelf item's asset folder."""
    shelf_root = (bundle_root / "bookshelf").resolve()
    try:
        path.resolve().relative_to(shelf_root)
    except (OSError, ValueError):
        return False
    cur = path.resolve().parent
    while cur != shelf_root and cur != cur.parent:
        if is_bookshelf_asset_dir(bundle_root, cur):
            return True
        cur = cur.parent
    return False


def _is_selectable_concept_path(bundle_root: Path, path: Path) -> bool:
    if not is_safe_bundle_path(path, bundle_root):
        return False
    try:
        rel_parts = _rel_to_bundle(path, bundle_root).parts
    except ValueError:
        return False
    if path.name.lower() in ("index.md", "log.md") or path.suffix.lower() != ".md":
        return False
    if any(part.startswith(".") for part in rel_parts):
        return False
    if len(rel_parts) >= 2 and rel_parts[-2] == "log" and re.match(r"^\d{4}-\d{2}\.md$", path.name):
        return False
    if is_bookshelf_asset_file(bundle_root, path):
        return False
    return True


def detect_bundle_language(bundle_root: Path, fallback: str = "en") -> str:
    root_idx = bundle_root / "index.md"
    if not root_idx.is_file() or not is_safe_bundle_path(root_idx, bundle_root):
        return fallback
    try:
        text = root_idx.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return fallback
    _, body, err = split_frontmatter(text)
    if err:
        return fallback
    if re.search(r"(?m)^#\s+(?:プロジェクト一覧|共通領域)\s*$", body):
        return "ja"
    if re.search(r"(?m)^#\s+(?:Projects|Shared)\s*$", body):
        return "en"
    return fallback


def parse_concept_file(bundle_name: str, bundle_root: Path, path: Path) -> ConceptDoc | None:
    if not _is_selectable_concept_path(bundle_root, path):
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    fm, body, err = split_frontmatter(text)
    if err or not fm or not str(fm.get("type") or "").strip():
        return None

    rel = _rel_to_bundle(path, bundle_root).as_posix()
    gen_raw = fm.get("generated")
    generated: dict[str, str] = {}
    if isinstance(gen_raw, dict):
        if gen_raw.get("by") is not None:
            generated["by"] = str(gen_raw["by"]).strip()
        if gen_raw.get("at") is not None:
            generated["at"] = _timestamp_str(gen_raw["at"])
    verified = _as_verified_list(fm.get("verified"))
    src_raw = fm.get("sources")
    sources = (
        [src_raw]
        if isinstance(src_raw, dict)
        else ([s for s in src_raw if isinstance(s, dict)] if isinstance(src_raw, list) else [])
    )
    stale_after = _timestamp_str(fm.get("stale_after"))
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
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    cur_date = ""
    for lineno, line in enumerate(split_lines(raw), start=1):
        if m_date := DATE_HEADING_RE.match(line):
            cur_date = m_date.group(1)
            continue
        if m_item := LOG_ITEM_RE.match(line):
            out.append({"date": cur_date, "kind": m_item.group(1).strip(), "line_no": lineno, "text": m_item.group(2).strip()})
    return out


def iter_concepts(bundle_name: str, bundle_root: Path, *, subdir: Path | None = None) -> list[ConceptDoc]:
    walk_root = subdir if subdir is not None else bundle_root
    if not walk_root.is_dir():
        return []
    out: list[ConceptDoc] = []
    for root_s, dirnames, filenames in os.walk(walk_root, followlinks=False):
        rp = Path(root_s)
        dirnames[:] = sorted(
            dn
            for dn in dirnames
            if not dn.startswith(".")
            and not (rp / dn).is_symlink()
            and not is_bookshelf_asset_dir(bundle_root, rp / dn)
        )
        for fn in sorted(filenames):
            if fn.startswith(".") or fn.lower() in ("index.md", "log.md") or not fn.lower().endswith(".md"):
                continue
            p = rp / fn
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


def format_conflict_body(
    summary: str,
    ours: str,
    theirs: str,
    *,
    target: str = "",
    language: str = "en",
) -> str:
    is_ja = language.startswith("ja")
    parts = [f"# {'概要' if is_ja else 'Summary'}\n\n{summary.strip()}"]
    if target.strip():
        parts.append(f"# {'対象' if is_ja else 'Target'}\n\n- `{target.strip()}`")
    parts.append(f"# {'案 A（ローカル側）' if is_ja else 'Proposal A (local)'}\n\n{ours.strip()}")
    parts.append(f"# {'案 B（共有側）' if is_ja else 'Proposal B (remote)'}\n\n{theirs.strip()}")
    parts.append(
        (
            "# 合意手順\n\n双方のユーザーで内容を合意したうえで対象ファイルをマージし、"
            "`labmemo record resolve` で解消を記録する。"
        )
        if is_ja
        else (
            "# Resolution\n\nAgree with your teammate on the intended outcome, merge the target file, "
            "and close this record with `labmemo record resolve`."
        )
    )
    return "\n\n".join(parts)


def init_bundle(
    bundle_root: Path, *, title: str = "", description: str = "", language: str = "en", reindex: bool = True
) -> Path:
    bundle_root = bundle_root.resolve()
    with locked_bundle(bundle_root):
        for folder in BUNDLE_FOLDERS:
            fdir = bundle_root / folder
            ensure_safe_bundle_path(fdir, bundle_root, label="bundle folder")
            fdir.mkdir(parents=True, exist_ok=True)
        idx_path = ensure_safe_bundle_path(bundle_root / "index.md", bundle_root, label="root index")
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
        log_path = ensure_safe_bundle_path(bundle_root / "log.md", bundle_root, label="root log")
        if not log_path.exists():
            atomic_write(log_path, f"# Update Log\n\n## {local_today()}\n* **Creation**: Initialized OKF v0.3 bundle.\n")
        gi_path = ensure_safe_bundle_path(bundle_root / ".gitignore", bundle_root, label=".gitignore")
        if not gi_path.exists():
            atomic_write(gi_path, ".labmemo.lock\n.labmemo.lock.d/\n.labmemo.lock.d.reap.d/\n.tmp-*\n.obsidian/\n")
        ga_path = ensure_safe_bundle_path(bundle_root / ".gitattributes", bundle_root, label=".gitattributes")
        if not ga_path.exists():
            atomic_write(ga_path, "log.md merge=union\n**/log.md merge=union\n")
        if reindex:
            regenerate_indexes(bundle_root, language=language)
    return bundle_root


def init_project(
    bundle_root: Path,
    project: str,
    *,
    purpose: str = "",
    repo_link: str = "",
    language: str = "en",
    reindex: bool = True,
) -> Path:
    project = validate_project_name(project)
    pdir = bundle_root / "projects" / project
    eff_lang = detect_bundle_language(bundle_root, fallback=language)
    with locked_bundle(bundle_root):
        ensure_safe_bundle_path(pdir, bundle_root, label="project dir")
        for folder in PROJECT_FOLDERS:
            fdir = pdir / folder
            ensure_safe_bundle_path(fdir, bundle_root, label="project folder")
            fdir.mkdir(parents=True, exist_ok=True)
        is_ja = eff_lang.startswith("ja")
        idx = ensure_safe_bundle_path(pdir / "index.md", bundle_root, label="project index")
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
        constraints_path = ensure_safe_bundle_path(pdir / "rules" / "constraints.md", bundle_root, label="constraints")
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
        log_path = ensure_safe_bundle_path(pdir / "log.md", bundle_root, label="project log")
        if not log_path.exists():
            atomic_write(log_path, f"# {project} Update Log\n\n## {local_today()}\n* **Creation**: Registered project `{project}`.\n")
        if reindex:
            regenerate_indexes(bundle_root, language=eff_lang, scope_dirs=[pdir])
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
    if project:
        project = validate_project_name(project)
    clean_text = _UNVERIFIED_PREFIX_RE.sub("", re.sub(r"\s+", " ", rule_text or "").strip(), count=1).strip()
    clean_label = re.sub(r"\s+", " ", label or "").strip()
    clean_quote = re.sub(r"\s+", " ", quote or "").strip()
    if not clean_text:
        raise ConfigError("Rule text must not be empty")
    for val in (clean_text, clean_label, clean_quote):
        if sec := detect_secret(val):
            raise ConfigError(f"Refused to store potential secret ({sec})")

    day = _validate_date_str(date_str) if date_str else local_today()
    eff_lang = detect_bundle_language(bundle_root, fallback=language)
    if project and not (bundle_root / "projects" / project / "index.md").exists():
        init_project(bundle_root, project, language=eff_lang)

    is_ja = eff_lang.startswith("ja")
    if project:
        target = bundle_root / "projects" / project / "rules" / "constraints.md"
    else:
        t_slug = slugify(topic or "core", fallback="core", max_len=36)
        if t_slug.lower() in RESERVED_STEMS:
            t_slug = f"{t_slug}-rules"
        target = bundle_root / "rules" / f"{t_slug}.md"

    now_iso = utc_now_iso()
    prefix = f"**{clean_label}**：" if (clean_label and is_ja) else (f"**{clean_label}**: " if clean_label else "")
    q_part = f"「{clean_quote}」" if (clean_quote and is_ja) else (f' "{clean_quote}"' if clean_quote else "")
    base_bullet = f"- {prefix}{clean_text}（{day}{q_part}）" if is_ja else f"- {prefix}{clean_text} ({day}{q_part})"
    bullet = base_bullet if verified_by else format_unverified_bullet_line(base_bullet)

    with locked_bundle(bundle_root):
        ensure_safe_bundle_path(target, bundle_root, label="rule")
        log_target = (bundle_root / "projects" / project / "log.md") if project else (bundle_root / "log.md")
        ensure_safe_bundle_path(log_target, bundle_root, label="log")
        target.parent.mkdir(parents=True, exist_ok=True)
        prev_exists = target.is_file()
        prev_raw = target.read_text(encoding="utf-8") if prev_exists else ""
        if prev_exists:
            fm, body, err = split_frontmatter(prev_raw)
            if err or fm is None:
                fm, body = {"type": "Rule", "title": target.stem, "status": "stable"}, prev_raw
            elif str(fm.get("status") or "stable").lower() == "deprecated":
                raise ConfigError(f"Refused to append to deprecated rule file: {target}")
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
        lines = split_lines(body)
        was_per_bullet = str(fm.get(BULLET_TRUST_KEY) or "").strip().lower() == BULLET_TRUST_PER_BULLET
        if prev_exists and (not was_per_bullet) and frontmatter_trust_tier(fm) == "unverified":
            lines = [format_unverified_bullet_line(ln) if is_rule_bullet_line(ln) else ln for ln in lines]
        fm[BULLET_TRUST_KEY] = BULLET_TRUST_PER_BULLET

        existing_idx = next(
            (
                i
                for i, ln in enumerate(lines)
                if is_rule_bullet_line(ln) and strip_unverified_bullet_line(ln).strip() == base_bullet
            ),
            None,
        )
        upgraded = False
        if existing_idx is None:
            lines.append(bullet)
            added = True
        else:
            added = False
            if verified_by and is_unverified_bullet_line(lines[existing_idx]):
                lines[existing_idx] = base_bullet
                upgraded = True

        has_unverified_bullets = any(is_unverified_bullet_line(ln) for ln in lines)
        verified_times = [
            vat
            for ev in _as_verified_list(fm.get("verified"))
            if (vat := parse_timestamp(ev.get("at"))) is not None
        ]
        max_vat = max(verified_times) if verified_times else None
        ver_iso = now_iso
        ver_dt = parse_timestamp(ver_iso)
        if max_vat is not None and ver_dt is not None and ver_dt < max_vat:
            ver_iso = max_vat.strftime("%Y-%m-%dT%H:%M:%SZ")
            ver_dt = max_vat
        if verified_by:
            fm["verified"] = _append_verified(fm.get("verified"), verified_by, ver_iso)
            max_vat = ver_dt if ver_dt is not None else max_vat

        if has_unverified_bullets:
            gen_iso = ver_iso
            if max_vat is not None and ver_dt is not None and ver_dt <= max_vat:
                gen_iso = (max_vat + dt.timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            fm["generated"] = {"by": actor, "at": gen_iso}
        elif (
            verified_by
            or added
            or upgraded
            or not prev_exists
            or not isinstance(fm.get("generated"), dict)
            or not fm["generated"].get("at")
        ):
            fm["generated"] = {"by": actor, "at": ver_iso}
        rel = target.relative_to(bundle_root).as_posix()
        log_msg = f"[{clean_label or clean_text[:40]}](/{rel})"
        if sec := detect_secret(log_msg):
            raise ConfigError(f"Refused to store potential secret ({sec})")
        atomic_write(target, dump_frontmatter(fm, "\n".join(lines)))
        try:
            regenerate_indexes(bundle_root, language=eff_lang, scope_dirs=[target.parent])
            append_log(log_target, bundle_root, "Rule", log_msg, date_str=day)
        except Exception:
            with contextlib.suppress(OSError):
                if prev_exists:
                    atomic_write(target, prev_raw)
                else:
                    target.unlink(missing_ok=True)
            raise
    return target


def append_log(
    log_path: Path,
    bundle_root: Path,
    kind: str,
    message: str,
    date_str: str | None = None,
    *,
    check_secrets: bool = True,
) -> Path:
    if check_secrets:
        if sec := detect_secret(message):
            raise ConfigError(f"Refused to store potential secret ({sec})")
    day = _validate_date_str(date_str) if date_str else local_today()
    clean_msg = re.sub(r"[\r\n]+", " ", message).strip()
    entry = f"* **{kind.strip()}**: {clean_msg}"
    with locked_bundle(bundle_root):
        if not is_safe_bundle_path(log_path, bundle_root):
            raise ConfigError(f"Refused to write log outside bundle root: {log_path}")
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


def _split_log_sections(lines: list[str]) -> tuple[list[str], list[tuple[str, list[str]]]]:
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
    return header, sections


def rotate_log(log_path: Path, bundle_root: Path, *, keep_month: str | None = None, apply: bool = False) -> dict[str, int]:
    cur_month = keep_month or local_today()[:7]

    def _partition(lp: Path) -> tuple[list[str], list[tuple[str, list[str]]], dict[str, list[tuple[str, list[str]]]]]:
        if not lp.exists() or not is_safe_bundle_path(lp, bundle_root):
            return [], [], {}
        header, sections = _split_log_sections(split_lines(lp.read_text(encoding="utf-8")))
        kept: list[tuple[str, list[str]]] = []
        moved: dict[str, list[tuple[str, list[str]]]] = {}
        for d, buf in sections:
            if d[:7] < cur_month:
                moved.setdefault(d[:7], []).append((d, buf))
            else:
                kept.append((d, buf))
        return header, kept, moved

    if not apply:
        _, _, moved = _partition(log_path)
        return {"moved_sections": sum(len(v) for v in moved.values()), "months": len(moved)}

    with locked_bundle(bundle_root):
        header, kept, moved = _partition(log_path)
        moved_count = sum(len(v) for v in moved.values())
        if moved_count == 0:
            return {"moved_sections": 0, "months": 0}
        archive_dir = log_path.parent / "log"
        archive_dir.mkdir(parents=True, exist_ok=True)
        for ym, blocks in sorted(moved.items()):
            arch = archive_dir / f"{ym}.md"
            if not is_safe_bundle_path(arch, bundle_root):
                raise ConfigError(f"Refused to write archive log outside bundle root: {arch}")
            if arch.exists():
                arch_header, arch_sections = _split_log_sections(split_lines(arch.read_text(encoding="utf-8")))
            else:
                arch_header, arch_sections = [f"# Update Log ({ym})"], []
            by_date: dict[str, list[str]] = {}
            for d, buf in blocks + arch_sections:
                items = [x for x in buf[1:] if x.strip()]
                bucket = by_date.setdefault(d, [])
                for it in items:
                    if it not in bucket:
                        bucket.append(it)
            merged_blocks = [
                "\n".join([f"## {d}", *by_date[d]]).strip()
                for d in sorted(by_date.keys(), reverse=True)
            ]
            head_txt = "\n".join(arch_header).strip() or f"# Update Log ({ym})"
            atomic_write(arch, head_txt + "\n\n" + "\n\n".join(merged_blocks) + "\n")
        new_body = "\n".join(header).rstrip()
        if kept:
            new_body += "\n\n" + "\n\n".join("\n".join(b).strip() for _, b in kept)
        atomic_write(log_path, new_body.rstrip() + "\n")
    return {"moved_sections": moved_count, "months": len(moved)}


def _unique_path(directory: Path, base_slug: str) -> Path:
    if base_slug.lower() not in RESERVED_STEMS:
        cand = directory / f"{base_slug}.md"
        if not cand.exists():
            return cand
    i = 2
    while (directory / f"{base_slug}-{i}.md").exists():
        i += 1
    return directory / f"{base_slug}-{i}.md"


def resolve_target_concept(bundle_root: Path, ref: str, *, project: str = "") -> Path:
    if project:
        project = validate_project_name(project)
    raw = ref.strip()
    if not raw:
        raise ConfigError("Empty concept reference")

    # 1. Existing absolute filesystem path inside bundle_root
    p_raw = Path(raw)
    if p_raw.is_absolute():
        if p_raw.is_file() and is_safe_bundle_path(p_raw, bundle_root):
            rc = p_raw.resolve()
            if _is_selectable_concept_path(bundle_root, rc):
                return rc
            raise ConfigError(f"Not a selectable concept record: {ref!r}")

    raw_norm = raw.replace("\\", "/")
    clean = raw_norm.lstrip("/")
    if not clean.endswith(".md"):
        clean += ".md"

    # 2. Explicit path containing '/' (no filename-only rglob fallback!)
    if "/" in raw_norm:
        cands = [bundle_root / clean]
        if project and not raw_norm.startswith("/"):
            cands.insert(0, bundle_root / "projects" / project / clean)
        for c in cands:
            if c.is_file() and is_safe_bundle_path(c, bundle_root):
                rc = c.resolve()
                if _is_selectable_concept_path(bundle_root, rc):
                    return rc
                raise ConfigError(f"Not a selectable concept record: {ref!r}")
        raise ConfigError(f"Concept not found: {ref!r}")

    # 3. Bare stem lookup within selectable concept files only
    root = (bundle_root / "projects" / project) if project and (bundle_root / "projects" / project).is_dir() else bundle_root
    stem = Path(clean).stem
    matches: list[Path] = []
    for root_s, dirnames, filenames in os.walk(root, followlinks=False):
        rp = Path(root_s)
        dirnames[:] = sorted(
            dn
            for dn in dirnames
            if not dn.startswith(".")
            and not (rp / dn).is_symlink()
            and not is_bookshelf_asset_dir(bundle_root, rp / dn)
        )
        for fn in sorted(filenames):
            if fn.lower().endswith(".md") and Path(fn).stem == stem:
                cand = rp / fn
                if _is_selectable_concept_path(bundle_root, cand):
                    matches.append(cand)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ConfigError(f"Ambiguous concept {ref!r}: {[_rel_to_bundle(m, bundle_root).as_posix() for m in matches]}")
    raise ConfigError(f"Concept not found: {ref!r}")


def _target_dir_for(bundle_root: Path, project: str, concept_type: str, topic: str, *, shelf: bool = False) -> Path:
    ct = concept_type.lower()
    if shelf or ct in ("paper", "thesis", "slides", "poster", "document", "form"):
        base = bundle_root / "bookshelf"
        return base.joinpath(*shelf_topic_slug(topic).split("/")) if topic else base
    elif project:
        pbase = bundle_root / "projects" / project
        if ct == "decision":
            base = pbase / "decisions"
        elif ct == "rejected":
            base = pbase / "decisions" / "rejected"
        elif ct == "incident":
            base = pbase / "incidents"
        elif ct == "conflict":
            base = pbase / "conflicts"
        elif ct == "rule":
            base = pbase / "rules"
        else:
            base = pbase / "notes"
    else:
        if ct == "rule":
            base = bundle_root / "rules"
        elif ct == "incident":
            base = bundle_root / "incidents"
        elif ct == "conflict":
            base = bundle_root / "conflicts"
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
        if _URI_SCHEME_RE.match(s):
            out.append(s)
            continue
        resolved = resolve_target_concept(bundle_root, s, project=project)
        out.append("/" + _rel_to_bundle(resolved, bundle_root).as_posix())
    return list(dict.fromkeys(out))


def _ensure_concept_in_scope(bundle_root: Path, path: Path, project: str) -> None:
    rel = _rel_to_bundle(path, bundle_root).as_posix()
    actual_proj = infer_project_from_rel(rel)
    if project and actual_proj.lower() != project.lower():
        raise ConfigError(f"Concept {rel!r} does not belong to project {project!r}")
    if not project and actual_proj:
        raise ConfigError(f"Concept {rel!r} belongs to project {actual_proj!r}, not shared scope")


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
    if project:
        project = validate_project_name(project)
    if check_secrets:
        for val in (title, description, body, quote, rule, error_substr, reopen_when, *(tags or [])):
            if sec := detect_secret(val):
                raise ConfigError(f"Refused to store potential secret ({sec})")

    eff_lang = detect_bundle_language(bundle_root, fallback=language)
    if project and not (bundle_root / "projects" / project / "index.md").exists():
        init_project(bundle_root, project, language=eff_lang)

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
        fm["verified"] = _append_verified(None, verified_by, now_iso)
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
        old_path: Path | None = None
        old_fm: dict[str, Any] | None = None
        old_body = ""
        old_raw_backup: str | None = None
        if supersedes:
            old_path = resolve_target_concept(bundle_root, supersedes, project=project)
            _ensure_concept_in_scope(bundle_root, old_path, project)
            old_raw_backup = old_path.read_text(encoding="utf-8")
            old_fm, old_body, err = split_frontmatter(old_raw_backup)
            if err or not old_fm:
                raise ConfigError(f"Cannot supersede malformed concept {old_path}: {err}")
            if old_fm.get("superseded_by"):
                raise ConfigError(
                    f"Concept {_rel_to_bundle(old_path, bundle_root).as_posix()!r} is already superseded by {old_fm['superseded_by']!r}"
                )
        ensure_safe_bundle_path(target_dir, bundle_root, label="target directory")
        log_target = (bundle_root / "projects" / project / "log.md") if project else (bundle_root / "log.md")
        ensure_safe_bundle_path(log_target, bundle_root, label="log")
        target_dir.mkdir(parents=True, exist_ok=True)
        raw_topic = topic.strip()
        topic_idx = target_dir / "index.md"
        if raw_topic and target_dir.name != raw_topic.lower() and not topic_idx.exists():
            ensure_safe_bundle_path(topic_idx, bundle_root, label="topic index")
            atomic_write(topic_idx, f"# {raw_topic}\n")
        out_path = _unique_path(target_dir, file_slug)
        ensure_safe_bundle_path(out_path, bundle_root, label="concept")
        rel_new = out_path.relative_to(bundle_root).as_posix()
        log_msg = f"[{title.strip()}](/{rel_new})"
        if check_secrets:
            if sec := detect_secret(log_msg):
                raise ConfigError(f"Refused to store potential secret ({sec})")
        atomic_write(out_path, dump_frontmatter(fm, body))
        old_written = False
        try:
            if old_path is not None and old_fm is not None:
                old_fm["status"] = "deprecated"
                old_fm["superseded_by"] = "/" + rel_new
                atomic_write(old_path, dump_frontmatter(old_fm, old_body))
                old_written = True
            scope = [target_dir, *([old_path.parent] if old_path is not None else [])]
            regenerate_indexes(bundle_root, language=eff_lang, scope_dirs=scope)
            append_log(log_target, bundle_root, concept_type, log_msg, check_secrets=check_secrets)
        except Exception:
            with contextlib.suppress(OSError):
                out_path.unlink(missing_ok=True)
            if old_written and old_path is not None and old_raw_backup is not None:
                with contextlib.suppress(OSError):
                    atomic_write(old_path, old_raw_backup)
            raise
    return out_path


_HEADING_RE = re.compile(r"^#{1,2}\s+(.+?)\s*$")
_INLINE_QUOTE_RE = re.compile(r'(?:"[^"\n]+"|「[^」\n]+」)')
_DEPENDS_BULLET_RE = re.compile(r"^[-*]\s*(?:Depends on|前提)\s*:", re.IGNORECASE)


def _markdown_sections(body: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    cur = ""
    for ln in split_lines(body):
        if m := _HEADING_RE.match(ln.strip()):
            cur = m.group(1).strip().lower()
            sections.setdefault(cur, [])
        elif cur and ln.strip():
            sections[cur].append(ln.strip())
    return sections


def _ensure_concept_has_basis(bundle_root: Path, path: Path, fm: dict[str, Any], body: str) -> None:
    rel_posix = _rel_to_bundle(path, bundle_root).as_posix()
    has_sources = isinstance(fm.get("sources"), list) and any(
        isinstance(s, dict) and str(s.get("resource") or "").strip() for s in fm["sources"]
    )
    has_resource = bool(str(fm.get("resource") or "").strip())
    has_fm_quote = bool(str(fm.get("x-labmemo-quote") or "").strip())

    if rel_posix.startswith("bookshelf/"):
        has_pages = (path.parent / path.stem / "pages.txt").is_file()
        if not (has_resource or has_sources or has_pages):
            raise ConfigError(
                "Bookshelf verification requires a recorded source (`resource`, `sources`/DOI, or extracted `pages.txt`); "
                "pass `--doi DOI` to `labmemo shelf verify` or re-add with a source file."
            )
        return

    ctype = str(fm.get("type") or "").strip().lower()
    if ctype == "conflict":
        raise ConfigError("Conflict records cannot be marked verified; close them after agreement with `labmemo record resolve`.")

    sections = _markdown_sections(body)
    quote_lines = sections.get("user words", []) + sections.get("ユーザーの言葉", [])
    basis_lines = [
        ln
        for ln in (sections.get("basis and premises", []) + sections.get("根拠と前提", []))
        if not _DEPENDS_BULLET_RE.match(ln)
    ]

    if ctype == "rule":
        bullets = [ln for ln in split_lines(body) if is_rule_bullet_line(ln)]
        all_quoted = bool(bullets) and all(bool(_INLINE_QUOTE_RE.search(ln)) for ln in bullets)
        if not (has_fm_quote or has_sources or has_resource or all_quoted):
            raise ConfigError(
                "Verifying a Rule requires a recorded user quote; pass `--quote \"...\"` to `labmemo verify`."
            )
        return

    if ctype == "decision":
        if not (has_fm_quote or has_sources or has_resource or quote_lines or basis_lines):
            raise ConfigError(
                "Verifying a Decision requires an auditable basis; pass `--quote \"...\"` or `--evidence \"...\"` to `labmemo verify`."
            )
        return

    if ctype == "note":
        detail_lines = sections.get("details", []) + sections.get("詳細", [])
        if not (has_fm_quote or has_sources or has_resource or quote_lines or detail_lines or basis_lines):
            raise ConfigError(
                "Verifying a Note requires recorded details or a user quote; pass `--evidence \"...\"` or `--quote \"...\"` to `labmemo verify`."
            )
        return

    if ctype == "rejected":
        reason_lines = sections.get("reason", []) + sections.get("却下理由", [])
        if not (has_fm_quote or has_sources or has_resource or quote_lines or reason_lines or basis_lines):
            raise ConfigError(
                "Verifying a Rejected record requires a recorded reason or basis; pass `--quote \"...\"` or `--evidence \"...\"` to `labmemo verify`."
            )
        return

    if ctype == "incident":
        inc_lines = (
            sections.get("root cause", [])
            + sections.get("原因", [])
            + sections.get("resolution and verification", [])
            + sections.get("対処と確認手順", [])
        )
        has_inc_fields = bool(
            str(fm.get("x-labmemo-rule") or "").strip()
            or _as_str_list(fm.get("x-labmemo-on"))
            or str(fm.get("x-labmemo-error") or "").strip()
        )
        if not (has_fm_quote or has_sources or has_resource or has_inc_fields or inc_lines or basis_lines):
            raise ConfigError(
                "Verifying an Incident requires recorded prevention/resolution details or `--evidence \"...\"`."
            )
        return


def verify_concept(
    bundle_root: Path,
    ref: str,
    verified_by: str = "agent/labmemo",
    *,
    project: str = "",
    quote: str = "",
    evidence: str = "",
    doi: str = "",
) -> Path:
    clean_quote = re.sub(r"\s+", " ", quote or "").strip()
    clean_evidence = (evidence or "").strip()
    clean_doi = (doi or "").strip().removeprefix("https://doi.org/").removeprefix("http://doi.org/")
    for val in (clean_quote, clean_evidence, clean_doi):
        if sec := detect_secret(val):
            raise ConfigError(f"Refused to store potential secret ({sec})")

    with locked_bundle(bundle_root):
        path = resolve_target_concept(bundle_root, ref, project=project)
        fm, body, err = split_frontmatter(path.read_text(encoding="utf-8"))
        if err or not fm:
            raise ConfigError(f"Malformed concept {path}: {err}")
        ctype = str(fm.get("type") or "").strip().lower()
        is_ja = detect_bundle_language(bundle_root).startswith("ja")

        if clean_doi:
            doi_url = f"https://doi.org/{clean_doi}"
            if not str(fm.get("resource") or "").strip():
                fm["resource"] = doi_url
            srcs = list(fm.get("sources")) if isinstance(fm.get("sources"), list) else []
            if not any(isinstance(s, dict) and s.get("resource") == doi_url for s in srcs):
                srcs.append({"id": "doi", "resource": doi_url, "title": f"DOI {clean_doi}"})
            fm["sources"] = srcs

        if clean_quote:
            fm["x-labmemo-quote"] = clean_quote
            if ctype in ("decision", "rejected", "note"):
                sections = _markdown_sections(body)
                if not (sections.get("user words") or sections.get("ユーザーの言葉")):
                    q_head = "ユーザーの言葉" if is_ja else "User Words"
                    body = f"{body.rstrip()}\n\n# {q_head}\n\n> {clean_quote}"

        if clean_evidence and ctype != "rule":
            sections = _markdown_sections(body)
            if ctype == "note":
                if not (sections.get("details") or sections.get("詳細")):
                    d_head = "詳細" if is_ja else "Details"
                    body = f"{body.rstrip()}\n\n# {d_head}\n\n{clean_evidence}"
                else:
                    body = f"{body.rstrip()}\n- {clean_evidence}"
            else:
                if not (sections.get("basis and premises") or sections.get("根拠と前提")):
                    b_head = "根拠と前提" if is_ja else "Basis and Premises"
                    body = f"{body.rstrip()}\n\n# {b_head}\n\n- {clean_evidence}"
                else:
                    body = f"{body.rstrip()}\n- {clean_evidence}"

        _ensure_concept_has_basis(bundle_root, path, fm, body)

        if ctype == "rule":
            body_lines = split_lines(body)
            if any(is_rule_bullet_line(ln) for ln in body_lines) or fm.get(BULLET_TRUST_KEY):
                body = "\n".join(
                    strip_unverified_bullet_line(ln) if is_rule_bullet_line(ln) else ln
                    for ln in body_lines
                )
                fm[BULLET_TRUST_KEY] = BULLET_TRUST_PER_BULLET
        ver_iso = utc_now_iso()
        gen_raw = fm.get("generated")
        gen_dt = parse_timestamp(gen_raw.get("at")) if isinstance(gen_raw, dict) else None
        ver_dt = parse_timestamp(ver_iso)
        if gen_dt is not None and ver_dt is not None and ver_dt < gen_dt:
            ver_iso = gen_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        fm["verified"] = _append_verified(fm.get("verified"), verified_by, ver_iso)
        atomic_write(path, dump_frontmatter(fm, body))
    return path


def resolve_conflict(
    bundle_root: Path,
    ref: str,
    resolution: str,
    *,
    merged_into: str = "",
    project: str = "",
    language: str = "en",
) -> Path:
    if sec := detect_secret(resolution):
        raise ConfigError(f"Refused to store potential secret ({sec})")
    eff_lang = detect_bundle_language(bundle_root, fallback=language)
    with locked_bundle(bundle_root):
        path = resolve_target_concept(bundle_root, ref, project=project)
        _ensure_concept_in_scope(bundle_root, path, project)
        orig_raw = path.read_text(encoding="utf-8")
        fm, body, err = split_frontmatter(orig_raw)
        if err or not fm:
            raise ConfigError(f"Malformed concept {path}: {err}")
        if str(fm.get("type") or "").strip().lower() != "conflict":
            raise ConfigError(f"Target concept {path} is type {fm.get('type')!r}, not 'Conflict'; use `record retract` for other record types")
        fm["status"] = "deprecated"
        fm["x-labmemo-retracted-reason"] = resolution.strip()
        if merged_into.strip():
            m_clean = merged_into.strip()
            if _URI_SCHEME_RE.match(m_clean):
                fm["superseded_by"] = m_clean
            else:
                target_p = resolve_target_concept(bundle_root, m_clean, project=project)
                if target_p.resolve() == path.resolve():
                    raise ConfigError(f"Conflict cannot be merged into itself: {path}")
                fm["superseded_by"] = "/" + _rel_to_bundle(target_p, bundle_root).as_posix()
        rel = _rel_to_bundle(path, bundle_root).as_posix()
        proj = project or infer_project_from_rel(rel)
        log_target = (bundle_root / "projects" / proj / "log.md") if proj else (bundle_root / "log.md")
        ensure_safe_bundle_path(log_target, bundle_root, label="log")
        log_msg = f"Resolved [{fm.get('title', path.stem)}](/{rel}): {resolution.strip()}"
        if sec := detect_secret(log_msg):
            raise ConfigError(f"Refused to store potential secret ({sec})")
        heading = "解消" if eff_lang.startswith("ja") else "Resolved"
        body = body.rstrip() + f"\n\n# {heading} ({local_today()})\n\n{resolution.strip()}\n"
        atomic_write(path, dump_frontmatter(fm, body))
        try:
            regenerate_indexes(bundle_root, language=eff_lang, scope_dirs=[path.parent])
            append_log(log_target, bundle_root, "Resolved", log_msg)
        except Exception:
            with contextlib.suppress(OSError):
                atomic_write(path, orig_raw)
            raise
    return path


def retract_concept(bundle_root: Path, ref: str, reason: str, *, project: str = "", language: str = "en") -> Path:
    if sec := detect_secret(reason):
        raise ConfigError(f"Refused to store potential secret ({sec})")
    eff_lang = detect_bundle_language(bundle_root, fallback=language)
    with locked_bundle(bundle_root):
        path = resolve_target_concept(bundle_root, ref, project=project)
        _ensure_concept_in_scope(bundle_root, path, project)
        orig_raw = path.read_text(encoding="utf-8")
        fm, body, err = split_frontmatter(orig_raw)
        if err or not fm:
            raise ConfigError(f"Malformed concept {path}: {err}")
        rel = _rel_to_bundle(path, bundle_root).as_posix()
        proj = project or infer_project_from_rel(rel)
        log_target = (bundle_root / "projects" / proj / "log.md") if proj else (bundle_root / "log.md")
        ensure_safe_bundle_path(log_target, bundle_root, label="log")
        log_msg = f"Retracted [{fm.get('title', path.stem)}](/{rel}): {reason.strip()}"
        if sec := detect_secret(log_msg):
            raise ConfigError(f"Refused to store potential secret ({sec})")
        fm["status"] = "deprecated"
        fm["x-labmemo-retracted-reason"] = reason.strip()
        body = body.rstrip() + f"\n\n# Retracted ({local_today()})\n\n{reason.strip()}\n"
        atomic_write(path, dump_frontmatter(fm, body))
        try:
            regenerate_indexes(bundle_root, language=eff_lang, scope_dirs=[path.parent])
            append_log(log_target, bundle_root, "Deprecation", log_msg)
        except Exception:
            with contextlib.suppress(OSError):
                atomic_write(path, orig_raw)
            raise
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


def extract_project_one_liner(pidx: Path, max_chars: int | None = None) -> str:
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
        s = _BULLET_PREFIX_RE.sub("", s).strip()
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
        if max_chars is not None and max_chars > 0 and len(first_sent) > max_chars:
            return first_sent[: max_chars - 1].rstrip() + "…"
        return first_sent
    return ""


def _replace_root_managed_sections(body: str, managed_block: str) -> str:
    """Replace only the managed # Projects / # Shared sections, preserving manual sections before and after."""
    lines = split_lines(body)
    sections: list[tuple[str, list[str]]] = []
    preamble: list[str] = []
    cur_heading: str | None = None
    cur_buf: list[str] = []
    for ln in lines:
        if ln.startswith("# "):
            if cur_heading is None:
                preamble = cur_buf
            else:
                sections.append((cur_heading, cur_buf))
            cur_heading = ln[2:].strip()
            cur_buf = [ln]
        else:
            cur_buf.append(ln)
    if cur_heading is None:
        preamble = cur_buf
    else:
        sections.append((cur_heading, cur_buf))

    out_parts: list[str] = []
    pre_txt = "\n".join(preamble).strip()
    if pre_txt:
        out_parts.append(pre_txt)
    inserted = False
    for head, buf in sections:
        if head.lower() in _ROOT_MANAGED_HEADINGS:
            if not inserted:
                out_parts.append(managed_block.strip())
                inserted = True
            continue
        sec_txt = "\n".join(buf).strip()
        if sec_txt:
            out_parts.append(sec_txt)
    if not inserted:
        out_parts.append(managed_block.strip())
    return "\n\n".join(out_parts)


def _parse_existing_index_counts(idx_path: Path) -> dict[str, int]:
    """Read target -> count mappings from an existing generated index.md for O(1) incremental updates."""
    counts: dict[str, int] = {}
    if not idx_path.is_file():
        return counts
    try:
        text = idx_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return counts
    _, body, _ = split_frontmatter(text)
    for ln in split_lines(body):
        if m := _EXISTING_COUNT_RE.match(ln.strip()):
            counts[m.group(1).strip()] = int(m.group(2))
    return counts


def _classify_scope_dirs(bundle_root: Path, scope_dirs: list[Path]) -> tuple[set[str], set[str]] | None:
    """Partition scope_dirs into (project_names, shared_top_folders), or None if full rebuild is needed."""
    root_res = bundle_root.resolve()
    target_projects: set[str] = set()
    target_shared: set[str] = set()
    allowed_shared = set(BUNDLE_FOLDERS) - {"projects"} | {"conflicts"}
    for sd in scope_dirs:
        try:
            rel = sd.resolve().relative_to(root_res)
        except (OSError, ValueError):
            return None
        if not rel.parts:
            return None
        top = rel.parts[0]
        if top == "projects":
            if len(rel.parts) < 2:
                return None
            target_projects.add(rel.parts[1])
        elif top in allowed_shared:
            target_shared.add(top)
        else:
            return None
    if not target_projects and not target_shared:
        return None
    return target_projects, target_shared


def regenerate_indexes(
    bundle_root: Path,
    *,
    language: str | None = None,
    scope_dirs: list[Path] | None = None,
) -> int:
    """Regenerate subdirectory index.md files (no frontmatter per OKF §8) and root/project TOC sections.

    When scope_dirs is provided, only affected projects or top-level shared folders are walked and updated,
    preserving exact parity with a full rebuild while avoiding O(N_total) scans on large bundles.
    """
    eff_lang = language if language is not None else detect_bundle_language(bundle_root, fallback="en")
    is_ja = eff_lang.startswith("ja")
    updated = 0

    project_roots: set[Path] = set()
    p_base = bundle_root / "projects"
    if p_base.is_dir() and is_safe_bundle_path(p_base, bundle_root):
        for pd in sorted(p_base.iterdir()):
            if pd.is_dir() and not pd.name.startswith(".") and not pd.is_symlink():
                project_roots.add(pd)

    scoped: tuple[set[str], set[str]] | None = None
    if scope_dirs is not None:
        scoped = _classify_scope_dirs(bundle_root, scope_dirs)
        if scoped is not None:
            # Incremental mode relies on existing projects/index.md & root index.md for untouched counts;
            # fall back to a full pass if either top-level index does not exist yet.
            t_projs, t_shared = scoped
            if t_projs and (p_base.is_dir() and not (p_base / "index.md").is_file()):
                scoped = None
            elif t_shared and not (bundle_root / "index.md").is_file():
                scoped = None

    if scoped is None:
        concepts = iter_concepts(bundle_root.name, bundle_root)
        target_project_roots = project_roots
        target_shared_folders: set[str] | None = None
    else:
        t_projs, t_shared = scoped
        target_project_roots = {bundle_root / "projects" / p for p in t_projs if (bundle_root / "projects" / p) in project_roots}
        target_shared_folders = t_shared
        concepts = []
        for pd in sorted(target_project_roots):
            concepts.extend(iter_concepts(bundle_root.name, bundle_root, subdir=pd))
        for sf in sorted(t_shared):
            sdir = bundle_root / sf
            if sdir.is_dir() and not sdir.is_symlink():
                concepts.extend(iter_concepts(bundle_root.name, bundle_root, subdir=sdir))

    by_dir: dict[Path, list[ConceptDoc]] = {}
    active_counts: dict[Path, int] = {}
    proj_dec_counts: dict[str, int] = {}
    proj_rej_counts: dict[str, int] = {}
    proj_inc_counts: dict[str, int] = {}
    proj_conf_counts: dict[str, int] = {}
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
            elif sec == "conflicts":
                proj_conf_counts[doc.project] = proj_conf_counts.get(doc.project, 0) + 1
            elif sec == "notes":
                proj_note_counts[doc.project] = proj_note_counts.get(doc.project, 0) + 1

    subdirs: set[Path] = set()
    walk_roots: list[Path] = []
    if scoped is None:
        for folder in (*BUNDLE_FOLDERS, "conflicts"):
            rf = bundle_root / folder
            if rf.is_dir() and not rf.is_symlink():
                subdirs.add(rf)
                walk_roots.append(rf)
    else:
        t_projs, t_shared = scoped
        if t_projs and p_base.is_dir() and not p_base.is_symlink():
            subdirs.add(p_base)
            # Populate untouched project counts from existing projects/index.md so projects/index.md stays exact
            prev_p_counts = _parse_existing_index_counts(p_base / "index.md")
            for pd in project_roots:
                if pd not in target_project_roots:
                    active_counts[pd] = prev_p_counts.get(f"{pd.name}/index.md", 0)
            for pd in sorted(target_project_roots):
                walk_roots.append(pd)
        for sf in sorted(t_shared):
            rf = bundle_root / sf
            if rf.is_dir() and not rf.is_symlink():
                subdirs.add(rf)
                walk_roots.append(rf)

    for rf in walk_roots:
        for root_s, dirnames, _ in os.walk(rf, followlinks=False):
            rp = Path(root_s)
            kept_dirs: list[str] = []
            for dn in sorted(dirnames):
                if dn.startswith(".") or (dn == "log" and (rp == bundle_root or rp in project_roots)):
                    continue
                p = rp / dn
                if p.is_symlink() or is_bookshelf_asset_dir(bundle_root, p):
                    continue
                kept_dirs.append(dn)
                if p in project_roots:
                    continue
                if p in non_empty_dirs or p.parent in project_roots or (p / "index.md").is_file():
                    subdirs.add(p)
            dirnames[:] = kept_dirs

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
            if c.is_dir() and not c.name.startswith(".") and not c.is_symlink() and (c in subdirs or c in project_roots)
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
        idx_out = d / "index.md"
        if is_safe_bundle_path(idx_out, bundle_root) and _write_if_changed(idx_out, "\n".join(lines).rstrip() + "\n"):
            updated += 1

    for pd in sorted(target_project_roots):
        pidx = pd / "index.md"
        if not pidx.is_file() or not is_safe_bundle_path(pidx, bundle_root):
            continue
        pbody = pidx.read_text(encoding="utf-8")
        n_rules = _count_rule_bullets(pd / "rules" / "constraints.md")
        n_dec = proj_dec_counts.get(pd.name, 0)
        n_rej = proj_rej_counts.get(pd.name, 0)
        n_inc = proj_inc_counts.get(pd.name, 0)
        n_conf = proj_conf_counts.get(pd.name, 0)
        n_notes = proj_note_counts.get(pd.name, 0)
        toc = (
            [
                "## 目次",
                "",
                f"* [制約](rules/constraints.md) - {n_rules} 件",
                f"* [決定と却下](decisions/index.md) - 有効 {n_dec} 件・却下 {n_rej} 件",
                f"* [失敗記録](incidents/index.md) - {n_inc} 件",
                *([f"* [衝突記録](conflicts/index.md) - 未解決 {n_conf} 件"] if n_conf or (pd / "conflicts").is_dir() else []),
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
                *([f"* [Conflicts](conflicts/index.md) - {n_conf} active"] if n_conf or (pd / "conflicts").is_dir() else []),
                *([f"* [Notes](notes/index.md) - {n_notes} active"] if n_notes or (pd / "notes").is_dir() else []),
                "* [Update Log](log.md)",
            ]
        )
        toc_re = re.compile(r"(?ms)^##\s+(?:目次|Contents)[ \t]*$.*?(?=^##\s|\Z)")
        if m_toc := toc_re.search(pbody):
            trailing = pbody[m_toc.end() :]
            replacement = "\n".join(toc) + ("\n\n" if trailing.strip() else "\n")
            new_pbody = pbody[: m_toc.start()] + replacement + trailing
        else:
            new_pbody = pbody.rstrip() + "\n\n" + "\n".join(toc)
        if _write_if_changed(pidx, new_pbody.rstrip() + "\n"):
            updated += 1

    root_idx = bundle_root / "index.md"
    need_root_update = scoped is None or bool(target_shared_folders)
    if not need_root_update and root_idx.is_file() and is_safe_bundle_path(root_idx, bundle_root):
        try:
            root_text_quick = root_idx.read_text(encoding="utf-8", errors="replace")
            for pd in target_project_roots:
                if f"(projects/{pd.name}/index.md)" not in root_text_quick:
                    need_root_update = True
                    break
        except OSError:
            need_root_update = True

    if need_root_update and root_idx.is_file() and is_safe_bundle_path(root_idx, bundle_root):
        fm, body, err = split_frontmatter(root_idx.read_text(encoding="utf-8"))
        if not err:
            if scoped is None:
                n_rules = sum(1 for c in concepts if c.rel_path.startswith("rules/") and c.status != "deprecated")
                n_notes = sum(1 for c in concepts if c.rel_path.startswith("notes/") and c.status != "deprecated")
                n_inc = sum(1 for c in concepts if c.rel_path.startswith("incidents/") and c.status != "deprecated")
                n_conf = sum(1 for c in concepts if c.rel_path.startswith("conflicts/") and c.status != "deprecated")
                n_shelf = sum(1 for c in concepts if c.rel_path.startswith("bookshelf/") and c.status != "deprecated")
            else:
                prev_root_counts = _parse_existing_index_counts(root_idx)
                t_shared_set = target_shared_folders or set()

                def _shared_cnt(folder: str) -> int:
                    if folder in t_shared_set:
                        return sum(1 for c in concepts if c.rel_path.startswith(f"{folder}/") and c.status != "deprecated")
                    return prev_root_counts.get(f"{folder}/index.md", 0)

                n_rules = _shared_cnt("rules")
                n_notes = _shared_cnt("notes")
                n_inc = _shared_cnt("incidents")
                n_conf = _shared_cnt("conflicts")
                n_shelf = _shared_cnt("bookshelf")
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
                    *([f"* [衝突記録](conflicts/index.md) - 未解決 {n_conf} 件"] if n_conf or (bundle_root / "conflicts").is_dir() else []),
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
                    *([f"* [Conflicts](conflicts/index.md) - {n_conf} active"] if n_conf or (bundle_root / "conflicts").is_dir() else []),
                    f"* [Bookshelf](bookshelf/index.md) - {n_shelf} items",
                    "* [Update Log](log.md)",
                ]
            )
            new_body = _replace_root_managed_sections(body, "\n".join(sec))
            if _write_if_changed(root_idx, dump_frontmatter(fm or {}, new_body)):
                updated += 1
    return updated


def validate_bundle(bundle_root: Path, *, max_topic_files: int = 20, project: str = "") -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    concepts: dict[Path, ConceptDoc] = {}
    indexes = logs = assets = 0
    stale: list[str] = []
    oversized_indexes: list[tuple[str, int]] = []
    dir_counts: dict[Path, int] = {}

    walk_root = bundle_root
    if project:
        clean_proj = validate_project_name(project)
        walk_root = bundle_root / "projects" / clean_proj
        if not walk_root.is_dir():
            errors.append(f"projects/{clean_proj}: project directory is missing")
            return {
                "concepts": 0,
                "indexes": 0,
                "logs": 0,
                "assets": 0,
                "stale": [],
                "oversized_dirs": [],
                "oversized_indexes": [],
                "open_conflicts": [],
                "errors": errors,
                "warnings": warnings,
            }
        if not is_safe_bundle_path(walk_root, bundle_root):
            errors.append(f"projects/{clean_proj}: symlink escapes bundle root")
            return {
                "concepts": 0,
                "indexes": 0,
                "logs": 0,
                "assets": 0,
                "stale": [],
                "oversized_dirs": [],
                "oversized_indexes": [],
                "open_conflicts": [],
                "errors": errors,
                "warnings": warnings,
            }
    elif not (bundle_root / "index.md").is_file():
        errors.append("index.md: root index.md is missing (OKF §8.1)")

    for root_s, dirnames, filenames in os.walk(walk_root, followlinks=False):
        rp = Path(root_s)
        kept_dirs: list[str] = []
        for dn in sorted(dirnames):
            if dn.startswith("."):
                continue
            dp = rp / dn
            if dp.is_symlink():
                if not is_safe_bundle_path(dp, bundle_root):
                    errors.append(f"{dp.relative_to(bundle_root).as_posix()}: symlink escapes bundle root")
                continue
            kept_dirs.append(dn)
        dirnames[:] = kept_dirs

        seen_md_stems: dict[str, str] = {}
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            p = rp / fn
            rel = p.relative_to(bundle_root)
            if p.is_symlink() and not is_safe_bundle_path(p, bundle_root):
                errors.append(f"{rel.as_posix()}: symlink escapes bundle root")
                continue
            if is_bookshelf_asset_file(bundle_root, p) or p.suffix.lower() != ".md":
                assets += 1
                continue
            stem_key = p.stem.lower()
            if stem_key in seen_md_stems:
                warnings.append(
                    f"{rel.as_posix()}: collides in case-insensitive stem with {seen_md_stems[stem_key]}"
                )
            else:
                seen_md_stems[stem_key] = rel.as_posix()
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                errors.append(f"{rel.as_posix()}: unreadable file ({exc})")
                continue
            fm, body, err = split_frontmatter(text)
            if err:
                errors.append(f"{rel.as_posix()}: {err}")
                continue
            if p.name == "index.md":
                indexes += 1
                if p.parent != bundle_root and fm is not None:
                    errors.append(f"{rel.as_posix()}: subdirectory index.md must not have frontmatter (OKF §8)")
                if len(rel.parts) == 3 and rel.parts[0] == "projects":
                    n_idx_chars = max(len(text), len(text.encode("utf-16-le")) // 2)
                    if n_idx_chars > OVERFLOW_TRIGGER_CHARS:
                        oversized_indexes.append((rel.as_posix(), n_idx_chars))
                        warnings.append(
                            f"{rel.as_posix()}: {n_idx_chars} chars exceed {OVERFLOW_TRIGGER_CHARS}; "
                            f"compact to <= {OVERFLOW_TARGET_CHARS} chars by moving completed items to log.md"
                        )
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
                if fm["generated"].get("at") is not None and parse_timestamp(fm["generated"]["at"]) is None:
                    errors.append(f"{doc.rel_path}: invalid RFC 3339 generated.at")
            if "verified" in fm:
                v_items = [fm["verified"]] if isinstance(fm["verified"], dict) else (fm["verified"] if isinstance(fm["verified"], list) else [])
                for ev in v_items:
                    if isinstance(ev, dict) and ev.get("at") is not None and parse_timestamp(ev["at"]) is None:
                        errors.append(f"{doc.rel_path}: invalid RFC 3339 verified.at")
            if fm.get("stale_after") is not None and str(fm.get("stale_after")).strip() and parse_timestamp(fm["stale_after"]) is None:
                errors.append(f"{doc.rel_path}: invalid RFC 3339 stale_after")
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

    open_conflicts = [
        {"rel_path": doc.rel_path, "title": doc.title, "project": doc.project}
        for doc in sorted(concepts.values(), key=lambda c: c.rel_path)
        if doc.type.lower() == "conflict" and doc.status != "deprecated"
    ]

    return {
        "concepts": len(concepts),
        "indexes": indexes,
        "logs": logs,
        "assets": assets,
        "stale": stale,
        "oversized_dirs": oversized,
        "oversized_indexes": oversized_indexes,
        "open_conflicts": open_conflicts,
        "errors": errors,
        "warnings": warnings,
    }
