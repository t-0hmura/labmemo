# labmemo Guide

English | [日本語](guide.ja.md)

## 1. Quick start (solo)

```bash
pip install "labmemo[pdf]"
labmemo init
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "Catalyst reaction kinetics"
labmemo record rule catalyst-study "Keep raw spectroscopy CSV files read-only; write processed data to derived/." --label "Raw data" --verified
labmemo record decide catalyst-study \
  "Measure reaction rates in water at 298 K rather than ethanol." \
  "Measure reaction rates in water at 298 K." \
  --topic conditions --title "Measure reaction rates in water at 298 K" --verified
labmemo status catalyst-study
labmemo search "water solvent 298 K"
labmemo check
```

By default, `labmemo init` creates `~/.labmemo/`. Set `LABMEMO_HOME` or pass any directory to `labmemo init DIR` to use a visible folder or a Git repository instead.

### Registering the skill with your agent

`pip install` places `SKILL.md` inside the Python environment (`labmemo skill-path` prints its path). Link it into your agent's skills directory (or install this repository as a Claude Code / Codex plugin using `.claude-plugin/` or `.codex-plugin/`):

```bash
# Claude Code
mkdir -p ~/.claude/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md

# Codex CLI
mkdir -p ~/.agents/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.agents/skills/labmemo/SKILL.md

# Antigravity (agy) — link into your configured skills directory
mkdir -p ~/.gemini/config/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.gemini/config/skills/labmemo/SKILL.md
```

When using the repository plugin launcher (`bin/labmemo`), set `LABMEMO_PYTHON` if your default `python3` on `PATH` is older than 3.11 or does not have `PyYAML` installed.

## 2. Team sharing and access boundaries

Share records across a laboratory or team by keeping an OKF v0.3 bundle in a Git repository or shared directory:

```bash
# Maintainer: create a shared bundle inside a Git repository
labmemo init ~/shared/chem-lab-memory --title "chem-lab memory" --no-register

# Each member: mount the shared bundle alongside personal ~/.labmemo/
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab
# Or mount read-only when members propose changes through pull requests
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab --readonly

# Bind your local working directory to an existing shared project (updates local config.json only; works with --readonly)
labmemo project add team-proj --dir ~/work/team-proj --bundle chem-lab
```

`labmemo init` creates `.gitignore` (excluding `.labmemo.lock` and `.tmp-*`) and `.gitattributes` (`log.md merge=union`) for Git repositories, and preserves your `umask` on shared files rather than forcing `0600`. Local working-directory paths stay in each member's `~/.config/labmemo/config.json` and are never written into shared `index.md` files. After merging parallel pull requests, run `labmemo check --reindex` to refresh directory indexes and counts.

### Conflict-safe Git workflow and resolution

Because decisions, incidents, notes, and bookshelf summaries are stored one record per Markdown file, teammates adding separate records rarely collide on content. To keep shared Git bundles clean without losing updates:

1. Commit record updates locally as you work, and run `git pull --rebase` (or `git pull`) followed by `git push` at task boundaries.
2. Let the agent auto-merge mechanical and minor conflicts:
   - Generated `index.md` files: accept either side during Git merge, then run `labmemo check --reindex` to rebuild directory lists and counts deterministically.
   - Append-only `log.md` files: keep both teammates' entries in newest-first date order (`.gitattributes` sets `merge=union`).
   - Minor phrasing edits, typo fixes, or additive link updates on the same concept file: merge both changes and note the merge in `log.md`.
3. Require user agreement for semantic conflicts, with mutual notification via `conflicts/`:
   - When two teammates change the same decision, constraint, or project policy in incompatible ways, do not silently overwrite either side.
   - The agent that detects the conflict records both proposals in `conflicts/` and pushes (or saves to the shared bundle):
     ```bash
     labmemo record conflict team-proj "Solvent choice conflict" \
       "Conflicting updates to reaction solvent policy" \
       --ours "Use water at 298 K" --theirs "Use ethanol at 310 K" \
       --target projects/team-proj/decisions/conditions/solvent.md
     ```
   - On the next `git pull`, both teammates' agents surface the open conflict automatically in their project session (via the minimal hook on `start` / first project mention, as well as `labmemo status`, `labmemo map`, and `labmemo check`).
   - Once the users agree on the outcome, merge the target file, run `labmemo check --reindex`, and close the conflict record:
     ```bash
     labmemo record resolve team-proj projects/team-proj/conflicts/solvent-choice-conflict.md \
       "Agreed to use water at 298 K" --merged-into projects/team-proj/decisions/conditions/solvent.md
     ```

Access separation relies on OS permissions, separate directories or machines, and client rules: labmemo reads only bundles listed in `~/.config/labmemo/config.json` (plus `~/.labmemo/` or a bundle discovered in the current working tree). To isolate confidential work from external models or accounts, keep it in a separate bundle directory and omit it from that environment's config.

## 3. Bundle layout and content conventions

```text
~/.labmemo/
├── index.md                    # Bundle map (only index.md with YAML frontmatter)
├── log.md                      # Bundle-wide timeline (newest-first, no frontmatter)
├── rules/                      # Shared invariant constraints (1-3 topic files)
├── notes/                      # Cross-project know-how and tool/cluster notes
├── incidents/                  # Shared failure prevention rules
├── bookshelf/                  # Literature, slides, theses, reports + extracted pages.txt
└── projects/
    └── <project>/
        ├── index.md            # 1-screen current state (30-60 lines; overwrite in place)
        ├── log.md              # Project timeline (archived monthly to log/YYYY-MM.md)
        ├── rules/constraints.md # Project invariant constraints (one bullet list file)
        ├── decisions/<topic>/  # Active and deprecated decisions + rejected/
        ├── incidents/          # Failure rules matched by path or error substring
        └── notes/              # Optional long project-specific protocols
```

### Preventing missed records without polluting context

- `decisions/` is pull-only: decisions are never auto-injected by hooks, so err on the side of writing a decision file whenever a choice among options, a method/parameter/scope rule, or an explicit user direction occurs. Split a topic folder when it exceeds 20 files (`labmemo check` warns automatically).
- `log.md` is searchable: single-shot execution triggers and minor missteps stay as one line in `log.md`, and `labmemo search` searches `log.md` alongside concepts and bookshelf pages so nothing is lost.
- `projects/<name>/index.md`: edit the prose sections (`Purpose and Conclusion`, `Current State`, `Open Work`, `Sources and Links`) directly in place. Keep `## Contents` managed by labmemo; `record` and `check --reindex` refresh the `## Contents` block while preserving other `##` sections.
- Unverified vs human-reviewed: OKF `generated` and `verified` fields separate agent drafts from human-confirmed records. Commands default to `--by agent` (`unverified`); pass `--verified` when the user confirms a record, or confirm any concept later with `labmemo verify <ref>` (`labmemo shelf verify <ref>` for bookshelf items).

## 4. Bookshelf workflow

```bash
labmemo shelf add ~/papers/best2005.pdf --topic path-sampling --type paper \
  --title "Best & Hummer 2005" \
  --summary "Committor distribution test for reaction coordinates." \
  --doi 10.1073/pnas.0408098102
labmemo shelf search "committor"
labmemo shelf verify bookshelf/path-sampling/best-hummer-2005.md
```

Pass `--external-only` when large PDFs or slide decks live outside Git and should be referenced rather than copied into the bundle. Custom categories work directly via `--type grant`, `--type protocol`, and similar slugs.

## 5. Optional minimal hooks

labmemo works completely pull-first without hooks. To enable the minimal read-only hook (constraints on start and compaction, verbatim user prompt restoration after compaction, and one-line warnings on matching edited files or errors—never blocking commands), add the snippet for your client.

### Claude Code (`~/.claude/settings.json`)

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

When installed via `.codex-plugin/`, Codex loads the bundled `hooks/codex.json`. For standalone setup in `~/.codex/hooks.json`, call `labmemo hook codex` directly across the three supported events (`SessionStart`, `UserPromptSubmit`, `PreToolUse`):

```json
{
  "hooks": {
    "SessionStart": [{ "matcher": "startup|clear|compact|resume", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 4000 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 2200 }] }],
    "PreToolUse": [{ "matcher": "apply_patch|edit_file|write_file", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 500 }] }]
  }
}
```

### Antigravity (`agy`)

Pipe Antigravity's `SessionStart`, `PreInvocation`, `PreToolUse`, and `PostToolUse` event JSON on stdin to `labmemo hook agy`. `labmemo hook agy` queues `PreToolUse` / `PostToolUse` warnings for the next `PreInvocation`, detects `CHECKPOINT` compaction in `transcriptPath`, and emits `injectSteps` JSON. See the [reference](reference.md) for the stdin JSON fields and character caps.

## 6. Migrating from labmemo v0.1 / v0.2

Migration reads the legacy directory strictly read-only and writes into an OKF v0.3 bundle:

```bash
labmemo migrate ~/work/legacy-project --to ~/.labmemo --project legacy-project \
  --bookshelf ~/legacy-bookshelf --dry-run
labmemo migrate ~/work/legacy-project --to ~/.labmemo --project legacy-project \
  --bookshelf ~/legacy-bookshelf
labmemo check
```

## 7. Maintenance and uninstall

```bash
labmemo check --tidy           # preview monthly log archiving
labmemo check --tidy --apply   # move prior months from log.md to log/YYYY-MM.md
pip uninstall labmemo          # Markdown bundles remain intact as plain files
```
