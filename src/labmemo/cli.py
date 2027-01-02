"""Command-line interface for labmemo v0.3 (OKF v0.3 core, 6 command groups)."""

from __future__ import annotations

import argparse
import dataclasses
import errno
import json
import os
import re
import site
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
    discover_bundle,
    ensure_safe_bundle_path,
    expand,
    is_within,
    load_config,
    locked_bundle,
    locked_config,
    save_config,
    validate_project_name,
)
from .hook import fast_hook_main
from .index import MemoIndex
from .migrate import migrate_project
from .okf import (
    append_log,
    append_rule,
    detect_bundle_language,
    format_conflict_body,
    format_decision_body,
    format_incident_body,
    format_note_body,
    format_rejected_body,
    format_rule_body_for_display,
    init_bundle,
    init_project,
    iter_concepts,
    normalize_depends,
    parse_log_entries,
    regenerate_indexes,
    resolve_conflict,
    resolve_target_concept,
    retract_concept,
    rotate_log,
    split_frontmatter,
    validate_bundle,
    verify_concept,
    write_concept,
)
from .shelf import add_shelf_item
from .setup import run_setup

CLI_DESCRIPTION = (
    "Lets the AI agents of an individual or team record and recall a shared memory of "
    "decisions, rules, know-how, and documents across research, development, business, administrative, and operational projects."
)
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
    try:
        user_base = site.getuserbase()
        if user_base:
            candidates.append(Path(user_base) / "share" / "labmemo" / "skill" / "labmemo" / "SKILL.md")
    except Exception:
        pass
    for scheme in ("posix_user", "nt_user"):
        try:
            user_data = sysconfig.get_path("data", scheme)
            if user_data:
                candidates.append(Path(user_data) / "share" / "labmemo" / "skill" / "labmemo" / "SKILL.md")
        except Exception:
            pass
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
    try:
        if as_json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            for ln in text_lines:
                print(ln)
        sys.stdout.flush()
    except OSError as exc:
        if isinstance(exc, BrokenPipeError) or (os.name == "nt" and exc.errno in (errno.EINVAL, errno.EPIPE)):
            raise BrokenPipeError from exc
        raise
    return 0


def _ensure_write_allowed(bundle: BundleConfig) -> None:
    if bundle.readonly:
        raise ConfigError(f"Bundle {bundle.name!r} is configured read-only ({bundle.path})")


def _cmd_init(args: argparse.Namespace) -> int:
    target = Path(expand(args.dir)).resolve() if args.dir else default_bundle_dir()
    with locked_config():
        cfg = load_config()
        lang = args.language or cfg.language
        bname = args.name or ("personal" if target == default_bundle_dir() else (target.name.lstrip(".") or "bundle"))
        existing = next((b for b in cfg.bundles if b.path == target), None)
        if existing is not None:
            _ensure_write_allowed(existing)
        if not args.no_register:
            for b in cfg.bundles:
                if b.path != target and b.name.lower() == bname.lower():
                    raise ConfigError(
                        f"Bundle name {bname!r} is already registered for {b.path}; pass --name to choose another name"
                    )
        init_bundle(target, title=args.title or "", description=args.description or "", language=lang)
        if not args.no_register:
            if existing is not None:
                bname = existing.name
                cfg._discovered_paths.discard(target)
            else:
                cfg.register_bundle(BundleConfig(name=bname, path=target))
            if args.language:
                cfg.language = args.language
            save_config(cfg)
        cfg_path = cfg.config_path
    skill_path = _locate_skill_file()
    lines = [f"Initialized OKF v0.3 bundle {bname!r} at {target}"]
    if skill_path:
        lines.append(f"Skill file: {skill_path} (see `labmemo skill-path` to link into your agent skills dir)")
    return _emit(
        {
            "bundle": bname,
            "path": str(target),
            "config": str(cfg_path),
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


def _cmd_setup(args: argparse.Namespace) -> int:
    skill_path = _locate_skill_file()
    rep = run_setup(
        skill_src=skill_path,
        clients=list(args.client or []),
        bundle_dir=args.dir or "",
        language=args.language or "",
        home=args.home or "",
        hook_command=args.hook_command or "",
        no_init=bool(args.no_init),
        no_skill=bool(args.no_skill),
        no_hook=bool(args.no_hook),
        no_prompt=bool(args.no_prompt),
        copy_skill=bool(args.copy_skill),
        dry_run=bool(args.dry_run),
    )
    prefix = "[dry-run] " if rep["dry_run"] else ""
    lines = [f"{prefix}Bundle: {rep['bundle']['path']} ({rep['bundle']['status']})"]
    for cname, crep in rep["clients"].items():
        lines.append(
            f"{prefix}[{cname}] skill={crep['skill']['status']} ({crep['skill']['path']}) | "
            f"hooks={crep['hooks']['status']} ({crep['hooks']['path']}) | "
            f"prompt={crep['prompt']['status']} ({crep['prompt']['path']})"
        )
    return _emit(rep, args.json, lines)


def _cmd_project(args: argparse.Namespace) -> int:
    if args.project_cmd == "add":
        with locked_config():
            cfg = load_config()
            proj_name = validate_project_name(args.name)
            bundle = cfg.resolve_bundle(args.bundle)
            pdir = bundle.path / "projects" / proj_name
            existing = next(
                (p for p in cfg.projects if p.name.lower() == proj_name.lower() and p.bundle.lower() == bundle.name.lower()),
                None,
            )
            root = Path(expand(args.dir)).resolve() if args.dir else (existing.root if existing else None)
            if args.alias:
                merged_aliases = tuple(dict.fromkeys([*(existing.aliases if existing else ()), *args.alias]))
            else:
                merged_aliases = existing.aliases if existing else ()
            created = False
            if not (pdir / "index.md").is_file():
                _ensure_write_allowed(bundle)
                if not (bundle.path / "index.md").is_file():
                    init_bundle(bundle.path, language=cfg.language)
                pdir = init_project(
                    bundle.path,
                    proj_name,
                    purpose=args.purpose or "",
                    repo_link="",
                    language=cfg.language,
                )
                created = True
            cfg.projects = [
                p for p in cfg.projects if not (p.name.lower() == proj_name.lower() and p.bundle.lower() == bundle.name.lower())
            ]
            cfg.projects.append(ProjectBinding(name=proj_name, bundle=bundle.name, root=root, aliases=merged_aliases))
            cfg.register_bundle(bundle)
            save_config(cfg)
        verb = "Registered" if created else "Bound existing"
        return _emit(
            {
                "project": proj_name,
                "bundle": bundle.name,
                "path": str(pdir),
                "root": str(root) if root else None,
                "aliases": list(merged_aliases),
                "created": created,
            },
            args.json,
            [f"{verb} project {proj_name!r} in {pdir}" + (f" (dir: {root})" if root else "")],
        )
    if args.project_cmd == "list":
        cfg = load_config()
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
        with locked_config():
            cfg = load_config()
            b_filter = cfg.resolve_bundle(args.bundle).name.lower() if args.bundle else ""
            matches = [
                p
                for p in cfg.projects
                if p.name.lower() == args.name.lower() and (not b_filter or p.bundle.lower() == b_filter)
            ]
            if not matches:
                raise ConfigError(f"Project not registered: {args.name!r}")
            if len(matches) > 1 and not b_filter:
                bnames = ", ".join(sorted(m.bundle for m in matches))
                raise ConfigError(f"Project {args.name!r} is registered in multiple bundles ({bnames}); pass --bundle")
            cfg.projects = [p for p in cfg.projects if p not in matches]
            save_config(cfg)
        return _emit(
            {"removed": args.name, "bundle": matches[0].bundle},
            args.json,
            [f"Unregistered project {args.name!r} from bundle {matches[0].bundle!r} (Markdown records were not deleted)"],
        )
    raise ConfigError(f"Unknown project command: {args.project_cmd}")


def _cmd_bundle(args: argparse.Namespace) -> int:
    if args.bundle_cmd == "add":
        with locked_config():
            cfg = load_config()
            bpath = Path(expand(args.path)).resolve()
            if not (bpath / "index.md").is_file():
                raise ConfigError(f"Not an OKF bundle (missing index.md): {bpath}")
            bname = args.name or bpath.name.lstrip(".") or "bundle"
            for b in cfg.bundles:
                if b.path != bpath and b.name.lower() == bname.lower():
                    raise ConfigError(
                        f"Bundle name {bname!r} is already registered for {b.path}; pass --name or remove it first"
                    )
            updated = False
            old_name = ""
            new_bundles: list[BundleConfig] = []
            for b in cfg.bundles:
                if b.path == bpath:
                    old_name = b.name
                    new_bundles.append(BundleConfig(name=bname, path=bpath, readonly=bool(args.readonly)))
                    updated = True
                else:
                    new_bundles.append(b)
            if not updated:
                new_bundles.append(BundleConfig(name=bname, path=bpath, readonly=bool(args.readonly)))
            cfg.bundles = new_bundles
            cfg._discovered_paths.discard(bpath)
            if updated and old_name and old_name != bname:
                cfg.projects = [
                    dataclasses.replace(p, bundle=bname) if p.bundle == old_name else p for p in cfg.projects
                ]
            save_config(cfg)
        return _emit(
            {"name": bname, "path": str(bpath), "readonly": bool(args.readonly)},
            args.json,
            [f"Added bundle {bname!r} -> {bpath}" + (" (readonly)" if args.readonly else "")],
        )
    if args.bundle_cmd == "list":
        cfg = load_config()
        rows = [{"name": b.name, "path": str(b.path), "readonly": b.readonly} for b in cfg.bundles]
        lines = [f"- {r['name']}: {r['path']}" + (" [readonly]" if r["readonly"] else "") for r in rows] or ["(no bundles)"]
        return _emit(rows, args.json, lines)
    if args.bundle_cmd == "remove":
        with locked_config():
            cfg = load_config()
            before = len(cfg.bundles)
            cfg.bundles = [b for b in cfg.bundles if b.name.lower() != args.name.lower()]
            if len(cfg.bundles) == before:
                raise ConfigError(f"Bundle not registered: {args.name!r}")
            save_config(cfg)
        return _emit({"removed": args.name}, args.json, [f"Removed bundle {args.name!r} from config"])
    raise ConfigError(f"Unknown bundle command: {args.bundle_cmd}")


def _resolve_scope(cfg, scope: str, bundle_opt: str | None, *, cwd: str | None = None) -> tuple[BundleConfig, str]:
    if scope.strip().lower() in ("common", "shared", "root", "-"):
        return cfg.resolve_bundle(bundle_opt, cwd=cwd), ""
    return _resolve_project_with_bundle(cfg, scope, bundle_opt, cwd=cwd)


def _resolve_project_with_bundle(
    cfg, project: str, bundle_opt: str | None, *, cwd: str | None = None
) -> tuple[BundleConfig, str]:
    if bundle_opt:
        bundle = cfg.resolve_bundle(bundle_opt, cwd=cwd)
        clean = project.strip()
        for p in cfg.projects:
            if p.bundle.lower() == bundle.name.lower() and p.matches(clean):
                return bundle, p.name
        return bundle, validate_project_name(clean)
    return cfg.resolve_project(project, cwd=cwd)


def _resolve_filter_scope(
    cfg, bundle_opt: str, project_opt: str
) -> tuple[Any, str, str]:
    """Resolve optional --bundle (name or path) and --project (name, alias, or bundle/project) filters."""
    eff_cfg = cfg
    bundle_name = ""
    project_name = ""

    if bundle_opt.strip():
        b_obj = cfg.resolve_bundle(bundle_opt)
        bundle_name = b_obj.name
        if not any(b.path == b_obj.path for b in cfg.bundles):
            eff_cfg = dataclasses.replace(cfg, bundles=[*cfg.bundles, b_obj])

    if project_opt.strip():
        raw_p = project_opt.strip()
        if "/" in raw_p:
            b_ref, p_part = raw_p.split("/", 1)
            b_obj = eff_cfg.resolve_bundle(b_ref)
            if bundle_name and bundle_name.lower() != b_obj.name.lower():
                raise ConfigError(f"Conflicting --bundle {bundle_opt!r} and --project {project_opt!r}")
            bundle_name = b_obj.name
            if not any(b.path == b_obj.path for b in eff_cfg.bundles):
                eff_cfg = dataclasses.replace(eff_cfg, bundles=[*eff_cfg.bundles, b_obj])
            project_name = validate_project_name(p_part)
        else:
            matched_binding = next(
                (
                    p
                    for p in eff_cfg.projects
                    if p.matches(raw_p) and (not bundle_name or p.bundle.lower() == bundle_name.lower())
                ),
                None,
            )
            if matched_binding is not None:
                project_name = matched_binding.name
                if not bundle_name:
                    bundle_name = matched_binding.bundle
            else:
                clean = validate_project_name(raw_p)
                found_dir = any(
                    (b.path / "projects" / clean).is_dir()
                    for b in eff_cfg.bundles
                    if not bundle_name or b.name.lower() == bundle_name.lower()
                )
                if not found_dir:
                    raise ConfigError(f"Unknown project: {project_opt!r}")
                project_name = clean
    return eff_cfg, bundle_name, project_name


def _resolve_bundle_for_ref(
    cfg, ref: str, *, bundle_opt: str = "", project_opt: str = "", cwd: str | None = None
) -> tuple[BundleConfig, str, str]:
    """Resolve (bundle, project, cleaned_ref) supporting absolute paths and `<bundle>:<id>` refs."""
    raw = ref.strip()
    if project_opt:
        bundle, proj = _resolve_project_with_bundle(cfg, project_opt, bundle_opt or None, cwd=cwd)
        if raw.lower().startswith(bundle.name.lower() + ":"):
            raw = raw[len(bundle.name) + 1 :]
        return bundle, proj, raw
    if bundle_opt:
        bundle = cfg.resolve_bundle(bundle_opt, cwd=cwd)
        if raw.lower().startswith(bundle.name.lower() + ":"):
            raw = raw[len(bundle.name) + 1 :]
        return bundle, "", raw
    p_raw = Path(raw)
    if p_raw.is_absolute() and p_raw.is_file():
        rc = p_raw.resolve()
        for b in cfg.bundles:
            if is_within(rc, b.path):
                return b, "", str(rc)
        if auto := discover_bundle(rc.parent):
            return auto, "", str(rc)
    if ":" in raw and not re.match(r"^(?:https?|file|mailto):", raw, re.I):
        b_ref, rest = raw.split(":", 1)
        bundle = cfg.resolve_bundle(b_ref, cwd=cwd)
        return bundle, "", rest.strip()
    return cfg.resolve_bundle(None, cwd=cwd), "", raw


def _cmd_record(args: argparse.Namespace) -> int:
    here = os.getcwd()
    cfg = load_config(cwd=here)
    rc = args.record_cmd
    if rc == "decide":
        bundle, proj = _resolve_project_with_bundle(cfg, args.project, args.bundle or None, cwd=here)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        pos_quote = args.quote or ""
        opt_quote = getattr(args, "quote_opt", "") or ""
        if pos_quote and opt_quote and pos_quote != opt_quote:
            raise ConfigError("Specify quote either positionally or via --quote, not both.")
        quote = opt_quote or pos_quote
        if args.verified and not (quote.strip() or (args.evidence or "").strip()):
            raise ConfigError(
                "`record decide --verified` requires --quote (user instruction or question answer) or --evidence so the basis can be verified later."
            )
        title = args.title or args.decision.split("\n", 1)[0][:60]
        description = args.description or _default_description(args.decision)
        depends = normalize_depends(bundle.path, list(args.depends or []), project=proj)
        old_uid = ""
        if args.supersedes:
            old_path = resolve_target_concept(bundle.path, args.supersedes, project=proj)
            old_uid = f"{bundle.name}:{old_path.resolve().relative_to(bundle.path.resolve()).as_posix()[:-3]}"
        actor = "agent/labmemo"
        verified_by = actor if args.verified else ""
        eff_lang = detect_bundle_language(bundle.path, fallback=cfg.language)
        body = format_decision_body(
            args.decision, evidence=args.evidence or "", depends=depends, quote=quote, language=eff_lang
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
            language=eff_lang,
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
        bundle, proj = _resolve_project_with_bundle(cfg, args.project, args.bundle or None, cwd=here)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        quote = args.quote or ""
        if not (args.reason or "").strip():
            raise ConfigError("Rejection reason must not be empty.")
        title = args.title or args.proposal[:60]
        eff_lang = detect_bundle_language(bundle.path, fallback=cfg.language)
        body = format_rejected_body(
            args.proposal, args.reason, reopen_when=args.reopen_when or "", quote=quote, language=eff_lang
        )
        out = write_concept(
            bundle.path,
            concept_type="Rejected",
            title=title,
            description=_default_description(args.reason, 120),
            body=body,
            project=proj,
            slug=getattr(args, "slug", "") or "",
            tags=list(dict.fromkeys(["rejected", *(args.tags or [])])),
            quote=quote,
            reopen_when=args.reopen_when or "",
            verified_by="agent/labmemo" if args.verified else "",
            language=eff_lang,
        )
        return _emit({"path": str(out)}, args.json, [f"Recorded rejection: {out}"])

    if rc == "rule":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle, cwd=here)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        if args.verified and not (args.quote or "").strip():
            raise ConfigError(
                "`record rule --verified` requires --quote (user instruction or question answer) so the basis can be verified later."
            )
        out = append_rule(
            bundle.path,
            args.text,
            project=proj,
            label=args.label or "",
            quote=args.quote or "",
            topic=args.topic or "core",
            verified_by="agent/labmemo" if args.verified else "",
            language=cfg.language,
        )
        return _emit({"path": str(out)}, args.json, [f"Recorded constraint in: {out}"])

    if rc == "incident":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle, cwd=here)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        eff_lang = detect_bundle_language(bundle.path, fallback=cfg.language)
        body = format_incident_body(args.what, args.cause or "", args.resolution or args.rule or "", language=eff_lang)
        out = write_concept(
            bundle.path,
            concept_type="Incident",
            title=args.title,
            description=(args.rule or args.title)[:120],
            body=body,
            project=proj,
            slug=getattr(args, "slug", "") or "",
            tags=list(dict.fromkeys(["incident", *(args.tags or [])])),
            on_paths=list(args.on or []),
            rule=args.rule or "",
            error_substr=args.error or "",
            language=eff_lang,
        )
        lines = [f"Recorded incident: {out}"]
        if not args.on and not args.error:
            lines.append("Hint: pass --on <glob> or --error <substring> so pretool/posttool hooks and for-path can surface this rule.")
        return _emit({"path": str(out)}, args.json, lines)

    if rc == "note":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle, cwd=here)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        note_quote = getattr(args, "quote", "") or ""
        if getattr(args, "verified", False) and not ((args.details or "").strip() or note_quote.strip()):
            raise ConfigError(
                "`record note --verified` requires --details (basis, measurements, or output paths) or --quote so the basis can be verified later."
            )
        eff_lang = detect_bundle_language(bundle.path, fallback=cfg.language)
        body = format_note_body(args.summary, args.details or "", language=eff_lang)
        out = write_concept(
            bundle.path,
            concept_type="Note",
            title=args.title,
            description=args.summary[:120],
            body=body,
            project=proj,
            topic=args.topic or "",
            slug=getattr(args, "slug", "") or "",
            tags=list(args.tags or []),
            quote=note_quote,
            verified_by="agent/labmemo" if getattr(args, "verified", False) else "",
            language=eff_lang,
        )
        return _emit({"path": str(out)}, args.json, [f"Recorded note: {out}"])

    if rc == "log":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle, cwd=here)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        log_path = (bundle.path / "projects" / proj / "log.md") if proj else (bundle.path / "log.md")
        append_log(log_path, bundle.path, args.kind, args.summary, date_str=args.date)
        return _emit({"path": str(log_path)}, args.json, [f"Appended {args.kind} to: {log_path}"])

    if rc == "conflict":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle, cwd=here)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        eff_lang = detect_bundle_language(bundle.path, fallback=cfg.language)
        body = format_conflict_body(
            args.summary,
            args.ours,
            args.theirs,
            target=args.target or "",
            language=eff_lang,
        )
        out = write_concept(
            bundle.path,
            concept_type="Conflict",
            title=args.title,
            description=args.summary[:120],
            body=body,
            project=proj,
            slug=getattr(args, "slug", "") or "",
            tags=list(dict.fromkeys(["conflict", *(args.tags or [])])),
            status="draft",
            language=eff_lang,
        )
        return _emit({"path": str(out)}, args.json, [f"Recorded open conflict: {out}"])

    if rc == "resolve":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle, cwd=here)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        out = resolve_conflict(
            bundle.path,
            args.ref,
            args.resolution,
            merged_into=args.merged_into or "",
            project=proj,
            language=cfg.language,
        )
        return _emit({"path": str(out)}, args.json, [f"Resolved conflict (deprecated): {out}"])

    if rc == "retract":
        bundle, proj = _resolve_scope(cfg, args.scope, args.bundle, cwd=here)
        _ensure_write_allowed(bundle)
        _ensure_project_exists(bundle, proj)
        out = retract_concept(bundle.path, args.ref, args.reason, project=proj, language=cfg.language)
        return _emit({"path": str(out)}, args.json, [f"Retracted (deprecated): {out}"])

    raise ConfigError(f"Unknown record command: {rc}")


def _cmd_verify(args: argparse.Namespace) -> int:
    here = os.getcwd()
    cfg = load_config(cwd=here)
    bundle, proj, clean_ref = _resolve_bundle_for_ref(
        cfg, args.ref, bundle_opt=args.bundle or "", project_opt=args.project or "", cwd=here
    )
    _ensure_write_allowed(bundle)
    v_by = "agent/labmemo"
    out = verify_concept(
        bundle.path,
        clean_ref,
        v_by,
        project=proj,
        quote=getattr(args, "quote", "") or "",
        evidence=getattr(args, "evidence", "") or "",
    )
    return _emit({"path": str(out), "verified_by": v_by}, args.json, [f"Verified: {out}"])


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
        n_shared_conf = sum(1 for c in concepts if c.rel_path.startswith("conflicts/") and c.type.lower() == "conflict" and c.status != "deprecated")
        binfo = {
            "bundle": b.name,
            "path": str(b.path),
            "readonly": b.readonly,
            "projects": [],
            "notes": n_notes,
            "bookshelf": n_shelf,
            "open_conflicts": n_shared_conf,
        }
        conf_suffix = f", conflicts={n_shared_conf}" if n_shared_conf else ""
        lines.append(f"[{b.name}] {b.path} (notes={n_notes}, bookshelf={n_shelf}{conf_suffix})")
        for pn in proj_names:
            n_dec = sum(1 for c in concepts if c.project == pn and c.type.lower() == "decision" and c.status != "deprecated")
            n_inc = sum(1 for c in concepts if c.project == pn and c.type.lower() == "incident" and c.status != "deprecated")
            n_conf = sum(1 for c in concepts if c.project == pn and c.type.lower() == "conflict" and c.status != "deprecated")
            binding = next((p for p in cfg.projects if p.name == pn and p.bundle == b.name), None)
            pinfo = {
                "name": pn,
                "index": str(pbase / pn / "index.md"),
                "root": str(binding.root) if (binding and binding.root) else None,
                "decisions": n_dec,
                "incidents": n_inc,
                "open_conflicts": n_conf,
            }
            binfo["projects"].append(pinfo)
            pconf_s = f", conflicts={n_conf}" if n_conf else ""
            lines.append(
                f"  - {pn}: decisions={n_dec}, incidents={n_inc}{pconf_s} ({pinfo['index']})"
                + (f" [dir: {pinfo['root']}]" if pinfo["root"] else "")
            )
        data.append(binfo)
    return _emit(data, args.json, lines or ["(no bundles found; run `labmemo init`)"])


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(cwd=os.getcwd())
    bundle, proj = cfg.resolve_project(args.project, cwd=os.getcwd())
    pdir = ensure_safe_bundle_path(bundle.path / "projects" / proj, bundle.path, label="project dir")
    idx_file = ensure_safe_bundle_path(pdir / "index.md", bundle.path, label="project index")
    if not idx_file.is_file():
        raise ConfigError(f"Project not found: {proj!r} in {bundle.path}")
    index_text = idx_file.read_text(encoding="utf-8", errors="replace").strip()
    cfile = pdir / "rules" / "constraints.md"
    constraints_body = ""
    if cfile.is_file():
        ensure_safe_bundle_path(cfile, bundle.path, label="constraints")
        c_fm, raw_cbody, c_err = split_frontmatter(cfile.read_text(encoding="utf-8", errors="replace"))
        constraints_body = (raw_cbody if c_err else format_rule_body_for_display(c_fm, raw_cbody)).strip()
    log_file = pdir / "log.md"
    if log_file.is_file():
        ensure_safe_bundle_path(log_file, bundle.path, label="project log")
    recent_logs = parse_log_entries(log_file)[:5]
    open_conflicts = [
        {"title": c.title, "path": str(c.path), "rel_path": c.rel_path}
        for c in iter_concepts(bundle.name, bundle.path)
        if c.project == proj and c.type.lower() == "conflict" and c.status != "deprecated"
    ]
    payload = {
        "bundle": bundle.name,
        "project": proj,
        "index": str(idx_file),
        "index_text": index_text,
        "constraints_path": str(cfile) if cfile.is_file() else None,
        "constraints": constraints_body,
        "open_conflicts": open_conflicts,
        "recent_logs": recent_logs,
    }
    lines = [index_text]
    if open_conflicts:
        lines.extend(["", "---", "# Open conflicts (needs user agreement)"])
        for cf in open_conflicts:
            lines.append(f"- {cf['title']} ({cf['path']})")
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
    eff_cfg, b_name, p_name = _resolve_filter_scope(cfg, args.bundle or "", args.project or "")
    with MemoIndex(eff_cfg) as idx:
        idx.sync()
        hits = idx.search(
            args.query,
            bundle=b_name,
            project=p_name,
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
    eff_cfg, b_name, p_name = _resolve_filter_scope(cfg, args.bundle or "", args.project or "")
    with MemoIndex(eff_cfg) as idx:
        idx.sync_incidents(projects={p_name} if p_name else None)
        hits = idx.rules_for_path(
            args.path,
            bundle=b_name,
            project=p_name,
            error_text=args.error or "",
        )
    lines = [f"- {h['rule']} ({h['abs_path']})" for h in hits] or ["(no matching incident rules)"]
    return _emit(hits, args.json, lines)


def _cmd_shelf(args: argparse.Namespace) -> int:
    here = os.getcwd()
    cfg = load_config(cwd=here)
    sc = args.shelf_cmd
    if sc == "add":
        bundle = cfg.resolve_bundle(args.bundle, cwd=here)
        _ensure_write_allowed(bundle)
        if args.verified and not (args.file or (args.doi or "").strip()):
            raise ConfigError(
                "`shelf add --verified` requires a source file path or --doi so the basis can be verified later."
            )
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
            no_pages=bool(getattr(args, "no_pages", False)),
            verified_by="agent/labmemo" if args.verified else "",
            language=cfg.language,
        )
        lines = [f"Added bookshelf item: {res['concept_path']} (verified={res['verified']}, extracted={res['extracted_chars']} chars)"]
        for w in res["warnings"]:
            lines.append(f"WARN: {w}")
        return _emit(res, args.json, lines)

    if sc == "search":
        eff_cfg, b_name, _ = _resolve_filter_scope(cfg, args.bundle or "", "")
        with MemoIndex(eff_cfg) as idx:
            idx.sync()
            hits = idx.search(
                args.query,
                bundle=b_name,
                topic=args.topic or "",
                types=list(args.type or []) or None,
                shelf_only=True,
                include_logs=False,
                limit=args.limit,
            )
        return _emit(hits, args.json, _format_search_hits(hits))

    if sc == "verify":
        bundle, _, clean_ref = _resolve_bundle_for_ref(cfg, args.ref, bundle_opt=args.bundle or "", cwd=here)
        _ensure_write_allowed(bundle)
        target = resolve_target_concept(bundle.path, clean_ref)
        if not is_within(target, bundle.path / "bookshelf"):
            raise ConfigError(
                f"Not a bookshelf record: {target} (use `labmemo verify` for non-bookshelf concepts)"
            )
        v_by = "agent/labmemo"
        out = verify_concept(bundle.path, str(target), v_by, doi=getattr(args, "doi", "") or "")
        return _emit({"path": str(out), "verified_by": v_by}, args.json, [f"Verified: {out}"])

    raise ConfigError(f"Unknown shelf command: {sc}")


def _cmd_check(args: argparse.Namespace) -> int:
    cfg = load_config(cwd=os.getcwd())
    target_proj = ""
    if getattr(args, "project", ""):
        proj_ref = args.project.strip()
        if args.bundle and "/" not in proj_ref:
            b_sel = cfg.resolve_bundle(args.bundle)
            target_proj = validate_project_name(proj_ref)
            bundles = [b_sel]
        else:
            b_sel, target_proj = cfg.resolve_project(proj_ref, os.getcwd())
            bundles = [b_sel]
        _ensure_project_exists(bundles[0], target_proj)
    else:
        bundles = [cfg.resolve_bundle(args.bundle)] if args.bundle else cfg.bundles
    reports: list[dict[str, Any]] = []
    lines: list[str] = []
    has_error = False
    quiet_warnings = bool(getattr(args, "quiet_warnings", False))

    for b in bundles:
        tidy_moves: list[dict[str, Any]] = []
        will_write = not b.readonly and (args.reindex or (args.tidy and args.apply))
        if target_proj:
            log_paths = [b.path / "projects" / target_proj / "log.md"]
        else:
            log_paths = (
                [b.path / "log.md"] + sorted((b.path / "projects").glob("*/log.md"))
                if (b.path / "projects").is_dir()
                else [b.path / "log.md"]
            )
        if will_write:
            with locked_bundle(b.path):
                if args.reindex:
                    scope = [b.path / "projects" / target_proj] if target_proj else None
                    regenerate_indexes(
                        b.path,
                        language=detect_bundle_language(b.path, fallback=cfg.language),
                        scope_dirs=scope,
                    )
                if args.tidy:
                    apply_tidy = bool(args.apply)
                    for lp in log_paths:
                        if lp.is_file():
                            res = rotate_log(lp, b.path, apply=apply_tidy)
                            if res["moved_sections"]:
                                tidy_moves.append({"log": str(lp), **res, "applied": apply_tidy})
        elif args.tidy:
            for lp in log_paths:
                if lp.is_file():
                    res = rotate_log(lp, b.path, apply=False)
                    if res["moved_sections"]:
                        tidy_moves.append({"log": str(lp), **res, "applied": False})
        v = validate_bundle(b.path, max_topic_files=args.max_topic_files, project=target_proj)
        if v["errors"]:
            has_error = True
        scope_label = f"{b.name}/{target_proj}" if target_proj else b.name
        reports.append({"bundle": b.name, "project": target_proj or None, "path": str(b.path), "validation": v, "tidy": tidy_moves})
        lines.append(
            f"[{scope_label}] concepts={v['concepts']} indexes={v['indexes']} logs={v['logs']} assets={v['assets']} "
            f"errors={len(v['errors'])} warnings={len(v['warnings'])}"
        )
        for e in v["errors"]:
            lines.append(f"  ERROR: {e}")
        if not quiet_warnings:
            for w in v["warnings"]:
                lines.append(f"  WARN: {w}")
        for cf in v.get("open_conflicts") or []:
            lines.append(f"  CONFLICT: {cf['rel_path']} | {cf['title']} (needs user agreement)")
        for tm in tidy_moves:
            verb = "Archived" if tm["applied"] else "Would archive (pass --apply)"
            lines.append(f"  TIDY: {verb} {tm['moved_sections']} section(s) from {tm['log']}")

    broken: list[dict[str, Any]] = []
    if bundles:
        idx_cfg = dataclasses.replace(cfg, bundles=bundles)
        with MemoIndex(idx_cfg) as idx:
            idx.sync(force=bool(args.reindex) and not bool(target_proj))
            for b in bundles:
                for bp in idx.broken_premises(b.name, project=target_proj):
                    broken.append(bp)
                    lines.append(
                        f"  PREMISE: {bp['dependent_uid']} depends on deprecated {bp['premise_uid']} (-> {bp['superseded_by']})"
                    )
    _emit({"bundles": reports, "broken_premises": broken}, args.json, lines or ["(no bundles to check)"])
    return 1 if has_error else 0


def _cmd_migrate(args: argparse.Namespace) -> int:
    cfg = load_config()
    dest = Path(expand(args.to)).resolve() if args.to else default_bundle_dir()
    existing_bundle = next((b for b in cfg.bundles if b.path == dest), None)
    if existing_bundle is not None and not args.dry_run:
        _ensure_write_allowed(existing_bundle)
    rep = migrate_project(
        args.old_root,
        dest,
        project_name=args.project or "",
        bookshelf_dir=args.bookshelf,
        pages_dir=args.pages_dir,
        knowledge_dir=args.knowledge,
        copy_assets=bool(args.copy_assets),
        user=cfg.user,
        language=args.language or "ja",
        dry_run=bool(args.dry_run),
        force=bool(args.force),
        reindex=not bool(args.no_reindex),
    )
    c = rep["counts"]
    lines = [
        f"{'Dry-run' if rep['dry_run'] else 'Migrated'} {rep['project']}: {rep['source']} -> {rep['destination']}",
        f"  decisions={c['active_decisions']} replaced={c['replaced_decisions']} rejected={c['rejected']} "
        f"constraints={c['constraints']} incidents={c['incidents']} log_entries={c['log_entries']} "
        f"bookshelf={c['bookshelf']['items']} notes={c['notes']} skipped={c['skipped']}",
    ]
    has_val_error = False
    if v := rep.get("validation"):
        lines.append(
            f"  OKF check: concepts={v['concepts']} indexes={v['indexes']} logs={v['logs']} assets={v['assets']} "
            f"errors={len(v['errors'])} warnings={len(v['warnings'])}"
        )
        for e in v["errors"]:
            lines.append(f"  ERROR: {e}")
        has_val_error = bool(v["errors"])
    if not rep["dry_run"]:
        if args.register:
            if existing_bundle is not None:
                bname = existing_bundle.name
                cfg._discovered_paths.discard(dest)
            else:
                bname = "personal" if dest == default_bundle_dir() else (dest.name.lstrip(".") or "bundle")
                if any(b.name.lower() == bname.lower() and b.path != dest for b in cfg.bundles):
                    raise ConfigError(
                        f"Bundle name {bname!r} is already registered for another path; register it explicitly with `labmemo bundle add --name`"
                    )
                cfg.register_bundle(BundleConfig(name=bname, path=dest))
            src_resolved = Path(rep["source"]).resolve()
            proj_name = rep["project"]
            cfg.projects = [
                p for p in cfg.projects if not (p.name.lower() == proj_name.lower() and p.bundle.lower() == bname.lower())
            ]
            cfg.projects.append(ProjectBinding(name=proj_name, bundle=bname, root=src_resolved))
            save_config(cfg)
            lines.append(f"  Registered bundle {bname!r} and project {proj_name!r} -> {src_resolved}")
        else:
            if existing_bundle is not None:
                lines.append(
                    f"  Next: labmemo project add {rep['project']} --dir {rep['source']} --bundle {existing_bundle.name}"
                )
            else:
                lines.append(
                    f"  Next: labmemo bundle add {dest} && labmemo project add {rep['project']} --dir {rep['source']} --bundle {dest}"
                )
    _emit(rep, args.json, lines)
    return 1 if has_val_error else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="labmemo",
        description=CLI_DESCRIPTION,
        epilog=(
            "Design notes: Plain OKF v0.3 Markdown is the sole source of truth and SQLite FTS5 is a "
            "disposable local lexical cache (no external DB or network calls). Because labmemo is "
            "operated by AI agents rather than manual user CLI sign-offs, --verified marks "
            "agent-confirmed records backed by an explicit auditable basis (--quote, --evidence, "
            "--details, or source file/--doi; prefer primary sources) as distinct from unverified "
            "bulk imports or provisional drafts."
        ),
    )
    p.add_argument("--version", action="version", version=f"labmemo {__version__}")
    sub = p.add_subparsers(
        dest="cmd",
        required=True,
        metavar="{setup,init,skill-path,project,bundle,record,verify,map,status,search,show,for-path,shelf,check,hook}",
    )

    # 1. setup / init / project / bundle
    p_set = sub.add_parser(
        "setup",
        help="Configure bundle, SKILL.md, lightweight hooks, and CLAUDE.md/AGENTS.md instructions in one step",
    )
    p_set.add_argument(
        "--client",
        action="append",
        default=[],
        help="Target client(s): claude, codex, agy, or all (default: auto-detect installed clients, or all)",
    )
    p_set.add_argument("--dir", default="", help="Target bundle directory (default: ~/.labmemo/)")
    p_set.add_argument("--language", choices=["en", "ja"], default="", help="Bundle and prompt block language")
    p_set.add_argument("--home", default="", help="Override user home directory for client config locations")
    p_set.add_argument("--hook-command", default="", help="Override labmemo executable used in hook entries")
    p_set.add_argument("--no-init", action="store_true", help="Skip bundle initialization")
    p_set.add_argument("--no-skill", action="store_true", help="Skip SKILL.md installation")
    p_set.add_argument("--no-hook", action="store_true", help="Skip client hook configuration")
    p_set.add_argument("--no-prompt", action="store_true", help="Skip CLAUDE.md / AGENTS.md rule block insertion")
    p_set.add_argument("--copy-skill", action="store_true", help="Copy SKILL.md instead of creating a symlink")
    p_set.add_argument("--dry-run", action="store_true", help="Preview actions without writing files")
    p_set.add_argument("--json", action="store_true")
    p_set.set_defaults(func=_cmd_setup)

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
    pr.add_argument("--bundle", "-b", default="", help="Target bundle name or path")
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
    p_rec = sub.add_parser("record", help="Record decisions, rejections, rules, incidents, notes, conflicts, or log lines")
    sp_rec = p_rec.add_subparsers(dest="record_cmd", required=True)

    rd = sp_rec.add_parser("decide", help="Record a decision in decisions/<topic>/<slug>.md")
    rd.add_argument("project")
    rd.add_argument("decision")
    rd.add_argument("quote", nargs="?", default="", help="Exact user instruction or answer (satisfies --verified)")
    rd.add_argument("--quote", dest="quote_opt", default="", help="Exact user instruction or answer (alternative to positional quote; satisfies --verified)")
    rd.add_argument("--topic", default="general")
    rd.add_argument("--title", default="")
    rd.add_argument("--slug", default="", help="ASCII filename slug (recommended for non-ASCII titles)")
    rd.add_argument("--description", default="")
    rd.add_argument("--depends", action="append", default=[])
    rd.add_argument(
        "--evidence",
        default="",
        help="Auditable basis such as measurements, document/paper/DOI, raw output path, or prior decision (prefer primary sources; satisfies --verified)",
    )
    rd.add_argument("--reopen-when", default="")
    rd.add_argument("--supersedes", default="")
    rd.add_argument("--tags", action="append", default=[])
    rd.add_argument("--bundle", default="")
    rd.add_argument(
        "--verified",
        action="store_true",
        help="Mark agent-confirmed with auditable basis (requires --quote or --evidence; AI-agent memory state, not manual human CLI sign-off)",
    )
    rd.add_argument("--json", action="store_true")
    rd.set_defaults(func=_cmd_record)

    rrj = sp_rec.add_parser("reject", help="Record a rejected proposal in decisions/rejected/")
    rrj.add_argument("project")
    rrj.add_argument("proposal")
    rrj.add_argument("reason")
    rrj.add_argument("--title", default="")
    rrj.add_argument("--slug", default="", help="ASCII filename slug (recommended for non-ASCII titles)")
    rrj.add_argument("--quote", default="", help="Exact user words")
    rrj.add_argument("--reopen-when", default="")
    rrj.add_argument("--tags", action="append", default=[])
    rrj.add_argument("--bundle", default="")
    rrj.add_argument("--verified", action="store_true", help="Mark agent-confirmed rejection (reason is recorded in the file)")
    rrj.add_argument("--json", action="store_true")
    rrj.set_defaults(func=_cmd_record)

    rru = sp_rec.add_parser("rule", help="Append an invariant constraint to rules/constraints.md (or shared rules/)")
    rru.add_argument("scope", help="Project name or `common`")
    rru.add_argument("text")
    rru.add_argument("--label", default="")
    rru.add_argument("--quote", default="", help="Exact user words stating the constraint (required for --verified)")
    rru.add_argument("--topic", default="core", help="Filename stem for shared rules/")
    rru.add_argument("--bundle", default="")
    rru.add_argument(
        "--verified",
        action="store_true",
        help="Mark this constraint bullet verified (requires --quote; verification state is tracked per bullet)",
    )
    rru.add_argument("--json", action="store_true")
    rru.set_defaults(func=_cmd_record)

    ri = sp_rec.add_parser("incident", help="Record a structural failure with path/error prevention rules")
    ri.add_argument("scope", help="Project name or `common`")
    ri.add_argument("title")
    ri.add_argument("what")
    ri.add_argument("--slug", default="", help="ASCII filename slug (recommended for non-ASCII titles)")
    ri.add_argument("--cause", default="")
    ri.add_argument("--resolution", default="")
    ri.add_argument("--on", action="append", default=[], help="Target path or glob pattern")
    ri.add_argument("--rule", default="", help="One-line prevention rule for pretool/posttool hook")
    ri.add_argument("--error", default="", help="Error substring for posttool hook")
    ri.add_argument("--tags", action="append", default=[])
    ri.add_argument("--bundle", default="")
    ri.add_argument("--json", action="store_true")
    ri.set_defaults(func=_cmd_record)

    rn = sp_rec.add_parser(
        "note",
        help="Record a plan, procedure, work/trial/analysis summary, or know-how note in notes/",
    )
    rn.add_argument("scope", help="Project name or `common`")
    rn.add_argument("title")
    rn.add_argument("summary")
    rn.add_argument("--slug", default="", help="ASCII filename slug (recommended for non-ASCII titles)")
    rn.add_argument(
        "--details",
        default="",
        help="Conditions, metrics, findings, and raw output paths (prefer primary sources; satisfies --verified)",
    )
    rn.add_argument("--quote", default="", help="User instruction or question answer (satisfies --verified)")
    rn.add_argument("--topic", default="")
    rn.add_argument("--tags", action="append", default=[])
    rn.add_argument("--bundle", default="")
    rn.add_argument(
        "--verified",
        action="store_true",
        help="Mark agent-confirmed note with auditable basis (requires --details or --quote)",
    )
    rn.add_argument("--json", action="store_true")
    rn.set_defaults(func=_cmd_record)

    rl = sp_rec.add_parser("log", help="Append a one-line entry to log.md")
    rl.add_argument("scope", help="Project name or `common`")
    rl.add_argument("kind", help="Entry kind (Done, Decision, Release, Run, Experiment, Incident, Note)")
    rl.add_argument("summary")
    rl.add_argument("--date", default=None)
    rl.add_argument("--bundle", default="")
    rl.add_argument("--json", action="store_true")
    rl.set_defaults(func=_cmd_record)

    rcf = sp_rec.add_parser("conflict", help="Record an unresolved shared-bundle conflict awaiting teammate agreement")
    rcf.add_argument("scope", help="Project name or `common`")
    rcf.add_argument("title")
    rcf.add_argument("summary")
    rcf.add_argument("--slug", default="", help="ASCII filename slug (recommended for non-ASCII titles)")
    rcf.add_argument("--ours", required=True, help="Local proposal / version summary")
    rcf.add_argument("--theirs", required=True, help="Shared / remote proposal / version summary")
    rcf.add_argument("--target", default="", help="Conflicting bundle file path")
    rcf.add_argument("--tags", action="append", default=[])
    rcf.add_argument("--bundle", default="")
    rcf.add_argument("--json", action="store_true")
    rcf.set_defaults(func=_cmd_record)

    rres = sp_rec.add_parser("resolve", help="Mark a recorded conflict resolved after user agreement and merge")
    rres.add_argument("scope", help="Project name or `common`")
    rres.add_argument("ref")
    rres.add_argument("resolution")
    rres.add_argument("--merged-into", default="", help="Target concept path carrying the agreed result")
    rres.add_argument("--bundle", default="")
    rres.add_argument("--json", action="store_true")
    rres.set_defaults(func=_cmd_record)

    rret = sp_rec.add_parser("retract", help="Non-destructively deprecate/retract a concept")
    rret.add_argument("scope", help="Project name or `common`")
    rret.add_argument("ref")
    rret.add_argument("reason")
    rret.add_argument("--bundle", default="")
    rret.add_argument("--json", action="store_true")
    rret.set_defaults(func=_cmd_record)

    pv = sub.add_parser(
        "verify",
        help="Mark an existing concept verified by the agent (requires an existing or supplied --quote / --evidence basis)",
    )
    pv.add_argument("ref")
    pv.add_argument("--quote", default="", help="Exact user instruction or answer to record as verification basis")
    pv.add_argument(
        "--evidence",
        default="",
        help="Primary-source basis (measurements, raw output/log path, or document/paper/DOI) to record when verifying",
    )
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

    ps = sub.add_parser(
        "search",
        help="Local SQLite FTS5 lexical search (words + CJK bigrams, TF-weighted BM25, exact IDs/DOIs) across bundles, bookshelf pages, and logs",
        epilog=(
            "Design note: Search is intentionally local lexical FTS5 rather than an external vector DB, "
            "preserving offline zero-API operation and exact identifiers/codes/DOIs while the calling "
            "LLM agent expands synonyms or bilingual terms in queries when needed."
        ),
    )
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
    sa = sp_sh.add_parser("add", help="Add a document/form/slides/docx/xlsx/html/pdf/md/paper to bookshelf/ (default --type: document)")
    sa.add_argument("file", nargs="?", default=None)
    sa.add_argument("--doi", default="")
    sa.add_argument("--topic", required=True)
    sa.add_argument(
        "--type",
        default="document",
        help="Bookshelf item type (default: document; built-ins: document, form, slides, paper, thesis, poster, or custom lowercase slug)",
    )
    sa.add_argument("--title", default="")
    sa.add_argument("--summary", default="")
    sa.add_argument("--relevance", default="")
    sa.add_argument("--caveats", default="")
    sa.add_argument("--citations", default="")
    sa.add_argument("--slug", default="")
    sa.add_argument("--tags", action="append", default=[])
    sa.add_argument(
        "--external-only",
        action="store_true",
        help="Do not copy the binary source file into the bundle; keep summary, file:// link, and extracted pages.txt (unless --no-pages is also set)",
    )
    sa.add_argument(
        "--no-pages",
        action="store_true",
        help="Do not save extracted pages.txt in the bundle (use in shared Git repos when copyrighted full text or confidential body text should not be committed)",
    )
    sa.add_argument(
        "--verified",
        action="store_true",
        help="Mark agent-confirmed after reading the source document (requires file or --doi)",
    )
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

    sv = sp_sh.add_parser(
        "verify",
        help="Mark a bookshelf item verified after reading the original document (requires recorded source/pages or --doi)",
    )
    sv.add_argument("ref")
    sv.add_argument("--doi", default="", help="DOI to attach as source when verifying a metadata-only bookshelf item")
    sv.add_argument("--bundle", default="")
    sv.add_argument("--json", action="store_true")
    sv.set_defaults(func=_cmd_shelf)

    # 5. check / migrate
    pc = sub.add_parser("check", help="Validate OKF v0.3 compliance, links, premises, and optionally tidy logs")
    pc.add_argument("--bundle", "-b", default="")
    pc.add_argument("--project", "-p", default="", help="Check only a single project (<project> or <bundle>/<project>)")
    pc.add_argument("--quiet-warnings", "-q", action="store_true", help="Suppress individual WARN lines (keeps summary counts)")
    pc.add_argument("--reindex", action="store_true")
    pc.add_argument("--tidy", action="store_true")
    pc.add_argument("--apply", action="store_true")
    pc.add_argument("--max-topic-files", type=int, default=20)
    pc.add_argument("--json", action="store_true")
    pc.set_defaults(func=_cmd_check)

    pmig = sub.add_parser("migrate")
    pmig.add_argument("old_root")
    pmig.add_argument("--to", default="", help="Destination OKF bundle directory (default: ~/.labmemo/)")
    pmig.add_argument("--project", default="")
    pmig.add_argument("--bookshelf", default=None)
    pmig.add_argument("--pages-dir", default=None, help="External extracted page-text root mirroring bookshelf subdirs")
    pmig.add_argument("--knowledge", default=None)
    pmig.add_argument("--copy-assets", action="store_true")
    pmig.add_argument("--language", choices=["en", "ja"], default="ja")
    pmig.add_argument("--register", action="store_true", help="Register the migrated bundle and project in config.json")
    pmig.add_argument("--force", action="store_true", help="Overwrite an existing migrated project or shared item")
    pmig.add_argument("--no-reindex", action="store_true", help="Skip index regeneration/validation (useful for batch migration)")
    pmig.add_argument("--dry-run", action="store_true")
    pmig.add_argument("--json", action="store_true")
    pmig.set_defaults(func=_cmd_migrate)

    # 6. hook
    ph = sub.add_parser("hook", help="Run the minimal read-only hook (never blocks)")
    ph.add_argument("event", choices=["start", "prompt", "pretool", "posttool", "claude", "codex", "agy"])
    ph.add_argument("--format", choices=["plain", "claude", "codex", "agy"], default="plain")
    ph.add_argument("--cwd", default="")
    ph.set_defaults(func=lambda a: fast_hook_main([a.event, "--format", a.format, *(["--cwd", a.cwd] if a.cwd else [])]))

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    is_hook_cmd = bool(raw_argv and raw_argv[0] == "hook")
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        if is_hook_cmd and code == 2:
            return 1
        raise
    try:
        return int(args.func(args))
    except BrokenPipeError:
        if sys.stdout is sys.__stdout__:
            try:
                devnull = os.open(os.devnull, os.O_WRONLY)
                os.dup2(devnull, sys.stdout.fileno())
                os.close(devnull)
                sys.stdout.flush()
            except Exception:
                pass
        return 0
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1 if is_hook_cmd else 2
