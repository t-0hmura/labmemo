"""Several people on one set of records: who recorded a decision, whose decision stands, and where they disagree.

Who is writing comes from each person's own LABMEMO_USER or ``"user"`` in the configuration. Whose decision stands comes
from USERS.md beside DECISIONS.md, which everyone shares:

    # Users
    1. mori
    2. sato, ito
    3. kato

    ## Topics
    - Figures: kato

    Unrecorded: sato

A smaller number stands above a larger one; people on one line are equal. The owner of a topic (a heading of
DECISIONS.md) stands above everyone else on it. ``Unrecorded`` names the person the decisions without a recorder belong
to; without that line they belong to the first rank. The names are the writers' own statement: they keep the records
apart, and prove nothing about who typed.
"""

import os
import re

from .i18n import tx

NAME = r"[^\s()（）;；:：\[\]〔〕,、·「」\"“”]+"
FILE = "USERS.md"
COMMANDS = ("conflicts",)
SIMILAR_MIN = 0.3                     # shared words, weighted by rarity: 58 of 70 real pairs of a decision and its successor reach it
_RANK = re.compile(r"^\s*(\d+)[.)]\s+(.+?)\s*$")
_TOPIC = re.compile(r"^\s*[-*]\s+(.+?)\s*[:：]\s*(%s(?:\s*[,、]\s*%s)*)\s*$" % (NAME, NAME))
_UNRECORDED = re.compile(r"^\s*(?:Unrecorded|記録なし)\s*[:：]\s*(%s)\s*$" % NAME, re.I)


class UsersError(ValueError):
    """No usable name for the writer, or a USERS.md that does not say who stands where."""


def current(m):
    """The name of the person whose session this is, or ""."""
    name = os.environ.get("LABMEMO_USER") or m.config.get("user") or ""
    if name and not (isinstance(name, str) and re.fullmatch(NAME, name)):
        raise UsersError(tx("the user name must be one word without brackets, commas or colons: %s") % name)
    return name


class Users:
    def __init__(self, path, text):
        self.path, self.ranks, self.topics, self.unrecorded = path, {}, {}, ""
        for n, line in enumerate(text.splitlines(), 1):
            rank, topic, none = _RANK.match(line), _TOPIC.match(line), _UNRECORDED.match(line)
            if rank:
                for name in re.split(r"\s*[,、]\s*", rank[2]):
                    if not re.fullmatch(NAME, name) or name in self.ranks:
                        raise UsersError(tx("%s:%d: not a list of users, each named once") % (path, n))
                    self.ranks[name] = int(rank[1])
            elif none:
                self.unrecorded = none[1]
            elif topic:
                self.topics[topic[1]] = set(re.split(r"\s*[,、]\s*", topic[2]))
            elif line.strip() and not line.lstrip().startswith(("#", "<!--")):
                raise UsersError(tx("%s:%d: cannot read this line") % (path, n))
        named = set().union(*self.topics.values(), {self.unrecorded} - {""})
        if not self.ranks or named - set(self.ranks):
            raise UsersError(tx("%s: give every user a rank (missing: %s)")
                             % (path, ", ".join(sorted(named - set(self.ranks))) or tx("all")))

    def rank(self, name, topic):
        """0 for the owner of the topic, else the person's number; a person USERS.md does not list stands last."""
        if name in self.topics.get(topic, ()):
            return 0
        return self.ranks.get(name, max(self.ranks.values()) + 1)

    def owner_rank(self, owner, topic):
        owner = owner or self.unrecorded
        return self.rank(owner, topic) if owner else min(self.ranks.values())

    def may_change(self, me, owner, topic):
        """Whether ``me`` may replace, correct, retract or settle a decision ``owner`` recorded under ``topic``."""
        return me == (owner or self.unrecorded) or self.rank(me, topic) <= self.owner_rank(owner, topic)


def load(records):
    """The Users of a records directory, or None without a USERS.md."""
    path = os.path.join(records, FILE)
    try:
        with open(path, encoding="utf-8") as f:
            return Users(path, f.read())
    except FileNotFoundError:
        return None


def writer(m, records):
    """(the writer's name, Users or None). Where USERS.md exists, a writer it does not list is refused."""
    me, users = current(m), load(records)
    if users and me not in users.ranks:
        raise UsersError(tx("%s lists no user \"%s\": set LABMEMO_USER or \"user\" in the configuration to a listed name")
                         % (users.path, me))
    return me, users


def owner(text, v):
    from .premises import Marks
    return Marks(text, v).detail("user")


def waiting(m, project):
    """How many open objections the current user may settle, read from DECISIONS.md alone (for the hooks)."""
    from .premises import Marks
    from .writer import DLINE
    v, me = m.words, current(m)
    if not me:
        return 0
    if not m.projects:
        m._load_hidden()
        m.projects = m._projects()
    records = m.projects[project]["records"]
    people, topic, n = load(records), "", 0
    try:
        with open(os.path.join(records, "DECISIONS.md"), encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return 0
    for line in text.splitlines():
        if line.startswith("## "):
            topic = line[3:].strip()
        if DLINE.match(line) and ("challenged " in line or "異議 " in line):
            marks = Marks(line, v, line=True)
            by = marks.detail("user")
            if marks.open() and (people.may_change(me, by, topic) if people else me == by):
                n += 1
    return n


# --- the report ----------------------------------------------------------------------------------------

def conflicts(m, project):
    """{"project", "user", "yours": [...], "others": [...], "similar": [...], "premises": [...]} of one project.

    yours/others: the open challenges the current user may settle, and the rest. similar: active decisions of two people
    on one subject where neither names the other; shared words find them, so each is a question, not a verdict.
    premises: decisions that rest on another person's decision that changed."""
    from . import premises, refs
    v, p = m.words, m.resolve(project)
    records = m.projects[p]["records"]
    me, users = current(m), load(records)
    active, changes = refs.active_decisions(m, p), premises.Changes(m)
    who = {r["id"]: owner(r["text"], v) or (users.unrecorded if users else "") for r in active}
    out = {"project": p, "user": me, "yours": [], "others": [], "similar": [], "premises": []}

    def row(r):
        text = premises.strip(r["text"], v)
        return {"id": r["id"], "user": who[r["id"]], "date": r["date"], "text": text.split(" · " + v.quote_open)[0][:160],
                "source": "%s:%d" % (r["source"]["path"], r["source"]["line"])}
    for r in active:
        challenge = premises.Marks(r["text"], v).open()
        if challenge:
            mine = bool(me) and (users.may_change(me, who[r["id"]], r["title"]) if users else me == who[r["id"]])
            out["yours" if mine else "others"].append(dict(row(r), challenge=challenge))
        for rid in premises.named(r["text"], p, v):
            change = changes.get(rid)
            if change:
                old = m.records.get(rid)
                by = owner(old["text"], v) if old else ""
                if by != who[r["id"]]:
                    out["premises"].append(dict(row(r), changed=premises.note(v, rid, change, p), changed_user=by))
    if len({x for x in who.values() if x}) > 1:
        out["similar"] = _similar(m, active, who, row)
    return out


def _similar(m, active, who, row):
    from .nightly import _content, _Overlap
    v = m.words
    active = sorted((r for r in active if who[r["id"]]), key=lambda r: int(r["id"].rsplit("D", 1)[1]))
    index, pairs = _Overlap(_content(r, v) for r in active), []
    for i, a in enumerate(active):
        for score, j, _ in index.matches(i, SIMILAR_MIN):
            b = active[j]
            if who[a["id"]] != who[b["id"]] and not re.search(r"%s(?!\d)" % a["id"].rsplit(":", 1)[1], b["text"]):
                pairs.append((score, a, b))                 # the later decision does not name the earlier one
    pairs.sort(key=lambda x: -x[0])
    return [{"score": round(s, 2), "older": row(a), "newer": row(b)} for s, a, b in pairs]


def lines(res, limit=10):
    """The report as text."""
    def one(d):
        return "%s [%s] %s · %s  %s" % (d["id"], d["user"] or tx("not recorded"), d["date"], d["text"], d["source"])
    out = []
    for key, head in (("yours", tx("Objections waiting for your decision")), ("others", tx("Objections waiting for someone else")),
                      ("premises", tx("Decisions that rest on another person's decision that changed")),
                      ("similar", tx("Decisions of two people on one subject: check whether they agree"))):
        if not res[key]:
            continue
        out.append("%s: %d" % (head, len(res[key])))
        for d in res[key][:limit]:
            if key == "similar":
                out += ["- " + one(d["older"]), "  " + one(d["newer"])]
            else:
                out += ["- " + one(d), "  " + (d.get("challenge") or d["changed"])]
        if len(res[key]) > limit:
            out.append(tx("- %d more: --limit 0 lists them all") % (len(res[key]) - limit))
    return out or [tx("No disagreement found in %s") % res["project"]]


def register(sub):
    s = sub.add_parser("conflicts", help=tx("objections and decisions of several people that may disagree"))
    s.add_argument("project")
    s.add_argument("--limit", type=int, default=10, help=tx("rows of each kind (0: all)"))
    s.add_argument("--json", action="store_true")


def run(m, a):
    import json
    import sys
    try:
        m.refresh()
        res = conflicts(m, a.project)
    except Exception as e:                                  # unknown project, unusable name or USERS.md
        print(tx("labmemo: %s") % e, file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else "\n".join(lines(res, a.limit or 10 ** 9)))
    return 0
