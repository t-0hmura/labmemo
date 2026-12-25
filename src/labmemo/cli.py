"""Command-line interface for labmemo v0.2 (10 commands + fast hook dispatch)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from typing import Any

from . import __version__
from .config import ConfigError, ProjectSpec, Space, Workspace, expand, load_workspace
from .db import MemoDB
from .hook import (
    build_project_brief,
    fit_scene,
    run_hook_cli,
    scene_text,
    split_global_options,
    visible_scenes,
)
from .setup import (
    check_workspace,
    describe_init,
    init_workspace,
    join_shared_vault,
    mount_shared_space,
    register_project_in_config,
    setup_client,
)
from .shelf import RESERVED_NON_SHELF_KINDS, SHELF_TYPES
from .writer import WriteError, Writer

# A record ID: anything with a colon, or a bare decision / constraint number
_RECORD_ID_RE = re.compile(r":|^(?:[DS]\d+|D-\d{8}-\S+)$")

# The 10 documented primary CLI commands of labmemo v0.2
PRIMARY_COMMANDS = ("init", "join", "setup", "project", "search", "show", "record", "promote", "check", "hook")

_LEGACY_REWRITES = {
    "read": "show",
    "add": ("project", "add"),
    "map": ("project", "list"),
    "space": ("project", "space"),
}


def _fast_hook(argv: list[str]) -> int | None:
    """Bypass full argparse construction on standard client hook invocations (`<25 ms` startup)."""
    i, cfg, sp = split_global_options(argv)
    rest = argv[i:]
    if len(rest) == 2 and rest[0] == "hook" and rest[1] in ("claude", "codex", "agy"):
        return run_hook_cli(rest[1], config_path=cfg, space=sp)
    return None


def _refuse_legacy(tail: list[str], flags: tuple[str, ...], guidance: str) -> None:
    for tok in tail:
        if tok.split("=", 1)[0] in flags:
            raise ConfigError(f"{tok.split('=', 1)[0]} is no longer supported: {guidance}")


def _legacy_id(tail: list[str]) -> list[str]:
    """Join the legacy form ``PROJECT ID`` into ``PROJECT:ID``; flags and qualified IDs stay as they are."""
    if len(tail) >= 2 and not any(tok.startswith("-") or ":" in tok for tok in tail[:2]):
        return [f"{tail[0]}:{tail[1]}", *tail[2:]]
    return tail


def _rewrite_legacy_argv(argv: list[str]) -> list[str]:
    i = split_global_options(argv)[0]
    if i >= len(argv):
        return argv
    prefix = argv[:i]
    cmd = argv[i]
    tail = argv[i + 1 :]
    if cmd in _LEGACY_REWRITES:
        repl = _LEGACY_REWRITES[cmd]
        mapped = [repl] if isinstance(repl, str) else list(repl)
        return [*prefix, *mapped, *tail]
    if cmd == "decisions":
        proj = tail[0] if tail and not tail[0].startswith("-") else ""
        extra = tail[1:] if proj else tail
        _refuse_legacy(tail, ("--offset",), "list more at once with `labmemo search -p PROJECT -k decision -n N`")
        return [*prefix, "search", *(["-p", proj] if proj else []), "-k", "decision", "-n", "200", *extra]
    if cmd == "history":
        return [*prefix, "show", *_legacy_id(tail), "--history"]
    if cmd == "dependents":
        return [*prefix, "show", *_legacy_id(tail), "--refs"]
    if cmd == "recall":
        return [*prefix, "show", *tail]
    if cmd == "brief":
        return [*prefix, "show", *tail, "--brief"]
    if cmd == "precheck":
        return [*prefix, "show", *tail]
    if cmd == "refs":
        _refuse_legacy(
            tail, ("--cites", "--used-in", "--edges"), "`labmemo show ID --refs` prints the references in both directions"
        )
        if "--check" in tail:
            return [*prefix, "check", *(x for x in tail if x != "--check")]
        return [*prefix, "show", *tail, "--refs"]
    if cmd == "papers":
        _refuse_legacy(
            tail,
            ("--update",),
            "`labmemo record shelf FILE` extracts the text of one document; `labmemo check --tidy` extracts all documents "
            "of the vault of the working directory (or of `--space NAME`), and also rotates logs and trims AGENTS.md",
        )
        kind = [] if any(tok.startswith(("-k", "--kind")) for tok in tail) else ["-k", "shelf"]
        return [*prefix, "search", *kind, *tail]
    if cmd == "note":
        return [*prefix, "record", "note", *tail]
    return argv


class _Parser(argparse.ArgumentParser):
    """A parser, and sub-parsers, that take option names only in full, as :func:`split_global_options` does."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**{"allow_abbrev": False, **kwargs})


class _Once(argparse.Action):
    """An option with one value that is refused when it is given again: only the last value would count."""

    def __call__(self, parser: Any, namespace: Any, values: Any, option_string: str | None = None) -> None:
        given = vars(namespace).setdefault("given_once", set())
        if self.dest in given:
            parser.error(f"argument {'/'.join(self.option_strings)}: given more than once")
        given.add(self.dest)
        setattr(namespace, self.dest, values)


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(
        prog="labmemo",
        description="Portable Markdown memory infrastructure for researchers, university labs, and R&D teams.",
    )
    p.add_argument("--version", "-V", action="version", version=f"labmemo {__version__}")
    p.add_argument("--config", help="Path to personal config.json (default: ~/.config/labmemo/config.json)")
    p.add_argument("--space", help="Target vault ('personal', mounted vault name, or 'all' for searches)")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")

    # 1. init
    s_init = sub.add_parser("init", help="Initialize personal config or a shared laboratory / NDA vault")
    s_init.add_argument("--shared", metavar="DIR", help="Initialize a shared vault directory (<DIR>/.labmemo/)")
    s_init.add_argument("--isolated", action="store_true", help="Mark a shared vault as clearance-isolated (NDA)")
    s_init.add_argument("--language", choices=("en", "ja"), default="en", help="Default language for new headings")
    s_init.add_argument("--user", default="", help="Recorder username stored in personal config")
    s_init.add_argument("--json", action="store_true", help="Output JSON")

    # 2. join
    s_join = sub.add_parser("join", help="Initialize personal config if needed and mount a shared lab/team vault")
    s_join.add_argument("directory", help="Path to the shared vault directory (NFS mount or local Git clone)")
    s_join.add_argument("--name", default="", help="Short vault name (default: directory basename)")
    s_join.add_argument("--isolated", action="store_true", help="Mount as clearance-isolated (NDA) vault")
    s_join.add_argument("--language", choices=("en", "ja"), default="en", help="Default language if creating personal config")
    s_join.add_argument("--user", default="", help="Recorder username if creating personal config")
    s_join.add_argument("--dry-run", action="store_true", help="Preview without editing config.json")
    s_join.add_argument("--json", action="store_true", help="Output JSON")

    # 3. setup
    s_setup = sub.add_parser("setup", help="Preview, install, or uninstall client hooks & shared skills (claude, codex, agy, all)")
    s_setup.add_argument("client", choices=("claude", "codex", "agy", "all"), help="Target coding agent client (or 'all')")
    s_setup.add_argument("--apply", action="store_true", help="Write changes (default is dry-run preview)")
    s_setup.add_argument("--uninstall", action="store_true", help="Remove labmemo hooks and managed skill links without touching records")
    s_setup.add_argument("--json", action="store_true", help="Output JSON")

    # 4. project
    s_proj = sub.add_parser("project", help="Manage registered projects and mounted shared/NDA vaults")
    s_proj.set_defaults(json=False)
    p_sub = s_proj.add_subparsers(dest="proj_action", metavar="ACTION")

    pa_add = p_sub.add_parser("add", help="Register a project directory and scaffold missing Markdown files")
    pa_add.add_argument("directory", nargs="?", default=".", help="Project directory (default: current directory)")
    pa_add.add_argument("--name", default="", help="Project short name (default: directory basename)")
    pa_add.add_argument("--alias", action="append", default=[], help="Additional lookup alias (repeatable)")
    pa_add.add_argument("--domain", default="", help="Optional domain tag (e.g. 'cheminfo')")
    pa_add.add_argument("--json", action="store_true", help="Output JSON")

    pa_list = p_sub.add_parser("list", help="List configured vaults, projects, skills, bookshelves, and knowledge dirs")
    pa_list.add_argument("--json", action="store_true", help="Output JSON")

    pa_sp = p_sub.add_parser("space", help="List or mount shared / NDA vaults")
    pa_sp.add_argument("space_op", nargs="?", choices=("list", "add"), default="list")
    pa_sp.add_argument("name", nargs="?", default="", help="Short name for the vault (e.g. 'chem-lab')")
    pa_sp.add_argument("directory", nargs="?", default="", help="Shared vault root directory")
    pa_sp.add_argument("--isolated", action="store_true", help="Mount as clearance-isolated (NDA) vault")
    pa_sp.add_argument("--dry-run", action="store_true", help="Preview without editing config.json")
    pa_sp.add_argument("--json", action="store_true", help="Output JSON")

    # 5. search
    s_search = sub.add_parser("search", help="Full-text BM25 search across decisions, logs, notes, rules, and bookshelves")
    s_search.add_argument("query", nargs="*", help="Search words, chemical terms, DOIs, or record IDs")
    s_search.add_argument("-p", "--project", action=_Once, default="", help="Filter by project")
    s_search.add_argument(
        "-k",
        "--kind",
        action=_Once,
        default="",
        metavar="KIND",
        help=(
            "Filter by record kind: decision, rejection, constraint, status, todo, log, incident, note, knowhow, rule, "
            f"shelf (all bookshelf items), {', '.join(SHELF_TYPES)}, or any custom bookshelf category"
        ),
    )
    s_search.add_argument(
        "-s",
        "--status",
        action=_Once,
        default="active",
        choices=("active", "pending", "superseded", "retracted", "all"),
        help="Record status filter (default: active)",
    )
    s_search.add_argument("-n", "--limit", type=int, default=15, help="Maximum results (default: 15)")
    s_search.add_argument("--json", action="store_true", help="Output JSON")

    # 6. show
    s_show = sub.add_parser("show", help="Inspect record IDs, project status/recall, or rules for a file path")
    s_show.add_argument("targets", nargs="*", help="Record ID(s), project name, or file/directory path")
    s_show.add_argument("--history", action="store_true", help="Show decision replacement/correction lineage")
    s_show.add_argument("--refs", action="store_true", help="Show outgoing edges, incoming citations, and active impact")
    s_show.add_argument("--task", default="", help="Task description to match relevant decisions and task rules")
    s_show.add_argument("--command", dest="cmd_match", default="", help="Command string to match applicable task rules")
    s_show.add_argument("--brief", action="store_true", help="Output concise worker preamble for subagents")
    s_show.add_argument("--json", action="store_true", help="Output JSON")

    # 7. record
    s_rec = sub.add_parser("record", help="Atomically record decisions, rejections, logs, incidents, notes, or bookshelf docs")
    r_sub = s_rec.add_subparsers(dest="rec_action", metavar="ACTION", required=True)

    rd = r_sub.add_parser("decide", help="Record a project decision in DECISIONS.md")
    rd.add_argument("project", help="Project name or path")
    rd.add_argument("summary", help="Concise statement of what was decided")
    rd.add_argument("quote", nargs="?", default="", help="User's exact words authorizing the decision")
    rd.add_argument("--by", dest="by_who", choices=("user", "agent"), default="user", help="Mark `--by agent` for autonomous choices")
    rd.add_argument("--by-agent", action="store_true", help="Alias for `--by agent`")
    rd.add_argument("--title", default="", help="Short noun-phrase label (~20 chars)")
    rd.add_argument("--topic", default="", help="Section heading in DECISIONS.md")
    rd.add_argument("--replaces", default="", help="Comma-separated decision IDs superseded by this decision")
    rd.add_argument("--corrects", default="", help="Comma-separated decision IDs corrected by this decision")
    rd.add_argument("--depends", "--rests-on", dest="depends", default="", help="Comma-separated premise IDs (including shared vault IDs)")
    rd.add_argument("--evidence", default="", help="Supporting file/table/citation (parentheses and semicolons allowed)")
    rd.add_argument("--reopen-when", default="", help="Condition under which to reconsider this decision")
    rd.add_argument("--keywords", default="", help="Optional comma-separated lookup keywords")
    rd_id = rd.add_mutually_exclusive_group()
    rd_id.add_argument("--git-id", action="store_true", default=None, help="Force a distributed ID `D-YYYYMMDD-user-hash` (default in shared vaults)")
    rd_id.add_argument("--sequential-id", action="store_true", help="Force sequential D<n> ID even in a shared vault")
    rd.add_argument("--json", action="store_true", help="Output JSON")

    rr = r_sub.add_parser("reject", help="Record a rejected alternative in DECISIONS.md")
    rr.add_argument("project", help="Project name or path")
    rr.add_argument("proposal", help="Option that was rejected")
    rr.add_argument("reason", help="Why it was rejected")
    rr.add_argument("--reopen-when", default="", help="Condition under which the option could become viable")
    rr.add_argument("--json", action="store_true", help="Output JSON")

    rt = r_sub.add_parser("retract", help="Retract an active decision")
    rt.add_argument("project", help="Project name or path")
    rt.add_argument("decision_id", help="Decision ID (e.g. D3)")
    rt.add_argument("reason", help="Reason for retraction")
    rt.add_argument("--json", action="store_true", help="Output JSON")

    rdone = r_sub.add_parser("done", help="Move a numbered open-work item from AGENTS.md to LOG.md")
    rdone.add_argument("project", help="Project name or path")
    rdone.add_argument("number", type=int, help="Item number under Open work / 今後の作業")
    rdone.add_argument("--json", action="store_true", help="Output JSON")

    rlog = r_sub.add_parser("log", help="Prepend a dated entry to LOG.md")
    rlog.add_argument("project", help="Project name or path")
    rlog.add_argument("title", help="Entry heading")
    rlog.add_argument("lines", nargs="+", help="One or more bullet lines")
    rlog.add_argument("--json", action="store_true", help="Output JSON")

    rinc = r_sub.add_parser("incident", help="Record an incident and its project-relative prevention rule in LOG.md")
    p.incident_parser = rinc  # type: ignore[attr-defined]
    rinc.add_argument("--minor", action="store_true", help="Record a one-line self-corrected minor incident")
    rinc.add_argument("project", help="Project name or path")
    rinc.add_argument("title", help="Incident heading")
    rinc.add_argument("lines", nargs="*", help="Problem / Impact / Cause / Fix lines")
    rinc.add_argument("--rule", default="", help="One-sentence rule surfaced before editing `--on` targets")
    rinc.add_argument("--on", action="append", default=[], help="Target project-relative path, or `none` (repeat --on for each path)")
    rinc.add_argument("--affects", default="", help="Optional search scope & affected file summary")
    rinc.add_argument("--json", action="store_true", help="Output JSON")

    rnote = r_sub.add_parser("note", help="Create a cross-project knowhow, rule, or note Markdown file")
    rnote.add_argument("kind", choices=("knowhow", "rule", "note"), help="Cross-project note kind")
    rnote.add_argument("title", help="Note heading")
    rnote.add_argument("--body", default="", help="Markdown body (pass `-` to read from stdin)")
    rnote.add_argument("--project", default="", help="Optional origin project tag")
    rnote.add_argument("--on", default="", help="Optional path trigger for a rule note")
    rnote.add_argument("--json", action="store_true", help="Output JSON")

    rshelf = r_sub.add_parser("shelf", help="File a paper, thesis, slide deck, poster, document, form/SOP/application, or custom type on the bookshelf")
    rshelf.add_argument("file", help="Path to document (.pdf, .pptx, .docx, .xlsx, .html, .md)")
    rshelf.add_argument(
        "--type",
        dest="doc_type",
        default="paper",
        metavar="TYPE",
        help=f"Bookshelf category ({', '.join(SHELF_TYPES)}, or any custom slug such as 'grant'; default: paper)",
    )
    rshelf.add_argument("--title", default="", help="Document title (default: filename stem)")
    rshelf.add_argument("--slug", default="", help="Shelf folder slug (default: normalized filename stem)")
    rshelf.add_argument("--summary", default="", help="Summary / DOI / notes stored in SUMMARY.md")
    rshelf.add_argument("--external-only", action="store_true", help="Keep heavy binary external; commit only SUMMARY.md + extracted .pages/*.txt")
    rshelf.add_argument("--json", action="store_true", help="Output JSON")

    # 8. promote
    s_prom = sub.add_parser("promote", help="Sanitize & propose (`inbox/`), accept (`--accept`), or directly promote (`--direct`) to a shared vault")
    s_prom.add_argument("target", nargs="?", default="", help="Personal record ID or project name (omit with --list or --accept)")
    s_prom.add_argument("--to", required=True, dest="to_space", help="Target mounted shared vault name")
    s_prom.add_argument("--project", default="", help="Target project name inside the shared vault")
    s_prom.add_argument("--direct", action="store_true", help="Write directly to canonical shared files instead of staging in inbox/")
    prom_inbox = s_prom.add_mutually_exclusive_group()
    prom_inbox.add_argument("--list", dest="list_inbox", action="store_true", help="List pending promotion proposals in <shared>/inbox/")
    prom_inbox.add_argument("--accept", metavar="PROPOSAL", default="", help="Accept a pending proposal ID or file from <shared>/inbox/")
    s_prom.add_argument("--apply", action="store_true", help="Execute write (default is safe dry-run preview)")
    s_prom.add_argument("--json", action="store_true", help="Output JSON")

    # 9. check
    s_chk = sub.add_parser("check", help="Validate configuration, per-vault DB integrity, clearance, and optionally tidy archives")
    s_chk.add_argument("--tidy", action="store_true", help="Rotate prior-month logs, trim >8KB AGENTS.md, extract shelf docs, prune stale DBs")
    s_chk.add_argument("--json", action="store_true", help="Output JSON")

    # 10. hook
    s_hk = sub.add_parser("hook", help="Internal client hook adapter (claude, codex, agy) and dry-run tester")
    s_hk.add_argument("client", choices=("claude", "codex", "agy"), help="Client protocol")
    s_hk.add_argument("--dry-run", action="store_true", help="Preview hook output without reading client JSON from stdin")
    s_hk.add_argument("--prompt", default="", help="Sample user prompt for --dry-run")
    s_hk.add_argument("--cwd", default="", help="Working directory for --dry-run")
    s_hk.add_argument("--path", default="", help="Target file path for --dry-run")
    s_hk.add_argument("--command", dest="cmd_match", default="", help="Shell command for --dry-run")

    return p


def _parse_args(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """Parse ``argv``; the body lines of ``record incident`` may stand before, between, or after its options."""
    i = split_global_options(argv)[0]
    first = argv[i] if i < len(argv) else ""
    if first.startswith("-") and first not in ("-h", "--help", "-V", "--version", "--config", "--space"):
        parser.error(f"unrecognized option before the command: {first.split('=', 1)[0]}")
    if argv[i : i + 2] != ["record", "incident"]:
        return parser.parse_args(argv)
    args = parser.parse_args(argv[:i])
    args.command, args.rec_action = "record", "incident"
    return parser.incident_parser.parse_intermixed_args(argv[i + 2 :], args)  # type: ignore[attr-defined]


def _looks_like_path(text: str) -> bool:
    if re.fullmatch(r"[\w.~+@*-]*[/.][\w./~+@*-]*[\w/*]", text):
        return True
    return bool(text.strip()) and os.path.exists(expand(text))


def _split_csv(val: str) -> list[str]:
    return [x.strip() for x in val.split(",") if x.strip()] if val else []


def _emit(data: Any, *, as_json: bool, formatter: Any = None) -> None:
    for msg in data.get("write_warnings") or () if isinstance(data, dict) else ():
        sys.stderr.write(f"WARN: {msg}\n")
    if as_json:
        sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    elif formatter:
        out = formatter(data)
        if out:
            sys.stdout.write(out.rstrip() + "\n")


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    fast_rc = _fast_hook(raw_args)
    if fast_rc is not None:
        return fast_rc

    parser = build_parser()
    try:
        args = _parse_args(parser, _rewrite_legacy_argv(raw_args))
        if not args.command:
            parser.print_help()
            return 0
        return _dispatch(args)
    except (ConfigError, WriteError) as exc:
        sys.stderr.write(f"labmemo: {exc}\n")
        return 2
    except OSError as exc:
        # A full disk or a permission error: report it in one line instead of a traceback
        sys.stderr.write(f"labmemo: {exc}\n")
        return 1
    except sqlite3.Error as exc:
        sys.stderr.write(f"labmemo: index error: {exc}\n")
        return 1


def _dispatch(args: argparse.Namespace) -> int:
    cmd = args.command

    if cmd == "init":
        if args.isolated and not args.shared:
            raise ConfigError("--isolated marks a shared vault: pass --shared DIR as well")
        res = init_workspace(
            config_path=args.config,
            shared_dir=args.shared,
            language=args.language,
            user=args.user,
            isolated=args.isolated,
        )
        _emit(
            res,
            as_json=args.json,
            formatter=describe_init,
        )
        return 0

    if cmd == "join":
        res = join_shared_vault(
            args.directory,
            config_path=args.config,
            name=args.name,
            isolated=args.isolated,
            language=args.language,
            user=args.user,
            apply=not args.dry_run,
        )
        _emit(
            res,
            as_json=args.json,
            formatter=lambda r: (
                f"{'Joined' if r['applied'] else 'Preview join'} {'isolated ' if r['isolated'] else ''}vault "
                f"'{r['space']}' -> {r['root']}\nNext: `{r['next_step']}`"
            ),
        )
        return 0

    if cmd == "setup":
        ws_opt = None if args.uninstall else load_workspace(args.config, space=args.space)
        res = setup_client(args.client, ws=ws_opt, apply=args.apply, uninstall=args.uninstall)
        _emit(
            res,
            as_json=args.json,
            formatter=lambda r: "\n".join(
                [
                    f"[{r['client']}] {'Applied' if r['applied'] else 'Preview (pass --apply to write)'}"
                    f"{' (uninstall)' if r.get('uninstalled') else ''}:",
                    *[f"  - {a}" for a in r["actions"]],
                ]
            ),
        )
        return 0

    if cmd == "hook":
        return run_hook_cli(
            args.client,
            config_path=args.config,
            space=args.space,
            dry_run=args.dry_run,
            prompt=args.prompt,
            cwd=args.cwd or None,
            target_path=args.path,
            command=args.cmd_match,
        )

    ws = load_workspace(args.config, space=args.space)

    if cmd == "project":
        act = args.proj_action or "list"

        def visible_paths(paths: list[str]) -> list[str]:
            return [p for p in paths if not ws.is_hidden_for_caller(p)]

        def visible_projects(sp: Space) -> dict[str, str]:
            return {k: p.root for k, p in sp.projects.items() if not ws.is_hidden_for_caller(p.root)}

        if act == "add":
            sp_name = args.space or ws.active_space
            if sp_name not in ws.spaces:
                raise ConfigError(f"Unknown space: {sp_name!r}")
            sp = ws.spaces[sp_name]
            pdir = expand(args.directory)
            pname = args.name.strip() or os.path.basename(pdir.rstrip(os.sep))
            res = register_project_in_config(sp, pname, pdir, aliases=args.alias, domain=args.domain, ws=ws)
            _emit(
                res,
                as_json=args.json,
                formatter=lambda r: f"Registered project {r['project']} -> {r['root']} ({r['config_path']})",
            )
            return 0

        if act == "space":
            if args.space_op == "add":
                if not args.name or not args.directory:
                    raise ConfigError("Usage: labmemo project space add <NAME> <DIR>")
                res = mount_shared_space(ws, args.name, args.directory, isolated=args.isolated, apply=not args.dry_run)
                _emit(
                    res,
                    as_json=args.json,
                    formatter=lambda r: f"{'Mounted' if r['applied'] else 'Preview mount'} vault '{r['space']}' -> {r['root']}",
                )
                return 0
            listed = _listed_spaces(ws, args.space)
            rows = [
                {
                    "name": sp.name,
                    "shared": sp.shared,
                    "isolated": sp.isolated,
                    "active": sp.name == ws.active_space,
                    "root": sp.root,
                    "projects": len(visible_projects(sp)),
                }
                for sp in listed
            ]
            _emit(
                rows,
                as_json=args.json,
                formatter=lambda rs: "\n".join(
                    f"{'*' if r['active'] else ' '} {r['name']}\t"
                    f"{'isolated' if r['isolated'] else ('shared' if r['shared'] else 'personal')}\t"
                    f"projects={r['projects']}\t{r['root']}"
                    for r in rs
                ),
            )
            return 0

        listing = {
            "active_space": ws.active_space,
            "spaces": {
                sp.name: {
                    "shared": sp.shared,
                    "isolated": sp.isolated,
                    "root": sp.root,
                    "db_path": ws.space_db_path(sp.name),
                    "projects": visible_projects(sp),
                    "skills": visible_paths(sp.skills_dirs),
                    "bookshelves": visible_paths(sp.bookshelves),
                    "shelf_types": sp.shelf_types,
                    "knowledge": visible_paths(sp.knowledge),
                }
                for sp in _listed_spaces(ws, args.space)
            },
        }
        _emit(
            listing,
            as_json=args.json,
            formatter=lambda d: "\n".join(
                f"[{sname} ({'isolated' if s['isolated'] else ('shared' if s['shared'] else 'personal')})] root={s['root']}\n"
                + "\n".join(f"  project   {pk}\t{pv}" for pk, pv in s["projects"].items())
                + ("\n" + "\n".join(f"  skills    {sk}" for sk in s["skills"]) if s["skills"] else "")
                + ("\n" + "\n".join(f"  bookshelf {b}" for b in s["bookshelves"]) if s["bookshelves"] else "")
                + ("\n" + "\n".join(f"  knowledge {k}" for k in s["knowledge"]) if s["knowledge"] else "")
                for sname, s in d["spaces"].items()
            ),
        )
        return 0

    if cmd == "search":
        q = " ".join(args.query or ()).strip()
        k_flt = (args.kind or "").strip().lower()
        with MemoDB(ws, allow_stale=True) as db:
            db.refresh(space=args.space)
            if k_flt:
                _check_kind(ws, db, k_flt, args.space)
            hits = db.search(
                q,
                project=args.project or None,
                kind=k_flt or None,
                status=args.status,
                space=args.space,
                limit=args.limit,
            )
        if args.project and not hits:
            # A note may carry the name of a project that is not registered; otherwise the name must exist
            ws.resolve_project(args.project, space=args.space if args.space != "all" else None)
        _emit(
            hits,
            as_json=args.json,
            formatter=lambda hs: f"0 results for {q!r}"
            if not hs
            else "\n".join(
                f"{h['id']}\t{h['date'] or '-'}\t{h['kind']}\t{h['status']}"
                f"{' [check-premise]' if h.get('stale_premise') else ''}\t{h['title']} · {h['snippet']}\t"
                f"{h['display_path']}:{h['line']}"
                for h in hs
            ),
        )
        return 0

    if cmd == "show":
        return _cmd_show(ws, args)

    if cmd == "record":
        return _cmd_record(ws, args)

    if cmd == "promote":
        with MemoDB(ws) as db:
            w = Writer(ws, db)
            if args.list_inbox:
                skipped: list[str] = []
                props = w.list_proposals(args.to_space, skipped)
                for msg in skipped:
                    sys.stderr.write(f"WARN: skipped {msg}\n")
                _emit(
                    props,
                    as_json=args.json,
                    formatter=lambda ps: f"0 pending proposals in {args.to_space}"
                    if not ps
                    else "\n".join(
                        f"{p['proposal_id']}\t{p['date']}\t{p['mode']}\tby={p['by']} (file owner: {p['owner']})\t{p['title']}\t({p['path']})"
                        for p in ps
                    ),
                )
                return 0
            if args.accept:
                res = w.accept_proposal(args.to_space, args.accept, apply=args.apply)
                _emit(
                    res,
                    as_json=args.json,
                    formatter=lambda r: (
                        f"{'Accepted' if r['applied'] else 'Preview accept (pass --apply to write)'} [{r['mode']}]: "
                        f"{r.get('promoted_id') or r.get('target_project') or r.get('title')}\n{r.get('preview', '')}"
                        + "".join(f"\nWARN: {w}" for w in r.get("warnings", ()))
                    ),
                )
                return 0
            res = w.promote(
                args.target,
                args.to_space,
                to_project=args.project,
                direct=args.direct,
                apply=args.apply,
            )
        _emit(
            res,
            as_json=args.json,
            formatter=lambda r: (
                f"{'Promoted' if (r['applied'] and r['delivery'] == 'direct') else ('Proposed in inbox' if r['applied'] else 'Preview (pass --apply to write)')} "
                f"[{r['mode']} · {r['delivery']}]: {r.get('source_id') or r.get('source_project')} -> {r['target_space']}"
                + (f"\nProposal: {r['proposal_path']}" if r.get("proposal_path") else "")
                + f"\n{r.get('preview', '')}"
                + "".join(f"\nWARN: {w}" for w in r.get("warnings", ()))
            ),
        )
        return 0

    if cmd == "check":
        res = check_workspace(ws, tidy=args.tidy, space=args.space)
        _emit(
            res,
            as_json=args.json,
            formatter=lambda r: "\n".join(
                [
                    f"labmemo check: {'OK' if r['ok'] else 'FAILED'} "
                    f"(records={r['records']}, edges={r['edges']}, vaults={len(r['vault_dbs'])})",
                    *(
                        [f"Pending inbox proposals: {', '.join(f'{k}={v}' for k, v in r['pending_proposals'].items())}"]
                        if r.get("pending_proposals")
                        else []
                    ),
                    *(_tidy_lines(ws, r["tidy"]) if args.tidy else []),
                    *[f"ERROR: {e}" for e in r["errors"]],
                    *[f"WARN:  {w}" for w in r["warnings"][:25]],
                    *(
                        [f"  ... and {len(r['warnings']) - 25} more warnings"]
                        if len(r["warnings"]) > 25
                        else []
                    ),
                ]
            ),
        )
        return 0 if res["ok"] else 1

    return 0


def _check_kind(ws: Workspace, db: MemoDB, kind: str, space: str | None) -> None:
    """Refuse a ``--kind`` that is neither a record kind nor a bookshelf category of the visible vaults."""
    spaces = ws.visible_spaces(space)
    shelves = {t for sp in spaces for t in sp.shelf_types}
    if kind in RESERVED_NON_SHELF_KINDS or kind in shelves:
        return
    for sp in spaces:
        rows = db.connect(sp.name).execute("SELECT DISTINCT kind, path FROM records WHERE space = ?", (sp.name,))
        shelves |= {r["kind"] for r in rows if not ws.is_hidden_for_caller(r["path"])}
    if kind not in shelves:
        kinds = [*sorted(RESERVED_NON_SHELF_KINDS), *sorted(shelves - RESERVED_NON_SHELF_KINDS)]
        raise ConfigError(f"Unknown --kind {kind!r}; the kinds are: {', '.join(kinds)}")


def _tidy_lines(ws: Workspace, report: dict[str, Any]) -> list[str]:
    """One line per kind of change made by ``check --tidy``, with the count and the files."""
    lines = []
    for key, label in (
        ("rotated_logs", "Rotated logs"),
        ("trimmed_tracks", "Trimmed state"),
        ("extracted_docs", "Extracted documents"),
        ("pruned_sqlite", "Deleted index files"),
        ("pruned_sessions", "Deleted session files"),
    ):
        files = [ws.display_path(p) for p in report.get(key) or ()]
        if files:
            more = f", … {len(files) - 20} more (`--json` lists all)" if len(files) > 20 else ""
            lines.append(f"{label} ({len(files)}): {', '.join(files[:20])}{more}")
    return lines or ["Tidy: no changes"]


def _listed_spaces(ws: Workspace, space: str | None) -> list[Space]:
    """The vaults a listing covers; the number of mounted vaults left out goes to stderr."""
    listed = ws.visible_spaces(space)
    left_out = len(ws.spaces) - len(listed)
    if left_out:
        sys.stderr.write(
            f"labmemo: {left_out} more mounted vault{'s' if left_out > 1 else ''} not listed "
            "(run from inside the vault, or name it with --space)\n"
        )
    return listed


def _names_project(proj: ProjectSpec, target: str) -> bool:
    names = (proj.name, proj.qualified, f"{proj.space}/{proj.name}", *proj.aliases)
    return target.strip().lower() in {n.lower() for n in names}


def _capped(lines: list[str], limit: int = 20) -> list[str]:
    return lines if len(lines) <= limit else [*lines[:limit], f"  … {len(lines) - limit} more (`--json` lists all)"]


def _cmd_show(ws: Workspace, args: argparse.Namespace) -> int:
    targets = list(args.targets or ())
    with MemoDB(ws, allow_stale=True) as db:
        db.refresh(space=args.space)
        if not targets:
            proj = ws.project_for_cwd()
            if proj is None:
                raise ConfigError("Specify a record ID, project name, or file path to show")
            targets = [proj.qualified]

        results: list[dict[str, Any]] = []
        text_blocks: list[str] = []

        for tgt in targets:
            rec = db.get_record(tgt, space=args.space)
            if rec is not None:
                item: dict[str, Any] = {"type": "record", "record": rec}
                lines = [
                    f"{rec['id']} [{rec['kind']} · {rec['status']}{' · check-premise' if rec['stale_premise'] else ''}] "
                    f"{rec['date']} ({rec['display_path']}:{rec['line']})",
                    f"Title: {rec['title']}",
                    rec["body"],
                ]
                if rec.get("evidence"):
                    lines.append(f"Evidence: {rec['evidence']}")
                if rec.get("reopen_when"):
                    lines.append(f"Reconsider when: {rec['reopen_when']}")
                if rec.get("author"):
                    lines.append(f"Recorded by: {rec['author']}")
                if args.history:
                    hist = db.history_chain(rec["id"], space=args.space)
                    item["history"] = hist
                    lines.append("\nHistory:")
                    for h in hist:
                        lines.append(f"  {h['id']} ({h['date']} · {h['status']}): {h['title']} — {h['body'][:160]}")
                if args.refs:
                    refs = db.refs_of(rec["id"], space=args.space)
                    item["refs"] = refs
                    if refs["outgoing"]:
                        lines.append("\nOutgoing references:")
                        for o in refs["outgoing"]:
                            lines.append(f"  {o['rel']} -> {o['dst_id']} ({o.get('dst_status') or 'external'})")
                    if refs["incoming"]:
                        lines.append("\nCited / depended on by:")
                        lines += _capped(
                            [f"  {inc['id']} [{inc['rel']} · {inc['status']}]: {inc['title']}" for inc in refs["incoming"]]
                        )
                    indirect = [d for d in refs["active_impact"] if d["depth"] > 1]
                    if indirect:
                        lines.append("\nIndirect active dependents:")
                        lines += _capped([f"  {d['id']} ({d['depth']} hops): {d['title']}" for d in indirect])
                results.append(item)
                text_blocks.append("\n".join(lines))
                continue

            abs_p = expand(tgt)
            if _RECORD_ID_RE.search(tgt.strip()) and not os.path.exists(abs_p):
                raise ConfigError(f"No visible record has the ID {tgt!r}")

            proj_match = None
            try:
                proj_match = ws.resolve_project(tgt, space=args.space if args.space != "all" else None)
            except ConfigError:
                pass

            if proj_match is not None and (
                os.path.realpath(abs_p) == os.path.realpath(proj_match.root)
                or (_names_project(proj_match, tgt) and not os.path.isfile(abs_p))
            ):
                brief = build_project_brief(ws, db, proj_match, include_body=not args.brief)
                t_lines = [brief]
                item_p: dict[str, Any] = {"type": "project", "project": proj_match.qualified, "brief": brief}
                if args.task:
                    hits = db.search(args.task, project=proj_match.qualified, limit=6)
                    item_p["task_matches"] = hits
                    if hits:
                        t_lines.append("\nRelevant project records:")
                        for h in hits:
                            t_lines.append(f"- {h['id']} ({h['kind']}): {h['title']} · {h['snippet']}")
                if args.task or args.cmd_match:
                    scenes = visible_scenes(
                        ws, db, prompt=args.task, command=args.cmd_match, active_project=proj_match
                    )
                    item_p["task_rules"] = [{**sc, "text": scene_text(sc)} for sc in scenes]
                    if scenes:
                        t_lines.append("\nMatching task rules:")
                        room = ws.max_chars
                        for sc in item_p["task_rules"]:
                            block = [f"- {sc['name']}: {sc['display_source']}", *fit_scene(sc, sc["text"], room)]
                            t_lines += block
                            room -= sum(len(ln) + 1 for ln in block)
                results.append(item_p)
                text_blocks.append("\n".join(t_lines))
                continue

            rules = db.rules_for_paths([abs_p], space=args.space)
            mentions = db.search(os.path.basename(abs_p), space=args.space, limit=5) if os.path.basename(abs_p) else []
            if rules or (os.path.exists(abs_p) and not ws.is_hidden_for_caller(abs_p)):
                item_f = {"type": "path", "path": abs_p, "rules": rules, "mentions": mentions}
                flines = [f"Path check: {ws.display_path(abs_p)}"]
                if rules:
                    flines.append("Applicable past-failure rules:")
                    for r in rules:
                        flines.append(f"- {r['rule_text']} ({r['rec_id']} · {r['display_source']}:{r['source_line']})")
                else:
                    flines.append("No past-failure rules recorded for this path.")
                results.append(item_f)
                text_blocks.append("\n".join(flines))
                continue

            raise ConfigError(f"Target not found as record ID, project, or file path: {tgt!r}")

    _emit(results, as_json=args.json, formatter=lambda _: "\n\n".join(text_blocks))
    return 0


def _cmd_record(ws: Workspace, args: argparse.Namespace) -> int:
    act = args.rec_action
    with MemoDB(ws) as db:
        w = Writer(ws, db)
        if act == "decide":
            by_ag = bool(args.by_agent or args.by_who == "agent")
            res = w.decide(
                args.project,
                args.summary,
                args.quote,
                by_agent=by_ag,
                title=args.title,
                topic=args.topic,
                replaces=_split_csv(args.replaces),
                corrects=_split_csv(args.corrects),
                depends=_split_csv(args.depends),
                evidence=args.evidence,
                reopen_when=args.reopen_when,
                keywords=_split_csv(args.keywords),
                git_id=args.git_id,
                sequential_id=args.sequential_id,
                space=args.space,
            )

            def fmt_dec(r: dict[str, Any]) -> str:
                out = [f"Recorded {r['id']} in {r['path']}:\n{r['entry']}"]
                if r["impacted"]:
                    out.append("Active dependents to verify:")
                    for imp in r["impacted"][:10]:
                        out.append(f"  - {imp['id']}: {imp['title']}")
                if r["related"]:
                    out.append("Related active decisions:")
                    for rel in r["related"]:
                        out.append(f"  - {rel['id']}: {rel['title']}")
                return "\n".join(out)

            _emit(res, as_json=args.json, formatter=fmt_dec)
            return 0

        if act == "reject":
            res = w.reject(args.project, args.proposal, args.reason, reopen_when=args.reopen_when, space=args.space)
            _emit(res, as_json=args.json, formatter=lambda r: f"Recorded rejection in {r['path']}:\n{r['entry']}")
            return 0

        if act == "retract":
            res = w.retract(args.project, args.decision_id, args.reason, space=args.space)
            _emit(res, as_json=args.json, formatter=lambda r: f"Retracted {r['id']} -> {r['path']}")
            return 0

        if act == "done":
            res = w.done(args.project, args.number, space=args.space)
            _emit(res, as_json=args.json, formatter=lambda r: f"Moved open-work #{args.number} to {r['log']}")
            return 0

        if act == "log":
            res = w.log(args.project, args.title, args.lines, space=args.space)
            _emit(res, as_json=args.json, formatter=lambda r: f"Recorded log in {r['path']}:\n{r['entry']}")
            return 0

        if act == "incident":
            lines = list(args.lines or ())
            path_like = next((x for x in lines if args.on and _looks_like_path(x)), "")
            if path_like:
                raise ConfigError(
                    f"{path_like!r} looks like a path: repeat `--on` for each path (`--on A --on B`), "
                    "and write a body line as a sentence"
                )
            if args.affects:
                lines.append(f"Affects: {args.affects}")
            res = w.incident(
                args.project,
                args.title,
                lines,
                rule=args.rule,
                on=args.on,
                minor=args.minor,
                space=args.space,
            )
            _emit(res, as_json=args.json, formatter=lambda r: f"Recorded incident in {r['path']}:\n{r['entry']}")
            return 0

        if act == "note":
            body = sys.stdin.read() if args.body == "-" else args.body
            res = w.note(args.kind, args.title, body, project=args.project, on=args.on, space=args.space)
            _emit(res, as_json=args.json, formatter=lambda r: f"Created {r['id']} -> {r['path']}")
            return 0

        if act == "shelf":
            res = w.record_shelf(
                args.file,
                doc_type=args.doc_type,
                title=args.title,
                slug=args.slug,
                summary=args.summary,
                external_only=args.external_only,
                space=args.space,
            )
            _emit(
                res,
                as_json=args.json,
                formatter=lambda r: f"{r['action']} [{r['type']}] {r['id']} -> {r['summary_path']}"
                + "".join(f"\n{n}" for n in r["notes"])
                + "".join(f"\nWARN: {w}" for w in r["warnings"]),
            )
            return 0

    return 0
