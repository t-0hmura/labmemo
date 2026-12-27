# labmemo Guide

English | [日本語](guide.ja.md)

## 1. Quick start (solo)

```bash
pip install "labmemo[pdf]"
labmemo init
labmemo project add solubility-qsar --dir ~/work/solubility-qsar --purpose "Aqueous solubility QSAR"
labmemo record rule solubility-qsar "Never fit feature scalers on test data" --label "Scaler fit" --verified
labmemo record decide solubility-qsar \
  "Use Bemis-Murcko scaffold split for test evaluation." \
  "Evaluate on Bemis-Murcko scaffolds." \
  --topic eval --title "Use Bemis-Murcko scaffold split" --verified
labmemo status solubility-qsar
labmemo search "Bemis-Murcko"
labmemo check
```

By default, `labmemo init` creates `~/.labmemo/`. Set `LABMEMO_HOME` or pass any directory to `labmemo init DIR` to use a visible folder or a Git repository instead.

## 2. Team sharing and access boundaries

Share records across a laboratory or team by keeping an OKF v0.3 bundle in a Git repository or shared directory:

```bash
# Maintainer: create a shared bundle inside a Git repository
labmemo init ~/shared/chem-lab-memory --title "chem-lab memory" --no-register

# Each member: mount the shared bundle alongside personal ~/.labmemo/
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab
# Or mount read-only when members propose changes through pull requests
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab --readonly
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
- Unverified vs human-reviewed: OKF `generated` and `verified` fields separate agent drafts from human-confirmed records. Bookshelf items remain `unverified` until the original document is inspected and confirmed with `labmemo shelf verify`.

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

Use the bundled `hooks/codex.json` or call `labmemo hook codex` on `SessionStart`, `UserPromptSubmit`, and `PreToolUse` (`apply_patch|edit_file|write_file`).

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
