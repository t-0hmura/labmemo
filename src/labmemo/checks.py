"""Project layout checks and the additional record checks for `labmemo check --records`.

The additional checks cover log references, duplicate rules, decision index size, incident sections and incident reviews.
"""

import datetime
import glob
import os
import re
import stat
import tomllib

from . import sources, writer
from .core import expand
from .words import JA
from .i18n import tx

SIZE_MAX = 16 * 1024
CLAUDE_TRACK_MAX_LINES = 200
CODEX_PROJECT_DOC_MAX_BYTES = 32 * 1024
SWEEP_TODO = JA.sweep_todo      # what the review asks for
INCIDENT_SINCE = None          # incidents before this date need no line saying where else they matter (optional)
HEAD = re.compile(r"^## (\d{4}-\d{2}-\d{2})\s+(.*)$")
RECONCILE_LIMIT = 20
RECONCILE_AGE_DAYS = 180
ITEM_DATE = re.compile(r"^(?:[-*] |\d+\. )\[?(\d{4}-\d{2}-\d{2})(?=$|[\s\]:：·(（])")


def jst_today():
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=9)).date()


def local_today(m):
    """Today in the configured timezone (the one the written lines use)."""
    from .writer import _tz
    tz = _tz(m)
    return (datetime.datetime.now(tz) if tz else datetime.datetime.now()).date()


def _record_day(text):
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


def _reconcile_items(track, records, v):
    """Bring back the originals of active items, including prose shortened to fit the track."""
    lines = sources.read_lines(track) or []
    mark = re.compile(v.archive_mark_pattern() + r"\s*$")
    items, linked = [], set()
    for record in records.values():
        source = record["source"]
        if source["path"] != track or record["kind"] not in ("state", "todo"):
            continue
        spans = []
        if record["title"].startswith((v.track_state, v.track_todo)):
            spans = writer.track_items(lines, source["line"], source["end_line"])
        unlisted = set(range(source["line"], source["end_line"]))
        for start, end in spans:
            unlisted.difference_update(range(start, end))
        prose = {i for i in unlisted if mark.search(lines[i])}
        spans.extend((i, i + 1) for i in sorted(prose))
        unlisted -= prose
        if not spans:
            continue
        for start, end in spans:
            found = mark.search(lines[start])
            archive = records.get("%s:A%s" % (record["project"], found.group(1))) if found else None
            text = "\n".join(lines[start:end])
            date = ITEM_DATE.match(lines[start])
            item = dict(record, text=text, source={"path": track, "line": start + 1})
            if archive:
                linked.add(archive["id"])
                item["id"] = archive["id"]
                item["text"] += "\n" + archive["text"]
                date = date or ITEM_DATE.match(archive["text"])
            item["date"] = date.group(1) if date else archive["date"] if archive else ""
            items.append(item)
        # Keep any prose between the items eligible for the broken-path check.
        items.append(dict(record, text="\n".join(lines[i] for i in sorted(unlisted))))
        linked.add(record["id"])
    return items + [r for r in records.values() if r["id"] not in linked]


def _modified_after(target, roots, day, tz):
    real = os.path.realpath(target)
    if not any(os.path.commonpath((real, root)) == root for root in roots):
        return False
    try:
        info = os.stat(real)
        return stat.S_ISREG(info.st_mode) and datetime.datetime.fromtimestamp(info.st_mtime, tz).date() > day
    except (OSError, OverflowError, ValueError):
        return False


def reconcile(m, project=None, limit=RECONCILE_LIMIT, today=None):
    """Read project records without refreshing the on-disk cache."""
    from . import refs

    m._load_hidden()
    m.projects = m._projects()
    projects = [m.resolve(project)] if project is not None else sorted(m.projects)
    v = m.words
    today = today or local_today(m)
    tz = writer._tz(m)
    roots = {os.path.realpath(p) for p in [os.path.expanduser("~"), *_homes(m)] +
             [p[key] for p in m.projects.values() for key in ("root", "records")]}
    ctx = refs.Ctx(m)
    scope, runtime = refs.check_scope(ctx)
    rows = []
    for name in projects:
        info = m.projects[name]
        records = {}
        for path, label, reader in m._project_files(name, info):
            if label.split(":")[0] not in ("log", "dated") and not m._excluded(path):
                for record in reader(path):
                    if "id" in record:
                        records.setdefault(record["id"], record)
        active = {r["id"] for r in refs.active_decisions(m, name, records.values())}
        track = os.path.join(info["root"], "AGENTS.md")
        items = _reconcile_items(track, records, v) if not m._excluded(track) else records.values()
        for record in items:
            source = record["source"]
            day = _record_day(record["date"])
            kind = record["kind"]
            rid = record["id"]
            if record["status"] != "active" or not (rid in active or kind in ("constraint", "state", "todo")):
                continue                                    # logs, dated notes and replaced decisions are history
            missing, targets = set(), set()
            for _, line, fence in refs.numbered(source["path"], record["text"]):
                paths = [(p, how) for p, how in refs.refs_in(ctx, source["path"], line, {}, fence) if not ctx.hidden(p)]
                missing.update(refs.broken_paths(paths, line, scope, runtime))
                targets.update(p for p, _ in paths)
            newer = [p for p in sorted(targets - missing) if day and _modified_after(p, roots, day, tz)]
            overdue = bool(day and rid in active and (today - day).days > RECONCILE_AGE_DAYS)
            reasons = [v.reconcile_missing % p for p in sorted(missing)] + [v.reconcile_newer % p for p in newer]
            if overdue:
                reasons.append(v.reconcile_overdue % RECONCILE_AGE_DAYS)
            if reasons:
                rank = (not missing, not newer, not overdue, day or datetime.date.max, rid, source["line"])
                rows.append((rank, {"id": rid, "date": day.isoformat() if day else None, "reasons": reasons,
                                    "source": "%s:%d" % (source["path"], source["line"])}))
    rows.sort(key=lambda x: x[0])
    return [row for _, row in rows[:limit]]


def _read(path):
    lines = sources.read_lines(path)
    return "\n".join(lines) if lines is not None else ""


def _homes(m):
    return [expand(s.get("home", "~/harness"), m.base) for s in m.config.get("sources", []) if s.get("type") == "harness"]


def _core(m):
    """The always-on rules: a harness's AGENTS.md, or the config's core_rules."""
    paths = [os.path.join(h, "AGENTS.md") for h in _homes(m)]
    if m.config.get("core_rules"):
        paths.append(expand(m.config["core_rules"], m.base))
    for cp in m.config.get("_extra_core_rules") or ():
        paths.append(expand(cp, m.base))
    return "\n".join(_read(p) for p in paths if not m._excluded(p))


def _shelves(m):
    out = [os.path.join(h, "bookshelf") for h in _homes(m)]
    out += [expand(s["root"], m.base) for s in m.config.get("sources", [])
            if s.get("type") == "bookshelf" and not s.get("readonly")]
    return out


def codex_limit():
    try:
        with open(os.path.expanduser("~/.codex/config.toml"), "rb") as f:
            value = tomllib.load(f).get("project_doc_max_bytes", CODEX_PROJECT_DOC_MAX_BYTES)
        return value if type(value) is int and value >= 0 else None
    except FileNotFoundError:
        return CODEX_PROJECT_DOC_MAX_BYTES
    except (OSError, ValueError):
        return None


def project_layout(m):
    """Check the files and headings needed for a configured project."""
    v = m.words
    out = []
    limit = codex_limit()
    if limit is None:
        out.append(v.track_codex_config)
    for name, project in sorted(m.projects.items()):
        root = project["root"]
        if not os.path.isdir(root):
            out.append(tx("project %s: root %s does not exist") % (name, root))
            continue
        for filename in ("AGENTS.md", "DECISIONS.md", "LOG.md"):
            path = os.path.join(root if filename == "AGENTS.md" else project["records"], filename)
            if m._excluded(path):
                continue
            if not os.path.isfile(path):
                out.append(v.project_file_missing % path)
                continue
            if filename == "AGENTS.md":
                out.extend(track_checks(m, path, limit))
            if filename != "DECISIONS.md":
                continue
            try:
                text = writer.read(path)
            except (OSError, UnicodeError):
                text = None
            if text is None:
                out.append("%s: %s" % (path, v.cannot_open))
                continue
            lines = text.split("\n")
            # An explicit topic must survive the writer's single-line argument normalization.
            if not any(heading.startswith(v.decision_heading) or (heading and writer.one_line(heading) == heading)
                       for heading, _ in writer.decision_sections(lines)):
                heading_pattern = re.compile(r"^#{1,6} +%s" % re.escape(v.decision_heading))
                line = next((i for i, text in enumerate(lines, 1) if heading_pattern.match(text)), 1)
                out.append(v.decision_heading_missing % (v.decision_heading, "%s:%d" % (path, line)))
    return out


HOOK_SILENT_DAYS = 14             # a hook that has not run for this long is reported


def hook_line(m):
    """One line on the hooks for the output of `labmemo check`: a hook never stops a client, so a person
    cannot tell from the client whether it ran."""
    from . import hook
    got = hook.health(m)
    if got.get("ok_at"):
        return tx("hook: last ran %s (%s)") % (got["ok_at"], got.get("ok_event") or "?")
    return tx("hook: no record yet (it is written the next time a client runs it)")


def hook_state(m, now=None):
    """What the hooks last recorded: [] when they are working. A hook never stops a client, so a person needs this."""
    from . import hook
    got, out = hook.health(m), []
    stamp = got.get("ok_at") or ""
    if got.get("error"):
        out.append(tx("the hook failed at %s (%s): %s") % (got.get("error_at") or "?", got.get("error_event") or "?",
                                                           got["error"]))
    if not stamp:
        return out
    try:
        last = datetime.datetime.fromisoformat(stamp)
        days = ((now or datetime.datetime.now(last.tzinfo)) - last).days
    except (TypeError, ValueError):
        return out
    if days >= HOOK_SILENT_DAYS:
        out.append(tx("the last hook that worked was %s, %d days ago: check that the client still runs it") % (stamp, days))
    return out


def track_checks(m, path, limit=...):
    v, out = m.words, []
    root = os.path.dirname(path)
    claude = [os.path.join(root, name) for name in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")]
    claude = [f for f in claude if os.path.isfile(f) and not m._excluded(f)]
    if claude and not any("@AGENTS.md" in _read(f) for f in claude):
        out.append(v.track_claude_import % (path, ", ".join(claude)))
    try:
        with open(path, "rb") as f:
            lines = sum(1 for _ in f)
            size = f.tell()
    except OSError:
        return out + ["%s: %s" % (path, v.cannot_open)]
    if lines > CLAUDE_TRACK_MAX_LINES:
        out.append(v.track_claude_size % (path, lines, CLAUDE_TRACK_MAX_LINES))
    if limit is ...:
        limit = codex_limit()
    if limit is not None and size > limit:
        unit = "%d KiB" % (limit // 1024) if limit % 1024 == 0 else v.track_bytes % limit
        out.append(v.track_codex_size % (path, size, unit))
    return out


def incidents(path, date, out, v=JA):
    """Report recent incident sections without a line naming affected records."""
    text = _read(path)
    heads = list(re.finditer(r"(?m)^## .*", text))
    cutoff = max(date - datetime.timedelta(days=13), INCIDENT_SINCE or datetime.date.min)
    for i, head in enumerate(heads):
        mm = HEAD.match(head.group())
        if not mm:
            continue
        try:
            day = datetime.date.fromisoformat(mm.group(1))
        except ValueError:
            continue
        title = mm.group(2).strip()
        if (not cutoff <= day <= date or v.incident_minor_marker in head.group()
                or v.incident_review_heading in title):
            continue                                    # minor incidents and review summaries need no Affects line
        if re.match(r"(?i)(?:incident|インシデント)s?\s*(?:の)?(?:参照|reference)\b", title):
            continue                                    # a cross-project pointer to another project's incident
        body = text[head.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        marked = re.match(v.incident_prefix_pattern, title) or re.search(
            r"(?mi)^\s*(?:- )?(?:\d{4}-\d{2}-\d{2}\s+)?(?:" + v.incident_body_pattern + r")\s*[：:]", body)
        if not marked:
            continue
        fields = (v.incident_problem, v.incident_impact, v.incident_cause, v.incident_fix, "指示", "対象", "Rule", "On")
        has_field = re.search(r"(?m)^\s*(?:- )?(?:" + "|".join(map(re.escape, fields)) + r")\s*[：:]", body)
        is_pointer = not has_field and re.search(
            r"(?i)(?:参照|全文は|\bsee\b)[^\n]*\bLOG(?:\.md)?\b|\b[A-Za-z0-9_-]+/LOG\.md\b", body)
        if not is_pointer and not re.search(r"(?m)^\s*(?:- )?" + re.escape(v.affects_label) + r"(?:\s|[：:])", body):
            out.append(v.incident_missing_affects % (path, text.count("\n", 0, head.start()) + 1))


def sweep_due(dirs, today, days=7, hidden=None, v=JA):
    """The incident review is due: the line incident_sweep.py prints, or "". Files for which hidden(path) is true are
    not read."""
    sweeps, found = [], []
    for d in dirs:
        for f in [os.path.join(d, "LOG.md")] + sorted(glob.glob(os.path.join(d, "log", "*.md"))):
            if hidden and hidden(f):
                continue
            for line in sources.read_lines(f) or []:
                mm = HEAD.match(line)
                if not mm:
                    continue
                try:
                    day = datetime.date.fromisoformat(mm.group(1))
                except ValueError:
                    continue
                if v.incident_review_heading in mm.group(2):
                    sweeps.append(day)
                elif re.match(v.incident_prefix_pattern, mm.group(2)):
                    found.append((day, os.path.basename(os.path.normpath(d))))
    last = max(sweeps) if sweeps else None
    since = [p for day, p in found if last is None or day >= last]
    if not since or (last is not None and (today - last).days < days):
        return ""
    per = {}
    for p in since:
        per[p] = per.get(p, 0) + 1
    detail = v.list_separator.join(v.sweep_detail % kv for kv in sorted(per.items(), key=lambda kv: (-kv[1], kv[0])))
    head = (v.sweep_none if last is None else
            v.sweep_age % (last.isoformat(), (today - last).days))
    return v.sweep_summary % (head, len(since), detail, _sweep_todo(v))


def _sweep_todo(v):
    return SWEEP_TODO if v.language == "ja" and SWEEP_TODO != JA.sweep_todo else v.sweep_todo


def records(m, today=None):
    """The problems of the records' form, one line each (see the module's docstring)."""
    v = m.words
    today = today or local_today(m)
    if not m.projects:
        m._load_hidden()
        m.projects = m._projects()
    out = []
    pairs = [(os.path.join(p["root"], "AGENTS.md"), p["records"]) for _, p in sorted(m.projects.items())]
    pairs = [(t, rd) for t, rd in pairs if os.path.isfile(t) and not m._excluded(t)]
    tracks = [t for t, _ in pairs]
    files = set(tracks) | {os.path.join(rd, "DECISIONS.md") for _, rd in pairs}
    for h in _homes(m):
        files |= set(glob.glob(os.path.join(h, "skills", "**", "*.md"), recursive=True))
    for shelf in _shelves(m):
        files |= set(glob.glob(os.path.join(shelf, "**", "ABSTRACT.md"), recursive=True))
    files = sorted(f for f in files if os.path.isfile(f) and "/skills/synced/" not in f and not m._excluded(f))
    for f in files:
        for i, line in enumerate((sources.read_lines(f) or []), 1):
            if re.search(v.log_line_pattern, line) and "/before/" not in line:
                out.append(v.log_line_reference % (f, i))
    flat = re.sub(r"\s+", "", _core(m))
    for t in tracks:
        for i, line in enumerate(sources.read_lines(t) or [], 1):
            mm = re.match(r"\s*(?:- )?(S\d+)\b", line)
            if not mm or not flat:
                continue
            for q in re.findall(v.quote_pattern("{12,}"), line):
                if re.sub(r"\s+", "", q) in flat:
                    out.append(v.duplicate_constraint % (mm.group(1), t, i, q[:40]))
                    break
    for f in (x for x in files if os.path.basename(x) == "DECISIONS.md"):
        text = _read(f)
        n = len(text.encode("utf-8"))
        topical = any(l.startswith("## ") and not l[3:].strip().startswith((v.decision_heading, v.rejected_heading)) for l in text.splitlines())
        if n > SIZE_MAX and not topical and v.index_check_marker not in text:
            out.append(v.decision_index_needed % (n, f))
    months = {today.strftime("%Y-%m"), (today - datetime.timedelta(days=13)).strftime("%Y-%m")}
    dirs = sorted({os.path.realpath(rd) for _, rd in pairs})
    for d in dirs:
        for path in [os.path.join(d, "LOG.md")] + [os.path.join(d, "log", x + ".md") for x in sorted(months)]:
            if not m._excluded(path):
                incidents(path, today, out, v)
    due = sweep_due(dirs, today, hidden=m._excluded, v=v)
    if due:
        out.append(due)
    return out
