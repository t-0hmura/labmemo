<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill v1.0.1

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

English | [日本語](README.ja.md)

This **skill** lets the **AI agents** of a research team **record and recall** a shared memory of **decisions, rules, know-how and documents** **across projects**.

## Motivation and core pillars

In AI-assisted research, decisions, trials, results, failures, and documents accumulate quickly and must be recalled at the right moment. Stuffing entire histories into every prompt bloats context, while switching projects or agent clients loses key premises. `labmemo` packages this record-and-recall workflow as a skill backed by plain Markdown bundles in the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format).

### 1. Cross-project context

Separates per-project memory (`projects/<name>/`) from shared rules, notes, incidents, and literature. Agents can launch in a parent workspace without `cd`-ing into each project and pull only the relevant context.

### 2. Pull-first record and recall

Stores decisions, incidents, and runs as non-destructive OKF v0.3 Markdown (with exact user quotes, evidence, `verified` state, and `deprecated` links) and searches them via a local SQLite FTS5 index that returns two-line summaries. One optional minimal read-only hook restores constraints after compaction and prints one-line warnings on matching edits or tool errors.

### 3. Markdown bookshelf

Extracts searchable page text (`pages.txt`) and four-section Markdown summaries from PDF (`labmemo[pdf]`), PPTX, DOCX, XLSX, HTML, and Markdown files, linked directly to active projects.

## Solo and team operation

Solo researchers can start with the default `~/.labmemo/` bundle, while laboratories and small research teams can attach a shared Git repository or shared folder with `labmemo bundle add`. Each member records and recalls shared context and literature from Claude Code, Codex CLI, or Antigravity (`agy`).

Existing lab documents (commented DOCX/PPTX revisions, minutes, and papers) and past agent session logs can be imported into standardized OKF records and the Markdown bookshelf. Because every file is plain Markdown with YAML frontmatter and relative links, you can inspect and manage bundles in any editor or Obsidian (`.obsidian/` is automatically ignored and listed in `.gitignore`).

Team Git conflict resolution, hook configurations, and periodic consistency audits are covered in the [Guide](docs/guide.md).

## Installation and usage

### Install with your AI agent (recommended)

In Claude Code, Codex CLI, or Antigravity (`agy`), paste this single prompt to install `labmemo` from GitHub, link `SKILL.md` for your client, initialize `~/.labmemo/`, and register your current project:

> Install `labmemo` from `https://github.com/t-0hmura/labmemo` following `docs/guide.md`, link `SKILL.md` for this client, initialize `~/.labmemo/`, and register my current project.

To also import existing research documents and session logs in the same pass, use:

> I want to start running agents with `https://github.com/t-0hmura/labmemo`. Set up `labmemo` for this client, then analyze `<paths to drafts, DOCX/PPTX revisions with comments, minutes, and papers>` together with our Claude, Codex, and Gemini session logs in parallel and migrate them into `labmemo`.

Original files stay untouched. Imported records start `unverified` (`generated` only), so review them before sharing with a team.

### Manual installation

```bash
pip install "labmemo[pdf]"   # or `pip install labmemo` without PDF text extraction
labmemo init
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "Catalyst reaction kinetics"

# Link the bundled SKILL.md (choose your client)
mkdir -p ~/.claude/skills/labmemo        && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md        # Claude Code
mkdir -p ~/.agents/skills/labmemo        && ln -sf "$(labmemo skill-path)" ~/.agents/skills/labmemo/SKILL.md        # Codex CLI
mkdir -p ~/.gemini/config/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.gemini/config/skills/labmemo/SKILL.md # Antigravity
```

Optional plugins (`.claude-plugin/`, `.codex-plugin/`), minimal hooks, and team Git sharing (`labmemo bundle add DIR`) are covered in the [Guide](docs/guide.md).

### Natural-language usage examples

Once `SKILL.md` is linked, talk to your agent in natural language; it runs `labmemo` behind the scenes.

#### Recall across projects

Prompt:

> What did the other projects decide about reaction solvents?

Command and output:

```bash
labmemo search "reaction solvent"
```

```text
[Decision] /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md | Measure reaction rates in water at 298 K (stable, human-reviewed)
  # Decision Measure reaction rates in water at 298 K rather than ethanol. # Basis and Premises - runs/solvent-check/README.md Table 1 (yield 92% vs 64%) …
```

#### Record a decision

Prompt:

> Measure reaction rates in water at 298 K rather than ethanol (Table 1: yield 92% vs 64%), and record it as verified.

Command and output:

```bash
labmemo record decide catalyst-study \
  "Measure reaction rates in water at 298 K rather than ethanol." \
  --quote "Measure reaction rates in water at 298 K (Table 1: yield 92% vs 64%)." \
  --topic conditions --slug water-298k --title "Measure reaction rates in water at 298 K" \
  --evidence "runs/solvent-check/README.md Table 1 (yield 92% vs 64%)" --verified
```

```text
Recorded decision: /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md
```

#### File documents on the bookshelf

Prompt:

> File this PDF on the bookshelf and note how it bears on this project.

The agent writes a four-section summary, extracts searchable `pages.txt`, updates `index.md`, and links the entry to the active project.

## Architecture and bundle example

A local SQLite index and an optional minimal read-only hook connect your OKF v0.3 bundles with each AI agent session.

<img src="docs/figures/overview.svg" alt="Left: Personal session running Claude Code, Codex, or agy with SKILL.md and optional hook config. Center: Local SQLite FTS5 index (concepts, logs, bookshelf pages.txt, and reference edges) serving pull-first search/show and one minimal hook, plus record and shelf writers. Right: Personal OKF v0.3 bundle (~/.labmemo/) and optional shared bundles on Git or a shared directory as the sole source of truth." width="840">

Bundle layout (`~/.labmemo/`):

```text
~/.labmemo/
├── index.md                             # Bundle map
├── rules/                               # Shared rules across projects
├── notes/                               # Cross-project know-how
├── incidents/                           # Shared failure-prevention rules
├── bookshelf/<topic>/<slug>.md          # 4-section summary (+ <slug>/pages.txt)
└── projects/catalyst-study/
    ├── index.md                         # 1-screen current state & open work
    ├── log.md                           # Newest-first timeline
    ├── rules/constraints.md             # Project invariant rules
    ├── decisions/conditions/water-298k.md
    └── incidents/raw-csv-overwrite.md
```

Example decision file (`projects/catalyst-study/decisions/conditions/water-298k.md`):

```markdown
---
type: Decision
title: Measure reaction rates in water at 298 K
description: Measure reaction rates in water at 298 K rather than ethanol.
status: stable
generated:
  by: agent/labmemo
  at: '2026-12-29T09:50:07Z'
verified:
- by: human:alice
  at: '2026-12-29T09:50:07Z'
x-labmemo-quote: 'Measure reaction rates in water at 298 K (Table 1: yield 92% vs 64%).'
---

# Decision

Measure reaction rates in water at 298 K rather than ethanol.

# Basis and Premises

- runs/solvent-check/README.md Table 1 (yield 92% vs 64%)
```

## Compatibility

| Item | Details |
| --- | --- |
| AI agents | Claude Code, Codex CLI, Antigravity (`agy`): CLI, `SKILL.md`, and minimal read-only hooks |
| Platform | Linux and macOS, Python 3.11+ |
| Dependencies | `PyYAML` only (`labmemo[pdf]` adds `pypdf` for PDF page extraction) |

## Documentation

- [Guide](docs/guide.md): Solo and team setup, Git sharing and conflict resolution, bundle conventions, bookshelf workflow, minimal hook configs for Claude Code, Codex CLI, and Antigravity, and periodic consistency audits.
- [Reference](docs/reference.md): All CLI commands, OKF v0.3 schema fields, hook limits, and environment variables.

## Help

Questions, bug reports, and feature requests are welcome in [Issues](https://github.com/t-0hmura/labmemo/issues).

## License

The `labmemo` skill is distributed under the [Apache License 2.0](LICENSE) (see also [NOTICE](NOTICE)). It includes ideas adapted from [projectmem](https://github.com/riponcm/projectmem) (MIT License) and follows the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format).
