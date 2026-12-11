"""Plan or install the user-level client integrations."""

import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import tomllib

from .i18n import tx
from .core import expand

NAME = "research-mem"
WHEEL_SKILL = "share/research-mem/skill/research-mem/SKILL.md"
SESSION_MATCHER = "startup|clear|compact|resume"
CLAUDE_TOOLS = "Bash|Read|Grep|Glob|Edit|Write|NotebookEdit|Agent|Skill|WebSearch|WebFetch"
# tokens: Codex replaces a hook's context over about 2,500 tokens with a preview unless the handler raises the limit
CODEX_CONTEXT_LIMIT, CODEX_CONTEXT_EVENTS = 8000, ("SessionStart", "UserPromptSubmit")


def _skill_source():
    source = Path(__file__).resolve().parents[2] / "skills" / NAME
    if (source / "SKILL.md").is_file():
        return source
    from importlib import metadata

    dist = metadata.distribution(NAME)
    for entry in dist.files or []:
        if entry.as_posix().endswith(WHEEL_SKILL):
            return Path(dist.locate_file(entry)).parent
    raise ValueError(tx("the research-mem installation is missing its skill"))


def _read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _replace(path, data):
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            os.fchmod(f.fileno(), mode)
            f.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def _backup(path, original):
    if original is None:
        return
    backup = path.with_name(path.name + ".bak")
    try:
        fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return
    with os.fdopen(fd, "wb") as f:
        f.write(original)


def _json_object(raw, path):
    data = json.loads(raw) if raw is not None else {}
    if not isinstance(data, dict):
        raise ValueError(tx("%s must contain a JSON object") % path)
    return data


def _hooks(path, original, client, command):
    """The hook entries of a client: the session's start, each prompt, the tool calls (with the question and web tools
    for Claude Code, whose answers are also kept), a failed tool call (Claude Code), the compaction and the stop. An entry of an earlier setup with
    another matcher is updated in place. Codex handlers that add context get additionalContextLimit."""
    data = _json_object(original, path)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(tx("%s: hooks must be an object") % path)
    events = {"SessionStart": SESSION_MATCHER, "UserPromptSubmit": "",
              "PreToolUse": "Bash|exec_command|apply_patch" if client == "codex" else CLAUDE_TOOLS}
    if client == "claude":
        events.update(PostToolUse="AskUserQuestion", PostToolUseFailure=CLAUDE_TOOLS, PreCompact="", Stop="")
    changed = False
    for event, matcher in events.items():
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise ValueError(tx("%s: hooks.%s must be an array") % (path, event))
        ours = [g for g in groups if isinstance(g, dict) and
                any(h.get("type") == "command" and h.get("command") == command for h in g.get("hooks", []))]
        if not ours:
            entry = {"hooks": [{"type": "command", "command": command}]}
            if matcher:
                entry["matcher"] = matcher
            groups.append(entry)
            ours, changed = [entry], True
        elif not any(g.get("matcher", "") == matcher for g in ours):
            ours[0]["matcher"] = matcher
            changed = True
        if client == "codex" and event in CODEX_CONTEXT_EVENTS:     # a limit the user set is kept
            for handler in (h for g in ours for h in g["hooks"] if h.get("command") == command):
                if "additionalContextLimit" not in handler:
                    handler["additionalContextLimit"] = CODEX_CONTEXT_LIMIT
                    changed = True
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode() if changed else original


def _agy_hooks(path, original, command):
    """The named hook research-mem in agy's hooks.json: the session's start, each model call (the prompt, and the context
    kept since the previous call), the tool calls, the answers of a question and the stop. An entry of an earlier setup
    is replaced; its "enabled" is kept."""
    from .agy import MATCHER
    data = _json_object(original, path)
    handler = lambda: [{"type": "command", "command": command}]
    spec = {"SessionStart": handler(), "PreInvocation": handler(),
            "PreToolUse": [{"matcher": MATCHER, "hooks": handler()}],
            "PostToolUse": [{"matcher": "ask_question", "hooks": handler()}], "Stop": handler()}
    old = data.get(NAME)
    if isinstance(old, dict) and "enabled" in old:
        spec = {"enabled": old["enabled"], **spec}
    if old == spec:
        return original
    data[NAME] = spec
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()


def plugin_hooks(client):
    """Generate the bundled hooks with the same handlers as user-level setup."""
    root = "PLUGIN_ROOT" if client == "codex" else "CLAUDE_PLUGIN_ROOT"
    command = f'"${{{root}}}/bin/{NAME}" hook {client}'
    return _hooks("plugin hooks", None, client, command)


def _append_table(text, table):
    if text and not text.endswith("\n\n"):
        text += "\n" if text.endswith("\n") else "\n\n"
    return text + table


def _toml_matches(text, expected):
    try:
        return tomllib.loads(text) == expected
    except tomllib.TOMLDecodeError:
        return False


def _enable_hooks(text, path):
    data = tomllib.loads(text)
    features = data.setdefault("features", {})
    if not isinstance(features, dict):
        raise ValueError(tx("%s: features must be a table") % path)
    if features.get("hooks", features.get("codex_hooks")) is True:
        return text
    if "hooks" not in features and "codex_hooks" not in features:
        features["hooks"] = True
        candidates = [_append_table(text, "[features]\nhooks = true\n"), "features.hooks = true\n" + text]
        for match in re.finditer(r"""(?m)^[ \t]*\[\s*(?:features|"features"|'features')\s*\][^\n]*(?:\r?\n|$)""", text):
            i = match.end()
            candidates.append(text[:i] + ("" if text[:i].endswith("\n") else "\n") + "hooks = true\n" + text[i:])
        for match in re.finditer(r"""(?m)^[ \t]*(?:features|"features"|'features')\s*=\s*\{[ \t]*""", text):
            i = match.end()
            candidates.append(text[:i] + ("hooks = true" if text[i:i + 1] == "}" else "hooks = true, ") + text[i:])
    else:
        key = "hooks" if "hooks" in features else "codex_hooks"
        features[key] = True
        candidates = [text[:match.start(1)] + "true" + text[match.end(1):]
                      for match in re.finditer(r'\b' + key + r"""["']?[ \t]*=[ \t]*(false)\b""", text)]
    for candidate in candidates:
        if _toml_matches(candidate, data):
            return candidate
    raise ValueError(tx("%s: could not enable the hooks feature while preserving the existing TOML") % path)


def _codex_config(path, original):
    text = original.decode() if original is not None else ""
    if NAME in (tomllib.loads(text).get("mcp_servers") or {}):
        print(tx("research-mem no longer has an MCP server: remove [mcp_servers.research-mem] from %s") % path)
    return _enable_hooks(text, path).encode()


def _claude_registration(config_dir):
    path = config_dir / ".claude.json" if os.environ.get("CLAUDE_CONFIG_DIR") else Path.home() / ".claude.json"
    try:
        servers = _json_object(_read(path), path).get("mcpServers", {})
    except ValueError:
        return
    if isinstance(servers, dict) and NAME in servers:
        print(tx("research-mem no longer has an MCP server: run `claude mcp remove --scope user research-mem`"))


def setup(client, apply=False, config=None):
    import shlex

    config = config or os.environ.get("RESEARCH_MEM_CONFIG")
    prefix = ["--config", expand(config)] if config else []
    exe = sys.executable                      # the Python that runs setup has research-mem; clients may not have its PATH
    command = shlex.join([exe, "-m", "research_mem", *prefix, "hook", client])
    source = _skill_source()
    changes = []
    if client == "codex":
        config_dir = Path(expand(os.environ.get("CODEX_HOME") or "~/.codex"))
        path = config_dir / "config.toml"
        original = _read(path)
        changes.append((path, original, _codex_config(path, original), tx("hook feature")))
        hooks_path = config_dir / "hooks.json"
    elif client == "agy":
        config_dir = Path(expand("~/.gemini/config"))       # agy's global customization root
        hooks_path = config_dir / "hooks.json"
    else:
        config_dir = Path(expand(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"))
        _claude_registration(config_dir)
        hooks_path = config_dir / "settings.json"
    original = _read(hooks_path)
    updated = _agy_hooks(hooks_path, original, command) if client == "agy" else _hooks(hooks_path, original, client, command)
    changes.append((hooks_path, original, updated, tx("hook entries")))
    skill_dir = config_dir / "skills" / NAME
    skill_changes = []
    for file in sorted(source.rglob("*")):
        if file.is_file():
            dest = skill_dir / file.relative_to(source)
            data = file.read_bytes()
            if _read(dest) != data:
                skill_changes.append((dest, data))
    print(tx("%s the research-mem skill in %s") % (tx("Install") if skill_changes else tx("Keep"), skill_dir))
    for path, original, updated, what in changes:
        print(tx("%s %s in %s") % (tx("Keep") if original == updated else tx("Set up"), what, path))
    if not apply:
        apply_command = shlex.join([NAME, "setup", client, "--apply", *prefix])
        print(tx("No changes applied. To apply them, run %s") % apply_command)
        return
    for path, original, updated, _ in changes:
        if original != updated:
            if _read(path) != original:
                raise ValueError(tx("%s changed during setup; rerun setup") % path)
            _backup(path, original)
            _replace(path, updated)
    for dest, data in skill_changes:
        _replace(dest, data)


def register(sub):
    s = sub.add_parser("setup", help=tx("install the hooks and the skill for a client"))
    s.add_argument("client", choices=["claude", "codex", "agy"])
    s.add_argument("--apply", action="store_true", help=tx("apply the planned changes"))
    s.add_argument("--config", default=argparse.SUPPRESS, help=tx("research-mem config file to pass to the hooks"))


def run(a):
    import subprocess

    try:
        setup(a.client, a.apply, a.config)
    except (OSError, ValueError, TypeError, AttributeError, subprocess.CalledProcessError) as e:
        print(tx("research-mem setup: %s") % e, file=sys.stderr)
        return 2
    return 0
