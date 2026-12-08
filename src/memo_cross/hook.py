"""`memo-cross hook claude|codex` and `memo-cross brief <dir> [-]`: what the client shows the agent without a tool call.

Claude Code and Codex run the hook with the hook's JSON on stdin. It follows the harness's recall hooks (track.py,
context.py, scenes.py, incident_check.py) and their budgets (characters):

- UserPromptSubmit: a prompt that names a project (its name, an alias or its directory's name) gets the project's track,
  once per context and again when the file changes; recall words (「覚えてる」「前に決めた」…) print the tracks shown so far
  again. On the first prompt the working directory's project is only marked as shown (clients load its AGENTS.md).
  Named projects get space for their constraints first, then their decision indexes, before status text. Indexes that
  do not fit share one source line. Spare room carries up to three task-ranked decisions. A project whose domain has a
  rules file (the harness's RESEARCH.md for the research domain) also gets that file: its lead, the sections no scene takes, and of
  the moved-rules section only the lines of the projects in the output. Words that hit a scene give the lines
  of its required-rules section verbatim, once per context. Names of knowledge files, shelves of papers and projects give
  their map rows. Active stage plans (PLAN.md) named in a printed track's to-do section are listed.
- SessionStart: startup/clear forget what was shown (and print the domain rules and the decision index of the working
  directory's project); compact/resume print again the tracks named or touched by a tool call since the previous
  compaction (most recent first) and the lessons of the always-on rules. A compaction forgets the scenes given: their
  rules come again with the next tool call that hits them.
- PreToolUse: a command, a file path or an operation (the tool calls a scene's rules govern) that hits a scene gives
  its rules as additionalContext, once per context (a subagent has its own); each later call that is the scene's
  operation gets the instruction part of its rules again, within op_max characters.
- PreCompact: the Compact Instructions of the always-on rules (and the active plans) for the summarizer.
- Stop: a turn with a sign of a failure (a hook refused a tool call, a deploy was refused, the agent admitted an error)
  and no incident recorded is sent back once with {"decision": "block"}.

`memo-cross brief <dir> [-]` prints, for a worker's request, the project's constraints, the decision lookup line, the
domain's moved rules and (with the request text on stdin) the scene rules the text hits.

Only a few files are read: the hook does not build the search index. Every file goes through the configuration's
hiding rules. It never blocks a prompt or a tool call by an error: errors go to stderr and the exit code is 0.
"""

import copy
import datetime
import fnmatch
import json
import os
import re
import sys
import tempfile
import time
from collections import defaultdict
from contextlib import suppress

from .i18n import tx
from . import ledger, selector, sources
from .core import Memory, MemoryError_, expand
from .store import fcntl, local_lock, private_local_dir, wait_for_lock
from .text import Index, rank_skills, units
from .words import JA

COMMANDS = ("hook", "brief")
# characters: Claude moves hook output over 10,000 characters to a file; `memo-cross setup codex` sets
# additionalContextLimit to 8000 tokens (Codex's default is about 2,500)
TOTAL, TRACK_MAX, LESSONS_MAX, MIN_PART = {"claude": 9500, "codex": 7000, "agy": 9500}, 9000, 3000, 1200
TOOL_MAX = {"claude": 4000, "codex": 2000, "agy": 4000}       # scene rules on a tool call
SCENE_MAX, ROWS_MAX, INDEX_MAX, BRIEF_MAX, PLAN_MAX = 2500, 2000, 1200, 10000, 1200
DECISION_MAX = 0  # decision bodies on every prompt are off (they anchored the agent on stale and just-recorded decisions)
STATE_LOCK_WAIT, MAX_LOG_WRITERS = 2, 4
KEEP = re.escape(JA.track_constraints) + "|" + re.escape(JA.moved_rules_heading)
MOVED = JA.moved_rules_heading
RECALL = re.compile(JA.hook_recall, re.I)
NOTE = re.compile(r"\s*(<(task-notification|teammate-message|agent-message)\b|Another Claude session sent a message:|\[jobwait )")
INACTIVE = re.compile(JA.inactive_pattern)
CTX_END = "\n\n---\n\n"                                         # a worker's brief ends here, its task follows
WORKER_ENV = ("MEMO_CROSS_WORKER",)              # set in a worker agent's environment (a setup may add its own)
QUIET_ENV = ()                                # also skip the Stop check when one of these is set

HEAD = JA.hook_head
MORE = JA.hook_more
RHEAD = JA.hook_rhead
LHEAD = JA.hook_lhead
IHEAD = JA.hook_ihead
TAIL = JA.hook_tail
SKIP = JA.hook_skip
REST = JA.hook_rest
OLDER = JA.hook_older
SHEAD = JA.hook_shead
OHEAD = JA.hook_ohead
SLINE = JA.hook_sline
WHERE = JA.hook_where
WHERE_SEC = JA.hook_where_sec
POINTER = JA.hook_pointer
NMORE = JA.hook_nmore
LIST_SEP = JA.hook_list_sep
SEEN_CUT = JA.hook_seen_cut
MHEAD = JA.hook_mhead
ROW_KNOWLEDGE = JA.hook_row_knowledge
ROW_SHELF = JA.hook_row_shelf
MSKIP = JA.hook_mskip
BHEAD = JA.hook_bhead
LOOKUP = JA.hook_lookup


def show_path(p):
    """How a map row writes a path (a harness can write its root in another form)."""
    return p

def _word(lex, name):
    key = "hook_" + name.lower()
    legacy = globals()[name]
    return legacy if lex.language == "ja" and legacy != getattr(JA, key) else getattr(lex, key)


LOGCOLS = ("time", "host", "tool", "event", "session", "scene", "ids", "chars", "how", "trigger")
DLINE = re.compile(r"^(- )?D(\d+) \d{4}-\d{2}-\d{2}\b")
XLINE = re.compile(r"^(- )?× \d{4}-\d{2}-\d{2}\b")
PROJECT_SEP = r"[ \t_-]+"


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def jst():
    """The local time with its offset, for the scene log."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def is_worker():
    return any(os.environ.get(k) for k in WORKER_ENV)


def fsig(path):
    """Changes when the file changes (mtime and size); '' when it is missing."""
    try:
        s = os.stat(path.split("#")[0])
        return "%d:%d" % (s.st_mtime_ns, s.st_size)
    except (OSError, TypeError):
        return ""


def read(path):
    with open(path.split("#")[0], encoding="utf-8", errors="replace") as f:
        return f.read()


# --- Markdown pieces (as track.py) -------------------------------------------------------------------

def active(line, lex=JA):
    """Status tags exclude a line; references to a correction or replacement stay."""
    return not re.search(lex.inactive_pattern, line) and lex.hold_marker not in line


def current(text, path="", lex=JA):
    """Current lines only; the decision history is never a hook source."""
    if os.path.basename(os.path.realpath(path.split("#")[0])) == "decisions_replaced.md":
        return ""
    return "\n".join(l for l in text.splitlines() if active(l, lex))


def section(text, rx):
    """The section whose heading matches rx, down to the next heading of the same or a higher level."""
    out, lvl = [], 0
    for line in text.splitlines():
        m = re.match(r"(#+)\s", line)
        if m and lvl and len(m.group(1)) <= lvl:
            break
        lvl = len(m.group(1)) if m and not lvl and re.search(rx, line, re.I) else lvl
        out += [line] if lvl else []
    return "\n".join(out)


def sect(text, title, lex=JA):
    """The section with this title, optionally followed by a space or parenthetical."""
    out, lvl = [], 0
    rx = re.compile(r"(#+)\s+" + re.escape(title) + lex.heading_suffix_pattern)
    for line in text.split("\n"):
        m = re.match(r"(#+)\s", line)
        if lvl and m and len(m.group(1)) <= lvl:
            break
        if not lvl:
            m2 = rx.match(line)
            lvl = len(m2.group(1)) if m2 else 0
        if lvl:
            out.append(line)
    return "\n".join(out)


def track_body(t, lex=JA):
    """A track (only the section a map path's #heading names), current lines only."""
    path, _, head = t.partition("#")
    s = current(read(path), path, lex)
    return ((section(s, re.escape(head)) or s) if head else s).strip("\n")


def parts(s, lex=JA):
    """[(section, is KEEP)]: s split before its # and ## headings, in the file's order."""
    keep = "|".join(map(re.escape, (lex.track_constraints, lex.moved_rules_heading)))
    return [(p, bool(re.match(r"##? .*(%s)" % keep, p))) for p in re.split(r"\n(?=##? )", s)]


def cut(s, path, budget, lex=JA, list_omitted=False):
    """(text, whole): s within budget characters. A track goes through priority_cut; any other document keeps its KEEP
    sections, then whole sections from the top, then whole lines of the next one, with a pointer where it breaks off."""
    if len(s) <= budget:
        return s, True
    if section(s, "|".join(map(re.escape, (lex.track_constraints, lex.track_todo, lex.track_state, lex.track_purpose_prefix)))):
        return priority_cut(s, path, budget, lex, list_omitted), False
    note, ps, take = _word(lex, "MORE") % path, parts(s, lex), {}
    room = budget - len(note)
    for i in sorted(range(len(ps)), key=lambda i: not ps[i][1]):
        p = ps[i][0]
        if len(p) + 1 > room:
            p = p[:max(0, room - len(note) - 2)]
            p = p[:p.rfind("\n")]
            take[i] = p if "\n" in p else ""
            break
        take[i], room = p, room - len(p) - 1
    out = []
    for i, (p, _) in enumerate(ps):
        out += [take[i]] if take.get(i) else []
        out += [note] if take.get(i) != p and (take.get(i) or note not in out) else []
    return "\n".join(out), False


def priority_cut(s, path, budget, lex=JA, list_omitted=False):
    """A track within budget characters in the order: its constraints (the KEEP section), open work items, newest status
    entries, purpose, then the other sections. Keep whole entries and a pointer, with omitted S numbers if requested."""
    note = _word(lex, "MORE") % path
    if len(note) > budget and not list_omitted:
        return ""
    groups = []
    for p, keep in parts(s, lex):
        lines = p.splitlines()
        head = lines[0] if lines and lines[0].startswith("## ") else ""
        rank = 0 if keep else 1 if lex.track_todo in head else 2 if lex.track_state in head else 3 if lex.track_purpose_prefix in head else 4
        entries = []
        for l in lines[1:] if head else lines:
            if not l.strip():
                continue
            start = sources.S_LINE.match(l) or re.match(r"\d+\.\s|[-*]\s", l)
            if entries and (l[:1].isspace() or rank in (0, 1, 2) and not start):
                entries[-1] += "\n" + l
            else:
                entries.append(l)
        if rank == 2:
            date = lambda l: (re.match(r"^(?:- )?(\d{4}-\d{2}-\d{2})\b", l) or [None, ""])[1]
            entries.sort(key=date, reverse=True)
        groups.append((rank, head, entries))
    omitted = {}
    if list_omitted:
        for rank, _, entries in groups:
            if rank == 0:
                for entry in entries:
                    m = sources.S_LINE.match(entry.split("\n", 1)[0].strip())
                    if m:
                        omitted[entry] = "S" + m[1]
    room, out = budget - len(note) - (3 + len(", ".join(omitted.values())) if omitted else 0), []
    for _, head, entries in sorted(groups, key=lambda x: x[0]):
        chosen = []
        for entry in entries:
            need = len(entry) + 1 + (len(head) + 1 if head and not chosen else 0)
            saved = len(omitted[entry]) + (2 if len(omitted) > 1 else 3) if entry in omitted else 0
            if need - saved <= room:
                chosen.append(entry)
                room -= need - saved
                omitted.pop(entry, None)
        if chosen:
            out.append("\n".join(([head] if head else []) + chosen))
    if omitted:
        ids = ", ".join(omitted.values())
        if room >= 0:
            note += " (" + ids + ")"
        elif len(ids) <= budget:
            note = ids   # the track header still gives the path
    return "\n".join(out + [note]) if len(note) <= budget else ""


def reserve_constraints(items, named, room, lex):
    """Share room for named tracks' constraints, redistributing any share a smaller section doesn't need."""
    sizes = []
    for k, path, head, s, _ in items:
        keep = sum(len(p) + 1 for p, retain in parts(s, lex) if retain) if k in named else 0
        if keep:
            sizes.append((min(len(s), TRACK_MAX, keep + len(_word(lex, "MORE") % path)), k, len(head) + 2))
    got = {}
    for i, (need, k, overhead) in enumerate(sorted(sizes, key=lambda x: x[0] + x[2])):
        share = min(need, room // (len(sizes) - i) - overhead)
        if share > 0:
            got[k] = share
            room -= share + overhead
    return got, room


def reserve_keep(items, room, lex, reserved=None):
    """Allocate new KEEP sections after any named-track reservations."""
    reserved = reserved or {}
    got = {k: reserved.get(k, 0) for k, _, _, _, _ in items}
    for k, path, head, s, new in items:
        if k in reserved:
            continue
        kp = sum(len(p) + 1 for p, keep in parts(s, lex) if keep)
        need = min(len(s), kp + len(_word(lex, "MORE") % path))
        if new and kp and len(head) + 2 + min(need, MIN_PART) <= room:
            got[k] = min(need, room - len(head) - 2)
            room -= len(head) + 2 + got[k]
    return got, room


def fill_other_sections(items, got, room):
    """Use the remaining room for other sections in order."""
    for k, path, head, s, new in items:
        if got[k] or room - len(head) - 2 >= MIN_PART:
            room -= 0 if got[k] else len(head) + 2
            more = max(0, min(len(s), TRACK_MAX, got[k] + room) - got[k])
            got[k], room = got[k] + more, room - more
    return got


def fill(items, room, lex=JA, reserved=None):
    """Share room among items [(key, path, head, text, new)], keeping new KEEP sections first."""
    got, room = reserve_keep(items, room, lex, reserved)
    return fill_other_sections(items, got, room)


def track_text(name, root, room=TRACK_MAX, track=None, lex=JA):
    """A project's track as the hook prints it (the head line and the body cut to room characters)."""
    t = track or os.path.join(root, "AGENTS.md")
    try:
        body = track_body(t, lex)
    except OSError:
        return ""
    head = _word(lex, "HEAD") % t.split("#")[0]
    s, _ = cut(body, t.split("#")[0], max(0, room - len(head) - 1), lex)
    return head + "\n" + s


# --- the decision index (as context.py) --------------------------------------------------------------

def decision_lines(lines, lex):
    """Current decision file lines outside the stored index block."""
    start = next((i for i, l in enumerate(lines) if l.startswith(lex.index_start_prefix) and not l.startswith(lex.index_end_prefix)), None)
    end = next((i for i, l in enumerate(lines) if l.startswith(lex.index_end_prefix)), None)
    if start is not None and end is not None and end > start:
        lines = lines[:start] + lines[end + 1:]
    return [l for l in lines if active(l, lex)]


def index_rows(lines, lex=JA):
    """[(heading, [active D…], active rejections, line)], rebuilt from the body (never the index block)."""
    lines = decision_lines(lines, lex)
    heads, out = [i for i, l in enumerate(lines) if l.startswith("## ")], []
    for h, e in zip(heads, heads[1:] + [len(lines)]):
        ds = ["D%s" % DLINE.match(l).group(2) for l in lines[h + 1:e] if DLINE.match(l)]
        xs = sum(1 for l in lines[h + 1:e] if XLINE.match(l))
        heading = lines[h][3:].strip()
        out.append((heading, ds, xs, lex.index_row(heading, ds, xs)))
    return out


def index_line(row, k, lex=JA):
    head, ds, xs, whole = row
    if len(ds) <= k:
        return whole
    what = lex.id_separator.join(["…"] + ds[len(ds) - k:]) + lex.index_count % len(ds)
    if xs:
        what += lex.list_separator + lex.index_rejections % xs
    return lex.index_row_format % (head, what)


def _decision_rows(root, lex=JA):
    path = os.path.join(root, "DECISIONS.md")
    return path, index_rows(current(read(path), path, lex).split("\n"), lex)


def index(root, budget=INDEX_MAX, lex=JA):
    """The decision index of <root>/DECISIONS.md ending with a pointer, within budget characters: every D list cut to
    the newest k numbers, k as large as fits. '' when there is none; None when headings and counts alone do not fit."""
    try:
        path, rs = _decision_rows(root, lex)
    except OSError:
        return ""
    if not rs:
        return ""
    tail = _word(lex, "TAIL") % path
    rs = [(h, sorted(ds, key=lambda d: int(d[1:])), xs, w) for h, ds, xs, w in rs]
    size = lambda k: sum(len(index_line(r, k, lex)) + 1 for r in rs) + len(tail)
    lo, hi = -1, max(len(r[1]) for r in rs)
    while lo < hi:
        k = (lo + hi + 1) // 2
        lo, hi = (k, hi) if size(k) <= budget else (lo, k - 1)
    return "\n".join([index_line(r, lo, lex) for r in rs] + [tail]) if lo >= 0 else None


def least(root, lex=JA):
    """The characters of index()'s smallest form (every D list cut to its count); 0 when there is none."""
    try:
        path, rs = _decision_rows(root, lex)
    except OSError:
        return 0
    return sum(len(index_line(r, 0, lex)) + 1 for r in rs) + len(_word(lex, "TAIL") % path) if rs else 0


def decisions(name, root, budget=INDEX_MAX, lex=JA):
    """(index with its head line, characters of the smallest form); ('', 0) when there is none."""
    ih = _word(lex, "IHEAD") % name
    s, few = index(root, budget - len(ih) - 1, lex), least(root, lex)
    return (s and ih + "\n" + s), (few and len(ih) + 1 + few)


def index_ids(name, text):
    """The decision IDs of an index's topic rows ("- topic：D1・D2" or "- topic: D1, D2")."""
    return {"%s:%s" % (name, number) for line in (text or "").splitlines() if line.startswith("- ")
            for number in re.findall(r"\bD\d+\b", re.split(r"[：:]", line)[-1])}


def share(extra, room, lex=JA):
    """{key: characters} for decision indexes extra [(key, characters, fewest, path with separator length)] from the room left once
    everything else is printed (as track.py): each its fewest in turn, then the rest up to its characters; a printed
    track's index that does not fit gets 0 (one line names its DECISIONS.md); the working directory's (key 'index:…')
    waits for a call with room."""
    line = len(_word(lex, "SKIP") % "") + 2 - len(lex.hook_path_separator)
    may = [e for e in extra if not e[0].startswith("index:") or not e[1]]
    keep = line + sum(e[3] for e in may) if may else 0
    keep = keep if keep <= room else 0
    ix, room = {}, room - keep
    for k, full, few, ptr in extra:
        if full and few <= room:
            ix[k], room = few, room - few
    named = [e for e in may if e[0] not in ix]
    need = line + sum(e[3] for e in named) if named else 0
    fits, room = need <= room + keep, room + keep
    if fits:
        ix.update((e[0], 0) for e in named)
        room -= need
    for k, full, few, ptr in extra:
        if ix.get(k):
            more = max(0, min(full - ix[k], room))
            ix[k], room = ix[k] + more, room - more
    return ix


def lookup(root, name, lex=JA):
    """The one line a brief has in place of the index: the number of active decisions and how to look them up."""
    try:
        path, rs = _decision_rows(root, lex)
    except OSError:
        return ""
    n = sum(len(r[1]) for r in rs)
    return _word(lex, "LOOKUP") % (n, name, path) if n else ""


# --- stage plans (PLAN.md tables, display only; approval gates stay in the harness's guard) ------------



def plan_cells(line):
    return [c.strip().replace(r"\|", "|") for c in
            re.split(r"(?<!\\)\|(?=(?:[^`]*`[^`]*`)*[^`]*$)", line.strip().strip("|"))]


def plan_parse(text, lex=JA):
    lines, tables = text.splitlines(), []
    for i in range(len(lines) - 1):
        if lines[i].lstrip().startswith("|") and all(re.fullmatch(r":?-{3,}:?", c) for c in plan_cells(lines[i + 1])):
            tables.append(i)
    if len(tables) != 1:
        raise ValueError(tx("a plan needs exactly one table (%d found)") % len(tables))
    i, stages = tables[0], []
    header = plan_cells(lines[i])
    columns = (lex.plan_stage, lex.plan_content, lex.plan_criteria, lex.plan_approval, lex.plan_state, lex.plan_action)
    missing = [c for c in columns if c not in header]
    if missing or len(set(header)) != len(header):
        raise ValueError(tx("missing or repeated columns: ") + lex.hook_path_separator.join(missing or header))
    states = {lex.plan_pending, lex.plan_running, lex.plan_passed, lex.plan_failed, lex.plan_waiting,
              lex.plan_approved, lex.plan_done, lex.plan_cancelled}
    for line in lines[i + 2:]:
        if not line.lstrip().startswith("|"):
            break
        row = plan_cells(line)
        if len(row) != len(header):
            raise ValueError(tx("a row has the wrong number of columns: ") + line)
        stage = dict(zip(header, row))
        if not re.fullmatch(r"[1-9][0-9]*", stage[lex.plan_stage]) or stages and int(stage[lex.plan_stage]) <= stages[-1][lex.plan_stage]:
            raise ValueError(tx("stages must be rising positive integers: ") + stage[lex.plan_stage])
        stage[lex.plan_stage] = int(stage[lex.plan_stage])
        if stage[lex.plan_state] not in states:
            raise ValueError(tx("stage %d: unknown state %s") % (stage[lex.plan_stage], stage[lex.plan_state]))
        stages.append(stage)
    if not stages:
        raise ValueError(tx("no stages"))
    return stages


def plan_describe(path, stages, problem="", lex=JA):
    if problem:
        return [tx("memo-cross: plan %s cannot be read (%s)") % (path, problem)]
    finished = {lex.plan_passed, lex.plan_done, lex.plan_cancelled}
    cur = next((i for i, s in enumerate(stages) if s[lex.plan_state] not in finished), None)
    if cur is None:
        return [tx("memo-cross: plan %s: every stage is done") % path]
    s = stages[cur]
    out = [lex.plan_current % (path, s[lex.plan_stage], s[lex.plan_content], s[lex.plan_state], s[lex.plan_criteria])]
    gate = next((x for x in stages[cur + 1:] if x[lex.plan_approval] == lex.plan_approval_needed and x[lex.plan_state] != lex.plan_approved), None)
    if gate:
        out.append(lex.plan_next_gate % (gate[lex.plan_stage], gate[lex.plan_content]))
    return out


# --- the hook ----------------------------------------------------------------------------------------

class Hook:
    def __init__(self, m, tool, preview=False):
        lex = self.lex = m.words
        self.m, self.tool = m, tool if tool in TOTAL else "codex"
        m._load_hidden()
        m.projects = m._projects()
        self.opts = m.config.get("hook", {}) or {}
        self.homes = [expand(s.get("home", "~/harness"), m.base) for s in m.config.get("sources", []) if s.get("type") == "harness"]
        core = m.config.get("core_rules")
        self.core = expand(core, m.base) if core else (os.path.join(self.homes[0], "AGENTS.md") if self.homes else "")
        self.domain_files = {}
        for s in m.config.get("sources", []):
            if s.get("type") == "harness":
                self.domain_files[s.get("research_domain", lex.research_domain)] = os.path.join(expand(s.get("home", "~/harness"), m.base), "RESEARCH.md")
        self.domain_files.update({d: expand(f, m.base) for d, f in (m.config.get("domain_rules") or {}).items()})
        self.domain_files = {d: f for d, f in self.domain_files.items() if os.path.isfile(f) and not m._excluded(f)}
        self.table = self.load_table()
        self.scenes = compile_scenes(sum((harness_scenes(h, lex) for h in self.homes), []) + config_scenes(m))
        self.scenes = [s for s in self.scenes if not m._excluded(s["file"])]
        words = self.opts.get("recall_words")
        self.recall = re.compile(words or (RECALL.pattern if lex.language == "ja" else lex.hook_recall), re.I)
        self.entries = []                                   # the scene log's rows of this call
        self.trace = defaultdict(set) if preview else None
        self.lead = ""                                      # a text printed first, inside the budget (a harness's own)
        self.layers = self.opts.get("mode") == "layers"     # the layered hook (selector.py); else the hook as before
        self.dirty = False                                  # the layered hook changed the session state in a tool call
        self.want_refresh = False                           # the reference index is due for a check of its sources
        self.in_run = False                                 # run() drives the event (else a host calls load, on_tool, save)

    def trace_cut(self, label):
        if self.trace is not None:
            self.trace["Cut for size"].add(label)

    # --- the map -------------------------------------------------------------------------------------
    def load_table(self):
        """[project]: {"name", "track" (path[#heading]), "root", "domains", "aliases", "what", "rx"}, for the projects the
        configuration shows (a harness map's track keeps its #heading)."""
        extra = {}
        for s in self.m.config.get("sources", []):
            if s.get("type") != "harness":
                continue
            home = expand(s.get("home", "~/harness"), self.m.base)
            mp = expand(s.get("map") or os.path.join(home, "desk", "projects.tsv"), self.m.base)
            for r in _tsv(mp):
                if r.get("project") and re.match(r"/\S+\.md(#.*)?$", r.get("track") or ""):
                    extra.setdefault(r["project"], (r["track"], r.get(self.lex.map_description, ""), r.get(self.lex.map_aliases, "")))
        out, owners = [], defaultdict(set)
        for name, p in sorted(self.m.projects.items()):
            t, what, raw = extra.get(name, (os.path.join(p["root"], "AGENTS.md"), "", ""))
            if not os.path.isfile(t.split("#")[0]) or self.m._excluded(t.split("#")[0]):
                continue
            aliases = [w.strip().lower() for w in [*p["aliases"], *re.split(r"[,、/・]+", raw)]]
            word = r"(?:[A-Za-z0-9][\w.-]*|[ぁ-んァ-ヶ一-龥ー]{2,}\w*)"
            words = {w for w in aliases if re.fullmatch(word + r"(?:[ \t]+" + word + r")*", w)} | {name.lower()}
            variants = {tuple(re.split(PROJECT_SEP, w)) for w in words}
            variants = {v for v in variants if len(v) > 1 and all(v)}
            for v in variants:
                owners[v].add(name)
            words.add(os.path.basename(os.path.dirname(t.split("#")[0])).lower())
            alt = "|".join(map(re.escape, sorted(words, key=lambda w: (-len(w), w))))
            root = os.path.dirname(t.split("#")[0])
            out.append({"name": name, "track": t, "root": root, "domains": set(p["domains"]),
                        "records": p["records"] if self.m.config.get("records_dir") else root,
                        "aliases": p["aliases"], "what": what,
                        "variants": variants,
                        "rx": re.compile(r"(?<![A-Za-z0-9_])(%s)(?![A-Za-z0-9_])" % alt, re.I)})
        for p in out:
            patterns = [PROJECT_SEP.join(map(re.escape, v)) for v in p.pop("variants") if len(owners[v]) == 1]
            alt = "|".join(sorted(patterns, key=lambda w: (-len(w), w)))
            p["variant_rx"] = re.compile(r"(?<![A-Za-z0-9_-])(?:%s)(?![A-Za-z0-9_-])" % alt, re.I) if alt else None
        return out

    def by_track(self, t):
        return next((p for p in self.table if p["track"] == t), None)

    def here(self, cwd):
        """The track of the project whose directory holds cwd (also through a symlink); [] outside every project."""
        d = os.path.join(str(cwd or "/nonexistent"), "")
        rd = os.path.join(os.path.realpath(d), "")
        hit = [p for p in self.table if d.startswith(p["root"] + "/") or rd.startswith(os.path.realpath(p["root"]) + "/")]
        return [max(hit, key=lambda p: len(p["root"]))["track"]] if hit else []

    def in_play(self, cwd, text, tracks):
        """The names of the projects in play: the one holding cwd, those whose dir the text names, those of tracks."""
        names, here = set(), set(self.here(cwd))
        for p in self.table:
            if p["track"] in tracks or p["track"] in here or (text and re.search(re.escape(p["root"]) + r"(?![\w.-])", text)):
                names.add(p["name"])
        return names

    def domains(self):
        return {p["name"]: p["domains"] for p in self.table}

    def named(self, prompt):
        """Tracks of the projects the prompt names: a plain name first, one only inside another path after; then by place."""
        hits = []
        for p in self.table:
            root = os.path.dirname(p["root"]) + "/"
            for rx in filter(None, (p["rx"], p["variant_rx"])):
                for m in rx.finditer(prompt):
                    start, end = m.span()
                    foreign = start > 0 and prompt[start - 1] == "/" and not prompt.endswith(root, 0, start)
                    hits.append((start, -end, foreign, p["name"], p["track"]))
        where, longer = {}, (0, 0)
        for start, end, foreign, name, t in sorted(hits):
            if end >= longer[1] and (start, end) != longer:
                continue  # a registered compound name owns its whole span
            longer = start, end
            rank = (foreign, start, name)
            where[t] = min(rank, where.get(t, rank))
        return sorted(where, key=where.get)

    def map_rows(self, prompt, shown_tracks):
        """[(key, names, row)] of knowledge files, shelves and projects whose name or alias the prompt has."""
        lex = self.lex
        rows = []
        for home in self.homes:
            kdir = os.path.join(home, "knowledge")
            for idx in sorted(_glob(os.path.join(kdir, "*", "INDEX.md"))):
                if self.m._excluded(idx):
                    continue
                for l in sources.read_lines(idx) or []:
                    m = re.match(r"- \[([\w.+-]+\.md)\]\(([^)]+)\)\s*·\s*(.*)$", l)
                    if not m or m.group(1) == "INDEX.md":
                        continue
                    f = os.path.normpath(os.path.join(os.path.dirname(idx), m.group(1)))
                    al = re.search(lex.alias_pattern() + r"\s*(.+)$", l)
                    aliases = [a for a in re.split(r"\s*[,、，;；]\s*", " ".join(al.group(1).split()).rstrip("。")) if a] if al else []
                    when = re.split(r"\s*·\s*" + lex.alias_pattern(), m.group(3))[0].strip()
                    rows.append(("knowledge:" + m.group(1), [m.group(1), m.group(1)[:-3]] + aliases,
                                 _word(lex, "ROW_KNOWLEDGE") % (show_path(f), when, ", ".join(aliases))))
            shelf = os.path.join(home, "bookshelf", "INDEX.md")
            for l in ([] if self.m._excluded(shelf) else sources.read_lines(shelf) or []):
                m = re.match(r"\|\s*\[([^\]]+)\]\(\1/INDEX\.md\)\s*\|\s*([^|]*)\|", l)
                if m:
                    rows.append(("shelf:" + m.group(1), [m.group(1)], _word(lex, "ROW_SHELF") % (
                        m.group(1), m.group(2).strip(), show_path(os.path.join(home, "bookshelf", m.group(1), "INDEX.md")))))
        for p in self.table if self.opts.get("map_projects", True) else []:
            if p["track"] not in shown_tracks:
                continue                                    # a project whose track is not in this output gets its row
            rows.append(("project:" + p["name"], [p["name"]] + list(p["aliases"]), tx("- project %s: aliases %s · track %s · "
                         "domain %s · %s") % (p["name"], ", ".join(p["aliases"]) or "-", p["track"],
                                              ", ".join(sorted(p["domains"])) or "-", p["what"] or "-")))
        out = []
        for key, names, row in rows:
            alt = "|".join(sorted({re.escape(n) for n in names if n}, key=len, reverse=True))
            if alt and re.search(r"(?<![A-Za-z0-9_])(%s)(?![A-Za-z0-9_])" % alt, prompt, re.I):
                out.append((key, names, row))
        return out

    # --- scenes --------------------------------------------------------------------------------------
    def rule_entries(self, s):
        """[(n, line)] of the scene's required rules (n counts the non-empty lines, inactive ones included)."""
        try:
            text = read(s["file"]) if os.path.basename(os.path.realpath(s["file"])) != "decisions_replaced.md" else ""
        except OSError:
            return []
        if s["section"]:
            text = sect(text, s["section"], self.lex)
        lines = [l for l in sect(text, self.lex.must_heading, self.lex).split("\n")[1:] if l.strip()]
        return [(i, l) for i, l in enumerate(lines, 1) if active(l, self.lex)]

    def where(self, s):
        lex = self.lex
        return _word(lex, "WHERE") % (s["file"], _word(lex, "WHERE_SEC") % s["section"] if s["section"] else "")

    def span(self, name, n, ids=None):
        if ids is not None and ids != ["%s:%d" % (name, i) for i in range(1, n + 1)]:
            return self.lex.id_separator.join(ids)
        return "%s:1" % name if n == 1 else tx("%s:1-%d") % (name, n)

    def view(self, s):
        lex = self.lex
        entries = self.rule_entries(s)
        if not entries:
            return "", []
        ids = ["%s:%d" % (s["name"], i) for i, _ in entries]
        return _word(lex, "SHEAD") % (s["name"], self.where(s), self.span(s["name"], len(ids), ids)) + "\n" + "\n".join(l for _, l in entries), ids

    def pointer(self, s, ids):
        lex = self.lex
        return _word(lex, "POINTER") % (self.span(s["name"], len(ids), ids), self.where(s))

    def short_view(self, s, numbers=None):
        """(text, ids) of a scene's short form: one line that says where the full text is, then `<ID> <instruction>` for
        each rule numbered in numbers (all rules when None; a number no longer there is skipped)."""
        lex = self.lex
        entries = [(i, l) for i, l in self.rule_entries(s) if numbers is None or i in numbers]
        if not entries:
            return "", []
        ids = ["%s:%d" % (s["name"], i) for i, _ in entries]
        lines = ["%s %s" % (rid, rule_instruction(l, lex)) for rid, (_, l) in zip(ids, entries)]
        return _word(lex, "OHEAD") % (s["name"], self.where(s)) + "\n" + "\n".join(lines), ids

    def short_forms(self, scenes, ops, room):
        """The short forms of the scenes [scene] whose operation a tool call is, in order and each whole: together
        within op_max characters (the first one also beyond it), all within room. The others are named in one line."""
        lex, cap = self.lex, selector.cfg(self, "op_max")
        out, left, used, size = [], [], 0, 0
        for s in scenes:
            v, ids = self.short_view(s, ops[s["name"]])
            if not v:
                continue
            if used + len(v) + 2 <= room and (not out and not left or size + len(v) <= cap):
                out.append(v)
                used, size = used + len(v) + 2, size + len(v)
                self.entries.append((s["name"], ids, len(v), "operation", "operation"))
            else:
                left.append((s, ids))
        if left:
            line = _word(lex, "SLINE") % _word(lex, "LIST_SEP").join(self.pointer(s, ids) for s, ids in left)
            if used + len(line) + 2 <= room:
                out.append(line)
            self.entries += [(s["name"], ids, 0, "line", "operation") for s, ids in left]
        return out

    def pack(self, items, room, quiet=()):
        """(texts, given, missed) for items [(scene, why)] in order within room characters: each block whole or named,
        with how to read it, in one closing line (counted in room too). A scene in quiet was named before: it is not
        named again."""
        lex = self.lex
        vs = [(s, why) + self.view(s) for s, why in items]
        vs = [v for v in vs if v[2]]
        take = [True] * len(vs)
        while True:
            used, given, missed = 0, [], []
            for ok, v in zip(take, vs):
                if ok and used + len(v[2]) + 2 <= room:
                    used += len(v[2]) + 2
                    given.append(v)
                else:
                    missed.append(v)
            named = [v for v in missed if v[0]["name"] not in quiet]
            line = _word(lex, "SLINE") % _word(lex, "LIST_SEP").join(self.pointer(v[0], v[3]) for v in named) if named else ""
            if not line or used + len(line) + 2 <= room or not given:
                break
            take[vs.index(given[-1])] = False
        texts = [v[2] for v in given] + ([line] if line and len(line) + 2 <= room else [])
        return texts, given, missed

    def seen(self, prompt):
        """The scenes whose block a prompt already carries (a worker's request with a brief's scene blocks)."""
        lex = self.lex
        return {s["name"] for s in self.scenes if prompt and (_word(lex, "SHEAD") % (s["name"], "", "")).split(_word(lex, "SEEN_CUT"))[0] + _word(lex, "SEEN_CUT") in prompt}

    def uniq(self, rs):
        seen, out = set(), []
        for s in rs:
            if s["name"] not in seen:
                seen.add(s["name"])
                out.append(s)
        return out

    # --- the domain rules (RESEARCH.md) ----------------------------------------------------------------
    def domain_body(self, f, projs, lead=True):
        """The domain file as printed for its projects projs [(name, alias regex)]: when lead, its lead and the sections
        no scene takes; then the moved-rules section with only those projects' lines and the ### headings
        above them."""
        lex = self.lex
        s = current(read(f), f, lex)
        taken = [x["section"] for x in self.scenes if x["section"] and os.path.realpath(x["file"]) == os.path.realpath(f)]
        out = []
        for p in re.split(r"\n(?=## )", s):
            m = re.match(r"## (.*)", p)
            if not m:
                out += [p] if lead else []
            elif lex.moved_rules_heading in m.group(1):
                keep, sub, head = [p.split("\n")[0]], "", None
                for l in p.split("\n")[1:]:
                    h3 = re.match(r"###\s+(.*)", l)
                    if h3:
                        ff = re.match(lex.moved_project_pattern, h3.group(1))
                        sub, head = (ff.group(1) if ff else ""), l
                    elif l.strip() and any((sub and rx.fullmatch(sub)) or rx.search(l) for _, rx in projs):
                        keep += ([head] if head is not None else []) + [l]
                        head = None
                out += ["\n".join(keep)] if len(keep) > 1 else []
            elif lead and not any(re.match(re.escape(c) + lex.heading_suffix_pattern, m.group(1)) for c in taken):
                out.append(p)
        return "\n".join(out).strip("\n")

    # --- plans -----------------------------------------------------------------------------------------
    def plans(self, tracks, budget):
        """Lines of the active plans (a PLAN.md path in the to-do section of a track) within budget characters."""
        lex = self.lex
        paths = set()
        for p in self.table:
            if p["track"] not in tracks:
                continue
            try:
                todo = section(track_body(p["track"], lex), r"^##\s+" + re.escape(lex.track_todo) + r"\s*$")
            except OSError:
                continue
            quoted = re.findall(r"`(/[^`\n]*?/PLAN\.md)`", todo)
            bare = re.findall(r"/[^\s`<>\"'（）()、。\[\]|]+/PLAN\.md(?=$|[\s`<>\"'（）()、。:：\[\]|])", todo)
            paths.update(x for x in quoted + bare if os.path.isfile(x) and not self.m._excluded(x))
        out = []
        for path in sorted(paths):
            try:
                lines = plan_describe(path, plan_parse(read(path), lex), lex=lex)
            except (OSError, UnicodeError, ValueError) as e:
                lines = plan_describe(path, [], str(e).replace("\n", " ") or "unreadable", lex)
            block = "\n".join(lines)
            if len(block) + 2 <= budget:
                out.append(block)
                budget -= len(block) + 2
            elif budget > len(path) + 80:
                first = max(len(path) + 40, (budget - 3) // len(lines))
                limits = [first, budget - first - 3]
                out.append("\n".join(l if len(l) <= n else l[:n - 1] + "…" for l, n in zip(lines, limits)))
                budget = 0
                self.trace_cut("plan shortened: " + path)
            else:
                self.trace_cut("plan omitted: " + path)
        return out

    def new_plans(self, tracks, budget, st):
        """The plan blocks this context has not seen yet, using the host's plan renderer."""
        shown = set(st.get("plan_blocks", ()))
        return [block for block in self.plans(tracks, budget) if block not in shown]

    def core_text(self):
        if not self.core or not os.path.isfile(self.core) or self.m._excluded(self.core):
            return ""
        try:
            return read(self.core)
        except OSError:
            return ""

    def ranked_decisions(self, track, task, room):
        """Rank active decisions from one file, without opening the memory search index."""
        p = self.by_track(track)
        path = os.path.join(p["records"], "DECISIONS.md")
        if room <= 0 or self.m._excluded(path):
            return ""
        try:
            lines = decision_lines(current(read(path), path, self.lex).splitlines(), self.lex)
        except OSError:
            return ""
        index, records, topic = Index(common=1.0), {}, ""  # terms common in one project can still be task cues
        for line in lines:
            if line.startswith("## "):
                topic = line[3:]
            m = sources.D_LINE.match(line)
            if m:
                rid = "%s:D%s" % (p["name"], m[1])
                tag = self.lex.choice_tag(sources.decision_by(m[3], self.lex))
                records[rid] = p["name"] + ":" + line.removeprefix("- ") + tag
                index.add(rid, topic + "\n" + topic + "\n" + m[3])
        out = []
        for _, rid, _ in index.search(task)[:3]:
            line = records[rid]
            if len(line) + (1 if out else 0) <= room:
                room -= len(line) + (1 if out else 0)
                out.append(line)
        return "\n".join(out)

    # --- events ----------------------------------------------------------------------------------------
    def run(self, h):
        ev = h.get("hook_event_name") or ""
        if ev == "Stop":
            reason = self.stop(h)
            return json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False) if reason else ""
        if ev == "PreCompact":
            return self.precompact(h)
        if ev not in ("SessionStart", "UserPromptSubmit", "PreToolUse") and not (self.layers and ev == "PostToolUse"):
            return ""
        self.in_run = True
        if self.layers:
            self.want_refresh = selector.index(self).stale()
        st, path = self.load(h)
        try:
            out = (self.on_tool(h, st) if ev == "PreToolUse" else selector.on_post(self, h, st) if ev == "PostToolUse"
                   else self.event(ev, h, st))
        finally:
            self.save(st, path)
        self.log(ev, h.get("session_id"))
        return out

    def precompact(self, h):
        """The Compact Instructions of the always-on rules, and the active plans, for the summarizer."""
        instructions = section(self.core_text(), r"Compact Instructions")
        st, path = self.load(h)
        try:
            tracks = set(st.get("shown", {})) | set(touched(h.get("transcript_path") or "", self.table)) | set(self.here(h.get("cwd")))
        finally:
            self.save(st, path, write=False)
        budget = TOTAL[self.tool]
        return "\n\n".join(([instructions] if instructions else []) + self.plans(tracks, max(0, budget - len(instructions) - 2)))

    def event(self, ev, h, st):
        with suppress(Exception):
            selector.step_event(self, ev, h, st)
        if self.layers:
            return selector.on_event(self, ev, h, st)
        lex = self.lex
        src = str(h.get("source") or "")
        cwd = os.path.join(str(h.get("cwd") or "/nonexistent"), "")
        here = self.here(cwd)
        out, tool, stamp = [], self.tool, now()
        shown, when, lessons, paths, older = st.setdefault("shown", {}), st.setdefault("when", {}), "", [], []
        recap, first, named = bool(ev == "SessionStart" or src), False, []
        had = {f for f in self.domain_files.values() if f in shown}
        hits, prompt, since, ss, rpm = [], "", None, st.setdefault("scenes", {}), st.setdefault("rp", {})
        if ev == "SessionStart":
            st.pop("plan_blocks", None)
        if recap:
            st.pop("index", None)                           # the cwd project's index is not in the new context
            st.pop("rows", None)                            # nor the map rows
            if src in ("startup", "clear") or not src:      # fresh context: nothing has been shown yet
                shown.clear(), when.clear(), ss.clear(), rpm.clear()
                st.pop("since", None), st.pop("agents", None)
                if self.opts.get("startup_track") and here:
                    paths = list(here)
            else:                                           # compact, resume: most recently shown or touched first
                act = touched(h.get("transcript_path") or "", self.table)
                tracks = [p["track"] for p in self.table]
                cand = [t for t in sorted((set(shown) | set(act) | set(here)) & set(tracks))
                        if t not in here or shown.get(t) != fsig(t)]
                cand = sorted(cand, key=lambda t: (t in here, max(when.get(t, ""), act.get(t, ""))), reverse=True)
                since = st.get("since", "")
                paths = [t for t in cand if t in here or max(when.get(t, ""), act.get(t, "")) > since]
                older = [t.split("#")[0] for t in cand if t not in paths]
                shown.update((t, "cut") for t in cand if t not in paths and t in shown)
                st["since"] = stamp
                core = self.core_text()
                b, note = section(core, lex.lessons_pattern), "\n" + _word(lex, "MORE") % self.core
                lessons = b if len(b) <= LESSONS_MAX else b[:b.rfind("\n", 0, LESSONS_MAX - len(note))] + note
        else:
            prompt, t0 = str(h.get("prompt") or ""), time.time()
            prompt = "" if NOTE.match(prompt) else prompt
            first, force = st.setdefault("start", t0) == t0, bool(self.recall.search(prompt))
            named = self.named(prompt) if prompt else []
            cand = named or (sorted((t for t in shown if t not in self.domain_files.values()), key=lambda t: when.get(t, ""),
                                    reverse=True) + here if force else here if first else [])
            for t in sorted(set(cand), key=cand.index):
                if self.by_track(t) is None:
                    continue
                if first and t in here and t not in named:   # the tools load the cwd project's AGENTS.md themselves
                    shown[t] = fsig(t)
                elif force or shown.get(t) != fsig(t):
                    paths.append(t)
        items = [(t, t.split("#")[0], _word(lex, "HEAD") % t.split("#")[0] + "\n") for t in paths]
        # domain rules: for the projects of each domain among the printed, named and (at startup) cwd tracks
        involved = paths + named + (here if recap or first else [])
        if self.trace is not None:
            self.trace["Matched projects"].update(self.by_track(t)["name"] for t in involved if self.by_track(t))
        bodies = {}
        for d, f in sorted(self.domain_files.items(), reverse=True):
            projs = [t for t in involved if self.by_track(t) and d in self.by_track(t)["domains"]]
            rp = rpm.setdefault(f, {})
            if not projs and not (f in had and src in ("compact", "resume")):
                continue
            lead = recap or shown.get(f) != fsig(f)
            due = sorted({t for t in projs if recap or rp.get(t) != fsig(f)} | (set(rp) if src in ("compact", "resume") else set()))
            body = self.domain_body(f, [(self.by_track(t)["name"], self.by_track(t)["rx"]) for t in due if self.by_track(t)],
                                    lead) if lead or due else ""
            if body:
                items.insert(0, (f, f, _word(lex, "RHEAD") % (d, f) + "\n"))
                bodies[f] = (body, due, "domain:" + d)
            else:
                rp.update((t, fsig(f)) for t in due)
        sc = []
        if self.scenes:
            names = self.in_play(cwd, "", set(shown) | set(named) | set(paths) | set(here))
            new = lambda s: (ss.get(s["name"]) or {}).get("sig") != fsig(s["file"])
            if src == "compact":                            # the rules come again with the next tool call that hits
                ss.clear()                                  # their scene, not all at once here
            elif prompt:
                for k in self.seen(prompt):                 # a worker's request already carries these blocks
                    s = next(x for x in self.scenes if x["name"] == k)
                    ss[k] = {"sig": fsig(s["file"]), "when": stamp}
                task = prompt.split(CTX_END, 1)[1] if is_worker() and CTX_END in prompt else prompt
                sc = [(s, "word") for s in self.uniq([x for x in self.scenes if x["_words"] and x["_words"].search(task)])
                      if new(s) and applies(s, names, self.domains(), self.lex)]
        reserve = min(SCENE_MAX, sum(len(self.view(s)[0]) + 2 for s, why in sc if why == "word")) if sc else 0
        room, rest = TOTAL[tool] - len(lessons and _word(lex, "LHEAD") % self.core + "\n" + lessons) - 200 - reserve, []
        lead = [self.lead] if self.lead else []
        if lead and not recap:
            room -= len(self.lead) + 2
        txt = {}
        for k, _, _ in items:
            txt[k] = bodies[k][0] if k in bodies else track_body(k, lex)
        track_items = [(k, p, hd, txt[k], recap or shown.get(k) != "cut") for k, p, hd in
                       sorted(items, key=lambda x: x[0] in bodies)]
        named_paths = [t for t in paths if t in named]
        reserved, room = reserve_constraints(track_items, named_paths, room, lex)
        plans = self.new_plans(set(paths) | set(here) | set(shown), min(PLAN_MAX, max(0, room)), st)
        room -= sum(len(b) + 2 for b in plans)
        got, room = reserve_keep(track_items, room, lex, reserved)
        # Track layout depends on the named tracks, regardless of whether they have decision files.
        index_room = min(INDEX_MAX * len(named_paths), max(0, room))
        got = fill_other_sections(track_items, got, room - index_room)
        at = {}
        for k, path, head in items:
            p = self.by_track(k)
            scope = bodies[k][2] if k in bodies else ""
            if self.trace is not None:
                if p:
                    self.trace["Matched rules"].update(r["id"] for r in sources.track(p["name"], path, self.lex, lines=txt[k].splitlines())
                                                       if r["kind"] == "constraint")
                elif scope:
                    self.trace["Matched rules"].update(r["id"] for r in sources.markdown_sections(
                        path, scope, "rule", scope + ":rules", skip_must=True, v=self.lex, lines=txt[k].splitlines()))
            if got[k]:
                body, whole = cut(txt[k], path, got[k], lex, list_omitted=k in named_paths)
                out.append(head + body)
                at[k] = len(out)
            else:
                skipped = path
                if k in named_paths:
                    ids = ["S" + m[1] for part, keep in parts(txt[k], lex) if keep
                           for line in part.splitlines() if (m := sources.S_LINE.match(line.strip()))]
                    if ids:
                        skipped += " (" + ", ".join(ids) + ")"
                rest.append(skipped)
                whole = False
            if not whole:
                self.trace_cut(("shortened: " if got[k] else "omitted: ") + path)
            shown[k] = fsig(k) if whole else "cut"
            if k in bodies and whole:
                rpm.setdefault(k, {}).update((t, fsig(k)) for t in bodies[k][1])
            if k not in bodies and not recap:
                when[k] = stamp
        out.extend(plans)
        if plans:
            st.setdefault("plan_blocks", []).extend(plans)
        at["index:"] = len(out)
        note = self.notice(src, here)
        if note:
            out.append(note)
        lists = []
        if rest:
            lists.append((len(out), _word(lex, "REST"), rest))
            out.append(_word(lex, "REST") % lex.hook_path_separator.join(rest))
        at["skip"] = len(out)
        if older:
            lists.append((len(out), _word(lex, "OLDER"), older))
            out.append(_word(lex, "OLDER") % lex.hook_path_separator.join(older))
        if lessons.strip():
            out.append(_word(lex, "LHEAD") % self.core + "\n" + lessons.strip("\n"))
        over = len("\n\n".join(lead + out)) - TOTAL[tool]
        for i, tmpl, names in reversed(lists):             # long lists of left-out paths: cut them to fit the budget
            if over <= 0:
                break
            keep = list(names)
            while keep and len(out[i]) > 0 and over > 0:
                keep.pop()
                line = tmpl % lex.hook_path_separator.join(keep) + _word(lex, "NMORE") % (len(names) - len(keep))
                over -= len(out[i]) - len(line)
                out[i] = line
        if sc:
            left = TOTAL[tool] - len("\n\n".join(lead + out)) - 2 - index_room
            texts, given, missed = self.pack(sc, left)
            out += texts
            for s, why, v, ids in given:
                ss[s["name"]] = {"sig": fsig(s["file"]), "when": stamp}
                self.entries.append((s["name"], ids, len(v), "full", why))
            for s, why, v, ids in missed:
                ss.pop(s["name"], None)
                self.entries.append((s["name"], ids, 0, "line", why))
        if prompt:                                          # map rows, once per context, from what is left
            printed = {k for k, _, _ in items if got.get(k)}
            hits = [x for x in self.map_rows(prompt, {t for t in named if t not in printed}) if x[0] not in st.get("rows", {})]
        if hits:
            left = TOTAL[tool] - len("\n\n".join(lead + out)) - 2 - index_room
            b = _word(lex, "MHEAD") + "\n" + "\n".join(r for _, _, r in hits)
            b = b if len(b) <= min(ROWS_MAX, left) else _word(lex, "MSKIP") % lex.hook_path_separator.join(n[0] for _, n, _ in hits)
            if not b.startswith(_word(lex, "MHEAD")):
                self.trace_cut("map rows: " + ", ".join(k for k, _, _ in hits))
            if len(b) <= left:
                out.append(b)
                if b.startswith(_word(lex, "MHEAD")):
                    st.setdefault("rows", {}).update((k, stamp) for k, _, _ in hits)
        # All indexes share the remaining space and use one source line for the ones that do not fit.
        dec = [(t, self.by_track(t)) for t in paths if got.get(t) or t in named_paths]
        if here and here[0] not in paths and not st.get("index") and not is_worker():
            dec.append(("index:" + here[0], self.by_track(here[0])))
        dec = [(k, p) for k, p in dec if p and not self.m._excluded(os.path.join(p["records"], "DECISIONS.md"))]
        ixs = {k: decisions(p["name"], p["records"], lex=lex) for k, p in dec}
        dec = [(k, p) for k, p in dec if ixs[k][1]]
        room = TOTAL[tool] - len("\n\n".join(lead + out) + "\n")
        gix = share([(k, len(ixs[k][0]) + 2 if ixs[k][0] else 0, ixs[k][1] + 2,
                      len(os.path.join(p["records"], "DECISIONS.md")) + len(lex.hook_path_separator))
                     for k, p in dec], room, lex)
        put, skipped = [], []
        delivered = set()
        for k, p in dec:
            if gix.get(k):
                b = ixs[k][0]
                if gix[k] < len(b) + 2:
                    b = decisions(p["name"], p["records"], gix[k] - 2, lex)[0]
                put.append((at.get(k, at["index:"]), b))
                delivered.update(index_ids(p["name"], b))
            elif k in gix:
                skipped.append(os.path.join(p["records"], "DECISIONS.md"))
            if k in gix and (k.startswith("index:") or gix[k] and k in here):
                st["index"] = stamp
        if skipped:
            put.append((at["skip"], _word(lex, "SKIP") % lex.hook_path_separator.join(skipped)))
        for i, b in reversed(put):
            out.insert(i, b)
        if self.trace is not None:
            matched = self.trace["Matched decisions"]
            for p in [p for _, p in dec] + [self.by_track(t) for t in paths if not got.get(t) and t not in named_paths]:
                path = os.path.join(p["records"], "DECISIONS.md")
                if self.m._excluded(path):
                    continue
                try:
                    _, rows = _decision_rows(p["records"])
                except FileNotFoundError:
                    continue
                matched.update("%s:%s" % (p["name"], d) for _, ids, _, _ in rows for d in ids)
            for rid in matched - delivered:
                self.trace_cut("decision index: " + rid)
        text = "\n\n".join(x for x in lead + out if x)
        task = prompt.split(CTX_END, 1)[-1] if is_worker() else prompt
        targets = here or named
        if task.strip() and targets:
            supplement = self.ranked_decisions(targets[0], task, min(DECISION_MAX, TOTAL[tool] - len(text)) - 2)
            if supplement:
                text = "\n\n".join(filter(None, (text, supplement)))
        room = TOTAL[tool] - len(text) - (2 if text else 0)
        return "\n\n".join(filter(None, (text, self.skill_line(task, st, room))))

    def skill_line(self, task, st, room):
        """Suggest up to two skills, using only the space left after existing context."""
        lex = self.lex
        if (room <= len(lex.hook_skill_line % "") or len("".join(task.split())) < 10
                or len(set(units(task))) < (3 if task.isascii() else 2)):
            return ""
        homes = (expand(s.get("home", "~/harness"), self.m.base) for s in self.m.config.get("sources", [])
                 if s.get("type") == "harness" and s.get("shared", True))
        records = (r for home in homes for path in sources.harness_skill_paths(home)
                   if not self.m._excluded(path) for r in sources.skill_summary(path))
        shown = set(st.get("skills", []))
        items, ids, line = [], [], ""
        for _, r, _ in rank_skills(task, records)[:2]:
            if r["id"] in shown:
                continue
            item = lex.hook_skill_item % (r["title"], " ".join(r["text"].split())[:60])
            candidate = lex.hook_skill_line % lex.hook_skill_separator.join([*items, item])
            if len(candidate) <= room:
                items.append(item)
                ids.append(r["id"])
                line = candidate
        if line:
            st.setdefault("skills", []).extend(ids)
        return line

    def notice(self, src, here):
        """A harness's own lines after the plans (none here)."""
        return ""

    def on_tool(self, h, st):
        """A tool call that hits a scene (command pattern, file glob or operation) gets its rules, once per context (a
        subagent's own), whole or named in one line within TOOL_MAX; a later call that is the scene's operation gets
        the instruction parts of its rules (`short_forms`). An operation without the step its scene row enforces is
        refused (selector.step_gate)."""
        try:
            stop = selector.step_gate(self, h, st)
        except Exception as e:                              # a broken check never stops a tool call
            sys.stderr.write(tx("memo-cross hook: step check ignored: %r\n") % (e,))
            stop = ""
        if stop:
            return stop
        if self.layers:
            before = copy.deepcopy(st)
            if not self.in_run:                             # a host that calls on_tool itself: save() starts the check
                with suppress(Exception):
                    self.want_refresh = selector.index(self).stale()
            try:
                return selector.on_tool(self, h, st)
            except Exception as e:                          # the layered parts never stop a tool call: the rules alone
                sys.stderr.write(tx("memo-cross hook: layered tool hook ignored: %r\n") % (e,))
                st.clear()                                  # a rule it had marked as shown was not shown
                st.update(before)
        texts = self.scene_texts(h, st, TOOL_MAX[self.tool])
        if not texts:
            return ""
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "\n\n".join(texts)}},
                          ensure_ascii=False)

    def scene_texts(self, h, st, room, project_cmd=None):
        """The rule texts of the scenes a tool call hits, within room characters: a scene's full block the first time in
        a context, and after that, when the call is the scene's operation, its short form every time."""
        if not self.scenes:
            return []
        t = h.get("tool_input") if isinstance(h.get("tool_input"), dict) else {}
        name, cmd = str(h.get("tool_name") or ""), t.get("command")
        cmd = " ".join(map(str, cmd)) if isinstance(cmd, list) else cmd if isinstance(cmd, str) else ""
        if name == "Agent":
            cmd = "Agent %s %s" % (t.get("subagent_type") or "", t.get("description") or "")
        paths = [t[k] for k in ("file_path", "notebook_path", "path") if isinstance(t.get(k), str)]
        cwd = h.get("cwd") or (t.get("workdir") if isinstance(t.get("workdir"), str) else "")
        ops_text = operation_texts(name, h.get("tool_input"), cwd)   # Codex's apply_patch input is the patch string itself
        by_cmd = lambda s: bool(cmd and s["_cmd"] and s["_cmd"].search(cmd))
        by_path = lambda s: any(fnmatch.fnmatch(os.path.basename(p), g) or fnmatch.fnmatch(p, g) for p in paths for g in s["paths"])
        due = [] if h.get("agent_id") or not self.layers else st.get("due") or []   # the prompt's scenes, the main context's
        said = self.request_text(h) if self.layers else ""
        by_said = lambda s: bool(said and s["_words"] and s["_words"].search(said))
        ops = {}                                            # scene name: the rule numbers its matching operation rows select
        for s in self.scenes:
            if s["_op"] and all(s["_op"].search(x) for x in ops_text):
                had = ops.get(s["name"], ())
                ops[s["name"]] = None if had is None or s["op_rules"] is None else tuple(sorted({*had, *s["op_rules"]}))
        hits = self.uniq([s for s in self.scenes if by_cmd(s) or by_path(s) or s["name"] in due or by_said(s) or s["name"] in ops])
        if due:
            st["due"] = []
            self.dirty = True
        if not hits and self.trace is None:
            return []
        if name == "Agent":
            project_cmd = cmd
        elif project_cmd is None:
            project_cmd = selector.project_command(t.get("command"))
        names = self.in_play(cwd, project_cmd + " " + " ".join(paths) + " " + said, set(st.get("shown") or {}))
        names |= {n for p in paths for n in [self.m.project_of_path(p)] if n}
        if self.trace is not None:
            self.trace["Matched projects"].update(names)
        if not hits:
            return []
        hits = [s for s in hits if applies(s, names, self.domains(), self.lex)]
        sub = st.setdefault("agents", {}).setdefault(str(h["agent_id"]), {}) if h.get("agent_id") else st
        shown = sub.setdefault("scenes", {})
        new = [s for s in hits if (shown.get(s["name"]) or {}).get("sig") != fsig(s["file"])]
        quiet = {s["name"] for s in new if (shown.get(s["name"]) or {}).get("line") == fsig(s["file"])}
        why = lambda s: "command" if by_cmd(s) else "path" if by_path(s) else "operation" if s["name"] in ops else "word"
        texts, given, missed = self.pack([(s, why(s)) for s in new], room, quiet)
        fresh = {s["name"] for s in new}
        texts += self.short_forms([s for s in hits if s["name"] in ops and s["name"] not in fresh], ops,
                                  room - sum(len(x) + 2 for x in texts))
        named = [x for x in missed if x[0]["name"] not in quiet]
        stamp = now()
        for s, why, v, ids in given:
            shown[s["name"]] = {"sig": fsig(s["file"]), "when": stamp}
            self.entries.append((s["name"], ids, len(v), "context", why))
        self.entries += [(s["name"], ids, 0, "line", why) for s, why, v, ids in named]
        if self.layers:                                     # the one line that names a scene's rules is given once; the rules
            for s, why, v, ids in named:                    # themselves still come whole with the next call that hits the scene
                shown[s["name"]] = {"line": fsig(s["file"]), "when": stamp}   # and has room for them
        if given or named:
            self.dirty = True
        return texts

    # --- a request to a subagent ----------------------------------------------------------------------------
    @staticmethod
    def request_text(h):
        """The text of the request an Agent tool call hands to a subagent ('' for any other call)."""
        t = h.get("tool_input") if isinstance(h.get("tool_input"), dict) else {}
        if h.get("tool_name") != "Agent" or not isinstance(t.get("prompt"), str):
            return ""
        return "%s\n%s" % (t.get("description") or "", t["prompt"])

    def request(self, h):
        """The scenes a request to a subagent hits by its words."""
        text = self.request_text(h)
        return [s for s in self.scenes if text and s["_words"] and s["_words"].search(text)]

    # --- Stop: a failure without a recorded incident ------------------------------------------------------
    def stop(self, h):
        return incident_reason(h, self.lex)

    # --- the brief for a worker's request -----------------------------------------------------------------
    def base(self, d):
        """Dir d's project ('' outside a project): its track's constraints in full, the lookup line, then a domain
        project's moved rules and one source pointer."""
        lex = self.lex
        here = self.here(d)
        if not here:
            return ""
        p = self.by_track(here[0])
        name, root, t, rd = p["name"], p["root"], p["track"], p["records"]
        f = next((self.domain_files[x] for x in sorted(p["domains"]) if x in self.domain_files), "")
        head, look = _word(lex, "BHEAD") % name, ("" if self.m._excluded(os.path.join(rd, "DECISIONS.md")) else lookup(rd, name, lex))
        keep = len(look) + 1 if look else 0
        if f:
            ptrs = [os.path.abspath(f)]
            note = _word(lex, "MORE") % lex.hook_path_separator.join(ptrs)
            keep += len(note) + 1
        room, out = BRIEF_MAX - len(head) - 1 - keep, []
        cs = self.constraints(p, f)
        if f:
            cs = [(l, src) for l, src in cs if src != f]
        pm = max([len(_word(lex, "MORE") % src) + 1 for _, src in cs] or [0])
        for i, (l, src) in enumerate(cs):
            if len(l) + 1 + (pm if i + 1 < len(cs) else 0) > room:
                out.append(_word(lex, "MORE") % src)
                room -= len(out[-1]) + 1
                break
            out.append(l)
            room -= len(l) + 1
        if f:
            ptr = _word(lex, "MORE") % t.split("#")[0]
            if out and out[-1] == ptr:
                ptrs.insert(0, t.split("#")[0])
                room += len(out.pop()) + 1
            kept, note = len(note), _word(lex, "MORE") % lex.hook_path_separator.join(ptrs)
            room += kept - len(note)
            out += [look] if look else []
            s = self.moved(f, name, room)
            if s:
                out.append(s)
            out = [head] + out + [note]
        else:
            out = [head] + ([look] if look else []) + out
        return "\n".join(out) if len(out) > 1 else ""

    def constraints(self, p, f=""):
        """Track constraints and a domain file’s moved rules for the project, with their sources."""
        lex = self.lex
        try:
            body = track_body(p["track"], lex)
        except OSError:
            return []
        out = [(l, p["track"].split("#")[0]) for l in section(body, re.escape(lex.track_constraints)).splitlines()[1:] if l.strip()]
        if f:
            sub = ""
            for l in section(current(read(f), f, lex), re.escape(lex.moved_rules_heading)).splitlines()[1:]:
                m = re.match(r"###\s+" + lex.moved_project_pattern, l)
                if m:
                    sub = m.group(1)
                elif l.strip() and (p["rx"].fullmatch(sub) or p["rx"].search(l)) and l not in [x for x, _ in out]:
                    out.append((lex.moved_project_line % (sub, l) if sub else l, f))
        return out

    def moved(self, f, name, budget):
        """The domain file's moved-rules section within budget: this project's subsection first, whole lines only."""
        lex = self.lex
        try:
            s = section(current(read(f), f, lex), re.escape(lex.moved_rules_heading))
        except OSError:
            return ""
        ps = re.split(r"\n(?=###\s)", s)
        own = [x for x in ps[1:] if (head := re.match(r"###\s+" + lex.moved_project_pattern, x)) and head.group(1) == name]
        lines = "\n".join([ps[0]] + own + [x for x in ps[1:] if x not in own]).splitlines()
        room, out = budget, []
        for l in lines:
            if len(l) + 1 > room:
                break
            out.append(l)
            room -= len(l) + 1
        return "\n".join(out)

    def brief(self, d, text=""):
        """base(d), then the scenes the request text hits (words or command) from what is left of BRIEF_MAX."""
        s = self.base(d)
        if not text:
            return s
        names = self.in_play(d, text, set())
        hit = [(x, "brief") for x in self.uniq([x for x in self.scenes if text and (
            (x["_words"] and x["_words"].search(text)) or (x["_cmd"] and x["_cmd"].search(text)))])
            if applies(x, names, self.domains(), self.lex)]
        texts, given, missed = self.pack(hit, BRIEF_MAX - len(s) - 2)
        self.entries += [(x["name"], ids, len(v), "full", why) for x, why, v, ids in given]
        self.entries += [(x["name"], ids, 0, "line", why) for x, why, v, ids in missed]
        self.log("brief", "", tool="worker")
        return "\n\n".join(([s] if s else []) + texts)

    # --- per-session state and the scene log ----------------------------------------------------------
    def state_path(self, h):
        d = ledger.directory(self.m, self.opts)
        return os.path.join(d, re.sub(r"[^\w.-]", "_", str(h.get("session_id") or "nosession"))[:120] + ".json")

    def load(self, h):
        path = self.state_path(h)
        d = os.path.dirname(path)
        lock = self._lock = None
        try:
            os.makedirs(d, mode=0o700, exist_ok=True)
            lock = open(path + ".lock", "a")
            if fcntl:
                wait_for_lock(fcntl.flock, fcntl.LOCK_EX | fcntl.LOCK_NB, lock, STATE_LOCK_WAIT)
            self._lock = lock
        except OSError:
            if lock is not None:
                with suppress(OSError):
                    lock.close()
        # The file is atomically replaced, so it is safe to read the last snapshot without the lock.
        try:
            with open(path, encoding="utf-8") as f:
                st = json.load(f)
            st = st if isinstance(st, dict) else {}
        except (OSError, ValueError):
            st = {}
        return st, path

    def save(self, st, path, write=True):
        lock, self._lock = self._lock, None
        if lock is None:
            return
        tmp = None
        try:
            if write:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=os.path.dirname(path),
                                                 prefix=".session-", delete=False) as f:
                    tmp = f.name
                    json.dump(st, f, ensure_ascii=False)
                os.replace(tmp, path)
                tmp = None
        except (OSError, UnicodeError):
            pass                                      # advisory state must not suppress the rendered output
        finally:
            if tmp is not None:
                with suppress(OSError):
                    os.unlink(tmp)
            with suppress(OSError):
                lock.close()
        if getattr(self, "layers", False) and not getattr(self, "in_run", False) and getattr(self, "want_refresh", False):
            self.flush_log()                                # after the lock: a detached child brings the index up to date

    def log(self, event, session, tool=None):
        """Queue the scene deliveries to be written after the hook output."""
        entries, self.entries = self.entries, []
        if not entries:
            return
        path = expand(self.opts["scene_log"], self.m.base) if self.opts.get("scene_log") else \
            os.path.join(self.m.state_dir, "scene_log.tsv")
        host = (os.uname()[1] if hasattr(os, "uname") else "host").split(".")[0]
        rows = ["\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in (
            jst(), host, tool or self.tool, event, str(session or "")[:36], s, ",".join(ids), n, how, why)) + "\n"
            for s, ids, n, how, why in entries]
        self._pending_log = (path, rows)

    def flush_log(self, detach=True):
        path, rows = getattr(self, "_pending_log", (None, None))
        self._pending_log = (None, None)
        refresh = getattr(self, "layers", False) and getattr(self, "want_refresh", False)
        self.want_refresh = False
        if not path and not refresh:
            return
        slot = None
        if detach and hasattr(os, "fork"):
            slot = _writer_slot()
            if slot is None:
                return
            try:
                sys.stdout.flush()
                sys.stderr.flush()
                pid = os.fork()
            except OSError:
                slot.close()
                return
            if pid:
                slot.close()
                return
        try:
            if slot is not None:
                os.setsid()
                null = os.open(os.devnull, os.O_RDWR)
                try:
                    for fd in (0, 1, 2):                     # the client waits until all copies of stdout are closed
                        os.dup2(null, fd)
                finally:
                    if null > 2:
                        os.close(null)
            if refresh:                                     # re-read the records that changed, after the output
                with suppress(Exception):
                    ix = selector.index(self)
                    ix.close()
                    ix.refresh()
                    ix.close()
            if rows:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "a", encoding="utf-8") as f:
                    try:
                        import fcntl
                        end = time.monotonic() + 2              # a lock left held on NFS must not keep the child
                        while True:
                            try:
                                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                break
                            except OSError:
                                if time.monotonic() >= end:
                                    break                       # write without it, as when locking fails
                                time.sleep(0.05)
                    except ImportError:
                        pass
                    f.write(("\t".join(LOGCOLS) + "\n" if os.fstat(f.fileno()).st_size == 0 else "") + "".join(rows))
        except Exception:
            pass
        finally:
            if slot is not None:
                os._exit(0)


def _writer_slot():
    if fcntl is None:
        return None
    try:
        # All hook configurations on the host share the same per-user cap.
        root = private_local_dir("/tmp", "memo-cross-hook-writers")
        for i in range(MAX_LOG_WRITERS):
            try:
                return local_lock(root / ("%d.lock" % i), wait=False)
            except BlockingIOError:
                continue
    except OSError:
        pass
    return None


# --- helpers shared by the events ------------------------------------------------------------------------

def touched(tr, table):
    """{track: time of the last tool call (not tool output) in the transcript that names its project's dir}."""
    last, rx = {}, [(p["track"], re.compile(re.escape(p["root"]) + r"(?![A-Za-z0-9_.-])")) for p in table]
    try:
        with open(tr, "rb") as f:
            f.seek(max(0, os.path.getsize(tr) - (16 << 20)))
            for x in f:
                if not re.search(rb'"type": ?"(tool_use|function_call|custom_tool_call|local_shell_call)"', x):
                    continue
                try:
                    d = json.loads(x.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                pl = d.get("payload") or {}
                if d.get("type") == "assistant":                # Claude: tool_use blocks (results are user lines)
                    calls = [c.get("input") for c in (d.get("message") or {}).get("content") or []
                             if isinstance(c, dict) and c.get("type") == "tool_use"]
                elif d.get("type") == "response_item" and isinstance(pl, dict) and pl.get("type") in (
                        "function_call", "custom_tool_call", "local_shell_call"):
                    calls = [pl.get("arguments"), pl.get("input"), pl.get("action")]   # Codex
                else:
                    continue
                s = json.dumps(calls, ensure_ascii=False)
                for t, r in rx:
                    if r.search(s):
                        last[t] = str(d.get("timestamp") or "")
    except (OSError, TypeError):
        pass
    return last


GUARD = re.compile(r"PreToolUse:\w+ hook error")
STOP_TEXT = {      # the Stop reason and its signs (a harness can give its own wording)
    "guard": "a hook refused a tool call",
    "deploy": "a deploy was refused",
    "self": "you stated an error of your own (%s)",
    "join": "; ",
    "reason": JA.stop_reason,
}
_STOP_DEFAULT = dict(STOP_TEXT)
SELF = JA.self_errors       # the Japanese phrases, for a harness whose own Stop check reads them (lex.self_errors here)
DISMISS = re.compile(r"incident で(?:は)?ない[：:]|not an incident:", re.I)
RECORDED = re.compile(r"record\W{0,4}incident")


def is_deploy(cmd):
    """Whether a Bash command runs a deploy (a harness can give a parser of its own)."""
    return bool(re.search(r"(^|[\s;&|(/])deploy(\s|$)", cmd))
TURN_TAIL = 8 * 1024 * 1024


def last_turn(path):
    """The transcript entries of the last turn: from the last user prompt (text, not a tool result) to the end."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - TURN_TAIL))
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    rows = []
    for line in data.split("\n")[1 if size > TURN_TAIL else 0:]:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            rows.append(d)
    start = 0
    for i, d in enumerate(rows):
        if d.get("type") != "user" or d.get("isMeta"):
            continue
        c = (d.get("message") or {}).get("content")
        if isinstance(c, str) or isinstance(c, list) and c and all(isinstance(b, dict) and b.get("type") == "text" for b in c):
            start = i
    return rows[start:]


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(_text_of(b.get("text") if b.get("type") == "text" else b.get("content")) for b in content if isinstance(b, dict))
    return ""


def incident_reason(h, lex=JA):
    """The reason to send a Claude turn back, or '' when it shows no unrecorded failure (as incident_check.py)."""
    if h.get("stop_hook_active") or any(os.environ.get(k) for k in QUIET_ENV) or is_worker():
        return ""
    path = h.get("transcript_path")
    if not isinstance(path, str) or not os.path.isfile(path):
        return ""
    said, recorded, results, deploys, refused = [], False, [], set(), False
    for d in last_turn(path):
        for b in (d.get("message") or {}).get("content") or []:
            if not isinstance(b, dict):
                continue
            if d.get("type") == "assistant" and b.get("type") == "text":
                said.append(b.get("text") or "")
            elif d.get("type") == "assistant" and b.get("type") == "tool_use":
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                if RECORDED.search(json.dumps(inp, ensure_ascii=False)):
                    recorded = True
                cmd = inp.get("command")
                if b.get("name") == "Bash" and isinstance(cmd, str) and is_deploy(cmd):
                    deploys.add(b.get("id"))
            elif b.get("type") == "tool_result":
                output = _text_of(b.get("content"))
                results.append(output)
                refused |= b.get("tool_use_id") in deploys and bool(re.search(r"(?m)^deploy: refused(?:\s|$)", output))
    text, out = "\n".join(said), "\n".join(results)
    if recorded or DISMISS.search(text):
        return ""
    stop = STOP_TEXT if lex.language == "ja" and STOP_TEXT != _STOP_DEFAULT else dict(
        guard=lex.stop_guard, deploy=lex.stop_deploy, self=lex.stop_self, join=lex.stop_join, reason=lex.stop_reason)
    signs = []
    if GUARD.search(out):
        signs.append(stop["guard"])
    if refused:
        signs.append(stop["deploy"])
    low = text.lower()
    words = [w for w in lex.self_errors if w in low]
    if words:
        signs.append(stop["self"] % lex.id_separator.join(words[:3]))
    if not signs:
        return ""
    return stop["reason"] % stop["join"].join(signs)


# --- scene definitions ----------------------------------------------------------------------------------

def _tsv(path):
    """The rows ({column: cell}) of a TSV file with a header row (comment lines skipped); [] if unreadable."""
    lines = [l for l in (sources.read_lines(path) or []) if l.strip() and not l.startswith("#")]
    if not lines:
        return []
    cols = [c.strip() for c in lines[0].split("\t")]
    return [dict(zip(cols, [c.strip() for c in l.split("\t")] + [""] * len(cols))) for l in lines[1:]]


def harness_scenes(home, lex=JA):
    """The rows of the harness's scenes.tsv as scenes."""
    out = []
    tsv = os.environ.get("HARNESS_SCENES") or os.path.join(home, "scenes.tsv")
    root = os.path.dirname(os.path.abspath(tsv))          # relative sources are under the table directory
    for r in _tsv(tsv):
        src = r.get(lex.scene_source) or ""
        if not r.get(lex.scene_name) or not src:
            continue
        f, _, sec = src.partition("#")
        out.append({"name": r[lex.scene_name], "prompt": r.get(lex.scene_prompt, ""), "command": r.get("command", ""),
                    "paths": (r.get("path") or "").split(), "projects": r.get("project", "*"),
                    "operation": r.get(lex.scene_operation, ""), "step": r.get(lex.scene_step, ""),
                    "file": f if f.startswith("/") else os.path.join(root, f), "section": sec.strip()})
    return out


def config_scenes(m):
    out = []
    for s in m.config.get("scenes", []):
        f, _, sec = str(s.get("rules", "")).partition("#")
        paths = s.get("paths", [])
        out.append({"name": s.get("name", ""), "prompt": s.get("prompt", ""), "command": s.get("command", ""),
                    "paths": paths.split() if isinstance(paths, str) else list(paths),
                    "operation": s.get("operation", ""), "step": s.get("step", ""),
                    "projects": s.get("projects", "*"), "file": expand(f, m.base) if f else "", "section": sec.strip()})
    return out


OP_RULES = re.compile(r"\s*(\d+(?:\s*[,，]\s*\d+)*)\s*:\s*(\S.*)$", re.S)   # "5: pattern", "2,8: pattern"
STEP_MODE = re.compile(r"\s*(?:(stop)\s*:\s*)?(?:(each|context)\s*:\s*)?(\S.*)$", re.S)   # "[stop:][each:|context:]pattern"


def compile_scenes(scenes):
    """The scenes whose patterns compile. Beside the trigger patterns, a scene can have an operation (the tool calls its
    rules govern: `_op`, with `op_rules`, the rule numbers to show, or None for all) and a step (the tool call that must
    come before such an operation: `_step`, with `step_mode` "context" (earlier in the same context) or "each" (after
    the previous operation of the same row), and `step_stop` when the step column starts with `stop:`, so that the
    hook refuses such an operation without its step). Both match operation_text()."""
    out = []
    for s in scenes:
        if not s["name"] or not s["file"]:
            continue
        op, step = str(s.get("operation") or "").strip(), str(s.get("step") or "").strip()
        m, k = OP_RULES.match(op), STEP_MODE.match(step)
        s["op_rules"] = tuple(int(n) for n in re.split(r"\s*[,，]\s*", m.group(1).strip())) if m else None
        s["step_stop"], s["step_mode"] = bool(k and k.group(1)), (k.group(2) if k and k.group(2) else "context")
        try:        # re.A: \b and \w are ASCII, so 「hostの」 and 「jobを」 end a word
            s["_words"] = re.compile(s["prompt"], re.I | re.A) if s["prompt"] else None
            s["_cmd"] = re.compile(s["command"], re.I | re.A) if s["command"] else None
            # re.S: a command of several lines is one operation; ^ is the start of the tool name
            s["_op"] = re.compile(m.group(2) if m else op, re.I | re.A | re.S) if op else None
            s["_step"] = re.compile(k.group(3), re.I | re.A | re.S) if step else None
        except re.error:
            continue
        out.append(s)
    return out


def operation_text(name, t):
    """One string for a tool call, which the operation and step patterns of a scene match: the tool name, a space, and
    its target. The target is the command of a shell call; the file paths of a call that reads or writes files (also
    the paths in a patch and the files of a publish); the subagent type and description of an Agent call; the skill of
    a Skill call; the query or URL of a search or fetch. A call with none of these is its name alone."""
    name = str(name or "")
    if isinstance(t, str):                                  # Codex sends apply_patch's patch as the whole input
        t = {"patch": t}
    t = t if isinstance(t, dict) else {}
    parts = []
    cmd = t.get("command", t.get("cmd"))
    if name == "apply_patch":
        patch = next((t[k] for k in ("patch", "command", "input") if isinstance(t.get(k), str)), "")
        parts += selector.PATCH_FILE.findall(patch)
    elif isinstance(cmd, list):
        parts.append(" ".join(map(str, cmd)))
    elif isinstance(cmd, str):
        parts.append(cmd)
    if name == "Agent":
        parts += [str(t.get("subagent_type") or ""), str(t.get("description") or "")]
    if name == "Skill" and t.get("skill"):
        parts.append(str(t["skill"]))
    parts += [t[k] for k in ("file_path", "notebook_path", "path") if isinstance(t.get(k), str)]
    for f in t.get("files") if isinstance(t.get("files"), list) else []:
        if isinstance(f, dict):
            parts += [str(f[k]) for k in ("path", "as") if isinstance(f.get(k), str)]
        elif isinstance(f, str):
            parts.append(f)
    if not parts:
        parts += [str(t[k]) for k in ("query", "url") if isinstance(t.get(k), str)]
    return " ".join([name] + [p.strip() for p in parts if p and p.strip()])


def operation_texts(name, t, cwd=""):
    """operation_text(), and for a shell command run in a known directory, also the text with its relative file
    operands as absolute paths. A scene's operation pattern hits a call only when it matches every text, so a relative
    path meets the exclusions written for absolute paths (the README of a dated directory)."""
    texts = [operation_text(name, t)]
    d = t if isinstance(t, dict) else {}
    key = "command" if "command" in d else "cmd"
    if cwd and isinstance(d.get(key), str) and name != "apply_patch":
        cmd = selector.absolute_command(d[key], cwd)
        if cmd != d[key].replace("\\\n", ""):
            texts.append(operation_text(name, dict(d, **{key: cmd})))
    return texts


def scene_rules(s, lex=JA):
    """The non-empty, active lines of a scene's required-rules section (inside its named section when it has one)."""
    try:
        text = read(s["file"])
    except OSError:
        return []
    if s["section"]:
        text = sect(text, s["section"], lex)
    return [l for l in sect(text, lex.must_heading, lex).split("\n")[1:] if l.strip() and active(l, lex)]


DATE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}|\d{4}年")     # a date inside a parenthesized group
OPENS, CLOSES = "（(", "）)"


def paren_groups(text):
    """The (start, end) spans of the outermost parenthesized groups of text, full-width and ASCII, nested or mixed;
    an unclosed group is no group."""
    out, depth, start = [], 0, 0
    for i, c in enumerate(text):
        if c in OPENS:
            if not depth:
                start = i
            depth += 1
        elif c in CLOSES and depth:
            depth -= 1
            if not depth:
                out.append((start, i + 1))
    return out


def unparen(text, keep=lambda inside: False):
    """text without its outermost parenthesized groups, except a group whose inside keep() accepts: that one stays,
    with the groups inside it treated the same way."""
    out, at = [], 0
    for a, b in paren_groups(text):
        out.append(text[at:a])
        if keep(text[a + 1:b - 1]):
            out.append(text[a] + unparen(text[a + 1:b - 1], keep) + text[b - 1])
        at = b
    return "".join(out) + text[at:]


def rule_instruction(line, lex=JA):
    """The instruction part of a rule line. An incident line, "what went wrong (when) → what to do (when 「quote」)",
    gives what follows its first arrow; a line with a sentence before its arrow, or with no arrow, stays whole. The
    parenthesized groups that hold a date (when it happened, the user's words) are left out."""
    s = line.strip()
    s = s[2:] if s.startswith("- ") else s
    before, arrow, after = s.partition("→")
    head = unparen(before).strip()
    if arrow and not ("。" in head if lex.language == "ja" else ". " in head or head.endswith(".")):
        s = after
    s = unparen(s, lambda inside: not DATE.search(unparen(inside)))
    s = re.sub(r"[ \t\u3000]+(?=。)|[ \t]+(?=\.(?:\s|$))", "", s)     # the space a group left before a sentence end
    return re.sub(r" {2,}", " ", s).strip()


def applies(s, names, domains, lex=JA):
    """Whether a scene's project column (a wildcard, project names or a domain) admits the projects in play."""
    spec = str(s.get("projects") or "*").strip()
    if spec in ("", "*"):
        return True
    for w in [w.strip() for w in re.split(r"[,、]", spec) if w.strip()]:
        for prefix in (lex.map_domain + "=", "domain="):
            if w.startswith(prefix) and any(w[len(prefix):] in domains.get(n, ()) for n in names):
                return True
        if w in names:
            return True
    return False


def mentions(text, name):
    """Whether text names ``name``: as a whole word for ASCII names, as a substring otherwise."""
    if not name or len(name) < 2:
        return False
    if name.isascii():
        return re.search(r"(?<![A-Za-z0-9_\-])%s(?![A-Za-z0-9_\-])" % re.escape(name), text, re.I) is not None
    return name in text


def _glob(pattern):
    import glob
    return glob.glob(pattern)


# --- entry points -------------------------------------------------------------------------------------------

def _memory(memory_or_config):
    if isinstance(memory_or_config, Memory):
        return memory_or_config
    if isinstance(memory_or_config, dict):
        return Memory(memory_or_config, "config")
    return Memory(config_path=memory_or_config)


def main(tool, config_path=None, stdin=None, stdout=None):
    """`memo-cross hook claude|codex|agy`: the hook's JSON on stdin, the output on stdout; always 0."""
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    hk = None
    try:
        h = json.loads(stdin.read().decode("utf-8", "replace"))
        if not isinstance(h, dict):
            return 0
        hk = Hook(_memory(config_path), tool)
        if tool == "agy":
            from . import agy
            out = agy.run(hk, h)
        else:
            out = hk.run(h)
        if out:
            stdout.write((out + "\n").encode("utf-8"))
            stdout.flush()
    except Exception as e:                                  # never break the prompt or the tool call
        sys.stderr.write(tx("memo-cross hook: ignored an internal error: %r\n") % (e,))
    if hk is not None:
        try:
            hk.flush_log(detach=stdout is sys.stdout.buffer)
        except Exception as e:
            sys.stderr.write(tx("memo-cross hook: scene log ignored: %r\n") % (e,))
    return 0


def dry_run(tool, config_path, prompt, cwd, tool_command=None):
    """Show the actual prompt and optional tool hook output for a fresh, in-memory session."""
    try:
        hk = Hook(_memory(config_path), tool, preview=True)
        st = {}
        events = [("UserPromptSubmit", hk.event("UserPromptSubmit", {"cwd": cwd, "prompt": prompt}, st))]
        if tool_command is not None:
            h = {"cwd": cwd, "tool_name": "exec_command" if tool == "codex" else "Bash",
                 "tool_input": {"command": tool_command}}
            out = hk.on_tool(h, st)
            from . import agy                               # reads both a refusal and plain context
            events.append(("PreToolUse", agy.denial(out) or agy.context(out)))
    except (OSError, ValueError) as e:
        print(tx("memo-cross hook: %s") % e, file=sys.stderr)
        return 2
    for _, ids, _, how, _ in hk.entries:
        hk.trace["Matched rules"].update(ids)
        if how == "line":
            for rid in ids:
                hk.trace_cut("scene rule: " + rid)
    print(tx("Hook output: %d characters total") % sum(len(text) for _, text in events))
    for event, text in events:
        limit = TOTAL[tool] if event == "UserPromptSubmit" else TOOL_MAX[tool]
        print(tx("\n## %s (%d characters, limit %d)") % (event, len(text), limit))
        if text:
            print(text)
    for label in ("Matched projects", "Matched rules", "Matched decisions", "Cut for size"):
        print("\n## " + tx(label))
        print("\n".join("- " + item for item in sorted(hk.trace[label])) or tx("(none)"))
    return 0


def brief_main(d, with_text=False, config_path=None, stdin=None, stdout=None):
    """`memo-cross brief <dir> [-]`: the brief for a worker's request (with -, the request text on stdin); always 0."""
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    hk = None
    try:
        text = stdin.read().decode("utf-8", "replace") if with_text else ""
        hk = Hook(_memory(config_path), "codex")
        s = hk.brief(d, text)
        if s:
            stdout.write((s + "\n").encode("utf-8"))
            stdout.flush()
    except Exception as e:                                  # never break the worker's request
        sys.stderr.write(tx("memo-cross brief: ignored an internal error: %r\n") % (e,))
    if hk is not None:
        try:
            hk.flush_log(detach=stdout is sys.stdout.buffer)
        except Exception as e:
            sys.stderr.write(tx("memo-cross brief: scene log ignored: %r\n") % (e,))
    return 0


def register(sub):
    """Add the `hook` and `brief` subcommands to an argparse subparsers object."""
    s = sub.add_parser("hook", help=tx("run as a Claude Code, Codex or agy hook (the hook's JSON on stdin)"))
    s.add_argument("tool", choices=["claude", "codex", "agy"])
    s.add_argument("--dry-run", action="store_true", help=tx("preview hook output in a fresh session"))
    s.add_argument("--prompt", help=tx("text for UserPromptSubmit in a dry run"))
    s.add_argument("--cwd", help=tx("working directory for a dry run (default: current directory)"))
    s.add_argument("--tool-command", help=tx("also preview a PreToolUse event for this command"))
    s = sub.add_parser("brief", help=tx("the constraints, decision lookup and scene rules to put before a worker's request"))
    s.add_argument("dir", help=tx("a directory inside the project the worker works on"))
    s.add_argument("stdin", nargs="?", choices=["-"], help=tx("read the request text from stdin (scene rules it hits)"))


def run(memory_or_config, args):
    """Run a subcommand of COMMANDS with parsed args (memory_or_config: a Memory, a config dict or a config path)."""
    if args.cmd == "hook":
        if args.dry_run:
            return dry_run(args.tool, memory_or_config, args.prompt, expand(args.cwd) or os.getcwd(), args.tool_command)
        return main(args.tool, memory_or_config)
    if args.cmd == "brief":
        return brief_main(args.dir, args.stdin == "-", memory_or_config)
    raise ValueError(tx("not a hook command: %s") % args.cmd)
