# Product principles

English | [日本語](PRODUCT.ja.md)

labmemo gives AI coding agents shared memory across research projects in a laboratory or institute. An agent working in one project can look up decisions, task rules, past failure rules, papers, and shared know-how recorded in other projects while keeping personal work and shared group records separate.

## Core principles

**Markdown files remain the single source of truth.** Project status and constraints (`AGENTS.md`), decisions with the user's exact words (`DECISIONS.md`), work history and incidents (`LOG.md`), bookshelf entries (`ABSTRACT.md`), and shared notes live as plain Markdown files. Parsed caches and SQLite reference indexes are derived artifacts that labmemo can delete and rebuild at any time without losing data.

**Hooks inject only what applies at the point of action.** Rather than loading every project record into every session, hooks stay silent on ordinary prompts and deliver bounded context only when needed: project status when work enters a project, one-line references when a prompt names a record or keyword, applicable task rules and past-failure rules when a tool touches a matching command or file, and saved user prompts after context compaction.

**Code verifies outcomes and provenance.** Recording a verified fix (`labmemo record attempt … worked --check`) checks the command's exit status and timestamp in the client's session log instead of trusting the agent's summary. Decisions preserve the user's verbatim words or mark an agent's own choice, track premise dependencies (`--rests-on`), halt dependents when challenged (`record challenge`), and guard concurrent edits with revision checks (`--if-revision`).

**Personal and shared lab spaces stay distinct.** Writes go only to the active space—personal by default, or a shared lab space when working inside its directories or passing `--space`—while personal projects can still read shared bookshelves, shared rules, and lab-wide know-how without copying files.

**Fast local execution with the Python standard library.** Hooks run on every prompt and tool call, so labmemo uses only the Python 3.11+ standard library, keeps warm hook latency under 100 ms, and never calls an external language model inside a hook. Optional model-assisted drafting (`labmemo judge` and `nightly`) runs offline during maintenance and requires explicit user review before taking effect.

## Non-goals

- **Background daemons or external vector databases.** Research project records are compact structured documents where deterministic matching by identifier, path, command pattern, and lexical overlap is fast, inspectable, and reproducible without running a database server or embedding pipeline.
- **Replacing client-internal scratch memory.** Claude Code and Codex maintain their own per-repository scratch notes. labmemo leaves those stores untouched and manages binding project decisions, shared rules, literature shelves, and incident rules across projects.
- **Identity authentication or access control enforcement.** `USERS.md` records agreed decision precedence among collaborators, not cryptographic identity. Access control relies on POSIX filesystem permissions and Git branch protection.
- **Telemetry, remote services, or organizational analytics.** labmemo runs entirely on the local or shared lab filesystem and makes no network requests.
