# Setup

English | [日本語](setup.ja.md)

labmemo requires Python 3.11 or later on Linux or macOS and uses only the standard library at runtime. Full-text PDF extraction (`labmemo papers --update`) additionally requires `pypdf`, installed via `pip install "labmemo[pdf]"` or `pip install pypdf`. Shelf catalogues and `shelf check` read titles and DOIs from PDFs, using PyMuPDF when installed.

## Installation

[uv](https://docs.astral.sh/uv/) installs `labmemo` into an isolated environment and downloads a suitable Python automatically if needed:

```bash
uv tool install labmemo
labmemo init                      # writes ~/.config/labmemo/config.json (or $LABMEMO_CONFIG)
```

You can also install the package with `pipx install labmemo` or `pip install labmemo`, and update a uv installation with `uv tool upgrade labmemo`. For the development version, run `uv tool install git+https://github.com/t-0hmura/labmemo`. Installing from a local clone requires `setuptools>=77`; `pip` downloads it from PyPI if needed, or you can run `pip install --no-build-isolation .` offline if the environment already has it.

Hook entries created by `labmemo setup` use the absolute path to the Python interpreter, so clients started from a desktop launcher or another terminal need neither a virtual environment nor changes to `PATH`.

Records and output default to English. To use Japanese, run `labmemo init --language ja`. An agent installing labmemo for a user who writes in Japanese asks whether to use Japanese.

## Configuration

Add your projects and other sources to the config file. Set `"store"` to the directory for shared records.

```json
{
  "store": "~/.labmemo",
  "keywords": "~/.labmemo/keywords.tsv",
  "language": "en",
  "sources": [
    {"type": "project", "name": "solubility-qsar", "root": "~/work/solubility-qsar", "aliases": ["solubility QSAR"], "domains": ["research"]},
    {"type": "project", "name": "mol-prep", "root": "~/work/mol-prep", "domains": ["research"]},
    {"type": "project", "name": "virtual-screen", "root": "~/work/virtual-screen", "domains": ["research"]},
    {"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"},
    {"type": "bookshelf", "root": "~/papers"}
  ],
  "exclude_paths": ["~/work/mol-prep/private"]
}
```

`labmemo add DIR` registers a project in `sources` and creates any missing `AGENTS.md`, `DECISIONS.md`, and `LOG.md` files (see the [migration guide](migrate.md#required-files-and-config)).

Source types also accept these options:

- `project`: `"dated": false` skips dated working directories.
- `bookshelf`: `"pages"` sets the directory for extracted PDF text.
- `"harness"`: `"decisions_project"` names the project whose decisions the existing workspace's skills and rules cite by number alone, such as `D3`.

Relative paths in the config are resolved against the config file's directory. Optional top-level keys:

| Key | Default | Description |
|---|---|---|
| `language` | `"en"` | Language for record syntax, output, messages, and command help. Use `"ja"` for Japanese (written by `labmemo init --language ja`). |
| `words` | `{}` | Overrides individual vocabulary entries in the selected language preset. |
| `keywords` | `keywords.tsv` under `"store"` (set by `labmemo init`) | Path (or list of paths) to the keywords table, used by search and hooks to match records (see [Hooks](reference.md#hooks)). |
| `projects` | — | Extra `aliases` or `domains` for configured projects (including those from an existing workspace), e.g., `{"solubility-qsar": {"aliases": ["solubility QSAR"]}}`. |
| `timezone` | System time zone (`Asia/Tokyo` with a `"harness"` source) | Time zone used for dates written to project files. |
| `write_project_files` | `true` | When `false`, `record decide` and `record incident` save new entries to the [shared records](records.md#shared-records) instead of project files, and `record` refuses edits to project records. (`note` always saves `knowhow`, `rule`, and `note` entries in shared records.) |
| `records_dir` | Each project's `root` | External directory for project records. For example, `solubility-qsar` uses `DECISIONS.md`, `LOG.md`, `log/`, and any existing `ARCHIVE.md` under `<records_dir>/solubility-qsar/`, while `AGENTS.md` stays in the project's `root` for clients to read. Move existing files there when setting this key. |
| `state_dir` | `$XDG_STATE_HOME/labmemo` (`~/.local/state/labmemo`) | Directory for hook state, reports, and (by default) the cache. |
| `cache_dir` | `state_dir` | Directory for the parsed-record and term-count cache (and the reference index when `index_dir` is unset). Overridden by `LABMEMO_CACHE_DIR`. Keep this on a local disk if `state_dir` is on a network filesystem. |
| `index_dir` | `cache_dir` when set, otherwise a per-user directory under the system temp directory | Directory for the SQLite reference index built from records. Keep this on a local disk. |
| `sessions` | `~/.claude`, `~/.codex` | Client directories searched for past sessions (`projects/` for Claude Code, `sessions/` for Codex), keyed by `claude` and `codex`. |
| `judge` | — | Judging model command, formatted as `{"command": [...], "timeout": 120}` (see [Configuration](reference.md#configuration)). |
| `scenes`, `domain_rules`, `core_rules` | — | Rules for hooks (see [Task rules and shared rules](reference.md#task-rules-and-shared-rules)). |
| `hook` | — | Hook behavior, limits, and state paths (see options below). |

`hook` options:

- `layers`: Hook limits, thresholds, and literature terms. Set `hook.layers.literature_words` to an array such as `["paper", "論文"]` to replace the default English and Japanese terms. DOIs and arXiv IDs always count regardless of this list.
- `native_track` (default `"auto"`): Omits project status that Claude Code already loads natively (see [Hooks](reference.md#hooks)). Set to `"off"` to always show the state block.
- `ledger` (default `true`): Saves and replays user messages; set to `false` to disable.
- `recall_words`: Regular expression matching prompts that re-display the state.
- `startup_track`: See [Hooks](reference.md#hooks).
- `state_dir`, `scene_log`: Paths for hook state and the log of displayed rules.

### Existing notes

See [migrate.md](migrate.md) for step-by-step migration instructions; this section summarizes the expected file layout and settings.

In each project:

- Keep the project status in `AGENTS.md` and the log in `LOG.md` in the project root.
- In `DECISIONS.md`, use `## Decisions` as the default heading, or organize under `##` topic headings and select one with `--topic` when recording a decision.
- Under `## Constraints`, start each item with an ID such as `S1` or `S2` (after any list marker).

Claude Code v2.1.277 and later automatically load `AGENTS.md` if no `CLAUDE.md` exists in the working directory or above it. On earlier versions, or in projects that already have a `CLAUDE.md`, add a line containing `@AGENTS.md` to `CLAUDE.md`.

If your existing files use different headings, override them with `words`. For example, this config recognizes `## Current state` and `## To do` in project status files, with `record done` using the latter:

```json
{
  "language": "en",
  "words": {
    "track_state": "Current state",
    "track_todo": "To do"
  }
}
```

Other heading keys include `track_purpose`, `track_constraints`, `decision_heading`, `rejected_heading`, and `must_heading`. `affects_label` customizes the incident field written and checked by labmemo, while keys such as `hook_head` and `decision_written` override output templates. See [words.py](../src/labmemo/words.py) for all keys and preset values.

Overrides must be non-empty strings and retain all template placeholders and parsing-pattern capture groups. Because a single vocabulary applies across all sources in a config, choose values that match your existing files.

### Configuration check

Verify the configuration and test search with a term from your notes:

```bash
labmemo check
labmemo search "scaffold split"
```

`check` exits with status 1 if the config file is missing (`labmemo init`) or no project is registered (`labmemo add DIR`). Run `labmemo check --records` to also validate record formatting and references.

### Personal and shared records

One installation can manage separate sets of records, called spaces: one personal space and one or more shared spaces (for a lab, institute, or research team). Work under a shared space's directory uses that space, and work elsewhere uses your personal space.

```bash
labmemo space add chem-lab /shared/chem-lab --user sato   # directory holding the lab's shared projects
labmemo space                                             # list spaces; * marks the space of the working directory
labmemo --space chem-lab search "scaffold split"          # query a specific space from anywhere (or set LABMEMO_SPACE)
```

`space add` writes `/shared/chem-lab/.labmemo/config.json` (unless one already exists) and moves any projects registered under that directory from your personal config into the shared one. You can share `/shared/chem-lab/.labmemo/` either through Git (colleagues clone the repository and run the same `space add`, keeping the existing file) or directly on a group-writable shared filesystem. When the shared directory is group-writable or has the setgid bit (`2775`), labmemo writes group-writable files (`0664`) and directories (`2775`) so members of the same Unix group can record concurrently.

| | Personal space | Shared space |
|---|---|---|
| Configuration | `~/.config/labmemo/config.json` | `<directory>/.labmemo/config.json`, shared via Git or a shared filesystem |
| Shared records (`note`) | `~/.labmemo` | `<directory>/.labmemo/records`, shared via Git or a shared filesystem |
| Saved messages, cache, and index | On your computer (`<state_dir>`) | On your computer, isolated per space (`<state_dir>/spaces/<name>`) |
| Your recorder name | `"user"` in your personal config | `"user"` on the `spaces` entry in your personal config |

- **Writes and inherited shared knowledge.** Writes (`record`, `note`) and saved session messages always stay in the active space. While you work in your personal space, bookshelves, rules (`scenes`, `core_rules`, `domain_rules`), and global know-how (`records/_shared/`) from shared spaces remain readable by default so your personal projects can consult lab papers and rules. Pass `--no-inherit` to `space add` (or set `"inherit": false` on the `spaces` entry) to keep a shared space completely excluded during personal work.
- **Nested directories.** If spaces are nested or a personal project is registered inside a shared disk directory, labmemo selects the deepest matching project or space root and excludes inner roots from the enclosing space.
- **Cross-space rules and write protection.** A tool call targeting a file in another space also receives that space's task and incident rules across Claude Code, Codex, and agy. `record` and `note` refuse writes that cite a record ID (such as `my-screen:D3`) or file path belonging to another space. Because prose without an ID or path is not detected automatically, review text before recording it in a shared space.
- **Bounded shared configuration.** A shared configuration can set the language, projects, bookshelves, notes, shared records, task rules, and display options. Settings that execute a command (`judge`), read or write outside the shared root, override local state paths, or set a recorder name are ignored and listed by `labmemo check`.
- **Scope.** Spaces separate records rather than restricting read access: anyone who can read the shared directory or repository can read its records.

## Agent connection

Connect Claude Code or Codex using the plugin, `labmemo setup`, or manual configuration; connect agy (Antigravity CLI) using `labmemo setup` or manual configuration. Use only one method per client so hooks do not run twice.

labmemo requires no server: the agent runs `labmemo` directly from its shell. If `CLAUDE_CONFIG_DIR` or `CODEX_HOME` is set, those directories replace `~/.claude` and `~/.codex` for all paths below, including where `labmemo setup` writes.

### Plugin

The plugin bundles the skill and the same hooks as `labmemo setup`. Complete [Installation](#installation) and run `labmemo init` first; hooks stay silent until the configuration exists.

**Claude Code**

```bash
claude plugin marketplace add t-0hmura/labmemo
claude plugin install labmemo@labmemo
```

In Claude Code 2.1.275 or later, `/plugin install labmemo --marketplace t-0hmura/labmemo` runs both steps inside a session. Afterward, start a new session or run `/reload-plugins`.

**Codex**

```bash
codex plugin marketplace add t-0hmura/labmemo
codex plugin add labmemo@labmemo
```

Start a new session, then review and trust the labmemo hooks in `/hooks` or **Settings > Hooks** in the desktop app. If you have explicitly disabled Codex hooks, re-enable them with `hooks = true` under `[features]` in `config.toml`.

The plugin runs its bundled code through a launcher that looks for Python 3.11 or later on `PATH` (in Claude Code, it also makes `labmemo` available in the Bash tool). If no suitable Python is on `PATH`, set `LABMEMO_PYTHON` to the path of a suitable interpreter in the environment that starts the client. The hooks stay silent if no suitable interpreter is available.

When switching from `labmemo setup` to the plugin, remove the old entries from `~/.claude/settings.json` (commands ending in `hook claude`) or `~/.codex/hooks.json` (commands ending in `hook codex`). You can check loaded plugins and hooks in the client's plugin and hook views.

### `labmemo setup`

Run `labmemo setup claude`, `labmemo setup codex`, or `labmemo setup agy` to preview the hook settings and skill installation; add `--apply` to write the changes, and `--config PATH` to pass a specific config file to the hooks. For agy, setup writes a `labmemo` hook entry to `~/.gemini/config/hooks.json` and installs the skill under `~/.gemini/config/skills/`.

Setup registers a hook command that runs labmemo with the Python interpreter that ran setup (`python -m labmemo`), so the client does not need the virtual environment on `PATH`. It preserves existing hook entries and saves a `.bak` backup the first time it modifies a settings file.

Restart the client to load the changes, and review the new hooks in Codex when prompted.

### Manual setup

Ensure `labmemo` is on the client's `PATH`. From the repository root, copy the skill for your client, then merge the corresponding JSON block into the client's settings while keeping existing entries:

```bash
mkdir -p ~/.claude/skills && cp -r skills/labmemo ~/.claude/skills/   # Claude Code
mkdir -p ~/.codex/skills && cp -r skills/labmemo ~/.codex/skills/     # Codex
mkdir -p ~/.gemini/config/skills && cp -r skills/labmemo ~/.gemini/config/skills/   # agy
```

**Claude Code** (`~/.claude/settings.json`)

```json
{"hooks": {
  "SessionStart": [{"matcher": "startup|clear|compact|resume", "hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "PreToolUse": [{"matcher": "Bash|Read|Grep|Glob|Edit|Write|NotebookEdit|Agent|Skill|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "PostToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "PostToolUseFailure": [{"matcher": "Bash|Read|Grep|Glob|Edit|Write|NotebookEdit|Agent|Skill|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "PreCompact": [{"hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "labmemo hook claude"}]}]
}}
```

**Codex** (`~/.codex/hooks.json`)

Set `hooks = true` under `[features]` in `~/.codex/config.toml`. Setting `additionalContextLimit` to 8000 keeps Codex from cutting long project summaries down to a preview:

```json
{"hooks": {
  "SessionStart": [{"hooks": [{"type": "command", "command": "labmemo hook codex", "additionalContextLimit": 8000}], "matcher": "startup|clear|compact|resume"}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "labmemo hook codex", "additionalContextLimit": 8000}]}],
  "PreToolUse": [{"hooks": [{"type": "command", "command": "labmemo hook codex"}], "matcher": "Bash|exec_command|apply_patch"}]
}}
```

**agy** (`~/.gemini/config/hooks.json`)

```json
{"labmemo": {
  "SessionStart": [{"type": "command", "command": "labmemo hook agy"}],
  "PreInvocation": [{"type": "command", "command": "labmemo hook agy"}],
  "PreToolUse": [{"matcher": "run_command|read_file|view_file|view_file_outline|view_code_item|write_file|write_to_file|create_file|edit_file|replace_file_content|multi_replace_file_content|str_replace_editor|grep_search|find_by_name|list_dir|invoke_subagent|read_url_content|search_web", "hooks": [{"type": "command", "command": "labmemo hook agy"}]}],
  "PostToolUse": [{"matcher": "ask_question", "hooks": [{"type": "command", "command": "labmemo hook agy"}]}],
  "Stop": [{"type": "command", "command": "labmemo hook agy"}]
}}
```

Preview hook output for a prompt naming the configured `solubility-qsar` project and a subsequent evaluation command:

```bash
labmemo hook codex --dry-run --prompt 'Evaluate D-MPNN in solubility-qsar' --cwd "$PWD" --tool-command 'python evaluate.py --split splits/scaffold_seed0.csv'
```

### System prompt addition

To have the agent use labmemo in every session, add the following to `~/.claude/CLAUDE.md` (Claude Code), `~/.codex/AGENTS.md` (Codex), or `~/.gemini/config/AGENTS.md` (agy):

```markdown
## labmemo
- Context that starts with `labmemo:` comes from the project records. Follow the constraints and rules it shows, and read the file at a one-line reference's path before relying on it.
- Before stating a past decision, result or the state of the work, and before choosing a method or setting, look it up with `labmemo search "words"` or `labmemo recall PROJECT --task "task"`.
- Record in the same turn: the user's decisions in their words with `record decide`, a finished piece of work with `record log`, a fix that did not work with `record attempt`, and a mistake with `record incident` (`--on` the files or directories where it could happen again, `--rule` what to always do there).
- Before trying a fix on a file again, run `labmemo precheck FILE` and read its output.
- For the arguments, follow the labmemo skill and the usage that `labmemo record` prints.
```

## Daily upkeep

To run `labmemo nightly` daily at 03:30 via cron, replace `/path/to/venv/bin/python` with the path to the Python interpreter where labmemo is installed:

```cron
30 3 * * * /path/to/venv/bin/python -m labmemo nightly > /dev/null 2>&1
```
