"""Which active decisions stand on a decision that was replaced, corrected or retracted.

A decision line can name the decisions it rests on in a mark at the end of its text ("(rests on D12, atlas:D3)" /
「（前提：D12、atlas:D3）」). When one of them changes, the decision is shown as one to check. Nothing is retracted by
itself: a decision often still holds after its premise changed. A decision that only cites another by number, without
the mark, is listed when the cited one changes, because older records have no marks.
"""

import datetime
import os
import re
from functools import lru_cache

from . import refs, sources
from .users import NAME
from .words import EN, JA

ID = r"(?:[^\s:：、,()（）]+:)?D\d+"
SHOWN = 10                    # dependents printed after a write; `labmemo dependents` prints them all
RECENT_DAYS = 7               # nightly lists the decisions citing one changed in the last days (agent's choice)


def wording(v):
    """The wording of the details and challenge marks: that of the language, whatever "words" says, so that what is
    written can be read back."""
    return JA if v.language == "ja" else EN


class Marks:
    """A decision's text in its parts. The marks stand between the decision and the user's words, in this order:
    details "(recorded by: …; evidence: …; reopen when: …)", premises "(rests on …)", then each challenge "[challenged DATE:
    reason]", with " -> kept DATE: words" in it once the user decided. A name may follow either DATE. The user's words are never read or changed."""

    def __init__(self, text, v, line=False):
        self.v, text = v, text or ""
        m = line and sources.D_LINE.match(text)             # a whole line: "D<n> DATE · " is no part of the decision
        self.head, text = (text[:m.start(3)], text[m.start(3):]) if m else ("", text)
        self.later = []
        if sources.decision_by(text, v) == "agent":
            at = [len(text[:text.rfind("·")].rstrip(" "))]
        else:                                               # the first quotation; a written decision holds none itself
            at = [m.start() for m in _quotation(v.quote_open).finditer(text)]
            self.later = [text[:k] for k in at[1:]]
        self.base, self.tail = (text[:at[0]], text[at[0]:]) if at else (text, "")
        self._parse()

    def _parse(self):
        v = self.v
        self.details, self.premises, self.challenges = "", "", []
        found = True
        while found:
            found = False
            for kind, pattern in _patterns(v.premise_mark):
                m = pattern.search(self.base)
                if not m or (kind != "challenge" and getattr(self, kind)):
                    continue
                self.base, found = self.base[:m.start()], True
                if kind == "challenge":
                    self.challenges.insert(0, m[0])
                else:
                    setattr(self, kind, m[0])

    def text(self):
        return self.head + self.base + self.details + self.premises + "".join(self.challenges) + self.tail

    def written(self):
        """text(), or None when it would not be read back as these parts."""
        new = Marks(self.text(), self.v, line=bool(self.head))
        same = all(getattr(new, k).strip() == getattr(self, k).strip() for k in ("head", "base", "details", "premises", "tail"))
        return self.text() if same and [x.strip() for x in new.challenges] == [x.strip() for x in self.challenges] else None

    def unclear(self, only_open=False):
        """Whether premises or a challenge (``only_open``: an open one) stand before a later quotation: the decision or
        the words in a mark hold a quotation, or the user's words look like a mark."""
        for text in self.later:
            m = Marks.__new__(Marks)
            m.v, m.head, m.later, m.base, m.tail = self.v, "", [], text, ""
            m._parse()
            if m.open() or not only_open and (m.premises or m.challenges):
                return True
        return False

    def detail(self, name):
        """The value of "user", "evidence" or "reopen" ("" when the line has none)."""
        labels = {getattr(w, "detail_" + name) for w in (EN, JA)}
        for part in re.split(r"\s*[;；]\s*", self.details.strip()[1:-1]):
            label, _, value = re.sub("：", ": ", part, count=1).partition(": ")
            if label.strip() in labels:
                return value.strip()
        return ""

    def open(self):
        """"DATE: reason" ("DATE name: reason") of the challenge the user has not decided yet, or ""."""
        for c in reversed(self.challenges):
            m = CHALLENGE.search(c)
            if m and not m["kept"]:
                return "%s: %s" % (m["date"] + (m["user"] or ""), m["reason"].strip())
        return ""


DATE_ = r"\d{4}-\d{2}-\d{2}"
CHALLENGE = re.compile(r"[〔\[](?:異議|challenged) (?P<date>%s)(?P<user> %s)?[:：]\s*(?P<reason>[^〔〕\[\]]*?)"
                       r"(?:\s*(?:→|->)\s*(?P<kept>(?:維持|kept) %s(?: %s)?[:：][^〔〕\[\]]*))?[〕\]]$" % (DATE_, NAME, DATE_, NAME))


@lru_cache(maxsize=8)
def _quotation(quote_open):
    """The start of the user's words: the separator and an opening quotation mark, the configured or a usual one."""
    return re.compile(" · (?:%s)" % "|".join(re.escape(x) for x in sorted({quote_open, EN.quote_open, JA.quote_open, "“"})))


@lru_cache(maxsize=8)
def _patterns(form):
    labels = "|".join(re.escape(getattr(w, "detail_" + n)) for w in (EN, JA) for n in ("user", "evidence", "reopen"))
    premise = "|".join(re.escape(f.strip()).replace("%s", "(" + ID + r"(?:\s*[、,・]\s*" + ID + r")*)")
                       for f in sorted({form, EN.premise_mark, JA.premise_mark}))
    return (("challenge", re.compile(r"\s*" + CHALLENGE.pattern)), ("premises", re.compile(r"\s*(?:" + premise + r")$")),
            ("details", re.compile(r"\s*(?:\((?:%s): [^()（）]*\)|（(?:%s)：[^()（）]*）)$" % (labels, labels))))


def named(text, project, v):
    """The ids a decision's premise mark names, with their project."""
    mark_ = Marks(text, v).premises
    ids = re.findall(ID, re.sub(r"^\s*[(（](?:rests on |前提：)?", "", mark_)) if mark_ else []
    return list(dict.fromkeys(x if ":" in x else "%s:%s" % (project, x) for x in ids))


def strip(text, v):
    """The text without its marks."""
    m = Marks(text, v)
    return m.head + m.base + m.tail


def mark(ids, project, v):
    own = project + ":"
    return v.premise_mark % v.list_separator.join(x[len(own):] if x.startswith(own) else x for x in ids)


def remark(line, ids, project, v):
    """The decision line with its premise mark replaced (no mark when ids is empty)."""
    m = Marks(line, v, line=True)
    if m.unclear():
        return None
    m.premises = mark(ids, project, v) if ids else ""
    return m.written()


def details(v, evidence="", reopen="", user=""):
    """The details mark, or "" without any."""
    v = wording(v)
    parts = [v.detail_form % (getattr(v, "detail_" + n), x) for n, x in (("user", user), ("evidence", evidence), ("reopen", reopen)) if x]
    return v.details_mark % v.detail_separator.join(parts) if parts else ""


class Changes:
    """The changed decisions of the projects, read once: id -> (state, [successors], date of the change)."""

    def __init__(self, m):
        self.m, self._by = m, {}

    def of(self, project):
        if project not in self._by:
            m = self.m
            if project not in m.projects:
                self._by[project] = ({}, set())
                return self._by[project]
            if m._only_projects is not None and project not in m._only_projects:
                m._only_projects.add(project)                      # light(project=...) has not read this one's files
                m.refresh()
            recs, state, succ = refs._states(m, project)
            dates = {r["id"]: r["date"] for r in recs}
            out = {}
            for r in recs:
                if r["id"] in state:
                    new = [x.split(" ", 1)[1] for x in succ.get(r["id"], []) if not x.startswith("retracts ")]
                    date = refs._changed(r) if r["status"] != "active" else max((dates.get(x, "") for x in new), default="")
                    out[r["id"]] = (state[r["id"]], new, date)
            self._by[project] = (out, set(dates))
        return self._by[project]

    def get(self, rid):
        return self.of(rid.split(":", 1)[0])[0].get(rid)

    def known(self, rid):
        return rid in self.of(rid.split(":", 1)[0])[1]


def note(v, rid, change, project):
    """"D12 replaced -> D20" for one changed premise."""
    own = project + ":"

    def short(x):
        return x[len(own):] if x.startswith(own) else x
    return "%s %s%s" % (short(rid), change[0], " -> " + ", ".join(map(short, change[1])) if change[1] else "")


def to_check(changes, r, v):
    """[note] for the changed premises a decision record names."""
    if r["kind"] != "decision" or r["status"] != "active":
        return []
    out = []
    for rid in named(r["text"], r["project"], v):
        change = changes.get(rid)
        if change:
            out.append(note(v, rid, change, r["project"]))
    return out


def tag(v, notes, challenge=""):
    return ((" " + v.challenge_tag % challenge if challenge else "") +
            (" " + v.premise_check % v.list_separator.join(notes) if notes else ""))


def _cited(r, names, known, scopes, v):
    """The ids the decision's own text cites, without what it says it replaces and without the user's words."""
    text = re.sub(v.change_reference_pattern, "", Marks(r["text"], v).base)
    return set(refs.decision_refs(text, names, r["project"], known, scopes))


def dependents(m, changed, partners=None, skip=()):
    """[(record, id, "rests on" or "cites")] of the active decisions on the ids ``changed`` ({id: date of the change, or
    "" for any date}), the marked ones first. A decision made after the change cites it as history and is left out.
    ``partners`` maps a project to those whose decision numbers it shares."""
    v, names = m.words, {}
    for n, p in m.projects.items():
        for x in [n, *p["aliases"]]:
            names.setdefault(x.lower(), n)
    known = {r["id"] for r in m.records.values() if r["kind"] == "decision"}
    digits = {x.rsplit("D", 1)[1] for x in changed}
    quick = re.compile(r"D(?:%s)(?!\d)" % "|".join(sorted(digits))) if digits else None
    out = []
    for r in m.records.values():
        if not quick or r["kind"] != "decision" or r["status"] != "active" or r["id"] in skip or not quick.search(r["text"]):
            continue
        rests = set(named(r["text"], r["project"], v)) & changed.keys()
        cites = _cited(r, names, known, (partners or {}).get(r["project"], ()), v) & changed.keys() - rests - {r["id"]}
        out += [(r, x, "rests") for x in sorted(rests)]
        out += [(r, x, "cites") for x in sorted(cites) if not changed[x] or (r["date"] or "") <= changed[x]]
    current = {}
    for r, _, _ in out:                                    # not a line a later one already replaces in its text
        p = r["project"]
        if p not in current:
            current[p] = {x["id"] for x in refs.active_decisions(m, p)}
    out = [x for x in out if x[0]["id"] in current[x[0]["project"]]]
    return sorted(out, key=lambda x: (x[2] != "rests", x[0]["project"], int(re.sub(r"\D", "", x[0]["id"].rsplit(":", 1)[-1]) or 0), x[1]))


def rows(m, found, limit=None):
    """The printed lines of dependents(). A hidden project's decision gives only its id and place."""
    from .selector import decision_title
    v, out = m.words, []
    for r, rid, how in found[:limit]:
        path = os.path.realpath(r["source"]["path"])
        hidden = any(path.startswith(z + "/") for z in m.hidden_roots)
        title = "" if hidden else tag(v, [], Marks(r["text"], v).open()) + " " + decision_title(v, r["text"])
        out.append("%s\t%s\t%s%s\t%s:%d" % (r["id"], (v.premise_rests if how == "rests" else v.premise_cites) % rid,
                                              r["date"], title, r["source"]["path"], r["source"]["line"]))
    return out


def challenged(m):
    """The active decisions with an open challenge, one line each."""
    v = m.words
    return ["%s\t%s\t%s:%d" % (r["id"], r["date"] if refs._hidden(m, r["source"]["path"]) else c, r["source"]["path"], r["source"]["line"])
            for p in sorted(m.projects) for r in refs.active_decisions(m, p) for c in [Marks(r["text"], v).open()] if c]


def nightly(m, today):
    """Every decision whose marked premise changed, then those citing one changed in the last RECENT_DAYS days, and the
    number that cite one changed earlier."""
    from .writer import Writer
    changes = Changes(m)
    changed = {rid: c[2] or "9999" for p in m.projects for rid, c in changes.of(p)[0].items()}
    w, by_dir = Writer(m, related=False), {}
    for n, p in m.projects.items():
        by_dir.setdefault(os.path.realpath(p["root"]), n)
    partners = {}
    for n, p in m.projects.items():                         # two projects that share their decision numbers
        other = by_dir.get(os.path.realpath(w._shared_partner(p["root"]) or ""))
        if other and other != n:
            partners.setdefault(n, []).append(other)
            partners.setdefault(other, []).append(n)
    found = dependents(m, changed, partners)
    low = (datetime.date.fromisoformat(str(today)[:10]) - datetime.timedelta(days=RECENT_DAYS - 1)).isoformat()
    new = [x for x in found if x[2] == "rests" or low <= changed[x[1]] < "9999"]
    old = len({x[0]["id"] for x in found} - {x[0]["id"] for x in new})
    return rows(m, new) + ([m.words.premise_older % old] if old else [])
