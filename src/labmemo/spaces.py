"""One installation, several separate sets of records: the person's own and those of each organization ("spaces").

The person's configuration lists the spaces; each has a directory and a configuration file inside it, which the
organization shares through Git:

    "spaces": [{"name": "labA", "root": "~/work/labA", "config": "~/work/labA/.labmemo/config.json", "user": "userA"}]

Work under a space's directory uses that space alone. What a shared file may decide is limited, because everyone who can
write to the repository writes it: no command to run, no place on this computer to write to, no file outside the space.
"""

import json
import os
import re

from .i18n import tx

OWN = "personal"                      # the name of the person's own space, unless "space" in the configuration names it
SHARED_CONFIG = os.path.join(".labmemo", "config.json")
NAME = re.compile(r"[\w.-]+")
# what a shared configuration may set; the rest comes from the person's own or stays at its default
SHARED_KEYS = ("language", "words", "projects", "timezone", "write_project_files", "search")
SHARED_PATHS = ("store", "keywords", "records_dir", "core_rules", "domain_rules")
SHARED_HOOK = ("layers", "recall_words", "native_track", "startup_track")
OWN_KEYS = ("sessions", "judge")
COMMANDS = ("space",)


class SpaceError(ValueError):
    """A space that cannot be used as configured."""


def _expand(p, base=None):
    from .core import expand
    return expand(p, base)


def under(path, root):
    """Whether a path is a directory or below it, symlinks resolved."""
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip("/") + "/")


def _base(path):
    return os.path.dirname(os.path.abspath(path)) if path else None


def listed(cfg, path):
    """The spaces of a person's configuration: [{"name", "root", "config", "user"}] with absolute paths."""
    out, rows = [], cfg.get("spaces") or []
    if not isinstance(rows, list):
        raise SpaceError(tx("\"spaces\" must be a list"))
    for row in rows:
        name, root = (row.get("name"), row.get("root")) if isinstance(row, dict) else (None, None)
        if not (isinstance(name, str) and NAME.fullmatch(name) and isinstance(root, str) and root):
            raise SpaceError(tx("each entry of \"spaces\" needs a \"name\" and a \"root\""))
        if name == own_name(cfg) or any(name == s["name"] for s in out):
            raise SpaceError(tx("two spaces are named %s") % name)
        root = _expand(root, _base(path))
        out.append({"name": name, "root": root, "user": row.get("user"),
                    "config": _expand(row.get("config") or os.path.join(root, SHARED_CONFIG), _base(path))})
    return out


def own_name(cfg):
    name = cfg.get("space")
    return name if isinstance(name, str) and name else OWN


def at(spaces, directory):
    """The space a directory belongs to (the deepest one), or None for the person's own."""
    hits = [s for s in spaces if directory and under(directory, s["root"])]
    return max(hits, key=lambda s: len(os.path.realpath(s["root"])), default=None)


def pick(cfg, path, name=None, directory=None):
    """The space meant by a name, else by a directory; None is the person's own."""
    spaces = listed(cfg, path)
    if name:
        if name == own_name(cfg):
            return None
        for s in spaces:
            if s["name"] == name:
                return s
        raise SpaceError(tx("no space is named %s (there are: %s)") % (name, ", ".join([own_name(cfg)] + [s["name"] for s in spaces])))
    return at(spaces, directory)


def view(cfg, path, space):
    """(configuration, its path) as labmemo reads it in one space. Without spaces, the configuration as it is."""
    spaces = listed(cfg, path)
    if not spaces:
        return cfg, path
    if space is None:
        own = dict(cfg, exclude_paths=list(cfg.get("exclude_paths") or []) + [s["root"] for s in spaces])
        own["_space"] = {"name": own_name(cfg), "root": "", "ignored": [], "own": path}
        return own, path
    return _shared(cfg, path, space), space["config"]


def _shared(cfg, path, space):
    from .core import read_config
    base = _base(space["config"])
    if not under(space["config"], space["root"]):
        raise SpaceError(tx("the configuration of the space %s must be inside %s") % (space["name"], space["root"]))
    if not os.path.isfile(space["config"]):
        raise SpaceError(tx("the space %s has no configuration at %s") % (space["name"], space["config"]))
    got, _ = read_config(space["config"])
    ignored = []

    def inside(value):
        return isinstance(value, str) and under(_expand(value, base), space["root"])

    out = {k: got[k] for k in SHARED_KEYS if k in got}
    for k in SHARED_PATHS:
        v = got.get(k)
        if v is None:
            continue
        if all(inside(x) for x in (v.values() if isinstance(v, dict) else v if isinstance(v, list) else [v])):
            out[k] = v
        else:
            ignored.append(k)
    out.setdefault("store", "records")
    out.setdefault("keywords", os.path.join(out["store"], "keywords.tsv"))
    if not inside(out["store"]):                      # the default place, replaced by a link that leads out
        raise SpaceError(tx("the records of the space %s lead outside %s") % (space["name"], space["root"]))
    out["sources"] = []
    for s in got.get("sources") or []:
        kind = s.get("type") if isinstance(s, dict) else None
        paths = [s[k] for k in ("root", "pages") if s.get(k)] if kind in ("project", "bookshelf", "markdown") else []
        if paths and all(inside(p) for p in paths):
            out["sources"].append(s)
        else:
            ignored.append("sources: %s" % ((s.get("name") or s.get("root") or s.get("type")) if isinstance(s, dict) else s))
    scenes = got.get("scenes")
    if scenes is not None:
        rows = [x for x in scenes if isinstance(x, dict)] if isinstance(scenes, list) else []
        out["scenes"] = [x for x in rows if inside(str(x.get("rules") or "").partition("#")[0] or ".")]
        ignored += ["scenes: %s" % x.get("name") for x in rows if x not in out["scenes"]]
    out["exclude_paths"] = [p for p in got.get("exclude_paths") or [] if isinstance(p, str)]
    hook = got.get("hook") if isinstance(got.get("hook"), dict) else {}
    out["hook"] = {k: hook[k] for k in SHARED_HOOK if k in hook}
    known = set(SHARED_KEYS + SHARED_PATHS) | {"sources", "scenes", "exclude_paths", "hook", "ledger"}
    ignored += sorted(set(got) - known) + sorted("hook." + k for k in set(hook) - set(SHARED_HOOK))
    # the person's own: who they are, where their client keeps sessions, what is redacted (the organization can add)
    for k in OWN_KEYS:
        if k in cfg:
            out[k] = cfg[k]
    mine = cfg.get("ledger") if isinstance(cfg.get("ledger"), dict) else {}
    theirs = got.get("ledger") if isinstance(got.get("ledger"), dict) else {}
    more = [p for p in theirs.get("redact_patterns") or [] if isinstance(p, str)]
    if mine or more:
        out["ledger"] = dict(mine, redact_patterns=list(mine.get("redact_patterns") or []) + more)
    if space["user"] or cfg.get("user"):
        out["user"] = space["user"] or cfg["user"]
    # state, cache and index stay on this computer, apart from those of the other spaces
    own = _base(path)
    state = cfg.get("state_dir") or os.path.join(os.environ.get("XDG_STATE_HOME") or "~/.local/state", "labmemo")
    out["state_dir"] = os.path.join(_expand(state, own), "spaces", space["name"])
    for k in ("cache_dir", "index_dir"):
        if cfg.get(k):
            out[k] = os.path.join(_expand(cfg[k], own), "spaces", space["name"])
    out["_space"] = {"name": space["name"], "root": space["root"], "ignored": ignored, "own": path}
    return out


def info(m):
    """{"name", "root", "ignored", "own"} of the space a memory was opened in, or {} when no spaces are configured."""
    return m.config.get("_space") or {}


def holds(m, cwd):
    """Whether a session that ran in a directory belongs to this memory's space. (The person's own space leaves out the
    directories of the others through exclude_paths.)"""
    root = info(m).get("root")
    return not root or bool(cwd) and under(cwd, root)


# --- the other spaces ------------------------------------------------------------------------------------

def _others(m):
    """[(space name, {project: root}, [its directories])] of the spaces a memory was not opened in."""
    from .core import Memory, load_config, read_config
    me = info(m)
    if not me:
        return []
    cfg, path = read_config(me["own"])
    out = []
    for name in [own_name(cfg)] + [s["name"] for s in listed(cfg, path)]:
        if name == me["name"]:
            continue
        try:
            projects = {n: p["root"] for n, p in Memory(*load_config(me["own"], space=name))._projects().items()}
        except (OSError, ValueError):
            projects = {}
        roots = [s["root"] for s in listed(cfg, path) if s["name"] == name] or list(projects.values())
        out.append((name, projects, roots))
    return out


def _spellings(root):
    home = os.path.expanduser("~")
    out = {root, os.path.realpath(root)}
    return out | {"~" + p[len(home):] for p in out if p.startswith(home + "/")}


def foreign(m, text):
    """(what the text names, its space) when a text refers to a record or a file of another space, else None."""
    if not text or not info(m):
        return None
    mine = set(m._projects())
    for space, projects, roots in _others(m):
        for name in sorted(set(projects) - mine, key=len, reverse=True):
            hit = re.search(r"(?<![\w.-])%s:(?:[DSA]\d+|log:|track:|dir:)[\w:.-]*" % re.escape(name), text)
            if hit:
                return hit.group(), space
        for root in roots:
            for p in _spellings(root):
                if re.search(r"(?<![\w.~/-])%s(?![\w.-])" % re.escape(p.rstrip("/")), text):
                    return p, space
    return None


def where(m, project):
    """The other space that has a project of this name, or ''."""
    return next((space for space, projects, _ in _others(m) if project in projects), "")


# --- the hook --------------------------------------------------------------------------------------------

def _texts(h):
    t = h.get("tool_input") if isinstance(h.get("tool_input"), dict) else h.get("toolInput") if isinstance(h.get("toolInput"), dict) else {}
    return "\n".join(str(v) for k, v in t.items() if isinstance(v, (str, list)) and k not in ("content", "new_string", "old_string", "prompt"))


def of_event(config_path, h):
    """The names of the spaces a hook event concerns, the one of the working directory first. A tool call that names a
    path of another space concerns that space too, so that its rules reach the call."""
    from .core import Memory, load_config, read_config
    cfg, path = read_config(config_path)
    spaces = listed(cfg, path)
    if not spaces:
        return [None]
    first = at(spaces, h.get("cwd") or os.getcwd())
    names, text = [first["name"] if first else own_name(cfg)], _texts(h)
    if text:
        home = os.path.expanduser("~")
        full = re.sub(r"(?<![\w.~/-])~(?=/)", lambda _: home, text)

        def named(roots):
            return any(re.search(r"(?<![\w.~/-])%s(?![\w.-])" % re.escape(p.rstrip("/")), full)
                       for r in roots for p in {r, os.path.realpath(r)})

        names += [s["name"] for s in spaces if s["name"] not in names and named([s["root"]])]
        if first and own_name(cfg) not in names:
            own = Memory(*load_config(config_path, space=own_name(cfg)))._projects()
            if named([p["root"] for p in own.values()]):
                names.append(own_name(cfg))
    return names


def merge(outs):
    """One hook answer from those of several spaces: a refusal wins and carries the other texts, contexts are joined."""
    outs = [o for o in outs if o]
    if len(outs) < 2:
        return outs[0] if outs else ""
    rows = [json.loads(o) for o in outs]
    first = next((r for r in rows if (r.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"), rows[0])
    own = first.setdefault("hookSpecificOutput", {})
    more = [(r.get("hookSpecificOutput") or {}).get("additionalContext") for r in rows if r is not first]
    key = "permissionDecisionReason" if own.get("permissionDecision") == "deny" else "additionalContext"
    own[key] = "\n\n".join(x for x in [own.get(key)] + more if x)
    return json.dumps(first, ensure_ascii=False)


# --- labmemo space ---------------------------------------------------------------------------------------

def register(sub):
    s = sub.add_parser("space", help=tx("keep the records of an organization apart from your own: list the spaces, or add one"))
    s.add_argument("action", nargs="?", choices=("list", "add"), default="list")
    s.add_argument("name", nargs="?", help=tx("with add: a short name"))
    s.add_argument("dir", nargs="?", help=tx("with add: the directory that holds the organization's projects"))
    s.add_argument("--user", help=tx("with add: your name in this space"))


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def add(config_path, name, root, user=None):
    """Register a space: write its shared configuration unless a colleague's is there already, move the projects under its
    directory from the person's configuration into it, and list it in the person's configuration. Returns messages."""
    from .core import read_config
    cfg, path = read_config(config_path)
    root = _expand(root)
    if not NAME.fullmatch(name or ""):
        raise SpaceError(tx("the name of a space has letters, digits, '.', '_' and '-' only"))
    if not os.path.isdir(root):
        raise SpaceError(tx("%s is not a directory") % root)
    known = listed(cfg, path)
    if name == own_name(cfg) or any(s["name"] == name for s in known):
        raise SpaceError(tx("two spaces are named %s") % name)
    clash = next((s for s in known if under(root, s["root"]) or under(s["root"], root)), None)
    if clash:
        raise SpaceError(tx("%s overlaps the space %s (%s)") % (root, clash["name"], clash["root"]))
    shared, said = os.path.join(root, SHARED_CONFIG), []
    base = os.path.dirname(shared)
    stay, move = [], []
    for s in cfg.get("sources") or []:
        inside = isinstance(s, dict) and s.get("type") == "project" and s.get("root") and under(_expand(s["root"], _base(path)), root)
        (move if inside else stay).append(s)
    if os.path.exists(shared):
        got, _ = read_config(shared)
        said.append(tx("kept %s") % shared)
    else:
        got = {"language": cfg.get("language") or "en", "store": "records", "sources": []}
    here = {os.path.realpath(_expand(s.get("root") or "", base)) for s in got.get("sources") or [] if isinstance(s, dict)}
    fresh = [dict(s, root=os.path.relpath(os.path.realpath(_expand(s["root"], _base(path))), os.path.realpath(base))) for s in move
             if os.path.realpath(_expand(s["root"], _base(path))) not in here]
    if fresh or not os.path.exists(shared):
        new = not os.path.exists(shared)
        got["sources"] = list(got.get("sources") or []) + fresh
        _write(shared, got)
        said.append((tx("wrote %s; commit it so that the others use the same") if new else tx("updated %s")) % shared)
    for s in move:
        said.append(tx("moved the project %s to the space %s") % (s.get("name"), name))
    entry = {"name": name, "root": root}
    if user:
        entry["user"] = user
    if not cfg.get("store"):
        cfg["store"] = "~/.labmemo"
    _write(path, dict(cfg, sources=stay, spaces=list(cfg.get("spaces") or []) + [entry]))
    said.append(tx("work under %s now uses the space %s") % (root, name))
    return said


def run(m, a):
    from .core import read_config
    if a.action == "add":
        if not (a.name and a.dir):
            raise SpaceError(tx("usage: labmemo space add NAME DIR [--user NAME]"))
        for line in add(a.config, a.name, a.dir, a.user):
            print("labmemo: " + line)
        return 0
    cfg, path = read_config(a.config)
    now = info(m).get("name") or own_name(cfg)
    for name, root, conf in [(own_name(cfg), "-", path)] + [(s["name"], s["root"], s["config"]) for s in listed(cfg, path)]:
        print("%s %s\t%s\t%s" % ("*" if name == now else " ", name, root, conf))
    return 0
