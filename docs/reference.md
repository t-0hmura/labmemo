# CLI, Configuration & Hook Reference

English | [日本語](reference.ja.md) · [README](../README.md) · [Guide](guide.md)

## 1. Global options

```bash
labmemo [--version | -V] [--config PATH] [--space NAME] <COMMAND> ...
```

- `--config PATH`: path to personal configuration file (default: `~/.config/labmemo/config.json` or `$LABMEMO_CONFIG`).
- `--space NAME`: target vault (`personal`, a mounted vault name such as `chem-lab`, or `all` for searches across personal and non-isolated shared vaults). When omitted, `labmemo` selects the vault containing the current working directory (`personal` by default).

## 2. Primary commands (10 commands)

### `labmemo init`
Initialize a personal configuration (`0600`) or a shared/NDA vault (`02775` directories, `03775` sticky `inbox/`, `0664` config).

```bash
labmemo init [--shared DIR] [--isolated] [--language {en,ja}] [--user NAME] [--json]
```

### `labmemo join`
One-command onboarding for lab and team members: create personal configuration if missing and mount a shared or isolated NDA vault directory (NFS mount or local Git clone).

```bash
labmemo join <DIRECTORY> [--name NAME] [--isolated] [--language {en,ja}] [--user NAME] [--dry-run] [--json]
```

### `labmemo setup`
Preview, apply, or uninstall passive three-event hooks, `skills/labmemo/SKILL.md`, and custom `skills/` links for coding agent clients. Dry-run by default; creates `.bak` backups when `--apply` modifies existing client files.

```bash
labmemo setup {claude,codex,agy,all} [--apply] [--uninstall] [--json]
```

| Client | Hook configuration target | Skill synchronization target |
|---|---|---|
| `claude` | `${CLAUDE_CONFIG_DIR:-~/.claude}/settings.json` (`SessionStart`, `UserPromptSubmit`, `PreToolUse` + `claude-md-and-agents-md`) | `${CLAUDE_CONFIG_DIR:-~/.claude}/skills/<name>` |
| `codex` | `${CODEX_HOME:-~/.codex}/hooks.json` + `config.toml` (`[features] codex_hooks = true`) | `~/.agents/skills/<name>` |
| `agy` | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/hooks.json` (`"labmemo"` group: `SessionStart`, `PreInvocation`, `PreToolUse`) | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/skills.json` + `skills/labmemo/SKILL.md` |

### `labmemo project`
Register project directories, list configured vaults and sources, or mount shared and NDA vaults.

```bash
labmemo project add [DIRECTORY] [--name NAME] [--alias ALIAS ...] [--domain DOMAIN] [--json]
labmemo project list [--json]
labmemo project space [list] [--json]
labmemo project space add <NAME> <DIRECTORY> [--isolated] [--dry-run] [--json]
```

### `labmemo search`
BM25 full-text search across decisions, rejections, constraints, statuses, open work, logs, incidents, notes, know-how, rules, and bookshelves within clearance-visible vaults.

```bash
labmemo search [QUERY ...] [-p|--project PROJECT] [-k|--kind KIND] [-s|--status STATUS] [-n|--limit N] [--json]
```

- `--kind`: `decision`, `rejection`, `constraint`, `status`, `todo`, `log`, `incident`, `note`, `knowhow`, `rule`, `shelf` (all bookshelf items, including custom categories), `paper`, `thesis`, `slides`, `poster`, `document`, `admin`, or any custom bookshelf category slug (such as `grant`).
- `--status`: `active` (default), `superseded`, `retracted`, `all`.

### `labmemo show`
Inspect one or more record IDs (`solubility-qsar:D3`, `chem-lab/mol-prep:D-20261220-bob-4c1e`), a project name/directory, or a file path's applicable past-failure rules. Defaults to the current directory's project when no target is given.

```bash
labmemo show [TARGET ...] [--history] [--refs] [--task TEXT] [--command CMD] [--brief] [--json]
```

- `--history`: print chronological `replaces` / `corrects` lineage for a decision.
- `--refs`: print outgoing edges, incoming citations, and recursive active dependents (up to 3 hops across visible vaults).
- `--task TEXT` / `--command CMD`: on a project target, append task-matched records and matching `scenes.tsv` task rules.
- `--brief`: omit long status prose for compact subagent handoffs.

### `labmemo record`
Atomically update Markdown records under an `fcntl.lockf` lock and incrementally refresh the target vault's SQLite index. Shared vaults default to collision-free distributed IDs (`D-YYYYMMDD-user-hash`); personal projects default to sequential `D<n>`.

```bash
labmemo record decide <PROJECT> <SUMMARY> [QUOTE] [--by {user,agent}] [--by-agent] [--title TITLE] [--topic TOPIC] \
  [--replaces IDS] [--corrects IDS] [--depends|--rests-on IDS] [--evidence TEXT] [--reopen-when TEXT] \
  [--keywords WORDS] [--git-id] [--sequential-id] [--json]
labmemo record reject <PROJECT> <PROPOSAL> <REASON> [--reopen-when TEXT] [--json]
labmemo record retract <PROJECT> <DECISION_ID> <REASON> [--json]
labmemo record done <PROJECT> <NUMBER> [--json]
labmemo record log <PROJECT> <TITLE> <LINE> [LINE ...] [--json]
labmemo record incident [--minor] <PROJECT> <TITLE> [LINE ...] [--rule TEXT] [--on PATH ...] [--affects TEXT] [--json]
labmemo record note {knowhow,rule,note} <TITLE> [--body TEXT|-] [--project PROJECT] [--on PATH] [--json]
labmemo record shelf <FILE> [--type TYPE] [--title TITLE] [--slug SLUG] \
  [--summary TEXT] [--external-only] [--json]
```

### `labmemo promote`
Sanitize and promote a personal record (`solubility-qsar:D3`, `doc:knowhow-...`, `slides:slides/...`) or an entire personal project into a mounted shared vault. Stages a proposal bundle in `<shared>/inbox/` by default, accepts an `inbox/` proposal with `--accept`, or writes immediately with `--direct`. Dry-run unless `--apply` is passed.

```bash
labmemo promote <TARGET> --to <SHARED_SPACE> [--project SHARED_PROJECT] [--direct] [--apply] [--json]
labmemo promote --to <SHARED_SPACE> --list [--json]
labmemo promote --to <SHARED_SPACE> --accept <PROPOSAL> [--apply] [--json]
```

### `labmemo check`
Refresh visible per-vault SQLite indexes and verify workspace directories, shared-config safety, pending `inbox/` proposals, stale premises (`depends` on inactive/missing decisions), superseded citations, and rule target paths.

```bash
labmemo check [--tidy] [--json]
```

- `--tidy`: rotate prior-month `LOG.md` entries to `log/YYYY-MM.md`, archive oldest unreferenced `State` bullets when `AGENTS.md` exceeds 8192 bytes, extract searchable text into `.pages/*.txt` for bookshelf documents (`.pptx`, `.docx`, `.xlsx`, `.html`, `.md`, and `.pdf` when `pypdf` is installed), and prune stale local SQLite files (>7 days) and session files (>30 days).

### `labmemo hook`
Client hook adapter reading hook event JSON on `stdin`, plus `--dry-run` preview mode. Fails open with exit code `0` on unexpected errors so a coding session is never interrupted.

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
| `shelf_types` | `string[]` | Optional custom bookshelf category slugs added alongside the 6 built-in categories (`paper`, `thesis`, `slides`, `poster`, `document`, `admin`) |
| `knowledge` | `string[]` | Cross-project Markdown note directories (`~/.labmemo/knowledge` by default) |
| `rules` | `string[]` | Always-indexed global or domain rule Markdown files |
| `excludes` | `string[]` | Directories excluded from indexing across all vaults (personal exclusions always win) |
| `max_chars` | `integer` | Maximum characters emitted by a single hook invocation (default: `2400`) |

Advanced optional keys for multi-project lab harnesses: `scenes` (`scenes.tsv` paths), `keywords` (`keywords.tsv` paths), `core_rules`, `domain_rules` (`{domain: path}`), `restricted_lists` (paths hidden when `LABMEMO_WORKER=1`), `keep_prompts` (`bool`, default `true`), `state_dir`, and `path_aliases`.

### Shared `<shared_dir>/.labmemo/config.json`

Permitted keys: `language`, `isolated`, `projects`, `skills`, `bookshelves`, `shelf_types`, `knowledge`, `rules`, `scenes`, `keywords`, `excludes` (and legacy `sources`). All paths inside a shared configuration must be relative to `<shared_dir>` and resolve inside it; personal or execution keys (`user`, `spaces`, `judge`, `sessions`, `cache_dir`, `state_dir`, `index_dir`, `restricted_lists`) are stripped with a warning.

### Environment variables and host-local SQLite storage

- `LABMEMO_CONFIG`: override path to personal `config.json`.
- `LABMEMO_USER`: override recorder name.
- `LABMEMO_CACHE_DIR` / `LABMEMO_INDEX_DIR`: override host-local directory holding per-vault SQLite files (`vault-<space>-<hash>-v2.sqlite`, `0700` dir / `0600` DB in OS local temp directory; network mounts such as NFS, Lustre, GPFS, and SMB are skipped automatically so SQLite WAL never runs over a network filesystem).
- `LABMEMO_WORKER`: when non-empty (`1`), hides paths listed in `restricted_lists` from worker subagents.

## 4. Per-vault SQLite graph & FTS5 model

Each vault's local SQLite file is disposable and rebuilt automatically from Markdown on `mtime_ns` / `size` change (`files`, `records`, `records_fts`, `edges`, `rules`, `names`, `keywords`, `scenes`). Typed edges in `edges(src_id, rel, dst_id)`:

- `replaces`, `corrects`: marks the target decision `superseded`.
- `depends`: marks the source decision `stale_premise = 1` whenever its target (within the same vault or a mounted shared vault) is missing, `superseded`, or `retracted`.
- `mentions`: explicit record references (`mol-prep:D2`, `D3`), filtering out chemical and grade tokens (`DFT-D3`, `D3(BJ)`, `vitamin D3`).
- `cites_doi`: extracted DOIs (`10.xxxx/...`) and `arxiv:...` identifiers.
- `rule_on`: links an incident or rule record to its project-relative `On:` file or directory.
