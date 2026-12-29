<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill v1.0.1

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

English | [日本語](README.ja.md)

This **skill** lets the **AI agents** of a research team **record and recall** a shared memory of **decisions, rules, know-how and documents** **across projects**.

## Motivation and core pillars

<img src="docs/figures/motivation.svg" alt="Left: Without labmemo, each project (A, B, C) traps its own chats, memory, and documents in isolation, unavailable across studies or teammates. Center: labmemo. Right: With labmemo, solo researchers and teams record decisions, failures, and documents into one shared Markdown bundle (OKF v0.3) and recall only what is needed on demand, combining cross-project context, record and recall, and a document bookshelf." width="840">

In AI-assisted research, decisions, trials, results, failures, and documents accumulate quickly and must be recalled at the right moment. Stuffing entire histories into every prompt bloats context, while switching projects or agent clients loses key premises. `labmemo` packages this record-and-recall workflow as a skill built on plain Markdown bundles in Google Cloud's [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format).

### 1. Cross-project context

Keep each project's context separate while reusing shared know-how, conventions, and literature across parallel studies. You can work across multiple projects from one session without switching directories for every task.

### 2. Record and recall

Automatically record decisions, experimental conditions, failures, and caveats alongside their rationale and user intent, then recall only what is needed on demand. Earlier choices stay traceable when superseded, and key constraints and past pitfalls remain available even after long sessions compact.

A lightweight hook runs on session start, after context compaction, on the first mention of another project, before file edits, and on tool errors, surfacing only the relevant constraints and past failure-prevention rules.

### 3. Document bookshelf

Organize papers (PDF), slides, reports, and forms alongside your project memory, with both concise summaries and full-text search. Recording how each document relates to a project makes it faster to retrieve supporting evidence and numbers.

## Solo and team operation

Start individually with a local folder, or keep a shared bundle in a Git repository or shared directory so every member of a lab or small research team can record and recall shared context and documents from Claude Code, Codex CLI, or Antigravity (`agy`).

Existing lab materials (commented Word/PowerPoint revisions, minutes, and papers) and past agent session logs can be imported together into standardized records and the bookshelf. Because every record is plain Markdown, team members can also read and organize everything directly in any editor or Obsidian.

Detailed team workflows and setup options are covered in the [Guide](docs/guide.md).

## Installation and usage

### Install

In Claude Code, Codex CLI, or Antigravity (`agy`), send this single prompt:

> Install `https://github.com/t-0hmura/labmemo`.

To also import existing lab documents and past session logs in the same pass:

> Install `https://github.com/t-0hmura/labmemo`, and migrate the existing materials in `<path to folder>` together with our past Claude, Codex, and Gemini session logs into `labmemo`.

Original files stay untouched. Imported records are saved as unverified so you can review them before sharing with a team. For manual CLI installation, plugins, optional hooks, and shared team bundles, see the [Guide](docs/guide.md).

### Natural-language usage examples

Once installed, talk to your agent in natural language; the AI agent runs the `labmemo` commands automatically behind the scenes.

#### Recall across projects

Your prompt:

> What did the other projects decide about reaction solvents?

Command the AI agent runs automatically:

```bash
labmemo search "reaction solvent"
```

Result (the agent pulls a compact two-line summary from the relevant project without loading full histories):

```text
[Decision] /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md | Measure reaction rates in water at 298 K (stable, human-reviewed)
  # Decision Measure reaction rates in water at 298 K rather than ethanol. # Basis and Premises - runs/solvent-check/README.md Table 1 (yield 92% vs 64%) …
```

#### Record a decision

Your prompt:

> Measure reaction rates in water at 298 K rather than ethanol (Table 1: yield 92% vs 64%), and record it as verified.

Command the AI agent runs automatically:

```bash
labmemo record decide catalyst-study \
  "Measure reaction rates in water at 298 K rather than ethanol." \
  --quote "Measure reaction rates in water at 298 K (Table 1: yield 92% vs 64%)." \
  --topic conditions --slug water-298k --title "Measure reaction rates in water at 298 K" \
  --evidence "runs/solvent-check/README.md Table 1 (yield 92% vs 64%)" --verified
```

Result (a standardized Markdown decision record is saved with the quote and evidence, and indexed for future sessions):

```text
Recorded decision: /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md
```

#### File documents on the bookshelf

Your prompt:

> File this PDF on the bookshelf and note how it bears on this project.

Result: the AI agent runs the bookshelf registration command behind the scenes, writes a structured summary, extracts searchable text, and links the document to the active project.

## Architecture and bundle example

A local SQLite index and an optional lightweight hook connect your OKF v0.3 bundles with each AI agent session.

<img src="docs/figures/overview.svg" alt="Left: Personal session running Claude Code, Codex, or agy with SKILL.md and optional hook config. Center: Local SQLite FTS5 index (concepts, logs, bookshelf pages.txt, and reference edges) serving on-demand search/show and one minimal hook, plus record and shelf writers. Right: Personal OKF v0.3 bundle (~/.labmemo/) and optional shared bundles on Git or a shared directory as the sole source of truth." width="840">

Bundle layout (`~/.labmemo/`):

```text
~/.labmemo/
├── index.md                             # Bundle map
├── rules/                               # Shared rules across projects
├── notes/                               # Cross-project know-how
├── incidents/                           # Shared failure-prevention rules
├── bookshelf/<topic>/<slug>.md          # Document summary + extracted text
└── projects/catalyst-study/
    ├── index.md                         # Current state & open work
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
| AI agents | Claude Code, Codex CLI, Antigravity (`agy`) |
| Platform | Linux and macOS, Python 3.11+ |
| Dependencies | `PyYAML` only (`labmemo[pdf]` adds `pypdf` for PDF text extraction) |

## Documentation

- [Guide](docs/guide.md): Solo and team setup, shared Git workflow, bookshelf usage, optional hook configuration, and periodic audits.
- [Reference](docs/reference.md): All CLI commands, OKF v0.3 schema fields, hook limits, and environment variables.

## Help

Questions, bug reports, and feature requests are welcome in [Issues](https://github.com/t-0hmura/labmemo/issues).

## License

The `labmemo` skill is distributed under the [Apache License 2.0](LICENSE) (see also [NOTICE](NOTICE)). It includes ideas adapted from [projectmem](https://github.com/riponcm/projectmem) (MIT License) and follows Google Cloud's [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format).
