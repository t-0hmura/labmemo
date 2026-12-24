# Security and trust boundaries

English | [日本語](SECURITY.ja.md)

labmemo runs locally or on a shared laboratory filesystem with the invoking user's permissions. It makes no network calls, runs no privileged daemon, and enforces five trust boundaries around untrusted record text, shared configurations, filesystem permissions, credentials, and command verification.

## Untrusted record text

Text stored in literature summaries, imported notes, logs, or shared records may contain arbitrary strings, including prompt-like instructions.

- Hooks inject matched records strictly as plain-text conversation context prefixed with `labmemo:` and never pass record fields to a shell or interpreter.
- Shared rules proposed by an agent (`labmemo note rule`) are stored with status `candidate` and excluded from hook injection and `labmemo recall` until a user explicitly promotes them with `labmemo review`. Editing a reviewed rule's title or body resets its status to `needs-review`.

## Shared-space configuration boundary

When a user links a shared group directory with `labmemo space add`, `spaces.py` loads that space's `config.json` across a restricted boundary:

- Only record locations inside the shared root (`store`, `sources`, `core_rules`, `domain_rules`, `scenes`, `keywords`), `exclude_paths`, bounded `hook` limits, and vocabulary settings (`language`, `words`) are accepted from the shared configuration; any source or rule path pointing outside the shared directory is ignored.
- Executable or host-specific settings in the shared configuration—including `"judge"` (which specifies a command line), `"sessions"`, and nested `"spaces"` chains—are stripped before loading, preventing a writable shared directory from running commands in a collaborator's environment or reading private session logs.
- Inherited shared sources (`_inherited`) are read-only during personal work; writes go only to the active space's own `store` and registered projects.

## File permissions and local caches

- **Personal state (`"shared": false`, default).** Saved user prompts (`<state_dir>/hook/*.ledger.jsonl`), session state files, search-miss logs, and personal caches are created with owner-only permissions (`0600` for files, `0700` for directories). Default temporary index directories (`<tempdir>/labmemo-<uid>`) are isolated per POSIX user ID (`os.getuid()`) with mode `0700`.
- **Shared lab spaces (`"shared": true`).** Shared stores, state directories, and shared caches use group-collaborative permissions (`2775` setgid directories and `0664` files) so lab members in the same POSIX group can update records and indexes without permission lockouts.
- **Multi-user precedence.** `USERS.md` governs accidental conflicting edits among cooperating lab members; enforcing write restrictions against untrusted accounts relies on OS file permissions and Git branch protection.

## Credential refusal and redaction

`verify.credential()` and `ledger.redact()` scan for API keys, bearer tokens, private key headers, GitHub/Hugging Face/OpenAI/Anthropic/AWS token prefixes, assignment expressions (`TOKEN=...`, `PASSWORD=...`), and user-configured regexes in `ledger.redact_patterns`.

- `labmemo record` and `labmemo note` refuse to write any entry containing a matched credential before touching disk, and print at most the first four characters of the matched value in the error message.
- Saved prompt ledgers (`*.ledger.jsonl`) and zero-result search logs (`search-misses.jsonl`) replace matched credentials with `[REDACTED]` before writing.

## Passive command verification

`labmemo record attempt PROJECT FILE "…" worked --check "command"` never executes `"command"`. Instead, `verify.confirm()` reads the active client's own session transcript (Claude Code JSONL logs, Codex session rollouts, or agy transcripts) and verifies that:

1. Neither the `--check` string nor the executed command uses pipes, `;`, `||`, or background `&` operators that can mask a non-zero exit code.
2. The command finished with exit code `0` in the current session (excluding backgrounded, timed-out, or interrupted calls).
3. The successful run started at or after the target file's last modification time (within `CLOCK_SLACK` for network filesystems).
