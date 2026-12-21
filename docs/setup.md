# Setup

English | [日本語](setup.ja.md)

research-mem requires Python 3.11 or later on Linux or macOS and uses only the standard library at runtime. Extracting text from PDF papers for full-text search (`research-mem papers --update`) also requires `pypdf`: install it with the package as `pip install "research-mem[pdf]"`, or on its own with `pip install pypdf`. A shelf's catalogue and `shelf check` read titles and DOIs out of the PDFs themselves, and use PyMuPDF for that where it is installed.

## Installation

With [uv](https://docs.astral.sh/uv/), one command installs `research-mem` into an isolated environment. uv downloads a suitable Python if the system has none.

```bash
uv tool install research-mem
research-mem init                      # writes ~/.config/research-mem/config.json (or $RESEARCH_MEM_CONFIG)
```

`pipx install research-mem` and `pip install research-mem` install the same package; `uv tool upgrade research-mem` updates it. For the version in development, name the repository instead: `uv tool install git+https://github.com/t-0hmura/research-mem`.

The hook entries written by `research-mem setup` carry the absolute path of the Python that runs them, so a client started from a desktop launcher or another terminal needs no virtual environment of its own and nothing on its `PATH`.

Installing from a clone needs `setuptools>=77`, which pip downloads from PyPI unless the environment already has it, in which case `pip install --no-build-isolation .` works offline.

Records and output are in English by default. To use Japanese, run `research-mem init --language ja`. An agent that installs research-mem for a user who writes in Japanese asks the user whether to use Japanese.

## Configuration

Add your projects to the config file (see [examples/config.example.json](../examples/config.example.json)):

```json
{
  "store": "~/.research-mem",
  "keywords": "~/.research-mem/keywords.tsv",
  "language": "en",
  "record": {"confirm_similar": true},
  "sources": [
    {"type": "project", "name": "petase-path", "root": "~/work/petase-path", "aliases": ["PETase path"], "domains": ["research"]},
    {"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"},
    {"type": "bookshelf", "root": "~/papers"}
  ],
  "exclude_paths": ["~/work/petase-path/private"]
}
```

`research-mem add DIR` registers a project in `sources` and creates any missing `AGENTS.md`, `DECISIONS.md` and `LOG.md` files ([migration guide](migrate.md#required-files-and-config)).

Source types also take these options:

- `project`: `"dated": false` skips the dated working directories.
- `bookshelf`: `"pages"` sets the directory for extracted PDF text.
- `harness`: `"decisions_project"` names the project whose decisions the harness's own skills and rules cite by number alone, such as `D12`.

Relative paths in the config are resolved against the config file's directory. Optional top-level keys:

| Key | Default | Description |
|---|---|---|
| `language` | `"en"` | Language of the record syntax, output, messages and command help. Use `"ja"` for Japanese records (written by `research-mem init --language ja`). |
| `words` | `{}` | Overrides individual vocabulary entries from the selected language preset. |
| `write_project_files` | `true` | When `false`, `record decide` and `record incident` save new entries in the [store](records.md#store). `record` refuses edits to project records. `note` always saves `knowhow`, `rule` and `note` in the store. |
| `timezone` | System time zone (`Asia/Tokyo` with a `harness` source) | Time zone of the dates written into project files. |
| `state_dir` | `$XDG_STATE_HOME/research-mem` (`~/.local/state/research-mem`) | Directory for hook state and reports, and the default location of the cache. |
| `cache_dir` | `state_dir` | Directory for the parsed-record and term-count cache (and for the reference index when `index_dir` is unset). `RESEARCH_MEM_CACHE_DIR` overrides this key. Keep the cache directory on a local disk when `state_dir` is on a network file system. |
| `records_dir` | Each project's `root` | Directory that holds every project's records outside the projects. For `petase-path`, `DECISIONS.md`, `LOG.md`, `log/` and `ARCHIVE.md` are read from and written to `<records_dir>/petase-path/`. `AGENTS.md` stays in the project's `root`, where clients read it. Move the existing files there when you set this key. |
| `projects` | — | Extra `aliases` or `domains` for configured projects (such as those a `harness` source lists), e.g., `{"petase-path": {"aliases": ["PETase path"]}}`. |
| `hook` | — | Behavior, limits and state paths of the hooks (options below). |
| `record` | — | Similar-decision check and archiving on `record` writes (options below). |
| `index_dir` | `cache_dir` when set, otherwise a per-user directory under the system's temporary directory | Directory for the reference index, a SQLite file built from the records. Keep it on a local disk. |
| `sessions` | `~/.claude`, `~/.codex` | Client directories searched for past sessions (`projects/` for Claude Code, `sessions/` for Codex), keyed by `claude` and `codex`. |
| `scenes`, `domain_rules`, `core_rules` | — | Rules for the hooks (see [Hooks](reference.md#hooks)). |
| `judge` | — | Command of the judging model, as `{"command": [...], "timeout": 120}` (see [Configuration](reference.md#configuration)). |
| `keywords` | `keywords.tsv` in `store` (set by `research-mem init`) | Path (or list of paths) of the keywords table. Keywords help search find records and hooks call them up (see [Hooks](reference.md#hooks)). |

`hook` takes these options:

- `layers`: Limits, thresholds and literature terms of the hook. Set `hook.layers.literature_words` to an array of words such as `["paper", "論文"]` to replace the English and Japanese defaults. DOIs and arXiv IDs count with any list.
- `native_track` (default `"auto"`): Leaves out the state of a track that Claude Code loads by itself (see [Hooks](reference.md#hooks)). Set it to `"off"` to show the usual state block.
- `ledger` (default `true`): Set it to `false` to stop saving and replaying statements.
- `recall_words`: Regular expression that matches prompts that make the hook show the state again.
- `startup_track`: See [Hooks](reference.md#hooks).
- `state_dir` and `scene_log`: Where the hooks keep their state and the log of the rules they showed.

`record` takes these options:

- `confirm_similar` (`true`, written by `research-mem init`): Stops `record decide` when an active decision of the project already covers the same subject.
- `similar_min` (default `0.5`): Minimum share of the new decision's words that an existing decision must contain to trigger `confirm_similar`.
- `archive` (default `false`): When `true`, every `record` write cuts the track's state and to-do items to their first sentences and moves the full text to `ARCHIVE.md`, as `record archive` does.

### Existing notes

See [migrate.md](migrate.md) for the step-by-step procedure for bringing existing projects in. This section covers the layout and settings it uses.

In each project:

- Keep the project track in `AGENTS.md` and the log in `LOG.md` in the project root.
- In `DECISIONS.md`, use `## Decisions` as the default heading, or use `##` topic headings and choose one with `--topic` when recording a decision.
- Under `## Constraints`, begin each constraint with an ID such as `S1` or `S2` (after any list marker).

Claude Code v2.1.277 and later automatically load `AGENTS.md` when no `CLAUDE.md` is in the working directory or above it. In a project that has a `CLAUDE.md`, or with an earlier version, add a line containing `@AGENTS.md` to the `CLAUDE.md`.

Use `words` when existing records use different headings. For example, this config recognizes `## Current state` and `## To do` in project tracks, and `record done` uses the latter:

```json
{
  "language": "en",
  "words": {
    "track_state": "Current state",
    "track_todo": "To do"
  }
}
```

Other heading keys include `track_purpose`, `track_constraints`, `decision_heading`, `rejected_heading` and `must_heading`. `affects_label` changes the incident field written and checked by research-mem, and keys such as `hook_head` and `decision_written` override output templates. The vocabulary table in [words.py](../src/research_mem/words.py) lists all keys and their preset values.

Overrides must be nonempty strings and must keep the placeholders of a message template and the capture groups of a parsing pattern. One vocabulary applies to all sources in a config, so choose one that matches their existing files.

### Configuration check

Check the configuration and try a search with a word from your own notes:

```bash
research-mem check
research-mem search "a word from your own notes"
```

`check` exits with status 1 if the configuration file is missing or no project is registered. Create the configuration file with `research-mem init` and register a project with `research-mem add DIR`. Use `research-mem check --records` to check record formatting and references as well.

## Agent connection

Connect Claude Code or Codex with the plugin, with `research-mem setup` or by hand, and agy (Antigravity CLI) with `research-mem setup` or by hand. Use one method for each client so that the hooks do not run twice.

research-mem has no server to register: the agent runs the `research-mem` command from its shell. If `CLAUDE_CONFIG_DIR` or `CODEX_HOME` is set, the files below under `~/.claude` or `~/.codex` are in that directory instead, and `research-mem setup` writes there.

### Plugin

The plugin bundles the skill and the same hooks as `research-mem setup`. Install the command as in [Installation](#installation) and run `research-mem init` first. Until the configuration exists, the plugin's hooks stay silent.

**Claude Code**

```bash
claude plugin marketplace add t-0hmura/research-mem
claude plugin install research-mem@research-mem
```

In Claude Code 2.1.275 or later, `/plugin install research-mem --marketplace t-0hmura/research-mem` runs both steps inside a session. Start a new session or run `/reload-plugins` in an open one.

**Codex**

```bash
codex plugin marketplace add t-0hmura/research-mem
codex plugin add research-mem@research-mem
```

Start a new session, then review and trust the research-mem hooks in `/hooks` or in **Settings > Hooks** in the desktop app. If you have explicitly disabled Codex hooks, re-enable them with `hooks = true` under `[features]` in `config.toml`.

The plugin's hooks run the bundled code through a launcher that looks for Python 3.11 or later on `PATH`. If it finds none, set `RESEARCH_MEM_PYTHON` to the path of a suitable Python in the environment that starts the client. Without a suitable Python, the hooks stay silent. In Claude Code's Bash tool, `research-mem` is also available from the plugin.

When switching from `research-mem setup` to the plugin, remove the old research-mem entries from `~/.claude/settings.json` (commands ending in `hook claude`) or `~/.codex/hooks.json` (commands ending in `hook codex`). The client's plugin and hook views show what the session has loaded.

### `research-mem setup`

Run `research-mem setup claude`, `research-mem setup codex` or `research-mem setup agy` to preview the hook settings and the skill installation, and add `--apply` to make the changes. For agy, setup writes a hook named `research-mem` to `~/.gemini/config/hooks.json` and the skill to `~/.gemini/config/skills/`. Setup registers the command that starts research-mem with the Python that runs setup (`python -m research_mem`), so the client finds research-mem without the virtual environment on `PATH`. It keeps existing hook entries and saves a `.bak` copy of each settings file the first time it changes the file. `--config PATH` passes a research-mem config file to the hooks. If an earlier version registered an MCP server, setup tells you how to remove it.

Restart the client to load the changes, and review the new hooks in Codex when prompted.

### Manual setup

Make sure the client can run `research-mem` from its `PATH`. From the repository root, run the line for your client to copy the skill. Merge the matching JSON example into the client's settings, keeping existing entries.

```bash
mkdir -p ~/.claude/skills && cp -r skills/research-mem ~/.claude/skills/   # Claude Code
mkdir -p ~/.codex/skills && cp -r skills/research-mem ~/.codex/skills/     # Codex
mkdir -p ~/.gemini/config/skills && cp -r skills/research-mem ~/.gemini/config/skills/   # agy
```

**Claude Code** (`~/.claude/settings.json`)

```json
{"hooks": {
  "SessionStart": [{"matcher": "startup|clear|compact|resume", "hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "PreToolUse": [{"matcher": "Bash|Read|Grep|Glob|Edit|Write|NotebookEdit|Agent|Skill|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "PostToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "PostToolUseFailure": [{"matcher": "Bash|Read|Grep|Glob|Edit|Write|NotebookEdit|Agent|Skill|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "PreCompact": [{"hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "research-mem hook claude"}]}]
}}
```

**Codex** (`~/.codex/hooks.json`)

Set `hooks = true` under `[features]` in `~/.codex/config.toml`. The `additionalContextLimit` of 8000 in the example below keeps Codex from truncating long project summaries to a preview.

```json
{"hooks": {
  "SessionStart": [{"hooks": [{"type": "command", "command": "research-mem hook codex", "additionalContextLimit": 8000}], "matcher": "startup|clear|compact|resume"}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "research-mem hook codex", "additionalContextLimit": 8000}]}],
  "PreToolUse": [{"hooks": [{"type": "command", "command": "research-mem hook codex"}], "matcher": "Bash|exec_command|apply_patch"}]
}}
```

**agy** (`~/.gemini/config/hooks.json`)

```json
{"research-mem": {
  "SessionStart": [{"type": "command", "command": "research-mem hook agy"}],
  "PreInvocation": [{"type": "command", "command": "research-mem hook agy"}],
  "PreToolUse": [{"matcher": "run_command|read_file|view_file|view_file_outline|view_code_item|write_file|write_to_file|create_file|edit_file|replace_file_content|multi_replace_file_content|str_replace_editor|grep_search|find_by_name|list_dir|invoke_subagent|read_url_content|search_web", "hooks": [{"type": "command", "command": "research-mem hook agy"}]}],
  "PostToolUse": [{"matcher": "ask_question", "hooks": [{"type": "command", "command": "research-mem hook agy"}]}],
  "Stop": [{"type": "command", "command": "research-mem hook agy"}]
}}
```

From the cloned repository, preview the hook output for a prompt that names the configured petase-path project and for a following tool call:

```bash
research-mem hook codex --dry-run --prompt 'Check the IRC jobs of petase-path' --cwd "$PWD" --tool-command 'sbatch irc_ts1.sh'
```

### System prompt addition

To have the agent use research-mem in every session, add the following to its system prompt (`~/.claude/CLAUDE.md` for Claude Code, `~/.codex/AGENTS.md` for Codex, `~/.gemini/config/AGENTS.md` for agy).

```markdown
## research-mem
- Context that starts with `research-mem:` comes from the project records. Follow the constraints and rules it shows, and read the file at a one-line reference's path before relying on it.
- Before stating a past decision, result or the state of the work, and before choosing a method or setting, look it up with `research-mem search "words"` or `research-mem recall PROJECT --task "task"`.
- Record in the same turn: the user's decisions in their words with `record decide`, a finished piece of work with `record log`, a fix that did not work with `record attempt`, and a mistake with `record incident` (`--on` the files or directories where it could happen again, `--rule` what to always do there).
- Before trying a fix on a file again, run `research-mem precheck FILE` and read its output.
- For the arguments, follow the research-mem skill and the usage that `research-mem record` prints.
```

## Daily upkeep

To run `research-mem nightly` from cron at 03:30 every day, replace `/path/to/venv/bin/python` with the path of the Python that has research-mem installed:

```cron
30 3 * * * /path/to/venv/bin/python -m research_mem nightly > /dev/null 2>&1
```
