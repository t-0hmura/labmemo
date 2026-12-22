# Setup

English | [日本語](setup.ja.md)

research-mem requires Python 3.11 or later on Linux or macOS and uses only the standard library at runtime. Full-text PDF extraction (`research-mem papers --update`) additionally requires `pypdf`, installed via `pip install "research-mem[pdf]"` or `pip install pypdf`. Shelf catalogues and `shelf check` read titles and DOIs from PDFs, using PyMuPDF when installed.

## Installation

[uv](https://docs.astral.sh/uv/) installs `research-mem` into an isolated environment and downloads a suitable Python automatically if needed:

```bash
uv tool install research-mem
research-mem init                      # writes ~/.config/research-mem/config.json (or $RESEARCH_MEM_CONFIG)
```

You can also install the package with `pipx install research-mem` or `pip install research-mem`, and update a uv installation with `uv tool upgrade research-mem`. For the development version, run `uv tool install git+https://github.com/t-0hmura/research-mem`. Installing from a local clone requires `setuptools>=77`; `pip` downloads it from PyPI if needed, or you can run `pip install --no-build-isolation .` offline if the environment already has it.

Hook entries created by `research-mem setup` use the absolute path to the Python interpreter, so clients started from a desktop launcher or another terminal need neither a virtual environment nor changes to `PATH`.

Records and output default to English. To use Japanese, run `research-mem init --language ja`. An agent installing research-mem for a user who writes in Japanese asks whether to use Japanese.

## Configuration

Add your projects and other sources to the config file (see [examples/config.example.json](../examples/config.example.json)):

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

`research-mem add DIR` registers a project in `sources` and creates any missing `AGENTS.md`, `DECISIONS.md`, and `LOG.md` files (see the [migration guide](migrate.md#required-files-and-config)).

Source types also accept these options:

- `project`: `"dated": false` skips dated working directories.
- `bookshelf`: `"pages"` sets the directory for extracted PDF text.
- `harness`: `"decisions_project"` names the project whose decisions the harness's skills and rules cite by number alone, such as `D12`.

Relative paths in the config are resolved against the config file's directory. Optional top-level keys:

| Key | Default | Description |
|---|---|---|
| `language` | `"en"` | Language for record syntax, output, messages, and command help. Use `"ja"` for Japanese (written by `research-mem init --language ja`). |
| `words` | `{}` | Overrides individual vocabulary entries in the selected language preset. |
| `keywords` | `keywords.tsv` in `store` (set by `research-mem init`) | Path (or list of paths) to the keywords table, used by search and hooks to match records (see [Hooks](reference.md#hooks)). |
| `projects` | — | Extra `aliases` or `domains` for configured projects (such as those listed by a `harness` source), e.g., `{"petase-path": {"aliases": ["PETase path"]}}`. |
| `timezone` | System time zone (`Asia/Tokyo` with a `harness` source) | Time zone used for dates written to project files. |
| `write_project_files` | `true` | When `false`, `record decide` and `record incident` save new entries to the [store](records.md#store) instead of project files, and `record` refuses edits to project records. (`note` always saves `knowhow`, `rule`, and `note` entries in the store.) |
| `records_dir` | Each project's `root` | External directory for project records. For example, `petase-path` reads and writes `DECISIONS.md`, `LOG.md`, `log/`, and `ARCHIVE.md` under `<records_dir>/petase-path/`, while `AGENTS.md` stays in the project's `root` for clients to read. Move existing files there when setting this key. |
| `state_dir` | `$XDG_STATE_HOME/research-mem` (`~/.local/state/research-mem`) | Directory for hook state, reports, and (by default) the cache. |
| `cache_dir` | `state_dir` | Directory for the parsed-record and term-count cache (and the reference index when `index_dir` is unset). Overridden by `RESEARCH_MEM_CACHE_DIR`. Keep this on a local disk if `state_dir` is on a network filesystem. |
| `index_dir` | `cache_dir` when set, otherwise a per-user directory under the system temp directory | Directory for the SQLite reference index built from records. Keep this on a local disk. |
| `sessions` | `~/.claude`, `~/.codex` | Client directories searched for past sessions (`projects/` for Claude Code, `sessions/` for Codex), keyed by `claude` and `codex`. |
| `judge` | — | Judging model command, formatted as `{"command": [...], "timeout": 120}` (see [Configuration](reference.md#configuration)). |
| `scenes`, `domain_rules`, `core_rules` | — | Rules for hooks (see [Hooks](reference.md#hooks)). |
| `hook` | — | Hook behavior, limits, and state paths (see options below). |
| `record` | — | Similar-decision checks and archiving on `record` writes (see options below). |

`hook` options:

- `layers`: Hook limits, thresholds, and literature terms. Set `hook.layers.literature_words` to an array such as `["paper", "論文"]` to replace the default English and Japanese terms. DOIs and arXiv IDs always count regardless of this list.
- `native_track` (default `"auto"`): Omits track state that Claude Code already loads natively (see [Hooks](reference.md#hooks)). Set to `"off"` to always show the state block.
- `ledger` (default `true`): Saves and replays statements; set to `false` to disable.
- `recall_words`: Regular expression matching prompts that re-display the state.
- `startup_track`: See [Hooks](reference.md#hooks).
- `state_dir`, `scene_log`: Paths for hook state and the log of displayed rules.

`record` options:

- `confirm_similar` (`true`, written by `research-mem init`): Stops `record decide` when an active decision in the project already covers the same subject.
- `similar_min` (default `0.5`): Minimum fraction of the new decision's words that an existing decision must contain to trigger `confirm_similar`.
- `archive` (default `false`): When `true`, every `record` write trims track state and to-do items to their first sentence and moves the full text to `ARCHIVE.md` (same as `record archive`).

### Existing notes

See [migrate.md](migrate.md) for step-by-step migration instructions; this section summarizes the expected file layout and settings.

In each project:

- Keep the project track in `AGENTS.md` and the log in `LOG.md` in the project root.
- In `DECISIONS.md`, use `## Decisions` as the default heading, or organize under `##` topic headings and select one with `--topic` when recording a decision.
- Under `## Constraints`, start each item with an ID such as `S1` or `S2` (after any list marker).

Claude Code v2.1.277 and later automatically load `AGENTS.md` if no `CLAUDE.md` exists in the working directory or above it. On earlier versions, or in projects that already have a `CLAUDE.md`, add a line containing `@AGENTS.md` to `CLAUDE.md`.

If your existing files use different headings, override them with `words`. For example, this config recognizes `## Current state` and `## To do` in project tracks, with `record done` using the latter:

```json
{
  "language": "en",
  "words": {
    "track_state": "Current state",
    "track_todo": "To do"
  }
}
```

Other heading keys include `track_purpose`, `track_constraints`, `decision_heading`, `rejected_heading`, and `must_heading`. `affects_label` customizes the incident field written and checked by research-mem, while keys such as `hook_head` and `decision_written` override output templates. See [words.py](../src/research_mem/words.py) for all keys and preset values.

Overrides must be non-empty strings and retain all template placeholders and parsing-pattern capture groups. Because a single vocabulary applies across all sources in a config, choose values that match your existing files.

### Configuration check

Verify the configuration and test search with a term from your notes:

```bash
research-mem check
research-mem search "a word from your own notes"
```

`check` exits with status 1 if the config file is missing (`research-mem init`) or no project is registered (`research-mem add DIR`). Run `research-mem check --records` to also validate record formatting and references.

## Agent connection

Connect Claude Code or Codex using the plugin, `research-mem setup`, or manual configuration; connect agy (Antigravity CLI) using `research-mem setup` or manual configuration. Use only one method per client so hooks do not run twice.

research-mem requires no server: the agent runs `research-mem` directly from its shell. If `CLAUDE_CONFIG_DIR` or `CODEX_HOME` is set, those directories replace `~/.claude` and `~/.codex` for all paths below, including where `research-mem setup` writes.

### Plugin

The plugin bundles the skill and the same hooks as `research-mem setup`. Complete [Installation](#installation) and run `research-mem init` first; hooks stay silent until the configuration exists.

**Claude Code**

```bash
claude plugin marketplace add t-0hmura/research-mem
claude plugin install research-mem@research-mem
```

In Claude Code 2.1.275 or later, `/plugin install research-mem --marketplace t-0hmura/research-mem` runs both steps inside a session. Afterward, start a new session or run `/reload-plugins`.

**Codex**

```bash
codex plugin marketplace add t-0hmura/research-mem
codex plugin add research-mem@research-mem
```

Start a new session, then review and trust the research-mem hooks in `/hooks` or **Settings > Hooks** in the desktop app. If you have explicitly disabled Codex hooks, re-enable them with `hooks = true` under `[features]` in `config.toml`.

The plugin runs its bundled code through a launcher that looks for Python 3.11 or later on `PATH` (in Claude Code, it also makes `research-mem` available in the Bash tool). If no suitable Python is on `PATH`, set `RESEARCH_MEM_PYTHON` to the path of a suitable interpreter in the environment that starts the client. The hooks stay silent if no suitable interpreter is available.

When switching from `research-mem setup` to the plugin, remove the old entries from `~/.claude/settings.json` (commands ending in `hook claude`) or `~/.codex/hooks.json` (commands ending in `hook codex`). You can check loaded plugins and hooks in the client's plugin and hook views.

### `research-mem setup`

Run `research-mem setup claude`, `research-mem setup codex`, or `research-mem setup agy` to preview the hook settings and skill installation; add `--apply` to write the changes, and `--config PATH` to pass a specific config file to the hooks. For agy, setup writes a `research-mem` hook entry to `~/.gemini/config/hooks.json` and installs the skill under `~/.gemini/config/skills/`.

Setup registers a hook command that runs research-mem with the Python interpreter that ran setup (`python -m research_mem`), so the client does not need the virtual environment on `PATH`. It preserves existing hook entries, saves a `.bak` backup the first time it modifies a settings file, and prints removal instructions if an earlier version registered an MCP server.

Restart the client to load the changes, and review the new hooks in Codex when prompted.

### Manual setup

Ensure `research-mem` is on the client's `PATH`. From the repository root, copy the skill for your client, then merge the corresponding JSON block into the client's settings while keeping existing entries:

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

Set `hooks = true` under `[features]` in `~/.codex/config.toml`. Setting `additionalContextLimit` to 8000 keeps Codex from cutting long project summaries down to a preview:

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

From the cloned repository, preview hook output for a prompt naming the configured `petase-path` project and a subsequent tool call:

```bash
research-mem hook codex --dry-run --prompt 'Check the IRC jobs of petase-path' --cwd "$PWD" --tool-command 'sbatch irc_ts1.sh'
```

### System prompt addition

To have the agent use research-mem in every session, add the following to `~/.claude/CLAUDE.md` (Claude Code), `~/.codex/AGENTS.md` (Codex), or `~/.gemini/config/AGENTS.md` (agy):

```markdown
## research-mem
- Context that starts with `research-mem:` comes from the project records. Follow the constraints and rules it shows, and read the file at a one-line reference's path before relying on it.
- Before stating a past decision, result or the state of the work, and before choosing a method or setting, look it up with `research-mem search "words"` or `research-mem recall PROJECT --task "task"`.
- Record in the same turn: the user's decisions in their words with `record decide`, a finished piece of work with `record log`, a fix that did not work with `record attempt`, and a mistake with `record incident` (`--on` the files or directories where it could happen again, `--rule` what to always do there).
- Before trying a fix on a file again, run `research-mem precheck FILE` and read its output.
- For the arguments, follow the research-mem skill and the usage that `research-mem record` prints.
```

## Daily upkeep

To run `research-mem nightly` daily at 03:30 via cron, replace `/path/to/venv/bin/python` with the path to the Python interpreter where research-mem is installed:

```cron
30 3 * * * /path/to/venv/bin/python -m research_mem nightly > /dev/null 2>&1
```
