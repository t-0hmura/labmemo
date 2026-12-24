# Architecture and design

English | [日本語](DESIGN.ja.md)

labmemo indexes plain Markdown files across projects, bookshelves, and shared stores so both its CLI and its client hooks (Claude Code, Codex, and agy) read and update the same records without running a background server.

## Data flow and storage

1. **Authoritative files.** Each registered project holds `AGENTS.md` (purpose, latest state, to-dos, constraints), `DECISIONS.md` (active decisions by topic and rejections, with superseded entries archived in `log/decisions_replaced.md`), and `LOG.md` (work history, attempts, and incidents, rotated monthly into `log/YYYY-MM.md`). Shared records live as front-matter Markdown files under `store/`, literature entries under `bookshelves/`, and cross-project notes under `knowledge/`.
2. **Parsed record cache (`cache_dir`).** `Memory.refresh()` (`core.py`) scans configured sources, checks `(mtime_ns, size)` signatures, re-parses only changed files, and persists parsed records and term frequencies under `cache_dir` (`cache-v6.json` and `cache-v6/terms/`). On shared network filesystems, setting `"cache_dir"` or `LABMEMO_CACHE_DIR` to a local disk directory (such as `/var/tmp`) avoids cross-host cache contention while keeping `state_dir` shared or per-user.
3. **SQLite reference index (`index_dir`).** Hooks resolve project names, aliases, paper titles, DOIs, arXiv IDs, keywords, attempt histories, and incident rules through a WAL-mode SQLite file (`index-<tag>-v13.sqlite` in `index.py`), avoiding full source scans on every prompt or tool call. Commands update the index after writes; when a hook detects stale source signatures, it spawns a detached background rebuild so the current hook call returns immediately.
4. **Session state (`state_dir/hook/`).** Each client session keeps a small JSON state file tracking which states, task rules, references, and holds have already been shown in the current compaction segment, alongside `<session>.ledger.jsonl` for saved user prompts and answers.

## Cache keys and incremental maintenance

`Words.cache_key` (`words.py`) hashes the active language and only the structural vocabulary keys listed in `CACHE_KEYS`—headings, line prefixes, delimiters, and regex patterns that affect how Markdown files or shelf catalogs are parsed. Editing CLI help text, error messages, or report templates leaves `cache_key` unchanged, so neither the parsed cache nor the SQLite reference index is invalidated by display-only updates.

Daily maintenance (`labmemo nightly --apply` in `nightly.py`) rotates prior months out of `LOG.md`, moves old dated status lines out of `AGENTS.md` files exceeding 8 KB, refreshes shelf catalogs, archives expired session ledgers, prunes old search-miss logs, and calls `index.prune_old_indexes()` to remove superseded or unused `index-*-v*.sqlite` files older than seven days.

## Hook pipeline and context budgets

`Hook` (`hook.py`) and `selector.py` process two categories of client events:

- **Conversation events (`SessionStart`, `UserPromptSubmit`, `PreCompact`).** Inject active or switched project status (omitting startup status when the client natively loads `AGENTS.md`), one-line references matched by record names or configured keywords, stage plans (`PLAN.md`), post-compaction prompt replay, and session handover prompts when post-compaction error rates climb.
- **Tool events (`PreToolUse`, `PostToolUse`, `Stop`).** Match the tool call summary (`<Tool> <target>`) against task rule definitions (`scenes`), file attempt history, and file or directory incident rules. Rules configured with `hold` or `stop:` return a single refusal with the applicable instructions so the agent reads them before retrying. Setting `"hook": {"prompt_word_rules": false}` restricts task rules to matching tool commands, file paths, and operations rather than prompt words.

Per-layer character caps (`hook.layers`) and an optional overall cap (`hook.total_max`) bound every hook response. Because agy provides `PreInvocation` and `PreToolUse` without prompt or post-tool context hooks, `agy.py` diffs agy's transcript to detect compactions and notification turns, and queues tool-triggered context for the next `PreInvocation` call.

## Concurrent writes and spaces

- **Project files (`writer.py`).** Every mutation acquires an exclusive POSIX lock (`fcntl.flock`) on `<project>/.record.lock`, re-reads the target Markdown files, validates preconditions (such as `USERS.md` rank precedence and `--if-revision` digests), writes to a sibling temporary file, flushes, and atomically renames it into place. On `decide`, `writer.py` surfaces active decisions under the same topic heading, related active decisions in other sections of the same project (`refs.same_project_related`), and related decisions in other projects (`refs.related`).
- **Shared store (`store.py`).** New shared records write to a temporary file, `fsync`, and `os.link` into `<store>/<project>/<id>.md` so existing records are never partially visible or overwritten; `reviews.md` appends under a file lock.
- **Personal and shared spaces (`spaces.py`).** `spaces.resolve()` selects the innermost configured space containing the working directory (or `--space NAME`). When working in the personal space, `spaces.inherited()` attaches shared bookshelves, shared rules, and global know-how from inherited shared spaces as read-only `_inherited` sources. Shared spaces (`"shared": true`) create directories with setgid mode `2775` and files with group-writable mode `0664`.

## Module map

| Module | Responsibility |
|---|---|
| `cli.py` | Command-line parser and subcommand dispatch |
| `core.py` | `Memory` loader, incremental `(mtime_ns, size)` cache, and lexical search scoring |
| `sources.py` | Parsers for `AGENTS.md`, `DECISIONS.md`, `LOG.md`, bookshelves, skills, and HTML reports |
| `words.py` | Bilingual (`en`/`ja`) structural syntax, display templates, and `CACHE_KEYS` |
| `index.py` | WAL SQLite reference index (`RefIndex`) and stale index pruning |
| `hook.py`, `selector.py`, `agy.py` | Client hook protocol adapters, rule/reference selection, budgets, and agy transcript bridge |
| `writer.py`, `premises.py`, `users.py` | Locked project-file updates, premise/challenge markers, and multi-user precedence |
| `store.py`, `spaces.py` | Atomic front-matter store, review log, and personal/shared space resolution |
| `verify.py` | Credential detection and passive session-log verification (Claude Code, Codex, agy) |
| `checks.py`, `nightly.py`, `judge.py`, `comply.py` | Setup/record diagnostics, daily maintenance and CJK-merged synthesis, model drafts, and eval |
| `fulltext.py`, `visualize.py` | PDF/session full-text search and standalone offline HTML timeline/map export |
