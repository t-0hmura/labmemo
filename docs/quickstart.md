# Quick start

English | [日本語](quickstart.ja.md)

These six steps leave your agent reading the state of your project before it answers, writing down the decisions you make, and repeating the rule you wrote after a failure the next time it touches the file that failed. In the outputs below, `~` stands for your home directory.

## 1. Installation

[uv](https://docs.astral.sh/uv/) keeps the tool in its own environment and downloads Python if it is missing. `pipx install research-mem` and `pip install research-mem` work the same way.

```bash
uv tool install research-mem
research-mem init
```

```text
research-mem: wrote ~/.config/research-mem/config.json (store ~/.research-mem)
```

Add `--language ja` for Japanese records, output and help. The hook commands written in step 4 carry the absolute path of this installation, so the client needs no virtual environment of its own.

## 2. Your project

A project is a directory with three Markdown files: `AGENTS.md` for the purpose, state, next steps and constraints, `DECISIONS.md` for the decisions and `LOG.md` for what happened. `research-mem add` registers the directory and writes the three files with their headings when they are missing.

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

The project's name is the directory's name; `--name NAME` gives it another one, which a directory name with spaces needs. Write a line or two under each heading of `AGENTS.md`, in the words you would use to a colleague:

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

The hook reads these four headings by name, and a line that starts with `S` and a number under `Constraints` becomes a record of its own. `research-mem check` reads the configuration and reports what it finds.

```bash
research-mem check
```

```text
config ~/.config/research-mem/config.json: 1 projects, 4 records
hook: no record yet (it is written the next time a client runs it)
no problems
```

## 3. The context the agent receives

`--dry-run` prints what the hook adds to a prompt, without a client.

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

The working directory above is the home directory, not the project. Inside the project Claude Code reads `AGENTS.md` by itself, and the hook gives one line that names the file and the decision lookup in place of the state; the state comes when the work moves to another project or a prompt names one.

## 4. The agent's connection

`setup` prints what it would change and the command that applies it. Use `codex` or `agy` in place of `claude` for those clients.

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

Claude Code can install the same hooks and skill as a plugin instead; [setup.md](setup.md#plugin) has that route and the manual one.

Restart the client, and ask it for what it was given:

```text
Summarize the state and the constraints of search-api from what research-mem gave you.
```

An answer that names the nightly rebuild and the request bodies means the project is registered and read. What the hook adds on its own is what step 3 printed. From here on, work as usual and name the project in your prompts.

## 5. A recorded decision

Tell the agent what you decided, in your own words, and it writes the line. The command behind it takes the project, the decision and the words you used:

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

Records go to one of two places, and the command says which:

| Record | Command | Location |
|---|---|---|
| A decision, an entry of the log, a constraint or a state of one project | `record` | That project's `DECISIONS.md`, `LOG.md` and `AGENTS.md`, as Markdown lines you can read and edit |
| Knowledge, a rule or a scene that holds across projects | `note` | The store, `~/.research-mem`, one file per record |

A rule proposed with `note rule` starts as a candidate, and `research-mem review ID active` is where you accept it; the other kinds of note are active as written. [records.md](records.md) has the kinds and the formats of both places.

## 6. A rule from a failure

When something goes wrong, record it with the file it concerns and the one sentence that would have prevented it.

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

From now on the rule reaches the agent before it edits or runs that file, once in each conversation:

```text
research-mem: rules for this file or directory (from past incidents)
- Name the database file in the migration command before running it (~/work/search-api/migrate.py · search-api:log:2026-12-11:ab76ba)
```

`research-mem precheck PATH` lists the rules and the recorded failures of a file or a directory on demand:

```bash
research-mem precheck ~/work/search-api/migrate.py
```

```text
~/work/search-api/migrate.py
  2026-12-11 rule: Name the database file in the migration command before running it · search-api:log:2026-12-11:ab76ba
  2026-12-11 incident: The migration dropped the live index · search-api:log:2026-12-11:ab76ba
```

`--error "part of the error output"` records the rule against an error message instead: it comes back whenever a tool call fails with that text, whichever file it was.

A rule can also belong to a kind of work rather than to one file. A scene names its triggers — words of a prompt, a command, file patterns — and a file whose `Required rules` section holds its rules. [examples/config.example.json](../examples/config.example.json) defines two, with their rules in [examples/RULES.md](../examples/RULES.md); the first gives this to the agent before `alembic upgrade head` runs:

```text
research-mem: rules for the scene migration, instructions only (full text in the "Required rules" section of ~/work/search-api/RULES.md under "Migrations")
migration:1 name the database file in the migration command before running it.
migration:2 rebase the new migration onto the current head before committing it.
```

The second scene refuses the release commands until a `pytest` call has been made in the same conversation, with `"step": "stop:each:\\bpytest\\b"`. [reference.md](reference.md#scenes-and-shared-rules) has the whole scene syntax.

## Next pages

- [setup.md](setup.md): the configuration keys, the hooks of each client written by hand, and the daily `nightly` run.
- [records.md](records.md): what a decision, a rule, an incident and a note look like, and how an agent is meant to write them.
- [reference.md](reference.md): every command, the commands you run yourself first.
- [migrate.md](migrate.md): an existing workspace of many projects, taken over with `init --harness`.
