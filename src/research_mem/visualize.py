"""research-mem visualize: one self-contained HTML file with three views of the projects' records (all projects, one
project's timeline, and a map of the references between projects with a tree of the files the records name), read
from each project's own files (AGENTS.md, DECISIONS.md, LOG.md, log/).

The view of all projects and the timeline are adapted from projectmem's visualization (src/projectmem/commands/
dashboard.py, and the Timeline "spine" of src/projectmem/commands/visualize.py; https://github.com/riponcm/projectmem),
used under the MIT License:

    MIT License

    Copyright (c) 2026 projectmem contributors

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.

projectmem's savings estimate, grades, show-off scenes, share and update buttons are not part of this page. The page
loads nothing from the network: its styles and scripts are inline and it draws its charts and the map without a library.
"""

import datetime
import html
import json
import os
import pathlib
import re
import sys
import webbrowser

from . import sources
from .core import MemoryError_, expand
from .i18n import tx
from .words import EN, JA

COMMANDS = ("visualize",)
WEEKS, MONTHS, RECENT_DAYS = 32, 12, 30
TITLE_MAX, EXCERPT_MAX = 300, 200
HOT_FAILURES = 3                # a file with this many failed attempts and incidents is drawn in red (projectmem's 3)
INCIDENT_PREFIX = re.compile(r"^incident(?:\s*\(minor\)|（軽微）)?\s*[:：]\s*", re.I)
MINOR = re.compile(r"^incident\s*(?:\(minor\)|（軽微）)", re.I)
NUMBERED = re.compile(r"^\s*(\d+)\.\s+(.*)$")
EXTENSION = re.compile(r"\.\w{1,8}$")
DOI = re.compile(r"^10\.\d{4,9}/")
SESSION_LINE = re.compile(r"^(?:- )?session\s*[:：]", re.I)
# the chip a file's entry counts toward on the file map
GROUP = {"decision": "decision", "rejection": "decision", "constraint": "decision", "log": "log", "done": "log",
         "incident": "incident", "minor": "incident"}


def register(sub):
    s = sub.add_parser("visualize", help=tx("write one HTML file with three views of the projects' records: all projects, "
                                            "a project's timeline, and a map of the projects and their files"))
    s.add_argument("-p", "--project", help=tx("only this project (the page opens at its timeline)"))
    s.add_argument("-o", "--output", help=tx("the HTML file to write (default <state_dir>/visualize.html)"))
    s.add_argument("--open", action="store_true", help=tx("open the written file in a web browser"))


def run(m, a):
    try:
        data = build(m, a.project)
    except MemoryError_ as e:
        print(tx("research-mem: %s") % e, file=sys.stderr)
        return 2
    out = expand(a.output) if a.output else os.path.join(m.state_dir, "visualize.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = "%s.tmp.%d" % (out, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(render(data))
    os.replace(tmp, out)
    print(tx("research-mem: wrote %s (%d projects)") % (out, len(data["projects"])))
    if a.open:
        webbrowser.open(pathlib.Path(out).as_uri())
    return 0


# --- data -------------------------------------------------------------------------------------------

def build(m, project=None, today=None):
    """The page's data: every configured project (or only ``project``) with its counts, its dated entries newest first,
    the files its entries name and the references its entries make to other projects."""
    from .checks import local_today
    m.projects_only()
    names = sorted(m.projects)
    if project:
        names = [m.resolve(project)]
    today = today or local_today(m)
    v = m.words
    cite = _cite_pattern(sorted(m.projects))
    projects = [_project(m, n, m.projects[n], v, today, cite) for n in names]
    links, shared = _cross(m, projects)
    return {
        "language": v.language,
        "locale": "ja-JP" if v.language == "ja" else "en-US",
        "today": today.isoformat(),
        "config": m.config_path or "",
        # the sidebar starts at the project with the latest entry (the first row of the view of all projects)
        "start": {"view": "timeline" if project else "projects",
                  "project": min(projects, key=lambda p: (_neg_date(p["last"]), p["name"]))["name"] if projects else ""},
        "words": _words(v),
        "months": _months(projects, today, v),
        "band_axis": _band_axis(today, v),
        "projects": projects,
        "links": links,
        "shared": shared,
    }


def _cite_pattern(names):
    """A project's name followed by a decision or constraint number ("beta D12", "beta:D12", "beta の D12")."""
    if not names:
        return None
    alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(r"(?<![\w./-])(%s)(?:\s*の)?(?::|\s+)([DS]\d+)(?!\d)" % alt)


def _cross(m, projects):
    """The references between projects: [from, to, decisions cited, files named] for each pair, and the files outside
    every project that more than one project names ({"p", "by"}).  Each project's "xr" lists its entries' references
    as [entry index, other project, "d" or "f", decision number or path in the other project]."""
    roots = sorted({(r, n) for n, p in m.projects.items() for r in (os.path.normpath(p["root"]), os.path.realpath(p["root"]))},
                   key=lambda x: len(x[0]), reverse=True)
    outside = {}
    for p in projects:
        for f in p["files"]:
            key = f["p"]
            if not key.startswith(("/", "~")):
                continue
            path = os.path.normpath(os.path.expanduser(key))
            owner = next(((n, os.path.relpath(path, r)) for r, n in roots if path.startswith(r + "/")), None)
            if owner and owner[0] != p["name"]:
                f["o"], f["op"] = owner
                p["xr"].extend([i, owner[0], "f", owner[1]] for i in f["e"])
            elif not owner:
                outside.setdefault(path, {}).setdefault(p["name"], f)
    shared = []
    for path, by in outside.items():
        if len(by) > 1:
            names = sorted(by)
            for n, f in by.items():
                f["sh"] = [x for x in names if x != n]
            shared.append({"p": next(iter(by.values()))["p"], "by": names})
    shared.sort(key=lambda s: (-len(s["by"]), s["p"]))
    pairs = {}
    for p in projects:
        p["xr"].sort(key=lambda x: x[0])
        for _, other, kind, _ in p["xr"]:
            c = pairs.setdefault((p["name"], other), [0, 0])
            c[kind == "f"] += 1
    return [[a, b, c[0], c[1]] for (a, b), c in sorted(pairs.items())], shared


def _neg_date(day):
    """A key that sorts later dates first ("" last)."""
    return -datetime.date.fromisoformat(day).toordinal() if day else 0


def _words(v):
    out = {k: val for k, val in v._values.items() if k.startswith("viz_")}
    out["status"] = {s: getattr(v, "state_" + s) for s in ("superseded", "corrected", "retracted", "retired")}
    out["outcomes"] = dict(v.attempt_outcomes)
    return out


def _clip(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _excerpt(body):
    """The first line of an entry's body that says something (not its session line), without a list mark."""
    for line in body.split("\n"):
        s = line.strip()
        if not s or SESSION_LINE.match(s):
            continue
        return _clip(re.sub(r"^[-*] ", "", s), EXCERPT_MAX)
    return ""


def _done_prefixes(v):
    return {x.done_title.split("%s")[0] for x in (v, EN, JA)}


NON_ASCII = re.compile(r"[^\x00-\x7f]")
LEADING_WORDS = re.compile(r"^.*[^\x00-\x7f]([A-Za-z0-9_.~][\x00-\x7f]*)$")
GLUED_ABSOLUTE = re.compile(r"^[^\x00-\x7f]+((?:/|~/)[A-Za-z0-9_.-]+/.*)$")
NUMBER = re.compile(r"\.\d+$")
JAPANESE_NAME = re.compile(r"[^\x00-\x7f]+(?:\.[A-Za-z0-9]{1,8})?")
TRAILING_WORDS = re.compile(r"^([\x00-\x7f]*\.[A-Za-z0-9]{1,8})[^\x00-\x7f].*$")


def _tidy(path):
    """A path taken from Japanese prose without the words written against it ("詳細は20261004_tsirc/README.mdにある" is
    20261004_tsirc/README.md); None when prose runs through the middle of it.  A name written wholly in Japanese stays."""
    segs = path.split("/")
    for i, seg in enumerate(segs):
        if not NON_ASCII.search(seg) or JAPANESE_NAME.fullmatch(seg) and (i == len(segs) - 1 or "." not in seg):
            continue                                    # a directory, or a file with an extension, named in Japanese
        if i == 0 and LEADING_WORDS.match(seg):
            seg = LEADING_WORDS.match(seg).group(1)
        if i == len(segs) - 1:
            if NON_ASCII.match(seg) and LEADING_WORDS.match(seg):
                seg = LEADING_WORDS.match(seg).group(1)
            if TRAILING_WORDS.match(seg):
                seg = TRAILING_WORDS.match(seg).group(1)
        if NON_ASCII.search(seg):
            return None
        segs[i] = seg
    return "/".join(segs)


def _file_key(path, roots):
    """A file an entry names, as the page shows it: relative to the project's root when it is inside it, with ~ for the
    home directory otherwise.  None for the root itself."""
    p = path.rstrip(".:")
    glued = GLUED_ABSOLUTE.match(p)
    p = _tidy(glued.group(1) if glued else p)
    if not p or NUMBER.search(p.rsplit("/", 1)[-1]):      # 1.05/2.10 is a pair of numbers, not a file
        return None
    if p.startswith("~"):
        p = os.path.expanduser(p)
    if os.path.isabs(p):
        p = os.path.normpath(p)
        for r in roots:
            if p == r:
                return None
            if p.startswith(r + "/"):
                return p[len(r) + 1:]
        home = os.path.expanduser("~")
        return "~" + p[len(home):] if p.startswith(home + "/") else p
    while p.startswith("./"):
        p = p[2:]
    return os.path.normpath(p) if p else None


def _project(m, name, p, v, today, cite=None):
    root, rd = p["root"], p["records"]
    excluded = {}

    def hidden(path):
        if path not in excluded:
            excluded[path] = m._excluded(path)
        return excluded[path]

    recs = [r for r in sources.project_records(name, root, v, rd) if not hidden(r["source"]["path"])]
    done = _done_prefixes(v)
    counts = {"decisions": 0, "rejections": 0, "constraints": 0, "log": 0, "incidents": 0, "attempts": 0, "todos": 0,
              "recent": 0}
    rows = []
    for r in recs:
        kind, title, text, path = r["kind"], r["title"], r["text"], r["source"]["path"]
        if kind == "todo":
            counts["todos"] += sum(1 for line in text.split("\n") if NUMBERED.match(line))
            continue
        if kind == "constraint":
            if not re.search(r":S\d+$", r["id"]):
                continue
            counts["constraints"] += 1
        if kind not in ("decision", "rejection", "constraint", "log", "incident", "attempt") or not r["date"]:
            continue
        e = {"k": kind, "d": r["date"]}
        # the files an entry names: paths with an extension (a directory or a DOI is not a file on the map)
        named = [x for x in sources.paths_in(title + "\n" + text)
                 if EXTENSION.search(os.path.basename(x)) and not DOI.match(x)]
        if kind in ("decision", "rejection", "constraint"):
            e["t"] = _clip(text, TITLE_MAX)
            if kind != "rejection":
                e["n"] = r["id"].rsplit(":", 1)[1]
            if kind == "decision":
                counts["decisions"] += r["status"] == "active"
            elif kind == "rejection":
                counts["rejections"] += 1
        elif kind == "attempt":
            outcome, file, what = sources.attempt(title)
            e.update(o=outcome, t=_clip(what, TITLE_MAX), x=_clip(file, EXCERPT_MAX))
            named = [file] + [x for x in named if x != file]
            counts["attempts"] += 1
        elif kind == "incident":
            e["k"] = "minor" if MINOR.match(title) else "incident"
            e["t"] = _clip(INCIDENT_PREFIX.sub("", title) or title, TITLE_MAX)
            e["x"] = _excerpt(text)
            counts["incidents"] += 1
        elif any(title.startswith(x) for x in done):
            first = next((line.strip() for line in text.split("\n") if line.strip()), "")
            n = NUMBERED.match(first)
            e.update(k="done", t=_clip(n.group(2) if n else first or title, TITLE_MAX))
            counts["log"] += 1
        else:
            e.update(t=_clip(title, TITLE_MAX), x=_excerpt(text))
            counts["log"] += 1
        if r["status"] not in ("active", "pending"):      # a pending decision says so in its own text
            e["s"] = r["status"]
        base = root if os.path.basename(path) == "AGENTS.md" else rd
        rel = os.path.relpath(path, base) if path.startswith(base.rstrip("/") + "/") else path
        e["src"] = "%s:%d" % (rel, r["source"]["line"])
        e["_named"] = named
        e["_cites"] = []
        for c in (cite.finditer(title + "\n" + text) if cite else ()):
            if c.group(1) != name and [c.group(1), c.group(2)] not in e["_cites"]:
                e["_cites"].append([c.group(1), c.group(2)])
        # LOG files hold the newest entry on top; DECISIONS.md adds new lines at the bottom
        e["_order"] = (r["date"], 0 if kind in ("decision", "rejection", "constraint") else 1,
                       r["source"]["line"] if kind in ("decision", "rejection", "constraint") else -r["source"]["line"])
        rows.append(e)
    rows.sort(key=lambda e: e["_order"], reverse=True)

    roots = sorted({os.path.normpath(root), os.path.realpath(root)}, key=len, reverse=True)
    files, weeks, xr = {}, [0] * WEEKS, []
    for i, e in enumerate(rows):
        xr.extend([i, other, "d", number] for other, number in e.pop("_cites"))
        days = (today - datetime.date.fromisoformat(e["d"])).days
        if 0 <= days < WEEKS * 7:
            weeks[WEEKS - 1 - days // 7] += 1
        counts["recent"] += 0 <= days < RECENT_DAYS
        group = e.get("o") or GROUP[e["k"]]
        for named in e.pop("_named"):
            key = _file_key(named, roots)
            if not key:
                continue
            f = files.setdefault(key, {"p": key, "dir": os.path.dirname(key), "name": os.path.basename(key), "e": [],
                                       "c": {}})
            if i not in f["e"]:
                f["e"].append(i)
                f["c"][group] = f["c"].get(group, 0) + 1
        del e["_order"]
    for f in files.values():
        c = f["c"]
        f["rank"] = (c.get("failed", 0) + c.get("partial", 0) + c.get("incident", 0)) * 100 + len(f["e"])
        f["hot"] = c.get("failed", 0) + c.get("incident", 0) >= HOT_FAILURES
    return {"name": name, "root": root, "counts": counts, "last": rows[0]["d"] if rows else "", "weeks": weeks,
            "entries": rows, "files": sorted(files.values(), key=lambda f: (-f["rank"], f["p"])), "xr": xr}


def _months(projects, today, v):
    keys = []
    y, mo = today.year, today.month
    for _ in range(MONTHS):
        keys.append((y, mo))
        y, mo = (y, mo - 1) if mo > 1 else (y - 1, 12)
    keys.reverse()
    counts = dict.fromkeys(keys, 0)
    for p in projects:
        for e in p["entries"]:
            k = (int(e["d"][:4]), int(e["d"][5:7]))
            if k in counts:
                counts[k] += 1
    return {"labels": [v.viz_months[mo - 1] for _, mo in keys], "values": [counts[k] for k in keys]}


def _band_axis(today, v):
    """[week index, month] where a month starts among the weekly cells of the activity band; a label within three
    cells of the next one is left out so that the two do not run into each other."""
    out, last = [], None
    for i in range(WEEKS):
        start = today - datetime.timedelta(days=(WEEKS - 1 - i) * 7 + 6)
        if start.month != last:
            if out and i - out[-1][0] < 3:
                out.pop()
            out.append([i, v.viz_months[start.month - 1]])
            last = start.month
    return out


# --- page -------------------------------------------------------------------------------------------

def json_for_script(value):
    """JSON for embedding inside an HTML <script> tag (from projectmem): "<", ">" and "&" are escaped as \\uXXXX so that
    text containing "</script>" cannot close the tag, and U+2028/U+2029 are escaped for JavaScript."""
    return (json.dumps(value, ensure_ascii=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def render(data):
    return (TEMPLATE.replace("{{LANG}}", data["language"])
            .replace("{{TITLE}}", html.escape(data["words"]["viz_page_title"]))
            .replace("{{DATA}}", json_for_script(data)))


TEMPLATE = r"""<!DOCTYPE html>
<!--
Written by research-mem visualize. The view of all projects and the timeline "spine" are adapted from projectmem's
visualization (https://github.com/riponcm/projectmem):

MIT License

Copyright (c) 2026 projectmem contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
-->
<html lang="{{LANG}}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<style>
/* VOICE  work: the record room of many research projects, read by the people who run them
   IDEA   a cross-reference index: each project's ledger, and the cords that tie one project's records to another's
   PICTURE the map: projects on a ring joined by the decisions they cite and the files they name; per month on the first view
   COLOUR white ground, steel panel, black ink for decisions, steel for log entries, alarm red only for incidents and failures
   TYPE   one sans (Inter Tight or Inter where installed, else the system sans with Japanese fallbacks), four sizes
   LAYOUT steel sidebar beside one column; map: ring beside its index, the file tree full width below; phone: stacked */
:root { color-scheme: light dark;
  --bg: light-dark(#ffffff, #14181b); --side: light-dark(#dfe4e8, #1c2125); --surface: light-dark(#ffffff, #181d20);
  --wash: light-dark(#f2f4f6, #1f2529); --line: light-dark(#d6dce1, #2c343a); --line2: light-dark(#b9c2c9, #3d464d);
  --ink: light-dark(#111518, #eceff1); --ink2: light-dark(#3c454d, #bcc5cb); --ink3: light-dark(#5f6a74, #929da6);
  --steel: light-dark(#8995a0, #7b8893); --red: light-dark(#d4231a, #ff5045); --salmon: light-dark(#ec8a7e, #ff9d92);
  --amber: light-dark(#b06f00, #e3a33a); --green: light-dark(#1c774b, #4cc28a); --gray: light-dark(#a4aeb6, #66717a);
  --font: "Inter Tight", "Inter", system-ui, -apple-system, "Segoe UI", "Hiragino Sans", "Hiragino Kaku Gothic ProN",
          "Noto Sans CJK JP", "Noto Sans JP", "Yu Gothic UI", Meiryo, sans-serif;
  --mono: ui-monospace, SFMono-Regular, "Cascadia Mono", Menlo, Consolas, "Noto Sans Mono CJK JP", monospace; }
:root[data-theme="light"] { color-scheme: light; }
:root[data-theme="dark"] { color-scheme: dark; }
* { box-sizing: border-box; min-width: 0; }
html { -webkit-text-size-adjust: 100%; }
body { margin: 0; background: var(--bg); color: var(--ink); font: 14px/1.55 var(--font); -webkit-font-smoothing: antialiased; overflow-x: clip; }
button, select, input { font: inherit; color: inherit; }
::selection { background: color-mix(in srgb, var(--red) 22%, transparent); }
:focus-visible { outline: 2px solid var(--ink); outline-offset: 2px; }
[hidden] { display: none !important; }
.mono { font-family: var(--mono); font-size: 12px; }
.sub { font-size: 13px; font-weight: 400; color: var(--ink3); }
.empty { font-size: 13px; color: var(--ink3); padding: 12px 0; }

/* sidebar */
.app { display: flex; min-height: 100vh; }
.side { position: sticky; top: 0; flex: 0 0 232px; height: 100vh; overflow-y: auto; background: var(--side); padding: 22px 14px 16px; display: flex; flex-direction: column; gap: 4px; }
.brand { display: flex; align-items: center; gap: 9px; font-size: 17px; font-weight: 650; letter-spacing: -.01em; padding: 0 8px 18px; }
.brand svg { width: 22px; height: 22px; flex: 0 0 22px; }
.nav { display: flex; align-items: center; gap: 10px; width: 100%; height: 38px; padding: 0 10px; border: 0; border-radius: 7px; background: transparent; color: var(--ink2); cursor: pointer; text-align: left; transition: background-color .15s, color .15s; }
.nav:hover { background: color-mix(in srgb, var(--ink) 7%, transparent); color: var(--ink); }
.nav[aria-current="page"] { background: var(--ink); color: var(--bg); font-weight: 600; }
.nic { width: 17px; height: 17px; flex: 0 0 17px; fill: none; stroke: currentColor; stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; }
.lbl { display: block; font-size: 12px; color: var(--ink3); margin: 20px 8px 6px; }
.pick { width: 100%; height: 38px; padding: 0 8px; border-radius: 7px; background: var(--surface); border: 1px solid var(--line2); }
.ws { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 1px; margin: 10px 0 0; background: var(--line2); border: 1px solid var(--line2); border-radius: 7px; overflow: hidden; }
.ws div { background: var(--side); padding: 8px 2px 7px; text-align: center; }
.ws dd { margin: 0; font-size: 17px; font-weight: 650; line-height: 1.2; font-variant-numeric: tabular-nums; }
.ws dt { font-size: 11px; color: var(--ink3); margin-top: 1px; }
.side-ft { margin-top: auto; padding: 16px 8px 0; font-size: 12px; line-height: 1.6; color: var(--ink3); overflow-wrap: anywhere; }
.side-ft .mono { font-size: 11px; color: var(--ink2); }

/* main column */
.main { flex: 1; padding: 28px clamp(16px, 3vw, 40px) 56px; max-width: 1360px; }
.vh { display: flex; justify-content: space-between; align-items: flex-end; gap: 16px 32px; flex-wrap: wrap; margin: 0 0 22px; padding-bottom: 18px; border-bottom: 1px solid var(--ink); }
.vh h1 { font-size: clamp(22px, 2.4vw, 30px); line-height: 1.15; letter-spacing: -.02em; font-weight: 650; margin: 0; text-wrap: balance; overflow-wrap: anywhere; }
.vh .sub { margin: 6px 0 0; }
.figs { display: flex; flex-wrap: wrap; gap: 6px 28px; margin: 0; }
.figs div { display: flex; flex-direction: column-reverse; }
.figs dt { font-size: 12px; color: var(--ink3); white-space: nowrap; }
.figs dd { margin: 0; font-size: 24px; font-weight: 650; line-height: 1.1; letter-spacing: -.01em; font-variant-numeric: tabular-nums; white-space: nowrap; }
.figs dd small { font-size: 12px; font-weight: 500; color: var(--ink3); margin-left: 6px; letter-spacing: 0; }
.figs .alarm dd { color: var(--red); }
.blk { margin: 0 0 28px; }
.bh { display: flex; align-items: baseline; gap: 4px 10px; flex-wrap: wrap; font-size: 15px; font-weight: 650; margin: 0 0 10px; }
.row2 { display: grid; grid-template-columns: minmax(0, 1.7fr) minmax(0, 1fr); gap: 32px; }
.scroll { overflow-x: auto; }

/* all projects */
.months { position: relative; height: 190px; }
.months svg { position: absolute; inset: 0; width: 100%; height: 100%; }
.ax { font-size: 11.5px; fill: var(--ink3); font-variant-numeric: tabular-nums; }
.grid-l { stroke: var(--line); stroke-width: 1; }
.hbar { display: grid; grid-template-columns: minmax(0, 9.5em) minmax(0, 1fr) 2.6em; align-items: center; gap: 10px; height: 27px; color: inherit; text-decoration: none; }
.hbar:hover .hname { text-decoration: underline; }
.hname { font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.htrack { height: 9px; }
.hfill { display: block; height: 9px; background: var(--ink); }
.hn { font-size: 12.5px; text-align: right; font-variant-numeric: tabular-nums; color: var(--ink2); }
.brow { display: grid; grid-template-columns: minmax(0, 10em) minmax(0, 1fr) 6.5em; align-items: center; gap: 12px; height: 22px; color: inherit; text-decoration: none; }
.brow:hover .bname { color: var(--ink); text-decoration: underline; }
.bname { font-size: 12.5px; text-align: right; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: var(--ink2); }
.btrack { display: flex; gap: 2px; height: 15px; }
.bcell { flex: 1; background: var(--wash); }
.bwhen { font-size: 12px; color: var(--ink3); white-space: nowrap; }
.baxis { position: relative; height: 18px; margin: 4px calc(6.5em + 12px) 0 calc(10em + 12px); font-size: 11.5px; color: var(--ink3); }
.baxis span { position: absolute; top: 0; white-space: nowrap; }
.ptab { width: 100%; border-collapse: collapse; font-size: 13px; }
.ptab th { font-size: 12px; font-weight: 500; color: var(--ink3); text-align: left; padding: 6px 10px; border-bottom: 1px solid var(--ink); white-space: nowrap; }
.ptab td { padding: 9px 10px; border-bottom: 1px solid var(--line); vertical-align: top; }
.ptab .n { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.ptab tbody tr { cursor: pointer; transition: background-color .15s; }
.ptab tbody tr:hover { background: var(--wash); }
.ptab .pn a { font-weight: 600; color: inherit; text-decoration: none; overflow-wrap: anywhere; }
.ptab .when { white-space: nowrap; color: var(--ink2); }
.ptab .last { color: var(--ink2); min-width: 18em; }
.ptab .last span { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; }
.ptab .alarm { color: var(--red); font-weight: 600; }
.kd { color: var(--ink); font-weight: 500; }

/* timeline */
.tools { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 18px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.fchip { display: inline-flex; align-items: center; gap: 6px; height: 30px; padding: 0 12px; border-radius: 15px; border: 1px solid var(--line2); background: var(--surface); color: var(--ink2); font-size: 12.5px; cursor: pointer; transition: background-color .15s, border-color .15s; }
.fchip:hover { border-color: var(--ink); }
.fchip[aria-pressed="true"] { background: var(--wash); border-color: var(--ink); color: var(--ink); font-weight: 600; }
.fchip .n { color: var(--ink3); font-weight: 400; font-variant-numeric: tabular-nums; }
.dot { width: 8px; height: 8px; border-radius: 50%; background: var(--c, var(--gray)); flex: 0 0 8px; }
.seg { display: inline-flex; border: 1px solid var(--line2); border-radius: 7px; overflow: hidden; }
.seg button { height: 30px; padding: 0 14px; border: 0; background: var(--surface); color: var(--ink2); font-size: 12.5px; cursor: pointer; }
.seg button + button { border-left: 1px solid var(--line2); }
.seg button[aria-pressed="true"] { background: var(--ink); color: var(--bg); font-weight: 600; }
.tsp-colhead { display: grid; grid-template-columns: 1fr 1fr; max-width: 1040px; margin: 0 auto 4px; font-size: 12px; font-weight: 500; color: var(--ink3); text-align: center; }
.tsp-wrap { position: relative; max-width: 1040px; margin: 0 auto; }
.tsp-spine { position: absolute; left: 50%; top: 0; bottom: 0; width: 1px; background: var(--line2); }
.tsp-day { position: relative; text-align: center; margin: 26px 0 12px; z-index: 2; }
.tsp-day b { display: inline-block; background: var(--ink); color: var(--bg); font-size: 12px; font-weight: 600; padding: 3px 12px; border-radius: 4px; font-variant-numeric: tabular-nums; }
.tsp-gap { position: relative; text-align: center; margin: 8px 0; z-index: 2; }
.tsp-gap span { display: inline-block; background: var(--bg); color: var(--ink3); font-size: 12px; padding: 2px 10px; border: 1px dashed var(--line2); border-radius: 4px; }
.tsp-row { position: relative; display: flex; margin: 10px 0; }
.tsp-row.L { justify-content: flex-start; }
.tsp-row.R { justify-content: flex-end; }
.tsp-dot { position: absolute; left: 50%; top: 19px; width: 11px; height: 11px; border-radius: 50%; transform: translate(-50%, -50%); background: var(--c); box-shadow: 0 0 0 3px var(--bg); z-index: 3; }
.tsp-tick { position: absolute; top: 19px; height: 1px; width: 5%; background: var(--line2); }
.tsp-row.L .tsp-tick { right: 50%; }
.tsp-row.R .tsp-tick { left: 50%; }
.tsp-card { width: 45%; background: var(--surface); border: 1px solid var(--line); border-radius: 6px; padding: 9px 13px; }
.tsp-k { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; font-size: 12px; font-weight: 600; color: var(--ink2); }
.tsp-k .src { font-family: var(--mono); font-size: 11px; font-weight: 400; color: var(--ink3); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tsp-s { font-size: 13.5px; line-height: 1.55; margin-top: 3px; overflow-wrap: anywhere; }
.tsp-x { font-size: 12.5px; line-height: 1.5; margin-top: 3px; color: var(--ink2); overflow-wrap: anywhere; }
.old .tsp-s, .old .tl-sum { color: var(--ink3); }
.st { font-weight: 400; color: var(--ink3); }
.tl-group { max-width: 1040px; margin: 0 auto 18px; }
.tl-date { display: flex; justify-content: space-between; font-size: 12px; font-weight: 600; color: var(--ink2); padding: 8px 0 6px; border-bottom: 1px solid var(--ink); }
.tl-item { display: grid; grid-template-columns: 11em minmax(0, 1fr); gap: 12px; padding: 8px 0; border-bottom: 1px solid var(--line); }
.tl-badge { display: flex; align-items: baseline; gap: 6px; font-size: 12px; color: var(--ink2); }
.tl-badge .dot { transform: translateY(-1px); }
.tl-sum { font-size: 13.5px; overflow-wrap: anywhere; }
.tl-meta { font-family: var(--mono); font-size: 11px; color: var(--ink3); margin-top: 2px; overflow-wrap: anywhere; }

/* map: ring of projects and its index */
.mapgrid { display: grid; grid-template-columns: minmax(0, 1.55fr) minmax(0, 1fr); gap: 28px; margin-bottom: 32px; }
.net { position: relative; height: clamp(400px, 46vw, 600px); }
.net svg { position: absolute; inset: 0; width: 100%; height: 100%; touch-action: manipulation; }
.net text { paint-order: stroke; stroke: var(--bg); stroke-width: 4px; stroke-linejoin: round; }
.ln { fill: none; stroke: var(--steel); stroke-linecap: round; stroke-opacity: .55; transition: stroke-opacity .15s, stroke .15s; }
.lhit { fill: none; stroke: transparent; stroke-width: 14px; cursor: pointer; }
.nd { cursor: pointer; }
.nd circle { fill: var(--bg); stroke: var(--ink); stroke-width: 2; transition: fill .15s; }
.nd.lone circle { stroke: var(--gray); stroke-dasharray: 2 2; }
.nd text { font-size: 12.5px; fill: var(--ink2); transition: opacity .15s; }
.nd.hub text { font-size: 14px; font-weight: 650; fill: var(--ink); }
.nd:focus-visible { outline: none; }
.nd:focus-visible circle { stroke-width: 3.5; }
svg.focus .ln { stroke-opacity: .1; }
svg.focus .ln.on { stroke: var(--ink); stroke-opacity: .9; }
svg.focus .nd text { opacity: .35; }
svg.focus .nd.on text { opacity: 1; fill: var(--ink); font-weight: 600; }
svg.focus .nd.sel circle { fill: var(--ink); }
.info { min-height: 0; max-height: clamp(400px, 46vw, 600px); overflow-y: auto; padding-right: 4px; }
.info h3 { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; font-size: 15px; font-weight: 650; margin: 0 0 8px; }
.info h3 + .sub { margin: -4px 0 10px; }
.lbtn { height: 28px; padding: 0 10px; border: 1px solid var(--line2); border-radius: 6px; background: var(--surface); font-size: 12px; cursor: pointer; white-space: nowrap; }
.lbtn:hover { border-color: var(--ink); }
.lrow { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 2px 12px; width: 100%; padding: 8px 6px; border: 0; border-bottom: 1px solid var(--line); background: transparent; text-align: left; cursor: pointer; }
.lrow:hover { background: var(--wash); }
.lrow b { font-weight: 600; overflow-wrap: anywhere; }
.lrow .n { font-size: 12px; color: var(--ink3); font-variant-numeric: tabular-nums; white-space: nowrap; }
.lrow .bar { grid-column: 1 / -1; height: 4px; background: var(--wash); }
.lrow .bar i { display: block; height: 4px; background: var(--ink); }
.nb { border-bottom: 1px solid var(--line); }
.nb summary { display: grid; grid-template-columns: 14px minmax(0, 1fr) auto; align-items: baseline; gap: 8px; padding: 8px 4px; cursor: pointer; list-style: none; }
.nb summary::-webkit-details-marker { display: none; }
.nb summary:hover { background: var(--wash); }
.nb summary::before { content: ""; width: 7px; height: 7px; border-right: 1.5px solid var(--ink3); border-bottom: 1.5px solid var(--ink3); transform: translateY(-2px) rotate(-45deg); transition: transform .15s; }
.nb[open] summary::before { transform: translateY(-4px) rotate(45deg); }
.nb summary b { font-weight: 600; overflow-wrap: anywhere; }
.dir { font-size: 12px; color: var(--ink3); white-space: nowrap; font-variant-numeric: tabular-nums; text-align: right; }
.ev { padding: 0 4px 10px 26px; }
.evh { font-size: 12px; font-weight: 600; color: var(--ink2); margin: 6px 0 2px; }
.evr { padding: 5px 0; border-top: 1px solid var(--line); font-size: 12.5px; }
.evr .k { display: flex; align-items: baseline; gap: 6px; font-size: 11.5px; color: var(--ink3); }
.evr .k .dot { transform: translateY(-1px); }
.evr .t { overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.ref { font-family: var(--mono); font-size: 11px; color: var(--ink2); background: var(--wash); padding: 0 4px; border-radius: 3px; overflow-wrap: anywhere; }
.shl { margin-top: 22px; }
.shr { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 12px; padding: 6px 4px; border-bottom: 1px solid var(--line); font-size: 12.5px; }
.shr .ref { background: none; padding: 0; }
.shr .n { font-size: 12px; color: var(--ink3); white-space: nowrap; }

/* map: file tree */
.tree-h { display: flex; justify-content: space-between; align-items: flex-end; gap: 10px 20px; flex-wrap: wrap; margin-bottom: 8px; }
.tree-h .bh { margin: 0; }
.ttools { display: flex; gap: 8px; flex-wrap: wrap; }
.tq { width: 15em; height: 32px; padding: 0 10px; border: 1px solid var(--line2); border-radius: 6px; background: var(--surface); font-size: 16px; }
.tree, .tree ul { list-style: none; margin: 0; padding: 0; }
.tree { border-top: 1px solid var(--ink); }
.tree ul { margin-left: 14px; padding-left: 10px; border-left: 1px solid var(--line2); }
.tr { display: grid; grid-template-columns: 18px minmax(0, 1fr) auto; align-items: center; gap: 6px; min-height: 34px; padding: 3px 6px 3px 2px; border-bottom: 1px solid var(--line); cursor: pointer; }
.tr:hover { background: var(--wash); }
.tw { width: 18px; height: 18px; display: grid; place-items: center; }
.tw::before { content: ""; width: 6px; height: 6px; border-right: 1.5px solid var(--ink2); border-bottom: 1.5px solid var(--ink2); transform: rotate(-45deg); transition: transform .15s; }
[aria-expanded="true"] > .tr .tw::before { transform: translateY(-2px) rotate(45deg); }
.leaf .tw::before { content: none; }
.tn { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; overflow-wrap: anywhere; }
.tn b { font-weight: 600; }
.tn .fi { font-family: var(--mono); font-size: 12.5px; }
.tn .dn { font-family: var(--mono); font-size: 12.5px; color: var(--ink2); }
.tn .hot { color: var(--red); font-weight: 600; }
.tag { font-size: 11px; color: var(--ink2); border: 1px solid var(--line2); border-radius: 3px; padding: 0 5px; white-space: nowrap; }
.tc { display: grid; grid-template-columns: 3.6em 3.6em 3.6em 5.4em; align-items: center; font-size: 12px; color: var(--ink2); font-variant-numeric: tabular-nums; white-space: nowrap; }
.tc span { display: inline-flex; align-items: center; justify-content: flex-end; gap: 4px; }
.tc .tot { color: var(--ink3); }
.rec { display: grid; grid-template-columns: 8.5em minmax(0, 1fr); gap: 2px 12px; padding: 7px 6px 7px 26px; border-bottom: 1px solid var(--line); font-size: 12.5px; }
.rec .k { display: flex; align-items: baseline; gap: 6px; color: var(--ink2); font-size: 12px; }
.rec .k .dot { transform: translateY(-1px); }
.rec .t { overflow-wrap: anywhere; }
.rec .m { grid-column: 2; font-family: var(--mono); font-size: 11px; color: var(--ink3); overflow-wrap: anywhere; }
.more { padding: 6px 6px 6px 26px; font-size: 12px; color: var(--ink3); border-bottom: 1px solid var(--line); }

@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
@media (max-width: 1100px) { .mapgrid, .row2 { grid-template-columns: minmax(0, 1fr); } .info { max-height: none; } }
@media (max-width: 860px) {
  .app { flex-direction: column; }
  .side { position: static; height: auto; flex: none; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 4px 6px; padding: 14px max(16px, env(safe-area-inset-right, 0px)) 14px max(16px, env(safe-area-inset-left, 0px)); }
  .brand, .pick, .ws, .lbl { grid-column: 1 / -1; }
  .brand { padding: 0 0 6px; }
  .lbl { margin: 8px 0 2px; }
  .side-ft { display: none; }
  .nav { justify-content: center; padding: 0 6px; }
  .nav .nic { display: none; }
  .main { padding: 20px max(16px, env(safe-area-inset-right, 0px)) 40px max(16px, env(safe-area-inset-left, 0px)); }
  .brow { grid-template-columns: minmax(0, 6em) minmax(0, 1fr) 5em; gap: 8px; }
  .baxis { margin: 4px calc(5em + 8px) 0 calc(6em + 8px); }
  .tsp-colhead { display: none; }
  .tsp-spine, .tsp-dot { left: 6px; }
  .tsp-row.L, .tsp-row.R { justify-content: flex-end; }
  .tsp-card { width: calc(100% - 24px); }
  .tsp-tick { display: none; }
  .tl-item, .rec { grid-template-columns: minmax(0, 1fr); gap: 2px; }
  .rec .m { grid-column: 1; }
  .net { height: 470px; }
  .ptab thead { display: none; }
  .ptab tr { display: grid; grid-template-columns: minmax(0, 1fr) auto; padding: 8px 0; border-bottom: 1px solid var(--line); }
  .ptab td { border: 0; padding: 2px 4px; }
  .ptab td.n { display: none; }
  .ptab td.cnts { display: block; grid-column: 1 / -1; }
  .ptab .last { min-width: 0; grid-column: 1 / -1; }
  .tc { grid-template-columns: 2.8em 2.8em 4.4em; font-size: 11.5px; }
  .tc .k3 { display: none; }
}
@media (min-width: 861px) { .ptab td.cnts { display: none; } }
</style>
</head>
<body>
<div class="app">
  <aside class="side">
    <div class="brand"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="6" r="2.6" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="19" cy="6" r="2.6" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="12" cy="18.5" r="2.6" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M7.4 7.3 10.6 16M16.6 7.3 13.4 16M7.6 6h8.8" fill="none" stroke="var(--red)" stroke-width="1.8" stroke-linecap="round"/></svg>research-mem</div>
    <button class="nav" data-view="projects"><svg class="nic" viewBox="0 0 24 24"><path d="M4 5h16M4 12h16M4 19h16"/><path d="M9 3v4M15 10v4M7 17v4"/></svg><span></span></button>
    <button class="nav" data-view="timeline"><svg class="nic" viewBox="0 0 24 24"><path d="M12 3v18"/><circle cx="12" cy="7" r="2"/><circle cx="12" cy="16" r="2"/><path d="M14 7h6M4 16h6"/></svg><span></span></button>
    <button class="nav" data-view="files"><svg class="nic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><circle cx="12" cy="4" r="1.6"/><circle cx="19" cy="15" r="1.6"/><circle cx="5" cy="15" r="1.6"/><path d="M12 5.6 18 13.6M6.5 15h11"/></svg><span></span></button>
    <label class="lbl" id="lbl-project" for="pick"></label>
    <select class="pick" id="pick"></select>
    <dl class="ws" id="ws"></dl>
    <div class="side-ft" id="side-ft"></div>
  </aside>
  <main class="main">
    <section id="v-projects" hidden>
      <header class="vh"><div><h1 id="p-title"></h1><p class="sub" id="p-sub"></p></div><dl class="figs" id="p-figs"></dl></header>
      <div class="row2">
        <section class="blk"><h2 class="bh"><span id="m-title"></span><span class="sub" id="m-sub"></span></h2><div class="months" id="months-box"><svg id="months" role="img"></svg></div></section>
        <section class="blk"><h2 class="bh" id="t-title"></h2><div id="todos"></div></section>
      </div>
      <section class="blk"><h2 class="bh"><span id="b-title"></span><span class="sub" id="b-sub"></span></h2><div id="band"></div><div class="baxis" id="baxis"></div></section>
      <section class="blk"><h2 class="bh"><span id="c-title"></span><span class="sub" id="c-sub"></span></h2><div class="scroll"><table class="ptab" id="ptab"></table></div></section>
    </section>
    <section id="v-timeline" hidden>
      <header class="vh"><div><h1 id="tl-title"></h1><p class="sub" id="tl-sub"></p></div><dl class="figs" id="tl-figs"></dl></header>
      <div class="tools"><div class="chips" id="tl-chips"></div><div class="seg" id="tl-mode"></div></div>
      <div id="tl-spine"><div class="tsp-colhead"><span id="col-l"></span><span id="col-r"></span></div><div class="tsp-wrap"><div class="tsp-spine"></div><div id="tsp-body"></div></div></div>
      <div id="tl-list" hidden></div>
    </section>
    <section id="v-files" hidden>
      <header class="vh"><div><h1 id="f-title"></h1><p class="sub" id="f-sub"></p></div><dl class="figs" id="f-figs"></dl></header>
      <div class="mapgrid">
        <div class="net" id="net"><svg id="netsvg" role="group"></svg></div>
        <div class="info" id="info" aria-live="polite"></div>
      </div>
      <section class="blk">
        <div class="tree-h"><h2 class="bh"><span id="tr-title"></span><span class="sub" id="tr-sub"></span></h2>
          <div class="ttools"><input class="tq" id="tr-q" type="search" autocomplete="off"><button class="lbtn" id="tr-open"></button><button class="lbtn" id="tr-close"></button></div></div>
        <ul class="tree" id="tree" role="tree"></ul>
      </section>
    </section>
  </main>
</div>
<script>
(function () {
"use strict";
var D = {{DATA}};
var T = D.words, P = D.projects;
var BY = {};
P.forEach(function (p) { BY[p.name] = p; });
var KIND_ORDER = ["decision", "rejection", "constraint", "log", "done", "incident", "attempt"];
var COLOR = { decision: "var(--ink)", constraint: "var(--ink)", rejection: "var(--gray)", log: "var(--steel)", done: "var(--green)",
              incident: "var(--red)", minor: "var(--salmon)", failed: "var(--red)", partial: "var(--amber)", worked: "var(--green)" };
var SIDE = { incident: "L", minor: "L", attempt: "L" };
var state = { view: D.start.view, project: D.start.project, kinds: null, mode: "spine", sel: D.start.project, pair: null, hover: null, open: {}, q: "" };

function $(id) { return document.getElementById(id); }
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
  });
}
function num(n) { return Number(n).toLocaleString(D.locale); }
/* fmt(key, args...): %d and %s in order; a count format "one|many" picks by the first number */
function fmt(key) {
  var args = [].slice.call(arguments, 1), s = T[key], i = 0, bar = s.indexOf("|");
  if (bar >= 0) s = args[0] === 1 ? s.slice(0, bar) : s.slice(bar + 1);
  return s.replace(/%[ds]/g, function (m) { var v = args[i++]; return m === "%d" ? num(v) : String(v); });
}
function dayNum(s) { var p = s.split("-"); return Date.UTC(+p[0], +p[1] - 1, +p[2]) / 864e5; }
var TODAY = dayNum(D.today);
function ago(s) {
  if (!s) return "";
  var n = TODAY - dayNum(s);
  if (n <= 0) return T.viz_today;
  if (n === 1) return T.viz_yesterday;
  if (n < 60) return fmt("viz_days_ago", n);
  return fmt("viz_months_ago", Math.round(n / 30));
}
function dayLabel(s) {
  return new Date(dayNum(s) * 864e5).toLocaleDateString(D.locale, { weekday: "short", year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });
}
function color(e) { return COLOR[e.k === "attempt" ? e.o : e.k] || "var(--gray)"; }
function kindLabel(e) {
  if (e.k === "attempt") return fmt("viz_attempt_label", T.outcomes[e.o] || e.o);
  return T["viz_kind_" + e.k] + (e.n ? " " + e.n : "");
}
function statusLabel(e) { return e.s ? ' <span class="st">' + esc(T.status[e.s] || e.s) + "</span>" : ""; }
function group(e) { return e.k === "minor" ? "incident" : e.k; }
function textW(s, size) {
  var w = 0;
  for (var i = 0; i < s.length; i++) w += s.charCodeAt(i) > 0x2e7f ? size : size * 0.6;
  return w;
}
function clipEnd(s, size, max) {
  if (textW(s, size) <= max) return s;
  while (s.length > 1 && textW(s + "…", size) > max) s = s.slice(0, -1);
  return s + "…";
}
function figs(list) {
  return list.map(function (f) {
    return '<div' + (f[3] ? ' class="alarm"' : "") + "><dt>" + esc(f[0]) + "</dt><dd>" + num(f[1]) + (f[2] ? "<small>" + esc(f[2]) + "</small>" : "") + "</dd></div>";
  }).join("");
}
function entryRow(e, cls, extra) {
  return '<div class="' + cls + (e.s ? " old" : "") + '"><div class="k"><span class="dot" style="--c:' + color(e) + '"></span><span>' + esc(kindLabel(e)) + statusLabel(e) +
    "</span></div><div class=\"t\">" + esc(e.t) + (extra || "") + '</div><div class="m">' + esc(e.d + "  " + e.src) + "</div></div>";
}

/* ---- shell ---- */
$("lbl-project").textContent = T.viz_project;
var NAV = { projects: T.viz_nav_projects, timeline: T.viz_nav_timeline, files: T.viz_nav_files };
document.querySelectorAll(".nav").forEach(function (b) {
  b.querySelector("span").textContent = NAV[b.dataset.view];
  b.addEventListener("click", function () { go(b.dataset.view, state.project); });
});
var pick = $("pick");
pick.innerHTML = P.map(function (p) { return '<option value="' + esc(p.name) + '">' + esc(p.name) + "</option>"; }).join("");
pick.addEventListener("change", function () { go(state.view === "projects" ? "timeline" : state.view, pick.value); });
$("side-ft").innerHTML = esc(fmt("viz_generated", D.today)) + '<br><span class="mono">' + esc(D.config) + '</span><br><span class="mono">$ research-mem visualize</span>';

function go(view, project) {
  var h = "#" + view + (view !== "projects" && project ? "/" + encodeURIComponent(project) : "");
  if (location.hash !== h) location.hash = h; else show(view, project);
}
function fromHash() {
  var m = /^#(projects|timeline|files)(?:\/(.+))?$/.exec(location.hash);
  if (!m) return show(state.view, state.project);
  var name = m[2] ? decodeURIComponent(m[2]) : state.project;
  show(m[1], BY[name] ? name : state.project);
}
window.addEventListener("hashchange", fromHash);

function show(view, project) {
  if (project !== state.project) { state.kinds = null; state.sel = project; state.pair = null; }
  state.view = view; state.project = project;
  document.querySelectorAll(".nav").forEach(function (b) {
    if (b.dataset.view === view) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  ["projects", "timeline", "files"].forEach(function (v) { $("v-" + v).hidden = v !== view; });
  pick.value = project;
  var p = BY[project];
  $("ws").innerHTML = p ? [[p.counts.decisions, T.viz_ws_decisions], [p.counts.log, T.viz_ws_log], [p.counts.incidents, T.viz_ws_incidents]]
    .map(function (x) { return "<div><dd>" + num(x[0]) + "</dd><dt>" + esc(x[1]) + "</dt></div>"; }).join("") : "";
  if (view === "projects") renderProjects();
  else if (view === "timeline") renderTimeline(p);
  else renderMap();
  window.scrollTo(0, 0);
}

/* ---- all projects (after projectmem's global dashboard) ---- */
var projectsDone = false;
function renderProjects() {
  if (projectsDone) { drawMonths(); return; }
  projectsDone = true;
  var sum = function (k) { return P.reduce(function (a, p) { return a + p.counts[k]; }, 0); };
  var recent = function (kinds) {
    return P.reduce(function (a, p) {
      return a + p.entries.filter(function (e) { return kinds.indexOf(group(e)) >= 0 && !e.s && TODAY - dayNum(e.d) < 30; }).length;
    }, 0);
  };
  var last = P.reduce(function (a, p) { return p.last > a ? p.last : a; }, "");
  var active = P.filter(function (p) { return p.counts.recent > 0; }).length;
  $("p-title").textContent = fmt("viz_projects_title", sum("recent"), active);
  $("p-sub").textContent = fmt("viz_projects_sub", P.length, last || "-");
  var plus = function (n) { return n ? fmt("viz_plus30", n) : ""; };
  $("p-figs").innerHTML = figs([
    [T.viz_stat_decisions, sum("decisions"), plus(recent(["decision"]))],
    [T.viz_stat_constraints, sum("constraints"), plus(recent(["constraint"]))],
    [T.viz_stat_log, sum("log"), plus(recent(["log", "done"]))],
    [T.viz_stat_incidents, sum("incidents"), plus(recent(["incident"])), true],
    [T.viz_stat_todos, sum("todos"), ""]
  ]);
  $("m-title").textContent = T.viz_months_title;
  $("m-sub").textContent = T.viz_months_sub;
  drawMonths();
  $("t-title").textContent = T.viz_todos_title;
  var withTodos = P.filter(function (p) { return p.counts.todos > 0; }).sort(function (a, b) { return b.counts.todos - a.counts.todos || (a.name < b.name ? -1 : 1); }).slice(0, 7);
  var tmax = withTodos.length ? withTodos[0].counts.todos : 1;
  $("todos").innerHTML = withTodos.length ? withTodos.map(function (p) {
    return '<a class="hbar" href="#timeline/' + encodeURIComponent(p.name) + '" title="' + esc(p.name) + '"><span class="hname">' + esc(p.name) +
      '</span><span class="htrack"><span class="hfill" style="width:' + Math.max(3, p.counts.todos / tmax * 100).toFixed(1) + '%"></span></span><span class="hn">' + num(p.counts.todos) + "</span></a>";
  }).join("") : '<div class="empty">' + esc(T.viz_todos_none) + "</div>";
  $("b-title").textContent = T.viz_band_title;
  $("b-sub").textContent = T.viz_band_sub;
  var byLast = function (a, b) { return a.last < b.last ? 1 : a.last > b.last ? -1 : (a.name < b.name ? -1 : 1); };
  var rows = P.filter(function (p) { return p.weeks.some(function (v) { return v; }); }).sort(byLast);
  $("band").innerHTML = rows.map(function (p) {
    var mx = Math.max.apply(null, p.weeks.concat([1]));
    var cells = p.weeks.map(function (v) {
      var a = v ? Math.round(18 + 82 * v / mx) : 0;
      return '<span class="bcell" title="' + esc(fmt("viz_n_entries", v)) + '"' + (v ? ' style="background:color-mix(in srgb,var(--ink) ' + a + '%,var(--wash))"' : "") + "></span>";
    }).join("");
    return '<a class="brow" href="#timeline/' + encodeURIComponent(p.name) + '"><span class="bname">' + esc(p.name) + '</span><span class="btrack">' + cells +
      '</span><span class="bwhen">' + esc(ago(p.last)) + "</span></a>";
  }).join("") || '<div class="empty">' + esc(T.viz_no_entries) + "</div>";
  var W = P.length ? P[0].weeks.length : 32;
  $("baxis").innerHTML = rows.length ? D.band_axis.map(function (x) {
    return '<span style="left:' + (x[0] / W * 100).toFixed(2) + '%">' + esc(x[1]) + "</span>";
  }).join("") : "";
  $("c-title").textContent = T.viz_cards_title;
  $("c-sub").textContent = T.viz_cards_sub;
  var head = [T.viz_project, T.viz_th_updated, T.viz_ws_decisions, T.viz_ws_log, T.viz_ws_incidents, T.viz_stat_todos, T.viz_th_latest];
  $("ptab").innerHTML = "<thead><tr>" + head.map(function (h, i) { return "<th" + (i > 1 && i < 6 ? ' class="n"' : "") + ">" + esc(h) + "</th>"; }).join("") + "</tr></thead><tbody>" +
    P.slice().sort(byLast).map(function (p) {
      var c = p.counts, e = p.entries[0];
      var cnts = [fmt("viz_n_decisions", c.decisions), fmt("viz_n_log", c.log), fmt("viz_n_incidents", c.incidents)].concat(c.todos ? [fmt("viz_n_todos", c.todos)] : []).join("  ");
      return '<tr data-p="' + esc(p.name) + '"><td class="pn"><a href="#timeline/' + encodeURIComponent(p.name) + '" title="' + esc(p.root) + '">' + esc(p.name).replace(/([_-])/g, "$1<wbr>") +
        '</a></td><td class="when">' + esc(ago(p.last)) + '</td><td class="n">' + num(c.decisions) + '</td><td class="n">' + num(c.log) + '</td><td class="n' + (c.incidents ? " alarm" : "") + '">' + num(c.incidents) +
        '</td><td class="n">' + (c.todos ? num(c.todos) : "") + '</td><td class="cnts sub">' + esc(cnts) + '</td><td class="last"><span>' + (e ? '<span class="kd">' + esc(kindLabel(e)) + "</span> " + esc(e.t) : esc(T.viz_no_entries)) + "</span></td></tr>";
    }).join("") + "</tbody>";
  $("ptab").querySelectorAll("tbody tr").forEach(function (tr) {
    tr.addEventListener("click", function (ev) { if (ev.target.tagName !== "A") go("timeline", tr.dataset.p); });
  });
}

function drawMonths() {
  var svg = $("months"), box = $("months-box"), lab = D.months.labels, val = D.months.values;
  var mx = Math.max.apply(null, val.concat([1]));
  var step = Math.pow(10, Math.floor(Math.log10(mx)));
  var top = Math.ceil(mx / step) * step;
  if (top / step > 5) { step *= 2; top = Math.ceil(mx / step) * step; }
  var W = Math.max(260, box.clientWidth || 600), H = Math.max(150, box.clientHeight || 190);
  var L = 12 + textW(num(top), 11.5), R = 16 + textW(num(val[val.length - 1]), 12), TOP = 14, B = 24;
  var X = function (i) { return L + i / Math.max(1, val.length - 1) * (W - L - R); };
  var Y = function (v) { return TOP + (1 - v / top) * (H - TOP - B); };
  var out = [];
  for (var g = 0; g <= top; g += step) {
    out.push('<line class="grid-l" x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(g) + '" y2="' + Y(g) + '"/>');
    out.push('<text class="ax" x="' + (L - 8) + '" y="' + (Y(g) + 4) + '" text-anchor="end">' + num(g) + "</text>");
  }
  var pts = val.map(function (v, i) { return X(i) + "," + Y(v); });
  out.push('<path d="M' + X(0) + "," + Y(0) + " L" + pts.join(" L") + " L" + X(val.length - 1) + "," + Y(0) + ' Z" fill="var(--ink)" fill-opacity=".07"/>');
  out.push('<polyline points="' + pts.join(" ") + '" fill="none" stroke="var(--ink)" stroke-width="2" stroke-linejoin="round"/>');
  var skip = W < 420 ? 2 : 1;
  val.forEach(function (v, i) {
    var lastPt = i === val.length - 1;
    out.push('<circle cx="' + X(i) + '" cy="' + Y(v) + '" r="' + (lastPt ? 4.5 : 2.8) + '" fill="' + (lastPt ? "var(--ink)" : "var(--bg)") +
      '" stroke="var(--ink)" stroke-width="1.8"><title>' + esc(lab[i] + ": " + fmt("viz_n_entries", v)) + "</title></circle>");
    if ((val.length - 1 - i) % skip === 0) out.push('<text class="ax" x="' + X(i) + '" y="' + (H - 6) + '" text-anchor="middle">' + esc(lab[i]) + "</text>");
  });
  var lv = val[val.length - 1];
  out.push('<text class="ax" x="' + (X(val.length - 1) + 9) + '" y="' + (Y(lv) + 4) + '" style="fill:var(--ink);font-weight:600;font-size:12px">' + num(lv) + "</text>");
  svg.setAttribute("viewBox", "0 0 " + W + " " + H);
  svg.setAttribute("aria-label", T.viz_months_title);
  svg.innerHTML = out.join("");
}

/* ---- timeline (after projectmem's "spine") ---- */
function renderTimeline(p) {
  $("tl-title").textContent = p ? p.name : "";
  var es = p ? p.entries : [];
  $("tl-sub").textContent = es.length ? fmt("viz_timeline_sub", es.length, es[es.length - 1].d, es[0].d) : T.viz_no_entries;
  $("tl-figs").innerHTML = p ? figs([[T.viz_ws_decisions, p.counts.decisions, ""], [T.viz_ws_log, p.counts.log, ""], [T.viz_ws_incidents, p.counts.incidents, "", true]]) : "";
  var counts = {};
  es.forEach(function (e) { counts[group(e)] = (counts[group(e)] || 0) + 1; });
  var present = KIND_ORDER.filter(function (k) { return counts[k]; });
  if (!state.kinds) state.kinds = present.slice();
  var all = state.kinds.length === present.length;
  var chip = function (k, label, n, on, c) {
    return '<button class="fchip" data-k="' + k + '" aria-pressed="' + on + '">' + (c ? '<span class="dot" style="--c:' + c + '"></span>' : "") +
      esc(label) + (n != null ? ' <span class="n">' + num(n) + "</span>" : "") + "</button>";
  };
  $("tl-chips").innerHTML = chip("*", T.viz_all, es.length, all, null) + present.map(function (k) {
    var c = k === "attempt" ? "var(--amber)" : COLOR[k];
    return chip(k, T["viz_kind_" + k], counts[k], state.kinds.indexOf(k) >= 0, c);
  }).join("");
  $("tl-chips").querySelectorAll(".fchip").forEach(function (b) {
    b.addEventListener("click", function () {
      var k = b.dataset.k;
      if (k === "*") state.kinds = all ? [] : present.slice();
      else if (state.kinds.indexOf(k) >= 0) state.kinds = state.kinds.filter(function (x) { return x !== k; });
      else state.kinds = state.kinds.concat([k]);
      renderTimeline(p);
    });
  });
  $("tl-mode").innerHTML = ["spine", "list"].map(function (m) {
    return '<button data-m="' + m + '" aria-pressed="' + (state.mode === m) + '">' + esc(T["viz_" + m]) + "</button>";
  }).join("");
  $("tl-mode").querySelectorAll("button").forEach(function (b) {
    b.addEventListener("click", function () { state.mode = b.dataset.m; renderTimeline(p); });
  });
  var shown = es.filter(function (e) { return state.kinds.indexOf(group(e)) >= 0; });
  $("tl-spine").hidden = state.mode !== "spine";
  $("tl-list").hidden = state.mode !== "list";
  $("col-l").textContent = T.viz_col_problems;
  $("col-r").textContent = T.viz_col_work;
  if (state.mode === "spine") renderSpine(shown); else renderList(shown);
}

function renderSpine(es) {
  var html = [], lastDay = null;
  es.forEach(function (e) {
    if (e.d !== lastDay) {
      if (lastDay && dayNum(lastDay) - dayNum(e.d) > 7) html.push('<div class="tsp-gap"><span>' + esc(fmt("viz_gap", dayNum(lastDay) - dayNum(e.d) - 1)) + "</span></div>");
      html.push('<div class="tsp-day"><b>' + esc(dayLabel(e.d)) + "</b></div>");
      lastDay = e.d;
    }
    var side = SIDE[e.k] || "R";
    html.push('<div class="tsp-row ' + side + (e.s ? " old" : "") + '"><div class="tsp-tick"></div><div class="tsp-dot" style="--c:' + color(e) + '"></div>' +
      '<div class="tsp-card"><div class="tsp-k"><span>' + esc(kindLabel(e)) + statusLabel(e) + '</span><span class="src" title="' + esc(e.src) + '">' + esc(e.src) + "</span></div>" +
      '<div class="tsp-s">' + esc(e.t) + "</div>" + (e.x ? '<div class="tsp-x' + (e.k === "attempt" ? " mono" : "") + '">' + esc(e.x) + "</div>" : "") + "</div></div>");
  });
  $("tsp-body").innerHTML = html.join("") || '<div class="empty" style="text-align:center;padding:48px 0">' + esc(T.viz_no_entries) + "</div>";
}

function renderList(es) {
  var groups = [], cur = null;
  es.forEach(function (e) { if (!cur || cur.d !== e.d) { cur = { d: e.d, es: [] }; groups.push(cur); } cur.es.push(e); });
  $("tl-list").innerHTML = groups.map(function (g) {
    return '<div class="tl-group"><div class="tl-date"><span>' + esc(dayLabel(g.d)) + "</span><span>" + esc(fmt("viz_n_entries", g.es.length)) + "</span></div>" +
      g.es.map(function (e) {
        return '<div class="tl-item' + (e.s ? " old" : "") + '"><div class="tl-badge"><span class="dot" style="--c:' + color(e) + '"></span><span>' + esc(kindLabel(e)) + statusLabel(e) +
          '</span></div><div><div class="tl-sum">' + esc(e.t) + '</div><div class="tl-meta">' + esc(e.src + (e.x && e.k === "attempt" ? "  " + e.x : "")) + "</div></div></div>";
      }).join("") + "</div>";
  }).join("") || '<div class="empty" style="text-align:center;padding:48px 0">' + esc(T.viz_no_entries) + "</div>";
}

/* ---- map: the projects joined by the decisions they cite and the files they name ---- */
var LINKS = (function () {
  var m = {};
  (D.links || []).forEach(function (l) {
    if (!BY[l[0]] || !BY[l[1]]) return;
    var a = l[0] < l[1] ? l[0] : l[1], b = a === l[0] ? l[1] : l[0], k = a + "\n" + b;
    var x = m[k] || (m[k] = { a: a, b: b, d: 0, f: 0 });
    x.d += l[2]; x.f += l[3];
  });
  return Object.keys(m).map(function (k) { var x = m[k]; x.w = x.d + x.f; return x; })
    .sort(function (x, y) { return y.w - x.w || (x.a + x.b < y.a + y.b ? -1 : 1); });
})();
var DEG = {}, NB = {};
P.forEach(function (p) { DEG[p.name] = 0; NB[p.name] = 0; });
LINKS.forEach(function (l) { DEG[l.a] += l.w; DEG[l.b] += l.w; NB[l.a]++; NB[l.b]++; });
function pairW(a, b) {
  for (var i = 0; i < LINKS.length; i++) { var l = LINKS[i]; if ((l.a === a && l.b === b) || (l.a === b && l.b === a)) return l.w; }
  return 0;
}
/* the most linked project goes to the middle when it is tied to at least half of the others; the rest sit on a ring,
   each next to the one it shares the most references with */
var RING = (function () {
  var names = P.map(function (p) { return p.name; });
  var hub = null, best = names.slice().sort(function (a, b) { return NB[b] - NB[a] || DEG[b] - DEG[a] || (a < b ? -1 : 1); })[0];
  if (best && NB[best] >= Math.max(3, (names.length - 1) / 2)) hub = best;
  var left = names.filter(function (n) { return n !== hub; }), order = [];
  var byDeg = function (a, b) { return DEG[b] - DEG[a] || (a < b ? -1 : 1); };
  while (left.length) {
    var last = order[order.length - 1], next = null, bw = 0;
    if (last) left.forEach(function (n) { var w = pairW(last, n); if (w > bw || (w === bw && w > 0 && byDeg(n, next) < 0)) { bw = w; next = n; } });
    if (!next) next = left.slice().sort(byDeg)[0];
    order.push(next);
    left.splice(left.indexOf(next), 1);
  }
  return { hub: hub, order: order };
})();
var POS = {};
function drawNet() {
  var box = $("net"), svg = $("netsvg"), W = box.clientWidth || 700, H = box.clientHeight || 500;
  var small = W < 520, fs = small ? 11.5 : 12.5;
  var maxE = Math.max.apply(null, P.map(function (p) { return p.entries.length; }).concat([1]));
  var longest = Math.max.apply(null, RING.order.map(function (n) { return textW(n, fs); }).concat([40]));
  var lab = Math.min(longest + 14, W * (small ? 0.2 : 0.24));
  var cx = W / 2, cy = H / 2, rx = Math.max(60, W / 2 - lab - 18), ry = Math.max(60, H / 2 - 30);
  var n = RING.order.length;
  POS = {};
  RING.order.forEach(function (name, i) {
    var a = -Math.PI / 2 + 2 * Math.PI * i / Math.max(1, n);
    POS[name] = { x: cx + rx * Math.cos(a), y: cy + ry * Math.sin(a), a: a };
  });
  if (RING.hub) POS[RING.hub] = { x: cx, y: cy, a: null };
  var rad = function (name) { return 4.5 + 10 * Math.sqrt(BY[name].entries.length / maxE); };
  var maxW = LINKS.length ? LINKS[0].w : 1, out = [];
  LINKS.forEach(function (l, i) {
    var s = POS[l.a], t = POS[l.b], d;
    if (s.a === null || t.a === null) d = "M" + s.x.toFixed(1) + "," + s.y.toFixed(1) + " L" + t.x.toFixed(1) + "," + t.y.toFixed(1);
    else {
      var mx = (s.x + t.x) / 2, my = (s.y + t.y) / 2, qx = mx + (cx - mx) * 0.6, qy = my + (cy - my) * 0.6;
      d = "M" + s.x.toFixed(1) + "," + s.y.toFixed(1) + " Q" + qx.toFixed(1) + "," + qy.toFixed(1) + " " + t.x.toFixed(1) + "," + t.y.toFixed(1);
    }
    var sw = (1 + 6 * Math.sqrt(l.w / maxW)).toFixed(1);
    out.push('<path class="ln" data-l="' + i + '" d="' + d + '" stroke-width="' + sw + '"/><path class="lhit" data-l="' + i + '" d="' + d + '"><title>' +
      esc(l.a + " – " + l.b + "  " + fmt("viz_cites_n", l.d) + "  " + fmt("viz_filerefs_n", l.f)) + "</title></path>");
  });
  P.forEach(function (p) {
    var q = POS[p.name], r = rad(p.name), lx, ly, anchor;
    if (q.a === null) { lx = q.x; ly = q.y + r + 17; anchor = "middle"; }
    else {
      var c = Math.cos(q.a), s = Math.sin(q.a);
      lx = q.x + c * (r + 7); ly = q.y + s * (r + 7) + 4.5;
      anchor = c > 0.08 ? "start" : c < -0.08 ? "end" : "middle";
      if (anchor === "middle") ly += s > 0 ? 9 : -5;
    }
    var label = clipEnd(p.name, fs, q.a === null ? W * 0.5 : lab);
    out.push('<g class="nd' + (q.a === null ? " hub" : "") + (NB[p.name] ? "" : " lone") + '" data-p="' + esc(p.name) + '" tabindex="0" role="button" aria-label="' + esc(p.name) + '">' +
      "<title>" + esc(p.name + "  " + fmt("viz_n_entries", p.entries.length)) + '</title><circle cx="' + q.x.toFixed(1) + '" cy="' + q.y.toFixed(1) + '" r="' + r.toFixed(1) + '"/>' +
      '<text x="' + lx.toFixed(1) + '" y="' + ly.toFixed(1) + '" text-anchor="' + anchor + '">' + esc(label) + "</text></g>");
  });
  svg.setAttribute("viewBox", "0 0 " + W + " " + H);
  svg.setAttribute("aria-label", T.viz_map_sub);
  svg.innerHTML = out.join("");
  paintNet();
}
function paintNet() {
  var svg = $("netsvg"), focus = state.hover || state.sel, pair = state.pair;
  var on = {}, lines = {};
  if (pair) { on[pair[0]] = on[pair[1]] = 1; }
  else if (focus) {
    on[focus] = 1;
    LINKS.forEach(function (l) { if (l.a === focus || l.b === focus) { on[l.a] = on[l.b] = 1; } });
  }
  LINKS.forEach(function (l, i) {
    lines[i] = pair ? (l.a === pair[0] && l.b === pair[1]) || (l.a === pair[1] && l.b === pair[0]) : focus && (l.a === focus || l.b === focus);
  });
  svg.classList.toggle("focus", !!(pair || focus));
  svg.querySelectorAll(".ln").forEach(function (e) { e.classList.toggle("on", !!lines[e.dataset.l]); });
  svg.querySelectorAll(".nd").forEach(function (g) {
    var nm = g.dataset.p;
    g.classList.toggle("on", !!on[nm]);
    g.classList.toggle("sel", nm === state.sel || (pair && on[nm]));
  });
}
function netEvents() {
  var svg = $("netsvg");
  svg.addEventListener("click", function (ev) {
    var g = ev.target.closest(".nd"), l = ev.target.closest(".lhit");
    if (g) { state.sel = g.dataset.p; state.pair = null; }
    else if (l) { var x = LINKS[+l.dataset.l]; state.pair = [x.a, x.b]; state.sel = null; }
    else { state.sel = null; state.pair = null; }
    paintNet(); renderInfo();
  });
  svg.addEventListener("keydown", function (ev) {
    var g = ev.target.closest(".nd");
    if (g && (ev.key === "Enter" || ev.key === " ")) { ev.preventDefault(); state.sel = g.dataset.p; state.pair = null; paintNet(); renderInfo(); }
  });
  svg.addEventListener("mouseover", function (ev) {
    var g = ev.target.closest(".nd");
    var h = g ? g.dataset.p : null;
    if (h !== state.hover && !state.pair) { state.hover = h; paintNet(); }
  });
  svg.addEventListener("mouseleave", function () { if (state.hover) { state.hover = null; paintNet(); } });
}

function refsOf(a, b) {
  /* a's entries that cite b's decisions or name b's files: [[entry, ["D12", "path"...]], ...] newest first */
  var p = BY[a], by = {}, order = [];
  (p.xr || []).forEach(function (x) {
    if (x[1] !== b) return;
    if (!by[x[0]]) { by[x[0]] = []; order.push(x[0]); }
    if (by[x[0]].indexOf(x[3]) < 0) by[x[0]].push(x[3]);
  });
  return order.map(function (i) { return [p.entries[i], by[i]]; });
}
function evidence(a, b, cap) {
  var rows = refsOf(a, b);
  if (!rows.length) return "";
  var shown = rows.slice(0, cap || 12);
  return '<div class="evh">' + esc(a + " → " + b) + "</div>" + shown.map(function (r) {
    var e = r[0], refs = r[1].map(function (x) { return '<span class="ref">' + esc(x) + "</span>"; }).join(" ");
    return '<div class="evr"><div class="k"><span class="dot" style="--c:' + color(e) + '"></span>' + esc(e.d + "  " + kindLabel(e)) + "</div>" +
      '<div class="t">' + esc(e.t) + "</div><div>" + refs + "</div></div>";
  }).join("") + (rows.length > shown.length ? '<div class="evr sub">' + esc(fmt("viz_more", rows.length - shown.length)) + "</div>" : "");
}
function counts(l) {
  return [l.d ? fmt("viz_cites_n", l.d) : "", l.f ? fmt("viz_filerefs_n", l.f) : ""].filter(Boolean).join("  ");
}
function renderInfo() {
  var box = $("info"), html = [];
  if (state.pair) {
    var a = state.pair[0], b = state.pair[1];
    html.push("<h3><span>" + esc(a + " – " + b) + '</span><button class="lbtn" data-act="clear">' + esc(T.viz_clear) + "</button></h3>");
    var lk = LINKS.filter(function (l) { return l.a === a && l.b === b; })[0] || { d: 0, f: 0 };
    html.push('<p class="sub">' + esc(counts(lk)) + "</p>");
    html.push('<div class="ev" style="padding-left:0">' + evidence(a, b, 30) + evidence(b, a, 30) + "</div>");
  } else if (state.sel) {
    var s = state.sel, mine = LINKS.filter(function (l) { return l.a === s || l.b === s; });
    html.push("<h3><span>" + esc(fmt("viz_links_of", s)) + '</span><button class="lbtn" data-act="clear">' + esc(T.viz_clear) + "</button></h3>");
    html.push('<p class="sub">' + esc(mine.length ? fmt("viz_dir_key", s, s) : T.viz_no_links) + '</p><p><button class="lbtn" data-act="tree" data-p="' + esc(s) + '">' + esc(T.viz_open_tree) + "</button></p>");
    mine.forEach(function (l) {
      var o = l.a === s ? l.b : l.a, out = refsOf(s, o).length, inn = refsOf(o, s).length;
      html.push('<details class="nb"><summary><b>' + esc(o) + '</b><span class="dir">' + (out ? "→ " + num(out) : "") + (out && inn ? "  " : "") + (inn ? "← " + num(inn) : "") +
        '</span></summary><div class="ev">' + evidence(s, o) + evidence(o, s) + "</div></details>");
    });
    var sh = (D.shared || []).filter(function (x) { return x.by.indexOf(s) >= 0; });
    if (sh.length) html.push('<div class="shl"><h3>' + esc(T.viz_shared_title) + "</h3>" + sh.slice(0, 12).map(function (x) {
      return '<div class="shr"><span class="ref" title="' + esc(x.p) + '">' + esc(x.p) + '</span><span class="n" title="' + esc(x.by.join(", ")) + '">' + esc(fmt("viz_in_projects", x.by.length)) + "</span></div>";
    }).join("") + "</div>");
  } else {
    var maxW = LINKS.length ? LINKS[0].w : 1;
    html.push("<h3>" + esc(T.viz_links_top) + "</h3>");
    html.push(LINKS.length ? LINKS.slice(0, 14).map(function (l, i) {
      return '<button class="lrow" data-l="' + i + '"><b>' + esc(l.a + " – " + l.b) + '</b><span class="n">' + esc(counts(l)) + '</span><span class="bar"><i style="width:' +
        Math.max(2, l.w / maxW * 100).toFixed(1) + '%"></i></span></button>';
    }).join("") : '<div class="empty">' + esc(T.viz_map_none) + "</div>");
    if ((D.shared || []).length) html.push('<div class="shl"><h3>' + esc(T.viz_shared_title) + "</h3>" + D.shared.slice(0, 10).map(function (x) {
      return '<div class="shr"><span class="ref" title="' + esc(x.p) + '">' + esc(x.p) + '</span><span class="n" title="' + esc(x.by.join(", ")) + '">' + esc(fmt("viz_in_projects", x.by.length)) + "</span></div>";
    }).join("") + "</div>");
  }
  box.innerHTML = html.join("");
}
$("info").addEventListener("click", function (ev) {
  var b = ev.target.closest("button");
  if (!b) return;
  if (b.dataset.act === "clear") { state.sel = null; state.pair = null; }
  else if (b.dataset.act === "tree") { openInTree(b.dataset.p); return; }
  else if (b.dataset.l != null) { var x = LINKS[+b.dataset.l]; state.pair = [x.a, x.b]; state.sel = null; }
  paintNet(); renderInfo();
});

/* ---- map: the files the records name, as a tree that opens and closes ---- */
var OTHER = "\u0001other", OUT = "\u0001out";
function treeOf(p, match) {
  var root = { kids: {}, files: [], key: p.name, name: p.name, proj: p };
  p.files.forEach(function (f, fi) {
    var path = f.o ? f.op : f.p;
    if (match && (path + " " + f.p).toLowerCase().indexOf(match) < 0) return;
    var segs = f.o ? [OTHER, f.o].concat(f.op.split("/")) : /^[\/~]/.test(f.p) ? [OUT].concat(f.p.replace(/^\//, "").split("/")) : f.p.split("/");
    var node = root;
    for (var i = 0; i < segs.length - 1; i++) {
      var k = segs[i];
      node = node.kids[k] || (node.kids[k] = { kids: {}, files: [], key: node.key + "/" + k, name: k, proj: p });
    }
    node.files.push({ f: f, fi: fi, key: root.key + "//" + f.p, proj: p });
  });
  (function agg(n) {
    var es = {}, c = { d: 0, l: 0, i: 0, a: 0 };
    n.kidList = Object.keys(n.kids).map(function (k) { return n.kids[k]; });
    n.kidList.forEach(function (k) { agg(k); Object.keys(k.es).forEach(function (x) { es[x] = 1; }); ["d", "l", "i", "a"].forEach(function (x) { c[x] += k.c[x]; }); });
    n.files.forEach(function (x) {
      x.f.e.forEach(function (i) { es[i] = 1; });
      var fc = x.f.c;
      x.c = { d: fc.decision || 0, l: fc.log || 0, i: fc.incident || 0, a: (fc.failed || 0) + (fc.partial || 0) + (fc.worked || 0) };
      x.n = x.f.e.length;
      ["d", "l", "i", "a"].forEach(function (k) { c[k] += x.c[k]; });
    });
    n.es = es; n.n = Object.keys(es).length; n.c = c;
    var special = function (k) { return k.name === OUT || k.name === OTHER ? 1 : 0; };
    n.kidList.sort(function (a, b) { return special(a) - special(b) || b.n - a.n || (a.name < b.name ? -1 : 1); });
    n.files.sort(function (a, b) { return b.n - a.n || (a.f.name < b.f.name ? -1 : 1); });
    /* a directory with one directory in it and no file shows as one row: a/b */
    n.kidList = n.kidList.map(function (k) {
      while (k.kidList.length === 1 && !k.files.length && k.name !== OUT && k.name !== OTHER && k.kidList[0].name !== OUT) {
        var only = k.kidList[0];
        k = { kids: only.kids, kidList: only.kidList, files: only.files, key: only.key, name: k.name + "/" + only.name, proj: p, es: only.es, n: only.n, c: only.c };
      }
      return k;
    });
  })(root);
  return root;
}
var TREES = {}, NODES = {}, nodeSeq = 0;
function cnts(c, n) {
  var cell = function (v, key, col, cls) {
    return '<span' + (cls ? ' class="' + cls + '"' : "") + (v ? ' title="' + esc(fmt(key, v)) + '"><i class="dot" style="--c:' + col + '"></i>' + num(v) : ">") + "</span>";
  };
  return '<span class="tc">' + cell(c.d, "viz_chip_decision", "var(--ink)") + cell(c.l, "viz_chip_log", "var(--steel)", "k3") +
    cell(c.i, "viz_chip_incident", "var(--red)") + '<span class="tot">' + esc(fmt("viz_n_entries", n)) + "</span></span>";
}
function li(node, kind, label, open, leaf) {
  var id = "n" + (nodeSeq++);
  NODES[id] = { node: node, kind: kind };
  return '<li role="treeitem" data-id="' + id + '"' + (leaf ? ' class="leaf"' : ' aria-expanded="' + !!open + '"') + '><div class="tr"><span class="tw"></span>' + label +
    cnts(node.c, node.n) + "</div>" + (open && !leaf ? "<ul role=\"group\">" + kidsHtml(node, kind) + "</ul>" : "") + "</li>";
}
function isOpen(key, file) { return state.q && !file ? true : !!state.open[key]; }
function dirLabel(k) {
  if (k.name === OTHER) return '<span class="tn"><b>' + esc(T.viz_other_projects) + "</b></span>";
  if (k.name === OUT) return '<span class="tn"><b>' + esc(T.viz_outside) + "</b></span>";
  return '<span class="tn"><span class="dn">' + esc(k.name) + "/</span></span>";
}
function kidsHtml(node, kind) {
  if (kind === "file") {
    var x = node, p = x.proj, es = x.f.e.map(function (i) { return p.entries[i]; });
    var cap = 40, shown = es.slice(0, cap);
    return shown.map(function (e) { return "<li>" + entryRow(e, "rec") + "</li>"; }).join("") +
      (es.length > cap ? '<li class="more">' + esc(fmt("viz_more", es.length - cap)) + "</li>" : "");
  }
  var html = node.kidList.map(function (k) { return li(k, "dir", dirLabel(k), isOpen(k.key), false); });
  html = html.concat(node.files.map(function (x) {
    var f = x.f, tags = "";
    if (f.sh && f.sh.length) tags += '<span class="tag" title="' + esc(f.sh.join(", ")) + '">' + esc(fmt("viz_in_projects", f.sh.length + 1)) + "</span>";
    var label = '<span class="tn" title="' + esc(f.p) + '"><span class="fi' + (f.hot ? " hot" : "") + '">' + esc(f.name) + "</span>" + tags + "</span>";
    return li(x, "file", label, isOpen(x.key, true), false);
  }));
  return html.join("");
}
function renderTree() {
  NODES = {}; nodeSeq = 0;
  var q = state.q.trim().toLowerCase(), html = [];
  P.forEach(function (p) {
    var t = q ? treeOf(p, q) : (TREES[p.name] || (TREES[p.name] = treeOf(p)));
    if (q && !t.n && !t.files.length && !t.kidList.length) return;
    var label = '<span class="tn"><b>' + esc(p.name) + '</b><span class="sub">' + esc(fmt("viz_n_files", p.files.length)) + "</span></span>";
    html.push(li(t, "proj", label, isOpen(t.key), !p.files.length));
  });
  $("tree").innerHTML = html.join("") || '<li class="empty">' + esc(q ? T.viz_no_match : T.viz_no_files) + "</li>";
}
$("tree").addEventListener("click", function (ev) {
  var row = ev.target.closest(".tr");
  if (!row || ev.target.closest("a")) return;
  var item = row.parentNode, meta = NODES[item.dataset.id];
  if (!meta || item.classList.contains("leaf")) return;
  var open = item.getAttribute("aria-expanded") !== "true";
  state.open[meta.node.key] = open;
  item.setAttribute("aria-expanded", open);
  var ul = item.querySelector(":scope > ul");
  if (open && !ul) { item.insertAdjacentHTML("beforeend", '<ul role="group">' + kidsHtml(meta.node, meta.kind) + "</ul>"); }
  else if (!open && ul) ul.remove();
});
function openInTree(name) {
  state.q = ""; $("tr-q").value = "";
  state.open[name] = true;
  renderTree();
  var target = null;
  $("tree").querySelectorAll(":scope > li").forEach(function (x) { if (NODES[x.dataset.id] && NODES[x.dataset.id].node.key === name) target = x; });
  if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
}
var qTimer;
$("tr-q").addEventListener("input", function () {
  clearTimeout(qTimer);
  qTimer = setTimeout(function () { state.q = $("tr-q").value; renderTree(); }, 160);
});
$("tr-open").addEventListener("click", function () {
  P.forEach(function (p) {
    var t = TREES[p.name] || (TREES[p.name] = treeOf(p));
    (function walk(n) { state.open[n.key] = true; n.kidList.forEach(walk); })(t);
  });
  renderTree();
});
$("tr-close").addEventListener("click", function () { state.open = {}; renderTree(); });

var mapReady = false;
function renderMap() {
  var linked = P.filter(function (p) { return NB[p.name]; }).length;
  var total = LINKS.reduce(function (a, l) { return a + l.w; }, 0);
  $("f-title").textContent = LINKS.length ? fmt("viz_map_title", linked, total) : T.viz_map_none;
  $("f-sub").textContent = T.viz_map_sub;
  $("f-figs").innerHTML = figs([
    [T.viz_cites, LINKS.reduce(function (a, l) { return a + l.d; }, 0), ""],
    [T.viz_filerefs, LINKS.reduce(function (a, l) { return a + l.f; }, 0), ""],
    [T.viz_shared_title, (D.shared || []).length, ""]
  ]);
  $("tr-title").textContent = T.viz_tree_title;
  $("tr-sub").textContent = T.viz_tree_sub;
  $("tr-q").placeholder = T.viz_filter;
  $("tr-q").setAttribute("aria-label", T.viz_filter);
  $("tr-open").textContent = T.viz_open_all;
  $("tr-close").textContent = T.viz_close_all;
  if (!mapReady) {
    mapReady = true;
    netEvents();
    new ResizeObserver(function () { if (state.view === "files") drawNet(); }).observe($("net"));
  }
  if (state.sel) state.open[state.sel] = true;
  drawNet();
  renderInfo();
  renderTree();
}

var resizeTimer;
window.addEventListener("resize", function () {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(function () { if (state.view === "projects") drawMonths(); }, 120);
});

fromHash();
})();
</script>
</body>
</html>
"""
