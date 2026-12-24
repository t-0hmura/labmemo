"""The layered hook: one selector decides what enters the context, when, and in which form.

Four layers, each with its own moment and form (the caps are defaults; `hook.layers` in the configuration changes them):

- state: the project in work (purpose, constraints, open work, the newest status entries). Printed when the session
  enters a project, after a compaction (after a resume only if the track changed), and on the recall words. Body text, 6,000 characters.
  After a compaction it is short: the constraints that concern what the user said in full, the others by ID and leading
  phrase, 1,500 characters of full text. A track Claude Code loads or attaches itself gets a one-line notice instead.
- required rules: the rules of a scene, verbatim, right before the tool call that hits the scene, once per context;
  at each later tool call that is the scene's operation, the instruction part of its rules (400 characters).
- references: decisions, knowledge files, shelf papers, skills and other projects, one line each (kind, name, title,
  path). Printed when a prompt or a tool input names one. Five lines, 600 characters.
- statements: what the user said and answered in this session, verbatim, given back after a compaction.

An ordinary prompt gets nothing. A project that is only named is a one-line reference, never a body.
"""

import fnmatch
import hashlib
import json
import os
import re
import time

from . import CONSOLE_SCRIPT, ledger, sources
from .text import Index, normalize
from .i18n import tx
from .words import LITERATURE_WORDS

HANDED = 600                      # seconds a request handed back may take to come again and go through
DEFAULTS = {"hold": True, "state_max": 6000, "state_entries": 2, "rule_max": 4000, "ref_lines": 5, "ref_max": 600,
            "ledger_max": 4000, "ask_work": 0.4, "enter_named": 2,
            "recall_lines": 8, "recall_min": 0.2, "recall_skill_min": 0.33, "keyword_hits": 1,
            "literature_words": LITERATURE_WORDS, "op_max": 400, "compact_state_max": 1500,
            "clear_ratio": 1.5, "clear_calls": 30, "clear_events": 3}
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
ASK_TOOLS = {"AskUserQuestion", "request_user_input"}
FETCH_TOOLS = {"WebSearch", "WebFetch"}
FETCH_CMD = re.compile(r"(?<![\w-])(curl|wget|paper-fetch|fetch_paper(?:\.py)?)(?![\w-])")
SHOW_CMD = re.compile(r"(?<![\w-])(cat|head|tail|sed|less|bat|nl)(?![\w-])")
RUNS_IN = r"(?:(?<![\w-])(?:cd|pushd)|(?<!\S)-C)[ \t]+[\"']?%s(?![A-Za-z0-9_.-])"    # a command that changes into a directory
PATCH_FILE = re.compile(r"^\*\*\* (?:(?:Update|Add|Delete) File:|Move to:) ([^\r\n]+)", re.M)
SHELL_PART = re.compile(
    r"""(?P<redirect>[0-9]*(?:<<<|<<-|<<|<>|<&|<|&>>?|>&|>\||>>?))"""
    r"""|(?P<separator>&&|\|\||[\n();|&])|\#[^\n]*"""
    r"""|(?P<word>(?:'[^']*'|"(?:\\.|[^"\\])*"|`[^`]*`|\\.|[^\s'"\x60\\;&|<>()])+)"""
    r"""|(?P<invalid>[^\s])"""
)
SHELL_QUOTE = re.compile(r'''\\.|'[^']*'|"(?:\\.|[^"\\])*"''')
SUBSTITUTION = re.compile(r"\\.|(\$\()(?!\()")
PREFIX_OPTIONS = {"env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
                  "time": {"-f", "--format", "-o", "--output"},
                  "timeout": {"-k", "--kill-after", "-s", "--signal"}}
INTERPRETER = re.compile(r"python(?:[23](?:\.\d+)?)?|bash|sh|zsh|perl|Rscript|node")
INLINE_CODE = {"python": {"-c", "-m"}, "perl": {"-e", "-E"}, "node": {"-e", "-p", "--eval", "--print"},
               "Rscript": {"-e"}, "sbatch": {"--wrap"}}
VALUE_OPTIONS = {
    "cp": "-t --target-directory -S --suffix",
    "mv": "-t --target-directory -S --suffix",
    "ln": "-t --target-directory -S --suffix",
    "install": "-t --target-directory -S --suffix -m --mode -o --owner -g --group --strip-program",
    "truncate": "-s --size -r --reference",
    "touch": "-d --date -r --reference -t",
    "sed": "-e --expression -f --file -l --line-length",
    "python": "-W -X --check-hash-based-pycs",
    "perl": "-I -M -m",
    "node": "-r --require --import --loader --experimental-loader",
    "qsub": "-a -A -c -C -d -D -e -F -j -J -k -l -m -M -N -o -p -P -q -r -S -t -u -v -W",
    "sbatch": "-A -a -b -c -C -d -D -e -G -i -J -L -M -m -n -N -o -p -q -S -t -w -x "
              "--account --array --chdir --cpus-per-task --dependency --error --export --gres --gpus --job-name "
              "--mem --mem-per-cpu --nodes --ntasks --ntasks-per-node --output --partition --qos --time",
    "bsub": "-J -P -q -n -o -oo -e -eo -W -M -R -m -cwd -env",
}
FAIL_WHAT = 60                    # characters of what was tried, in a failure line
ID_REF = re.compile(r"(?<![A-Za-z0-9_/.\-])([DS])(\d{1,4})(?![A-Za-z0-9_])")    # D12 and petase-path:D12
CLAUDE_OWN = ("CLAUDE.md", os.path.join(".claude", "CLAUDE.md"), "CLAUDE.local.md")   # where these exist, Claude Code reads them, not AGENTS.md
SAID_MAX = 2000                   # characters of the user's statements the short state ranks the constraints against
PHRASE_END = re.compile(r"[、，。；;]|[,.](?=\s|$)")   # where a leading phrase ends ("0.5" and "1,500" go on)
ITEM_MARK = re.compile(r"^\s*(?:[-*]|\d+\.)\s+")       # a list item's mark
MOVED_TAG = re.compile(r"\s*([〔\[][^〔〕\[\]]*[〕\]])\s*$")   # the source that ends a moved rule ("〔8yh1 S1〕")


def cfg(hk, k):
    return (hk.opts.get("layers") or {}).get(k, DEFAULTS[k])


def index(hk):
    ix = getattr(hk, "_ix", None)
    if ix is None:
        from .index import RefIndex

        ix = hk._ix = RefIndex(hk.m)
    return ix


def file_date(path):
    try:
        return time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(path)))
    except (OSError, ValueError, OverflowError):
        return ""


# --- state ---------------------------------------------------------------------------------------------

def client_loads(hk, t):
    """True when Claude Code itself loads track t at the start of the session and again after a compaction, so the
    hook does not print the same file a second time. Claude Code (v2.1.277 or later) reads every AGENTS.md in the
    directory the session started in and the directories above it, unless a CLAUDE.md, .claude/CLAUDE.md or
    CLAUDE.local.md exists there or above; then it reads the AGENTS.md only through an @AGENTS.md import
    (https://code.claude.com/docs/en/memory#agents-md). A track in a subdirectory is loaded only when the agent reads
    a file there, which is after the hook (client_attaches)."""
    start, path = os.environ.get("CLAUDE_PROJECT_DIR") or "", t.split("#")[0]
    if (hk.tool != "claude" or hk.opts.get("native_track", "auto") != "auto" or os.path.basename(path) != "AGENTS.md"
            or not os.path.isabs(start)):
        return False
    start, root = os.path.realpath(start), os.path.realpath(os.path.dirname(path))
    if start != root and not start.startswith(os.path.join(root, "")):
        return False
    return reads_agents(root, claude_own(start, up=True))


def client_attaches(hk, t):
    """True when Claude Code attaches track t by itself once the agent reads a file in its directory, and again on the
    first such read after a compaction, so that outside a compaction the hook does not print the same file a second
    time: an AGENTS.md or CLAUDE.md in a directory below the one the session started in, that no `claudeMdExcludes`
    pattern of the user's or the project's Claude Code settings names. An AGENTS.md is attached only when no CLAUDE.md
    takes its place in its own directory, or in the start directory and above (https://code.claude.com/docs/en/memory).
    The start directory and the ones above it are client_loads()."""
    start, path = os.environ.get("CLAUDE_PROJECT_DIR") or "", t.split("#")[0]
    name = os.path.basename(path)
    if (hk.tool != "claude" or hk.opts.get("native_track", "auto") != "auto" or name not in ("AGENTS.md", "CLAUDE.md")
            or not os.path.isabs(start)):
        return False
    start, root = os.path.realpath(start), os.path.realpath(os.path.dirname(path))
    if not root.startswith(os.path.join(start, "")):
        return False
    if name == "AGENTS.md" and not reads_agents(root, claude_own(root) + claude_own(start, up=True)):
        return False
    files = {os.path.abspath(path), os.path.realpath(path)}
    return not any(fnmatch.fnmatchcase(f, g) for g in md_excludes(start) for f in files)


def claude_own(d, up=False):
    """The CLAUDE.md, .claude/CLAUDE.md and CLAUDE.local.md files of directory d (and of the directories above it with
    up), which Claude Code reads in place of an AGENTS.md. The user's own ~/.claude/CLAUDE.md loads beside AGENTS.md and
    does not count."""
    user = os.path.realpath(os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "CLAUDE.md"))
    own = []
    while True:
        own += [f for f in (os.path.join(d, n) for n in CLAUDE_OWN) if os.path.isfile(f) and os.path.realpath(f) != user]
        if not up or os.path.dirname(d) == d:
            return own
        d = os.path.dirname(d)


def reads_agents(root, own):
    """Whether Claude Code reads the AGENTS.md of directory root, given the CLAUDE files own that would take its place:
    when there are none, or when one in root imports it with @AGENTS.md."""
    return not own or any(os.path.dirname(f) in (root, os.path.join(root, ".claude")) and "@AGENTS.md" in _text(f) for f in own)


def md_excludes(start):
    """The `claudeMdExcludes` glob patterns of the user's Claude Code settings and of the project's settings in the
    start directory (the lists add up)."""
    user = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    out = []
    for f in (os.path.join(user, "settings.json"), os.path.join(start, ".claude", "settings.json"),
              os.path.join(start, ".claude", "settings.local.json")):
        try:
            v = json.loads(_text(f) or "{}").get("claudeMdExcludes")
        except (ValueError, AttributeError):
            continue
        out += [g for g in v if isinstance(g, str) and g] if isinstance(v, list) else []
    return out


def _text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def moved_rules(hk, p):
    """(the domain's rules file, the lines it holds for project p): the rules moved there from the project's track."""
    f = next((hk.domain_files[x] for x in sorted(p["domains"]) if x in hk.domain_files), "") if p else ""
    return f, [line for line, src in hk.constraints(p, f) if src == f] if f else []


def state_extras(hk, p):
    """Project rules and decision lookup that live outside its track."""
    from . import hook as H
    if not p:
        return "", ""
    rules, look = "", ""
    f, moved = moved_rules(hk, p)
    if moved:
        rules = "## %s · %s\n%s" % (hk.lex.moved_rules_heading, f, "\n".join(moved))
    if not hk.m._excluded(os.path.join(p["records"], "DECISIONS.md")):
        look = H.lookup(p["records"], p["name"], hk.lex)
    return rules, look


def hook_state(hk, t, budget, *, compact=False, said=""):
    """What a hook prints for the project of track t. A short notice with the lines that are not in the track (the
    decision lookup and the domain's rules) when Claude Code loads the track itself, or attaches it when a file in its
    directory is read (not after a compaction: Claude Code attaches it again only on the next such read). Else the
    short state after a compaction (ranked against what the user said), and the state elsewhere."""
    try:
        notice = (hk.lex.layer_native_track if client_loads(hk, t)
                  else hk.lex.layer_attach_track if not compact and client_attaches(hk, t) else "")
        if notice:
            p = hk.by_track(t)
            rules, look = state_extras(hk, p)
            short = "\n".join(x for x in (notice % (p["name"] if p else "-", t.split("#")[0]), look, rules) if x)
            if len(short) <= budget:
                return short
    except Exception:                                      # the shortcut must never suppress the state on error
        pass
    return short_state(hk, t, budget, said) if compact else state_text(hk, t, budget)


def state_head(hk, p, path, conflict=True):
    """The title lines of a state: the project, its track and the track's date, then the record-conflict line."""
    lex = hk.lex
    head = lex.layer_state_head % (p["name"] if p else path, path)
    date = file_date(path)
    if date:
        head += " · " + lex.layer_state_date % date
    return head + ("\n" + lex.record_conflict + "\n" + lex.record_naming if conflict else "")


def objections(hk, tracks, st):
    """A line for each project in play whose open objections the current user may settle (users.py), once per context and
    count; or what is wrong with the user name or USERS.md."""
    from . import users
    told, out = st.setdefault("objections", {}), []
    for p in filter(None, map(hk.by_track, dict.fromkeys(tracks))):
        try:
            n = users.waiting(hk.m, p["name"])
            line = hk.lex.conflicts_session % (n, p["name"], p["name"]) if n else ""
        except (ValueError, OSError, KeyError) as e:
            line = "labmemo: %s" % e
        if line != told.get(p["name"], ""):
            told[p["name"]] = line
            out.append(line)
    return "\n".join(x for x in out if x)


def leading_phrase(text, width=40):
    """The text up to its first 、，。；; (or , . before a space or the end) or width characters, whichever comes first,
    with … when the rest is cut."""
    s = " ".join(text.split())
    m = PHRASE_END.search(s)
    if m and 0 < m.start() <= width:
        return s[:m.start()].rstrip() + ("…" if s[m.end():].strip() else "")
    return s[:width].rstrip() + ("…" if len(s) > width else "")


def concerned(texts, said):
    """The indices of the texts that concern what the user said, best first: a positive score in a text.Index of the
    texts and at least two search units in common."""
    if not said.strip() or not texts:
        return []
    ix = Index()
    for i, x in enumerate(texts):
        ix.add(i, x)
    return [i for score, i, hits in ix.search(said) if score > 0 and len(set(hits)) >= 2]


def said_since(hk, h, st):
    """What the user said since the previous compaction, newest first (the ledger rows statements() gives back), within
    SAID_MAX characters: the text the short state ranks the constraints against. '' without the ledger."""
    if hk.opts.get("ledger") is False:
        return ""
    text = lambda r: r["text"] if r.get("kind") != "answer" else "%s %s" % (r.get("q", ""), r["text"])
    chosen, _ = ledger.pick(ledger.rows(ledger.path_of(hk.state_path(h))), st.get("since", ""), SAID_MAX,
                            lambda r: len(text(r)) + 1)
    return "\n".join(map(text, chosen))


def short_state(hk, t, budget, said=""):
    """The state after a compaction within budget characters: the title lines, the project's constraints and the
    domain's rules moved from its track, and the decision lookup line. The ones that concern what the user said
    (`concerned`) come in full, best first while they fit `compact_state_max`; the others as their ID and leading
    phrase. No purpose, open work or status entries. '' when it does not fit."""
    from . import hook as H
    lex, p = hk.lex, hk.by_track(t)
    path = t.split("#")[0]
    try:
        lines = H.track_body(t, lex).splitlines()
    except OSError:
        return ""
    items = []                                              # (section, full text, short text, record ID, text to rank)
    for r in sources.track(p["name"] if p else path, path, lex, lines=lines):
        if r["kind"] != "constraint":
            continue
        if r["id"].endswith(":track:constraints"):          # the section's lines that are not S lines: no ID
            items += [(0, l.strip(), leading_phrase(ITEM_MARK.sub("", l)), None, l) for l in r["text"].splitlines() if l.strip()]
        else:
            a, b = r["source"]["line"], r["source"]["end_line"]
            full = "\n".join(lines[a - 1:b])
            items.append((0, full, "%s %s" % (r["id"].rsplit(":", 1)[-1], leading_phrase(r["text"])), r["id"], full))
    f, moved = moved_rules(hk, p)
    for l in moved:
        m = MOVED_TAG.search(l)
        rest = ITEM_MARK.sub("", l[:m.start()] if m else l)
        items.append((1, l, (m.group(1) + " " if m else "") + leading_phrase(rest), None, rest))   # its source does not rank
    _, look = state_extras(hk, p)
    heads = ("## " + lex.track_constraints, "## %s · %s" % (lex.moved_rules_heading, f))

    def block(whole):
        out = [state_head(hk, p, path)]
        for k, title in enumerate(heads):
            rows = [x[1] if i in whole else x[2] for i, x in enumerate(items) if x[0] == k]
            out += [title] + rows if rows else []
        return "\n".join(out + ([look] if look else []))
    size = len(block(()))
    if size > budget:
        return ""
    whole, used, cap = set(), 0, cfg(hk, "compact_state_max")
    for i in concerned([x[4] for x in items], said):
        extra = len(items[i][1]) - len(items[i][2])
        if used + len(items[i][1]) + 1 <= cap and size + extra <= budget:
            whole.add(i)
            used += len(items[i][1]) + 1
            size += extra
    return block(whole)


def state_text(hk, t, budget, *, conflict=True):
    """The state of the project of track t within budget characters: the title lines, purpose, constraints (with the
    lines a domain's rules file holds for the project), open work and the newest status entries; then the one line
    that says how to look its decisions up. '' when it does not fit."""
    from . import hook as H
    lex, p = hk.lex, hk.by_track(t)
    path = t.split("#")[0]
    try:
        body = H.track_body(t, lex)
    except OSError:
        return ""
    n, out = cfg(hk, "state_entries"), []
    for part, keep in H.parts(body, lex):
        lines = part.split("\n")
        head = lines[0] if lines[0].startswith("## ") else ""
        if head and lex.track_state in head and not keep:
            entries = []
            for line in lines[1:]:
                if not line.strip():
                    continue
                if line.strip() == lex.archive_note:        # left in files by versions that cut the items
                    continue
                if entries and (line[:1].isspace() or not re.match(r"\d+\.\s|[-*]\s", line)):
                    entries[-1] += "\n" + line
                else:
                    entries.append(line)
            entries.sort(key=lambda e: (re.match(r"^(?:[-*] )?(\d{4}-\d{2}-\d{2})\b", e) or [None, ""])[1], reverse=True)
            if not entries:
                continue
            part = "\n".join([head] + entries[:n] + ([lex.layer_state_entries % n] if len(entries) > n else []) + [""])
        elif head and not (keep or lex.track_todo in head or lex.track_purpose_prefix in head):
            continue                                        # the other sections stay in the file
        out.append(part)
    rules, look = state_extras(hk, p)
    if rules:
        out.append(rules)
    head = state_head(hk, p, path, conflict)
    room = budget - len(head) - 1 - (len(look) + 1 if look else 0)
    if room < 300:
        return ""
    text, _ = H.cut("\n".join(out), path, room, lex, list_omitted=True)
    if not text.strip():
        return ""
    return "\n".join([head, text] + ([look] if look else []))


def moves_to(hk, p, text):
    """True when the text says the work moves to project p ("next, X", "back to X", "X の作業に戻る")."""
    alt = "|".join(sorted({re.escape(n) for n in [p["name"], *p["aliases"]] if n}, key=len, reverse=True))
    try:
        return bool(re.search(hk.lex.layer_move % {"name": "(?:%s)" % alt}, text, re.I))
    except re.error:
        return False


# --- references ----------------------------------------------------------------------------------------

def decision_title(lex, text):
    from . import premises
    from .index import CHANGE, lead

    text = premises.strip(text or "", lex)
    m = re.match(lex.decision_title_pattern, CHANGE.sub("", text or ""))
    return m.group(1) if m else lead(text or "")


def premise_tag(hk, r):
    """The mark on a decision whose named premise is no longer in force."""
    from . import premises
    from .index import LIVE

    if r["kind"] != "decision" or r["status"] not in LIVE:
        return ""
    lex, notes = hk.lex, []
    for rid in premises.named(r["text"], r["project"], lex):
        project, _, did = rid.partition(":")
        p = hk.m.projects.get(project)
        if not p or hk.m._excluded(os.path.join(p["records"], "DECISIONS.md")):
            continue                                        # a project this index does not hold
        if not index(hk).in_force(project, did, lex):
            notes.append(premises.note(lex, rid, (lex.premise_gone, []), r["project"]))
    return premises.tag(lex, notes, premises.Marks(r["text"], lex).open())


def record_ref(hk, r):
    """The one line of an index record."""
    from . import hook as H
    from .index import LIVE, lead

    lex = hk.lex
    kind = getattr(lex, "layer_kind_" + r["kind"], r["kind"])
    label = r["id"]
    if r["kind"] in ("decision", "rejection", "constraint"):
        title = decision_title(lex, r["text"])
        if r["date"] and r["date"] not in title:
            title = (r["date"] + " " + title).strip()
    elif r["kind"] == "rule":
        label, title = r["title"] or os.path.basename(r["path"]), lead(r["text"], 40)
    elif r["kind"] == "incident":                           # what happened, not the word before the colon
        title = re.sub(r"^incident(?:\s*\(minor\)|（軽微）)?\s*[:：]\s*", "", r["title"], flags=re.I)[:90] or r["title"]
        title = ((r["date"] or "") + " " + title).strip()
    else:
        title = lead(r["title"] or r["text"], 60)
    if r["status"] not in LIVE:
        label = lex.layer_inactive % label
    label += lex.choice_tag(r.get("by")) + premise_tag(hk, r)
    return lex.layer_ref % (kind, label, title, "%s:%d" % (H.show_path(r["path"]), r["line"]))


def literature_prompt(hk, text):
    """Whether the prompt includes a literature term or a bibliographic identifier."""
    from .index import ARXIV, DOI

    text = normalize(text)
    if DOI.search(text) or ARXIV.search(text):
        return True
    tokens = set(re.findall(r"[a-z0-9_-]+", text))
    words = (normalize(word) for word in cfg(hk, "literature_words"))
    return any(word and (word in tokens if word.isascii() else word in text) for word in words)


def name_refs(hk, text, kinds=None, numbers_only=False, *, include_literature=True):
    """[(key, line, path for the modification date)] for names in the text (skills, knowledge files, papers, shelves). With
    numbers_only, a paper counts only by its DOI or arXiv number (a shell command has too many stray words and paths)."""
    from . import hook as H
    lex, out = hk.lex, []
    for _, n in index(hk).names_in(text):
        kind = "paper" if n["kind"] in ("doi", "arxiv") else n["kind"]
        if (kinds and kind not in kinds) or (numbers_only and n["kind"] not in ("doi", "arxiv")):
            continue
        if not include_literature and kind in ("paper", "shelf"):
            continue
        out.append((n["id"], lex.layer_ref % (getattr(lex, "layer_kind_" + kind, kind), n["label"], n["note"] or "-",
                                              H.show_path(n["path"])), n["path"]))
    return out


def keyword_refs(hk, text, work=()):
    """[(key, line, path)] for the records whose keywords the text has (the keywords table of the configuration): a
    project's own records only while the project is in work, the record with the most keywords first, then the newest.
    `keyword_hits` is how many of a record's keywords the text must have: a number, or one for each kind of record."""
    from . import hook as H
    if not text or not hk.m.config.get("keywords"):
        return []
    from .index import LIVE

    lex, ix, out = hk.lex, index(hk), []
    names = {p["name"] for p in map(hk.by_track, work) if p}
    need = cfg(hk, "keyword_hits")
    for rid, words in ix.keywords_in(text).items():
        if rid.startswith("project:"):                       # a project's keyword: its one-line reference, not its name
            p = next((x for x in hk.table if x["name"] == rid[len("project:"):]), None)
            n = need.get("project", need.get("*", 1)) if isinstance(need, dict) else need
            if p and p["track"] not in work and len(words) >= int(n or 1):
                out.append((len(words), "", project_ref(hk, p["track"])))
            continue
        r = ix.get(rid)
        if not r or r["status"] not in LIVE or (r["kind"] in ("decision", "rejection", "constraint") and r["project"] not in names):
            continue
        if not ix.applies(r, names):                        # a domain's rule outside that domain
            continue
        if len(words) < int((need.get(r["kind"], need.get("*", 1)) if isinstance(need, dict) else need) or 1):
            continue
        if r["kind"] == "skill":
            line = lex.layer_ref % (lex.layer_kind_skill, rid.rsplit(":", 1)[-1], " ".join(r["text"].split())[:50] or "-",
                                    H.show_path(r["path"]))
        else:
            line = record_ref(hk, r)
        out.append((len(words), r["date"] or "", (rid, line, r["path"])))
    out.sort(key=lambda x: x[1], reverse=True)
    return [x[2] for x in sorted(out, key=lambda x: -x[0])]


SLASH = re.compile(r"\s*/([A-Za-z0-9][\w:.-]*)(?=\s|$)")    # a prompt that starts a skill: "/write …"


def step_rows(hk):
    """The scene rows whose step is enforced (`stop:` in the step column)."""
    return [s for s in hk.scenes if s.get("step_stop") and s.get("_op") and s.get("_step")]


def step_key(s):
    return "%s\t%s\t%s" % (s["name"], s["_op"].pattern, s["_step"].pattern)


def mark_steps(hk, sub, text, cmd=""):
    """Marks, in a context's state sub, the enforced rows whose step the call text is, with its shell command."""
    steps = sub.setdefault("steps", {})
    for s in step_rows(hk):
        if s["_step"].search(text):                         # the latest call counts: an earlier one was on something else
            steps[step_key(s)] = [time.strftime("%Y-%m-%dT%H:%M:%S"), digest(text), kept_call(cmd)]
            hk.dirty = True


def digest(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


CALL_KEPT = 20000                 # characters of a step's shell command that are kept


def kept_call(cmd):
    """The shell command a step ran, or None for a longer one: then any edit takes the step back."""
    cmd = "\n".join(map(str, cmd)) if isinstance(cmd, list) else str(cmd or "")
    return cmd if len(cmd) <= CALL_KEPT else None


def call_names(cmd, name):
    """Whether a kept command holds the file name ``name`` as a whole. The quotation marks and backslashes of the shell
    are left out on both sides, so every way to quote a name is the same; a longer name ("a.md.bak") is another file."""
    def plain(x):
        return re.sub(r"\\\n|['\"\\]", "", x)

    return cmd is None or any(re.search(r"(?<![\w.-])" + re.escape(n) + r"(?![\w-]|\.\w)", c)
                              for n, c in ((name, cmd), (plain(name), plain(cmd))))


def taken_steps(hk, sub):
    """The steps of a context's state, without those of another version's form: they cannot be taken back."""
    steps = sub.setdefault("steps", {})
    for k in [k for k, x in steps.items() if not (isinstance(x, list) and len(x) == 3 and (x[2] is None or isinstance(x[2], str)))]:
        del steps[k]
        hk.dirty = True
    return steps


def unmark_steps(hk, sub, gone):
    """Takes back the steps for which ``gone`` (a test of the call's digest and shell command) holds."""
    steps = taken_steps(hk, sub)
    for k in [k for k, x in steps.items() if gone(x[1], x[2])]:
        del steps[k]
        hk.dirty = True


EDITS = {"Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch"}


SKILL_WHOLE, SKILLS_KEPT = 5000, 25000   # tokens of one skill and of all skills Claude Code attaches again after a compaction


def reattached(hk, st):
    """The skills Claude Code attaches again after a compaction whole: those called in this context, newest first, whose
    SKILL.md (about a token per 3 bytes) fits the client's limit for one skill and, with the newer ones, for all."""
    files = {r.get("title"): (r.get("source") or {}).get("path") or r.get("path") for r in index(hk).of_kind("skill")}
    out, used = set(), 0
    for name, _ in sorted((st.get("skill_calls") or {}).items(), key=lambda x: x[1], reverse=True):
        try:
            tokens = os.path.getsize(files.get(name) or "") // 3
        except OSError:
            continue
        used += tokens
        if used > SKILLS_KEPT:
            break
        if tokens <= SKILL_WHOLE:
            out.add(name)
    return out


def step_event(hk, ev, h, st):
    """A new or compacted context has taken no step yet (a resumed one keeps its steps), except that after a
    compaction Claude Code attaches again the skills called before it, so a step that is one of those skills, attached
    whole, stays taken; a prompt that starts a skill with /name is the step `Skill name`."""
    src = str(h.get("source") or "")
    if ev == "SessionStart" and src != "resume":
        steps = st.pop("steps", None)
        if steps is not None:
            hk.dirty = True
        if src == "compact" and steps and hk.tool == "claude":
            names = reattached(hk, st)
            keep = {s_key: steps[s_key] for s in step_rows(hk) for s_key in [step_key(s)]
                    if s_key in steps and any(s["_step"].search("Skill " + n) for n in names)}
            if keep:
                st["steps"] = keep
        if src != "compact":
            st.pop("skill_calls", None)
    elif ev == "UserPromptSubmit" and step_rows(hk):
        m = SLASH.match(str(h.get("prompt") or ""))
        if m:
            mark_steps(hk, st, "Skill " + m.group(1))


def step_gate(hk, h, st):
    """Before a tool call: the call is marked as the step it is, then refused when it is the operation of an enforced
    row whose step has not come in its context, failed, or ran on a file edited since (with `each:`, since that row's previous operation), with the step and
    the scene's rules. A call that is both takes the step first. Nothing is refused for a row whose projects are not
    in play."""
    from . import hook as H
    rows = step_rows(hk)
    if not rows:
        return ""
    t0 = h.get("tool_input") if isinstance(h.get("tool_input"), dict) else {}
    texts = H.operation_texts(h.get("tool_name"), h.get("tool_input"),
                              h.get("cwd") or (t0.get("workdir") if isinstance(t0.get("workdir"), str) else ""))
    text = texts[0]
    sub = st.setdefault("agents", {}).setdefault(str(h["agent_id"]), {}) if h.get("agent_id") else st
    if h.get("tool_name") in EDITS:                         # a check that ran on the file no longer speaks for it
        edited = {os.path.basename(p) for p in write_paths(h, h["tool_name"], t0, "")}
        unmark_steps(hk, sub, lambda _, cmd: any(call_names(cmd, name) for name in edited))
    mark_steps(hk, sub, text, "" if h.get("tool_name") in EDITS else t0.get("command", t0.get("cmd")))
    steps, missing = taken_steps(hk, sub), []
    for s in rows:
        if not all(s["_op"].search(x) for x in texts):
            continue
        if step_key(s) in steps:
            if s["step_mode"] == "each":
                steps.pop(step_key(s))
                hk.dirty = True
        elif s not in missing:
            missing.append(s)
    if missing and any(str(s.get("projects") or "*").strip() not in ("", "*") for s in missing):
        t = h.get("tool_input") if isinstance(h.get("tool_input"), dict) else {}
        paths = [t[k] for k in ("file_path", "notebook_path", "path") if isinstance(t.get(k), str)]
        cwd = h.get("cwd") or (t.get("workdir") if isinstance(t.get("workdir"), str) else "")
        names = hk.in_play(cwd, project_command(t.get("command")) + " " + " ".join(paths), set(st.get("shown") or {}))
        names |= {n for p in paths for n in [hk.m.project_of_path(p)] if n}
        missing = [s for s in missing if H.applies(s, names, hk.domains(), hk.lex)]
    if not missing:
        return ""
    lex, texts = hk.lex, []
    for s in missing:
        v, ids = hk.short_view(s, s["op_rules"])
        texts.append((lex.layer_step_each if s["step_mode"] == "each" else lex.layer_step) % (s["name"], s["_step"].pattern)
                     + ("\n" + v if v else ""))
        hk.entries.append((s["name"], ids, len(v), "deny", "step"))
    hk.dirty = True
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": "\n\n".join(texts)}}, ensure_ascii=False)


def hand_back(hk, h, st):
    """Before a request goes to a new subagent (not a fork, which shares this context): when its words hit a scene whose
    rules this context has not had and the request does not carry, the call is handed back once with the rules in short
    form, for the agent to write what applies into the request. (A hook cannot add them itself: a call whose input a hook rewrote is not reviewed in auto mode.)"""
    from . import hook as H
    if not hk.prompt_word_rules():
        return ""
    lex, text = hk.lex, hk.request_text(h)
    req = hk.request(h)
    if not req:
        return ""
    t = h["tool_input"]
    if t.get("subagent_type") == "fork":                     # a fork shares this context and its rules
        return ""
    cmd = "Agent %s %s" % (t.get("subagent_type") or "", t.get("description") or "")
    sub = st.setdefault("agents", {}).setdefault(str(h["agent_id"]), {}) if h.get("agent_id") else st
    if time.time() - float(sub.pop("handed", 0) or 0) < HANDED:
        hk.dirty = True                                     # the call made again goes through: what else its words hit
        return ""                                           # comes as context with it, not as a second refusal
    shown, stamp, carried = sub.setdefault("scenes", {}), H.now(), hk.seen(text)
    names = hk.in_play(h.get("cwd") or "", text, set(st.get("shown") or {}))
    new = [s for s in hk.uniq(req) if (shown.get(s["name"]) or {}).get("sig") != H.fsig(s["file"])
           and not (s["_cmd"] and s["_cmd"].search(cmd)) and H.applies(s, names, hk.domains(), lex)]
    for s in new:
        if s["name"] in carried:                            # the agent wrote them into the request itself
            shown[s["name"]] = {"sig": H.fsig(s["file"]), "when": stamp}
            hk.dirty = True
    room = min(hk.tool_budget(), cfg(hk, "rule_max")) - len(lex.layer_request) - 2
    texts, given, missed = hk.pack([(s, "request") for s in new if s["name"] not in carried], room)
    if not texts:
        return ""
    for s, why, v, ids in missed:
        shown[s["name"]] = {"sig": H.fsig(s["file"]), "when": stamp}
    for s, why, v, ids in given:
        shown[s["name"]] = {"sig": H.fsig(s["file"]), "when": stamp, "instructions": ids}
    hk.entries += [(s["name"], ids, len(v), "context", why) for s, why, v, ids in given]
    hk.entries += [(s["name"], ids, 0, "line", why) for s, why, v, ids in missed]
    sub["handed"] = time.time()
    hk.dirty = True
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": "\n\n".join([lex.layer_request] + texts)}},
                      ensure_ascii=False)


def project_ref(hk, t):
    """The one line of a project that is named but not in work: its purpose in a phrase and its track."""
    from . import hook as H
    lex, p = hk.lex, hk.by_track(t)
    what, path = p["what"], t.split("#")[0]
    if not what:
        from .index import lead

        try:
            body = H.section(H.track_body(t, lex), re.escape(lex.track_purpose_prefix)).splitlines()[1:]
            what = lead(next((l for l in body if l.strip()), ""), 60)
        except OSError:
            what = ""
    line = lex.layer_ref % (lex.layer_kind_project, p["name"], " ".join(what.split())[:60] or "-",
                            "%s %s" % (lex.layer_project_note, path))
    return "project:" + p["name"], line, path


def id_refs(hk, text, work):
    """[(key, line, '')] for D and S numbers in the text (record dates are already in the lines). Look in the
    project named just before the number, then in the projects in work."""
    out, names = [], [hk.by_track(t)["name"] for t in work if hk.by_track(t)]
    for m in ID_REF.finditer(text):
        before = text[max(0, m.start() - 40):m.start()]
        near = [p["name"] for p in hk.table if p["rx"].search(before)]
        for name in near[-1:] + names:
            r = index(hk).get("%s:%s%s" % (name, m.group(1), m.group(2)))
            if r:
                out.append((r["id"], record_ref(hk, r), ""))
                break
    return out


def pack_refs(hk, shown, items, head, lines_max, room):
    """The reference block of the items not yet in this context, within the caps; '' when there is none."""
    from . import hook as H
    out, used, stamp = [], len(head) + 1, H.now()
    for k, line, path in items:
        if k in shown or any(k == x for x, _, _ in out):
            continue
        if len(out) >= lines_max or used + len(line) + 1 > room:
            break
        out.append((k, line, path))
        used += len(line) + 1
    if not out:
        return ""
    shown.update((k, stamp) for k, _, _ in out)
    hk.dirty = True
    lines = [head]
    for _, line, path in out:
        if path and room - used >= len(" · YYYY-MM-DD"):
            date = file_date(path)
            if date and date not in line:
                suffix = " · " + date
                line += suffix
                used += len(suffix)
        lines.append(line)
    return "\n".join(lines)


# --- the events ------------------------------------------------------------------------------------------

def on_event(hk, ev, h, st):
    """SessionStart and UserPromptSubmit."""
    from . import hook as H
    lex, tool, stamp = hk.lex, hk.tool, H.now()
    src = str(h.get("source") or "")
    cwd = os.path.join(str(h.get("cwd") or "/nonexistent"), "")
    here, worker = hk.here(cwd), H.is_worker()
    recover_work = "work" not in st
    work, shown, ss = st.setdefault("work", {}), st.setdefault("shown", {}), st.setdefault("scenes", {})
    refs = st.setdefault("refs", {})
    resumed = src == "resume" and not recover_work          # the client brings the context back as it was
    recap = bool(ev == "SessionStart" or src) and not resumed
    total_cap = hk.total_budget()
    budget = total_cap - 200 - (len(hk.lead) + 2 if hk.lead else 0)
    states, tail, task, named, said = [], [], "", [], ""
    hk.dirty = True
    if ev == "SessionStart" and not resumed:
        st.pop("plan_blocks", None)
    if resumed:                                             # only the tracks whose file changed since they were shown
        for t in here:
            work.setdefault(t, stamp)
        states = sorted((t for t in work if hk.by_track(t) and t in shown and shown[t] != H.fsig(t)),
                        key=lambda t: work[t], reverse=True)
    elif recap:
        for k in ("index", "rows", "skills", "objections", "others"):
            st.pop(k, None)
        refs.clear()
        st.pop("fails", None)                               # a new context has not seen the past-failure lines
        st.pop("rules", None)                               # nor the incidents' rules
        st.pop("rules_err", None)
        ss.clear()                                          # the rules come again with the next tool call that hits
        st["due"] = []                                      # their scene, not all at once with the first tool call
        st.setdefault("when", {}).clear()
        st.setdefault("rp", {}).clear()
        if src in ("startup", "clear") or not src:          # a fresh context
            shown.clear()
            work.clear()
            for k in ("since", "agents", "wrote"):
                st.pop(k, None)
            if hk.opts.get("startup_track") and here and not worker:
                work[here[0]] = stamp
                states = list(here)
        else:                                               # compact, resume
            if recover_work:                                # a session older than this hook: what its tool calls touched
                act = H.touched(h.get("transcript_path") or "", hk.table)
                work.update((t, act[t] or stamp) for t in act)
            since = st.get("since")
            if since and src == "compact":                  # a resume keeps the context: it is no boundary
                for t in [t for t, touched in work.items() if t not in here and touched < since]:
                    work.pop(t)
            touched_last = max((t for t in work if hk.by_track(t)), key=lambda t: work[t], default="")
            for t in here:
                work.setdefault(t, stamp)
            shown.clear()
            states = sorted((t for t in work if hk.by_track(t)), key=lambda t: work[t], reverse=True)
            if src == "compact" and len(states) > 1:        # the project last worked in; another comes when it is taken up
                current = touched_last or states[0]
                others = [t for t in states if t != current]
                states, st["others"] = [current], others
                for t in others:
                    work.pop(t)
                tail.append(lex.layer_state_others % lex.hook_list_sep.join(
                    "%s %s" % (hk.by_track(t)["name"], t.split("#")[0]) for t in others))
            if not worker:
                said = said_since(hk, h, st) if src == "compact" else ""
                tail += statements(hk, h, st)
            if src == "compact":
                st["since"] = stamp
    else:
        prompt = str(h.get("prompt") or "")
        prompt = "" if H.NOTE.match(prompt) else prompt
        t0 = time.time()
        first = st.setdefault("start", t0) == t0
        for k in hk.seen(prompt) if prompt else ():         # a worker's request already carries these rules
            s = next(x for x in hk.scenes if x["name"] == k)
            sig = H.fsig(s["file"])
            if ss.get(k, {}).get("sig") != sig:
                ss[k] = {"sig": sig, "when": stamp}
            ids = re.findall(r"^(" + re.escape(k) + r":\d+) ", prompt, re.M)
            if ids:
                ss[k]["instructions"] = sorted(set(ss[k].get("instructions", ())) | set(ids))
        task = prompt.split(H.CTX_END, 1)[1] if worker and H.CTX_END in prompt else prompt
        if task and not worker and hk.prompt_word_rules():  # a prompt in a scene's words: its rules are due with the next tool call
            due = st.setdefault("due", [])
            due += [s["name"] for s in hk.uniq([x for x in hk.scenes if x["_words"] and x["_words"].search(task)])
                    if s["name"] not in due]
        named = hk.named(task) if task else []
        if first and here and not worker:                   # the tools load the cwd project's AGENTS.md themselves
            for t in here:
                work.setdefault(t, stamp)
                if t not in named:
                    shown.setdefault(t, H.fsig(t))
        if task and not worker:
            had_work = bool(work)
            entering = [t for t in named[:cfg(hk, "enter_named")] if hk.by_track(t)] if not work else []
            entering += [t for t in named if t not in work and t not in entering and hk.by_track(t)
                         and moves_to(hk, hk.by_track(t), task)]
            for t in named:
                if t in work or t in entering:
                    work[t] = stamp
            states = [t for t in entering if not shown.get(t)]
            if hk.recall.search(task):
                states = sorted((t for t in work if hk.by_track(t)), key=lambda t: work[t], reverse=True)
            if hk.opts.get("ledger") is not False and not prompt.startswith("/") and hk.trace is None:   # not in a dry run
                ledger.add(ledger.path_of(hk.state_path(h)), "user", prompt, stamp, config=hk.m.config)
            if not h.get("agent_id") and hk.trace is None:
                note = clear_note(hk, h, st, task, bool(entering) and had_work)
                if note:
                    tail.append(note)
    note = "" if worker or h.get("agent_id") else objections(hk, list(here) + list(work), st)
    if note:
        tail.append(note)
    lead_ = [hk.lead] if hk.lead else []
    room = budget - sum(len(b) + 2 for b in tail)
    blocks, left, state_room = [], [], min(cfg(hk, "state_max"), room)
    for t in states:
        text = hook_state(hk, t, state_room, compact=src == "compact", said=said) if state_room >= 600 else ""
        if text:
            blocks.append(text)
            state_room -= len(text) + 2
            room -= len(text) + 2
            shown[t] = H.fsig(t)
            st.setdefault("when", {})[t] = stamp
        else:
            left.append(t.split("#")[0])
    if left:
        blocks.append(lex.layer_state_left % lex.hook_path_separator.join(left))
        room -= len(blocks[-1]) + 2
    blocks += tail
    plan_start = len(blocks)
    wrote = {p["track"] for p in hk.table if p["name"] in st.get("wrote", {})}   # a project only named or touched: no plan
    plans = hk.new_plans((set(work) | set(here)) & wrote, min(H.PLAN_MAX, max(0, room)), st)
    blocks += plans
    room -= sum(len(b) + 2 for b in plans)
    note = hk.notice(src, here)
    if note:
        blocks.append(note)
        room -= len(note) + 2
    if task:
        items = [project_ref(hk, t) for t in named if t not in work and hk.by_track(t)]
        items += id_refs(hk, task, work)
        items += name_refs(hk, task, include_literature=literature_prompt(hk, task))
        items += keyword_refs(hk, task, work)
        block = pack_refs(hk, refs, items, lex.layer_refs_head, cfg(hk, "ref_lines"), min(cfg(hk, "ref_max"), max(0, room)))
        if block:
            blocks.append(block)
    while blocks and len("\n\n".join(lead_ + blocks)) > total_cap:
        blocks.pop()
    sent_plans = blocks[plan_start:plan_start + len(plans)]
    if sent_plans:
        st.setdefault("plan_blocks", []).extend(sent_plans)
    if hk.trace is not None:
        hk.trace["Matched projects"].update(hk.by_track(t)["name"] for t in list(work) + named if hk.by_track(t))
    return "\n\n".join(lead_ + blocks)


def statements(hk, h, st):
    """After a compaction: the user's statements of this session, and the decisions recorded during it."""
    lex, out = hk.lex, []
    chosen, left = [], 0
    if hk.opts.get("ledger") is not False:
        path = ledger.path_of(hk.state_path(h))
        entries = ledger.rows(path)
        if hk.tool == "codex" and h.get("transcript_path"):
            pending = ledger.codex_pending(entries, h["transcript_path"], hk.m.config)
            keep = current_statements(pending, "", "")
        else:
            keep = current_statements(entries, st.get("since", ""), ledger.last_end(path))
        chosen, _ = ledger.pick(keep, st.get("since", ""), cfg(hk, "ledger_max") - len(lex.layer_ledger_head)
                                - len(lex.layer_ledger_check) - 80,
                                lambda r: len(r["text"]) + 16 + (len(lex.layer_ledger_answer) + len(r.get("q", "")) if r.get("kind") == "answer" else 0))
        left = len(entries) - len(chosen)
    if chosen or left:
        lines = [lex.layer_ledger_head]
        for r in chosen:
            text = r["text"] if r.get("kind") != "answer" else lex.layer_ledger_answer % (r.get("q", ""), r["text"])
            lines.append("[%s] %s" % (ledger.local(r.get("t", "")), text))
        if left:
            lines.append(lex.layer_ledger_more % (left, path))
        lines.append(lex.layer_ledger_check)
        out.append("\n".join(lines))
    ids, per = [], {}
    for rid in ledger.recorded(hk.state_path(h)):           # only the decisions this session recorded itself
        per.setdefault(rid.rpartition(":")[0], []).append(rid)
    for name in sorted(per):
        ids += per[name][-12:]
    if ids:
        out.append(lex.layer_recorded % lex.hook_list_sep.join(ids))
    return out


TROUBLE_HOOK = re.compile(r"hook error|hook blocking|labmemo[：:] ?停止|labmemo: stopped|run-hook guard")
TROUBLE_REJECT = "The user doesn't want to proceed"
INCIDENT_CMD = re.compile(r"(?<![\w-])record[ \t]+incident\b")
SCAN_MAX = 8 << 20                # bytes of a transcript read at one prompt


def _text_of(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(_text_of(x.get("text") if isinstance(x, dict) else x) for x in c)
    return ""


def trouble(h, st):
    """The session's tool calls and troubles (guard stops, refusals, incident records), in all and since its last
    compaction, read from the Claude Code transcript where the previous prompt left off."""
    tx = st.setdefault("tx", {"off": 0, "k": 0, "seg": [0, 0], "all": [0, 0]})
    path = str(h.get("transcript_path") or "")
    try:
        size = os.path.getsize(path)
        if size < tx["off"]:
            tx.update(off=0, k=0, seg=[0, 0], all=[0, 0])
        with open(path, "rb") as f:
            f.seek(tx["off"])
            data = f.read(SCAN_MAX)
    except OSError:
        return tx
    data = data[:data.rfind(b"\n") + 1]
    tx["off"] += len(data)
    for line in data.splitlines():
        if not (b"tool_use" in line or b"is_error" in line or b"compact_boundary" in line):
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict) or r.get("isSidechain"):
            continue
        if r.get("type") == "system" and r.get("subtype") == "compact_boundary":
            tx["k"] += 1
            tx["seg"] = [0, 0]
            continue
        content = (r.get("message") or {}).get("content") if isinstance(r.get("message"), dict) else None
        for c in content if isinstance(content, list) else []:
            if not isinstance(c, dict):
                continue
            calls = n = 0
            if r.get("type") == "assistant" and c.get("type") == "tool_use":
                calls = 1
                cmd = (c.get("input") or {}).get("command") if isinstance(c.get("input"), dict) else ""
                n = int(bool(isinstance(cmd, str) and INCIDENT_CMD.search(cmd)))
            elif r.get("type") == "user" and c.get("type") == "tool_result" and c.get("is_error"):
                text = _text_of(c.get("content"))
                n = int(TROUBLE_REJECT in text or bool(TROUBLE_HOOK.search(text)))
            for part in (tx["seg"], tx["all"]):
                part[0] += calls
                part[1] += n
    return tx


def handover(hk, st):
    """Whether the track of the project in work has been written since the last compaction (its handover)."""
    from . import hook as H
    work = st.get("work") or {}
    t = max((x for x in work if hk.by_track(x)), key=lambda x: work[x], default="")
    if not t:
        return ""
    path = t.split("#")[0]
    try:
        changed = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(os.path.getmtime(path)))
    except OSError:
        return ""
    if changed > (st.get("since") or ""):
        return hk.lex.clear_handover_done % (H.show_path(path), ledger.local(changed))
    return hk.lex.clear_handover_due % H.show_path(path)


def clear_note(hk, h, st, task, switched):
    """After a compaction, once in each part of the session between compactions: a suggestion to hand over and clear
    when the part's troubles come `clear_ratio` times as often as in the whole session (with at least `clear_calls`
    tool calls and `clear_events` troubles in it), or at a break in the work (words of the user's that close it, or a
    move to another project)."""
    if hk.tool != "claude":
        return ""
    tx = trouble(h, st)
    hk.dirty = True
    if tx["k"] < 1 or tx["k"] in (tx.get("warned"), tx.get("broke")):  # older sessions marked breaks separately
        return ""
    (calls, n), (all_calls, all_n) = tx["seg"], tx["all"]
    if (calls >= cfg(hk, "clear_calls") and n >= cfg(hk, "clear_events") and all_n
            and n / calls >= cfg(hk, "clear_ratio") * all_n / all_calls):
        tx["warned"] = tx["k"]
        return hk.lex.clear_trouble % (n / calls / (all_n / all_calls), calls, n, handover(hk, st))
    if switched or re.search(hk.lex.clear_break_words, task or ""):
        tx["warned"] = tx["k"]
        return hk.lex.clear_break % (tx["k"], handover(hk, st))
    return ""


def current_statements(entries, since, turn_end):
    """The statements to give back after a compaction: the user's words since the previous compaction and those of
    the turn not yet ended, and the answers of that turn (the latest one when a question was asked again). An answer
    of an ended turn has been acted on: it is in the decisions and in the statements file."""
    latest = {}
    for i, r in enumerate(entries):
        if r.get("kind") == "answer":
            latest[r.get("q", "") or i] = i
    keep = []
    for i, r in enumerate(entries):
        if r.get("kind") == "answer":
            if latest.get(r.get("q", "") or i) == i and (not turn_end or r.get("t", "") > turn_end):
                keep.append(r)
        elif not since or r.get("t", "") > since or (turn_end and r.get("t", "") > turn_end) or not turn_end:
            keep.append(r)
    return keep


def goes_on(hk, work, t, stamp, since):
    """A later write into a project in work, or a shell call that runs in it (its working directory, or a `cd` or `-C`
    into it), moves the project's time on, so that after a compaction the project the session is working in comes
    before one it only touched earlier. A command that only names a path does not count: one `wc` over the tracks of
    seven projects would move all seven. The newest project is moved on once a minute, and on the first touch after
    a compaction. Any other is moved at once, so the order is exact."""
    cur = str(work.get(t) or "")
    if cur[:16] < stamp[:16] or cur < since <= stamp or (cur < stamp and any(str(w or "") > cur for w in work.values())):
        work[t] = stamp
        hk.dirty = True


def is_record_write(hk, path):
    """Whether the path is a decision, log or archive file in a project's configured records directory."""
    folder, name = os.path.split(os.path.abspath(path))
    if os.path.basename(folder) == "log" and (name == "decisions_replaced.md" or re.fullmatch(r"[0-9]{4}-[0-9]{2}\.md", name)):
        folder = os.path.dirname(folder)
    elif name not in ("DECISIONS.md", "LOG.md", "ARCHIVE.md"):
        return False
    root = os.path.realpath(folder)
    return any(root == os.path.realpath(p["records"]) for p in hk.table)


def on_tool(hk, h, st):
    """PreToolUse: a question tool gets nothing; any other tool call gets the rules of its scene, the
    state of a project the session starts to write in, and the shelf's and the knowledge files' names before a fetch.
    A write into a project in work, or a shell call that runs in it, also moves that project's time on (`goes_on`)."""
    from . import hook as H
    lex = hk.lex
    t = h.get("tool_input") if isinstance(h.get("tool_input"), dict) else {}
    name, cmd = str(h.get("tool_name") or ""), t.get("command", t.get("cmd"))
    cmd = " ".join(map(str, cmd)) if isinstance(cmd, list) else cmd if isinstance(cmd, str) else ""
    main = not h.get("agent_id") and not H.is_worker()
    if name in ASK_TOOLS:
        return ""
    if name == "Agent":
        back = hand_back(hk, h, st)
        if back:
            return back
    if name == "Skill" and isinstance(t.get("skill"), str) and not h.get("agent_id"):   # attached again after a compaction
        st.setdefault("skill_calls", {})[t["skill"]] = H.now()
        hk.dirty = True
    project_cmd = project_command(t.get("command", t.get("cmd")))
    writes = write_paths(h, name, t, cmd)
    hk.hold = False                                         # set when a rule given now must be read before the call runs
    texts = hk.scene_texts(h, st, min(hk.tool_budget(), cfg(hk, "rule_max")), project_cmd, writes)
    if name not in FETCH_TOOLS and name != "Agent":     # past incidents' rules and failures of the files of this call
        for make, cap in ((rule_block, "rule_max"), (fail_block, "ref_max")):
            room = hk.total_budget() - 200 - sum(len(x) + 2 for x in texts)
            block = make(hk, h, st, name, t, cmd, min(cfg(hk, cap), max(0, room)))
            if block:
                texts.append(block)
    paths = [t[k] for k in ("file_path", "notebook_path", "path") if isinstance(t.get(k), str)]
    if main:
        work, shown, stamp = st.setdefault("work", {}), st.setdefault("shown", {}), H.now()
        since = st.get("since") or ""
        for p in hk.table:                                  # the agent reads a track itself
            tp = p["track"].split("#")[0]
            if ((name == "Read" and tp in paths) or (cmd and tp in cmd and SHOW_CMD.search(cmd))) and not shown.get(p["track"]):
                shown[p["track"]] = H.fsig(p["track"])
                hk.dirty = True
        if writes:                                          # the session starts to write in a project
            for fp in writes:
                fp = H.expand(fp, h.get("cwd"))
                if not fp or is_record_write(hk, fp):
                    continue
                pn = hk.m.project_of_path(fp)
                p = next((x for x in hk.table if x["name"] == pn), None)
                if not p:
                    continue
                if pn not in st.setdefault("wrote", {}):
                    st["wrote"][pn] = stamp
                    hk.dirty = True
                if p["track"] in work:
                    goes_on(hk, work, p["track"], stamp, since)
                else:
                    work[p["track"]] = stamp
                    hk.dirty = True
                    if not shown.get(p["track"]) and os.path.realpath(fp) != os.path.realpath(p["track"].split("#")[0]):
                        room = hk.total_budget() - 200 - sum(len(x) + 2 for x in texts)   # with the rules, within the total
                        s = hook_state(hk, p["track"], min(cfg(hk, "state_max"), room),
                                       compact=p["track"] in st.get("others", ())) if room >= 600 else ""
                        if s:
                            texts.append(s)
                            shown[p["track"]] = H.fsig(p["track"])
                        else:
                            texts.append(lex.layer_state_left % p["track"].split("#")[0])
        if cmd and work:                                    # a shell call that runs in a project in work
            at = {x for d in (h.get("cwd"), t.get("workdir"), t.get("cwd")) if d and isinstance(d, str) for x in hk.here(d)}
            for tr in list(work):
                p = hk.by_track(tr)
                if p and (tr in at or any(re.search(RUNS_IN % re.escape(r), project_cmd)
                                          for r in {p["root"], os.path.realpath(p["root"])})):
                    goes_on(hk, work, tr, stamp, since)
    text = ""
    if name in FETCH_TOOLS:
        text = " ".join(str(t.get(k) or "") for k in ("query", "url", "prompt"))
    elif cmd and FETCH_CMD.search(cmd):
        text = cmd
    if text:
        sub = st.setdefault("agents", {}).setdefault(str(h["agent_id"]), {}) if h.get("agent_id") else st
        found = name_refs(hk, text, ("paper", "knowledge")) if name in FETCH_TOOLS else name_refs(hk, text, ("paper",), True)
        items = [("fetch:" + k, line, path) for k, line, path in found]  # said again at the fetch itself
        room = hk.total_budget() - 200 - sum(len(x) + 2 for x in texts)
        block = pack_refs(hk, sub.setdefault("refs", {}), items, lex.layer_fetch, cfg(hk, "ref_lines"),
                          min(cfg(hk, "ref_max"), max(0, room)))
        if block:
            texts.append(block)
    said = hk.request_text(h)
    if said:
        sub = st.setdefault("agents", {}).setdefault(str(h["agent_id"]), {}) if h.get("agent_id") else st
        room = hk.total_budget() - 200 - sum(len(x) + 2 for x in texts)
        block = pack_refs(hk, sub.setdefault("refs", {}), keyword_refs(hk, said, st.get("work") or {}), lex.layer_refs_head,
                          cfg(hk, "ref_lines"), min(cfg(hk, "ref_max"), max(0, room)))
        if block:
            texts.append(block)
    if not texts:
        return ""
    if hk.hold:                                             # added context reaches the model only with this call's result
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                  "permissionDecisionReason": "\n\n".join([lex.layer_hold] + texts)}},
                          ensure_ascii=False)
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "\n\n".join(texts)}},
                      ensure_ascii=False)


def shell_arguments(args, cmd):
    """Yield (option, argument) pairs. A positional argument has no option."""
    takes_value = set(VALUE_OPTIONS.get(cmd, "").split())
    words = iter(args)
    for word in words:
        if word == "--":
            yield from ((None, arg) for arg in words)
        elif word.startswith("-") and word != "-":
            opt, sep, val = word.partition("=")
            if opt in takes_value:
                yield opt, val if sep else next(words, "")
            elif not opt.startswith("--") and opt[:2] in takes_value:
                yield opt[:2], word[2:]
            else:
                yield opt, None
        else:
            yield None, word


def shell_head(words):
    """Index of the executable after shell keywords, assignments and command wrappers."""
    i = 0
    while i < len(words):
        word = words[i]
        name = os.path.basename(word)
        if re.match(r"^[A-Za-z_]\w*=", word) or word in ("!", "command", "do", "exec", "if", "nohup",
                                                       "then", "else", "until", "while"):
            i += 1
        elif name in PREFIX_OPTIONS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                option = words[i]
                i += 1 + (option in PREFIX_OPTIONS[name])
                if option == "--":
                    break
            if name == "timeout":
                i += 1                                    # duration
        else:
            return i
    return None


def shell_targets(words, *, writes_only=False, cwd=""):
    """Literal file operands of one command, classified by how the command uses them."""
    head = shell_head(words)
    if head is None:
        return
    executable, words = words[head], words[head + 1:]
    cmd = os.path.basename(executable)
    if writes_only and cmd not in ("cp", "mv", "sed", "tee"):
        return
    if INTERPRETER.fullmatch(cmd) or cmd in ("qsub", "sbatch", "bsub"):
        family = "python" if cmd.startswith("python") else cmd
        inline = INLINE_CODE.get(family, ())
        for opt, value in shell_arguments(words, family):
            if opt and (any(opt == flag or len(flag) == 2 and opt.startswith(flag) for flag in inline)
                        or cmd in ("bash", "sh", "zsh") and re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", opt)):
                break
            if opt is None:
                if value != "-":
                    yield value
                break
    elif cmd in ("mv", "cp", "ln", "install", "sed", "tee", "rm", "truncate", "touch"):
        args = list(shell_arguments(words, cmd))
        options = {opt for opt, _ in args if opt}
        files = [value for opt, value in args if opt is None]
        if cmd in ("mv", "cp", "ln", "install"):
            if cmd in ("mv", "cp"):
                dest = next((v for k, v in args if k in ("-t", "--target-directory")), None)
                if dest is not None or (len(files) >= 2 and os.path.isdir(absolute_path(files[-1], cwd))):
                    if dest is None:
                        dest = files.pop()
                    for source in files:
                        yield os.path.join(dest, os.path.basename(source.rstrip("/")))
                    return
            if options & {"-t", "--target-directory"} or cmd == "install" and options & {"-d", "--directory"}:
                return
            if len(files) >= 2:
                yield files[-1]
            elif cmd == "ln" and files:
                yield os.path.basename(files[0])
        elif cmd == "sed":
            if any(opt == "--in-place" or re.match(r"^-[Enrsuz]*i", opt) for opt in options):
                yield from (files if options & {"-e", "--expression", "-f", "--file"} else files[1:])
        else:
            yield from files
    elif "/" in executable:
        yield executable


def absolute_path(path, cwd):
    path = os.path.expanduser(path)
    if path and (cwd or os.path.isabs(path)):
        return os.path.normpath(os.path.join(cwd, path))
    return ""


def shell_parts(cmd, start=0):
    """Yield each word, separator or heredoc body with its source span and preceding redirect."""
    import shlex

    here = []
    redirect, pos = "", start
    while token := SHELL_PART.search(cmd, pos):
        pos = token.end()
        raw = token.group()
        if token["invalid"]:
            return
        if token["redirect"]:
            redirect = raw.lstrip("0123456789")
        elif token["word"]:
            word = raw if "`" in raw else shlex.split(raw)[0]
            if redirect in ("<<", "<<-"):
                here.append((word, redirect))
            yield "word", word, token.start(), pos, redirect
            redirect = ""
        elif token["separator"]:
            yield "separator", raw, token.start(), pos, ""
            if raw == "\n" and here:
                for delimiter, operator in here:
                    tabs = r"\t*" if operator == "<<-" else ""
                    close = re.compile(r"^" + tabs + re.escape(delimiter) + "$", re.M).search(cmd, pos)
                    if not close:
                        return
                    yield "heredoc", delimiter, pos, close.start(), operator
                    pos = close.end() + 1
                here.clear()
            redirect = ""
    yield "separator", "", len(cmd), len(cmd), ""


def console_script_spans(cmd, start=0, substitution=False):
    """Source spans of console script executions, including double-quoted substitutions."""
    words, spans = [], []
    depth = 0
    for kind, word, first, last, redirect in shell_parts(cmd, start):
        if kind == "word":
            raw = cmd[first:last]
            if "$(" in raw:
                for quote in SHELL_QUOTE.finditer(raw):
                    if quote[0].startswith('"'):
                        for sub in SUBSTITUTION.finditer(quote[0]):
                            if sub[1]:
                                yield from console_script_spans(cmd, first + quote.start() + sub.end(), substitution=True)
            if not redirect:
                words.append(word)
                spans.append((first, last))
        elif kind == "separator":
            head = shell_head(words)
            if head is not None and os.path.basename(words[head]) == CONSOLE_SCRIPT:
                yield spans[head]
            if word == "(":
                depth += 1
            elif word == ")":
                if depth == 0 and substitution:
                    return
                depth = max(0, depth - 1)
            words, spans = [], []


def runs_console_script(words):
    """Whether one simple command runs labmemo: the console script by name or path, or an interpreter given it as
    its script. (`python -m labmemo` names no file: the scan of an interpreter's words stops at -m.)"""
    head = shell_head(words)
    if head is None:
        return False
    cmd = os.path.basename(words[head])
    return cmd == CONSOLE_SCRIPT or bool(INTERPRETER.fullmatch(cmd)) and any(
        os.path.basename(p) == CONSOLE_SCRIPT for p in shell_targets(words))


def project_command(command):
    """The shell text used to match project names, with the console script's executions blanked out."""
    if isinstance(command, list):
        import shlex

        cmd = shlex.join(map(str, command))
    else:
        cmd = command if isinstance(command, str) else ""
    if not cmd or (CONSOLE_SCRIPT not in cmd and not any(ch in cmd for ch in ("'", '"', "\\"))):
        return cmd
    cmd = cmd.replace("\\\n", "")
    masked = list(cmd)
    for start, end in console_script_spans(cmd):
        masked[start:end] = " " * (end - start)
    return "".join(masked)


def absolute_command(cmd, cwd):
    """The command with its relative file operands (redirect targets and what shell_targets finds) written as absolute
    paths, each resolved in the directory where it is used (a literal `cd` moves it). The rest of the text is kept."""
    import shlex

    cmd = cmd.replace("\\\n", "")
    words, spans, dirs, subst = [], [], [], []
    for kind, word, first, last, redirect in shell_parts(cmd):
        if kind == "word":
            if redirect in (">", ">>", ">|", "&>", "&>>"):
                subst.append((first, last, word, cwd))
            elif not redirect:
                words.append(word)
                spans.append((first, last))
        elif kind == "separator":
            targets = set() if runs_console_script(words) else set(shell_targets(words))
            subst += [(a, b, w, cwd) for w, (a, b) in zip(words, spans) if w in targets]
            if len(words) == 2 and words[0] == "cd" and word in (";", "\n", "&&"):
                new = absolute_path(words[1], cwd)
                if os.path.isdir(new):
                    cwd = new
            if word == "(":
                dirs.append(cwd)
            elif word == ")" and dirs:
                cwd = dirs.pop()
            words, spans = [], []
    out, pos = [], 0
    for first, last, word, where in sorted(subst):
        if first < pos or os.path.isabs(os.path.expanduser(word)) or any(c in word for c in "$`*?"):
            continue
        path = absolute_path(word, where)
        if path:
            out += [cmd[pos:first], shlex.quote(path)]
            pos = last
    return "".join(out + [cmd[pos:]])


def shell_file_paths(cmd, cwd, *, writes_only=False):
    """Scan literal shell commands without expanding words or running the command."""
    cmd = cmd.replace("\\\n", "")
    words, patch_dirs, dirs = [], [], []
    for kind, word, first, last, redirect in shell_parts(cmd):
        if kind == "word":
            if redirect in (">", ">>", ">|", "&>", "&>>"):
                yield word, cwd
            elif redirect in ("<<", "<<-"):
                patch_dirs.append(cwd if words[:1] == ["apply_patch"] else None)
            elif not redirect:
                words.append(word)
        elif kind == "heredoc":
            patch_dir = patch_dirs.pop(0)
            if patch_dir is not None:
                patch = cmd[first:last]
                if redirect == "<<-":
                    patch = re.sub(r"^\t+", "", patch, flags=re.M)
                yield from ((p, patch_dir) for p in PATCH_FILE.findall(patch))
        else:
            if not runs_console_script(words):          # labmemo itself: its own failures are not this call's
                yield from ((p, cwd) for p in shell_targets(words, writes_only=writes_only, cwd=cwd))
            if len(words) == 2 and words[0] == "cd" and word in (";", "\n", "&&"):
                new = absolute_path(words[1], cwd)
                if os.path.isdir(new):
                    cwd = new
            if word == "(":
                dirs.append(cwd)
            elif word == ")" and dirs:
                cwd = dirs.pop()
            words = []


def write_paths(h, name, t, cmd):
    if name in WRITE_TOOLS:
        return [t[k] for k in READ_KEYS if isinstance(t.get(k), str)]
    if name == "apply_patch" and isinstance(h.get("tool_input"), str):
        t = {"patch": h["tool_input"]}
    cwd = t.get("workdir") if isinstance(t.get("workdir"), str) and t["workdir"] else h.get("cwd") or ""
    return call_paths(name, t, cmd, cwd, writes_only=True)


def call_paths(name, t, cmd, cwd, *, writes_only=False):
    """The absolute paths of the files a tool call writes or runs. The executable and arguments of a command that runs
    labmemo are left out; its redirects and the other commands of the shell line still count."""
    if name in WRITE_TOOLS:
        paths = ((t[k], cwd) for k in ("file_path", "notebook_path") if isinstance(t.get(k), str))
    elif name == "apply_patch":
        patch = next((t[k] for k in ("patch", "command", "input") if isinstance(t.get(k), str)), "")
        paths = ((p, cwd) for p in PATCH_FILE.findall(patch))
    elif cmd:
        import shlex

        argv = t.get("command", t.get("cmd"))
        shell = shlex.join(map(str, argv)) if isinstance(argv, list) else cmd
        paths = ((p, base) for p, base in shell_file_paths(shell, cwd, writes_only=writes_only)
                 if "$" not in p and "`" not in p)
    else:
        return []
    out = []
    for path, base in paths:
        if not path or path.endswith("/"):
            continue
        p = absolute_path(path, base)
        if not p or p in out or p.startswith(("/dev/", "/proc/")):
            continue
        if os.path.isdir(p) or os.path.realpath(p).startswith(("/dev/", "/proc/")):
            continue
        out.append(p)
        if len(out) == 40:
            break
    return out


def fail_block(hk, h, st, name, t, cmd, room):
    """One line per file of this call with failed or partial attempts on record, once per context."""
    from . import hook as H
    lex = hk.lex
    cwd = t.get("workdir") if isinstance(t.get("workdir"), str) and t["workdir"] else h.get("cwd") or ""
    if name == "apply_patch" and isinstance(h.get("tool_input"), str):
        t = {"patch": h["tool_input"]}
    paths = call_paths(name, t, cmd, cwd)
    if not paths:
        return ""
    sub = st.setdefault("agents", {}).setdefault(str(h["agent_id"]), {}) if h.get("agent_id") else st
    seen, ix = sub.setdefault("fails", {}), index(hk)
    lines, used = [lex.fail_head], len(lex.fail_head)
    for p in paths:
        if len(lines) > cfg(hk, "ref_lines"):
            continue
        rows = [r for r in ix.failures(p) if r[1] == "attempt" and r[2] in ("failed", "partial")]
        if not rows:
            continue
        counts = lex.fail_join.join(lex.fail_counts[k] % n for k, n in (
            ("failed", sum(r[2] == "failed" for r in rows)), ("partial", sum(r[2] == "partial" for r in rows)),
            ("incident", sum(r[1] == "incident" for r in rows))) if n)
        _, _, _, date, what, rid, _, _ = rows[0]
        sig = "%s|%s|%s" % (rid, counts, sources.h6(what))
        if seen.get(p) == sig:                              # shown in this context and unchanged since
            continue
        what = what if len(what) <= FAIL_WHAT else what[:FAIL_WHAT] + "…"
        line = lex.fail_line % (H.show_path(p), counts, date, what, rid)
        if used + len(line) + 1 > room:
            break
        lines.append(line)
        used += len(line) + 1
        seen[p] = sig
        hk.dirty = True
    return "\n".join(lines) if len(lines) > 1 else ""


READ_KEYS = ("file_path", "notebook_path", "path")
GLOB_CHARS = re.compile(r"[*?\[{$`]")


def read_paths(name, t, cmd, cwd):
    """The absolute paths of the existing files and directories a tool call names: a tool's path arguments, and the
    words of a shell command that are paths (an option's value too). labmemo's own calls are left out."""
    found = []
    if cmd:
        import shlex

        argv = t.get("command")
        shell = (shlex.join(map(str, argv)) if isinstance(argv, list) else cmd).replace("\\\n", "")
        words, dirs = [], []
        for kind, word, _, _, redirect in shell_parts(shell):
            if kind == "word":
                if redirect in ("", "<"):
                    words.append(word)
                continue
            if kind == "heredoc":
                continue
            if words and not runs_console_script(words):
                for w in words:
                    w = w.split("=", 1)[1] if w.startswith("-") and "=" in w else w
                    if w and not w.startswith("-") and not GLOB_CHARS.search(w) and ("/" in w or w in (".", "..") or
                                                                                    os.path.exists(os.path.join(cwd or "", w))):
                        found.append((w, cwd))
            if len(words) == 2 and words[0] == "cd" and word in (";", "\n", "&&"):
                new = absolute_path(words[1], cwd)
                if os.path.isdir(new):
                    cwd = new
            if word == "(":
                dirs.append(cwd)
            elif word == ")" and dirs:
                cwd = dirs.pop()
            words = []
    else:
        found = [(t[k], cwd) for k in READ_KEYS if isinstance(t.get(k), str) and t[k]]
        pattern = t.get("pattern") if name == "Glob" and isinstance(t.get("pattern"), str) else ""
        if pattern.startswith("/"):
            found.append((re.split(r"/[^/]*[*?\[{]", pattern, maxsplit=1)[0] or "/", cwd))
    out = []
    for path, base in found:
        p = absolute_path(path, base)
        if p and p not in out and not p.startswith(("/dev/", "/proc/")) and os.path.exists(p):
            out.append(p)
            if len(out) == 40:
                break
    return out


def shared_dirs(hk):
    """The directories that hold two or more projects (a rule for one of them is not a rule for all below it)."""
    if getattr(hk, "_shared_dirs", None) is None:
        seen, out = set(), set()
        for p in (hk.m.projects or {}).values():
            d = os.path.dirname(os.path.realpath(p["root"]))
            while True:
                (out if d in seen else seen).add(d)
                if os.path.dirname(d) == d:
                    break
                d = os.path.dirname(d)
        hk._shared_dirs = out | {os.path.realpath(os.path.expanduser("~")), "/"}
    return hk._shared_dirs


READ_TOOLS = {"Read", "Grep", "Glob", "LS", "NotebookRead"}
READ_COMMANDS = frozenset((
    "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "zgrep", "zcat", "rg", "ag", "ls", "tree", "find",
    "fd", "wc", "sort", "uniq", "cut", "column", "diff", "cmp", "comm", "stat", "du", "df", "file", "awk", "sed", "jq",
    "nl", "tr", "paste", "md5sum", "sha1sum", "sha256sum", "realpath", "readlink", "basename", "dirname", "echo",
    "printf", "pwd", "date", "which", "type", "cd", "test", "[", "true", "false", "xxd", "od", "strings", "git"))
GIT_READS = frozenset(("log", "show", "diff", "status", "blame", "ls-files", "ls-tree", "rev-parse", "rev-list", "grep",
                       "describe", "shortlog", "cat-file", "reflog"))
FIND_ACTIONS = frozenset(("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls"))


SHELL_KEYWORDS = frozenset(("do", "then", "else", "elif", "if", "while", "until", "!", "{", "time"))
DIR_COMMANDS = frozenset((        # commands that build, test, install or publish what is in their directory
    "make", "gmake", "ninja", "cmake", "meson", "bazel", "just", "tox", "nox", "pytest", "npm", "npx", "pnpm", "yarn", "bun",
    "cargo", "go", "mvn", "gradle", "pip", "pip3", "uv", "poetry", "hatch", "twine", "docker", "podman", "gh", "snakemake",
    "nextflow", "latexmk", "pre-commit"))
GIT_WRITES = frozenset(("add", "am", "apply", "checkout", "cherry-pick", "clean", "commit", "merge", "mv", "pull", "push",
                        "rebase", "reset", "restore", "revert", "rm", "stash", "switch", "tag"))
CODE_PROGRAM = re.compile(r"(?:python|pypy|node|deno|ruby|perl|Rscript|bash|sh|zsh)[\d.]*$")
CODE_WRITES = re.compile(r"""write|\bopen\([^)\n]*,\s*["'][wax]|\.save|dump\(|unlink|remove|rename|rmtree|copy|subprocess|os\.system|"""
                         r"""(?:^|[\s;&|])(?:rm|mv|cp|tee|sed\s+-i)\s""")


def run_dirs(name, t, cmd, cwd):
    """The directories in which a shell line runs a command that acts on the directory itself: a build, a test runner, a
    git command that changes the repository, or inline code that writes. Any other command, a file tool and a line that
    cannot be parsed give none: the rules of the files that they name come with those files."""
    if not cmd or name in WRITE_TOOLS or name == "apply_patch":
        return []
    import shlex

    argv = t.get("command", t.get("cmd"))
    shell = (shlex.join(map(str, argv)) if isinstance(argv, list) else cmd).replace("\\\n", "")
    out, words, dirs, inline = [], [], [], []
    try:
        for kind, word, first, last, redirect in list(shell_parts(shell)) + [("separator", ";", 0, 0, "")]:
            if kind == "word":
                if not redirect:
                    words.append(word)
                elif redirect in ("<<", "<<-"):
                    inline.append(cwd if code_reader(words) else "")
                continue
            if kind == "heredoc":
                at = inline.pop(0) if inline else ""
                if at and CODE_WRITES.search(shell[first:last]) and at not in out:
                    out.append(at)
                continue
            while words and words[0] in SHELL_KEYWORDS:
                words.pop(0)
            if len(words) == 2 and words[0] == "cd" and word in (";", "\n", "&&"):
                new = absolute_path(words[1], cwd)
                if os.path.isdir(new):
                    cwd = new
            else:
                at = acts_in(words, cwd)
                if at and at not in out:
                    out.append(at)
            if word == "(":
                dirs.append(cwd)
            elif word == ")" and dirs:
                cwd = dirs.pop()
            words = []
    except Exception:
        return []
    return out


def code_reader(words):
    """Whether a command reads its program from standard input (`python -`, `bash`)."""
    head = shell_head(words)
    return head is not None and bool(CODE_PROGRAM.match(os.path.basename(words[head]))) and \
        not [w for w in words[head + 1:] if not w.startswith("-")]


def acts_in(words, cwd):
    """The directory that one command, given as its words, builds, tests, publishes or changes as a whole, or ''."""
    head = shell_head(words)
    if head is None:
        return ""
    program, args = os.path.basename(words[head]), words[head + 1:]
    if program in DIR_COMMANDS:
        return cwd
    if program == "git":
        while args and args[0].startswith("-"):
            if args[0] == "-C" and len(args) > 1:
                cwd = absolute_path(args[1], cwd)
            args = args[2:] if args[0] in ("-C", "-c") else args[1:]
        lists = args[1:2] in ([], ["-l"], ["--list"]) if args[:1] == ["tag"] else args[1:2] in (["list"], ["show"])
        return cwd if args and args[0] in GIT_WRITES and not (args[0] in ("tag", "stash") and lists) else ""
    if CODE_PROGRAM.match(program):
        for i, w in enumerate(args):
            if w == "-m":                                   # a module: a test runner, a build
                return cwd
            if w in ("-c", "-e"):
                return cwd if i + 1 < len(args) and CODE_WRITES.search(args[i + 1]) else ""
            if not w.startswith("-"):
                break
    return ""


def part_reads(words):
    """Whether one command of a shell line, given as its words, is a reader that writes and runs no file."""
    head = shell_head(words)
    if head is None:
        return False
    program, args = os.path.basename(words[head]), words[head + 1:]
    if program not in READ_COMMANDS or program == "find" and FIND_ACTIONS & set(args):
        return False
    if program == "sort" and any(a == "-o" or a.startswith(("-o", "--output")) for a in args):
        return False
    if program == "git":
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if args[i] in ("-C", "-c") else 1
        return i < len(args) and args[i] in GIT_READS
    return True


def reads_only(name, t, cmd, cwd):
    """Whether a tool call only reads: a read tool, or a shell line whose commands are all readers (cat, grep, ls,
    git log and the like) and that writes or runs no file. Any other call, and a line that cannot be parsed, is not."""
    if name in READ_TOOLS:
        return True
    if not cmd or call_paths(name, t, cmd, cwd):
        return False
    import shlex

    argv = t.get("command")
    shell = (shlex.join(map(str, argv)) if isinstance(argv, list) else cmd).replace("\\\n", "")
    words, seen = [], False
    try:
        for kind, word, _, _, redirect in list(shell_parts(shell)) + [("separator", ";", 0, 0, "")]:
            if kind == "word":
                if not redirect:
                    words.append(word)
                continue
            if kind == "heredoc":
                return False
            if words:
                if not part_reads(words):
                    return False
                seen = True
            words = []
    except Exception:
        return False
    return seen


def rule_block(hk, h, st, name, t, cmd, room):
    """The rules of past incidents for the files this call writes or runs, and for the directory of a command that acts
    on its directory (`run_dirs`), newest first, each once per context; a call that only reads gets none. What does not fit is counted with the command that lists
    it. The first call on a file that a rule names is held (`hk.hold`), once per file and context: its rules are read
    before it runs. A rule for a directory comes with the call."""
    from . import hook as H
    lex = hk.lex
    cwd = t.get("workdir") if isinstance(t.get("workdir"), str) and t["workdir"] else h.get("cwd") or ""
    if name == "apply_patch" and isinstance(h.get("tool_input"), str):
        t = {"patch": h["tool_input"]}
    if reads_only(name, t, cmd, cwd):
        return ""
    files = call_paths(name, t, cmd, cwd)
    paths = list(dict.fromkeys(files + run_dirs(name, t, cmd, cwd)))
    if not paths:
        return ""
    sub = st.setdefault("agents", {}).setdefault(str(h["agent_id"]), {}) if h.get("agent_id") else st
    seen = sub.setdefault("rules", {})
    if not hk.m.projects:
        hk.m._load_hidden()
        hk.m.projects = hk.m._projects()
    rows = [r for r in index(hk).rules_at(paths, shared_dirs(hk), siblings=False) if r[2] not in seen]
    if not rows:
        return ""
    lines, used = [lex.rule_head], len(lex.rule_head)
    for rule, target, rid, *_ in rows[:cfg(hk, "ref_lines")]:
        line = lex.rule_line % (rule, H.show_path(target), rid)
        if used + len(line) + 1 > room:
            break
        lines.append(line)
        used += len(line) + 1
    while len(lines) - 1 < len(rows):
        import shlex

        omitted = rows[len(lines) - 1:]
        pointer = lex.rule_more % (len(omitted), shlex.join(dict.fromkeys(r[1] for r in omitted)))
        if used + len(pointer) + 1 <= room:
            break
        if len(lines) == 1:
            return ""
        used -= len(lines.pop()) + 1
    held, own = sub.setdefault("held", []), {os.path.realpath(f) for f in files}
    for _, target, rid, *_ in rows[:len(lines) - 1]:
        seen[rid] = H.now()
        hk.dirty = True
        real = os.path.realpath(target)
        if real in own and real not in held and not os.path.isdir(real) and cfg(hk, "hold"):
            held.append(real)
            hk.hold = True
    if len(lines) - 1 < len(rows):
        lines.append(pointer)
    return "\n".join(lines)


FAIL_RULES = 4                    # rules after a failed tool call
ERROR_MAX = 4000                  # characters of a failed call's error that are read


def on_failure(hk, h, st):
    """PostToolUseFailure: the rules of past incidents whose error excerpt is in the error, then those for the call's
    own files, not the directories above them (paths that only appear in the error's text are not matched: a failed grep or test prints
    any path). A rule shown before the call can come once more here; each once per context, at most FAIL_RULES."""
    from . import hook as H
    own = st.setdefault("agents", {}).setdefault(str(h["agent_id"]), {}) if h.get("agent_id") else st
    if step_rows(hk):                                       # a step that failed was not taken
        i = h.get("tool_input") if isinstance(h.get("tool_input"), dict) else {}
        call = H.operation_texts(h.get("tool_name"), h.get("tool_input"),
                                 h.get("cwd") or (i.get("workdir") if isinstance(i.get("workdir"), str) else ""))[0]
        unmark_steps(hk, own, lambda x, _: x == digest(call))
    if h.get("is_interrupt"):
        return ""
    err = str(h.get("error") or "")[:ERROR_MAX]
    t = h.get("tool_input") if isinstance(h.get("tool_input"), dict) else {}
    name, cmd = str(h.get("tool_name") or ""), t.get("command", t.get("cmd"))
    cmd = " ".join(map(str, cmd)) if isinstance(cmd, list) else cmd if isinstance(cmd, str) else ""
    cwd = t.get("workdir") if isinstance(t.get("workdir"), str) and t["workdir"] else h.get("cwd") or ""
    paths = list(dict.fromkeys(call_paths(name, t, cmd, cwd) + read_paths(name, t, cmd, cwd)))
    if not hk.m.projects:
        hk.m._load_hidden()
        hk.m.projects = hk.m._projects()
    ix = index(hk)
    sub = st.setdefault("agents", {}).setdefault(str(h["agent_id"]), {}) if h.get("agent_id") else st
    seen = sub.setdefault("rules_err", {})
    own_files = {os.path.realpath(x) for x in paths if not os.path.isdir(x)}
    rows = [r for r in ix.rules_for_error(err) +
            [r for r in ix.rules_at(paths, shared_dirs(hk), siblings=False) if os.path.realpath(r[1]) in own_files]
            if r[2] not in seen]
    lex, lines = hk.lex, [hk.lex.rule_fail_head]
    for rule, where, rid, *_ in rows:
        if rid in seen or len(lines) > FAIL_RULES:
            continue
        lines.append(lex.rule_line % (rule, H.show_path(where) if where.startswith("/") else where, rid))
        seen[rid] = H.now()
        hk.dirty = True
    if len(lines) == 1:
        return ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUseFailure", "additionalContext": "\n".join(lines)}},
                      ensure_ascii=False)


def shared_picks(hk, task, text, names=()):
    """The skills that fit the task and the shared rules, knowledge and know-how that match the work, of the ones whose
    scope reaches the projects ``names`` (a domain's rules only in that domain's projects; another project's own
    entries are not shared).  Relevance decides, not a count: a skill stays when its rank (by name and stated purpose)
    reaches `recall_skill_min` of the best skill's, a rule, knowledge or know-how entry when it has two of the work's
    search units and covers `recall_min` of them."""
    from .text import rank_skills
    ix, names = index(hk), list(names)

    def shared(r):
        return (not r.get("project") or r["project"] in names) and ix.applies(r, names)
    ranked = rank_skills(task, [r for r in ix.of_kind("skill") if shared(r)])
    floor = cfg(hk, "recall_skill_min") * ranked[0][0] if ranked else 0
    picks = [r for value, r, _ in ranked if value >= floor]
    return picks + [r for _, us, r in ix.search(text, kinds=("rule", "knowledge", "knowhow"), limit=None,
                                                floor=cfg(hk, "recall_min"), applies_to=names)
                    if len(us) >= 2 and shared(r)]


def recall_data(hk, project, task="", command="", path=""):
    """What `labmemo recall` finds, as data: {"project", "conflict", "state", "scenes", "references"}. The text and the
    JSON of `recall` are both made from it, so they always hold the same records."""
    from . import hook as H
    lex, ix = hk.lex, index(hk)
    p = next((x for x in hk.table if project and (x["name"] == project or x["rx"].fullmatch(project))), None)
    if p is None and path:
        p = next((x for x in hk.table if x["name"] == hk.m.project_of_path(path)), None)
    if p is None and project:
        raise H.MemoryError_(tx("unknown project %s") % project)
    out = {"project": p["name"] if p else None, "conflict": lex.record_conflict + "\n" + lex.record_naming,
           "state": (state_text(hk, p["track"], H.TRACK_MAX, conflict=False) or "") if p else "", "scenes": [],
           "references": []}
    project_cmd = project_command(command)
    if command or path:
        h = {"tool_name": "Bash" if command else "Read", "cwd": p["root"] if p else "",
             "tool_input": {"command": command} if command else {"file_path": path}}
        out["scenes"] = hk.scene_texts(h, {}, H.TOOL_MAX[hk.tool], project_cmd)
    text = " ".join(x for x in (task, command) if x)
    if text:
        names = [p["name"]] if p else []
        kinds = ("decision", "rejection", "constraint", "knowhow", "incident")
        project_text = " ".join(x for x in (task, project_cmd) if x)
        named = id_refs(hk, project_text, [p["track"]] if p else []) + name_refs(hk, text)
        items = [(k, line) for k, line, _ in named]
        hits = ix.search(text, projects=names, kinds=kinds, limit=cfg(hk, "recall_lines")) if names else []
        hits = [x for x in hits if x[0] >= cfg(hk, "recall_min")]
        items += [(r["id"], record_ref(hk, r)) for _, _, r in hits]
        items += [(r["id"], record_ref(hk, r)) for r in shared_picks(hk, task, text, names)]
        hits = [x for x in ix.search(text, projects=names, kinds=kinds + ("rule", "knowledge", "paper", "skill"),
                                     others=True, limit=4, applies_to=names) if x[0] >= cfg(hk, "ask_work")]
        items += [(r["id"], record_ref(hk, r)) for _, _, r in hits]
        seen = set()
        for k, line in items:
            if k in seen:
                continue
            seen.add(k)
            ref, r = {"id": k, "line": line}, ix.get(k)
            if r:
                ref.update({f: r[f] for f in ("kind", "project", "scope", "status", "date", "title", "text")},
                           source="%s:%d" % (r["path"], r["line"]))
            out["references"].append(ref)
    return out


def recall(hk, project, task="", command="", path=""):
    """What `labmemo recall` prints: the project's state, the rules of the scenes the command or path hits, and the
    references the task names or that cover it (the project's first, then the other projects' and the shared rules)."""
    d = recall_data(hk, project, task, command, path)
    blocks = [d["conflict"]] + [x for x in [d["state"]] if x] + d["scenes"]
    if d["references"]:
        blocks.append(hk.lex.layer_refs_head + "\n" + "\n".join(r["line"] for r in d["references"]))
    return "\n\n".join(blocks)


def on_post(hk, h, st):
    """PostToolUse of a question tool: keep the answers with the session's statements."""
    from . import hook as H
    if hk.opts.get("ledger") is False or h.get("agent_id") or H.is_worker() or str(h.get("tool_name") or "") not in ASK_TOOLS:
        return ""
    resp, path, stamp = h.get("tool_response"), ledger.path_of(hk.state_path(h)), H.now()
    answers = resp.get("answers") if isinstance(resp, dict) else None
    if isinstance(answers, dict):
        for q, a in answers.items():
            ledger.add(path, "answer", a if isinstance(a, str) else json.dumps(a, ensure_ascii=False), stamp,
                       question=str(q), config=hk.m.config)
    elif isinstance(resp, str):
        ledger.add(path, "answer", resp, stamp, config=hk.m.config)
    return ""
