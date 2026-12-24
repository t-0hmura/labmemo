"""The labmemo command line: what an agent calls from its shell, the hook's entry, and the owner's `review`."""

import collections
import json
import os
import sys

from .i18n import set_language, tx
from . import CONSOLE_SCRIPT, __version__
from .words import load_words
from .core import DEFAULT_CONFIG, Memory, MemoryError_, expand, load_config, read_config
from .store import REVIEW_STATES, StoreError, chmod_if_owner, is_shared_dir, makedirs_shared, sha


def _print(obj, as_json, words):
    from . import premises
    if as_json:
        print(json.dumps(obj, ensure_ascii=False, indent=1))
        return
    for r in obj.get("results", obj.get("records", [])):
        print("%s  [%s/%s]%s %s" % (r["id"], r["kind"], r["status"], words.choice_tag(r.get("by")) + premises.tag(words, r.get("check"), r.get("challenge")),
                                    r["title"]))
        print("    %s" % r.get("snippet", r.get("text", "")[:300]).replace("\n", " "))
        print("    %s%s" % (r["source"], ("  (" + r["why"] + ")") if r.get("why") else ""))
    for k in ("total", "next_cursor", "note", "searched_before", "missing", "truncated"):
        if k in obj:
            print(tx("%s: %s") % (tx(k), obj[k]))


def _new_config(store="~/.labmemo", language="en"):
    return {"store": store, "keywords": os.path.join(store, "keywords.tsv"),
            "language": language, "sources": []}


def cmd_init(a):
    path = expand(a.config or os.environ.get("LABMEMO_CONFIG") or DEFAULT_CONFIG)
    cfg = _new_config(a.store, a.language)
    kept = []
    if os.path.exists(path):
        if not a.force:
            print(tx("labmemo: %s exists (use --force to overwrite)") % path, file=sys.stderr)
            return 2
        try:
            previous, _ = read_config(path)
        except (OSError, ValueError):
            previous = {}  # --force also replaces an unreadable or invalid config
        for key in ("sources", "exclude_paths", "sessions", "spaces", "space", "user"):
            if key in previous:
                cfg[key] = previous[key]
                kept.append(key)
    if a.harness:
        source = {"type": "harness", "home": a.harness}
        if not isinstance(cfg["sources"], list):
            cfg["sources"] = []
            kept.remove("sources")
        if source not in cfg["sources"]:
            cfg["sources"].append(source)
    set_language(a.language)                  # from here on, the language of the config being written
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    store = expand(a.store, os.path.dirname(path))
    os.makedirs(store, exist_ok=True)
    print(tx("labmemo: wrote %s (store %s)") % (path, store))
    if kept:
        print(tx("labmemo: kept config keys %s") % ", ".join(kept))
    return 0


def _sources_end(text):
    """The offset of the "]" that closes the config's "sources" list, or None."""
    depth, key, inside, i = 0, None, False, 0
    try:
        while i < len(text):
            c = text[i]
            if c == '"':
                j = i + 1
                while text[j] != '"':
                    j += 2 if text[j] == "\\" else 1
                if depth == 1 and text[j + 1:].lstrip().startswith(":"):
                    key = json.loads(text[i:j + 1])
                i = j
            elif c in "[{":
                depth += 1
                inside = inside or (depth == 2 and c == "[" and key == "sources")
            elif c in "]}":
                if inside and depth == 2:
                    return i
                depth -= 1
            i += 1
    except (IndexError, ValueError):
        pass
    return None


def _with_source(text, cfg, entry):
    """The config's text with ``entry`` as the last line of "sources".  The rest stays as its owner wrote it;
    a config whose list cannot be found is written anew."""
    want = dict(cfg, sources=list(cfg.get("sources") or []) + [entry])
    end = _sources_end(text) if text else None
    if end is not None:
        head = text[:end].rstrip()
        indent = head[head.rfind("\n") + 1:]
        indent = indent[:len(indent) - len(indent.lstrip())]
        line = json.dumps(entry, ensure_ascii=False)
        if head.endswith("["):
            new = "%s\n%s  %s\n%s%s" % (head, indent, line, indent, text[end:])
        else:
            new = "%s,\n%s%s%s" % (head, indent, line, text[len(head):])
        try:
            if json.loads(new) == want:
                return new
        except ValueError:
            pass
    return json.dumps(want, ensure_ascii=False, indent=2) + "\n"


def cmd_add(a):
    """Register a project and create any missing AGENTS.md, DECISIONS.md and LOG.md files."""
    import re
    try:
        from . import spaces
        cfg, path = read_config(a.config)
        space = spaces.pick(cfg, path, a.space, expand(a.dir))
        m = Memory(*load_config(a.config, a.space, expand(a.dir)))
        if space:                                        # a directory of a space is registered in the space's own file
            cfg, path = read_config(space["config"])
            if not spaces.under(expand(a.dir), space["root"]):
                raise ValueError(tx("%s is outside the space %s (%s)") % (expand(a.dir), space["name"], space["root"]))
        text = open(path, encoding="utf-8").read() if os.path.isfile(path) else ""
        if not text:                                     # no config yet: start from what `init` writes
            cfg = _new_config()
            m = Memory(cfg, path)
        known = m._projects()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(tx("labmemo: %s") % e, file=sys.stderr)
        return 2
    root = expand(a.dir)
    if not os.path.isdir(root):
        print(tx("labmemo: %s is not a directory") % root, file=sys.stderr)
        return 2
    name = a.name or os.path.basename(os.path.realpath(root))
    if not re.fullmatch(r"[\w.-]+", name):
        print(tx("labmemo: the name %r has characters other than letters, digits, '.', '_' and '-'; give one with --name") % name,
              file=sys.stderr)
        return 2
    same = next((n for n, p in known.items() if os.path.realpath(p["root"]) == os.path.realpath(root)), None)
    if same:
        name = same
        print(tx("labmemo: %s is already registered as %s") % (root, name))
    else:
        taken = next((n for n, p in known.items() if name == n or name in p["aliases"]), None)
        if taken:
            print(tx("labmemo: the name %s is taken by %s; give another with --name") % (name, known[taken]["root"]), file=sys.stderr)
            return 2
        shared = os.path.relpath(os.path.realpath(root), os.path.realpath(os.path.dirname(path))) if space else root
        entry = {"type": "project", "name": name, "root": shared}     # relative in a file that others use elsewhere
        if a.aliases:
            entry["aliases"] = a.aliases
        if a.domains:
            entry["domains"] = a.domains
        shared_cfg = bool(space) or is_shared_dir(os.path.dirname(path))
        makedirs_shared(os.path.dirname(path), shared_cfg)
        tmp = "%s.tmp.%d" % (path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(_with_source(text, cfg, entry))
        if shared_cfg:
            chmod_if_owner(tmp, 0o664)
        os.replace(tmp, path)
        makedirs_shared(m.store.root, m.store.shared)
        print(tx("labmemo: registered %s as %s in %s") % (root, name, path))
    v = m.words
    rd = os.path.join(expand(cfg["records_dir"], m.base), name) if cfg.get("records_dir") else root
    shared_proj = bool(space) or is_shared_dir(rd)
    makedirs_shared(rd, shared_proj)
    for fname, body in (("DECISIONS.md", "# %s — %s\n\n## %s\n" % (name, v.decision_heading, v.decision_heading)),
                        ("LOG.md", "# %s — %s\n" % (name, v.log_title))):
        f = os.path.join(rd, fname)
        if os.path.lexists(f):
            print(tx("labmemo: kept %s") % f)
            continue
        with open(f, "x", encoding="utf-8") as w:
            w.write(body)
        if shared_proj:
            chmod_if_owner(f, 0o664)
        print(tx("labmemo: wrote %s") % f)
    track = os.path.join(root, "AGENTS.md")
    try:
        with open(track, "x", encoding="utf-8") as w:
            w.write("# %s\n" % name)
            for heading, placeholder in (
                (v.track_purpose, tx("Describe the project's goal and conclusions.")),
                (v.track_state, tx("Summarize the current state of the project.")),
                (v.track_todo, tx("List the next steps.")),
                (v.track_constraints, tx("List project-specific constraints using S1, S2, and so on.")),
            ):
                w.write("\n## %s\n\n%s\n" % (heading, placeholder))
    except FileExistsError:
        pass
    else:
        if bool(space) or is_shared_dir(root):
            chmod_if_owner(track, 0o664)
        print(tx("labmemo: wrote %s") % track)
    return 0


def cmd_check(m, a):
    from . import checks

    m.refresh()
    by = collections.Counter((r["project"] or r["scope"], r["kind"]) for r in m.records.values())
    from . import spaces
    problems = checks.project_layout(m) + checks.hook_state(m)
    problems += [m.words.space_ignored % (m.config_path, what) for what in spaces.info(m).get("ignored") or []]
    for rid, r in m.records.items():
        for key in ("replaced_by", "supersedes"):
            target = r.get("links", {}).get(key)
            if target and target not in m.records:
                problems.append(tx("%s: %s %s is not a known record") % (rid, key, target))
        if r["status"] == "needs-review":
            problems.append(tx("%s: changed since the owner's review; review it again") % rid)
    problems += m.problems
    if getattr(a, "records", False):
        from . import refs
        problems += checks.records(m) + refs.check(m) + refs.obsolete(m)
    for rid in m.store.reviews():
        if rid not in m.records:
            problems.append(tx("reviews.md: %s is not a known record") % rid)
    if m.config_path and not os.path.isfile(m.config_path):
        problems.insert(0, tx("missing config file %s: create it with `labmemo init`") % m.config_path)
    elif not m.projects:
        problems.insert(0, tx("no project configured: register one with `labmemo add DIR`"))
    out = {"config": m.config_path, "projects": len(m.projects), "records": len(m.records),
           "by_project_and_kind": {"%s/%s" % k: v for k, v in sorted(by.items())}, "problems": problems}
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print(tx("config %s: %d projects, %d records") % (out["config"], out["projects"], out["records"]))
        print(checks.hook_line(m))
        for line in problems:
            print(tx("problem: ") + line)
        if not problems:
            print(tx("no problems"))
    return 1 if problems else 0


def cmd_review(m, a):
    m.refresh()
    r = m.records.get(a.id)
    if r is None or not r.get("store"):
        print(tx("labmemo: %s is not a record of the store (only store records are reviewed)") % a.id, file=sys.stderr)
        return 2
    scope = a.scope or ("project" if r["project"] else "global")
    if scope.startswith("project:"):
        try:
            scope = "project:" + m.resolve(scope[8:])
        except MemoryError_ as e:
            print(tx("labmemo: %s") % e, file=sys.stderr)
            return 2
    elif scope.startswith("domain:"):
        known = sorted({d for p in m.projects.values() for d in p["domains"]})
        if scope[7:] not in known:
            print(tx("labmemo: unknown domain %r (known: %s)") % (scope[7:], ", ".join(known)), file=sys.stderr)
            return 2
    try:
        line = m.store.review(a.id, a.state, scope, sha(r["title"] + "\n" + r["text"]), a.note)
    except StoreError as e:
        print(tx("labmemo: %s") % e, file=sys.stderr)
        return 2
    print(line)
    return 0


def cmd_precheck(m, a):
    """Each path's recorded attempts and the incidents that name it, and the rules of the incidents for it (or a
    directory above it), newest first (a path with none says so)."""
    import sqlite3
    from . import hook, selector, sources
    from .index import RefIndex
    ix = RefIndex(m)
    try:
        m._load_hidden()
        m.projects = m._projects(strict=True)
        if ix.refresh() is None:
            raise MemoryError_(m.words.precheck_unavailable % ix.path)
        # An unchanged log can still have become unreadable since the last refresh.
        for (path,) in ix.db.execute("SELECT path FROM src WHERE label LIKE 'fails:%'"):
            with open(path, "rb") as log:
                log.read(1)
    except (OSError, sqlite3.Error, UnicodeError) as e:
        raise MemoryError_(m.words.precheck_unavailable % e) from e
    v, out, rules = m.words, {}, {}
    stop = selector.shared_dirs(hook.Hook(m, "claude"))
    for path in a.paths:
        full = os.path.abspath(os.path.expanduser(path))
        out[full] = [{"project": p, "kind": k, "outcome": o, "date": d, "what": w, "id": i, "source": "%s:%d" % (f, n)}
                     for p, k, o, d, w, i, f, n in ix.failures(full)]
        rules[full] = [{"project": p, "kind": "rule", "date": d, "rule": r, "on": t, "id": i, "source": "%s:%d" % (f, n)}
                       for r, t, i, p, d, f, n in ix.rules_at([full], stop)]
    if a.json:
        print(json.dumps({k: rules[k] + out[k] for k in out}, ensure_ascii=False, indent=1))
        return 0
    for full, rows in out.items():
        if not rows and not rules[full]:
            print(v.precheck_none % full)
            continue
        print(full)
        for r in rules[full]:
            print(v.precheck_rule % (r["date"], r["rule"], r["id"]))
        for r in rows:
            what = v.attempt_outcomes[r["outcome"]] if r["kind"] == "attempt" else "incident"
            bare = r["outcome"] == "worked" and not sources.CHECKED.search(r["what"])
            print(v.precheck_line % (r["date"], what, r["what"] + (v.attempt_reported if bare else ""), r["id"]))
    return 0


def cmd_eval_scenes(m, a):
    """Per scene row with an operation and a step: the operations in the replayed transcripts, how many came after the
    step, and examples of those that did not (comply.py). A report: the exit code is 0."""
    from . import comply
    rows, read, problems = comply.evaluate(m, a.scenes or None, a.codex, a.days, a.examples)
    for e in problems:
        print(tx("labmemo: %s") % e, file=sys.stderr)
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    else:
        print("\n".join(comply.lines(rows, read, m.words)))
    return 0


def cmd_eval(m, a):
    """Cases: [{"query", "projects"?, "expect": [ids]}]. An empty expect list is a negative case (nothing should
    match among the first k). Prints hits@k for positive cases and false alarms for negative ones."""
    if a.scenes is not None:
        return cmd_eval_scenes(m, a)
    with open(a.cases, encoding="utf-8") as f:
        cases = json.load(f)
    pos = neg = hit = alarm = 0
    rows = []
    for c in cases:
        res = m.search(c["query"], c.get("projects"), c.get("kinds"), c.get("statuses"), limit=a.k)
        got = [r["id"] for r in res["results"]]
        if c.get("expect"):
            pos += 1
            ok = any(e in got for e in c["expect"])
            hit += ok
            rows.append(("HIT " if ok else "MISS", c["query"], got[:3]))
        else:
            neg += 1
            bad = bool(got) if not c.get("allow") else any(g not in c["allow"] for g in got)
            alarm += bad
            rows.append(("ALARM" if bad else "QUIET", c["query"], got[:3]))
    out = {"k": a.k, "positive": pos, "hits": hit, "negative": neg, "false_alarms": alarm}
    if a.json:
        out["cases"] = rows
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        for mark, q, got in rows:
            print("%-5s %s -> %s" % (mark, q, ", ".join(got) or "(nothing)"))
        print(tx("hits@%d %d/%d, false alarms %d/%d") % (a.k, hit, pos, alarm, neg))
    return 1 if a.strict and (hit < pos or alarm) else 0


def _modules():
    """The modules that add subcommands of their own (each has COMMANDS, register(subparsers) and run(memory, args))."""
    from . import fulltext, hook, judge, nightly, refs, spaces, users, visualize, writer
    return [writer, hook, refs, fulltext, nightly, judge, visualize, users, spaces]


def _language(argv):
    """The configured language, read before the parser is built so that the help and argparse's messages are in it."""
    import argparse
    config_arg = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
    config_arg.add_argument("--config")
    config_arg.add_argument("--space")
    try:
        known = config_arg.parse_known_args(argv)[0]
        cfg, _ = load_config(known.config, known.space or os.environ.get("LABMEMO_SPACE"), os.getcwd())
        return load_words(cfg).language
    except (OSError, ValueError, argparse.ArgumentError):
        return "en"


def _fast_hook(argv):
    """Fast path for client hook calls (`[--config PATH] hook claude|codex|agy`), skipping unrelated CLI imports and
    full parser construction on every prompt and tool event."""
    cfg, i, n = None, 0, len(argv)
    while i < n:
        arg = argv[i]
        if arg == "--config" and i + 1 < n:
            cfg, i = argv[i + 1], i + 2
        elif arg.startswith("--config="):
            cfg, i = arg[9:], i + 1
        else:
            break
    if i + 2 == n and argv[i] == "hook" and argv[i + 1] in ("claude", "codex", "agy"):
        from . import hook
        return hook.main(argv[i + 1], cfg)
    return None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    fast = _fast_hook(argv)
    if fast is not None:
        return fast
    import argparse
    from .store import REVIEW_STATES
    language = _language(argv)
    set_language(language)
    p = argparse.ArgumentParser(prog=CONSOLE_SCRIPT, description=tx("Decisions, rules and know-how across projects, for coding agents."))
    p.add_argument("--config", help=tx("config file (default $LABMEMO_CONFIG or %s)") % DEFAULT_CONFIG)
    p.add_argument("--space", default=os.environ.get("LABMEMO_SPACE") or None,
                   help=tx("the set of records to use (default: the one of the working directory; see labmemo space)"))
    p.add_argument("--version", action="version", version="labmemo " + __version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init", help=tx("write a config file"))
    s.add_argument("--store", default="~/.labmemo", help=tx("where new records go (default ~/.labmemo)"))
    s.add_argument("--harness", help=tx("read an existing harness (its desk/projects.tsv, tracks, decisions, logs)"))
    s.add_argument("--language", choices=("en", "ja"), default="en", help=tx("the language of the records, the output and the help (default en)"))
    s.add_argument("--force", action="store_true",
                   help=tx("overwrite the config and keep sources, exclude_paths and sessions"))
    s = sub.add_parser("search", help=tx("search records"))
    s.add_argument("query")
    s.add_argument("-p", "--project", action="append", dest="projects")
    s.add_argument("-k", "--kind", action="append", dest="kinds")
    s.add_argument("-s", "--status", action="append", dest="statuses")
    s.add_argument("-n", "--limit", type=int, default=10)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("recall", help=tx("what applies to the work at hand in a project"))
    s.add_argument("project")
    s.add_argument("--task", default="")
    s.add_argument("--command", default="")
    s.add_argument("--path")
    s.add_argument("--json", action="store_true", help=tx("the same as JSON"))
    s = sub.add_parser("note", help=tx("write know-how, a rule proposal or a note into the store"))
    s.add_argument("kind", choices=("knowhow", "rule", "note"))
    s.add_argument("title")
    s.add_argument("--project", default="")
    s.add_argument("--body", default="", help=tx("the text; '-' reads it from standard input"))
    s.add_argument("--conditions", default="", help=tx("when it applies, and when not"))
    s.add_argument("--source", action="append", dest="sources", help=tx("an id or a path this record rests on"))
    s.add_argument("--supersedes", default="", help=tx("the id of a store record this one corrects"))
    s.add_argument("--key", default="", help=tx("a retry with the same key returns what the first call wrote"))
    s = sub.add_parser("read", help=tx("read records by id"))
    s.add_argument("ids", nargs="+")
    s.add_argument("--history", action="store_true")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("review", help=tx("(owner) set the stage of a store record: %s") % ", ".join(REVIEW_STATES))
    s.add_argument("id")
    s.add_argument("state", choices=REVIEW_STATES)
    s.add_argument("--scope", help=tx("project, domain:<name> or global (default: the record's own)"))
    s.add_argument("--note", default="")
    s = sub.add_parser("check", help=tx("counts and problems (missing roots, broken links, records to review again)"))
    s.add_argument("--json", action="store_true")
    s.add_argument("--records", action="store_true", help=load_words({"language": language}).check_records_help)
    s = sub.add_parser("statements", help=tx("list, archive or delete the hook's saved statements"))
    s.add_argument("--older-than", type=int, metavar="DAYS", default=30, help=tx("file age in days (default 30; 0 selects all)"))
    action = s.add_mutually_exclusive_group()
    action.add_argument("--archive", action="store_true", help=tx("archive the selected statement files"))
    action.add_argument("--delete", action="store_true", help=tx("remove the selected statement files"))
    s = sub.add_parser("reconcile", help=tx("list project records to check against their sources"))
    s.add_argument("project", nargs="?", help=tx("project to check (default: all configured projects)"))
    s.add_argument("--limit", type=int, help=tx("maximum records to list"))
    s.add_argument("--json", action="store_true")
    modules = _modules()
    for mod in modules:
        mod.register(sub)
    from . import setup
    setup.register(sub)
    s = sub.add_parser("add", help=tx("register a directory as a project (a config entry, DECISIONS.md and LOG.md)"))
    s.add_argument("dir", nargs="?", default=".", help=tx("the project's directory (default: the working directory)"))
    s.add_argument("--name", help=tx("the project's name (default: the directory's name)"))
    s.add_argument("--alias", action="append", dest="aliases", metavar="ALIAS", help=tx("another name the project goes by (repeatable)"))
    s.add_argument("--domain", action="append", dest="domains", metavar="DOMAIN", help=tx("a domain whose shared rules apply (repeatable)"))
    s = sub.add_parser("precheck", help=tx("the failed, partial and worked attempts and the incidents recorded on files"))
    s.add_argument("paths", nargs="+")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("eval", help=tx("hits@k and false alarms of a JSON list of search cases; with --scenes, how often the step of each scene came before its operation"))
    s.add_argument("cases", nargs="?")
    s.add_argument("-k", type=int, default=5)
    s.add_argument("--strict", action="store_true", help=tx("exit with 1 when a case misses or raises a false alarm, to stop a change in CI"))
    s.add_argument("--json", action="store_true")
    s.add_argument("--scenes", nargs="*", metavar="FILE", help=tx("replay these transcripts (default: those of the last --days days) and count, per scene row, the operations that came after its step"))
    s.add_argument("--days", type=int, default=7, help=tx("with --scenes: the days of transcripts to read (default 7)"))
    s.add_argument("--codex", action="store_true", help=tx("with --scenes: read the Codex rollouts instead of the Claude Code transcripts"))
    s.add_argument("--examples", type=int, default=3, help=tx("with --scenes: operations without the step to list per row (default 3)"))
    a = p.parse_args(argv)
    if a.cmd == "eval" and (a.cases is None) == (a.scenes is None):
        p.error(tx("eval needs a cases file or --scenes, not both"))
    if a.cmd == "eval" and (a.days <= 0 or a.examples <= 0):
        p.error(tx("eval --days and --examples must be positive"))
    if a.cmd == "statements" and a.older_than < 0:
        p.error(tx("--older-than must be non-negative"))
    if a.cmd == "reconcile" and a.limit is not None and a.limit < 0:
        p.error(tx("reconcile --limit must be non-negative"))
    if a.cmd == "init":
        return cmd_init(a)
    if a.cmd == "add":
        return cmd_add(a)
    if a.cmd == "setup":
        return setup.run(a)
    if a.cmd in ("hook", "brief"):                       # fail-open: never stop the client over a bad config
        from . import hook
        if a.cmd == "hook":
            if a.dry_run and a.prompt is None:
                p.error(tx("hook --dry-run requires --prompt"))
            if not a.dry_run and any(x is not None for x in (a.prompt, a.cwd, a.tool_command)):
                p.error(tx("hook --prompt, --cwd and --tool-command require --dry-run"))
        return hook.run(a.config, a)
    try:
        cfg, path = load_config(a.config, a.space, os.getcwd())
        m = Memory(cfg, path)
    except (OSError, ValueError) as e:
        print(tx("labmemo: %s") % e, file=sys.stderr)
        return 2
    try:
        return _run(m, a, modules)
    finally:
        from .index import close_opened
        close_opened()


def _run(m, a, modules):
    """The commands that read the records, with the memory they share."""
    from .spaces import SpaceError
    for mod in modules:
        if a.cmd in mod.COMMANDS:
            try:
                return mod.run(m, a)
            except SpaceError as e:
                print(tx("labmemo: %s") % e, file=sys.stderr)
                return 2
    try:
        if a.cmd == "search":
            found = m.search(a.query, a.projects, a.kinds, a.statuses, a.limit)
            if not found["total"] and a.query.strip() and not a.statuses:
                from . import checks, misses
                again = misses.note(m, a.query, [m.resolve(p) for p in a.projects or []], a.kinds, checks.local_today(m))
                if again:
                    found["searched_before"] = again
            _print(found, a.json, m.words)
        elif a.cmd == "recall":                          # the text and the JSON hold the same records
            from . import hook, selector
            hk = hook.Hook(m, "claude")
            selector.index(hk).refresh()
            if a.json:
                print(json.dumps(selector.recall_data(hk, a.project, a.task, a.command, a.path or ""),
                                 ensure_ascii=False, indent=1))
            else:
                print(selector.recall(hk, a.project, a.task, a.command, a.path or ""))
        elif a.cmd == "note":
            from . import spaces, verify
            body = sys.stdin.read() if a.body == "-" else a.body
            found = verify.credential("\n".join([a.title, body, a.conditions] + (a.sources or [])), m.config)
            if found:
                raise MemoryError_(m.words.credential_refused % found)
            other = spaces.foreign(m, "\n".join([a.title, body, a.conditions] + (a.sources or [])))
            if other:
                raise MemoryError_(m.words.space_refused % other)
            print(json.dumps(m.record_from(dict(vars(a), body=body)), ensure_ascii=False, indent=1))
        elif a.cmd == "read":
            from . import premises
            out = m.read(a.ids, a.history, full=True)
            if a.json:
                print(json.dumps(out, ensure_ascii=False, indent=1))
            else:
                for r in out["records"]:
                    tag = m.words.choice_tag(r.get("by")) + premises.tag(m.words, r.get("check"), r.get("challenge"))
                    print(tx("%s  [%s/%s]%s %s\n%s\n%s  revision %s\n") % (r["id"], r["kind"], r["status"], tag, r["title"],
                                                                       r["text"], r["source"], r["revision"]))
                for k in ("note", "truncated"):
                    if k in out:
                        print(tx("%s: %s") % (tx(k), out[k]))
        elif a.cmd == "review":
            return cmd_review(m, a)
        elif a.cmd == "check":
            return cmd_check(m, a)
        elif a.cmd == "statements":
            from . import ledger
            return ledger.manage(m, a.older_than, a.delete, archive=a.archive)
        elif a.cmd == "reconcile":
            from . import checks
            limit = checks.RECONCILE_LIMIT if a.limit is None else a.limit
            try:
                rows = checks.reconcile(m, a.project, limit)
            except OSError as e:
                print(tx("labmemo reconcile: %s") % e, file=sys.stderr)
                return 2
            if a.json:
                print(json.dumps(rows, ensure_ascii=False, indent=1))
            else:
                for row in rows:
                    print("%s\t%s\t%s\t%s" % (row["id"], row["date"] or m.words.date_unrecorded,
                                                m.words.list_separator.join(row["reasons"]), row["source"]))
        elif a.cmd == "eval":
            return cmd_eval(m, a)
        elif a.cmd == "precheck":
            return cmd_precheck(m, a)
    except MemoryError_ as e:
        print(tx("labmemo: %s") % e, file=sys.stderr)
        return 1
    return 0
