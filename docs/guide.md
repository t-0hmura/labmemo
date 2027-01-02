# labmemo Guide

English | [日本語](guide.ja.md)

## 1. Quick start (solo)

The fastest way to set up `labmemo` is to ask your agent (Claude Code, Codex CLI, or Antigravity) directly:

> Install `labmemo` from `https://github.com/t-0hmura/labmemo` following `docs/guide.md`, run `labmemo setup` to initialize `~/.labmemo/`, link `SKILL.md`, configure the lightweight hook, and update my client's global instruction file (`CLAUDE.md` / `AGENTS.md`); then register my current project.

To also import existing drafts, commented DOCX/PPTX revisions, minutes, papers, and past Claude, Codex, and Gemini session logs in parallel, use:

> I want to start running agents with `https://github.com/t-0hmura/labmemo`. Set up `labmemo` for this client, then analyze `<paths to drafts, DOCX/PPTX revisions with comments, minutes, and papers>` together with our Claude, Codex, and Gemini session logs in parallel and migrate them into `labmemo`.

Original files stay untouched, and imported records start `unverified` (`generated` only) for human review before team sharing.

Or run the setup commands manually:

```bash
pip install "labmemo[pdf]"
labmemo setup
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "Catalyst reaction kinetics"
labmemo record rule catalyst-study "Keep raw spectroscopy CSV files read-only; write processed data to derived/." --label "Raw data" --quote "Never overwrite raw CSVs; write to derived/." --verified
labmemo record decide catalyst-study \
  "Measure reaction rates in water at 298 K rather than ethanol." \
  --quote "Measure reaction rates in water at 298 K." \
  --topic conditions --slug water-298k --title "Measure reaction rates in water at 298 K" --verified
labmemo status catalyst-study
labmemo search "water solvent 298 K"
labmemo check
```

By default, `labmemo init` creates `~/.labmemo/`. Set `LABMEMO_HOME` or pass any directory to `labmemo init DIR` to use a visible folder or a Git repository instead. In `labmemo record decide`, the exact user quote can be passed either via `--quote` or as the third positional argument. Pass a short ASCII `--slug` when recording non-ASCII titles (`decide`, `reject`, `incident`, `note`, `conflict`, `shelf add`).

### Registering the skill and global instructions (`CLAUDE.md` / `AGENTS.md`)

Running `labmemo setup` performs all four setup steps idempotently across detected clients (Claude Code, Codex CLI, and Antigravity; or pass `--client claude|codex|agy|all`):

1. Initializes `~/.labmemo/` and registers it in `~/.config/labmemo/config.json` (skip with `--no-init`).
2. Links `SKILL.md` into each client's skills folder (automatically falling back to file copy when Windows symlink permissions are unavailable or when `--copy-skill` is set).
3. Merges `labmemo`'s lightweight hook entries into `~/.claude/settings.json`, `~/.codex/hooks.json`, and `~/.gemini/config/hooks.json` without overwriting existing user hooks or settings.
4. Appends a delimited `<!-- labmemo:start -->` … `<!-- labmemo:end -->` recall-and-record instruction block to each client's global system-prompt file (`~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, and `~/.gemini/config/AGENTS.md`), skipping insertion if `labmemo` instructions are already present directly or via an `@` include.

```bash
labmemo setup                            # auto-detect installed clients and configure in one step
labmemo setup --client claude --dry-run  # preview changes without writing files
```

To install via plugin / Marketplace (`claude plugin`, `codex plugin`, `agy plugin`, `npx skills`, or `gh skill`):

```bash
# Claude Code plugin (update: claude plugin marketplace update t-0hmura && claude plugin update labmemo@t-0hmura)
claude plugin marketplace add t-0hmura/labmemo
claude plugin install labmemo@t-0hmura

# Codex plugin (update: codex plugin marketplace upgrade t-0hmura && codex plugin add labmemo@t-0hmura)
codex plugin marketplace add t-0hmura/labmemo
codex plugin add labmemo@t-0hmura

# Antigravity plugin / skills CLI / GitHub CLI
agy plugin install https://github.com/t-0hmura/labmemo
npx skills add t-0hmura/labmemo
gh skill install t-0hmura/labmemo labmemo
```

To link `SKILL.md` manually instead (`labmemo skill-path` prints its installed path):

```bash
# Claude Code (Linux / macOS)
mkdir -p ~/.claude/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md

# Codex CLI (Linux / macOS)
mkdir -p ~/.agents/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.agents/skills/labmemo/SKILL.md

# Antigravity (agy) — link into your configured skills directory
mkdir -p ~/.gemini/config/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.gemini/config/skills/labmemo/SKILL.md
```

On Windows (PowerShell), either run `labmemo setup` or copy `SKILL.md` into the matching folder (for example, `New-Item -ItemType Directory -Force "$HOME\.claude\skills\labmemo"; Copy-Item (labmemo skill-path) "$HOME\.claude\skills\labmemo\SKILL.md"` — or `.agents\skills\labmemo` for Codex CLI and `.gemini\config\skills\labmemo` for Antigravity).

When using the POSIX repository plugin launcher (`bin/labmemo`), set `LABMEMO_PYTHON` if none of `python3` or `python3.11`–`python3.15` on `PATH` is Python 3.11+ with `PyYAML` installed. On Windows, install with `pip install "labmemo[pdf]"` and invoke `labmemo` directly.

If you link `SKILL.md` manually rather than running `labmemo setup`, add one or two lines to `CLAUDE.md` / `AGENTS.md` instructing the agent to recall prior decisions and documents via the `labmemo` skill before choosing approaches or parameters and to record confirmed choices and constraints in the same turn with `labmemo record`, then configure the lightweight hook in [Section 5 (Minimal hook setup)](#5-minimal-hook-setup).

### Comparison with default memory and full-file instructions

Appending every rule, trial, and rationale directly to `CLAUDE.md` / `AGENTS.md` or a single default memory file (`MEMORY.md`) scales linearly in prompt cost with total history size and remains isolated per repository or client. `labmemo` separates minimal automatic context surfacing (lightweight hooks) from on-demand local SQLite full-text search (pull), keeping active prompt usage bounded as the archive grows.

| Aspect | `CLAUDE.md` / default memory (single-file append) | `labmemo` (OKF Markdown + local SQLite + lightweight hook) |
| --- | --- | --- |
| Context loaded at startup / after compaction | Grows linearly with total notes; truncated once client output/line limits are exceeded | Bounded to active conflicts, constraints, directory counts, and overview (auto-adjusted to **<= 8,000 chars** when exceeding 10,000 chars) |
| Recalling past decisions, rejected options, and incidents | Loaded in full every session or unreachable from other projects | `labmemo search` returns **2-line summaries** from local SQLite FTS5; the agent opens only matching files via `show` |
| Searching paper PDFs, slides, and past logs | Not indexed; requires locating and reading raw files manually | Full-text search across `bookshelf/` summaries and extracted `pages.txt` with matching page/slide numbers |
| Cross-project and multi-agent sharing | Fragmented per repository or single agent client | One plain-Markdown OKF bundle shared across Claude Code, Codex CLI, Antigravity, and team Git repositories |

For example, even with 300 project records (~150,000 characters across 10 projects) and 20 indexed paper PDFs (~600,000 characters of extracted text), startup hook injection stays within a few thousand characters (at most 8,000), and each search loads only a few hundred characters of matched summaries plus the specific record opened.

### Design rationale

- AI-agent memory (`verified` / `unverified`) and exception-based human review: `labmemo` is operated by AI agents while researchers direct work in conversation; in high-throughput research where hundreds of records accumulate across projects, having humans run CLI sign-offs or manually review every record and PR does not scale. `verified` therefore marks records grounded by the agent with an explicit, auditable basis (enforced on both `record --verified` and `labmemo verify` / `shelf verify` via `--quote`, `--evidence`, `--details`, or source `file` / `--doi`, with no `--by` CLI impersonation), separating source-backed records from `unverified` bulk imports (`migrate`) or unread provisional drafts. Citing an earlier decision is permitted, while primary sources (user instructions or answers, papers/DOIs, raw outputs, logs, or code) are preferred so any session can trace back to the original evidence, and humans step in only on exceptions when `conflicts/` surfaces incompatible team policies or periodic parallel LLM audits flag a semantic contradiction.
- Bookshelf `pages.txt` in `--external-only` vs. `--no-pages`: `--external-only` omits copying heavy or copyrighted binary files (`paper.pdf`, `slides.pptx`) while keeping extracted `pages.txt` by default so teammates in a private lab repository can run `labmemo check --reindex` and search page-level citations (`#p14`) without local copies of every binary asset. When sharing a repository where subscription paper full text or confidential body text (which skips secret scanning to avoid false positives on illustrative strings in papers) must not enter Git, add `--no-pages` to store only the four-section summary and metadata.
- Local lexical SQLite FTS5 rather than an external vector database: Search uses Python's built-in SQLite FTS5 with word and CJK character-bigram tokenization, term-frequency (TF) preservation, and page-level `pages.txt` ranking. This keeps `labmemo` offline with zero API keys or embedding model downloads, preserves exact matching on scientific identifiers (mutant names, parameter flags, hashes, DOIs) that dense embeddings can blur, and lets the calling LLM agent expand synonyms or bilingual terms (`labmemo search "溶媒 solvent"`) at query time.
- Markdown work/trial notes (`notes/`) plus lifecycle-tracked decisions (`decisions/`): Workflows across research, development, business work, administration, and operations share flexible Markdown plans, procedures, and work or trial summaries in `projects/<name>/notes/` (`--topic runs`) pointing to raw files in working directories, paired with active vs. `deprecated` (`--supersedes`) decisions and `rejected` (`--reopen-when`) alternatives so search returns current policies rather than flat grep hits across retired history. `SKILL.md` and `labmemo setup` use domain-neutral prompts (and `shelf add` defaults `--type` to `document`) so agents match each user's actual domain terminology.

## 2. Team sharing and access boundaries

Share records across a research, development, business, administrative, or operations team by keeping an OKF v0.3 bundle in a Git repository or shared directory:

```bash
# Maintainer: create a shared bundle inside a Git repository and add a project
git init ~/shared/chem-lab-memory
labmemo init ~/shared/chem-lab-memory --title "chem-lab memory" --no-register
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab
labmemo project add team-proj --bundle chem-lab --purpose "Shared team study"
# Push the repository so teammates can clone it

# Each member (after git clone to ~/shared/chem-lab-memory): mount alongside personal ~/.labmemo/
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab
# Or mount --readonly to block direct `labmemo record` writes to this clone (contribute via branch/PR in a writable clone)
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab --readonly

# Bind your local working directory to an existing shared project (updates local config.json only; works with --readonly)
labmemo project add team-proj --dir ~/work/team-proj --bundle chem-lab
```

`labmemo init` creates Git-friendly `.gitignore` and `.gitattributes` files and respects your environment `umask` on shared files. Local working-directory paths stay in each member's `~/.config/labmemo/config.json` and are never written into shared `index.md` files. In shared bundles, hooks auto-surface only projects bound in your local `config.json` (alongside all projects in your personal bundle), keeping teammates' other projects pull-only via `labmemo map`, `labmemo search`, and `labmemo status`. After merging multiple pull requests, run `labmemo check --reindex` to refresh directory indexes, counts, and the local SQLite cache.

### Browsing and managing records (Obsidian and similar apps)

Because an OKF bundle is plain Markdown with standard Markdown links, you can open `~/.labmemo/` (or any shared bundle) directly in Obsidian or any other Markdown note app when you want to inspect and organize records manually.

### Conflict-safe Git workflow and resolution

Because decisions, incidents, notes, and bookshelf summaries are stored one record per Markdown file, teammates adding separate records rarely collide on content. To keep shared Git bundles clean without losing updates:

1. Commit record updates locally as you work, and run `git pull --rebase` (or `git pull`) followed by `git push` at task boundaries.
2. Let the agent auto-merge mechanical and minor conflicts:
   - Auto-generated directory `index.md` files (and the `## Contents` block of `projects/<name>/index.md`): accept either side during Git merge, then run `labmemo check --reindex` to rebuild directory lists and counts. For hand-edited prose sections of `projects/<name>/index.md` (`Purpose and Conclusion`, `Current State`, `Open Work`, `Sources and Links`), merge both teammates' edits instead of discarding one side.
   - `log.md` files: keep both teammates' entries, then check newest-first date order (`.gitattributes` sets `merge=union`).
   - Minor phrasing edits, typo fixes, or additive link updates on the same record: merge both changes and note the merge in `log.md`.
3. Require user agreement for semantic conflicts, with mutual notification via `conflicts/`:
   - When two teammates change the same decision, constraint, or project policy in incompatible ways, do not silently overwrite either side. Keep the previously agreed target file intact until agreement is reached.
   - The agent that detects the conflict records both proposals in `conflicts/` (`--ours` for the local proposal, `--theirs` for the teammate's proposal; note that `git pull --rebase` reverses Git's own ours/theirs labels) and pushes:
     ```bash
     labmemo record conflict team-proj "Solvent choice conflict" \
       "Conflicting updates to reaction solvent policy" \
       --ours "Use water at 298 K" --theirs "Use ethanol at 310 K" \
       --target projects/team-proj/decisions/conditions/solvent.md
     ```
   - On the next `git pull`, both teammates' agents surface the open conflict automatically when the minimal hook is configured (on `start` and first project mention), and without hooks via `labmemo status`, `labmemo map`, and `labmemo check`.
   - Once the users agree on the outcome, merge the target file, run `labmemo check --reindex`, and close the conflict record using the path printed by `record conflict`:
     ```bash
     labmemo record resolve team-proj projects/team-proj/conflicts/solvent-choice-conflict.md \
       "Agreed to use water at 298 K" --merged-into projects/team-proj/decisions/conditions/solvent.md
     ```

Access boundaries are not enforced by `config.json`: a shell-capable agent can still read files accessible on the same filesystem, and manual CLI commands also discover a bundle in the current working tree. To isolate confidential work from external models or other members, enforce separation with OS permissions, separate accounts, or separate machines. Hooks, however, load only configured/explicit bundles (`config.json`, `LABMEMO_HOME`/`LABMEMO_BUNDLE`, or default `~/.labmemo/`) and never auto-load an unregistered `.labmemo/` inside a cloned repository.

## 3. Bundle layout and content conventions

```text
~/.labmemo/
├── index.md                    # Bundle map (only index.md with YAML frontmatter)
├── log.md                      # Bundle-wide timeline (newest-first, no frontmatter)
├── rules/                      # Shared invariant constraints (1-3 topic files)
├── notes/                      # Cross-project know-how and tool/cluster notes
├── incidents/                  # Shared failure-prevention records
├── conflicts/                  # Optional bundle-wide semantic conflicts awaiting agreement
├── bookshelf/                  # Literature, slides, theses, reports + extracted pages.txt
└── projects/
    └── <project>/
        ├── index.md            # 1-screen current state (30-60 lines; overwrite in place)
        ├── log.md              # Project timeline (archive monthly with check --tidy --apply)
        ├── rules/constraints.md # Project invariant constraints (one bullet list file)
        ├── decisions/<topic>/  # Active and deprecated decisions + rejected/
        ├── incidents/          # Failure-prevention rules matched by path or error substring
        ├── conflicts/          # Optional project semantic conflicts awaiting agreement
        └── notes/              # Plans, procedures, and work/trial/analysis summaries (--topic optional)
```

### Preventing missed records without polluting context

- `decisions/` is pull-only: decision contents are never auto-injected by hooks, so err on the side of writing a decision file whenever a choice among options, a method/parameter/scope rule, or an explicit user direction occurs. Replace an earlier choice non-destructively with `--supersedes`, which marks the old record `status: deprecated` with a `superseded_by` link and warns about dependent active records. Split a topic folder when it exceeds 20 files (`labmemo check` warns automatically).
- Recording plans, procedures, and work or trial summaries (while raw files stay in working folders): keep heavy raw outputs, spreadsheets, trajectories, and scripts in each project's working directory and record plans, procedures, trial or task conditions and outcomes, and analysis summaries in `labmemo` with path references to the raw outputs. Store overall plans and current status in `projects/<name>/index.md`, detailed work/trial/analysis summaries and procedures in `projects/<name>/notes/` (for example, `labmemo record note <project> "<title>" "<summary>" --details "<conditions, metrics, findings, output path>" --topic runs`), adopted conclusions with `--evidence` in `decisions/`, rejected proposals with `--reopen-when` in `decisions/rejected/`, and chronological one-line entries in `log.md` (`labmemo record log <project> Done ...`).
- `log.md` is searchable: one-off go-aheads (for example, "run it") and minor missteps stay as one line in `log.md` (via `labmemo record log`, or `* **Kind**: ...` bullets), and `labmemo search` searches `log.md` alongside records and bookshelf pages so nothing is lost.
- `projects/<name>/index.md` and its 2,000-character buffer: overwrite the prose sections (`Purpose and Conclusion`, `Current State`, `Open Work`, `Sources and Links`) in place with the latest state while keeping `## Contents` managed by `labmemo`. To avoid compacting on every minor update, `index.md` may grow normally up to 10,000 characters; once it exceeds 10,000 characters (`labmemo check` warns and the hook notifies), move completed details to `log.md` so `index.md` fits within 8,000 characters.
- AI-facing `verified` / `unverified` tiers with mandatory basis: `labmemo` is a memory store for AI agents, and users neither run `labmemo` CLI commands manually nor review every routine record. Records use two advisory states (`verified` for records grounded by the agent with an explicit basis, and `unverified` for bulk `migrate` imports, unread additions, or provisional drafts), with `verified` as the standard state for confirmed work. Both `record --verified` and subsequent `labmemo verify` / `shelf verify` calls enforce a recorded basis in the Markdown file (`--quote` or `--evidence` on `decide` and `verify`; `--quote` on `rule`; `--details` or `--quote` on `note`; a source file, extracted `pages.txt`, or `--doi` on `shelf add` and `shelf verify`). Referencing an earlier decision is acceptable, while primary sources (user instructions, papers/DOIs, raw outputs, logs, or source code) are preferred whenever available, and human intervention is reserved for `conflicts/` and periodic LLM consistency audits. When premises later change, supersede the record non-destructively with `--supersedes` (or `record retract`).

## 4. Bookshelf workflow

`labmemo shelf add` extracts searchable page text (`pages.txt`) from PDF (`labmemo[pdf]` via `pypdf`), Office (PPTX, DOCX, XLSX; DOCX extracts body text only, excluding comments and tracked deletions), HTML, and Markdown files, and pairs each item with a four-section Markdown summary (Summary, Project Relevance, Caveats and Notes, Numbers and Citations Used) under `bookshelf/<topic>/<slug>.md` (`--type` defaults to `document`; pass `--type paper` for academic papers).

```bash
labmemo shelf add ~/papers/best2005.pdf --topic path-sampling --type paper \
  --title "Best & Hummer 2005" \
  --summary "Evaluating reaction coordinates via transition-path probability p(TP|r)." \
  --doi 10.1073/pnas.0408098102
labmemo shelf search "transition path"
labmemo shelf verify bookshelf/path-sampling/best-hummer-2005.md
```

Pass `--external-only` when large PDFs, slide decks, copyrighted subscription papers, or confidential documents should not be copied into a bundle or shared Git repository: `labmemo` writes the four-section Markdown summary and an external `file://` reference without copying the source file, while keeping page-indexed `pages.txt` by default for full-text search. Whenever copyrighted paper full text or confidential body text (which is not secret-scanned so illustrative tokens in papers do not trigger false positives) should not enter a shared Git repository, pass `--no-pages` as well to omit `pages.txt` (or exclude matching `pages.txt` paths in `.gitignore`). Custom categories work directly via `--type grant`, `--type protocol`, and similar slugs. Nested topics (such as `--topic catalyst-study/kinetics`, up to three levels) work out of the box.

## 5. Minimal hook setup

Standard setup enables `labmemo`'s lightweight hook below so constraints and past incident warnings surface automatically on session start, compaction, project switches, file edits, and tool errors (`labmemo setup` configures these entries automatically; `labmemo` also works without hooks via the CLI). If `labmemo` is installed inside a virtual or conda environment that is not on your default shell `PATH`, replace `labmemo` in `"command"` with the absolute path from `which labmemo` (or `where.exe labmemo` on Windows).

### Trigger conditions

The hook is strictly read-only on bundle files and never blocks commands or file edits. It loads only configured/explicit bundles (never auto-discovering unregistered `.labmemo/` directories in the working tree) and labels unverified rules and incidents with `[unverified]` / `(unverified)`. Sections are ordered **`open conflicts → constraints → directory memory index → overview`**. Outputs of **10,000 characters or fewer** are emitted in full without truncation; only when output **exceeds 10,000 characters**, the hook trims whole lines down to **8,000 characters or fewer** (avoiding client-side hard caps such as Claude Code's 10,000-character spill) while keeping conflicts, constraints, and memory indexes first and appending a one-line `labmemo status` hint (plus an `index.md` compaction hint when `index.md` exceeds 10,000 characters). User prompt texts are never stored in local hook state, and decision bodies under `decisions/` stay pull-only via the CLI. If an unexpected error (such as a malformed config file) occurs inside the hook, it still exits `0` with clean stdout/stderr and appends a sanitized one-line diagnostic entry (exception type and location, with no user prompt text or secrets) to `<state_dir>/hook-errors.log` (capped at 64 KiB).

| Trigger | Condition | Surfaced context | Deduplication and notes |
| --- | --- | --- | --- |
| Session start (`SessionStart`: `startup`, `clear`, `resume`) | At least one bundle is configured | Inside a project: open conflicts, project `rules/*.md` merged with shared `rules/*.md`, directory memory index (decision topic counts, rejected count, project note titles, incident count), and hand-written prose sections of `projects/<name>/index.md` (excluding `## Contents`). Outside a project (e.g., parent directory): open conflicts (bundle-wide and target projects), shared constraints, shared notes/bookshelf topic index, and target project list (names, aliases, and one-sentence purposes for all personal projects plus locally bound shared-bundle projects) | Full output up to 10,000 chars (above 10,000, line-adjusted to <= 8,000 chars preserving conflicts, constraints, and index first); resets per-session shown state. Unverified constraints are labeled `[unverified]` |
| After context compaction (`SessionStart`: `compact`, or `CHECKPOINT` in Antigravity `transcriptPath`) | First turn after compaction | Active project context (or, from a parent directory, shared context plus all projects surfaced earlier in the session) | Full output up to 10,000 chars (above 10,000, line-adjusted to <= 8,000 chars preserving all constraints and indexes first); resets per-session incident deduplication |
| First mention of another project (`UserPromptSubmit`, or `PreInvocation` in Antigravity) | User prompt mentions a target project's name or alias not yet surfaced in the current session (excluding fenced code blocks, inline code with spaces/paths/flags, URLs, file paths, and `labmemo <subcommand>` calls; in shared bundles, only locally bound projects match) | Open-conflict notice (if any), project constraints, directory memory index, and hand-written `index.md` sections for every newly mentioned project | Emitted once per project per session (full up to 10,000 chars, <= 8,000 when exceeding 10,000; `0` chars otherwise) |
| Before file edits (`PreToolUse`) | An edit tool (`Edit`, `Write`, `MultiEdit`, `NotebookEdit`, `apply_patch`, `edit_file`, `write_file`, etc.) targets a path matching an incident's `x-labmemo-on` pattern | All matching one-line warnings in full: `[labmemo incident] <filename>: <rule> (<abs_path>)` (`[labmemo incident (unverified)]` when unverified) | Each incident is shown at most once per session (reset on compaction). Paths outside any project match shared incidents only |
| On tool or command errors (`PostToolUseFailure` in Claude Code, `PostToolUse` in Codex CLI and Antigravity) | A non-zero exit code, error response, or Bash failure output contains an incident's `x-labmemo-error` substring (case-insensitive; from a parent directory, matches incidents in projects already surfaced in the session plus shared incidents) | All matching one-line warnings in full: `[labmemo incident] <rule> (<abs_path>)` (`[labmemo incident (unverified)]` when unverified) | Emitted in full; supported in Claude Code, Codex CLI (`Bash`), and Antigravity |

In Antigravity (`agy`), `PreToolUse` and `PostToolUse` warnings are queued and delivered together on the next `PreInvocation`. In subagent conversations (`conversationId != rootConversationId`), `SessionStart`, prompt-mention, and compaction injection are suppressed while queued `PreToolUse` and `PostToolUse` incident warnings still deliver to that subagent.

### Claude Code (`~/.claude/settings.json`)

When installed via the Claude Code plugin, the bundled `hooks/hooks.json` is loaded automatically; skip this manual block to avoid duplicate hook registrations.

```json
{
  "hooks": {
    "SessionStart": [{ "matcher": "startup|clear|compact|resume", "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }],
    "PreToolUse": [{ "matcher": "Edit|Write|MultiEdit|NotebookEdit", "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }],
    "PostToolUseFailure": [{ "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }]
  }
}
```

### Codex CLI (`~/.codex/hooks.json`)

When installed via `.codex-plugin/`, Codex loads the bundled `hooks/codex.json`. For standalone setup in `~/.codex/hooks.json`, call `labmemo hook codex` across the four supported events (`"additionalContextLimit": 0` disables Codex's default 2,500-token output spilling so full bundle records pass through):

```json
{
  "hooks": {
    "SessionStart": [{ "matcher": "startup|clear|compact|resume", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }],
    "PreToolUse": [{ "matcher": "apply_patch|edit_file|write_file", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }],
    "PostToolUse": [{ "matcher": "Bash", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }]
  }
}
```

### Antigravity (`agy`, `~/.gemini/config/hooks.json`)

Register `labmemo hook agy` for `SessionStart`, `PreInvocation`, `PreToolUse`, and `PostToolUse` (`PreToolUse` / `PostToolUse` warnings are queued for the next `PreInvocation`, and compaction is detected via `CHECKPOINT` in `transcriptPath`):

```json
{
  "labmemo": {
    "SessionStart": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }],
    "PreInvocation": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }],
    "PreToolUse": [{ "matcher": "write_file|write_to_file|create_file|edit_file|replace_file_content|multi_replace_file_content|str_replace_editor", "hooks": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }] }],
    "PostToolUse": [{ "matcher": "*", "hooks": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }] }]
  }
}
```

See the [Reference](reference.md) for the stdin JSON fields and client output formats.

## 6. Periodic consistency audits

`labmemo check` validates structure, frontmatter, links, and explicit `superseded_by` chains, whereas semantic contradictions (a new decision conflicting with an older constraint, an unlinked replacement, or stale open work) are caught by periodic on-demand LLM audits at project milestones or after heavy recording:

1. For small to medium projects (<100 active files), dump active records (`index.md`, `rules/constraints.md`, and `decisions/` / `incidents/` files whose frontmatter is not `status: deprecated`) in one command so a single reviewer can read them together.
2. For large projects (100+ active files or >100k characters), run a two-stage parallel audit: first inspect `rules/constraints.md` and the compact `index.md` files (Level 1 directory summaries) to flag candidate conflicts, then split active Markdown files by project or topic folder (or chunks of 50-100 files) across parallel read-only agents without overlap.
3. Before editing records, separate clear mechanical retirements (an explicit newer decision supersedes an older one -> non-destructive `status: deprecated` + `superseded_by`) from genuine policy or scientific contradictions that require user confirmation.

## 7. Maintenance and uninstall

```bash
labmemo check --tidy           # preview monthly log archiving
labmemo check --tidy --apply   # move prior months from log.md to log/YYYY-MM.md
pip uninstall labmemo          # Markdown bundles remain intact as plain files
```

After uninstalling, remove any `labmemo hook ...` entries from your client hook configuration, remove the `<!-- labmemo:start -->` … `<!-- labmemo:end -->` block from `CLAUDE.md` / `AGENTS.md`, delete the installed `SKILL.md` so sessions do not invoke a missing command, and optionally remove local config and hook state directories (`~/.config/labmemo` and `~/.local/state/labmemo`).
