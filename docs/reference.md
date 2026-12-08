# Reference

English | [日本語](reference.ja.md)

## Hooks

<img src="figures/session-hooks.svg" alt="One session as a chat: naming a project injects its state; naming another project or asking about a paper adds one-line references; a web search for a paper on the shelf gets the copy on the shelf; an ordinary prompt adds nothing; a question covered by a decision is handed back; an sbatch command gets its scene's rules; a turn that ends after a refused tool call is handed back once to record the incident; and after a compaction the hook restores the state, what the user said and the decisions recorded in the session." width="830">

Hooks inject context into the conversation without a tool call. Each injected block begins with `memo-cross:`. An ordinary prompt gets nothing. The hook resolves names through a reference index, a SQLite file in `index_dir` that `memo-cross` commands and a detached child process of the hook rebuild when the records change.

### Context the hooks add

- **State.** Injects a project's purpose, its two newest status entries, its to-dos and its constraints from the track (`AGENTS.md`), followed by the number of active decisions and how to list them (6,000 characters at most). For a project in a domain with shared rules, the state also carries the lines that the domain's rules file holds for that project (for example, lines from the harness's research rules). The state shows the track's last modification date and, like the text output of `recall`, tells the agent to report disagreements among records, files or code, decisions and constraints.
  - *Start of work:* A session starts work on a project when a prompt names it while no project is in work (up to two projects), when a later prompt moves to it ("next, petase-md", "back to petase-path"), or when a tool writes a project file outside its decision, log and archive records.
  - *After a compaction:* Injects a short state for the projects still in work: the title line, the constraints and the domain's rules from the track, and the decision lookup. It keeps the current directory's project and drops projects last touched before the previous compaction. The constraints and rules that concern what the user said since the previous compaction appear in full, ranked by relevance, up to `compact_state_max` characters per track (1,500 by default); the rest appear as their ID and leading phrase.
  - *Repeated state:* A resume brings back the conversation as it was, so the hook injects again only the states whose track has changed since it last gave them. A prompt that asks about past decisions ("do you remember", "what did we decide", or 「覚えてる？」 with `"language": "ja"`; set a custom pattern with `"hook": {"recall_words": "…"}`) injects the state again; a changed file does not.
  - *Stage plans:* A `PLAN.md` named in the track's to-dos appears once per context, and only for a project that the session has written in. A session start, including after a compaction, resets this history; a resume keeps it.
- **Rules.** Injects the lines under a matching scene's `## Required rules` heading right before the tool call, once per context, and again in full with the next matching call after a compaction.
  - *Later calls:* Every later call that matches the scene's `operation` gets the rules again in short form: one line per rule with only its instruction (for an incident line "what went wrong → what to do", only the part after the arrow; parentheses that hold a date are left out). The short forms of one call share `op_max` characters (400 by default).
  - *Triggers and subagents:* A prompt that matches a scene's `prompt` gets the rules with the next tool call. A matching request to a subagent (Claude Code's `Agent` tool) is handed back once with the rules, so that the agent writes what applies into the request. When matching project names in a shell call, the hook skips the `memo-cross` executable name and keeps its arguments.
- **References.** When a prompt names another project, a knowledge file, a skill or a decision number (`D12`, `petase-path:D12`), injects one line for each, with the path to read (five lines and 600 characters at most). Decision references show the recorded date; file references show the file's modification date when known and when it fits alongside the references already selected.
  - *Papers and shelves:* A named paper or shelf gets a line when the prompt also contains a literature term such as `paper` or `論文`, a DOI or an arXiv ID. A paper can match by record name, a distinctive word in its title, DOI or arXiv ID. A web search, a web fetch or a download command that names a paper on the shelf gets the same line before it runs.
  - *Keywords table:* With a keywords table (`"keywords"` in the config), a prompt or a request to a subagent that contains a record's keyword also gets that record's line. The table has one line per record: its ID (`petase-path:D12`, `skill:sbatch`, or any ID that `memo-cross search` prints), a tab, and the keywords separated by commas. A line for `project:petase-md` gives that project's one-line reference without putting the project in work; the decisions and constraints of a project are called up only while the project is in work. One keyword calls a record up; `keyword_hits` under `hook.layers` asks for more, as one number or per kind of record (`{"skill": 1, "project": 1, "*": 2}`). `record decide … --keywords "a, b"` adds the new decision's line to the table that has the project's lines, or else to the first table.
- **Past failures.** When a tool call changes a file or runs a script, injects one line per conversation with the counts and the newest record of failed or partial attempts or incidents for that file. A call that runs memo-cross itself gets no such line for its own executable and arguments. The agent reads all of them with `memo-cross precheck FILE`.
- **Questions.** Before the agent asks the user a question (Claude Code's `AskUserQuestion`), compares the question and its options with the active decisions, rejections and constraints of the projects in work and, at a higher threshold, with those of the other projects and the shared rules. Decisions recorded as the agent's own choice are left out, because they do not speak for the user. When a record covers the question, the hook hands the question back once with up to three lines of records; the same question asked again goes through.
- **Statements.** By default, saves each prompt and each answer to a question verbatim, up to 4,000 characters each, in a file next to the session's state (`<state_dir>/hook/<session>.ledger.jsonl`, readable only by you). After a compaction, replays them oldest first (4,000 characters at most, newer statements taking priority) with the IDs of the decisions recorded during the session. Set `"hook": {"ledger": false}` to stop saving and replaying statements. `memo-cross statements` shows the files' count, size and dates; add `--delete` to remove files older than 30 days by last modification time. Before a compaction in Claude Code, the hook also adds the always-on rules' Compact Instructions to the summary instructions.
- **Unrecorded failures.** When a Claude turn ends after a sign of failure (a tool call refused by a guard, or the agent's own words admitting an error) without recording an incident, the hook asks the agent once to record it or to explain why the failure does not qualify as an incident.

### Configuration and modes

- **Mode.** Without `"hook": {"mode": "layers"}`, the hook prints a named project's whole track with the index of its decisions and has no references, question check or statements.
- **Startup track.** At startup, the hook does not show the state of the project that contains the working directory, because the client loads that project's `AGENTS.md` itself (Claude Code v2.1.277 and later read it directly when no `CLAUDE.md` is in the working directory or above it, and through an `@AGENTS.md` line when one is). Set `"hook": {"startup_track": true}` to show it at startup as well.
- **Limits and thresholds.** `"hook": {"layers": {…}}` changes the limits (`state_max`, `state_entries`, `compact_state_max`, `rule_max`, `op_max`, `ref_lines`, `ref_max`, `ledger_max`) and the thresholds of the question check (`ask_work`, `ask_other`, `ask_units`, `ask_lines`).
- **Harness sources.** If you use a `harness` source, enable either the harness's own hooks or memo-cross's, not both.
- **agy.** agy's hooks have no prompt or compaction event and cannot add context at a tool call. The hook takes the prompt from the first model call of a turn (`PreInvocation`), and adds the context of the prompt and of the tool calls since the previous model call before the next model call. A refused tool call gets `"decision": "deny"` with the reason; any other call gets no output, so agy's own approval applies.

### The client's own memory

- **Tracks that Claude Code loads.** Claude Code (v2.1.277 or later) reads the `AGENTS.md` of the directory a session starts in, and of the directories above it, by itself, and loads it again after a compaction. For such a track, the hook prints one line that names the file, the decision lookup and the domain's rules in place of the state. The hook decides this from the files: the track is in the directory the session started in or above it, and no `CLAUDE.md`, `.claude/CLAUDE.md` or `CLAUDE.local.md` there or above takes its place (your own `~/.claude/CLAUDE.md` does not count, and one in the project's directory that imports `@AGENTS.md` keeps the track loaded).
- **Projects below the session's directory.** Claude Code attaches the track of a project below the session's directory when the agent reads a file there. For such a track, the hook prints a line that says so in place of the state, with the decision lookup and the domain's rules, and the short state after a compaction. This holds when no `CLAUDE.md`, `.claude/CLAUDE.md` or `CLAUDE.local.md` takes its place in the project's directory or in the session's directory and above.
- **Exceptions and Codex.** A track that Claude Code's `claudeMdExcludes` names gets the state. Set `"hook": {"native_track": "off"}` to print the state anyway, for example with an older Claude Code or a changed **Project instructions** setting. Codex and agy sessions get the usual state.
- **Auto memory.** Claude Code's auto memory keeps notes the agent writes in `~/.claude/projects/<project>/memory/`, per repository and per machine, and when enabled loads the first 200 lines or 25 KB of `MEMORY.md`, whichever comes first. Codex's generated memories live under `$CODEX_HOME` and are off by default. memo-cross does not read or write either client's memory store. Keep binding decisions and rules in the project files by recording them as decisions with `memo-cross record`.

### Scenes and shared rules

A scene pairs its triggers with a file whose `Required rules` section holds its rules. A `harness` source takes its scenes from `scenes.tsv`. You can define additional scenes in the config:

```json
"scenes": [{"name": "sbatch", "prompt": "sbatch|submit", "command": "sbatch", "paths": ["*.slurm"],
            "operation": "^Bash .*\\bsbatch\\s", "step": "each:\\bsinfo\\b",
            "projects": "*", "rules": "~/work/petase-path/RULES.md#Jobs"}]
```

- `prompt` and `command`: regular expressions, matched case-insensitively.
- `paths`: globs matched against the name or the whole path of a file that a tool reads or writes.
- `rules`: a file path, optionally followed by `#` and the title of the section that holds the `Required rules` heading.
- `operation` (`操作` in `scenes.tsv`): `[n,…:]REGEX`, matched against one line per tool call, `<tool name> <target>`. The target is the shell command, the file paths, `Agent <type> <description>`, `Skill <name>`, or the query or URL. The leading numbers choose the rules that the short form gives (all without them). A scene can have several entries with the same name and rules file, one per group of operations.
- `step` (`手順`): `[stop:][each:|context:]REGEX`, matched against the same line: the step that the operations need, which `memo-cross eval --scenes` counts. With `context` (the default) the step must come earlier in the context; with `each:`, before every operation. With `stop:` the hook refuses an operation without its step and gives the step and the scene's rules as the reason. A compaction or a new context needs the step again; a prompt that starts a skill (`/write …`) counts as the step `Skill write`.
- `projects`: `*`, a comma-separated list of project names, or `domain=<name>`. A scene with project names applies only to those projects: named in the prompt, shown earlier in the session, or holding the files the work touches.

A domain's shared rules come from `"domain_rules": {"<domain>": "<file>"}` (the harness's `RESEARCH.md` for its research domain), and the always-on rules from `"core_rules": "<file>"` (the harness's `AGENTS.md`).

### Context for worker agents

To give a worker agent the project's context, pass its request on stdin to `memo-cross brief <dir> -` and prepend the output to the request. The output gives the project's constraints, how to look up its decisions, and the rules of the scenes that match the request.

## Command line

<img src="figures/agent-commands.svg" alt="Commands run by the agent: memo-cross search and recall look up records; memo-cross record decide, incident and done write decisions with the user's words, the agent's own choices, incidents and finished to-dos into the project's files; memo-cross reconcile lists records to check against the files; and memo-cross note rule proposes a shared rule, which the user approves with memo-cross review." width="830">

### Setup and projects

| Command | Description |
|---|---|
| `init [--store DIR] [--harness DIR] [--language en\|ja] [--force]` | Writes a config file that sets the store, adds an existing harness as a source, or chooses the language. `--force` overwrites an existing config. |
| `add [DIR] [--name NAME] [--alias A]… [--domain D]…` | Registers a directory (default: the working directory) as a project. Adds one line to the config's `sources` and keeps the rest of the file as written; writes `DECISIONS.md` and `LOG.md` with their headings when they are missing. A directory that is already registered keeps its config line, and a name that another project uses changes nothing. |
| `setup claude\|codex [--apply] [--config PATH]` | Previews or installs the user-level hooks and skill. |
| `check [--records]` | Reports counts and problems. Flags a project with `AGENTS.md` alongside `CLAUDE.md`, `.claude/CLAUDE.md` or `CLAUDE.local.md` when none imports `@AGENTS.md`, and tracks over Claude Code's guidance of 200 lines or Codex's default limit of 32 KiB for the full chain of instruction files. With `--records`, also flags references to line numbers in `LOG.md`, incidents of the past 14 days without an `Affects:` line, `DECISIONS.md` files over 16 KB with neither topics nor an index, broken references and references to replaced decisions. |

### Search and lookup

| Command | Description |
|---|---|
| `recall PROJECT [--task TEXT] [--command CMD] [--path FILE] [--json]` | Prints the project's state, the rules of the scenes that the command or path hits, and one line for each record that the task names or matches: up to eight of the project's own, the skills whose name or stated purpose fits the task (scoring at least a third of the best one), the shared rules and knowledge entries that have two or more of the task's words and at least a fifth of all its words, and up to four from other projects. Skills and shared rules have no fixed number; relevance decides. `--json` returns the matching records with their text. |
| `search QUERY [-p PROJECT] [-k KIND] [-s STATUS] [-n LIMIT] [--json]` | Searches by Japanese or English words, IDs such as `petase-path:D12`, titles, or keywords in the table. Without `-p`, searches all projects, the shared rules, the skills and the papers. With an empty query, `-p` or `-k` lists the matching records in order (decisions by number). |
| `read ID… [--history] [--json]` | Prints each record's current text, read again from its file, and its revision. `--history` also prints the records it replaced and any records that replaced it. |
| `refs TARGET`, `refs --check`, `refs --cites FILE [--edges]`, `refs --used-in PAPER [--edges]`, `map [words]`, `decisions PROJECT [--offset N]` | Shows references, map rows and the list of active decisions. |
| `history PROJECT D<n>`, `lines words… [--limit N]`, `related DIR` | Shows the chain of replacements, corrections and retractions around a decision; searches the active decision, rejection and constraint lines and the log entries (earlier months included) of every project, newest first among equal matches; or lists the active decisions of other projects on the subject of the text on stdin (what `record` shows after a decision). |
| `papers words…`, `papers --update`, `sessions [-q TEXT] [--codex]`, `shelf catalog`, `shelf check INBOX` | Full-text search of papers, PDF text extraction, search of past sessions, writing the shelf's `CATALOG.tsv`, and a check of new PDFs against the shelf. |
| `precheck FILE… [--json]` | Prints, for each file, its recorded attempts and the incidents that name it, newest first. |

Search splits runs of kanji or katakana into overlapping two-character pieces and matches whole ASCII words. The scores of notes (records of kind `note`, such as those from dated directories) are multiplied by 0.7, because notes are numerous and long. Superseded, retracted and retired records appear only when you name their status with `-s`.

### Recording and review

| Command | Description |
|---|---|
| `note KIND TITLE [--project P] [--body TEXT\|-] [--conditions TEXT] [--source ID\|PATH] [--supersedes ID] [--key KEY]` | Writes `knowhow`, `rule` or `note` into the store and returns up to three related records of other projects. A retry with the same `--key` and input returns what the first call wrote. |
| `record decide PROJECT "decision" ("words" [--by user] \| --by agent) [--topic T] [--title T] [--keywords "a, b"] [--replaces D<n> \| --corrects D<n> \| --beside D<n>]`<br>`record keywords ID "a, b"`<br>`record reject PROJECT "proposal" "reason"`<br>`record retract PROJECT D<n> "reason"`<br>`record done PROJECT N`<br>`record log PROJECT "title" "line"…`<br>`record incident PROJECT "title" "line"… --affects "search: result"`<br>`record incident --minor PROJECT "title"`<br>`record attempt PROJECT FILE "what was tried" failed\|partial\|worked`<br>`record index PROJECT [--dry-run] [--move-replaced]`<br>`record archive PROJECT`<br>`rotate [--month YYYY-MM] [--min-age SECONDS] LOG.md…` | Write into project files (see [Project file updates](records.md#project-file-updates)). `--by agent` records the agent's choice without requiring the user's words. `record keywords ID "a, b"` adds keywords to an existing record. |
| `review ID STATE` | Sets the review status of a store record such as a proposed rule (see [Rule approval](records.md#rule-approval)). |

### Maintenance, hooks and evaluation

| Command | Description |
|---|---|
| `nightly [--no-rotate] [--no-catalog] [--out FILE]` | Runs the daily upkeep in one run: moves earlier months out of each `LOG.md`, writes each shelf's `CATALOG.tsv`, and reports decision lines still in `DECISIONS.md` that a later decision replaces or corrects in its text, references to replaced decisions, broken references, record-form problems and incident-review due dates. It uses word overlap to list pairs of active decisions on the same subject, groups of similar incidents, and decisions or constraints across projects that could become shared rules, and shows the number of entries in the default `memo-cross reconcile` worklist. The report also goes to `<state_dir>/nightly.txt`, or to the `--out` file. A log entry titled `incident review` (`memo-cross record log PROJECT "incident review" …`) records a review. |
| `reconcile [PROJECT] [--limit N] [--json]` | Lists, without changing anything, the current records to check against their sources, across all configured projects if `PROJECT` is omitted. Current records are the active decisions, the constraints, and the state and to-do items of the track; the log, dated notes and replaced decisions are history and are left out. Flags a record that names a path that no longer exists, a record that names a file (under a configured project or the home directory) modified after the record's date, and an active decision more than 180 days past its date. Lists at most 20 by default: broken paths first, then newer files, then old decisions, with older dates first among ties. Each entry gives its ID, date, reasons and source line; for a track item without an archive ID, the ID opens the enclosing section. `--json` returns the same fields as objects. |
| `statements [--older-than DAYS] [--delete]` | Reports the count, total bytes, oldest and newest modification dates, and how many statement files are older than `DAYS` (default 30). `--delete` removes the selected files in the hook's state directory; `--older-than 0 --delete` removes all statement files there. |
| `visualize [-p PROJECT] [-o FILE] [--open]` | Writes one HTML file, which opens offline, with three views of the records: all projects, a project's timeline, and a map of the references between projects and of the files that the entries name. `-p` puts only that project on the page and opens it at the timeline. The default file is `<state_dir>/visualize.html`. |
| `hook claude\|codex`, `brief DIR [-]` | Runs the hooks, or prints the context to put before a worker's request. |
| `hook claude\|codex --dry-run --prompt TEXT [--cwd DIR] [--tool-command CMD]` | Shows the output, character counts, matches and the entries cut for length for a fresh session without reading or writing its saved state. |
| `eval cases.json`, `eval --scenes [FILE…] [--days N] [--codex] [--json] [--examples K]` | Reports matches and false positives for a list of search cases, or how often the operations of each scene came after its step in recorded sessions. |

## Evaluation

**Search cases.** `memo-cross eval cases.json` runs a JSON list of search cases such as `[{"query": "IRC", "projects": ["petase-path"], "expect": ["petase-path:D12"]}]`. A case passes when any expected ID is among the top results (5 by default; set with `-k`). A case with an empty `expect` list should return nothing, and any result counts as a false positive.

**Scene compliance.** `memo-cross eval --scenes` replays recorded sessions and reports, for each scene entry that has both an `operation` and a `step`, how many operations came after the step. It reads the FILEs given, or else the transcripts of the last N days (7 by default) in the directories of `sessions`: Claude Code's sessions and their subagents, or with `--codex` Codex's rollouts. Tool calls are read as the hook reads them; each transcript is one context, and a compaction starts a new one. The output gives each entry's scene, operation pattern, operations, those after the step, the share and the number of transcripts, with up to K operations without the step (3 by default) as `file:line` and the operation. `--json` prints the rows as objects. Before a release, run `memo-cross eval --scenes --days 7` and compare the shares with the previous release.

## Development

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests
```

The tests use a fictional two-project layout in `tests/fixtures/` and temporary directories.
