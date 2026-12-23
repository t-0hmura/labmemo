"""Readers that turn files into records. Files stay the source of truth; nothing here writes.

A record is a dict with:
  id        project-qualified id from the content, e.g. "petase-path:D12", "petase-path:S3",
            "petase-path:log:2026-11-20:1a2b3c" (a hash of the title), "petase-path:x:2026-10-02:4d5e6f" (a hash of a
            rejection's text), "global:rules:principles".
  project   the owning project name, or "" for shared (global / domain) records
  scope     "project" | "domain:<name>" | "global"
  kind      decision | rejection | constraint | state | todo | log | incident | rule | knowledge | skill | note | entry kinds
  status    active | superseded | corrected | retracted | (entry stages: candidate | trial | retired)
  title, text, date ("" when unknown)
  by        "user" | "agent" for decisions
  source    {"path", "line", "end_line"}; ``sha`` (of the lines) is added by the index
  links     {"replaced_by": id, ...} when known
"""

import csv
import fnmatch
import glob
import hashlib
import html.parser
import json
import os
import re
from textwrap import dedent

from .words import EN, JA

D_LINE = re.compile(r"^(?:- )?D(\d+) (\d{4}-\d{2}-\d{2})\s*(?:·\s*)?(.*)$")
X_LINE = re.compile(r"^(?:- )?× (\d{4}-\d{2}-\d{2})\s*(?:·\s*)?(.*)$")
ANY_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
S_LINE = re.compile(r"^(?:[-*] |\d+\. )?S(\d+)\s+(.*)$")
H2 = re.compile(r"^## (.*?)\s*$")
H3 = re.compile(r"^### (.*?)\s*$")
H1 = re.compile(r"^# (.*?)\s*$")
DATED = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*(.*)$")


def read_lines(path, *, strict=False):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().split("\n")
    except OSError:
        if strict:
            raise
        return None


def h6(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:6]


def _unique(seen, base):
    n = seen[base] = seen.get(base, 0) + 1
    return base if n == 1 else "%s~%d" % (base, n)


def _rec(id_, project, scope, kind, title, text, path, line, end_line=None, status="active", date="", links=None):
    return {"id": id_, "project": project, "scope": scope, "kind": kind, "status": status, "title": title.strip(),
            "text": text.strip(), "date": date, "source": {"path": path, "line": line, "end_line": end_line or line},
            "links": links or {}}


def sections(lines, pattern=H2):
    """[(heading, start_line_no (1-based, the heading), end_line_no, body_lines)] for each heading."""
    out, cur = [], None
    for i, line in enumerate(lines, 1):
        m = pattern.match(line)
        if m:
            if cur:
                out.append(cur)
            cur = [m.group(1), i, i, []]
        elif cur is not None:
            cur[2] = i
            cur[3].append(line)
    if cur:
        out.append(cur)
    for c in out:                                   # drop trailing blank lines from the range
        while c[3] and not c[3][-1].strip():
            c[3].pop()
            c[2] -= 1
    return [tuple(c) for c in out]


# --- per-project files ------------------------------------------------------------------------------

def decision_by(body, v):
    """Only a standalone marker in the last field identifies an agent's choice."""
    _, sep, field = body.rpartition("·")
    if sep and field.strip() in (v.agent_choice_marker, EN.agent_choice_marker, JA.agent_choice_marker):
        return "agent"
    return "user"


def change_references(body, v=JA):
    """The matches of v.change_reference_pattern (「D<n> を置き換え」 / "replaces D<n>") in a decision line's body, the
    text after "D<n> YYYY-MM-DD · ": only in the decision's own text, not in its marks or the user's words."""
    if not re.search(v.change_reference_pattern, body):
        return []
    from .premises import Marks
    return list(re.finditer(v.change_reference_pattern, Marks(body, v).base))


def decisions(project, path, v=JA):
    lines = read_lines(path)
    if lines is None:
        return []
    out, topic, in_index, seen = [], "", False, {}
    for i, line in enumerate(lines, 1):
        if line.startswith(v.index_end_prefix):
            in_index = False
            continue
        if line.startswith(v.index_start_prefix):
            in_index = True
            continue
        if in_index:
            continue
        m = H2.match(line)
        if m:
            topic = m.group(1)
            continue
        m = D_LINE.match(line)
        if m:
            n, date, body = m.groups()
            held = any(re.search(r"(?:^|\s·\s*)" + re.escape(x), body) for x in {v.hold_marker, EN.hold_marker, JA.hold_marker})
            out.append(dict(_rec("%s:D%s" % (project, n), project, "project", "decision", topic, body, path, i, date=date,
                                 status="pending" if held else "active"), by=decision_by(body, v)))
            continue
        m = X_LINE.match(line)
        if m:
            date, body = m.groups()
            rid = _unique(seen, "%s:x:%s:%s" % (project, date, h6(body)))
            out.append(_rec(rid, project, "project", "rejection", v.rejected_heading, body, path, i, date=date))
    return out


def replaced_decisions(project, path, v=JA, *, monthly_lines=None):
    """Old decisions with their successors. Only the dedicated archive allows arbitrary headings."""
    lines = monthly_lines if monthly_lines is not None else read_lines(path)
    if lines is None:
        return []
    out, status, by, head = [], "retired", None, v.archived_decisions
    for i, line in enumerate(lines, 1):
        if not line.startswith(("## ", "D", "- D")):
            continue
        m = re.match(v.archive_replaced_pattern, line)
        if m and (monthly_lines is None or m.group("action") in (v.replace_action, v.correct_action)):
            status = "corrected" if m.group("action").startswith(v.correct_action) else "superseded"
            by, head = "%s:D%s" % (project, m.group("number")), line[3:].strip()
            continue
        m = re.match(v.archive_retracted_pattern, line)
        if m:
            status, by, head = "retracted", None, line[3:].strip()
            continue
        if line.startswith("## "):
            status, by, head = "retired", None, line[3:].strip()
            continue
        m = D_LINE.match(line)
        if m:
            n, date, body = m.groups()
            if monthly_lines is not None and status == "retired":
                # Older Japanese archives mix superseded decisions with completed one-off tasks.
                if v.language != "ja" or not re.match(r"^\d{4}-\d{2}-\d{2} DECISIONS\.md から移した行（置き換え済み・", head):
                    continue
                reason = re.fullmatch(r"\s*- 移した理由：置き換え済み（D(\d+)）\s*", lines[i]) if i < len(lines) else None
                if not reason:
                    continue
                by = "%s:D%s" % (project, reason[1])
            out.append(dict(_rec("%s:D%s" % (project, n), project, "project", "decision", head, body, path, i,
                                 status=status, date=date, links={"replaced_by": by} if by else {}),
                            by=decision_by(body, v)))
    return out


def monthly_records(rows, known, v):
    """Resolve priority and legacy change dates against the current decisions, even on a cache hit."""
    for r in rows:
        if r["kind"] != "decision":
            yield r
            continue
        if r["id"] in known:
            continue
        if r["status"] == "retired":
            # The mixed archive gives a move date. The successor supplies the change date and action.
            successor = known.get(r["links"]["replaced_by"])
            if not successor:
                continue
            old = r["id"].rsplit(":", 1)[1]
            change = next((m for m in change_references(successor["text"], v)
                           if old in re.findall(r"D\d+", m["ids"])), None)
            if not change:
                continue
            corrected = change["action"] == v.correct_reference
            title = v.archive_change.format(date=successor["date"], number=successor["id"].rsplit(":D", 1)[1],
                                            action=v.correct_action if corrected else v.replace_action)
            r = dict(r, status="corrected" if corrected else "superseded", title=title)
        yield r


def track(project, path, v=JA, lines=None):
    """The track (AGENTS.md): one record per section, plus one per constraint line S<n>."""
    if lines is None:
        lines = read_lines(path)
    if lines is None:
        return []
    out = []
    for head, start, end, body in sections(lines):
        if v.track_constraints_prefix in head:
            other, last = [], None
            for j, line in enumerate(body, start + 1):
                m = S_LINE.match(line.strip())
                if m:
                    d = ANY_DATE.search(m.group(2))
                    last = _rec("%s:S%s" % (project, m.group(1)), project, "project", "constraint",
                                v.track_constraints, m.group(2), path, j, date=d.group(1) if d else "")
                    out.append(last)
                elif last is not None and line[:1] in " \t" and line.strip():      # an indented continuation
                    last["text"] += "\n" + line.strip()
                    last["source"]["end_line"] = j
                elif line.strip() and line.strip() not in (v.none_label, v.none_period, "None", "None."):
                    other.append(line)
                    last = None
                else:
                    last = None
            if other:                   # text of the section that is not an S line
                out.append(_rec("%s:track:constraints" % project, project, "project", "constraint", head,
                                "\n".join(other), path, start, end))
            continue
        kind = "todo" if head.startswith(v.track_todo) else "state"
        text = "\n".join(body)
        if text.strip():
            out.append(_rec("%s:track:%s" % (project, _slug(head, 40)), project, "project", kind, head, text, path, start, end))
    return out


OUTCOMES = {"failed": "failed", "partial": "partial", "worked": "worked", "失敗": "failed", "一部成功": "partial",
            "成功": "worked"}
ATTEMPT = re.compile(r"^(?:attempt|試行)\s*[(（]\s*(%s)\s*[)）]\s*(?::\s|：)\s*(.+?)\s*(?::\s|：)\s*(.+)$"
                     % "|".join(OUTCOMES))
# a path an entry names: absolute (or under ~), or relative with a directory and an extension; quotes and marks around
# it are not part of it
PATH_IN_TEXT = re.compile(r"(?<![\w.~/-])(~?/[\w.@+-]+(?:/[\w.@+-]+)+|[\w.@+-]+(?:/[\w.@+-]+)+\.\w{1,8})(?![\w/-])")


CHECKED = re.compile(r"(?: \(checked: .+\)|（確認：.+）)$")       # the command that decided a success (record attempt --check)


def attempt(title):
    """(outcome, path, what tried) of an attempt's LOG title, or None. The outcome is failed, partial or worked."""
    m = ATTEMPT.match(title.strip())
    return (OUTCOMES[m.group(1)], m.group(2), m.group(3)) if m else None


RULE_LINE = re.compile(r"(?m)^\s*(?:- )?(?:Rule|指示)\s*[:：]\s*(.+?)\s*$")
ON_LINE = re.compile(r"(?m)^\s*(?:- )?(?:On|対象)\s*[:：]\s*(.+?)\s*$")
ERROR_LINE = re.compile(r"(?m)^\s*(?:- )?(?:Error|エラー文)\s*[:：]\s*(.+?)\s*$")
SIGNATURE_MIN = 8                 # characters an error excerpt needs to call its rule up


def signature(text):
    """An error text as it is compared: lower case, white space collapsed."""
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def incident_rule(text):
    """(rule, [absolute targets], [error signatures]) of an incident's body: its Rule, On and Error lines (指示・対象・
    エラー文); ("", [], []) without a rule."""
    rule, on = RULE_LINE.search(text or ""), ON_LINE.search(text or "")
    if not rule:
        return "", [], []
    targets = [os.path.realpath(os.path.expanduser(p)) for p in paths_in(on.group(1) if on else "")
               if p.startswith(("/", "~"))]
    errors = [s for s in (signature(e) for e in ERROR_LINE.findall(text)) if len(s) >= SIGNATURE_MIN]
    return rule.group(1), list(dict.fromkeys(targets)), list(dict.fromkeys(errors))


def paths_in(text):
    """The file paths a text names, in order, once each, without a trailing full stop or colon."""
    out = []
    for p in PATH_IN_TEXT.findall(text or ""):
        p = p.rstrip(".:")
        if p and p not in out and not p.startswith("//"):
            out.append(p)
    return out


def log(project, path, *, monthly_words=None):
    """Dated sections of LOG.md (and log/YYYY-MM.md): one record each; titles starting with incident are incidents
    and titles `attempt (failed|partial|worked): <file>: <what>` are attempts (`files` holds the file)."""
    # An I/O error must abort the index transaction, not cache an empty log at the current timestamp.
    try:
        lines = read_lines(path, strict=True)
    except FileNotFoundError:  # a project may not have a log yet
        return []
    out, seen = [], {}
    for head, start, end, body in reversed(list(sections(lines))):   # new entries go on top: number repeats from the
        m = DATED.match(head)                                         # bottom, so an older entry keeps its id
        if not m:
            continue
        date, title = m.groups()
        tried = attempt(title)
        kind = "attempt" if tried else "incident" if re.match(r"(?i)incident", title) else "log"
        rid = _unique(seen, "%s:log:%s:%s" % (project, date, h6(title)))      # the same when the entry moves files
        r = _rec(rid, project, "project", kind, title, "\n".join(body), path, start, end, date=date)
        if tried:
            r["outcome"], r["files"] = tried[0], [tried[1]]
        out.append(r)
    entries = out[::-1]
    if monthly_words is not None:
        entries += replaced_decisions(project, path, monthly_words, monthly_lines=lines)
    return entries


A_HEAD = re.compile(r"^A(\d+)\b\s*(\d{4}-\d{2}-\d{2})?\s*(.*)$")


def archive(project, path):
    """ARCHIVE.md: the full text of the track items that were cut to their first sentence, one record per `## A<n>`."""
    lines = read_lines(path)
    if lines is None:
        return []
    out = []
    for head, start, end, body in sections(lines):
        m = A_HEAD.match(head)
        if m:
            out.append(_rec("%s:A%s" % (project, m.group(1)), project, "project", "archive", m.group(3) or head,
                            "\n".join(body), path, start, end, date=m.group(2) or ""))
    return out


def project_records(project, root, v=JA, records=None):
    rd = records or root
    out = []
    out += decisions(project, os.path.join(rd, "DECISIONS.md"), v)
    out += replaced_decisions(project, os.path.join(rd, "log", "decisions_replaced.md"), v)
    out += track(project, os.path.join(root, "AGENTS.md"), v)
    out += log(project, os.path.join(rd, "LOG.md"))
    out += archive(project, os.path.join(rd, "ARCHIVE.md"))
    known = {r["id"]: r for r in out}
    for p in sorted(glob.glob(os.path.join(rd, "log", "[0-9][0-9][0-9][0-9]-[0-9][0-9].md"))):
        for r in monthly_records(log(project, p, monthly_words=v), known, v):
            known[r["id"]] = r
            out.append(r)
    return out


# --- shared files -----------------------------------------------------------------------------------

def _slug(head, width=48):
    """A short id part from a heading: the text before its first parenthesis, with runs of non-word characters as -."""
    head = re.split(r"[（(]", head, maxsplit=1)[0]
    return re.sub(r"\W+", "-", head).strip("-")[:width] or "section"


def _is_must(head, v):
    return head.startswith(v.must_heading)


SPLIT_MAX = 8000   # characters: a longer ## section is also cut at its ### headings, so that a search can rank its parts


def _split_long(secs, skip_must=False, v=JA):
    """Sections [(heading, start, end, body)] with each one longer than SPLIT_MAX characters cut at its ### headings:
    the text before the first ### keeps the section, and each ### part becomes a section titled "<sub> (<section>)",
    whose id part is the subsection's own (_slug stops at the parenthesis)."""
    out = []
    for head, start, end, body in secs:
        cut = [i for i, l in enumerate(body) if H3.match(l)]
        if not cut or len("\n".join(body)) <= SPLIT_MAX:
            out.append((head, start, end, body))
            continue
        top = body[:cut[0]]
        while top and not top[-1].strip():
            top.pop()
        out.append((head, start, start + len(top), top))
        for a, b in zip(cut, cut[1:] + [len(body)]):
            sub, part = H3.match(body[a]).group(1), body[a + 1:b]
            while part and not part[-1].strip():
                part.pop()
            if not (skip_must and _is_must(sub, v)):
                out.append(("%s (%s)" % (sub, head), start + 1 + a, start + 1 + a + len(part), part))
    return out


def markdown_sections(path, scope, kind, prefix, project="", skip_must=False, lead=False, v=JA, lines=None):
    """One record per ## section of a Markdown file (the file's text before the first heading is skipped); a section
    longer than SPLIT_MAX characters, one per part between its ### headings.

    With ``skip_must``, required rules sections and subsections are left out (``must_rules`` reads them line by line).
    With ``lead``, the text before the first ## also becomes a record (id ``<prefix>:lead``), titled by the # heading.
    """
    if lines is None:
        lines = read_lines(path)
    if lines is None:
        return []
    secs = _split_long(sections(lines), skip_must, v)
    if lead:
        first = secs[0][1] if secs else len(lines) + 1
        top = lines[:first - 1]
        title = next((m.group(1) for m in map(H1.match, top) if m), "") or os.path.basename(path)
        body = [l for l in top if not H1.match(l)]
        while body and not body[-1].strip():
            body.pop()
        secs = [(title, 1, max(1, len(body)), body, "lead")] + secs
    return _section_records(secs, path, scope, kind, prefix, project, skip_must, v)


def _section_records(secs, path, scope, kind, prefix, project="", skip_must=False, v=JA):
    out, seen = [], ({"lead": 1} if any(len(s) > 4 for s in secs) else {})
    for sec in secs:
        head, start, end, body = sec[:4]
        if len(sec) > 4:                                # the lead: its id part is fixed
            text = "\n".join(body)
            if text.strip():
                out.append(_rec("%s:lead" % prefix, project, scope, kind, head, text, path, start, end))
            continue
        if skip_must:
            if _is_must(head, v):
                continue
            kept, inside = [], False
            for line in body:
                if line.startswith("#"):
                    inside = bool(H3.match(line)) and _is_must(line.lstrip("# "), v)
                if not inside:
                    kept.append(line)
            body = kept
        text = "\n".join(body)
        if not text.strip():
            continue
        slug = _slug(head)
        n = seen[slug] = seen.get(slug, 0) + 1
        out.append(_rec("%s:%s%s" % (prefix, slug, "" if n == 1 else "~%d" % n), project, scope, kind, head, text,
                        path, start, end))
    return out


def must_rules(path, scope, prefix, v=JA, lines=None):
    """The bullets of every required rules section (## or ###) as rules, one record per bullet.

    Ids are ``<prefix>:<n>`` for the first such section of the file, ``<prefix>~2:<n>`` for the second, and so on.
    """
    if lines is None:
        lines = read_lines(path)
    if lines is None:
        return []
    found = []
    for pattern in (H2, H3):
        found += [s for s in sections(lines, pattern) if _is_must(s[0], v)]
    out = []
    for k, (head, start, end, body) in enumerate(sorted(found, key=lambda s: s[1]), 1):
        px = prefix if k == 1 else "%s~%d" % (prefix, k)
        n = 0
        for j, line in enumerate(body, start + 1):
            if line.startswith("#"):
                break
            if line.startswith("- "):
                n += 1
                out.append(_rec("%s:%d" % (px, n), "", scope, "rule", head, line[2:], path, j))
    return out


# --- dated directories and HTML reports --------------------------------------------------------------

DATE_DIR = re.compile(r"^(\d{4})(\d{2})(\d{2})_")
HTML_SKIP = {"script", "style", "svg", "noscript", "template", "math", "head"}
HTML_BLOCK = {"p", "div", "li", "tr", "br", "section", "article", "table", "ul", "ol", "dd", "dt", "figcaption",
              "blockquote", "pre", "h3", "h4", "h5", "h6", "td", "th", "caption", "header", "footer", "main", "aside"}
LINK_ID = re.compile(r"doi\.org/10\.|arxiv\.org/(abs|pdf)/|^10\.\d{4,9}/", re.I)
DATA_URI = re.compile(r"data:[\w.+/-]*;base64,[A-Za-z0-9+/=\s]*")
B64_REST = re.compile(r"[A-Za-z0-9+/=\s]*")


def dated_dirs(root):
    """The dated working directories directly under a project root (names starting with YYYYMMDD_)."""
    try:
        return sorted(e.path for e in os.scandir(root) if DATE_DIR.match(e.name) and e.is_dir())
    except OSError:
        return []


def dated_files(dd, pool=None):
    """(files, report dirs) of a dated directory: README.md and report*.md|html, the README.md of each directory one
    level down (whether it exists is left to the caller), and the *.md|html of directories named report*."""
    try:
        with os.scandir(dd) as scan:
            entries = sorted(scan, key=lambda e: e.name)
    except OSError:
        return [], []
    batch = 64
    if pool is None or len(entries) <= batch:
        return _dated_entries(entries)
    # On network filesystems is_dir can require a separate lookup for each entry.
    # Collect batches in name order so duplicate record IDs keep the same winner.
    files, reports = [], []
    batches = (entries[i:i + batch] for i in range(0, len(entries), batch))
    for names, dirs in pool.map(_dated_entries, batches):
        files.extend(names)
        reports.extend(dirs)
    return files, reports


def _dated_entries(entries):
    files, reports = [], []
    for e in entries:
        low = e.name.lower()
        if e.name.startswith("."):
            continue
        if e.is_dir():
            files.append(os.path.join(e.path, "README.md"))
            if low.startswith("report"):
                reports.append(e.path)
                try:
                    files += sorted(x.path for x in os.scandir(e.path) if x.name.lower().endswith((".md", ".html")))
                except OSError:
                    pass
        elif e.name == "README.md" or low.startswith("report") and low.endswith((".md", ".html")):
            files.append(e.path)
    return files, reports


def dated_note(project, root, path):
    """The sections of a README or report in a dated directory, as notes dated by the directory's name."""
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    folder = rel.split("/", 1)[0]
    m = DATE_DIR.match(folder)
    stem = rel[:-3] if rel.endswith(".md") else rel
    prefix = "%s:dir:%s" % (project, stem)
    if path.lower().endswith(".html"):
        recs = _section_records(html_sections(path), path, "project", "note", prefix, project)
    else:
        recs = markdown_sections(path, "project", "note", prefix, project, lead=True)
    for r in recs:
        r["date"] = "%s-%s-%s" % m.groups() if m else ""
        if not r["title"].startswith(folder):
            r["title"] = "%s: %s" % (folder, r["title"])
    return recs


class _HTMLText(html.parser.HTMLParser):
    """Visible text of an HTML page, split into sections at <h1> and <h2>."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.secs = [["", 1, 1, [], "lead"]]
        self.skip, self.head, self.title, self.in_title = 0, None, "", False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if tag == "a" and not self.skip:                # a DOI or arXiv link: keep its target, references cite by it
            href = dict(attrs).get("href") or ""
            if LINK_ID.search(href):
                (self.head[0] if self.head is not None else self.secs[-1][3]).append(" %s " % href)
        if tag in HTML_SKIP:
            self.skip += 1
        elif not self.skip and tag in ("h1", "h2"):
            self.head = [[], self.getpos()[0]]
        elif not self.skip and tag in HTML_BLOCK:
            self.secs[-1][3].append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag in HTML_SKIP:
            self.skip = max(0, self.skip - 1)
        elif not self.skip and tag in ("h1", "h2") and self.head is not None:
            text = " ".join("".join(self.head[0]).split())
            self.secs.append([text or "section", self.head[1], self.head[1], []])
            self.head = None
        elif not self.skip and tag in HTML_BLOCK:
            self.secs[-1][3].append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.skip:
            return
        if self.head is not None:
            self.head[0].append(data)
            return
        self.secs[-1][3].append(data)
        self.secs[-1][2] = self.getpos()[0]


def _strip_data_uris(part):
    end = -1

    def replace(match):
        nonlocal end
        end = match.end()
        return "data:,"

    cleaned = DATA_URI.sub(replace, part)
    return cleaned, end == len(part)


def html_sections(path, chunk=1 << 22):
    """[(heading, start, end, lines)] of an HTML file, read in chunks with embedded base64 data dropped (reports
    embed images and videos; their text is small)."""
    p, rest = _HTMLText(), False
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            while True:
                part = f.read(chunk)
                if not part:
                    break
                if rest:                                    # the base64 run the previous chunk ended in
                    k = B64_REST.match(part).end()
                    part, rest = part[k:], k == len(part)
                    if rest:
                        continue
                part, rest = _strip_data_uris(part)
                p.feed(part)
        p.close()
    except (OSError, AssertionError):
        return []
    out = []
    for sec in p.secs:
        lines = [" ".join(x.split()) for x in "".join(sec[3]).split("\n")]
        sec[3] = [x for x in lines if x]
        if len(sec) > 4:
            sec[0] = " ".join(p.title.split()) or os.path.basename(path)
        out.append(tuple(sec))
    return out


# --- a library of papers (one directory per paper with an ABSTRACT.md) -------------------------------

def shelf_catalog(root, v=JA):
    """{relative dir: {"author", "year", "title", "doi", "arxiv"}} from <root>/CATALOG.tsv (first column: the paper's
    directory relative to root), or None when there is no catalog."""
    lines = read_lines(os.path.join(root, "CATALOG.tsv"))
    if not lines:
        return None
    rows = list(csv.reader((l for l in lines if l.strip()), delimiter="\t"))
    if not rows:
        return None
    head, out = rows[0], {}
    columns = {"author": (v.catalog_author, "first_author", "author"), "year": (v.catalog_year, "year"),
               "title": (v.catalog_title, "title"), "doi": ("DOI", "doi"), "arxiv": ("arXiv ID", "arxiv", "arXiv")}
    cols = {k: next((i for i, h in enumerate(head) if h.strip() in names), None) for k, names in columns.items()}
    for r in rows[1:]:
        if r and r[0].strip():
            out[r[0].strip().strip("/")] = {k: (r[i].strip() if i is not None and i < len(r) else "") for k, i in cols.items()}
    return out


def shelf_papers(root, v=JA):
    """[(ABSTRACT.md path, relative dir, catalog row)] for every paper of a shelf: the catalog's rows when it has one,
    else every directory with an ABSTRACT.md."""
    cat = shelf_catalog(root, v)
    if cat is not None:
        return [(os.path.join(root, rel, "ABSTRACT.md"), rel, row) for rel, row in sorted(cat.items())]
    out = []
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        if "ABSTRACT.md" in names:
            rel = os.path.relpath(dirpath, root).replace(os.sep, "/")
            out.append((os.path.join(dirpath, "ABSTRACT.md"), rel, {}))
    return out


def paper(path, rel, row, ids):
    """One record for a paper: its ABSTRACT.md with the catalog's author, year, title, DOI and arXiv ID."""
    lines = read_lines(path)
    if lines is None:
        return []
    h1 = next((m.group(1) for m in map(H1.match, lines[:5]) if m), "")
    title = " ".join(x for x in (row.get("author"), row.get("year"), row.get("title")) if x) or h1 or os.path.basename(rel)
    meta = ["%s: %s" % (k, row[k.lower()]) for k in ("DOI", "arXiv") if row.get(k.lower())]
    body = "\n".join(meta + [l for l in lines if not H1.match(l)])
    return [_rec(ids.get(rel, "shelf:" + os.path.basename(rel)), "", "global", "paper", title, body, path, 1,
                 len(lines), date=row.get("year", ""))]


def paper_ids(papers):
    """{relative dir: id}: shelf:<directory name>, or shelf:<relative dir> when two papers share a name."""
    names = {}
    for _, rel, _ in papers:
        names.setdefault(os.path.basename(rel), []).append(rel)
    return {rel: "shelf:" + (os.path.basename(rel) if len(names[os.path.basename(rel)]) == 1 else rel)
            for _, rel, _ in papers}


def shelf_indexes(root, papers=None):
    """[(path, id prefix)] of the INDEX.md files of a shelf (the shelves and topics above the papers). With the papers
    of a catalog, the candidates are the directories above them (whether each INDEX.md exists is left to the caller)."""
    if papers is not None:
        dirs = {"."}
        for _, rel, _ in papers:
            parts = rel.split("/")[:-1]
            dirs |= {"/".join(parts[:k]) for k in range(1, len(parts) + 1)}
        return [(os.path.join(root, d, "INDEX.md") if d != "." else os.path.join(root, "INDEX.md"),
                 "shelf:index" + ("" if d == "." else ":" + d)) for d in sorted(dirs)]
    out = []
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        if "ABSTRACT.md" in names:
            dirs[:] = []
            continue
        if "INDEX.md" in names:
            rel = os.path.relpath(dirpath, root).replace(os.sep, "/")
            out.append((os.path.join(dirpath, "INDEX.md"), "shelf:index" + ("" if rel == "." else ":" + rel)))
    return out


# --- the harness's rule origins and knowledge index --------------------------------------------------

KNOWLEDGE_ROW = re.compile(r"^- \[([^\]]+?)\.md\]\([^)]*\)\s*·\s*(.*)$")


def origins(path):
    """ORIGINS.md: one record per line under a heading (a rule and the user's words it came from), titled by the heading."""
    lines = read_lines(path)
    if lines is None:
        return []
    out, seen, head = [], {}, ""
    for i, line in enumerate(lines, 1):
        m = re.match(r"^#{2,4} (.*?)\s*$", line)
        if m:
            head = m.group(1)
        elif line.strip() and head:                 # a bullet, or a rule's original line (S<n> …)
            text = line[2:] if line.startswith("- ") else line.strip()
            rule = text.split("←", 1)[0].strip() or text
            out.append(_rec(_unique(seen, "global:origin:%s" % h6(rule)), "", "global", "origin", head, text, path, i))
    return out


def knowledge_index(path, category, v=JA):
    """The rows of a knowledge category's INDEX.md (file · when to open it · aliases), one record per file."""
    lines = read_lines(path)
    if lines is None:
        return []
    out = []
    for i, line in enumerate(lines, 1):
        m = KNOWLEDGE_ROW.match(line)
        if m:
            out.append(_rec("global:knowledge-index:%s/%s" % (category, m.group(1)), "", "global", "knowledge",
                            v.knowledge_title % (m.group(1), category), m.group(2), path, i))
    return out


def knowledge_aliases(text, v=JA):
    """The aliases named in a knowledge index row."""
    m = re.search(v.alias_pattern(spaces=False) + r"\s*(.*)$", text)
    return [a.strip() for a in re.split(r"[,、]", m.group(1)) if a.strip()] if m else []


# --- the harness layout -----------------------------------------------------------------------------

def harness_projects(map_path, v=JA, *, strict=False):
    """[(name, aliases, dir, field)] from a harness project map (TSV with project, alias, track and domain columns)."""
    out = []
    try:
        with open(map_path, encoding="utf-8") as f:
            rows = list(csv.DictReader((l for l in f if not l.startswith("#")), delimiter="\t"))
    except OSError:
        if strict:
            raise
        return out
    for r in rows:
        name, track_path = (r.get("project") or "").strip(), (r.get("track") or "").strip()
        if not name or not track_path:
            continue
        aliases = [a.strip() for a in re.split(r"[,、]", r.get(v.map_aliases) or "") if a.strip() and a.strip() != name]
        out.append((name, aliases, os.path.dirname(track_path.split("#")[0]), (r.get(v.map_domain) or "").strip()))
    return out


def harness_restricted(home):
    """(files, roots, list files) that the harness keeps away from the main agent: active rows of
    state/flagged.tsv (files a safety stop touched) and the roots in hooks/zones.tsv (worker-only projects,
    whose AGENTS.md, DECISIONS.md, LOG.md and log/*.md stay readable). Re-read on every refresh."""
    flagged = os.path.join(os.environ.get("JOBWAIT_STATE") or os.path.join(home, "state"), "flagged.tsv")
    zones = os.environ.get("HARNESS_ZONES") or os.path.join(home, "hooks", "zones.tsv")      # as the harness guard
    files, roots = set(), set()
    for line in read_lines(flagged) or []:
        cols = line.split("\t")
        if len(cols) > 1 and cols[1].startswith("/") and cols[0] != "cleared":
            files.add(os.path.normpath(cols[1]))            # as written: resolving 1,000+ paths on NFS takes seconds
    for line in read_lines(zones) or []:
        if line.strip().startswith("/"):
            roots.add(os.path.realpath(line.strip()))
    return files, roots, [flagged, zones]


def zone_note(rel):
    """The files of a worker-only root that stay readable, as the harness guard decides: any README.md, a dispatch note
    (task*.md, TASK*.md, *_task*.md, but not a worker's answer), the root's AGENTS.md, CLAUDE.md, DECISIONS.md and LOG.md,
    and log/*.md."""
    parts, b = rel.split("/"), os.path.basename(rel)
    task = any(fnmatch.fnmatchcase(b, pat) for pat in ("task*.md", "TASK*.md", "*_task*.md"))
    return b == "README.md" or ("answer" not in b.lower() and task) \
        or rel in ("AGENTS.md", "CLAUDE.md", "DECISIONS.md", "LOG.md") \
        or (len(parts) == 2 and parts[0] == "log" and b.endswith(".md"))


def harness_skill_paths(home):
    """The harness's named skills, including symlinked directories."""
    return sorted(glob.glob(os.path.join(home, "skills", "*", "SKILL.md")))


def skill_summary(path, lines=None):
    """The description in a SKILL.md's front matter, or its first prose paragraph."""
    if lines is None:
        lines = read_lines(path)
    if not lines:
        return []
    name = os.path.basename(os.path.dirname(path))
    prefix = "global:skill:" + name
    start = 0
    if lines[0].strip() == "---":
        stop = next((i for i in range(1, len(lines)) if lines[i].rstrip() in ("---", "...")), 0)
        if stop:
            start = stop + 1
            for i in range(1, stop):
                if not lines[i].startswith("description:"):
                    continue
                end = i + 1
                while end < stop and (not lines[end].strip() or lines[end][:1].isspace()):
                    end += 1
                while end > i + 1 and not lines[end - 1].strip():
                    end -= 1
                first = lines[i].partition(":")[2].strip()
                rest = lines[i + 1:end]
                if re.fullmatch(r"[|>][1-9+-]{0,2}(?:\s+#.*)?", first):
                    value = dedent("\n".join(rest))
                    if first.startswith(">"):
                        value = re.sub(r"(?<=\S)\n(?=\S)", " ", value)
                else:
                    value = " ".join(l.strip() for l in [first, *rest] if l.strip())
                    if value.startswith('"') and value.endswith('"'):
                        try:
                            value = json.loads(value)
                        except ValueError:
                            value = value[1:-1]
                    elif value.startswith("'") and value.endswith("'"):
                        value = value[1:-1].replace("''", "'")
                    elif value.startswith("#") or value in ("null", "~"):
                        value = ""
                if value.strip():
                    return [_rec(prefix, "", "global", "skill", name, value, path, i + 1, end)]
                break
    while start < len(lines) and (not lines[start].strip() or lines[start].lstrip().startswith("#")):
        start += 1
    end = start
    while end < len(lines) and lines[end].strip() and not lines[end].lstrip().startswith("#"):
        end += 1
    value = "\n".join(lines[start:end])
    return [_rec(prefix, "", "global", "skill", name, value, path, min(start + 1, len(lines)), end)]


def _harness_skill(path, v):
    lines = read_lines(path)
    if lines is None:
        return []
    prefix = "global:skill:" + os.path.basename(os.path.dirname(path))
    return (skill_summary(path, lines)
            + must_rules(path, "global", prefix + ":must", v, lines=lines)
            + markdown_sections(path, "global", "knowledge", prefix, skip_must=True, v=v, lines=lines))


def harness_shared_files(home, research_domain=None, v=JA):
    """[(path, reader)] for the shared harness files: always-on rules and their origins, the research rules, skills
    (SKILL.md and the other Markdown files of each skill) and knowledge (files and the rows of each category's INDEX.md)."""
    dom = "domain:%s" % (research_domain if research_domain is not None else v.research_domain)
    out = [(os.path.join(home, "AGENTS.md"), lambda p: markdown_sections(p, "global", "rule", "global:rules")),
           (os.path.join(home, "RESEARCH.md"), lambda p: markdown_sections(p, dom, "rule", dom + ":rules", skip_must=True, v=v)
            + must_rules(p, dom, dom + ":must", v)),
           (os.path.join(home, "ORIGINS.md"), origins)]
    skills = os.path.join(home, "skills")
    out.extend((path, lambda p: _harness_skill(p, v)) for path in harness_skill_paths(home))
    walked = set()
    for dirpath, dirs, names in os.walk(skills, followlinks=True):   # a skill is often a link into its own repository
        if os.path.realpath(dirpath) in walked:                     # a link back to a directory already read
            dirs[:] = []
            continue
        walked.add(os.path.realpath(dirpath))
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (dirpath == skills and d == "synced"))
        for n in sorted(names):
            f = os.path.join(dirpath, n)
            if n.endswith(".md") and not (n == "SKILL.md" and os.path.dirname(dirpath) == skills):
                rel = os.path.relpath(f, skills)[:-3].replace(os.sep, "/")
                out.append((f, lambda p, r=rel: markdown_sections(p, "global", "knowledge", "global:skill:%s" % r, lead=True)))
    kdir = os.path.join(home, "knowledge")
    out.append((os.path.join(kdir, "INDEX.md"), lambda p: markdown_sections(p, "global", "knowledge", "global:knowledge:INDEX")))
    for kn in sorted(glob.glob(os.path.join(kdir, "*", "*.md"))):
        rel = os.path.relpath(kn, kdir)[:-3].replace(os.sep, "/")
        if rel.endswith("/INDEX"):
            out.append((kn, lambda p, c=rel[:-6]: knowledge_index(p, c, v)))
        else:
            out.append((kn, lambda p, r=rel: markdown_sections(p, "global", "knowledge", "global:knowledge:%s" % r)))
    return out


def shelf_files(root, v=JA):
    """[(path, reader, tag)] for a shelf: one record per paper, and the sections of the INDEX.md files above them.
    ``tag`` changes when the paper's catalog row does, so a cached record is read again."""
    papers, catalog = shelf_papers(root, v), os.path.isfile(os.path.join(root, "CATALOG.tsv"))
    ids = paper_ids(papers)
    out = [(p, lambda f, r=rel, w=row: paper(f, r, w, ids), h6(repr(sorted(row.items())) + ids[rel]))
           for p, rel, row in papers]
    out += [(p, lambda f, px=px: markdown_sections(f, "global", "shelf", px, lead=True), "")
            for p, px in shelf_indexes(root, papers if catalog else None)]
    if catalog:                                     # no records; its stat makes a change in it re-read the papers
        out.append((os.path.join(root, "CATALOG.tsv"), lambda f: [], ""))
    return out


def harness_shared(home, research_domain=None, v=JA):
    """All records of the shared harness files."""
    out = []
    for path, reader in harness_shared_files(home, research_domain, v):
        out += reader(path)
    return out
