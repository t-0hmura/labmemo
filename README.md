<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill v1.0.1

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

English | [日本語](README.ja.md)

The **`labmemo`** skill lets the **AI agents** of a research team **record and recall** a shared memory of **decisions, rules, know-how, and documents** **across projects**.

## Motivation and core components

<img src="docs/figures/motivation.svg" alt="Left: Without labmemo, chats, memory, and documents stay siloed in each project (A, B, C) and are not shared across projects or teams. Center: labmemo. Right: With labmemo, a researcher or team records decisions and documents into a shared Markdown bundle (OKF v0.3) and recalls relevant context on demand, combining cross-project context, record and recall, and a document bookshelf." width="840">

Research with AI agents generates decisions, experimental conditions, failed attempts, and reference documents across sessions. Passing entire chat histories into every prompt bloats the context window, while switching projects or clients drops prior context. `labmemo` brings this workflow into a skill backed by plain Markdown bundles in Google Cloud's [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format).

### 1. Cross-project context

Keep project-specific context isolated while reusing shared conventions, know-how, and literature across projects. You can work across multiple studies in a single session without switching directories.

### 2. Record and recall

Record decisions, experimental conditions, and failures along with their rationale, and recall only what is relevant when you need it. Earlier choices remain traceable when superseded, and key constraints stay intact even after long sessions compact.

A lightweight hook runs at session start, after context compaction, when another project is first mentioned, before file edits, and on tool errors, surfacing only the matching constraints and rules from past incidents.

### 3. Document bookshelf

Organize PDF papers, slides, reports, and forms alongside your project memory, with structured summaries and full-text search. Linking each document to the projects it informs makes it quick to look up supporting data and citations.

## For individuals and research teams

Start with a local folder on your own machine, or keep a shared bundle in a Git repository or shared directory so every member of a lab or research team can record and recall shared context from Claude Code, Codex CLI, or Antigravity (`agy`).

Existing lab files (Word and PowerPoint drafts with tracked changes or comments, meeting notes, and papers) and past AI session logs can be migrated into structured records and the bookshelf. Because every record is plain Markdown, team members can also read and edit files directly in any text editor or Obsidian.

See the [Guide](docs/guide.md) for team workflows and setup options.

## Installation and usage

### Install

In Claude Code, Codex CLI, or Antigravity (`agy`), send this single prompt:

> Install `https://github.com/t-0hmura/labmemo`.

To migrate existing lab documents and past session logs at the same time:

> Install `https://github.com/t-0hmura/labmemo`, and migrate the existing materials in `<path to folder>` along with past Claude, Codex, and Gemini session logs into `labmemo`.

Original files stay untouched. Imported records are marked as unverified so you can review them before sharing with a team. For manual CLI installation, plugins, optional hooks, and shared team bundles, see the [Guide](docs/guide.md).

### Usage examples

Once installed, work in plain language; your agent runs the underlying `labmemo` commands automatically.

#### Recall across projects

Your prompt:

> What did the other projects decide about reaction solvents?

Command run by the agent:

```bash
labmemo search "reaction solvent"
```

Result (two-line summary pulled from the relevant project without loading full histories):

```text
[Decision] /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md | Measure reaction rates in water at 298 K (stable, human-reviewed)
  # Decision Measure reaction rates in water at 298 K rather than ethanol. # Basis and Premises - runs/solvent-check/README.md Table 1 (yield 92% vs 64%) …
```

#### Record a decision

Your prompt:

> Measure reaction rates in water at 298 K rather than ethanol (Table 1: yield 92% vs 64%), and record it as verified.

Command run by the agent:

```bash
labmemo record decide catalyst-study \
  "Measure reaction rates in water at 298 K rather than ethanol." \
  --quote "Measure reaction rates in water at 298 K (Table 1: yield 92% vs 64%)." \
  --topic conditions --slug water-298k --title "Measure reaction rates in water at 298 K" \
  --evidence "runs/solvent-check/README.md Table 1 (yield 92% vs 64%)" --verified
```

Result (structured Markdown decision saved with the quote and evidence, indexed for future sessions):

```text
Recorded decision: /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md
```

#### File documents on the bookshelf

Your prompt:

> File this PDF on the bookshelf and note how it relates to this project.

Result: the agent registers the document on the bookshelf, writes a structured summary, extracts searchable text, and links it to the active project.

## Architecture and bundle example

A local SQLite index and an optional lightweight hook connect your OKF v0.3 bundles to each AI agent session.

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
    ├── index.md                         # Current state and open items
    ├── log.md                           # Newest-first timeline
    ├── rules/constraints.md             # Project constraints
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

- [Guide](docs/guide.md): Individual and team setup, shared Git workflow, bookshelf usage, optional hook configuration, and periodic audits.
- [Reference](docs/reference.md): All CLI commands, OKF v0.3 schema fields, hook limits, and environment variables.

## Help

Questions, bug reports, and feature requests are welcome in [Issues](https://github.com/t-0hmura/labmemo/issues).

## License

The `labmemo` skill is distributed under the [Apache License 2.0](LICENSE) (see also [NOTICE](NOTICE)). It includes ideas adapted from [projectmem](https://github.com/riponcm/projectmem) (MIT License) and follows Google Cloud's [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format).
