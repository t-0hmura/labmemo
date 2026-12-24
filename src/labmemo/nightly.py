"""`labmemo nightly`: the upkeep checks to run once a day (for example from cron), in one command.

It reports, and changes no record. With `--apply` it also moves earlier months of each project's LOG.md to
log/YYYY-MM.md (as `labmemo rotate`), moves the oldest state lines of each track over 8 KB to its LOG.md, and rewrites each shelf's CATALOG.tsv (as `labmemo shelf catalog`);
either of those two can be turned off. The report goes to stdout and to <state_dir>/nightly.txt.

  log months       earlier months moved out of each LOG.md
  track state      the oldest state lines of each track over 8 KB moved to its LOG.md (with --apply)
  obsolete         lines of tracks, skills and rules that cite a replaced, corrected or retracted decision
  changed premises active decisions that rest on a replaced, corrected or retracted one, or cite one changed this week
  replaced lines   decision lines that a later line replaces in its text but that are still in DECISIONS.md
  references       broken links, misplaced files, unreadable or malformed record lines
  record form      LOG line references, incidents without the line on what else they affect, file sizes
  incident review  whether the periodic review of incidents is due
  challenged decisions    decisions with an objection the user has not decided
  disagreements           projects where decisions of two people may disagree
  similar incidents      groups of incident titles and causes to review
  shared across projects  current decisions and constraints that could become a shared rule
  search misses    searches of the last 30 days that matched no record and still match none
  reconcile        number of records in the default reconciliation worklist
  shelf catalog    each shelf's CATALOG.tsv written again
  approved cases   approved incident rules that no longer reach their targets (judge.py)
  stale records    decisions and incident rules on files gone or changed by 3 or more commits since (judge.py)
  rule drafts, incident groups  the lightweight model's proposals, when the config sets "judge"
"""

import datetime
import heapq
import itertools
import os
import re
import shlex
import sys
import tempfile
from bisect import bisect_right
from collections import defaultdict

from .i18n import tx
from . import misses, premises, refs
from .index import CHANGE
from .text import units

COMMANDS = ("nightly",)

# Provisional thresholds and output cap for the nightly candidate lists.
INCIDENT_MIN = 0.55
SHARED_MIN = 0.72
RULE_COVERAGE_MIN = 0.65
MIN_MATCHED_WORDS = 2
COMMON_WORD_SHARE = 0.05
COMMON_WORD_MIN_DOCS = 20
CANDIDATE_LIMIT = 10


def nightly(m, rotate=True, catalog=True, today=None, apply=False):
    """[(section, [lines], error or "")] in the order of the module's docstring.

    Without ``apply`` nothing is written: the two steps that change files report what they would do."""
    from . import checks, fulltext, writer
    m.refresh()
    today = today or checks.local_today(m)
    out = []
    if not apply:
        out.append(("read only", [m.words.nightly_read_only], ""))

    def step(name, fn):
        try:
            out.append((name, list(fn() or []), ""))
        except Exception as e:                      # one failing step does not stop the others
            out.append((name, [], "%s: %s" % (type(e).__name__, e)))

    roots = sorted({os.path.realpath(p["records"]) for p in m.projects.values() if os.path.isdir(p["records"])})
    if rotate:
        logs = [os.path.join(r, "LOG.md") for r in roots]
        if apply:
            step("log months", lambda: writer.Writer(m, related=False).rotate(logs)["messages"])
        else:
            month = ("%s" % (today or checks.local_today(m)))[:7]
            step("log months", lambda: [l for p in logs for l in writer.rotate_pending(p, month, m.words)])
    step("track state", lambda: writer.Writer(m, related=False).prune_tracks(dry=not apply)["messages"])
    step("obsolete", lambda: refs.obsolete(m))
    step("changed premises", lambda: premises.nightly(m, today))
    step("replaced lines", lambda: ["%s:%d\t%s -> D%s\tlabmemo record index %s --move-replaced" % x for x in replaced(m)])
    step("references", lambda: refs.check(m))
    memo = []

    def due():                                      # computed once, inside whichever step needs it first
        if not memo:
            memo.append([x for x in [checks.sweep_due(roots, today, hidden=m._excluded, v=m.words)] if x])
        return memo[0]
    step("record form", lambda: [x for x in checks.records(m, today) if x not in due()])  # the review is the next step's
    step("incident review", due)
    step("challenged decisions", lambda: premises.challenged(m))
    step("disagreements", lambda: disagreements(m))
    step("similar incidents", lambda: similar_incidents(m))
    step("shared across projects", lambda: shared_across_projects(m))
    step("search misses", lambda: misses.nightly(m, today, apply))
    step("reconcile", lambda: [m.words.reconcile_nightly % len(checks.reconcile(m, today=today))])
    if catalog:
        if apply:
            step("shelf catalog", lambda: [fulltext.catalog(m, s["root"]) for s in fulltext.shelves(m, writable_only=True)
                                           if os.path.isdir(s["root"])])
        else:
            step("shelf catalog", lambda: [m.words.catalog_pending.format(root=s["root"])
                                           for s in fulltext.shelves(m, writable_only=True)
                                           if os.path.isdir(s["root"]) and fulltext.catalog_differs(m, s["root"])])
    if apply:                                       # the statements of past sessions, by ledger.keep_days
        from . import index as ref_index, ledger
        ref_index.prune_old_indexes(m)
        step("statements", lambda: [m.words.statements_archived % n for n in [ledger.archive_expired(m)] if n])
    from . import judge
    step("approved cases", lambda: judge.approved_cases(m))
    step("stale records", lambda: judge.stale_records(m))
    if judge.configured(m):                         # the model's proposals: numbered for `labmemo judge approve`
        step("rule drafts", lambda: judge.draft_rules(m))
        step("incident groups", lambda: judge.incident_groups(m))
    return out


def _words(text):
    return frozenset(u for u in units(text) if len(u) > 1)


class _Overlap:
    """Find pairs through postings for uncommon words, then score their full overlap."""

    def __init__(self, texts):
        self.words = [_words(text) for text in texts]
        identical = defaultdict(list)
        postings = defaultdict(list)
        for i, words in enumerate(self.words):
            if len(words) >= MIN_MATCHED_WORDS:
                identical[words].append(i)
            for u in words:
                postings[u].append(i)
        size = len(self.words)
        cutoff = max(COMMON_WORD_MIN_DOCS, COMMON_WORD_SHARE * size)
        self.weights = refs.overlap_weights(size, {u: len(rows) for u, rows in postings.items()})
        self.totals = [sum(self.weights[u] for u in words) for words in self.words]
        self.postings = {u: rows for u, rows in postings.items() if 1 < len(rows) <= cutoff}
        self.identical = {words: rows for words, rows in identical.items() if len(rows) > 1}

    def score(self, shared, i, j):
        if len(shared) < MIN_MATCHED_WORDS:
            return 0.0
        return refs.overlap_score(shared, self.weights, self.totals[i], self.totals[j])

    def matches(self, i, floor, identical_limit=None):
        words = self.words[i]
        identical = self.identical.get(words, ())
        start = bisect_right(identical, i)
        end = None if identical_limit is None else start + identical_limit
        # Exact matches survive the common-word cutoff. For pairs, later exact matches cannot outrank these.
        for j in identical[start:end]:
            yield 1.0, j, words
        others = {j for u in words for j in self.postings.get(u, ()) if j > i and self.words[j] != words}
        for j in others:
            shared = words & self.words[j]
            score = self.score(shared, i, j)
            if score >= floor:
                yield score, j, shared

    def covers(self, i, rule_words):
        shared = self.words[i] & rule_words
        return (len(shared) >= MIN_MATCHED_WORDS and
                sum(self.weights[u] for u in shared) >= RULE_COVERAGE_MIN * self.totals[i])


def _active_decisions(m):
    by_project = defaultdict(list)
    for r in m.records.values():
        if r["kind"] in ("decision", "rejection"):
            by_project[r["project"]].append(r)
    return [r for p in sorted(m.projects) for r in refs.active_decisions(m, p, by_project[p])]


def _content(record, v):
    text = record["text"]
    if record["kind"] == "decision":
        text = premises.strip(text, v)
        if record.get("by") == "agent":
            text = text.rsplit("·", 1)[0]
        else:
            text = re.sub(r"\s+·\s+" + re.escape(v.quote_open) + r".*" + re.escape(v.quote_close) + r"$", "", text)
        text = CHANGE.sub("", text)
    return text


def _location(r):
    return "%s:%d" % (r["source"]["path"], r["source"]["line"])


def _decision_label(r, v):
    return "%s%s (%s)" % (r["id"], v.choice_tag(r.get("by")), _location(r))


def _readable_shared(shared, texts, weights):
    """Merge overlapping CJK 2-grams into the full shared words that appear across all ``texts`` so human reports
    show ``ファイル`` or ``トークン`` instead of ``ァイ、イル、ファ``."""
    ordered = sorted(shared, key=lambda u: (-weights[u], u))
    if not texts:
        return ordered
    normed = [t.lower() for t in texts]
    cjk_grams = {u for u in shared if not u.isascii() and len(u) == 2}
    if len(cjk_grams) < 2:
        return ordered
    merged, covered = {}, set()
    first = normed[0]
    for i in range(len(first) - 1):
        if first[i:i + 2] not in cjk_grams:
            continue
        j = i + 2
        while j < len(first) and first[j - 1:j + 1] in cjk_grams:
            j += 1
        span = first[i:j]
        if len(span) > 2 and all(span in t for t in normed[1:]):
            grams_in = {span[k:k + 2] for k in range(len(span) - 1)}
            w = max(weights.get(g, 0.0) for g in grams_in)
            if span not in merged or w > merged[span]:
                merged[span] = w
            covered |= grams_in
    # Keep only maximal merged spans (drop a substring of another merged span)
    maximal = {s: w for s, w in merged.items() if not any(s != other and s in other for other in merged)}
    kept = [(u, weights[u]) for u in shared if u not in covered] + list(maximal.items())
    return [u for u, _ in sorted(kept, key=lambda uw: (-uw[1], uw[0]))]


def _candidate_row(v, labels, shared, index, action, texts=None):
    words = _readable_shared(shared, texts, index.weights)
    return v.nightly_candidate % (v.list_separator.join(labels), v.list_separator.join(words), action)


def _groups(index, floor, projects=None):
    """Build groups that share words and meet the floor between every pair of members."""
    used = set()
    for i, words in enumerate(index.words):
        if i in used:
            continue
        group, shared = [i], words
        matches = [(score, j, hits) for score, j, hits in index.matches(i, floor) if j not in used]
        if projects is not None:
            if not any(projects[i] != projects[j] for _, j, _ in matches):
                continue
            matches.sort(key=lambda row: (projects[i] == projects[row[1]], -round(row[0], 6), row[1]))
        else:
            matches.sort(key=lambda row: (-round(row[0], 6), row[1]))
        for _, j, hits in matches:
            common = shared & hits
            if len(common) >= MIN_MATCHED_WORDS and (index.words[j] == words or all(
                    index.score(index.words[k] & index.words[j], k, j) >= floor for k in group[1:])):
                group.append(j)
                shared = common
        if len(group) > 1:
            used.update(group)
            yield sorted(group), shared


def _incident_groups(m):
    m.refresh()  # Rotation may have moved incidents to a monthly log and changed source lines.
    v = m.words
    prefix = re.compile(r"^(?:" + v.incident_name_pattern + r")(?:\s*\([^)]*\)|（[^）]*）)?\s*[:：]?\s*", re.I)
    cause = re.compile(r"^\s*(?:[-*] )?" + re.escape(v.incident_cause) + r"\s*[:：]\s*(.*)$", re.I | re.M)
    records, texts = [], []
    for r in sorted(m.records.values(), key=lambda r: r["id"]):
        if r["project"] not in m.projects or r["kind"] not in ("incident", "log"):
            continue
        if v.incident_minor_marker in r["title"]:
            continue  # minor slips fixed inside the session need no new shared rule proposal
        if prefix.match(r["title"]) and not r["title"].startswith(v.incident_review_heading):
            records.append(r)
            texts.append("\n".join([prefix.sub("", r["title"]), *cause.findall(r["text"])]))
    index = _Overlap(texts)
    for group, shared in itertools.islice(_groups(index, INCIDENT_MIN), CANDIDATE_LIMIT):
        yield [records[i] for i in group], shared, index, [texts[i] for i in group]


def incident_record_groups(m):
    """The groups of similar incidents (the candidates of similar_incidents), as lists of records."""
    return [group for group, _, _, _ in _incident_groups(m)]


def disagreements(m):
    """One line per project where decisions of two people may disagree (users.conflicts lists them)."""
    from . import users
    for p in sorted(m.projects):
        res = users.conflicts(m, p)
        if res["similar"] or res["premises"]:
            yield m.words.conflicts_nightly % (p, len(res["similar"]), len(res["premises"]), p)


def similar_incidents(m):
    v = m.words
    for group, shared, index, group_texts in _incident_groups(m):
        labels = ["%s %s (%s)" % (r["date"], r["title"], _location(r)) for r in group]
        yield _candidate_row(v, labels, shared, index, v.nightly_incident_action, group_texts)


def shared_across_projects(m):
    v = m.words
    constraints = [r for r in m.records.values() if r["kind"] == "constraint" and r["status"] == "active"
                   and r["project"] in m.projects]
    settled = [r for r in _active_decisions(m) if not premises.Marks(r["text"], v).open()]
    records = sorted(settled + constraints, key=lambda r: r["id"])
    raw_texts = [_content(r, v) for r in records]
    index = _Overlap(raw_texts)
    rules = [_words(r["title"] + "\n" + r["text"]) for r in m.records.values()
             if r["kind"] == "rule" and r["scope"] == "global" and r["status"] == "active"]
    groups = _groups(index, SHARED_MIN, [r["project"] for r in records])
    uncovered = ((group, shared) for group, shared in groups
                 if not any(all(index.covers(i, rule) for i in group) for rule in rules))
    for group, shared in itertools.islice(uncovered, CANDIDATE_LIMIT):
        yield _candidate_row(v, [_decision_label(records[i], v) for i in group], shared, index,
                             v.nightly_shared_action, [raw_texts[i] for i in group])


def replaced(m):
    """[(path, line, old id, new number, project)]: decision lines that a later line of the same DECISIONS.md replaces or
    corrects in its text, still in the file (`record index <project> --move-replaced` moves them)."""
    from . import sources, writer
    m.refresh()
    out, seen = [], set()
    for name, p in sorted(m.projects.items()):
        path = os.path.join(p["records"], "DECISIONS.md")
        if os.path.realpath(path) in seen or m._excluded(path):
            continue
        seen.add(os.path.realpath(path))
        lines = sources.read_lines(path) or []
        at = {"D%s" % writer.DLINE.match(l).group(2): i for i, l in enumerate(lines, 1) if writer.DLINE.match(l)}
        out += [(path, at[old], old, new, name) for old, new, _, _ in writer.replaced_in_place(lines, m.words)]
    return out


def report(sections, when):
    lines = ["labmemo nightly %s" % when]
    for name, rows, err in sections:
        if name != "reconcile" or err:
            lines.append(tx("## %s: %s") % (tx(name), tx("failed (%s)") % err if err else "%d" % len(rows)))
        lines += rows
    return lines


def _write(path, text):
    path = os.path.abspath(path)                         # --out report.txt: the working directory
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".nightly.", dir=os.path.dirname(path))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def register(sub):
    s = sub.add_parser("nightly", help=tx("the daily upkeep checks in one command (report in <state_dir>/nightly.txt)"))
    s.add_argument("--apply", action="store_true",
                   help=tx("move the earlier months out of LOG.md and write the shelves' CATALOG.tsv (without it, no record is changed)"))
    s.add_argument("--no-rotate", action="store_true", help=tx("do not move earlier months out of LOG.md"))
    s.add_argument("--no-catalog", action="store_true", help=tx("do not write the shelves' CATALOG.tsv"))
    s.add_argument("--out", help=tx("the report file (default <state_dir>/nightly.txt)"))


def run(m, a):
    sections = nightly(m, rotate=not a.no_rotate, catalog=not a.no_catalog, apply=a.apply)
    text = "\n".join(report(sections, datetime.datetime.now().astimezone().isoformat(timespec="seconds"))) + "\n"
    sys.stdout.write(text)
    _write(a.out or os.path.join(m.state_dir, "nightly.txt"), text)
    return 1 if any(err for _, _, err in sections) else 0
