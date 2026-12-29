<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

English | [日本語](README.ja.md)

The **`labmemo`** skill lets the **AI agents** of an individual researcher or research team **record and recall** a shared memory of decisions, rules, know-how, and documents **across projects**.

## Motivation and core components

<img src="docs/figures/motivation.svg" alt="Left: Without labmemo, chats, memory, and documents stay siloed in each project (A, B, C) and are not shared across projects or teams. Center: labmemo. Right: With labmemo, a researcher or team records decisions and documents into a shared Markdown bundle (OKF v0.3) and recalls relevant context on demand, combining cross-project context, record and recall, and a document bookshelf." width="840">

Autonomous and AI-assisted research generates decisions, experimental conditions, failed attempts, and reference documents across sessions. In standard workflows, however, these records remain scattered across chats and separate projects rather than carrying over to later sessions, other studies, or teammates.

`labmemo` packages this record-and-recall framework into an agent skill backed by plain Markdown bundles (directories) following the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format) (originally introduced by Google Cloud). Because the records themselves are plain Markdown, no dedicated application is required; users can browse and share them directly with any text editor, Obsidian, or Git.

### 1. Cross-project context

Manage context and reference files across multiple studies without mixing project-specific details. Shared conventions, know-how, and literature remain reusable across projects, allowing work across multiple studies in a single session without switching directories.

### 2. Record and recall

Record decisions, experimental conditions, and failures along with their rationale and evidence, and recall only what is relevant when needed. Earlier choices remain traceable when superseded.

With `labmemo`'s lightweight hook enabled, it runs at session start, after context compaction, on first mention of another project, before file edits, and on tool errors, surfacing only matching constraints and rules from past incidents (0 chars on routine prompts; up to 500 chars before edits). The hook loads only configured bundles and labels unverified rules; to restore context after compaction, it saves recent user prompts locally with standard secret patterns (such as API keys) redacted (see the [Guide](docs/guide.md) for details).

### 3. Document bookshelf

Organize PDF papers, slides, reports, and working documents alongside project memory, with structured summaries and full-text search. Linking each document to the projects it informs simplifies tracing supporting data, methods, and citations.

## How it differs from `CLAUDE.md` and built-in memory

Static instruction files such as `CLAUDE.md` and `AGENTS.md` are loaded in full every session. `labmemo` instead injects only constraints and incident rules automatically, while agents pull decisions, rejections, and papers on demand via search. Unlike built-in memory tied to a single client or workspace, `labmemo` shares one plain Markdown bundle (following the open OKF v0.3 format) across Claude Code, Codex CLI, and Antigravity, across projects, and across teammates—so your records stay readable and portable across future updates or other tools. It also distinguishes AI drafts (unverified) from human-verified records.

## For individuals and research teams

Start locally on your own machine, or keep a shared bundle in a Git repository or shared folder so every member of a lab or small research team can record and recall shared context and documents from Claude Code, Codex CLI, or Antigravity (`agy`).

Existing lab materials (papers, meeting notes, slides, and Word or PowerPoint drafts) and past AI session logs can also be migrated into structured OKF records and the bookshelf.

See the [Guide](docs/guide.md) for team workflows and setup options.

## Installation and usage

### Install

In Claude Code, Codex CLI, or Antigravity (`agy`), send this single prompt:

> Install `https://github.com/t-0hmura/labmemo`.

Supported platforms: Linux, macOS, and Windows (Python 3.11+). Setup installs the package, creates `~/.labmemo/`, registers `SKILL.md`, and adds the hook configuration. For manual CLI installation, plugins, shared team bundles, and [uninstall steps](docs/guide.md#7-maintenance-and-uninstall), see the [Guide](docs/guide.md).

<details>
<summary>Optional: migrate existing lab materials and past AI session logs during installation</summary>

To migrate existing materials and past session logs at the same time, send:

> Install `https://github.com/t-0hmura/labmemo`, and migrate the existing materials in `<path to folder>` along with past Claude, Codex, and Gemini session logs into `labmemo`.

Original files stay untouched. Imported records are marked as `unverified` so you can review them for accuracy and confidential content before sharing with a team (see the [Guide](docs/guide.md)).

</details>

### Usage examples

Once installed, work in plain language. **You do not need to memorize or run CLI commands manually**; the agent runs `labmemo` commands automatically.

#### 1. Record a decision with rationale

**Your prompt:**

> Standardize on water at 298 K rather than ethanol as the reaction solvent (Table 1: yield 92% vs. 64%). Record this decision.

**Agent command:** `labmemo record decide catalyst-study ...`

**Result:** A structured Markdown decision record is saved with the original quote and supporting evidence, searchable in future sessions and across projects.

#### 2. Recall a decision from another project

**Your prompt:**

> What did the other projects decide about the reaction solvent?

**Agent command:** `labmemo search "reaction solvent"`

**Result:** Without loading full chat histories, the agent retrieves a concise summary of the matching decision (water at 298 K rather than ethanol; Table 1: yield 92% vs. 64%) and uses it directly in the response.

```text
[Decision] ~/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md | Use water at 298 K as the reaction solvent (stable, human-reviewed)
  Standardize on water at 298 K rather than ethanol as the reaction solvent.
```

#### 3. Add a paper to the bookshelf

**Your prompt:**

> Add this PDF to the bookshelf and note how it relates to this project.

**Agent command:** `labmemo shelf add ...`

**Result:** The agent generates a structured summary and searchable extracted text, and links the document to the active project on the bookshelf.

## Architecture

<img src="docs/figures/overview.svg" alt="Left: Personal session running Claude Code, Codex, or agy with SKILL.md and optional hook config. Center: Local SQLite FTS5 index (concepts, logs, bookshelf pages.txt, and reference edges) serving on-demand search/show and one minimal hook, plus record and shelf writers. Right: Personal OKF v0.3 bundle (~/.labmemo/) and optional shared bundles on Git or a shared directory as the sole source of truth." width="840">

Plain Markdown bundles in OKF v0.3 format, stored locally (`~/.labmemo/`) and optionally in a shared Git repository or team folder, serve as the sole source of truth. A lightweight local SQLite index and optional hooks connect those bundles to each AI agent session for fast, targeted recall.

<details>
<summary>Bundle directory layout and example decision file</summary>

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
description: Standardize on water at 298 K rather than ethanol as the reaction solvent.
status: stable
generated:
  by: agent/labmemo
  at: '2026-12-29T09:50:07Z'
verified:
- by: human:alice
  at: '2026-12-29T10:05:12Z'
x-labmemo-quote: 'Standardize on water at 298 K rather than ethanol as the reaction solvent (Table 1: yield 92% vs. 64%).'
---

# Decision

Standardize on water at 298 K rather than ethanol as the reaction solvent.

# Basis and Premises

- runs/solvent-check/README.md Table 1 (yield 92% vs. 64%)
```

AI-created records start with `generated` only (`unverified`); passing `--verified` on user confirmation or running `labmemo verify` adds the `verified` entry.

</details>

## Documentation

- [Guide](docs/guide.md): Individual and team setup, shared Git workflow, bookshelf usage, hook setup and trigger conditions, and periodic audits.
- [Reference](docs/reference.md): All CLI commands, OKF v0.3 schema fields, hook limits, and environment variables.

## Feedback

Questions, bug reports, and feature requests are welcome in [Issues](https://github.com/t-0hmura/labmemo/issues).

## License

The `labmemo` skill is distributed under the [Apache License 2.0](LICENSE) (see also [NOTICE](NOTICE)). It includes ideas adapted from [projectmem](https://github.com/riponcm/projectmem) (MIT License) and follows the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format) (originally introduced by Google Cloud).
