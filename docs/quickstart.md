# Quick start

English | [日本語](quickstart.ja.md)

After these six steps, your agent will read your project's state before answering, record the decisions you make, and receive rules from past failures before editing or running the affected files again. In the outputs below, `~` stands for your home directory.

## 1. Installation

Install `research-mem` and initialize its configuration. [uv](https://docs.astral.sh/uv/) installs the tool in an isolated environment and downloads Python if needed; `pipx install research-mem` and `pip install research-mem` also work.

```bash
uv tool install research-mem
research-mem init
```

```text
research-mem: wrote ~/.config/research-mem/config.json (store ~/.research-mem)
```

Pass `--language ja` to `research-mem init` for Japanese records, output, and help. The hook commands written in step 4 use the absolute path to this installation, so your client needs no virtual environment of its own.

## 2. Your project

A project is a directory with three Markdown files: `AGENTS.md` (purpose, current state, to-dos, and constraints), `DECISIONS.md` (decisions), and `LOG.md` (events and incidents). `research-mem add` registers the directory and creates any missing files with their default headings.

```bash
cd ~/work/search-api                  # mkdir -p it first for a new project
research-mem add .
```

```text
research-mem: registered ~/work/search-api as search-api in ~/.config/research-mem/config.json
research-mem: wrote ~/work/search-api/DECISIONS.md
research-mem: wrote ~/work/search-api/LOG.md
research-mem: wrote ~/work/search-api/AGENTS.md
```

By default, the project takes the directory's name; use `--name NAME` to set a custom one (required if the directory name contains spaces). Add a line or two under each heading in `AGENTS.md`, phrased as you would explain it to a colleague:

```markdown
# search-api

## Purpose

A small service that answers full-text queries over the team's documents.

## State

- The index is rebuilt nightly from the document store.

## To-do

1. Measure the query latency at 100 queries per second.

## Constraints

S1 Keep request bodies out of the logs.
```

The hook reads these four headings by name, and each line under `Constraints` starting with `S` and a number becomes an individual record. Run `research-mem check` to verify your configuration:

```bash
research-mem check
```

```text
config ~/.config/research-mem/config.json: 1 projects, 4 records
hook: no record yet (it is written the next time a client runs it)
no problems
```

## 3. The context the agent receives

Use `--dry-run` to preview what the hook adds to a prompt without running a client:

```bash
research-mem hook claude --dry-run --prompt "Where did we leave the index in search-api?" --cwd ~
```

```text
Hook output: 511 characters total

## UserPromptSubmit (511 characters, limit 9500)
research-mem: state of project search-api (~/work/search-api/AGENTS.md) · updated 2026-12-11
If a record, the files or code, a decision and a constraint disagree, report it.
# search-api

## Purpose

A small service that answers full-text queries over the team's documents.

## State
- The index is rebuilt nightly from the document store.

## To-do

1. Measure the query latency at 100 queries per second.

## Constraints

S1 Keep request bodies out of the logs.

## Matched projects
- search-api
```

The command above sets the working directory for the preview to your home directory. Inside the project directory, Claude Code reads `AGENTS.md` on its own, so instead of repeating the full state, the hook outputs a single line referencing the file and how to look up decisions. The hook injects the state when work moves to another project or a prompt names one.

## 4. The agent's connection

`setup` previews the changes for your client and shows the command to apply them. Replace `claude` with `codex` or `agy` for those clients.

```bash
research-mem setup claude
```

```text
Install the research-mem skill in ~/.claude/skills/research-mem
Set up hook entries in ~/.claude/settings.json
No changes applied. To apply them, run research-mem setup claude --apply
```

```bash
research-mem setup claude --apply
```

For Claude Code, you can install the same hooks and skill as a plugin instead; see [setup.md](setup.md#plugin) for both plugin and manual setup.

Restart your client and ask it to summarize what it received:

```text
Summarize the state and the constraints of search-api from what research-mem gave you.
```

If the answer mentions the nightly rebuild and keeping request bodies out of the logs, the project is registered and the agent has read its state. Step 3 previews what the hook itself adds. From here on, work as usual and mention the project by name in your prompts.

## 5. A recorded decision

Tell the agent what you decided in your own words, and it will record it for you. Under the hood, it runs `research-mem record decide` with the project, the decision, and your exact words—which you can then query with `research-mem search`:

```bash
research-mem record decide search-api "Index the documents with SQLite FTS5" "Use SQLite FTS5 for the index."
```

```text
Current decisions under ## Decisions: none
Added to DECISIONS.md (~/work/search-api/DECISIONS.md):
D1 2026-12-11 · Index the documents with SQLite FTS5 · "Use SQLite FTS5 for the index."
```

```bash
research-mem search "FTS5"
```

```text
search-api:D1  [decision/active] Decisions
    Index the documents with SQLite FTS5 · "Use SQLite FTS5 for the index."
    ~/work/search-api/DECISIONS.md:4  (matched: fts5)
total: 1
```

Records are stored in one of two places, depending on the command. The command reports where it wrote the record:

| Record | Command | Location |
|---|---|---|
| Project-specific decisions, log entries, constraints, or state | `record` | The project's `DECISIONS.md`, `LOG.md`, or `AGENTS.md`, as editable Markdown lines |
| Cross-project knowledge, rules, or scenes | `note` | The central store (`~/.research-mem`), one file per record |

Rules proposed with `note rule` start as candidates until you approve them with `research-mem review ID active`; all other notes are active immediately. See [records.md](records.md) for all record types and formats.

## 6. A rule from a failure

When something goes wrong, record the incident with the affected file and a one-sentence rule that would have prevented it:

```bash
research-mem record incident search-api "The migration dropped the live index" \
  "The migration ran without a database file and rebuilt the index from nothing." \
  --on ~/work/search-api/migrate.py \
  --rule "Name the database file in the migration command before running it" \
  --affects none "one script"
```

```text
Added an entry to LOG.md (~/work/search-api/LOG.md):
## 2026-12-11 incident: The migration dropped the live index
- The migration ran without a database file and rebuilt the index from nothing.
- Rule: Name the database file in the migration command before running it
- On: ~/work/search-api/migrate.py
- Affects: none (one script)
```

From now on, the agent receives this rule once per conversation before editing or running that file:

```text
research-mem: rules for this file or directory (from past incidents)
- Name the database file in the migration command before running it (~/work/search-api/migrate.py · search-api:log:2026-12-11:ab76ba)
```

Use `research-mem precheck PATH` to list the rules and recorded attempts and incidents for a file or directory on demand:

```bash
research-mem precheck ~/work/search-api/migrate.py
```

```text
~/work/search-api/migrate.py
  2026-12-11 rule: Name the database file in the migration command before running it · search-api:log:2026-12-11:ab76ba
  2026-12-11 incident: The migration dropped the live index · search-api:log:2026-12-11:ab76ba
```

Passing `--error "part of the error output"` attaches the rule to an error message instead: the rule is surfaced whenever a tool call fails with matching text, regardless of the file.

Rules can also apply to a type of work—called a *scene*—rather than a single file. A scene defines triggers (prompt keywords, commands, or file patterns) and points to a file whose `Required rules` section holds the rules. [examples/config.example.json](../examples/config.example.json) defines two example scenes with rules in [examples/RULES.md](../examples/RULES.md). The first injects these rules before `alembic upgrade head` runs:

```text
research-mem: rules for the scene migration, instructions only (full text in the "Required rules" section of ~/work/search-api/RULES.md under "Migrations")
migration:1 name the database file in the migration command before running it.
migration:2 rebase the new migration onto the current head before committing it.
```

The second scene uses `"step": "stop:each:\\bpytest\\b"` to block release commands until a `pytest` call has been made in the same conversation. See [reference.md](reference.md#scenes-and-shared-rules) for the full scene syntax.

## Next pages

- [setup.md](setup.md): Configuration keys, manual hook setup for each client, and the daily `nightly` job.
- [records.md](records.md): Formats for decisions, rules, incidents, and notes, and how agents should write them.
- [reference.md](reference.md): Full command reference, starting with the commands you run directly.
- [migrate.md](migrate.md): Migrating an existing multi-project workspace with `init --harness`.
