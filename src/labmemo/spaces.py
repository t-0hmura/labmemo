"""One installation, separate sets of records: personal and shared spaces (for a lab, institute or team).

The personal configuration lists the shared spaces; each has a directory and a configuration file inside it, shared
through Git or on a shared file system:

    "spaces": [{"name": "labA", "root": "~/work/labA", "config": "~/work/labA/.labmemo/config.json", "user": "userA"}]

Writes go to the space of the working directory (or ``--space NAME``). While working in the personal space, shared
bookshelves, rules and cross-project know-how of spaces with ``"inherit": true`` (the default) remain readable. What a
shared configuration may decide is bounded: no command to run, no local state directory to override, no file outside the
space's directory.
"""

import json
import os
import re

from .i18n import tx
from .store import chmod_if_owner, is_shared_dir, makedirs_shared

OWN = "personal"                      # the name of the personal space, unless "space" in the configuration names it
SHARED_CONFIG = os.path.join(".labmemo", "config.json")
NAME = re.compile(r"[\w.-]+")
# what a shared configuration may set; the rest comes from the personal config or stays at its default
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
    """The shared spaces of a personal configuration: [{"name", "root", "config", "user", "inherit"}]."""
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
                    "inherit": bool(row.get("inherit", True)),
                    "config": _expand(row.get("config") or os.path.join(root, SHARED_CONFIG), _base(path))})
    return out


def own_name(cfg):
    name = cfg.get("space")
    return name if isinstance(name, str) and name else OWN


def _personal_roots(cfg, path):
    base = _base(path)
    out = []
    for s in cfg.get("sources") or []:
        if isinstance(s, dict) and s.get("type") == "project" and s.get("root"):
            out.append(_expand(s["root"], base))
    return out


def at(spaces, directory, personal_roots=()):
    """The space a directory belongs to (the deepest matching root), or None for the personal space."""
    if not directory:
        return None
    hits = [s for s in spaces if under(directory, s["root"])]
    best = max(hits, key=lambda s: len(os.path.realpath(s["root"])), default=None)
    if best is None:
        return None
    p_hits = [p for p in personal_roots if under(directory, p)]
    best_p = max((len(os.path.realpath(p)) for p in p_hits), default=-1)
    if best_p > len(os.path.realpath(best["root"])):
        return None
    return best


def pick(cfg, path, name=None, directory=None):
    """The space meant by a name, else by a directory; None is the personal space."""
    spaces = listed(cfg, path)
    if name:
        if name == own_name(cfg):
            return None
        for s in spaces:
            if s["name"] == name:
                return s
        raise SpaceError(tx("no space is named %s (there are: %s)") % (name, ", ".join([own_name(cfg)] + [s["name"] for s in spaces])))
    return at(spaces, directory, _personal_roots(cfg, path))


def _resolve_inherited_source(s, base):
    out = dict(s, readonly=True)
    for k in ("root", "pages"):
        if out.get(k):
            out[k] = _expand(out[k], base)
    return out


def _resolve_scene(sc, base):
    out = dict(sc)
    raw = str(out.get("rules") or "")
    file_part, sep, frag = raw.partition("#")
    if file_part:
        out["rules"] = _expand(file_part, base) + (sep + frag if sep else "")
    return out


def view(cfg, path, space):
    """(configuration, its path) as labmemo reads it in one space. Without spaces, the configuration as it is."""
    spaces = listed(cfg, path)
    if not spaces:
        return cfg, path
    p_roots = _personal_roots(cfg, path)
    if space is None:
        own = dict(cfg)
        own["_space_excludes"] = [s["root"] for s in spaces]
        allows = list(p_roots)
        sources = list(cfg.get("sources") or [])
        scenes = list(cfg.get("scenes") or []) if isinstance(cfg.get("scenes"), list) else []
        extra_stores, extra_kw, extra_core, extra_dom = [], [], [], {}
        for s in spaces:
            if not s.get("inherit", True) or not os.path.isfile(s["config"]):
                continue
            try:
                scfg = _shared(cfg, path, s, spaces=spaces, personal_roots=p_roots)
            except (OSError, ValueError):
                continue
            sbase = _base(s["config"])
            for src in scfg.get("sources") or []:
                if isinstance(src, dict) and src.get("type") in ("bookshelf", "markdown"):
                    resolved = _resolve_inherited_source(src, sbase)
                    sources.append(resolved)
                    if resolved.get("root"):
                        allows.append(resolved["root"])
            for sc in scfg.get("scenes") or []:
                resolved = _resolve_scene(sc, sbase)
                scenes.append(resolved)
                rfile = str(resolved.get("rules") or "").partition("#")[0]
                if rfile:
                    allows.append(rfile)
            if scfg.get("core_rules"):
                cp = _expand(scfg["core_rules"], sbase)
                extra_core.append(cp)
                allows.append(cp)
            for dom, df in (scfg.get("domain_rules") or {}).items():
                dp = _expand(df, sbase)
                extra_dom.setdefault(dom, []).append(dp)
                allows.append(dp)
            st_dir = _expand(scfg.get("store") or "records", sbase)
            extra_stores.append(st_dir)
            allows.extend([os.path.join(st_dir, "_shared"), os.path.join(st_dir, "reviews.md")])
            kws = scfg.get("keywords") or []
            for kp in ([kws] if isinstance(kws, str) else kws):
                rkp = _expand(str(kp), sbase)
                extra_kw.append(rkp)
                allows.append(rkp)
        own["sources"] = sources
        if scenes or "scenes" in own:
            own["scenes"] = scenes
        own["_space_allows"] = allows
        own["_extra_stores"] = extra_stores
        own["_extra_keywords"] = extra_kw
        own["_extra_core_rules"] = extra_core
        own["_extra_domain_rules"] = extra_dom
        own["_space"] = {"name": own_name(cfg), "root": "", "ignored": [], "own": path}
        return own, path
    return _shared(cfg, path, space, spaces=spaces, personal_roots=p_roots), space["config"]


def _shared(cfg, path, space, *, spaces=(), personal_roots=()):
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
    allows = [_expand(out["store"], base)]
    for s in got.get("sources") or []:
        kind = s.get("type") if isinstance(s, dict) else None
        paths = [s[k] for k in ("root", "pages") if s.get(k)] if kind in ("project", "bookshelf", "markdown") else []
        if paths and all(inside(p) for p in paths):
            out["sources"].append(s)
            if s.get("root"):
                allows.append(_expand(s["root"], base))
        else:
            ignored.append("sources: %s" % ((s.get("name") or s.get("root") or s.get("type")) if isinstance(s, dict) else s))
    scenes = got.get("scenes")
    if scenes is not None:
        rows = [x for x in scenes if isinstance(x, dict)] if isinstance(scenes, list) else []
        out["scenes"] = [x for x in rows if inside(str(x.get("rules") or "").partition("#")[0] or ".")]
        ignored += ["scenes: %s" % x.get("name") for x in rows if x not in out["scenes"]]
    out["exclude_paths"] = [p for p in got.get("exclude_paths") or [] if isinstance(p, str)]
    s_len = len(os.path.realpath(space["root"]))
    nested = [s["root"] for s in spaces if s["name"] != space["name"] and under(s["root"], space["root"])
              and len(os.path.realpath(s["root"])) > s_len]
    nested += [p for p in personal_roots if under(p, space["root"]) and len(os.path.realpath(p)) > s_len]
    out["_space_excludes"] = nested
    out["_space_allows"] = [a for a in allows if not any(under(a, n) for n in nested)]
    hook = got.get("hook") if isinstance(got.get("hook"), dict) else {}
    out["hook"] = {k: hook[k] for k in SHARED_HOOK if k in hook}
    known = set(SHARED_KEYS + SHARED_PATHS) | {"sources", "scenes", "exclude_paths", "hook", "ledger"}
    ignored += sorted(set(got) - known) + sorted("hook." + k for k in set(hook) - set(SHARED_HOOK))
    # personal settings: who is writing, where the client keeps sessions, what is redacted (the shared space can add)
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
    """Whether a session that ran in a directory belongs to this memory's space."""
    me = info(m)
    if not me:
        return True
    if not cwd:
        return not me.get("root")
    from .core import read_config
    try:
        cfg, path = read_config(me["own"])
        picked = pick(cfg, path, directory=cwd)
        target = picked["name"] if picked else own_name(cfg)
        return target == me["name"]
    except (OSError, ValueError):
        root = me.get("root")
        return not root or under(cwd, root)


# --- the other spaces ------------------------------------------------------------------------------------

def _others(m):
    """[(space name, {project: root}, [its directories])] of the spaces a memory was not opened in."""
    from .core import Memory, load_config, read_config
    me = info(m)
    if not me:
        return []
    cfg, path = read_config(me["own"])
    all_spaces = listed(cfg, path)
    my_roots = [p["root"] for p in m._projects().values()]
    out = []
    for name in [own_name(cfg)] + [s["name"] for s in all_spaces]:
        if name == me["name"]:
            continue
        try:
            projects = {n: p["root"] for n, p in Memory(*load_config(me["own"], space=name))._projects().items()}
        except (OSError, ValueError):
            projects = {}
        roots = [s["root"] for s in all_spaces if s["name"] == name] or list(projects.values())
        # exclude roots that enclose our own space or personal projects inside a shared disk
        roots = [r for r in roots if not (me.get("root") and under(me["root"], r))
                 and not any(under(mr, r) for mr in my_roots)]
        roots += [pr for pr in projects.values() if not any(under(pr, r) for r in roots)]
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
    t = h.get("tool_input") if isinstance(h.get("tool_input"), dict) else h.get("toolInput") if isinstance(h.get("toolInput"), dict) else None
    if t is None and isinstance(h.get("toolCall"), dict):
        from . import agy
        _, t = agy.tool_call(h)
    t = t or {}
    parts = []
    for k, v in t.items():
        if k in ("content", "new_string", "old_string", "prompt"):
            continue
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    parts.extend(str(iv) for ik, iv in item.items()
                                 if isinstance(iv, str) and ik not in ("content", "new_string", "old_string", "prompt"))
    return "\n".join(parts)


def of_event(config_path, h):
    """The names of the spaces a hook event concerns, the one of the working directory first. A tool call that names a
    path of another space concerns that space too, so that its rules reach the call."""
    from .core import Memory, load_config, read_config
    cfg, path = read_config(config_path)
    spaces = listed(cfg, path)
    if not spaces:
        return [None]
    p_roots = _personal_roots(cfg, path)
    first = at(spaces, h.get("cwd") or os.getcwd(), p_roots)
    names, text = [first["name"] if first else own_name(cfg)], _texts(h)
    if text:
        home = os.path.expanduser("~")
        full = re.sub(r"(?<![\w.~/-])~(?=/)", lambda _: home, text)

        def named(roots):
            return any(re.search(r"(?<![\w.~/-])%s(?![\w.-])" % re.escape(p.rstrip("/")), full)
                       for r in roots for p in {r, os.path.realpath(r)})

        own_projects = None
        if first and own_name(cfg) not in names:
            own_projects = [p["root"] for p in Memory(*load_config(config_path, space=own_name(cfg)))._projects().values()]
            if named(own_projects):
                names.append(own_name(cfg))
        for s in sorted(spaces, key=lambda x: -len(os.path.realpath(x["root"]))):
            if s["name"] not in names and named([s["root"]]):
                names.append(s["name"])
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
    s = sub.add_parser("space", help=tx("keep shared records (e.g., a lab or team) apart from personal records: list spaces, or add one"))
    s.add_argument("action", nargs="?", choices=("list", "add"), default="list")
    s.add_argument("name", nargs="?", help=tx("with add: a short name"))
    s.add_argument("dir", nargs="?", help=tx("with add: the directory that holds the shared projects"))
    s.add_argument("--user", help=tx("with add: your name in this space"))
    s.add_argument("--no-inherit", action="store_true",
                   help=tx("with add: do not include this space's bookshelves, rules and shared know-how in personal work"))


def _write(path, data, shared=False):
    d = os.path.dirname(path)
    shared = shared or is_shared_dir(d)
    makedirs_shared(d, shared)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    if shared:
        chmod_if_owner(tmp, 0o664)
    os.replace(tmp, path)


def add(config_path, name, root, user=None, inherit=True):
    """Register a shared space: write its shared configuration unless a colleague's is there already, move the projects
    under its directory from the personal configuration into it, and list it in the personal configuration."""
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
    same = next((s for s in known if os.path.realpath(root) == os.path.realpath(s["root"])), None)
    if same:
        raise SpaceError(tx("%s is already registered as the space %s") % (root, same["name"]))
    deeper = [s["root"] for s in known if under(s["root"], root) and len(os.path.realpath(s["root"])) > len(os.path.realpath(root))]
    shared, said = os.path.join(root, SHARED_CONFIG), []
    base = os.path.dirname(shared)
    stay, move = [], []
    for s in cfg.get("sources") or []:
        s_root = _expand(s["root"], _base(path)) if isinstance(s, dict) and s.get("type") == "project" and s.get("root") else ""
        inside = bool(s_root) and under(s_root, root) and not any(under(s_root, d) for d in deeper)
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
        _write(shared, got, shared=True)
        said.append((tx("wrote %s; commit it so that the others use the same") if new else tx("updated %s")) % shared)
    for s in move:
        said.append(tx("moved the project %s to the space %s") % (s.get("name"), name))
    entry = {"name": name, "root": root}
    if user:
        entry["user"] = user
    if not inherit:
        entry["inherit"] = False
    if not cfg.get("store"):
        cfg["store"] = "~/.labmemo"
    _write(path, dict(cfg, sources=stay, spaces=list(cfg.get("spaces") or []) + [entry]), shared=False)
    said.append(tx("work under %s now uses the space %s") % (root, name))
    return said


def run(m, a):
    from .core import read_config
    if a.action == "add":
        if not (a.name and a.dir):
            raise SpaceError(tx("usage: labmemo space add NAME DIR [--user NAME] [--no-inherit]"))
        for line in add(a.config, a.name, a.dir, a.user, inherit=not getattr(a, "no_inherit", False)):
            print("labmemo: " + line)
        return 0
    cfg, path = read_config(a.config)
    now = info(m).get("name") or own_name(cfg)
    for name, root, conf in [(own_name(cfg), "-", path)] + [(s["name"], s["root"], s["config"]) for s in listed(cfg, path)]:
        print("%s %s\t%s\t%s" % ("*" if name == now else " ", name, root, conf))
    return 0
