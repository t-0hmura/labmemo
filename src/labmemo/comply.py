"""How often agents took a scene's required step before its operation, counted by replaying recorded sessions
(`labmemo eval --scenes`, mem-tree D113). The hook's tests measure what it shows; this measures what the agent did
next, one number per scene row that a release can be compared on."""

import glob
import json
import os
import re
import time

from . import fulltext, spaces
from .hook import Hook, operation_texts

DEFAULT_DAYS = 7
EXAMPLES = 3
PATTERN_WIDTH = 40
TEXT_WIDTH = 80
# The lines worth parsing: tool calls, compactions and a Codex rollout's first line (it holds the working directory).
WANTED = re.compile(rb'"type": ?"(?:tool_use|function_call|custom_tool_call|local_shell_call|compacted|session_meta)"'
                    rb'|"subtype": ?"compact_boundary"')
CODEX_SHELL = ("exec_command", "shell", "shell_command", "local_shell", "container.exec")
CODE_CALL = re.compile(r"\btools\.([A-Za-z_$][\w$]*)\s*\(")      # a tool call in the JavaScript of Codex's exec tool
JS_KEY = re.compile(r"\s*(?:([A-Za-z_$][\w$]*)|\"([^\"\\]*)\"|'([^'\\]*)')\s*:\s*")
JS_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


# --- the transcripts -------------------------------------------------------------------------------------

def session_files(m, codex=False, days=DEFAULT_DAYS, now=None):
    """The transcripts modified in the last ``days`` days, newest first: Claude Code's projects/*/*.jsonl and the
    subagent transcripts under projects/*/<session>/subagents/, or Codex's sessions/**/*.jsonl. A copy of a log under
    the same name (made for resuming elsewhere) counts once."""
    since = (now or time.time()) - days * 86400
    patterns = [("sessions", "**", "*.jsonl")] if codex else \
        [("projects", "*", "*.jsonl"), ("projects", "*", "*", "subagents", "**", "*.jsonl")]
    found = []
    for d in fulltext.session_dirs(m, codex):
        for p in patterns:
            for f in glob.glob(os.path.join(glob.escape(d), *p), recursive=True):
                try:
                    mtime = os.path.getmtime(f)
                except OSError:
                    continue
                if mtime >= since:
                    found.append((mtime, f))
    found.sort(key=lambda x: (-x[0], x[1]))
    out, seen = [], set()
    for _, f in found:
        if os.path.basename(f) not in seen:
            seen.add(os.path.basename(f))
            out.append(f)
    return out


def _js_string(js, i):
    """The value of the JavaScript string literal that starts at js[i] (a quote, an apostrophe or a backtick), and the
    index after it. Escapes are decoded; a template's ${...} stays as written."""
    quote, out, i = js[i], [], i + 1
    while i < len(js):
        c = js[i]
        if c == quote:
            i += 1
            break
        if c == "\\" and i + 1 < len(js):
            e = js[i + 1]
            digits = js[i + 2:i + 4] if e == "x" else js[i + 2:i + 6] if e == "u" else ""
            if digits and re.fullmatch(r"[0-9a-fA-F]{%d}" % (2 if e == "x" else 4), digits):
                out.append(chr(int(digits, 16)))
                i += 2 + len(digits)
                continue
            out.append("" if e == "\n" else JS_ESCAPES.get(e, e))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out).encode("utf-16", "surrogatepass").decode("utf-16", "replace"), i


def _value_end(js, i):
    """The index of the "," or the closing bracket that ends the JavaScript value starting at js[i]."""
    depth = 0
    while i < len(js):
        c = js[i]
        if c in "\"'`":
            i = _js_string(js, i)[1]
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if not depth:
                return i
            depth -= 1
        elif c == "," and not depth:
            return i
        i += 1
    return i


def _js_object(js, i):
    """{key: string} of the string values of the object literal that starts at js[i] ("{"); other values are left out."""
    out, i = {}, i + 1
    while True:
        k = JS_KEY.match(js, i)
        if not k:
            return out
        key, i = next(g for g in k.groups() if g is not None), k.end()
        if js[i:i + 1] in ("\"", "'", "`"):
            out[key], i = _js_string(js, i)
        i = _value_end(js, i)
        if js[i:i + 1] != ",":
            return out
        i += 1


def code_calls(js):
    """(tool name, input) of each tools.<name>(...) call in the JavaScript of a Codex exec call, in the order written:
    a string argument (apply_patch's patch) as it is, an object argument ({cmd: "..."}) as its string values."""
    if not isinstance(js, str):
        return
    for c in CODE_CALL.finditer(js):
        name, i = c.group(1), c.end()
        while js[i:i + 1].isspace():
            i += 1
        if js[i:i + 1] in ("\"", "'", "`"):
            yield name, _js_string(js, i)[0]
        elif js[i:i + 1] == "{":
            yield name, _js_object(js, i)
        else:
            yield name, {}


def calls(d):
    """(tool name, input) of each tool call in one transcript line, named as the hook sees it: Claude Code's tool_use
    blocks; Codex's function, custom and local shell calls (its shell tools as exec_command, apply_patch with the patch,
    and the tool calls inside the JavaScript of its exec tool)."""
    if d.get("type") == "assistant":
        for c in (d.get("message") or {}).get("content") or []:
            if isinstance(c, dict) and c.get("type") == "tool_use":
                yield str(c.get("name") or ""), c.get("input")
        return
    pl = d.get("payload")
    if d.get("type") != "response_item" or not isinstance(pl, dict):
        return
    kind, name = pl.get("type"), str(pl.get("name") or "")
    if kind == "local_shell_call":
        yield "exec_command", {"command": (pl.get("action") or {}).get("command")}
    elif kind == "function_call":
        try:
            args = json.loads(pl.get("arguments") or "{}")
        except (TypeError, ValueError):
            args = {}
        yield "exec_command" if name in CODEX_SHELL else name, args
    elif kind == "custom_tool_call" and name == "exec":
        yield from code_calls(pl.get("input"))
    elif kind == "custom_tool_call":
        yield name, pl.get("input")


def _compaction(d):
    return d.get("type") == "compacted" or d.get("type") == "system" and d.get("subtype") == "compact_boundary"


def replay(path, rows, keep=EXAMPLES):
    """Replay one transcript against the scene rows: (per row [operations, complied, [(line, text) of up to ``keep``
    operations without the step]], the working directory). The file is one context and a compaction starts a new one.
    An operation complies when the row's step came earlier in its context ("context") or since the row's previous
    operation there ("each"); a call that is both takes the step first."""
    counts = [[0, 0, []] for _ in rows]
    done, cwd = [False] * len(rows), ""
    with open(path, "rb") as f:
        for number, line in enumerate(f, 1):
            if not WANTED.search(line):
                continue
            try:
                d = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            meta = d.get("payload") if d.get("type") == "session_meta" else None
            cwd = cwd or str(d.get("cwd") or (meta.get("cwd") if isinstance(meta, dict) else "") or "")
            if _compaction(d):
                done = [False] * len(rows)
                continue
            for name, t in calls(d):
                texts = operation_texts(name, t, cwd)
                text = texts[0]
                for i, s in enumerate(rows):
                    done[i] = done[i] or bool(s["_step"].search(text))
                    if not all(s["_op"].search(x) for x in texts):
                        continue
                    c = counts[i]
                    c[0] += 1
                    if done[i]:
                        c[1] += 1
                    elif len(c[2]) < keep:
                        c[2].append((number, text))
                    if s["step_mode"] == "each":
                        done[i] = False
    return counts, cwd


# --- the report ------------------------------------------------------------------------------------------

def _cut(text, width):
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[:width - 1] + "…"


def evaluate(m, files=None, codex=False, days=DEFAULT_DAYS, examples=EXAMPLES):
    """([one dict per scene row that has both an operation and a step: "scene", "operation" (its pattern), "step",
    "mode", "operations", "complied", "share" (percent, None without operations), "sessions" (transcripts with an
    operation), "examples" (up to ``examples`` {"file", "line", "text"} of operations without the step)], the number
    of transcripts read, [problems]). The transcripts are ``files``, else those of the last ``days`` days; a transcript
    or a working directory that the configuration hides is skipped."""
    rows = [s for s in Hook(m, "codex" if codex else "claude").scenes if s.get("_op") and s.get("_step")]
    out = [{"scene": s["name"], "operation": s["_op"].pattern, "step": s["_step"].pattern, "mode": s["step_mode"],
            "operations": 0, "complied": 0, "share": None, "sessions": 0, "examples": []} for s in rows]
    if not rows:
        return out, 0, []
    hidden, read, problems = fulltext._Hidden(m), 0, []
    for path in files or session_files(m, codex, days):
        if hidden(path):
            continue
        try:
            counts, cwd = replay(path, rows, examples)
        except OSError as e:
            problems.append(str(e))
            continue
        if cwd and hidden.dir(cwd) or not spaces.holds(m, cwd):
            continue
        read += 1
        for o, (ops, ok, bad) in zip(out, counts):
            o["operations"] += ops
            o["complied"] += ok
            o["sessions"] += bool(ops)
            o["examples"] += [{"file": path, "line": n, "text": _cut(t, TEXT_WIDTH)}
                              for n, t in bad[:max(0, examples - len(o["examples"]))]]
    for o in out:
        o["share"] = round(100.0 * o["complied"] / o["operations"], 1) if o["operations"] else None
    return out, read, problems


def lines(rows, read, words):
    """The report as text: a header, one line per row with its examples under it, and the transcripts read."""
    if not rows:
        return [words.comply_none]
    out = [words.comply_head]
    for r in rows:
        share = "-" if r["share"] is None else "%.1f%%" % r["share"]
        out.append("\t".join([r["scene"], _cut(r["operation"], PATTERN_WIDTH), str(r["operations"]), str(r["complied"]),
                              share, str(r["sessions"])]))
        out += ["  %s:%d  %s" % (x["file"], x["line"], x["text"]) for x in r["examples"]]
    out.append(words.comply_read % read)
    return out
