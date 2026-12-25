# CLI, Configuration & Hook Reference

English | [日本語](reference.ja.md) · [README](../README.md) · [Guide](guide.md)

## 1. Global options

```bash
labmemo [--version | -V] [--config PATH] [--space NAME] <COMMAND> ...
```

- `--config PATH`: path to personal configuration file (default: `~/.config/labmemo/config.json` or `$LABMEMO_CONFIG`).
- `--space NAME`: target vault (`personal`, a mounted vault name such as `chem-lab`, or `all` for searches across personal and non-isolated shared vaults; inside a shared vault, `all` is that vault alone). When omitted, `labmemo` selects the vault containing the current working directory (`personal` by default). A project in another vault is written only with `--space NAME`, as `<vault>/<project>`, or by the path of its directory. A project name takes precedence over an alias, and a name that matches no project is an error.

## 2. Primary commands (10 commands)

### `labmemo init`
Initialize a personal configuration (`0600`) or, with `--shared`, a team vault (`02775` directories, a sticky `03775` `inbox/`, and a `0664` config). `--isolated` requires `--shared` and creates an NDA vault closed to users outside its group (`02770`, `03770`). A vault without a `.gitignore` gets one that lists the lock files of `labmemo`. `init`, `join`, and `check` warn when the root or `inbox/` of an isolated vault is open to users outside its group; they change no mode. Afterwards `labmemo` keeps the mode of every existing file and directory; a new one follows the umask, becomes group-writable inside a setgid group-writable directory, and is never more open than its parent directory.

```bash
labmemo init [--shared DIR] [--isolated] [--language {en,ja}] [--user NAME] [--json]
```

### `labmemo join`
One-command onboarding for lab and team members: create personal configuration if missing and mount a shared or isolated NDA vault directory (NFS mount or local Git clone). A vault whose own configuration sets `isolated` is mounted as isolated without the flag. A name already mounted from another directory is refused; pass `--name`. `join` names the personal projects that lie inside the vault; they are ignored from then on and belong to the vault.

```bash
labmemo join <DIRECTORY> [--name NAME] [--isolated] [--language {en,ja}] [--user NAME] [--dry-run] [--json]
```

### `labmemo setup`
Preview, apply, or uninstall passive three-event hooks, `skills/labmemo/SKILL.md`, and custom `skills/` links for coding agent clients. Dry-run by default. `--apply` keeps a `.bak` copy of a client file from before its first change. The hooks start the `labmemo` that ran `setup`, by absolute path, so run `labmemo setup all --apply` again after reinstalling `labmemo` in another location (Codex then asks to trust the changed hooks in `/hooks`). A configuration chosen with `--config` or `LABMEMO_CONFIG` is written into the hook command. `--uninstall` removes only the hooks, skill file, and links that `setup` installed, and restores the earlier value of the Claude Code option for loading `AGENTS.md`. A skill of a shared vault that resolves outside the vault is not linked; `agy` reads whole directories, so a shared skills directory that holds such a skill is not registered for it.

```bash
labmemo setup {claude,codex,agy,all} [--apply] [--uninstall] [--json]
```

| Client | Hook configuration target | Skill synchronization target |
|---|---|---|
| `claude` | `${CLAUDE_CONFIG_DIR:-~/.claude}/settings.json` (`SessionStart`, `UserPromptSubmit`, `PreToolUse` + `claude-md-and-agents-md`) | `${CLAUDE_CONFIG_DIR:-~/.claude}/skills/<name>` |
| `codex` | `${CODEX_HOME:-~/.codex}/hooks.json` (`SessionStart`, `UserPromptSubmit`, `PreToolUse`; trusted once in `/hooks`) | `~/.agents/skills/<name>` |
| `agy` | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/hooks.json` (`"labmemo"` group: `SessionStart`, `PreInvocation`, `PreToolUse`) | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/skills.json` + `skills/labmemo/SKILL.md` |

### `labmemo project`
Register project directories, list the vaults visible from the current session and their sources, or mount shared and NDA vaults.

```bash
labmemo project add [DIRECTORY] [--name NAME] [--alias ALIAS]... [--domain DOMAIN] [--json]
labmemo project list [--json]
labmemo project space [list] [--json]
labmemo project space add <NAME> <DIRECTORY> [--isolated] [--dry-run] [--json]
```

- `project add` refuses a name or alias held by another project of the vault, without regard to case (pass `--name`), and a personal project inside a mounted vault (register it with `--space <vault>`). Adding the same directory again keeps its aliases and domains and adds the new ones. When `projects` names a `projects.tsv` registry, add the row to that table by hand.

### `labmemo search`
BM25 full-text search across decisions, rejections, constraints, statuses, open work, logs, incidents, notes, know-how, rules, and bookshelves within clearance-visible vaults. A hit in the extracted text of a bookshelf document points to its line in `.pages/*.txt`.

```bash
labmemo search [QUERY ...] [-p|--project PROJECT] [-k|--kind KIND] [-s|--status STATUS] [-n|--limit N] [--json]
```

- `--kind`: `decision`, `rejection`, `constraint`, `status`, `todo`, `log`, `incident`, `note`, `knowhow`, `rule`, `shelf` (all bookshelf items, including custom categories), `paper`, `thesis`, `slides`, `poster`, `document`, `form`, or any custom bookshelf category slug (such as `grant`).
- `--status`: `active` (default), `pending` (a held decision: `[Pending]`, `〔保留〕`, or `- status: pending`), `superseded`, `retracted`, `all`.

### `labmemo show`
Inspect one or more record IDs (`solubility-qsar:D3`, `chem-lab/mol-prep:D-20261220-bob-4c1e`), a project name or root directory, or the past-failure rules of a file or subdirectory. Defaults to the current directory's project when no target is given. Record IDs match without regard to letter case.

```bash
labmemo show [TARGET ...] [--history] [--refs] [--task TEXT] [--command CMD] [--brief] [--json]
```

- `--history`: print chronological `replaces` / `corrects` lineage for a decision.
- `--refs`: print outgoing references, records that cite or depend on the target, and active decisions that depend on it indirectly (through `depends`, up to 3 hops across visible vaults).
- `--task TEXT` / `--command CMD`: on a project target, append task-matched records and matching `scenes.tsv` task rules.
- `--brief`: omit long status prose for compact subagent handoffs.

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
- `record` and `check --tidy` refuse a record file, `log/`, or `knowledge/` that is a link leading out of its vault (in a shared vault, also out of its own directory): `record` stops with an error, and `--tidy` lists the project as skipped and moves nothing.
- `--keywords` stores words that recall the decision: when a prompt contains two of them, the hook points to the decision in one line. They are kept in `knowledge/keywords.tsv` unless `keywords` is configured.
- A record file that is not UTF-8 is refused and left unchanged. With `--json`, `write_warnings` lists a keyword or index update that failed after the record was saved; the exit code stays `0`.
- `record incident` without `--minor` requires `--rule` and `--on` (repeat `--on` for several paths; `--on none` when no path applies).
- `record note --on` reads a relative path from the `--project` root, or from the current directory when `--project` is omitted.
- `record shelf` refuses a slug taken by another document (pass `--slug`). Filing the same file again, also after editing it, updates its item: `--title` and `--summary` replace what `record shelf` wrote, and the header fields and text you added to `SUMMARY.md` stay. To update an item that another member filed, replace the original inside the item folder and file that copy with `--type` and `--slug <folder>`. Text files that are not UTF-8 are refused. In a shared vault, `--external-only` refuses an original under a home directory, a personal project, or an isolated vault.

### `labmemo promote`
Sanitize and promote an active personal record (`solubility-qsar:D3`, `doc:knowhow-...`, `slides:slides/...`) or an entire personal project into a mounted shared vault. Stages a proposal bundle in `<shared>/inbox/` by default, accepts an `inbox/` proposal with `--accept`, or writes immediately with `--direct`. Dry-run unless `--apply` is passed.

```bash
labmemo promote <TARGET> --to <SHARED_SPACE> [--project SHARED_PROJECT] [--direct] [--apply] [--json]
labmemo promote --to <SHARED_SPACE> --list [--json]
labmemo promote --to <SHARED_SPACE> --accept <PROPOSAL> [--apply] [--json]
```

- Inside a shared vault, name the source with `--space personal`. An isolated vault is neither a source nor a destination.
- `--accept` takes a proposal ID listed by `--list`, applies it once, and records the acceptance in `inbox/accepted/`.
- An item or project already present in the destination is an error. A promoted project carries `AGENTS.md`, `DECISIONS.md`, and `LOG.md`. A promoted decision keeps the premises that exist in the destination vault and lists the others as not copied. A promoted rule whose `on:` path lies in the personal project is mapped to the same path in `--project`.

### `labmemo check`
Refresh visible per-vault SQLite indexes and verify workspace directories, shared-config safety, pending `inbox/` proposals, duplicate record IDs, stale premises (`depends` on inactive/missing decisions), superseded citations, and rule target paths.

```bash
labmemo check [--tidy] [--json]
```

- `--tidy` (the vault of the working directory; `--space NAME` or `--space all` selects others): rotate prior-month `LOG.md` entries to `log/YYYY-MM.md`, archive oldest unreferenced `State` bullets when `AGENTS.md` exceeds 8192 bytes, extract searchable text into `.pages/*.txt` for bookshelf documents (`.pptx`, `.docx`, `.xlsx`, `.html`, `.md`, and `.pdf` when `pypdf` is installed; in a shared vault, only originals inside the vault), and delete its own index files unused for 7 days (never those of the current configuration, files of other programs, or an index in use) and session files idle for 30 days.

### `labmemo hook`
Client hook adapter reading hook event JSON on `stdin`, plus `--dry-run` preview mode. Fails open with exit code `0` on unexpected errors so a coding session is never interrupted; the latest failure is kept in `hook-error.log` under the state directory. With `--dry-run`, an error exits with code `2`. On `agy`, rules found at `PreToolUse` reach the agent at its next model invocation.

```bash
labmemo hook {claude,codex,agy} [--dry-run] [--prompt TEXT] [--cwd DIR] [--path FILE] [--command CMD]
```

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
| `excludes` | `string[]` | Directories excluded from indexing across all vaults (personal exclusions always win) |
| `max_chars` | `integer` | Maximum characters emitted by a single hook invocation (default: `2400`) |

Advanced optional keys for multi-project lab harnesses: `scenes` (`scenes.tsv` paths), `keywords` (`keywords.tsv` paths), `core_rules`, `domain_rules` (`{domain: path}`), `restricted_lists` (paths hidden when `LABMEMO_WORKER=1`), `keep_prompts` (`bool`, default `true`: prompt excerpts are kept per vault for the replay after compaction; `false` keeps none), `state_dir`, `index_dir` (host-local index directory), and `path_aliases`.

### Shared `<shared_dir>/.labmemo/config.json`

Permitted keys: `language`, `isolated`, `projects`, `skills`, `bookshelves`, `shelf_types`, `knowledge`, `rules`, `scenes`, `keywords`, `excludes` (and legacy `sources`). All paths inside a shared configuration must be relative to `<shared_dir>` and resolve inside it; personal or execution keys (`user`, `spaces`, `judge`, `sessions`, `cache_dir`, `state_dir`, `index_dir`, `restricted_lists`) are stripped with a warning. Any other key is ignored with a warning, a non-boolean `isolated` isolates the vault, and a configuration that is missing or cannot be read leaves the vault empty and isolated until it is repaired.

### Environment variables and host-local SQLite storage

- `LABMEMO_CONFIG`: override path to personal `config.json`.
- `LABMEMO_USER`: override recorder name.
- `LABMEMO_CACHE_DIR` / `LABMEMO_INDEX_DIR`: override host-local directory holding per-vault SQLite files (`vault-<space>-<hash>-v2.sqlite`, `0700` dir / `0600` DB in OS local temp directory; network mounts such as NFS, Lustre, GPFS, and SMB, which are recognized on Linux, are skipped automatically so SQLite WAL never runs over a network filesystem). An existing directory named here keeps its mode and is used only when no other user can write to it; `check` warns when the named directory is not used. When no private local directory is available, commands stop with an error that names this variable.
- `LABMEMO_WORKER`: when non-empty (`1`), hides paths listed in `restricted_lists` from worker subagents.

## 4. Per-vault SQLite graph & FTS5 model

Each vault's local SQLite file is disposable and rebuilt automatically from Markdown and extracted page text on `mtime_ns` / `size` change (`files`, `records`, `records_fts`, `pages`, `edges`, `rules`, `names`, `keywords`, `scenes`, `duplicates`). Typed edges in `edges(src_id, rel, dst_id)`:

- `replaces`, `corrects`: marks the target decision `superseded` (a `pending` decision replaces nothing). They are read from the indented attributes, and in the older one-line syntax only from its fixed positions; a phrase such as `replaces D1` in the text or in a quotation is no relation.
- `depends`: marks the source decision `stale_premise = 1` whenever its target (within the same vault or a mounted shared vault) is missing, `pending`, `superseded`, or `retracted`.
- `mentions`: explicit record references (`mol-prep:D2`, `D3`), filtering out chemical and grade tokens (`DFT-D3`, `D3(BJ)`, `vitamin D3`).
- `cites_doi`: extracted DOIs (`10.xxxx/...`) and `arxiv:...` identifiers.
- `rule_on`: links an incident to its project-relative `On:` file or directory, and a rule note to its `on:` path (relative to the vault root, or absolute).

The ID of a log entry or incident (`solubility-qsar:log:2026-12-25:f93ad6`) is derived from its date, heading, and text: it stays the same when entries are appended or rotated into `log/YYYY-MM.md` and changes when the entry is edited.
