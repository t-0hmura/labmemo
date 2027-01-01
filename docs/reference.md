# labmemo Reference

English | [日本語](reference.ja.md)

## 1. CLI commands (5 groups)

All commands except `hook` support `--json` for machine-readable output.

### Setup and structure
- `labmemo setup [--client claude|codex|agy|all]... [--dir DIR] [--language en|ja] [--home DIR] [--hook-command CMD] [--no-init] [--no-skill] [--no-hook] [--no-prompt] [--copy-skill] [--dry-run]`
  Configure the bundle (default `~/.labmemo/`), link or copy `SKILL.md`, merge lightweight hook settings, and append an idempotent `<!-- labmemo:start -->` … `<!-- labmemo:end -->` instruction block to client global system-prompt files (`~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, `~/.gemini/config/AGENTS.md`). Auto-detects installed clients when `--client` is omitted (or configures all three if none are detected).
- `labmemo init [DIR] [--name NAME] [--title TITLE] [--description DESC] [--language en|ja] [--no-register]`
  Initialize an OKF v0.3 bundle (default `~/.labmemo/`), including `.gitignore` and `.gitattributes`. Pass `--no-register` to skip adding it to `~/.config/labmemo/config.json` (useful before mounting via `bundle add`).
- `labmemo skill-path`
  Print the installed path of the bundled `SKILL.md`.
- `labmemo project add <name> [--dir PATH] [--alias ALIAS]... [--purpose TEXT] [--bundle BUNDLE]`
  Create `projects/<name>/` (`index.md`, `rules/constraints.md`, `decisions/`, `incidents/`, `log.md`) and bind its working directory in `~/.config/labmemo/config.json`. If the project already exists in the bundle, only the local binding is updated, keeping existing values when `--dir` or `--alias` is omitted (works with `--readonly` bundles).
- `labmemo project list` / `labmemo project remove <name> [--bundle BUNDLE]`
  List or unregister project bindings without deleting Markdown files.
- `labmemo bundle add <path> [--name NAME] [--readonly]` / `labmemo bundle list` / `labmemo bundle remove <name>`
  Manage additional OKF v0.3 bundles such as shared laboratory repositories. Re-running `bundle add` on an existing path replaces its stored name and `--readonly` flag.

When two bundles contain a project of the same name, disambiguate with `--bundle BUNDLE` (required for `project add`, which disallows `/` in project names) or `<bundle>/<project>` (used by `status` and other commands, for example `chem-lab/catalyst-study`). Without `--bundle`, `common`, `shelf add`, and `verify` target the bundle for the current working directory if any, otherwise the default bundle. `<ref>` accepts an absolute path, a bundle-relative path, or a unique file stem; `<bundle>:<id>` is accepted by `show` and `verify` only.

### Record
- `labmemo record decide <project> <decision> [quote] [--quote QUOTE] [--topic TOPIC] [--title TITLE] [--slug SLUG] [--description DESC] [--depends REF]... [--evidence TEXT] [--reopen-when TEXT] [--supersedes REF] [--tags TAG]... [--bundle BUNDLE] [--verified]`
  Write `decisions/<topic>/<slug>.md` (defaults to `unverified`; `--verified` requires `--quote` or `--evidence` and marks `verified`, preferring primary sources over earlier decisions when available), normalize `--depends` to bundle-root paths, append to `log.md`, update `index.md`, deprecate `--supersedes` non-destructively, and list dependent active records. The user quote can be passed either positionally or via `--quote`.
- `labmemo record reject <project> <proposal> <reason> [--title TITLE] [--slug SLUG] [--quote QUOTE] [--reopen-when TEXT] [--tags TAG]... [--bundle BUNDLE] [--verified]`
  Write `decisions/rejected/<slug>.md`.
- `labmemo record rule <project|common> <text> [--label LABEL] [--quote QUOTE] [--topic TOPIC] [--bundle BUNDLE] [--verified]`
  Append one invariant constraint bullet to `projects/<project>/rules/constraints.md` (or shared `rules/<topic>.md`; `--verified` requires `--quote`). Verification state is preserved per bullet (unverified bullets carry `[unverified]` until confirmed; `labmemo verify` marks all bullets in the rule file verified).
- `labmemo record incident <project|common> <title> <what> [--slug SLUG] [--cause TEXT] [--resolution TEXT] [--on PATTERN]... [--rule TEXT] [--error SUBSTR] [--tags TAG]... [--bundle BUNDLE]`
  Write `incidents/<slug>.md` for recurring failures, with a prevention rule matched by file path or error text.
- `labmemo record note <project|common> <title> <summary> [--slug SLUG] [--details TEXT] [--quote QUOTE] [--topic TOPIC] [--tags TAG]... [--bundle BUNDLE] [--verified]`
  For `common`, write cross-project know-how notes under root `notes/` (or `notes/<topic>/` with `--topic`); for a project, write research plans, experimental trial and analysis summaries, and protocol notes under `projects/<project>/notes/` (or `projects/<project>/notes/<topic>/` with `--topic`; `--verified` requires `--details` or `--quote`).
- `labmemo record log <project|common> <kind> <summary> [--date YYYY-MM-DD] [--bundle BUNDLE]`
  Append one newest-first bullet to `log.md`.
- `labmemo record conflict <project|common> <title> <summary> --ours TEXT --theirs TEXT [--slug SLUG] [--target PATH] [--tags TAG]... [--bundle BUNDLE]`
  Record an unresolved semantic conflict (`type: Conflict`, `status: draft`) under `conflicts/<slug>.md` so both teammates' agents surface it in project sessions (for `common`: parent-directory session start, `map`, and `check`) until users agree.
- `labmemo record resolve <project|common> <ref> <resolution> [--merged-into REF] [--bundle BUNDLE]`
  Mark a conflict record `status: deprecated` with the agreed resolution (and optional `superseded_by`) after merging.
- `labmemo record retract <project|common> <ref> <reason> [--bundle BUNDLE]`
  Mark a concept `status: deprecated` with `x-labmemo-retracted-reason` without deleting it.
- `labmemo verify <ref> [--quote QUOTE] [--evidence EVIDENCE] [--project P] [--bundle B]`
  Append an agent verification entry (`by: agent/labmemo`) to mark an existing record `verified` after confirmation in user dialogue or against primary sources. Requires the record to already contain a recorded basis or to receive `--quote` / `--evidence` (written into the Markdown file when supplied).

### Recall (pull-first)
- `labmemo map` — overview of configured bundles, projects, record counts (including open conflicts when present), and directory bindings.
- `labmemo status [project]` — show `projects/<name>/index.md`, open conflicts (when present), `rules/constraints.md` body, and the 5 most recent `log.md` entries.
- `labmemo search <query> [--project P] [--bundle B] [--type T]... [--include-deprecated] [--no-logs] [--limit N]` — local lexical SQLite FTS5 search (word + CJK character-bigram tokenization with term-frequency BM25 ranking; expand synonyms or bilingual terms in `<query>` when needed) over records (`--type`: `Decision`, `Rejected`, `Rule`, `Incident`, `Note`, `Conflict`, or bookshelf types), page-indexed bookshelf `pages.txt` (`#pN`), and `log.md`; prints two-line summaries per hit (use `show` for the full record). Queries containing a DOI return exact `doi` edge matches first (exact DOI-only queries omit FTS5 tokenization noise). `--project` excludes bundle-wide records and bookshelf pages; `--type` excludes `log.md`.
- `labmemo show <ref>` — display full record, trust tier, outgoing references, and incoming dependents; also accepts `<path>:<line>` returned by log search hits.
- `labmemo for-path <path> [--error TEXT] [--project P] [--bundle B]` — list active incident prevention rules matching a path or error substring.

### Bookshelf
- `labmemo shelf add [file] [--doi DOI] --topic TOPIC [--type TYPE] [--title TITLE] [--summary TEXT] [--relevance TEXT] [--caveats TEXT] [--citations TEXT] [--slug SLUG] [--tags TAG]... [--external-only] [--no-pages] [--verified] [--bundle B]`
  Create `bookshelf/<topic>/<slug>.md` and, unless `--no-pages` is passed, save extracted page-indexed text from `.pptx`, `.docx`, `.xlsx`, `.html`, `.htm`, `.md`, `.txt`, or `.pdf` (requires `pypdf`) to `bookshelf/<topic>/<slug>/pages.txt` (`--verified` requires `file` or `--doi`; secret scanning covers metadata and summary fields only so illustrative strings in papers do not trigger false positives). The source file is copied into the bundle unless `--external-only` is set (use `--external-only --no-pages` in shared Git bundles when copyrighted full text or confidential body text should also be omitted). Default `--type` is `paper`; built-in types are `paper`, `thesis`, `slides`, `poster`, `document`, `form`, plus any lowercase slug up to 32 characters.
- `labmemo shelf search <query> [--topic TOPIC] [--type T]... [--bundle B] [--limit N]` — search bookshelf summaries and page-numbered extracted text.
- `labmemo shelf verify <ref> [--doi DOI] [--bundle B]` — append `verified` metadata (`by: agent/labmemo`) to a bookshelf record after checking the original document (requires a recorded `resource`, `sources`/DOI, extracted `pages.txt`, or `--doi DOI`).

### Check and hook
- `labmemo check [--bundle B] [--project P] [--quiet-warnings] [--reindex] [--tidy [--apply]] [--max-topic-files N]` — validate OKF v0.3 rules, root `okf_version`, relative links and `sources`, deprecated premises, `decisions/` folder sizes (> 20), and `projects/<name>/index.md` size (warning when > 10,000 chars to compact to <= 8,000 chars), and refresh the local SQLite cache. Exits 1 only on errors, not on warnings, deprecated premises, or open conflicts. `--project` (`-p`) limits validation, `--reindex`, `--tidy`, and broken-premise checks to a single project; `--quiet-warnings` (`-q`) suppresses individual `WARN:` lines while keeping summary counts. `--reindex` regenerates directory `index.md` listings and counts (on writable bundles) and rebuilds the SQLite cache from scratch (incremental when combined with `--project`). `--tidy` previews monthly archiving of prior months in `log.md` to `log/YYYY-MM.md` (`--apply` performs the move).
- `labmemo hook <start|prompt|pretool|posttool|claude|codex|agy> [--format plain|claude|codex|agy] [--cwd DIR]` — run the minimal hook (never modifies bundle files; valid events exit 0—on unexpected exceptions, emits nothing to stdout/stderr and logs the error to `<state_dir>/hook-errors.log`, capped at 64 KiB—and unknown events or invalid flags exit 1 so clients never interpret them as a block).

## 2. OKF v0.3 schema and `x-labmemo-*` extensions

Standard OKF v0.3 fields used: `okf_version` (root `index.md` only), `type` (required on record files), `title`, `description`, `resource`, `tags`, `status` (`draft` | `stable` | `deprecated`), `superseded_by`, `stale_after`, `generated`, `verified`, `sources`.

Labmemo extension keys (6 optional keys, plus `x-labmemo-retracted-reason` added automatically by `record retract` / `record resolve` and `x-labmemo-bullet-trust` added automatically on multi-bullet `Rule` files):

| Key | Used on | Purpose |
|---|---|---|
| `x-labmemo-quote` | `Decision`, `Rejected` | Exact user words (`record rule` stores inline quotes inside `constraints.md`) |
| `x-labmemo-depends` | `Decision` | Bundle-root `/...` paths to prerequisite concepts |
| `x-labmemo-reopen-when` | `Decision`, `Rejected` | Conditions for revisiting the decision or rejection |
| `x-labmemo-on` | `Incident` | File path or glob patterns for `pretool` warnings |
| `x-labmemo-rule` | `Incident` | One-line prevention rule emitted by hooks |
| `x-labmemo-error` | `Incident` | Error substring matched by `posttool` hook |

## 3. Minimal hook behavior and stdin JSON

Hooks load only configured or explicit bundles (`config.json`, `LABMEMO_HOME`/`LABMEMO_BUNDLE`, or default `~/.labmemo/`) and never auto-discover unregistered `.labmemo/` directories in the working tree. Unverified rules and incidents are labeled with `[unverified]` / `(unverified)`. In shared bundles, automatic project listing and prompt-mention matching cover only projects bound in local `config.json` (plus all projects in the personal bundle). The hook orders sections as `open conflicts → constraints → directory memory index → overview`, emitting combined output in full up to 10,000 characters and adjusting whole lines to <= 8,000 characters (keeping conflicts, constraints, and indexes first, with a one-line `labmemo status` hint) only when exceeding 10,000 characters. User prompt texts are never stored in local hook state.

| Event | Context text emitted | Deduplication and limits |
|---|---|---|
| `start` (`startup` / `resume` / `clear`, inside project) | Open conflicts (if any), project `rules/*.md` + shared `rules/*.md`, directory memory index read from generated `index.md` files (all active decision topics, rejected count, project note titles, incident count), and hand-written sections of `projects/<name>/index.md` (excluding `## Contents` / `## 目次`) | Full output <= 10,000 chars (> 10,000 adjusted to <= 8,000 chars); resets session shown state |
| `start` (`startup` / `resume` / `clear`, parent/other dir) | Open conflicts (bundle-wide and target projects) + shared `rules/*.md` + shared notes and bookshelf topic index + target project list (names, aliases, and one-sentence purposes) | Full output <= 10,000 chars (> 10,000 adjusted to <= 8,000 chars); resets session shown state |
| `start` (`compact`) | Active project context (or shared context + all projects surfaced earlier in the session from a parent dir) | Full output <= 10,000 chars (> 10,000 adjusted to <= 8,000 chars preserving all constraints and indexes first); resets session incident deduplication |
| `prompt` | Normally `0` chars. Emits project context once per project per session on first mention of a target project's name or alias (excluding fenced code, inline code with spaces/paths/flags, URLs, file paths, and `labmemo <subcommand>` calls) | `0` chars normally; full output <= 10,000 chars (> 10,000 adjusted to <= 8,000 chars) once per project per session |
| `pretool` | All matching incident rules for edited `file_path` / `path` / `apply_patch` targets (no shell parsing, never blocks) | Full output <= 10,000 chars (> 10,000 adjusted to <= 8,000 chars); each incident emitted at most once per session (reset on compaction) |
| `posttool` | All matching incident rules on tool error output (Claude Code `PostToolUseFailure`, Codex CLI `PostToolUse` on `Bash`, and Antigravity `PostToolUse`) | Full output <= 10,000 chars (> 10,000 adjusted to <= 8,000 chars); deduplicated per call |

Hook stdin JSON fields and client output formats:
- `claude` and `codex` dispatch by `hook_event_name` or `event` (`SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUseFailure` for Claude, and `PostToolUse` for Codex) and output `{"hookSpecificOutput": {"hookEventName": ..., "additionalContext": ...}}` JSON matching the incoming event name.
- `agy` reads camelCase Antigravity payloads (`hookEventName`: `SessionStart`, `PreInvocation`, `PreToolUse`, `PostToolUse`; `conversationId`, `rootConversationId`, `cwd`, `transcriptPath`, `lastUserInput`, `invocationNum`, `toolCall: {name, args}`, `result`), queues `PreToolUse` / `PostToolUse` warnings for the next `PreInvocation`, detects `CHECKPOINT` compaction in `transcriptPath`, suppresses `SessionStart` and prompt-mention/compaction injection in subagents (`conversationId != rootConversationId`) while still delivering that subagent's queued `PreToolUse` / `PostToolUse` warnings, and emits `{"injectSteps": [{"systemMessage": {"systemMessage": ...}}]}` JSON.
- `start`: `cwd`, `source` or `reason` (`compact` restores all projects surfaced earlier in the session), `session_id` (falls back to a hash of `cwd`).
- `prompt`: `cwd`, `session_id`, and `prompt` (or `user_prompt` / `message` / `lastUserInput`).
- `pretool`: `cwd`, `tool_name` (non-edit tools are ignored when specified), `tool_input.{file_path|path|target_file|TargetFile|Path|FilePath|notebook_path|AbsolutePath}`, or `apply_patch` file headers (`*** Update File:` / `*** Add File:` / `*** Delete File:` / `*** Move to:`).
- `posttool`: `cwd` and `error` / `stderr` / `tool_response` (string or `{exit_code,is_error,error,stderr,output,stdout}`; also `result`).

## 4. Configuration and environment variables

Config file: `~/.config/labmemo/config.json` (JSON keys: `language`, `user`, `bundles`, `projects`, optional `cache_dir`, `state_dir`).

| Variable | Effect |
|---|---|
| `LABMEMO_HOME` / `LABMEMO_BUNDLE` | Override default `~/.labmemo/` bundle path |
| `LABMEMO_CONFIG` | Override config JSON path (default: `$XDG_CONFIG_HOME/labmemo/config.json` or `~/.config/labmemo/config.json`) |
| `LABMEMO_CACHE_DIR` | Override disposable local SQLite cache directory (default: `<tmp>/labmemo-okf-<uid>`, verified user-owned `0700` without symlinks) |
| `LABMEMO_STATE_DIR` | Override local hook session-deduplication state and `hook-errors.log` (64 KiB cap) directory (default: `$XDG_STATE_HOME/labmemo` or `~/.local/state/labmemo`) |
| `LABMEMO_USER` | Override user name in `config.json` and migration attribution (takes precedence over `config.json`) |
| `LABMEMO_PYTHON` | Override Python 3.11+ interpreter path used by the plugin launcher `bin/labmemo` |
| `LABMEMO_LOCK_TIMEOUT` | Seconds to wait when acquiring a bundle write lock (default: `30`) |
| `LABMEMO_LOCK_STALE_SECONDS` | Age in seconds after which a foreign-host lock directory is treated as stale and reclaimed (default: `300`) |
