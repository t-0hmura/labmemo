# Setup

English | [日本語](setup.ja.md)

memo-cross requires Python 3.11 or later on a POSIX system such as Linux, and uses only the standard library at runtime. Extracting the text of PDF papers for full-text search (`memo-cross papers --update`) also requires `pypdf` (`pip install pypdf`).

## Install

With [uv](https://docs.astral.sh/uv/), one command installs `memo-cross` into its own environment. uv downloads a suitable Python if the system has none.

```bash
uv tool install git+https://github.com/t-0hmura/memo-cross
memo-cross init                      # writes ~/.config/memo-cross/config.json (or $MEMO_CROSS_CONFIG)
```

The records and the output are in English by default. An agent that installs memo-cross for a user who writes in Japanese asks whether to use Japanese, and if so runs `memo-cross init --language ja`.

`uv tool upgrade memo-cross` updates it. Without uv, clone the repository and install memo-cross into a virtual environment:

```bash
git clone https://github.com/t-0hmura/memo-cross && cd memo-cross
python3 -m venv "$HOME/.venvs/memo-cross"
"$HOME/.venvs/memo-cross/bin/python" -m pip install .
source "$HOME/.venvs/memo-cross/bin/activate"
memo-cross init
```

By default, pip fetches `setuptools>=77` from PyPI to build memo-cross. Offline, add `--no-build-isolation` to `pip install` if that version or later is already installed in the virtual environment.

## Install as a plugin

The plugin carries the skill and the same hooks as `memo-cross setup`. Install the command as above first, and run `memo-cross init`: until the configuration exists, the plugin's hooks stay silent.

Claude Code

```bash
claude plugin marketplace add t-0hmura/memo-cross
claude plugin install memo-cross@memo-cross
```

In a session of Claude Code 2.1.275 or later, `/plugin install memo-cross --marketplace t-0hmura/memo-cross` does both steps.

Start a new Claude Code session or run `/reload-plugins` in an open one.

Codex

```bash
codex plugin marketplace add t-0hmura/memo-cross
codex plugin add memo-cross@memo-cross
```

Start a new Codex session and review and trust the memo-cross hooks with `/hooks` or **Settings > Hooks** in the desktop app. If you have explicitly turned off Codex hooks, turn them back on with `hooks = true` under `[features]` in `config.toml`.

The plugin's hooks run the code bundled with the plugin, through a launcher that looks for Python 3.11 or later on `PATH`. If it finds none, set `MEMO_CROSS_PYTHON` to the path of a suitable Python in the environment the client starts from; without one, the hooks stay silent. In Claude Code's Bash tool, `memo-cross` is also available from the plugin.

Use either the plugin or `memo-cross setup` for each client to avoid running hooks twice. When switching to the plugin, remove the old memo-cross entries from `~/.claude/settings.json` (commands ending in `hook claude`) or `~/.codex/hooks.json` (commands ending in `hook codex`). These files are under `CLAUDE_CONFIG_DIR` or `CODEX_HOME` if set. The client's plugin and hook views show what the session has loaded.

## Configure

Add your projects to the config file (see [examples/config.example.json](../examples/config.example.json)):

```json
{
  "store": "~/.memo-cross",
  "keywords": "~/.memo-cross/keywords.tsv",
  "language": "en",
  "hook": {"mode": "layers"},
  "record": {"confirm_similar": true},
  "sources": [
    {"type": "project", "name": "petase-path", "root": "~/work/petase-path", "aliases": ["PETase path"], "domains": ["research"]},
    {"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"},
    {"type": "bookshelf", "root": "~/papers"}
  ],
  "exclude_paths": ["~/work/petase-path/private"]
}
```

`memo-cross add DIR` appends a project line to `sources` and writes that project's `DECISIONS.md` and `LOG.md` with their headings when they are missing ([migrate.md](migrate.md#what-a-project-needs)).

Relative paths in the config are resolved against the config file's directory. Other keys, all optional:

| Key | Default | What it does |
|---|---|---|
| `language` | `"en"` | Selects the language of the record syntax, the output, the messages and the command help. Use `"ja"` for Japanese records (`memo-cross init --language ja` writes it). |
| `words` | `{}` | Replaces individual vocabulary entries from the selected preset. |
| `write_project_files` | `true` | With `false`, `memo-cross note` never edits project files: decisions and incidents go into the store, and rejections, retractions, finished to-dos and log entries are refused. |
| `timezone` | the system's (`Asia/Tokyo` with a `harness` source) | The time zone of the dates written into project files. |
| `state_dir` | `$XDG_STATE_HOME/memo-cross` (`~/.local/state/memo-cross`) | Directory for the cache and hook state. |
| `records_dir` | each project's `root` | A directory that holds every project's records outside the projects: `DECISIONS.md`, `LOG.md`, `log/` and `ARCHIVE.md` of the project `petase-path` are read from and written to `<records_dir>/petase-path/`. `AGENTS.md` stays in the project's `root`, where the clients read it. Move the existing files there when you set it. |
| `projects` | | Extra `aliases` or `domains` for configured projects, such as those a `harness` source lists: `{"petase-path": {"aliases": ["PETase path"]}}`. |
| `hook` | | `mode` (`"layers"`, which `memo-cross init` writes, selects the hook described in [Hooks](reference.md#hooks); without it the hook prints whole tracks), `layers` (the limits, thresholds and literature terms of that hook), `startup_track`, `recall_words` (a regular expression that matches prompts that make the hook show the state again), `state_dir` and `scene_log` (where the hooks keep their state and the log of the rules they showed). `native_track` defaults to `"auto"`, which leaves out the state of a track that Claude Code loads by itself (see [Hooks](reference.md#hooks)). Set it to `"off"` to show the usual state block. `ledger` defaults to `true`. Set it to `false` to stop saving and replaying statements. Set `hook.layers.literature_words` to an array of words such as `["paper", "論文"]` to replace the English and Japanese defaults. DOIs and arXiv IDs count with any list. |
| `record` | | `confirm_similar` (`true`, which `memo-cross init` writes, makes `record decide` stop when an active decision of the project covers the same subject) and `similar_min` (the share of the new decision's words that such a decision has, 0.5 by default). `archive` (`true` makes every `record` write cut the track's state and to-do items to their first sentences and move the full text to `ARCHIVE.md`, as `record archive` does; off by default). |
| `index_dir` | a per-user directory under the system's temporary directory | Directory for the reference index, a SQLite file built from the records. Keep it on a local disk. |
| `sessions` | `~/.claude`, `~/.codex` | Client directories whose past sessions are searched (`projects/` for Claude Code, `sessions/` for Codex), keyed by `claude` and `codex`. |
| `scenes`, `domain_rules`, `core_rules` | | Rules for the hooks (see [Hooks](reference.md#hooks)). |
| `keywords` | `keywords.tsv` inside `store` (`memo-cross init` sets it) | Path of the keywords table, or a list of paths. Keywords help search find records and hooks call them up (see [Hooks](reference.md#hooks)). |

A `project` source also takes `"dated": false` (skip the dated working directories), a `bookshelf` source `"pages"` (the directory for extracted PDF text), and a `harness` source `"decisions_project"` (the project whose decisions the harness's own skills and rules cite by number alone, such as `D12`).

### Existing notes

[migrate.md](migrate.md) gives the step-by-step procedure for bringing existing projects in. This section describes the settings that it uses.

In each project root, keep the project track in `AGENTS.md` and the log in `LOG.md`. In `DECISIONS.md`, use `## Decisions` as the default heading or use `##` topic headings and choose one with `--topic` when recording a decision. Begin each constraint under `## Constraints` with an ID such as `S1` or `S2`, after any list marker. Claude Code v2.1.277 and later load `AGENTS.md` themselves when no `CLAUDE.md` is in the working directory or above it. In a project that has a `CLAUDE.md`, or with an earlier version, add a line containing `@AGENTS.md` to the `CLAUDE.md`.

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

Other heading keys include `track_purpose`, `track_constraints`, `decision_heading`, `rejected_heading` and `must_heading`. `affects_label` changes the incident field written and checked by memo-cross. Keys such as `hook_head` and `decision_written` override output templates. The vocabulary table in [words.py](../src/memo_cross/words.py) lists all keys and their preset values. Overrides are nonempty strings. Preserve the placeholders of a message template and the capture groups of a parsing pattern when overriding them. The vocabulary applies to all sources in one config, so select the one that matches their existing files.

Check your configuration and try a search with a word from your own notes.

```bash
memo-cross check
memo-cross search "a word from your own notes"
```

Run `memo-cross check --records` for additional checks of record formatting and references.

## Connect an agent

Use `memo-cross setup claude` or `memo-cross setup codex` to preview the hook settings and the skill installation. Add `--apply` to make the changes. Setup registers the Python that runs it (`python -m memo_cross`), so the client finds memo-cross without the virtual environment on its PATH. It keeps existing hook entries, and saves a `.bak` copy of each settings file the first time it changes the file. Use `--config PATH` to pass a memo-cross configuration to the hooks. Restart the client to load the changes and review the new hooks in Codex when prompted.

Setup honors `CLAUDE_CONFIG_DIR` and `CODEX_HOME` when set. memo-cross has no server to register: the agent runs the `memo-cross` command from its shell. If an earlier version registered an MCP server, setup tells you how to remove it.

To set up by hand, copy the skill so that the agent knows how to read the hook's blocks and which command to run:

```bash
mkdir -p ~/.claude/skills && cp -r skills/memo-cross ~/.claude/skills/   # Claude Code
mkdir -p ~/.codex/skills && cp -r skills/memo-cross ~/.codex/skills/     # Codex
```

Hooks for Claude Code (`~/.claude/settings.json`):

```json
{"hooks": {
  "SessionStart": [{"matcher": "startup|clear|compact|resume", "hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "PreToolUse": [{"matcher": "Bash|Read|Edit|Write|NotebookEdit|Agent|AskUserQuestion|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "PostToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "PreCompact": [{"hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "memo-cross hook claude"}]}]
}}
```

For Codex (`~/.codex/hooks.json`, with `hooks = true` under `[features]` in `~/.codex/config.toml`), use the `SessionStart`, `UserPromptSubmit` and `PreToolUse` entries from the example above, with `memo-cross hook codex` as the command and `Bash|exec_command|apply_patch` as the `PreToolUse` matcher. Add `"additionalContextLimit": 8000` to the `SessionStart` and `UserPromptSubmit` handlers, because Codex replaces a hook's context over about 2,500 tokens with a preview by default (`memo-cross setup codex` writes it).

From the cloned repository, preview a prompt that names the configured petase-path project and a subsequent tool call:

```bash
memo-cross hook codex --dry-run --prompt 'Check the IRC jobs of petase-path' --cwd "$PWD" --tool-command 'sbatch irc_ts1.sh'
```

## Daily upkeep

To run the daily upkeep (`memo-cross nightly`) from cron at 03:30, replace `/path/to/venv/bin/python` with the Python that has memo-cross installed:

```cron
30 3 * * * /path/to/venv/bin/python -m memo_cross nightly > /dev/null 2>&1
```
