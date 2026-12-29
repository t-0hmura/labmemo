<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill v1.0.1

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

English | [日本語](README.ja.md)

The **`labmemo`** skill lets the **AI agents** of an **individual researcher or research team** **record and recall** a shared memory of **decisions, rules, know-how, and documents** **across projects**.

## Why `labmemo`

<img src="docs/figures/motivation.svg" alt="Left: Without labmemo, chats, memory, and documents stay siloed in each project (A, B, C) and are not shared across projects or teams. Center: labmemo. Right: With labmemo, a researcher or team records decisions and documents into a shared Markdown bundle (OKF v0.3) and recalls relevant context on demand, combining cross-project context, record and recall, and a document bookshelf." width="840">

In autonomous and AI-assisted research, every session generates decisions, experimental parameters, failed attempts, and reference files that matter later. In ordinary use, however, these records stay scattered across chats and separate projects, unavailable in later sessions, other studies, or a teammate's workspace.

Refined over roughly two years of everyday research use, `labmemo` packages a practical context-management framework into an agent skill backed by plain Markdown bundles (folders) following Google Cloud's [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format). Because everything lives in plain Markdown, your lab memory stays portable, version-controllable, and easy to inspect in any text editor or Obsidian.

### 1. Cross-project context

Manage context and reference files across multiple studies without mixing project-specific details. Shared conventions, practical insights, and literature remain reusable everywhere, so you can work across projects in a single session without switching directories.

### 2. Record and recall

Capture decisions, experimental conditions, and lessons from failed runs along with their rationale and evidence, and pull only what is relevant when you need it. Superseded decisions remain traceable over time.

When you enable the optional lightweight hook, it runs at session start, after context compaction, on the first mention of another project, before file edits, and on tool errors, surfacing only matching constraints and rules from past incidents (see the [Guide](docs/guide.md) for full trigger conditions).

### 3. Document bookshelf

Organize PDF papers, slide decks, reports, and working documents right alongside your project memory, with structured summaries and full-text search. Linking each document to the studies it informs makes it quick to trace figures, methods, and citations back to their source.

## From solo research to shared team memory

Start locally on your own machine in seconds. When collaborating with a lab or small research team, keep a shared bundle in a Git repository or shared folder so every member's agents (Claude Code, Codex CLI, or Antigravity `agy`) can record and draw on the same context and documents.

You do not have to start from a blank slate: existing lab archives (papers, meeting notes, slides, and Word or PowerPoint drafts) and past AI session logs can also be migrated into structured OKF records and the bookshelf.

See the [Guide](docs/guide.md) for team workflows and setup options.

## Installation and usage

### Install in one line

In Claude Code, Codex CLI, or Antigravity (`agy`), send this single prompt:

> Install `https://github.com/t-0hmura/labmemo`.

Supported platforms: Linux and macOS, Python 3.11+. For manual CLI installation, plugins, optional hooks, and shared team bundles, see the [Guide](docs/guide.md).

<details>
<summary>Optional: import existing lab files and past AI session logs during setup</summary>

To migrate existing materials and past session logs at the same time, send:

> Install `https://github.com/t-0hmura/labmemo`, and migrate the existing materials in `<path to folder>` along with past Claude, Codex, and Gemini session logs into `labmemo`.

Original files stay untouched. Imported records are marked as `unverified` so you can review them for accuracy and confidential content before sharing with a team (see the [Guide](docs/guide.md)).

</details>

### How it works in practice

Once installed, just talk to your agent in plain language. **You never need to memorize or run CLI commands yourself**; your agent executes `labmemo` behind the scenes.

#### 1. Record a decision with its rationale

**You:**

> Let's standardize on water at 298 K instead of ethanol as our reaction solvent (Table 1: 92% vs. 64% yield). Please save that decision.

**Behind the scenes:** `labmemo record decide catalyst-study ...`

**What happens:** A structured Markdown decision record is saved with your wording and supporting evidence, immediately searchable in future sessions and across projects.

#### 2. Recall a decision from another project

**You:**

> What reaction solvent did we settle on in our other projects?

**Behind the scenes:** `labmemo search "reaction solvent"`

**What happens:** Instead of loading past chat transcripts, the agent pulls a compact summary of the matching decision (water at 298 K instead of ethanol, linked to Table 1: 92% vs. 64% yield) and answers directly.

#### 3. Add a paper to the bookshelf

**You:**

> Add this PDF to the bookshelf and note how it relates to this project.

**Behind the scenes:** `labmemo shelf add ...`

**What happens:** The agent indexes the PDF's searchable text, writes a structured summary, and links it to the active project.

## Architecture

<img src="docs/figures/overview.svg" alt="Left: Personal session running Claude Code, Codex, or agy with SKILL.md and optional hook config. Center: Local SQLite FTS5 index (concepts, logs, bookshelf pages.txt, and reference edges) serving on-demand search/show and one minimal hook, plus record and shelf writers. Right: Personal OKF v0.3 bundle (~/.labmemo/) and optional shared bundles on Git or a shared directory as the sole source of truth." width="840">

Plain Markdown bundles in OKF v0.3 format, stored locally (`~/.labmemo/`) and optionally in a shared Git repository or team folder, serve as the sole source of truth. A lightweight local SQLite index and optional hooks connect those bundles to each AI agent session for fast, targeted recall.

<details>
<summary>View bundle folder layout and an example decision file</summary>

Bundle layout (`~/.labmemo/`):

```text
~/.labmemo/
├── index.md                                    # Bundle map
├── log.md                                      # Bundle-wide timeline
├── rules/                                      # Shared constraints across projects
├── notes/                                      # Cross-project know-how
├── incidents/                                  # Shared failure-prevention rules
├── bookshelf/<topic>/<slug>.md                 # Document summary (extracted text in <slug>/pages.txt)
└── projects/catalyst-study/
    ├── index.md                                # Current state and open items
    ├── log.md                                  # Newest-first project timeline
    ├── rules/constraints.md                    # Project constraints
    ├── decisions/conditions/water-298k.md      # Decision record
    └── incidents/raw-csv-overwrite.md          # Failure-prevention rule
```

Example decision file (`projects/catalyst-study/decisions/conditions/water-298k.md`):

```markdown
---
type: Decision
title: Use water at 298 K as the reaction solvent
description: Standardize on water at 298 K instead of ethanol as the reaction solvent.
status: stable
generated:
  by: agent/labmemo
  at: '2026-12-29T09:50:07Z'
verified:
- by: human:alice
  at: '2026-12-29T09:50:07Z'
x-labmemo-quote: "Let's standardize on water at 298 K instead of ethanol as our reaction solvent (Table 1: 92% vs. 64% yield)."
---

# Decision

Standardize on water at 298 K instead of ethanol as the reaction solvent.

# Basis and Premises

- runs/solvent-check/README.md Table 1 (92% vs. 64% yield)
```

</details>

## Documentation

- [Guide](docs/guide.md): Individual and team setup, shared Git workflow, bookshelf usage, optional hooks and trigger conditions, and periodic audits.
- [Reference](docs/reference.md): All CLI commands, OKF v0.3 schema fields, hook limits, and environment variables.

## Feedback and community

Questions, bug reports, and feature requests are welcome in [Issues](https://github.com/t-0hmura/labmemo/issues).

If you are also working on context management for AI-driven research, I would love to hear what approaches you use and any ideas for improving `labmemo`.

## License

The `labmemo` skill is distributed under the [Apache License 2.0](LICENSE) (see also [NOTICE](NOTICE)). It draws inspiration from [projectmem](https://github.com/riponcm/projectmem) (MIT License) and follows Google Cloud's [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format).
