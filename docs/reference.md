# CLI, Configuration & Hook Reference

English | [日本語](reference.ja.md) · [README](../README.md) · [Guide](guide.md)

## 1. Global options

```bash
labmemo [--version | -V] [--config PATH] [--space NAME] <COMMAND> ...
```

- `--config PATH`: path to personal configuration file (default: `~/.config/labmemo/config.json` or `$LABMEMO_CONFIG`).
- `--space NAME`: target vault (`personal`, a mounted vault name such as `chem-lab`, or `all` for searches across personal and non-isolated shared vaults; inside a shared vault, `all` is that vault alone). When omitted, `labmemo` selects the vault containing the current working directory (`personal` by default). A project in another vault is written only with `--space NAME`, as `<vault>/<project>`, or by the path of its directory. A project name takes precedence over an alias, and a name that matches no project is an error.
- Option names are written in full: an abbreviation such as `--conf` is an error.

## 2. Primary commands (10 commands)

### `labmemo init`
Initialize the personal configuration or, with `--shared`, a team vault.

```bash
labmemo init [--shared DIR] [--isolated] [--language {en,ja}] [--user NAME] [--json]
```

- Without `--shared`: writes the personal configuration (`0600`). An existing configuration is kept, and the options that had no effect are named.
- `--shared DIR`: creates the vault (`02775` directories, a sticky `03775` `inbox/`, a `0664` config, and a `.gitignore` for the lock files of `labmemo` when the vault has none), then prints the vault's group and the `labmemo join` command to run next. The vault belongs to the group of its directory; change it with `chgrp -R GROUP DIR`.
- `--isolated` requires `--shared` and creates an NDA vault closed to users outside its group (`02770`, `03770`). The isolation takes effect on each account that joins the vault. `init`, `join`, and `check` warn when the root or `inbox/` of an isolated vault is open to other users; they change no mode.
- File modes afterwards: `labmemo` keeps the mode of every existing file and directory. A new one follows the umask, becomes group-writable inside a setgid group-writable directory, and is never more open than its parent directory.

### `labmemo join`
One-command onboarding for lab and team members: create the personal configuration if missing and mount a shared or isolated NDA vault (an NFS directory or a local Git clone).

```bash
labmemo join <DIRECTORY> [--name NAME] [--isolated] [--language {en,ja}] [--user NAME] [--dry-run] [--json]
```

- `DIRECTORY` must hold `.labmemo/config.json`; a vault is created with `labmemo init --shared DIRECTORY`.
- The vault name is the directory name or `--name`, in ASCII letters, digits, `-`, and `_`. A name already mounted from another directory is refused.
- A vault whose own configuration sets `isolated` is mounted as isolated without the flag.
- `join` names the personal projects that lie inside the vault; they are ignored from then on and belong to the vault.

### `labmemo setup`
Preview, apply, or uninstall passive three-event hooks, `skills/labmemo/SKILL.md`, and custom `skills/` links for coding agent clients. Dry-run unless `--apply` is passed.

```bash
labmemo setup {claude,codex,agy,all} [--apply] [--uninstall] [--json]
```

| Client | Hook configuration target | Skill synchronization target |
|---|---|---|
| `claude` | `${CLAUDE_CONFIG_DIR:-~/.claude}/settings.json` (`SessionStart`, `UserPromptSubmit`, `PreToolUse` + `claude-md-and-agents-md`) | `${CLAUDE_CONFIG_DIR:-~/.claude}/skills/<name>` |
| `codex` | `${CODEX_HOME:-~/.codex}/hooks.json` (`SessionStart`, `UserPromptSubmit`, `PreToolUse`; trusted once in `/hooks`) | `~/.agents/skills/<name>` |
| `agy` | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/hooks.json` (`"labmemo"` group: `SessionStart`, `PreInvocation`, `PreToolUse`) | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/skills.json` + `skills/labmemo/SKILL.md` |

- `--apply` checks the files of every client before the first write. Before its first change to a client file it keeps a copy as `<file>.bak` (`<file>.<n>.bak` when a backup exists) and prints the path.
- The hooks start the `labmemo` that ran `setup`, by absolute path, with `--config` when a configuration other than the default is in use. After reinstalling `labmemo` in another location, run `labmemo setup all --apply` again; Codex then asks to trust the changed hooks in `/hooks`.
- `--uninstall` removes only the hooks, skill file, and links that `setup` installed, and restores the earlier value of the Claude Code option for loading `AGENTS.md`.
- A `SKILL.md` installed by labmemo 0.1 and not edited since is replaced or removed, also by `--uninstall`.
- A skill of a shared vault that resolves outside the vault is not linked. `agy` reads whole directories, so a shared skills directory that holds such a skill is not registered for it.

### `labmemo project`
Register project directories, list the vaults visible from the current session and their sources, or mount shared and NDA vaults.

```bash
labmemo project add [DIRECTORY] [--name NAME] [--alias ALIAS]... [--domain DOMAIN] [--json]
labmemo project list [--json]
labmemo project space [list] [--json]
labmemo project space add <NAME> <DIRECTORY> [--isolated] [--dry-run] [--json]
```

- A project name takes ASCII letters, digits, `-`, and `_`, because record IDs carry it. For any other directory name, pass `--name` and keep the directory name with `--alias` (any text without `/` and `:`).
- `project add` refuses a name or alias held by another project of the vault (without regard to case), a personal project inside a mounted vault (register it with `--space <vault>`), and a directory inside an isolated vault that is not joined.
- Adding the same directory again keeps its aliases and domains and adds the new ones. When `projects` names a `projects.tsv` registry, add the row to that table by hand.
- `project space add` mounts a vault under the rules of `join`.

### `labmemo search`
BM25 full-text search across decisions, rejections, constraints, statuses, open work, logs, incidents, notes, know-how, rules, and bookshelves within clearance-visible vaults. A hit in the extracted text of a bookshelf document points to its line in `.pages/*.txt`. A query that is a DOI returns only records that hold the whole DOI.

```bash
labmemo search [QUERY ...] [-p|--project PROJECT] [-k|--kind KIND] [-s|--status STATUS] [-n|--limit N] [--json]
```

- `--kind`: `decision`, `rejection`, `constraint`, `status`, `todo`, `log`, `incident`, `note`, `knowhow`, `rule`, `shelf` (all bookshelf items, including custom categories), `paper`, `thesis`, `slides`, `poster`, `document`, `form`, or any custom bookshelf category slug (such as `grant`).
- `--status`: `active` (default), `pending` (a held decision: `[Pending]`, `〔保留〕`, or `- status: pending`), `superseded`, `retracted`, `all`.
- `-p`, `-k`, and `-s` take one value each: a repeated filter or an unknown kind is an error.

### `labmemo show`
Inspect one or more record IDs (`solubility-qsar:D3`, `chem-lab/mol-prep:D-20261220-bob-4c1e`), a project name or root directory, or the past-failure rules of a file or subdirectory. Defaults to the current directory's project when no target is given. Record IDs match without regard to letter case.

```bash
labmemo show [TARGET ...] [--history] [--refs] [--task TEXT] [--command CMD] [--brief] [--json]
```

- `--history`: print chronological `replaces` / `corrects` lineage for a decision.
- `--refs`: print outgoing references, records that cite or depend on the target, and active decisions that depend on it indirectly (through `depends`, up to 3 hops across visible vaults).
- `--task TEXT` / `--command CMD`: on a project target, append task-matched records and the text of matching `scenes.tsv` task rules (within `max_chars`; complete with `--json`).
- `--brief`: omit purpose and state for compact subagent handoffs. Without it, `show PROJECT` prints every constraint.

### `labmemo record`
Atomically update Markdown records under an `fcntl.lockf` lock and incrementally refresh the target vault's SQLite index. Shared vaults default to distributed IDs (`D-YYYYMMDD-user-hash`, checked against the IDs already in the project); personal projects default to sequential `D<n>`.

```bash
labmemo record decide <PROJECT> <SUMMARY> [QUOTE] [--by {user,agent}] [--by-agent] [--title TITLE] [--topic TOPIC] \
  [--replaces IDS] [--corrects IDS] [--depends|--rests-on IDS] [--evidence TEXT] [--reopen-when TEXT] \
  [--keywords WORDS] [--git-id | --sequential-id] [--json]
labmemo record reject <PROJECT> <PROPOSAL> <REASON> [--reopen-when TEXT] [--json]
labmemo record retract <PROJECT> <DECISION_ID> <REASON> [--json]
labmemo record done <PROJECT> <NUMBER> [--json]
labmemo record log <PROJECT> <TITLE> <LINE> [LINE ...] [--json]
labmemo record incident [--minor] <PROJECT> <TITLE> [LINE ...] [--rule TEXT] [--on PATH]... [--affects TEXT] [--json]
labmemo record note {knowhow,rule,note} <TITLE> [--body TEXT|-] [--project PROJECT] [--on PATH] [--json]
labmemo record shelf <FILE> [--type TYPE] [--title TITLE] [--slug SLUG] \
  [--summary TEXT] [--external-only] [--json]
```

- `--replaces`, `--corrects`, and `record retract` take decision IDs of the target project only. A held entry takes neither `--replaces` nor `--corrects`: record it without them and replace the old decision once it is decided.
- A decision is held by starting its summary with `[Pending]` (or `〔保留〕`). A status word alone (`Pending`, `Replaced`, `Retracted`, ...) is refused as `--title`.
- `--by agent` marks an autonomous choice; a quote given with it is stored as `(agent) "..."`. `--topic` files the decision under the heading of that exact name and adds the heading when it is missing. A `--depends` ID that does not exist is saved with a warning.
- `--keywords` stores words that recall the decision: `labmemo search` matches them, and when a prompt contains two of them, the hook points to the decision in one line. They are kept in `knowledge/keywords.tsv` unless `keywords` is configured.
- `record incident` without `--minor` requires `--rule` and `--on` (repeat `--on` for several paths; `--on none` when no path applies); `--minor` takes neither. An `--on` target covers the files below it, and a directory may be created later.
- `record note --on` reads a relative path from the `--project` root, or from the current directory when `--project` is omitted.
- `record` and `check --tidy` refuse a record file, `log/`, or `knowledge/` that is a link leading out of its vault (in a shared vault, also out of its own directory): `record` stops with an error, and `--tidy` lists the project as skipped and moves nothing.
- A record file that is not UTF-8 is refused and left unchanged, and a file keeps its line ends. With `--json`, `write_warnings` lists a keyword or index update that failed after the record was saved; the exit code stays `0`.
- `record shelf` refuses a slug taken by another document (pass `--slug`). Filing the same file again, also after editing it, updates its item: `--title` and `--summary` replace what `record shelf` wrote for you, and the header fields and text you added to `SUMMARY.md` stay. In a shared vault, an item that another member filed keeps its title and summary; your `--summary` is added below with your name and the date. To replace the original of such an item, put the new file into the item folder and file that copy with `--type` and `--slug <folder>`.
- In a shared vault, `record shelf` checks the whole document for credentials and private paths: text and HTML files, every part of `.docx`, `.pptx`, and `.xlsx`, and the pages of a PDF when `pypdf` is installed. Images, PDF attributes and annotations, a PDF without `pypdf`, and other binary formats are filed unchecked. `--external-only` refuses an original under a home directory, a personal project, or an isolated vault. A text file that is not UTF-8 and an Office document that unpacks to more than 64 MB are refused. A document named like a directory that indexing skips (`cache`, `state`, `inbox`, ...) is filed under that name with `_doc` appended.

### `labmemo promote`
Sanitize and promote an active personal record (`solubility-qsar:D3`, `doc:knowhow-...`, `slides:slides/...`) or an entire personal project into a mounted shared vault. Stages a proposal bundle in `<shared>/inbox/` by default, accepts an `inbox/` proposal with `--accept`, or writes immediately with `--direct`. Dry-run unless `--apply` is passed.

```bash
labmemo promote <TARGET> --to <SHARED_SPACE> [--project SHARED_PROJECT] [--direct] [--apply] [--json]
labmemo promote --to <SHARED_SPACE> --list [--json]
labmemo promote --to <SHARED_SPACE> --accept <PROPOSAL> [--apply] [--json]
```

- Inside a shared vault, name the source with `--space personal`. An isolated vault is neither a source nor a destination. A record is promoted once: while its copy is active in the destination, a second promotion is refused.
- A proposal ID ends in a hash of the proposal's content. A proposal changed after it was staged is not listed and cannot be accepted; propose again. `--list` and the preview show control characters as visible escapes and name the owner of the proposal file.
- `--accept` takes a proposal ID listed by `--list`, applies it once, and records the acceptance in `inbox/accepted/`. The accepted record names the proposer in `by:`. A proposal can be accepted from a Git clone with another directory or mount name.
- An item or project already present in the destination is an error. A promoted project carries `AGENTS.md`, `DECISIONS.md`, and `LOG.md`, and its name must be usable in record IDs (pass `--project NAME` otherwise). A promoted decision keeps the premises that exist in the destination vault and lists the others as not copied; the preview warns about bare IDs such as `D1` in its text, which would point to records of the destination. A promoted rule whose `on:` path lies in the personal project is mapped to the same path in `--project`.

### `labmemo check`
Refresh visible per-vault SQLite indexes and verify workspace directories, shared-config safety, pending `inbox/` proposals, duplicate record IDs, record files that are not UTF-8, stale premises (`depends` on inactive/missing decisions), superseded citations, and rule target paths. A mounted vault that is out of view because its configuration is missing, unreadable, or wrong is named with the reason.

```bash
labmemo check [--tidy] [--json]
```

- `--tidy` (the vault of the working directory; `--space NAME` or `--space all` selects others): rotate dated prior-month `LOG.md` entries to `log/YYYY-MM.md`, archive oldest unreferenced `State` bullets when `AGENTS.md` exceeds 8192 bytes, extract searchable text into `.pages/*.txt` for bookshelf documents (`.pptx`, `.docx`, `.xlsx`, `.html`, `.md`, and `.pdf` when `pypdf` is installed; in a shared vault, only originals inside the vault), and delete its own index files unused for 7 days (never those of the current configuration, files of other programs, or an index in use) and session files idle for 30 days. It prints the files it changed, by kind.

### `labmemo hook`
Client hook adapter reading hook event JSON on `stdin`, plus `--dry-run` preview mode. Fails open with exit code `0` on unexpected errors so a coding session is never interrupted; the latest failure is kept in `hook-error.log` under the state directory.

```bash
labmemo hook {claude,codex,agy} [--dry-run] [--prompt TEXT] [--cwd DIR] [--path FILE] [--command CMD]
```

- `--dry-run` prints what the session start would add; `--prompt` previews references and task rules, and `--path` and `--command` preview file rules and task rules. An error exits with code `2`.
- `SessionStart` reads the record files as they are; later events reuse an index up to 30 seconds old.
- A block that leaves something out ends with a visible mark and the command that shows the rest (`… 3 more: labmemo show PROJECT`). Without a usable state directory, blocks repeat instead of being shown once.
- On `agy`, rules found at `PreToolUse` reach the agent at its next model invocation.

## 3. Configuration schema

### Personal `~/.config/labmemo/config.json`

| Key | Type | Description |
|---|---|---|
| `user` | `string` | Recorder identifier written to `- by:` (default: `$LABMEMO_USER` or OS login name) |
| `language` | `"en" \| "ja"` | Language for newly scaffolded headings (`parse` always accepts both languages) |
| `projects` | `object \| string` | Map `{name: path \| {path, aliases, domains}}` or path to a `projects.tsv` registry |
| `spaces` | `object` | Optional mounted shared/NDA vaults `{name: "/shared/chem-lab" \| {"path": "/nda/x", "isolated": true}}` (omitted in solo personal setups) |
| `isolated` | `boolean` | Optional clearance isolation flag for NDA vaults (unneeded in personal setups) |
| `skills` | `string[]` | Personal custom skill directories (`skills/<name>/SKILL.md`) synced by `labmemo setup` |
| `bookshelves` | `string[]` | Bookshelf directories containing `<type>/<slug>/SUMMARY.md` (`ABSTRACT.md` or `CATALOG.tsv`) |
| `shelf_types` | `string[]` | Optional custom bookshelf category slugs added alongside the 6 built-in categories (`paper`, `thesis`, `slides`, `poster`, `document`, `form`) |
| `knowledge` | `string[]` | Cross-project Markdown note directories (`~/.labmemo/knowledge` by default) |
| `rules` | `string[]` | Always-indexed global or domain rule Markdown files |
| `excludes` | `string[]` | Directories, or globs such as `~/notes/private*`, excluded from indexing across all vaults (personal exclusions always win) |
| `max_chars` | `integer` | Maximum characters emitted by a single hook invocation (default: `2400`) |

Advanced optional keys for multi-project lab harnesses: `scenes` (`scenes.tsv` paths), `keywords` (`keywords.tsv` paths), `core_rules`, `domain_rules` (`{domain: path}`), `restricted_lists` (paths hidden when `LABMEMO_WORKER=1`), `keep_prompts` (`bool`, default `true`: prompt excerpts are kept per vault for the replay after compaction; `false` keeps none), `state_dir`, `index_dir` (host-local index directory), and `path_aliases`.

A configuration written by labmemo 0.1 is read as it is: `store` and `exclude_paths` (globs included) keep their effect, and `"write_project_files": false` stops `record` with a message, because labmemo 0.2 keeps records in the project directory.

### Shared `<shared_dir>/.labmemo/config.json`

Permitted keys: `language`, `isolated`, `projects`, `skills`, `bookshelves`, `shelf_types`, `knowledge`, `rules`, `scenes`, `keywords`, `excludes` (and legacy `sources`). All paths inside a shared configuration must be relative to `<shared_dir>` and resolve inside it; personal or execution keys (`user`, `spaces`, `judge`, `sessions`, `cache_dir`, `state_dir`, `index_dir`, `restricted_lists`) are stripped with a warning. Any other key is ignored with a warning, a non-boolean `isolated` isolates the vault, and a configuration that is missing or cannot be read leaves the vault empty and isolated until it is repaired.

### Environment variables and host-local SQLite storage

- `LABMEMO_CONFIG`: override path to personal `config.json`.
- `LABMEMO_USER`: override recorder name.
- `LABMEMO_CACHE_DIR` / `LABMEMO_INDEX_DIR`: override host-local directory holding per-vault SQLite files (`vault-<space>-<hash>-v2.sqlite`, `0700` dir / `0600` DB in OS local temp directory; network mounts such as NFS, Lustre, GPFS, and SMB, which are recognized on Linux, are skipped automatically so SQLite WAL never runs over a network filesystem). An existing directory named here keeps its mode and is used only when no other user can write to it; `check` warns when the named directory is not used. A directory that cannot be written is skipped. When no private local directory can be written, `search`, `show`, and the hook read an existing index and say on stderr that the results may be out of date; other commands, and these three when no index exists, stop with an error that names this variable.
- `LABMEMO_WORKER`: when non-empty (`1`), hides paths listed in `restricted_lists` from worker subagents. A bookshelf item is hidden as a whole (summary, extracted pages, and pointers) when its original or its directory is listed.

## 4. Per-vault SQLite graph & FTS5 model

Each vault's local SQLite file is disposable and rebuilt automatically from Markdown and extracted page text on `mtime_ns` / `size` change (`files`, `records`, `records_fts`, `pages`, `edges`, `rules`, `names`, `keywords`, `scenes`, `duplicates`). Typed edges in `edges(src_id, rel, dst_id)`:

- `replaces`, `corrects`: marks the target decision `superseded` (a `pending` decision replaces nothing). They are read from the indented attributes, and in the older one-line syntax only from its fixed positions; a phrase such as `replaces D1` in the text or in a quotation is no relation. A relation that names only part of a decision (`part of D1`, `D1 の一部`) leaves that decision active and is recorded as a mention.
- `depends`: marks the source decision `stale_premise = 1` whenever its target (within the same vault or a mounted shared vault) is missing, `pending`, `superseded`, or `retracted`.
- `mentions`: explicit record references (`mol-prep:D2`, `D3`), filtering out chemical and grade tokens (`DFT-D3`, `D3(BJ)`, `vitamin D3`) and scientific labels (`Table S2`, `D2 receptor`, `S1 pocket`).
- `cites_doi`: extracted DOIs (`10.xxxx/...`) and `arxiv:...` identifiers.
- `rule_on`: links an incident to its project-relative `On:` file or directory, and a rule note to its `on:` path (relative to the vault root, or absolute).

The ID of a log entry or incident (`solubility-qsar:log:2026-12-25:f93ad6`) is derived from its date and heading, as in labmemo 0.1: it stays the same when the text is edited, when entries are added above, and when the entry is rotated into `log/YYYY-MM.md`, and changes only with the heading. Entries with the same date and heading are numbered from the bottom of the file (`~2`).
