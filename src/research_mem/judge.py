"""Judgments by a lightweight model at night and on request, never on a tool call, and the model-free checks that go
with them.

The model is any command that reads a prompt on stdin and writes an answer holding one JSON object on stdout, set in
the config as "judge": {"command": ["claude", "-p", "--model", "haiku"], "timeout": 120}. Without it the model steps
are skipped. A model's answer never changes a record by itself: drafts and groupings are proposals that a person
approves (`research-mem judge approve N`), and relations between records are listed for a person to check.

  rule drafts      a rule (instruction and targets) for incidents that name paths but have none
  relations        whether a pair of decisions on the same subject is the same, a replacement, a refinement, a
                   contradiction or unrelated
  incident groups  whether a group of similar incidents shares a cause, and one rule for them, as a diff of their
                   rule lines
  approved cases   approved rules that no longer reach their targets (a regression check, no model)
  stale records    decisions and incident rules on a file that is gone or that three or more commits have changed
                   since the record (no model)
"""

import datetime
import json
import os
import sys

from .i18n import tx
from . import sources

COMMANDS = ("judge",)

RULE_MAX = 120          # characters of a drafted rule
DRAFT_LIMIT = 20        # incidents drafted in one run
STALE_COMMITS = 3       # commits to a file after a record that make the record worth a check (PROJECTMEM)
STALE_LIMIT = 20        # lines of the stale-records list
RELATIONS = ("same", "supersedes", "refines", "contradicts", "unrelated")


def configured(m):
    return bool((m.config.get("judge") or {}).get("command"))


def first_json(text):
    """The first JSON object in a model's answer (None when there is none)."""
    dec, i = json.JSONDecoder(), (text or "").find("{")
    while i >= 0:
        try:
            obj, _ = dec.raw_decode(text, i)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        i = text.find("{", i + 1)
    return None


def ask(m, prompt):
    """The model's JSON answer to a prompt, or None (not configured, failed, timed out, no JSON)."""
    cfg = m.config.get("judge") or {}
    cmd = cfg.get("command")
    if not cmd:
        return None
    import shlex
    import subprocess

    cmd = shlex.split(cmd) if isinstance(cmd, str) else [str(x) for x in cmd]
    try:
        p = subprocess.run(cmd, input=prompt, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           universal_newlines=True, timeout=float(cfg.get("timeout", 120)))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return first_json(p.stdout) if p.returncode == 0 else None


def _flat(text):
    return " ".join(str(text or "").split())


def _language(m):
    return "Japanese" if m.config.get("language") == "ja" else "English"


def _state(m, name):
    d = os.path.join(m.state_dir, "judge")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return os.path.join(d, name)


def _read_jsonl(path):
    try:
        with open(path, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]
    except (OSError, ValueError):
        return []


def _write_jsonl(path, rows, mode="w"):
    with open(path, mode, encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _stop_dirs(m):
    from . import hook, selector
    return selector.shared_dirs(hook.Hook(m, "claude"))


def _incidents(m):
    return sorted((r for r in m.records.values() if r["kind"] == "incident" and r["project"] in m.projects),
                  key=lambda r: (r["date"], r["id"]), reverse=True)


def _abs_paths(m, r):
    """The absolute paths an incident's text names (relative ones against its project's root)."""
    root = m.projects[r["project"]]["root"]
    out = []
    for p in sources.paths_in(r["title"] + "\n" + r["text"]):
        p = os.path.expanduser(p)
        p = os.path.normpath(p if os.path.isabs(p) else os.path.join(root, p))
        if p not in out:
            out.append(p)
    return out


# --- rule drafts ------------------------------------------------------------------------------------------

RULE_PROMPT = """You draft the rule an AI agent must follow whenever it opens, edits or runs the file or directory of a past incident. The agent will see only the rule, not the incident.

Incident:
%s

Paths the incident names: %s

Answer with one JSON object and nothing else:
{"abstain": false, "rule": "...", "on": ["/abs/path", ...], "errors": ["..."], "evidence": "..."}
- rule: one sentence in %s, at most %d characters, naming the concrete step or check to take at that path. Base it only on what the incident says (its problem, cause and fix); no dates, history or apology.
- on: the files or dated work directories, among the paths above, where the agent would be about to repeat the failure. Not the log or decision files the incident is written in.
- errors: short excerpts (8 characters or more) of error output quoted in the incident, if any; otherwise [].
- evidence: the sentence of the incident, copied exactly, that the rule rests on.
- abstain: true when the incident gives nothing to do differently at a path; then the other fields may be empty."""


def check_draft(r, ans, stop):
    """(rule, on, errors, evidence) of a valid draft, or a short reason why it is not one."""
    if not isinstance(ans, dict):
        return "no answer"
    if ans.get("abstain"):
        return "abstained"
    rule = _flat(ans.get("rule"))
    if not rule or len(rule) > RULE_MAX:
        return "rule missing or too long"
    body = _flat(r["title"] + "\n" + r["text"])
    evidence = _flat(ans.get("evidence"))
    if not evidence or evidence not in body:
        return "evidence not in the incident"
    on = []
    for p in ans.get("on") or []:
        p = os.path.normpath(os.path.expanduser(str(p)))
        if os.path.isabs(p) and os.path.exists(p) and os.path.realpath(p) not in stop and p not in on:
            on.append(p)
    if not on:
        return "no existing target"
    errors = [_flat(e) for e in ans.get("errors") or [] if _flat(e)]
    errors = [e for e in errors if len(sources.signature(e)) >= sources.SIGNATURE_MIN and e in body]
    return rule, on, errors, evidence


def draft_rules(m, project=None, limit=DRAFT_LIMIT, out=None):
    """Draft rules for the newest incidents that name existing paths and have no rule; write them as proposals
    (numbered from 1, replacing the previous run's) and return report lines."""
    v = m.words
    stop = _stop_dirs(m)
    todo = [r for r in _incidents(m) if (project is None or r["project"] == project)
            and not sources.incident_rule(r["text"])[0] and any(os.path.exists(p) for p in _abs_paths(m, r))]
    rows, skipped = [], {}
    for r in todo[:limit]:
        paths = [p for p in _abs_paths(m, r) if os.path.exists(p)]
        prompt = RULE_PROMPT % ("%s\n%s" % (r["title"], r["text"]), ", ".join(paths), _language(m), RULE_MAX)
        got = check_draft(r, ask(m, prompt), stop)
        if isinstance(got, str):
            skipped[got] = skipped.get(got, 0) + 1
            continue
        rule, on, errors, evidence = got
        rows.append({"n": len(rows) + 1, "kind": "rule", "id": r["id"], "project": r["project"], "rule": rule,
                     "on": on, "errors": errors, "evidence": evidence})
    _write_jsonl(out or _state(m, "proposals.jsonl"), rows)
    lines = [v.judge_draft % (x["n"], x["id"], x["rule"], v.incident_on_sep.join(x["on"])) for x in rows]
    if skipped:
        lines.append(v.judge_skipped % ", ".join("%s %d" % kv for kv in sorted(skipped.items())))
    if len(todo) > limit:
        lines.append(v.judge_more % (len(todo) - limit))
    return lines


# --- relations between decisions ---------------------------------------------------------------------------

RELATION_PROMPT = """Two decisions of research projects, older first:

A (%s, %s): %s

B (%s, %s): %s

How does B relate to A? Answer with one JSON object and nothing else:
{"relation": "same" | "supersedes" | "refines" | "contradicts" | "unrelated", "confidence": 0.0-1.0, "evidence": "the words of B, copied exactly, that show it"}
- same: B says what A says. supersedes: B replaces A, so A no longer holds. refines: B narrows or adds to A, and A still holds. contradicts: both hold and cannot both be followed. unrelated: neither."""


def relations(m):
    """Report lines for the pairs of same-subject decisions whose relation is not 'unrelated' (a missing or
    invalid answer is 'uncertain' and authorizes nothing)."""
    import shlex

    from .nightly import subject_pairs
    v = m.words
    lines = []
    for a, b in subject_pairs(m):
        a, b = sorted((a, b), key=lambda r: (r["date"], r["id"]))
        ans = ask(m, RELATION_PROMPT % (a["id"], a["date"], _flat(a["text"]), b["id"], b["date"], _flat(b["text"])))
        ans = ans if isinstance(ans, dict) else {}
        rel = ans.get("relation")
        if rel not in RELATIONS or (rel != "unrelated" and _flat(ans.get("evidence")) not in _flat(b["text"])):
            rel = "uncertain"
        if rel == "unrelated":
            continue
        try:
            conf = float(ans.get("confidence") or 0)
        except (TypeError, ValueError):
            conf = 0.0
        lines.append(v.judge_relation % (a["id"], b["id"], getattr(v, "judge_rel_" + rel), conf,
                                         "research-mem read %s %s" % (shlex.quote(a["id"]), shlex.quote(b["id"]))))
    return lines


# --- incident groups -------------------------------------------------------------------------------------

GROUP_PROMPT = """Incidents recorded by AI agents, each with its id:

%s

Do they share one cause, or only a symptom? Answer with one JSON object and nothing else:
{"kind": "shared_cause" | "repeated_symptom" | "unrelated", "supporting": ["ids of the incidents that share it"], "rule": "..."}
- rule: for shared_cause only, one sentence in %s, at most %d characters: the step that prevents all of them. Otherwise "".
- supporting: only ids from the list above."""


def incident_groups(m, out=None):
    """For each group of similar incidents the model finds a shared cause in, a proposal to give the supporting
    incidents one rule, shown as the diff of their rule lines; proposals are numbered after those already written."""
    from .nightly import incident_record_groups
    v = m.words
    path = out or _state(m, "proposals.jsonl")
    start = 1 + max([x.get("n", 0) for x in _read_jsonl(path)] or [0])
    rows, lines = [], []
    for group in incident_record_groups(m):
        ids = {r["id"]: r for r in group}
        listing = "\n\n".join("%s\n%s\n%s" % (r["id"], r["title"], r["text"]) for r in group)
        ans = ask(m, GROUP_PROMPT % (listing, _language(m), RULE_MAX))
        if not isinstance(ans, dict) or ans.get("kind") != "shared_cause":
            continue
        rule = _flat(ans.get("rule"))
        support = [i for i in ans.get("supporting") or [] if i in ids]
        if not rule or len(rule) > RULE_MAX or len(support) < 2:
            continue
        n = start + len(rows)
        rows.append({"n": n, "kind": "group", "ids": support, "rule": rule})
        lines.append(v.judge_group % (n, len(support)))
        for i in support:
            old = sources.incident_rule(ids[i]["text"])[0]
            lines += (["  - %s" % (v.incident_rule_line % old)] if old else []) + \
                     ["  + %s  (%s)" % (v.incident_rule_line % rule, i)]
    _write_jsonl(path, rows, "a")
    return lines


# --- approval and the approved cases -----------------------------------------------------------------------

def approve(m, n, rule=None, on=None):
    """Write proposal n into its incident(s) (as `record rule`) and keep each as an approved case. Returns messages."""
    from .writer import Writer, WriteError
    v = m.words
    p = next((x for x in _read_jsonl(_state(m, "proposals.jsonl")) if x.get("n") == n), None)
    if p is None:
        raise WriteError(v.judge_no_proposal % n)
    w, msgs, cases = Writer(m), [], []
    m.refresh()
    for rid in [p["id"]] if p["kind"] == "rule" else p["ids"]:
        r = m.records.get(rid)
        if r is None:
            raise WriteError(v.rule_not_found % (rid, "?"))
        targets = on or (p.get("on") if p["kind"] == "rule" else sources.incident_rule(r["text"])[1])
        if not targets:
            msgs.append(v.judge_needs_on % rid)
            continue
        res = w.incident_rule(r["project"], rid, rule or p["rule"], targets, p.get("errors") or [])
        msgs += res["messages"]
        cases.append({"id": rid, "project": r["project"], "rule": _flat(rule or p["rule"]),
                      "on": [os.path.abspath(os.path.expanduser(x)) for x in targets],
                      "t": datetime.datetime.now().astimezone().isoformat(timespec="seconds")})
    _write_jsonl(_state(m, "cases.jsonl"), cases, "a")
    return msgs


def approved_cases(m):
    """The approved cases whose rule no longer reaches one of its targets (the rule was changed or removed, or a
    target is gone): a regression check of what the hook shows, without a model."""
    from .index import RefIndex
    v = m.words
    ix = RefIndex(m)
    ix.refresh()
    latest = {}
    for c in _read_jsonl(_state(m, "cases.jsonl")):
        latest[c.get("id")] = c
    lines = []
    for rid, c in sorted(latest.items()):
        for target in c.get("on") or []:
            got = [x for x in ix.rules_at([target]) if x[2] == rid]
            if not os.path.exists(target):
                lines.append(v.judge_case_gone % (rid, target))
            elif not got or _flat(got[0][0]) != c.get("rule"):
                lines.append(v.judge_case_changed % (rid, target))
    return lines


# --- stale records (no model) --------------------------------------------------------------------------------

def _repo_of(path, cache):
    d = os.path.dirname(path)
    seen = []
    while d not in cache:
        seen.append(d)
        if os.path.exists(os.path.join(d, ".git")):
            cache[d] = d
            break
        up = os.path.dirname(d)
        if up == d:
            cache[d] = ""
            break
        d = up
    for s in seen:
        cache[s] = cache[d]
    return cache[d]


def _commit_days(repo, since):
    """{absolute file path: [commit days]} of the repository's commits since a day."""
    import subprocess

    try:
        out = subprocess.run(["git", "-C", repo, "log", "--since=%s" % since, "--format=\x01%cs", "--name-only"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True,
                             timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    days, day = {}, ""
    for line in out.splitlines():
        if line.startswith("\x01"):
            day = line[1:]
        elif line.strip():
            days.setdefault(os.path.join(repo, line.strip()), []).append(day)
    return days


def stale_records(m):
    """Current decisions and incident rules that name a file that is gone, or one that STALE_COMMITS or more
    commits have changed after the record's day."""
    from .nightly import _active_decisions
    v = m.words
    claims = []                                     # (record, path, is a rule target)
    for r in _active_decisions(m):
        if r["kind"] == "decision" and r["date"]:
            claims += [(r, p, False) for p in sources.paths_in(r["text"]) if p.startswith("/")]
    for r in _incidents(m):
        claims += [(r, p, True) for p in sources.incident_rule(r["text"])[1]]
    cache, need = {}, {}
    for r, p, _ in claims:
        repo = _repo_of(p, cache) if os.path.isfile(p) else ""
        if repo and r["date"]:
            need[repo] = min(need.get(repo, r["date"]), r["date"])
    days = {}
    for repo, since in need.items():
        days.update(_commit_days(repo, since))
    rows = []
    for r, p, target in claims:
        if not os.path.exists(p):
            if target:
                rows.append((10 ** 6, v.judge_stale_gone % (r["id"], p)))
            continue
        n = sum(1 for d in days.get(p, ()) if d > r["date"])
        if n >= STALE_COMMITS:
            rows.append((n, v.judge_stale_commits % (r["id"], p, n, r["date"])))
    rows.sort(key=lambda x: -x[0])
    lines = [x[1] for x in rows[:STALE_LIMIT]]
    if len(rows) > STALE_LIMIT:
        lines.append(v.judge_more % (len(rows) - STALE_LIMIT))
    return lines


# --- command -----------------------------------------------------------------------------------------------

def register(sub):
    s = sub.add_parser("judge", help=tx("drafts and checks by a lightweight model (rule drafts, approval, approved "
                                        "cases, stale records)"))
    s.add_argument("action", choices=["rules", "groups", "approve", "cases", "stale"])
    s.add_argument("n", nargs="?", type=int, help=tx("the proposal to approve"))
    s.add_argument("-p", "--project")
    s.add_argument("--limit", type=int, default=DRAFT_LIMIT)
    s.add_argument("--rule", help=tx("the rule as edited by the person approving"))
    s.add_argument("--on", action="append", help=tx("a target as edited by the person approving"))


def run(m, a):
    from .writer import WriteError
    v = m.words
    m.refresh()
    try:
        if a.action in ("rules", "groups") and not configured(m):
            raise WriteError(v.judge_not_configured)
        if a.action == "rules":
            lines = draft_rules(m, a.project, a.limit)
        elif a.action == "groups":
            lines = incident_groups(m)
        elif a.action == "approve":
            if a.n is None:
                raise WriteError(v.judge_no_proposal % "")
            lines = approve(m, a.n, a.rule, a.on)
        elif a.action == "cases":
            lines = approved_cases(m)
        else:
            lines = stale_records(m)
    except WriteError as e:
        print(str(e), file=sys.stderr)
        return 2
    if lines:
        print("\n".join(lines))
    return 0
