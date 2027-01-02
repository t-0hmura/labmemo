<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

English | [日本語](README.ja.md)

The **`labmemo`** skill lets the **AI agents** of an individual or team **record and recall** a shared memory of decisions, rules, know-how, and documents **across projects** in research, development, business work, administrative tasks, and operations. With `labmemo`, agents can maintain consistent memory at a scale that default memory features (such as `MEMORY.md`) cannot handle.

## Motivation and core components

<img src="docs/figures/motivation.svg" alt="Left: Without labmemo, chats, memory, and documents stay siloed in each project (A, B, C) and are not shared across projects or teams. Center: labmemo. Right: With labmemo, a researcher or team records decisions and documents into a shared Markdown bundle (OKF v0.3) and recalls relevant context on demand, combining cross-project context, record and recall, and a document bookshelf." width="840">

Ongoing work with AI agents across research, development, business work, administration, and operations generates decisions, procedures or experimental conditions, failed attempts, and reference documents across sessions. In standard workflows, however, these records remain scattered across chats and separate projects rather than carrying over to later sessions, other projects, or teammates.

`labmemo` packages this record-and-recall framework into an agent skill backed by plain Markdown bundles (directories) following the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format) (originally introduced by Google Cloud). Unlike static instruction files such as `CLAUDE.md` that are loaded in full every session, or built-in memories tied to a single tool, `labmemo` lets multiple agents recall only the records they need. Because the records themselves are plain Markdown, no dedicated application is required; users can browse and share them directly with any text editor, Obsidian, or Git.

### 1. Cross-project context

Manage context and reference files across multiple projects or workflows without mixing project-specific details. Shared conventions, know-how, and documents remain reusable across projects, allowing work across multiple projects in a single session without switching directories.

### 2. Record and recall

Record decisions, procedures or experimental conditions, and failures along with their rationale and evidence, and recall only what is relevant when needed. Earlier choices remain traceable when superseded.

When `labmemo`'s lightweight hook is enabled, it runs at session start, after context compaction, on first mention of another project, before file edits, and on tool errors, surfacing only matching constraints and rules from past incidents (and keeping constraints and indexes first within 8,000 characters whenever output exceeds 10,000 characters).

### 3. Document bookshelf

Organize manuals, spreadsheets, forms, reports, slides, and PDF papers alongside project memory, with structured summaries and full-text search. Linking each document to the projects it informs simplifies tracing supporting rules, data, methods, and citations.

## For individuals and teams

Start locally on your own machine, or keep a shared bundle in a Git repository or shared folder so every member of a research, development, business, administrative, or operations team can record and recall shared context and documents from Claude Code, Codex CLI, or Antigravity (`agy`).

Existing team materials (manuals, spreadsheets, forms, meeting notes, slides, Word or PowerPoint drafts, and papers) and past AI session logs can also be migrated into structured OKF records and the bookshelf.

See the [Guide](docs/guide.md) for team workflows and setup options.

## Installation and usage

### Install

In Claude Code, Codex CLI, or Antigravity (`agy`), send this single prompt:

> Install `https://github.com/t-0hmura/labmemo`.

Installation initializes the memory bundle, registers the skill and lightweight hook, and appends a concise recall-and-record rule to your client's global instruction file (`CLAUDE.md` or `AGENTS.md`) without duplicating existing rules. Supported platforms: Linux, macOS, and Windows, Python 3.11+. For manual CLI installation, plugins, hook setup, and shared team bundles, see the [Guide](docs/guide.md).

<details>
<summary>Optional: install the CLI manually via pip</summary>

Install the package directly with `pip` and run `labmemo setup` for one-step configuration (use `labmemo[pdf]` to include PDF text extraction):

```bash
pip install labmemo          # or: pip install "labmemo[pdf]"
labmemo setup                # initializes ~/.labmemo/, links SKILL.md, configures hooks, and updates CLAUDE.md / AGENTS.md
```

See the [Guide](docs/guide.md) for per-client options and manual configuration.

</details>

<details>
<summary>Optional: install via plugin / Marketplace</summary>

You can also install `labmemo` as a plugin via the Claude Code or Codex Marketplace, Antigravity, or `npx skills` (run `pip install labmemo` alongside it if `labmemo` is not yet on `PATH`):

```bash
# Claude Code
claude plugin marketplace add t-0hmura/labmemo
claude plugin install labmemo@t-0hmura
# (or inside Claude Code: /plugin install labmemo --marketplace t-0hmura/labmemo)

# Codex CLI
codex plugin marketplace add t-0hmura/labmemo
codex plugin add labmemo@t-0hmura

# Antigravity / skills CLI
agy plugin install https://github.com/t-0hmura/labmemo
npx skills add t-0hmura/labmemo
```

See the [Guide](docs/guide.md) for update commands and manual configuration.

</details>

<details>
<summary>Optional: migrate existing materials and past AI session logs during installation</summary>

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
[Decision] ~/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md | Use water at 298 K as the reaction solvent (stable, verified)
  Standardize on water at 298 K rather than ethanol as the reaction solvent.
```

#### 3. Add a document or paper to the bookshelf

**Your prompt:**

> Add this PDF to the bookshelf and note how it relates to this project.

**Agent command:** `labmemo shelf add ...`

**Result:** The agent generates a structured summary and searchable extracted text, and links the document to the active project on the bookshelf.

## Architecture

<img src="docs/figures/overview.svg" alt="Left: Personal session running Claude Code, Codex, or agy with SKILL.md and optional hook config. Center: Local SQLite FTS5 index (concepts, logs, bookshelf pages.txt, and reference edges) serving on-demand search/show and one minimal hook, plus record and shelf writers. Right: Personal OKF v0.3 bundle (~/.labmemo/) and optional shared bundles on Git or a shared directory as the sole source of truth." width="840">

Plain Markdown bundles in OKF v0.3 format, stored locally (`~/.labmemo/`) and optionally in a shared Git repository or team folder, serve as the sole source of truth. A lightweight local SQLite index and optional hooks connect those bundles to each AI agent session for fast, targeted recall. Using local keyword search without vector databases or RAG avoids heavy dependencies and keeps day-to-day operation simple.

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
- by: agent/labmemo
  at: '2026-12-29T09:50:07Z'
x-labmemo-quote: 'Standardize on water at 298 K rather than ethanol as the reaction solvent (Table 1: yield 92% vs. 64%).'
---

# Decision

Standardize on water at 298 K rather than ethanol as the reaction solvent.

# Basis and Premises

- runs/solvent-check/README.md Table 1 (yield 92% vs. 64%)
```

Because `labmemo` is a memory store for AI agents, users do not run `labmemo` CLI commands or manually review every record or PR as hundreds of entries accumulate across projects. Instead, records confirmed by the agent with an explicit primary-source pointer (`--quote` with user words, `--evidence` or `--details` with metrics and raw output paths, or a source document/DOI) are marked `verified` (as distinct from `unverified` bulk imports or unread drafts) so any session can trace claims back to the original source, while humans step in only on exceptions when `conflicts/` surfaces incompatible team edits or periodic parallel LLM audits flag a contradiction. When premises later change, records are updated non-destructively via `--supersedes`.

</details>

## Documentation

- [Guide](docs/guide.md): Individual and team setup, shared Git workflow, bookshelf usage, hook setup and trigger conditions, and periodic audits.
- [Reference](docs/reference.md): All CLI commands, OKF v0.3 schema fields, hook limits, and environment variables.

## Feedback

Questions, bug reports, and feature requests are welcome in [Issues](https://github.com/t-0hmura/labmemo/issues).

## License

The `labmemo` skill is distributed under the [Apache License 2.0](LICENSE) (see also [NOTICE](NOTICE)). It includes ideas adapted from [projectmem](https://github.com/riponcm/projectmem) (MIT License) and follows the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format) (originally introduced by Google Cloud).
