"""Command-line interface for labmemo v0.3 (OKF v0.3 core, 6 command groups)."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import sys
import sysconfig
from pathlib import Path
from typing import Any

from . import __version__
from .config import (
    BundleConfig,
    ConfigError,
    ProjectBinding,
    default_bundle_dir,
    expand,
    is_within,
    load_config,
    save_config,
)
from .hook import fast_hook_main
from .index import MemoIndex
from .migrate import migrate_project
from .okf import (
    append_log,
    append_rule,
    format_decision_body,
    format_incident_body,
    format_note_body,
    format_rejected_body,
    init_bundle,
    init_project,
    iter_concepts,
    normalize_depends,
    parse_log_entries,
    regenerate_indexes,
    resolve_target_concept,
    retract_concept,
    rotate_log,
    split_frontmatter,
    validate_bundle,
    verify_concept,
    write_concept,
)
from .shelf import add_shelf_item

CLI_DESCRIPTION = "Decisions, rules and know-how across projects, for coding agents."
_LINE_REF_RE = re.compile(r"^(.+):(\d+)$")


def _locate_skill_file() -> Path | None:
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "skills" / "labmemo" / "SKILL.md",
        Path(sys.prefix) / "share" / "labmemo" / "skill" / "labmemo" / "SKILL.md",
    ]
    data_dir = sysconfig.get_path("data")
    if data_dir:
        candidates.append(Path(data_dir) / "share" / "labmemo" / "skill" / "labmemo" / "SKILL.md")
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def _default_description(text: str, max_len: int = 140) -> str:
    clean = " ".join(text.strip().splitlines()).strip()
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "…"


def _ensure_project_exists(bundle: BundleConfig, proj: str) -> None:
    if proj and not (bundle.path / "projects" / proj / "index.md").is_file():
        raise ConfigError(
            f"Project {proj!r} does not exist in bundle {bundle.name!r} ({bundle.path}); "
            f"create it first with `labmemo project add {proj}`"
        )


def _emit(data: Any, as_json: bool, text_lines: list[str]) -> int:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        for ln in text_lines:
            print(ln)
    return 0


def _ensure_write_allowed(bundle: BundleConfig) -> None:
    if bundle.readonly:
        raise ConfigError(f"Bundle {bundle.name!r} is configured read-only ({bundle.path})")


def _cmd_init(args: argparse.Namespace) -> int:
    target = Path(expand(args.dir)).resolve() if args.dir else default_bundle_dir()
    cfg = load_config()
    lang = args.language or cfg.language
    init_bundle(target, title=args.title or "", description=args.description or "", language=lang)
    bname = args.name or ("personal" if target == default_bundle_dir() else (target.name.lstrip(".") or "bundle"))
    if not args.no_register:
        if not any(b.path == target for b in cfg.bundles):
            cfg.bundles.append(BundleConfig(name=bname, path=target))
        if args.language:
            cfg.language = args.language
        save_config(cfg)
    skill_path = _locate_skill_file()
    lines = [f"Initialized OKF v0.3 bundle {bname!r} at {target}"]
    if skill_path:
        lines.append(f"Skill file: {skill_path} (see `labmemo skill-path` to link into your agent skills dir)")
    return _emit(
        {
            "bundle": bname,
            "path": str(target),
            "config": str(cfg.config_path),
            "skill_path": str(skill_path) if skill_path else None,
        },
        args.json,
        lines,
    )


def _cmd_skill_path(args: argparse.Namespace) -> int:
    skill_path = _locate_skill_file()
    if skill_path is None:
        raise ConfigError("Bundled SKILL.md was not found in this installation")
    return _emit({"skill_path": str(skill_path)}, args.json, [str(skill_path)])


def _cmd_project(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.project_cmd == "add":
        bundle = cfg.resolve_bundle(args.bundle)
        pdir = bundle.path / "projects" / args.name
        root = Path(expand(args.dir)).resolve() if args.dir else None
        created = False
        if not (pdir / "index.md").is_file():
            _ensure_write_allowed(bundle)
            if not (bundle.path / "index.md").is_file():
                init_bundle(bundle.path, language=cfg.language)
            pdir = init_project(
                bundle.path,
                args.name,
                purpose=args.purpose or "",
                repo_link="",
                language=cfg.language,
            )
            created = True
        cfg.projects = [
            p for p in cfg.projects if not (p.name.lower() == args.name.lower() and p.bundle.lower() == bundle.name.lower())
        ]
        cfg.projects.append(ProjectBinding(name=args.name, bundle=bundle.name, root=root, aliases=tuple(args.alias or [])))
        if not any(b.path == bundle.path for b in cfg.bundles):
            cfg.bundles.append(bundle)
        save_config(cfg)
        verb = "Registered" if created else "Bound existing"
        return _emit(
            {
                "project": args.name,
                "bundle": bundle.name,
                "path": str(pdir),
                "root": str(root) if root else None,
                "created": created,
            },
            args.json,
            [f"{verb} project {args.name!r} in {pdir}" + (f" (dir: {root})" if root else "")],
        )
    if args.project_cmd == "list":
        rows = [
            {"name": p.name, "bundle": p.bundle, "root": str(p.root) if p.root else None, "aliases": list(p.aliases)}
            for p in cfg.projects
        ]
        lines = [
            f"- {r['name']} [{r['bundle']}]"
            + (f" dir={r['root']}" if r["root"] else "")
            + (f" aliases={','.join(r['aliases'])}" if r["aliases"] else "")
            for r in rows
        ] or ["(no registered projects)"]
        return _emit(rows, args.json, lines)
    if args.project_cmd == "remove":
        before = len(cfg.projects)
        cfg.projects = [p for p in cfg.projects if p.name.lower() != args.name.lower()]
        if len(cfg.projects) == before:
            raise ConfigError(f"Project not registered: {args.name!r}")
        save_config(cfg)
        return _emit(
            {"removed": args.name},
            args.json,
            [f"Unregistered project {args.name!r} (Markdown records were not deleted)"],
        )
    raise ConfigError(f"Unknown project command: {args.project_cmd}")


def _cmd_bundle(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.bundle_cmd == "add":
        bpath = Path(expand(args.path)).resolve()
        if not (bpath / "index.md").is_file():
            raise ConfigError(f"Not an OKF bundle (missing index.md): {bpath}")
        bname = args.name or bpath.name.lstrip(".") or "bundle"
        cfg.bundles = [b for b in cfg.bundles if b.name.lower() != bname.lower() and b.path != bpath]
        cfg.bundles.append(BundleConfig(name=bname, path=bpath, readonly=bool(args.readonly)))
        save_config(cfg)
        return _emit(
            {"name": bname, "path": str(bpath), "readonly": bool(args.readonly)},
            args.json,
            [f"Added bundle {bname!r} -> {bpath}" + (" (readonly)" if args.readonly else "")],
        )
    if args.bundle_cmd == "list":
        rows = [{"name": b.name, "path": str(b.path), "readonly": b.readonly} for b in cfg.bundles]
        lines = [f"- {r['name']}: {r['path']}" + (" [readonly]" if r["readonly"] else "") for r in rows] or ["(no bundles)"]
        return _emit(rows, args.json, lines)
    if args.bundle_cmd == "remove":
        before = len(cfg.bundles)
        cfg.bundles = [b for b in cfg.bundles if b.name.lower() != args.name.lower()]
        if len(cfg.bundles) == before:
            raise ConfigError(f"Bundle not registered: {args.name!r}")
        save_config(cfg)
        return _emit({"removed": args.name}, args.json, [f"Removed bundle {args.name!r} from config"])
    raise ConfigError(f"Unknown bundle command: {args.bundle_cmd}")


def _resolve_scope(cfg, scope: str, bundle_opt: str | None) -> tuple[BundleConfig, str]:
    if scope.strip().lower() in ("common", "shared", "root", "-"):
        return cfg.resolve_bundle(bundle_opt), ""
    if bundle_opt:
        return cfg.resolve_bundle(bundle_opt), scope.strip()
    return cfg.resolve_project(scope)


def _resolve_project_with_bundle(cfg, project: str, bundle_opt: str | None) -> tuple[BundleConfig, str]:
    if bundle_opt:
        return cfg.resolve_bundle(bundle_opt), project.strip()
    return cfg.resolve_project(project)


def _cmd_record(args: argparse.Namespace) -> int:
    cfg = load_config()
    rc = args.record_cmd
    if rc == "decide":
        bundle, proj = _resolve_project_with_bundle(cfg, args.project, args.bundle or None)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        quote = args.quote or ""
        title = args.title or args.decision.split("\n", 1)[0][:60]
        description = args.description or _default_description(args.decision)
        depends = normalize_depends(bundle.path, list(args.depends or []), project=proj)
        old_uid = ""
        if args.supersedes:
            old_path = resolve_target_concept(bundle.path, args.supersedes, project=proj)
            old_uid = f"{bundle.name}:{old_path.relative_to(bundle.path).as_posix()[:-3]}"
        verified_by = cfg.user if args.verified else ""
        actor = f"human:{cfg.user}" if args.by == "user" else "agent/labmemo"
        body = format_decision_body(
            args.decision, evidence=args.evidence or "", depends=depends, quote=quote, language=cfg.language
        )
        out = write_concept(
            bundle.path,
            concept_type="Decision",
            title=title,
            description=description,
            body=body,
            project=proj,
            topic=args.topic or "general",
            slug=args.slug or "",
            tags=list(args.tags or []),
            quote=quote,
            depends=depends,
            reopen_when=args.reopen_when or "",
            actor=actor,
            verified_by=verified_by,
            supersedes=args.supersedes or "",
            language=cfg.language,
        )
        impacted: list[dict[str, Any]] = []
        with MemoIndex(cfg) as idx:
            idx.sync()
            if old_uid:
                impacted = idx.dependents(old_uid)
        lines = [f"Recorded decision: {out}"]
        if impacted:
            lines.append("Check dependent active records:")
            for dep in impacted:
                lines.append(f"  - {dep['uid']}: {dep['title']} ({dep['abs_path']})")
        return _emit({"path": str(out), "impacted": [d["uid"] for d in impacted]}, args.json, lines)

    if rc == "reject":
        bundle, proj = _resolve_project_with_bundle(cfg, args.project, args.bundle or None)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        quote = args.quote or ""
        title = args.title or args.proposal[:60]
        body = format_rejected_body(
            args.proposal, args.reason, reopen_when=args.reopen_when or "", quote=quote, language=cfg.language
        )
        out = write_concept(
            bundle.path,
            concept_type="Rejected",
            title=title,
            description=_default_description(args.reason, 120),
            body=body,
            project=proj,
            tags=list(dict.fromkeys(["rejected", *(args.tags or [])])),
            quote=quote,
            reopen_when=args.reopen_when or "",
            verified_by=cfg.user if args.verified else "",
            language=cfg.language,
        )
        return _emit({"path": str(out)}, args.json, [f"Recorded rejection: {out}"])

    if rc == "rule":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        out = append_rule(
            bundle.path,
            args.text,
            project=proj,
            label=args.label or "",
            quote=args.quote or "",
            topic=args.topic or "core",
            verified_by=cfg.user if args.verified else "",
            language=cfg.language,
        )
        return _emit({"path": str(out)}, args.json, [f"Recorded constraint in: {out}"])

    if rc == "incident":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        body = format_incident_body(args.what, args.cause or "", args.resolution or args.rule or "", language=cfg.language)
        out = write_concept(
            bundle.path,
            concept_type="Incident",
            title=args.title,
            description=(args.rule or args.title)[:120],
            body=body,
            project=proj,
            tags=list(dict.fromkeys(["incident", *(args.tags or [])])),
            on_paths=list(args.on or []),
            rule=args.rule or "",
            error_substr=args.error or "",
            language=cfg.language,
        )
        lines = [f"Recorded incident: {out}"]
        if not args.on and not args.error:
            lines.append("Hint: pass --on <glob> or --error <substring> so pretool/posttool hooks and for-path can surface this rule.")
        return _emit({"path": str(out)}, args.json, lines)

    if rc == "note":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        body = format_note_body(args.summary, args.details or "", language=cfg.language)
        out = write_concept(
            bundle.path,
            concept_type="Note",
            title=args.title,
            description=args.summary[:120],
            body=body,
            project=proj,
            topic=args.topic or "",
            tags=list(args.tags or []),
            language=cfg.language,
        )
        return _emit({"path": str(out)}, args.json, [f"Recorded note: {out}"])

    if rc == "log":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        log_path = (bundle.path / "projects" / proj / "log.md") if proj else (bundle.path / "log.md")
        append_log(log_path, bundle.path, args.kind, args.summary, date_str=args.date)
        return _emit({"path": str(log_path)}, args.json, [f"Appended {args.kind} to: {log_path}"])

    if rc == "retract":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        out = retract_concept(bundle.path, args.ref, args.reason, project=proj, language=cfg.language)
        return _emit({"path": str(out)}, args.json, [f"Retracted (deprecated): {out}"])

    raise ConfigError(f"Unknown record command: {rc}")


def _cmd_verify(args: argparse.Namespace) -> int:
    cfg = load_config(cwd=os.getcwd())
    proj = ""
    if args.project:
        bundle, proj = _resolve_project_with_bundle(cfg, args.project, args.bundle or None)
    else:
        bundle = cfg.resolve_bundle(args.bundle or None)
    _ensure_write_allowed(bundle)
    out = verify_concept(bundle.path, args.ref, args.by or cfg.user, project=proj)
    return _emit({"path": str(out), "verified_by": args.by or cfg.user}, args.json, [f"Verified: {out}"])


def _cmd_map(args: argparse.Namespace) -> int:
    cfg = load_config(cwd=os.getcwd())
    data: list[dict[str, Any]] = []
    lines: list[str] = []
    for b in cfg.bundles:
        concepts = iter_concepts(b.name, b.path)
        pbase = b.path / "projects"
        proj_names = sorted(d.name for d in pbase.iterdir() if d.is_dir() and not d.name.startswith(".")) if pbase.is_dir() else []
        n_shelf = sum(1 for c in concepts if c.rel_path.startswith("bookshelf/") and c.status != "deprecated")
        n_notes = sum(1 for c in concepts if c.rel_path.startswith("notes/") and c.status != "deprecated")
        binfo = {"bundle": b.name, "path": str(b.path), "readonly": b.readonly, "projects": [], "notes": n_notes, "bookshelf": n_shelf}
        lines.append(f"[{b.name}] {b.path} (notes={n_notes}, bookshelf={n_shelf})")
        for pn in proj_names:
            n_dec = sum(1 for c in concepts if c.project == pn and c.type.lower() == "decision" and c.status != "deprecated")
            n_inc = sum(1 for c in concepts if c.project == pn and c.type.lower() == "incident" and c.status != "deprecated")
            binding = next((p for p in cfg.projects if p.name == pn and p.bundle == b.name), None)
            pinfo = {
                "name": pn,
                "index": str(pbase / pn / "index.md"),
                "root": str(binding.root) if (binding and binding.root) else None,
                "decisions": n_dec,
                "incidents": n_inc,
            }
            binfo["projects"].append(pinfo)
            lines.append(
                f"  - {pn}: decisions={n_dec}, incidents={n_inc} ({pinfo['index']})"
                + (f" [dir: {pinfo['root']}]" if pinfo["root"] else "")
            )
        data.append(binfo)
    return _emit(data, args.json, lines or ["(no bundles found; run `labmemo init`)"])


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(cwd=os.getcwd())
    bundle, proj = cfg.resolve_project(args.project, cwd=os.getcwd())
    pdir = bundle.path / "projects" / proj
    idx_file = pdir / "index.md"
    if not idx_file.is_file():
        raise ConfigError(f"Project not found: {proj!r} in {bundle.path}")
    index_text = idx_file.read_text(encoding="utf-8", errors="replace").strip()
    cfile = pdir / "rules" / "constraints.md"
    constraints_body = ""
    if cfile.is_file():
        _, raw_cbody, _ = split_frontmatter(cfile.read_text(encoding="utf-8", errors="replace"))
        constraints_body = raw_cbody.strip()
    recent_logs = parse_log_entries(pdir / "log.md")[:5]
    payload = {
        "bundle": bundle.name,
        "project": proj,
        "index": str(idx_file),
        "index_text": index_text,
        "constraints_path": str(cfile) if cfile.is_file() else None,
        "constraints": constraints_body,
        "recent_logs": recent_logs,
    }
    lines = [index_text]
    if constraints_body:
        lines.extend(["", "---", f"# Constraints ({cfile})", constraints_body])
    if recent_logs:
        lines.extend(["", "---", "# Recent log"])
        for lg in recent_logs:
            lines.append(f"- [{lg['date']}] **{lg['kind']}**: {lg['text']}")
    return _emit(payload, args.json, lines)


def _format_search_hits(hits: list[dict[str, Any]]) -> list[str]:
    if not hits:
        return ["(no matches)"]
    lines: list[str] = []
    for h in hits:
        pg = f" p.{h['page']}" if h.get("page") else ""
        meta = f"[{h['type']}] {h['abs_path']}{pg} | {h['title']} ({h['status']}, {h['trust_tier']})"
        lines.append(meta)
        if snip := (h.get("snippet") or h.get("description") or "").strip():
            lines.append(f"  {snip}")
    return lines


def _cmd_search(args: argparse.Namespace) -> int:
    cfg = load_config(cwd=os.getcwd())
    with MemoIndex(cfg) as idx:
        idx.sync()
        hits = idx.search(
            args.query,
            bundle=args.bundle or "",
            project=args.project or "",
            types=list(args.type or []) or None,
            status="all" if args.include_deprecated else "active",
            include_logs=not args.no_logs,
            limit=args.limit,
        )
    return _emit(hits, args.json, _format_search_hits(hits))


def _cmd_show(args: argparse.Namespace) -> int:
    cfg = load_config(cwd=os.getcwd())
    if m_line := _LINE_REF_RE.match(args.ref.strip()):
        raw_p, lineno = m_line.group(1), int(m_line.group(2))
        cand_paths = [Path(expand(raw_p))]
        for b in cfg.bundles:
            cand_paths.append(b.path / raw_p.lstrip("/"))
        for cp in cand_paths:
            rc = cp.resolve()
            if rc.is_file() and any(is_within(rc, b.path) for b in cfg.bundles):
                file_lines = rc.read_text(encoding="utf-8", errors="replace").splitlines()
                start = max(1, lineno - 5)
                end = min(len(file_lines), lineno + 5)
                excerpt = [f"{'>' if i == lineno else ' '} {i:4d}: {file_lines[i - 1]}" for i in range(start, end + 1)]
                target_line = file_lines[lineno - 1] if 1 <= lineno <= len(file_lines) else ""
                data = {"path": str(rc), "line_no": lineno, "line": target_line, "excerpt": excerpt}
                return _emit(data, args.json, [f"# {rc}:{lineno}", "", *excerpt])

    with MemoIndex(cfg) as idx:
        idx.sync()
        doc = idx.get_concept(args.ref)
        if not doc:
            raise ConfigError(f"Record not found: {args.ref!r}")
        cites = idx.refs_cites(doc["uid"])
        deps = idx.dependents(doc["uid"])
    full_text = Path(doc["abs_path"]).read_text(encoding="utf-8", errors="replace").strip()
    data = {"concept": doc, "cites": cites, "dependents": [d["uid"] for d in deps]}
    lines = [
        f"# {doc['uid']} ({doc['type']}, status={doc['status']}, trust={doc['trust_tier']})",
        f"Path: {doc['abs_path']}",
        "",
        full_text,
    ]
    if cites:
        lines.extend(["", "## References", *[f"- [{c['kind']}] {c['dst_ref']}" for c in cites]])
    if deps:
        lines.extend(["", "## Referenced by", *[f"- {d['uid']}: {d['title']} ({d['abs_path']})" for d in deps]])
    return _emit(data, args.json, lines)


def _cmd_for_path(args: argparse.Namespace) -> int:
    cfg = load_config(cwd=os.getcwd())
    with MemoIndex(cfg) as idx:
        idx.sync()
        hits = idx.rules_for_path(
            args.path,
            bundle=args.bundle or "",
            project=args.project or "",
            error_text=args.error or "",
        )
    lines = [f"- {h['rule']} ({h['abs_path']})" for h in hits] or ["(no matching incident rules)"]
    return _emit(hits, args.json, lines)


def _cmd_shelf(args: argparse.Namespace) -> int:
    cfg = load_config(cwd=os.getcwd())
    sc = args.shelf_cmd
    if sc == "add":
        bundle = cfg.resolve_bundle(args.bundle)
        _ensure_write_allowed(bundle)
        if not (bundle.path / "index.md").is_file():
            init_bundle(bundle.path, language=cfg.language)
        res = add_shelf_item(
            bundle.path,
            topic=args.topic,
            title=args.title or "",
            summary=args.summary or "",
            shelf_type=args.type,
            file_path=args.file,
            doi=args.doi or "",
            slug=args.slug or "",
            tags=list(args.tags or []),
            relevance=args.relevance or "",
            caveats=args.caveats or "",
            citations=args.citations or "",
            external_only=bool(args.external_only),
            verified_by=cfg.user if args.verified else "",
            language=cfg.language,
        )
        lines = [f"Added bookshelf item: {res['concept_path']} (verified={res['verified']}, extracted={res['extracted_chars']} chars)"]
        for w in res["warnings"]:
            lines.append(f"WARN: {w}")
        return _emit(res, args.json, lines)

    if sc == "search":
        bundle_name = args.bundle or ""
        with MemoIndex(cfg) as idx:
            idx.sync()
            hits = idx.search(
                args.query,
                bundle=bundle_name,
                topic=args.topic or "",
                types=list(args.type or []) or None,
                shelf_only=True,
                include_logs=False,
                limit=args.limit,
            )
        return _emit(hits, args.json, _format_search_hits(hits))

    if sc == "verify":
        bundle = cfg.resolve_bundle(args.bundle)
        _ensure_write_allowed(bundle)
        out = verify_concept(bundle.path, args.ref, args.by or cfg.user)
        return _emit({"path": str(out), "verified_by": args.by or cfg.user}, args.json, [f"Verified: {out}"])

    raise ConfigError(f"Unknown shelf command: {sc}")


def _cmd_check(args: argparse.Namespace) -> int:
    cfg = load_config(cwd=os.getcwd())
    bundles = [cfg.resolve_bundle(args.bundle)] if args.bundle else cfg.bundles
    reports: list[dict[str, Any]] = []
    lines: list[str] = []
    has_error = False

    for b in bundles:
        if args.reindex and not b.readonly:
            regenerate_indexes(b.path, language=cfg.language)
        tidy_moves: list[dict[str, Any]] = []
        if args.tidy:
            log_paths = [b.path / "log.md"] + sorted((b.path / "projects").glob("*/log.md")) if (b.path / "projects").is_dir() else [b.path / "log.md"]
            for lp in log_paths:
                if lp.is_file():
                    res = rotate_log(lp, b.path, apply=bool(args.apply and not b.readonly))
                    if res["moved_sections"]:
                        tidy_moves.append({"log": str(lp), **res, "applied": bool(args.apply and not b.readonly)})
        v = validate_bundle(b.path, max_topic_files=args.max_topic_files)
        if v["errors"]:
            has_error = True
        reports.append({"bundle": b.name, "path": str(b.path), "validation": v, "tidy": tidy_moves})
        lines.append(
            f"[{b.name}] concepts={v['concepts']} indexes={v['indexes']} logs={v['logs']} assets={v['assets']} "
            f"errors={len(v['errors'])} warnings={len(v['warnings'])}"
        )
        for e in v["errors"]:
            lines.append(f"  ERROR: {e}")
        for w in v["warnings"]:
            lines.append(f"  WARN: {w}")
        for tm in tidy_moves:
            verb = "Archived" if tm["applied"] else "Would archive (pass --apply)"
            lines.append(f"  TIDY: {verb} {tm['moved_sections']} section(s) from {tm['log']}")

    broken: list[dict[str, Any]] = []
    if bundles:
        idx_cfg = dataclasses.replace(cfg, bundles=bundles)
        with MemoIndex(idx_cfg) as idx:
            idx.sync()
            for b in bundles:
                for bp in idx.broken_premises(b.name):
                    broken.append(bp)
                    lines.append(
                        f"  PREMISE: {bp['dependent_uid']} depends on deprecated {bp['premise_uid']} (-> {bp['superseded_by']})"
                    )
    _emit({"bundles": reports, "broken_premises": broken}, args.json, lines or ["(no bundles to check)"])
    return 1 if has_error else 0


def _cmd_migrate(args: argparse.Namespace) -> int:
    cfg = load_config()
    dest = Path(expand(args.to)).resolve() if args.to else default_bundle_dir()
    rep = migrate_project(
        args.old_root,
        dest,
        project_name=args.project or "",
        bookshelf_dir=args.bookshelf,
        knowledge_dir=args.knowledge,
        copy_assets=bool(args.copy_assets),
        user=cfg.user,
        language=args.language or "ja",
        dry_run=bool(args.dry_run),
    )
    c = rep["counts"]
    lines = [
        f"{'Dry-run' if rep['dry_run'] else 'Migrated'} {rep['project']}: {rep['source']} -> {rep['destination']}",
        f"  decisions={c['active_decisions']} replaced={c['replaced_decisions']} rejected={c['rejected']} "
        f"constraints={c['constraints']} incidents={c['incidents']} log_entries={c['log_entries']} "
        f"bookshelf={c['bookshelf']['items']} notes={c['notes']} skipped={c['skipped']}",
    ]
    if v := rep.get("validation"):
        lines.append(
            f"  OKF check: concepts={v['concepts']} indexes={v['indexes']} logs={v['logs']} assets={v['assets']} "
            f"errors={len(v['errors'])} warnings={len(v['warnings'])}"
        )
    if not rep["dry_run"]:
        if args.register:
            bname = dest.name.lstrip(".") or "bundle"
            if not any(b.path == dest for b in cfg.bundles):
                cfg.bundles.append(BundleConfig(name=bname, path=dest))
            else:
                bname = next(b.name for b in cfg.bundles if b.path == dest)
            src_resolved = Path(rep["source"]).resolve()
            proj_name = rep["project"]
            cfg.projects = [
                p for p in cfg.projects if not (p.name.lower() == proj_name.lower() and p.bundle.lower() == bname.lower())
            ]
            cfg.projects.append(ProjectBinding(name=proj_name, bundle=bname, root=src_resolved))
            save_config(cfg)
            lines.append(f"  Registered bundle {bname!r} and project {proj_name!r} -> {src_resolved}")
        else:
            lines.append(f"  Next: labmemo bundle add {dest} && labmemo project add {rep['project']} --dir {rep['source']}")
    return _emit(rep, args.json, lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="labmemo", description=CLI_DESCRIPTION)
    p.add_argument("--version", action="version", version=f"labmemo {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    # 1. init / project / bundle
    p_init = sub.add_parser("init", help="Initialize an OKF v0.3 memory bundle (default ~/.labmemo/)")
    p_init.add_argument("dir", nargs="?", default="", help="Target bundle directory (default: ~/.labmemo/)")
    p_init.add_argument("--name", default="", help="Bundle alias in config")
    p_init.add_argument("--title", default="", help="Bundle title in root index.md")
    p_init.add_argument("--description", default="", help="Bundle description")
    p_init.add_argument("--language", choices=["en", "ja"], default="", help="Template language")
    p_init.add_argument("--no-register", action="store_true", help="Do not update config.json")
    p_init.add_argument("--json", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    p_sp = sub.add_parser("skill-path", help="Print the installed path to the bundled SKILL.md")
    p_sp.add_argument("--json", action="store_true")
    p_sp.set_defaults(func=_cmd_skill_path)

    p_proj = sub.add_parser("project", help="Register, list, or unregister projects")
    sp_proj = p_proj.add_subparsers(dest="project_cmd", required=True)
    pa = sp_proj.add_parser("add", help="Add a project to the bundle and optionally bind its working directory")
    pa.add_argument("name")
    pa.add_argument("--dir", default="", help="Project working directory")
    pa.add_argument("--alias", action="append", default=[], help="Project alias")
    pa.add_argument("--purpose", default="", help="Short project goal")
    pa.add_argument("--bundle", default="", help="Target bundle name or path")
    pa.add_argument("--json", action="store_true")
    pa.set_defaults(func=_cmd_project)
    pl = sp_proj.add_parser("list", help="List registered projects")
    pl.add_argument("--json", action="store_true")
    pl.set_defaults(func=_cmd_project)
    pr = sp_proj.add_parser("remove", help="Unregister a project binding (keeps files)")
    pr.add_argument("name")
    pr.add_argument("--json", action="store_true")
    pr.set_defaults(func=_cmd_project)

    p_bun = sub.add_parser("bundle", help="Manage additional OKF bundles (e.g. shared team repos)")
    sp_bun = p_bun.add_subparsers(dest="bundle_cmd", required=True)
    ba = sp_bun.add_parser("add", help="Register an existing OKF bundle")
    ba.add_argument("path")
    ba.add_argument("--name", default="")
    ba.add_argument("--readonly", action="store_true")
    ba.add_argument("--json", action="store_true")
    ba.set_defaults(func=_cmd_bundle)
    bl = sp_bun.add_parser("list", help="List configured bundles")
    bl.add_argument("--json", action="store_true")
    bl.set_defaults(func=_cmd_bundle)
    br = sp_bun.add_parser("remove", help="Remove a bundle from config")
    br.add_argument("name")
    br.add_argument("--json", action="store_true")
    br.set_defaults(func=_cmd_bundle)

    # 2. record
    p_rec = sub.add_parser("record", help="Record decisions, rejections, rules, incidents, notes, or log lines")
    sp_rec = p_rec.add_subparsers(dest="record_cmd", required=True)

    rd = sp_rec.add_parser("decide", help="Record a decision in decisions/<topic>/<slug>.md")
    rd.add_argument("project")
    rd.add_argument("decision")
    rd.add_argument("quote", nargs="?", default="", help="Exact user words")
    rd.add_argument("--topic", default="general")
    rd.add_argument("--title", default="")
    rd.add_argument("--slug", default="")
    rd.add_argument("--description", default="")
    rd.add_argument("--depends", action="append", default=[])
    rd.add_argument("--evidence", default="")
    rd.add_argument("--reopen-when", default="")
    rd.add_argument("--supersedes", default="")
    rd.add_argument("--tags", action="append", default=[])
    rd.add_argument("--bundle", default="")
    rd.add_argument("--by", choices=["agent", "user"], default="agent")
    rd.add_argument("--verified", action="store_true")
    rd.add_argument("--json", action="store_true")
    rd.set_defaults(func=_cmd_record)

    rrj = sp_rec.add_parser("reject", help="Record a rejected proposal in decisions/rejected/")
    rrj.add_argument("project")
    rrj.add_argument("proposal")
    rrj.add_argument("reason")
    rrj.add_argument("--title", default="")
    rrj.add_argument("--quote", default="", help="Exact user words")
    rrj.add_argument("--reopen-when", default="")
    rrj.add_argument("--tags", action="append", default=[])
    rrj.add_argument("--bundle", default="")
    rrj.add_argument("--verified", action="store_true")
    rrj.add_argument("--json", action="store_true")
    rrj.set_defaults(func=_cmd_record)

    rru = sp_rec.add_parser("rule", help="Append an invariant constraint to rules/constraints.md (or shared rules/)")
    rru.add_argument("scope", help="Project name or `common`")
    rru.add_argument("text")
    rru.add_argument("--label", default="")
    rru.add_argument("--quote", default="")
    rru.add_argument("--topic", default="core", help="Filename stem for shared rules/")
    rru.add_argument("--bundle", default="")
    rru.add_argument("--verified", action="store_true")
    rru.add_argument("--json", action="store_true")
    rru.set_defaults(func=_cmd_record)

    ri = sp_rec.add_parser("incident", help="Record a structural failure with path/error prevention rules")
    ri.add_argument("scope", help="Project name or `common`")
    ri.add_argument("title")
    ri.add_argument("what")
    ri.add_argument("--cause", default="")
    ri.add_argument("--resolution", default="")
    ri.add_argument("--on", action="append", default=[], help="Target path or glob pattern")
    ri.add_argument("--rule", default="", help="One-line prevention rule for pretool/posttool hook")
    ri.add_argument("--error", default="", help="Error substring for posttool hook")
    ri.add_argument("--tags", action="append", default=[])
    ri.add_argument("--bundle", default="")
    ri.add_argument("--json", action="store_true")
    ri.set_defaults(func=_cmd_record)

    rn = sp_rec.add_parser("note", help="Record know-how or a protocol note in notes/")
    rn.add_argument("scope", help="Project name or `common`")
    rn.add_argument("title")
    rn.add_argument("summary")
    rn.add_argument("--details", default="")
    rn.add_argument("--topic", default="")
    rn.add_argument("--tags", action="append", default=[])
    rn.add_argument("--bundle", default="")
    rn.add_argument("--json", action="store_true")
    rn.set_defaults(func=_cmd_record)

    rl = sp_rec.add_parser("log", help="Append a one-line entry to log.md")
    rl.add_argument("scope", help="Project name or `common`")
    rl.add_argument("kind", help="Entry kind (Done, Decision, Release, Experiment, Incident, Note)")
    rl.add_argument("summary")
    rl.add_argument("--date", default=None)
    rl.add_argument("--bundle", default="")
    rl.add_argument("--json", action="store_true")
    rl.set_defaults(func=_cmd_record)

    rret = sp_rec.add_parser("retract", help="Non-destructively deprecate/retract a concept")
    rret.add_argument("scope", help="Project name or `common`")
    rret.add_argument("ref")
    rret.add_argument("reason")
    rret.add_argument("--bundle", default="")
    rret.add_argument("--json", action="store_true")
    rret.set_defaults(func=_cmd_record)

    pv = sub.add_parser("verify", help="Mark any concept human-reviewed (sets verified.by / verified.at)")
    pv.add_argument("ref")
    pv.add_argument("--by", default="")
    pv.add_argument("--project", "-p", default="")
    pv.add_argument("--bundle", "-b", default="")
    pv.add_argument("--json", action="store_true")
    pv.set_defaults(func=_cmd_verify)

    # 3. recall (map / status / search / show / for-path)
    pm = sub.add_parser("map", help="Show overview of all bundles and projects")
    pm.add_argument("--json", action="store_true")
    pm.set_defaults(func=_cmd_map)

    pst = sub.add_parser("status", help="Show project index.md, constraints, and recent log")
    pst.add_argument("project", nargs="?", default=None)
    pst.add_argument("--json", action="store_true")
    pst.set_defaults(func=_cmd_status)

    ps = sub.add_parser("search", help="Full-text search across bundles, bookshelf pages, and logs")
    ps.add_argument("query")
    ps.add_argument("--project", "-p", default="")
    ps.add_argument("--bundle", "-b", default="")
    ps.add_argument("--type", "-t", action="append", default=[])
    ps.add_argument("--include-deprecated", action="store_true")
    ps.add_argument("--no-logs", action="store_true")
    ps.add_argument("--limit", "-n", type=int, default=20)
    ps.add_argument("--json", action="store_true")
    ps.set_defaults(func=_cmd_search)

    psh = sub.add_parser("show", help="Show full record, trust tier, references, and dependents")
    psh.add_argument("ref")
    psh.add_argument("--json", action="store_true")
    psh.set_defaults(func=_cmd_show)

    pfp = sub.add_parser("for-path", help="List incident prevention rules matching a file path or error")
    pfp.add_argument("path")
    pfp.add_argument("--error", default="")
    pfp.add_argument("--project", "-p", default="")
    pfp.add_argument("--bundle", default="")
    pfp.add_argument("--json", action="store_true")
    pfp.set_defaults(func=_cmd_for_path)

    # 4. shelf
    p_sh = sub.add_parser("shelf", help="Manage the Markdown bookshelf and extracted document text")
    sp_sh = p_sh.add_subparsers(dest="shelf_cmd", required=True)
    sa = sp_sh.add_parser("add", help="Add a paper/slides/docx/xlsx/html/pdf/md to bookshelf/")
    sa.add_argument("file", nargs="?", default=None)
    sa.add_argument("--doi", default="")
    sa.add_argument("--topic", required=True)
    sa.add_argument("--type", default="paper")
    sa.add_argument("--title", default="")
    sa.add_argument("--summary", default="")
    sa.add_argument("--relevance", default="")
    sa.add_argument("--caveats", default="")
    sa.add_argument("--citations", default="")
    sa.add_argument("--slug", default="")
    sa.add_argument("--tags", action="append", default=[])
    sa.add_argument("--external-only", action="store_true")
    sa.add_argument("--verified", action="store_true")
    sa.add_argument("--bundle", default="")
    sa.add_argument("--json", action="store_true")
    sa.set_defaults(func=_cmd_shelf)

    ss = sp_sh.add_parser("search", help="Search bookshelf summaries and extracted page text")
    ss.add_argument("query")
    ss.add_argument("--topic", default="")
    ss.add_argument("--type", "-t", action="append", default=[])
    ss.add_argument("--bundle", default="")
    ss.add_argument("--limit", "-n", type=int, default=15)
    ss.add_argument("--json", action="store_true")
    ss.set_defaults(func=_cmd_shelf)

    sv = sp_sh.add_parser("verify", help="Mark a bookshelf item verified after reading the original")
    sv.add_argument("ref")
    sv.add_argument("--by", default="")
    sv.add_argument("--bundle", default="")
    sv.add_argument("--json", action="store_true")
    sv.set_defaults(func=_cmd_shelf)

    # 5. check / migrate
    pc = sub.add_parser("check", help="Validate OKF v0.3 compliance, links, premises, and optionally tidy logs")
    pc.add_argument("--bundle", default="")
    pc.add_argument("--reindex", action="store_true")
    pc.add_argument("--tidy", action="store_true")
    pc.add_argument("--apply", action="store_true")
    pc.add_argument("--max-topic-files", type=int, default=20)
    pc.add_argument("--json", action="store_true")
    pc.set_defaults(func=_cmd_check)

    pmig = sub.add_parser("migrate", help="Non-destructively migrate legacy labmemo records into an OKF v0.3 bundle")
    pmig.add_argument("old_root")
    pmig.add_argument("--to", default="", help="Destination OKF bundle directory (default: ~/.labmemo/)")
    pmig.add_argument("--project", default="")
    pmig.add_argument("--bookshelf", default=None)
    pmig.add_argument("--knowledge", default=None)
    pmig.add_argument("--copy-assets", action="store_true")
    pmig.add_argument("--language", choices=["en", "ja"], default="ja")
    pmig.add_argument("--register", action="store_true", help="Register the migrated bundle and project in config.json")
    pmig.add_argument("--dry-run", action="store_true")
    pmig.add_argument("--json", action="store_true")
    pmig.set_defaults(func=_cmd_migrate)

    # 6. hook
    ph = sub.add_parser("hook", help="Run the minimal read-only hook (never blocks)")
    ph.add_argument("event", choices=["start", "prompt", "pretool", "posttool", "claude", "codex", "agy"])
    ph.add_argument("--format", choices=["plain", "claude"], default="plain")
    ph.add_argument("--cwd", default="")
    ph.set_defaults(func=lambda a: fast_hook_main([a.event, "--format", a.format, *(["--cwd", a.cwd] if a.cwd else [])]))

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
