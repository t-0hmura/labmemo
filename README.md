<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill v1.0.1

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

English | [日本語](README.ja.md)

This **skill** lets the **AI agents** of a research team **record and recall** a shared memory of **decisions, rules, know-how and documents** **across projects**. Built on the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format), it stores project records, shared know-how, and document summaries in one portable Markdown bundle for a solo researcher, a laboratory, or a small research team.

<img src="docs/figures/overview.svg" alt="Left: Personal session running Claude Code, Codex, or agy with SKILL.md and optional hook config. Center: Local SQLite FTS5 index (concepts, logs, bookshelf pages.txt, and reference edges) serving pull-first search/show and one minimal hook, plus record and shelf writers. Right: Personal OKF v0.3 bundle (~/.labmemo/) and optional shared bundles on Git or a shared directory as the sole source of truth." width="840">

## Core Pillars

### 1. Cross-Project Context

Keep each project's context separate while sharing know-how, conventions, and literature across projects. You can launch an agent in a parent workspace without `cd`-ing into each project directory.

- One portable OKF v0.3 bundle (`~/.labmemo/` by default, or any Git repository / shared folder attached with `labmemo bundle add DIR`).
- Clean separation between per-project `projects/<name>/` and shared `rules/`, `notes/`, `incidents/`, and `bookshelf/`.

### 2. Record & Recall

Decisions, failures, and runs are saved as plain Markdown (**Record**) and pulled on demand (**Recall**) instead of stuffing entire histories into every prompt.

- Non-destructive Markdown records store exact user quotes, premises, evidence, trust state (`generated` / `verified`), and `status: deprecated` + `superseded_by` links; superseding a choice warns about dependent active records.
- A single local SQLite FTS5 index searches records, `log.md`, and bookshelf `pages.txt`, returning compact two-line summaries per hit.
- One optional minimal hook never modifies bundle files and never blocks commands; it restores constraints and recent redacted prompts after compaction and shows one-line warnings on matching edited files or tool errors.

### 3. Markdown Bookshelf

Keep papers, theses, slides, posters, reports, forms, and custom document types right next to your project memory.

- Extracts searchable page text (`pages.txt`) from PDF (`labmemo[pdf]` via `pypdf`), Office (PPTX/DOCX/XLSX), HTML, and Markdown.
- Pairs each item with a four-section Markdown summary (Summary, Project Relevance, Caveats and Notes, Numbers and Citations Used) under `bookshelf/<topic>/<slug>.md`.

## Bundle Example

Every record is plain Markdown with YAML frontmatter and relative links—readable in any editor or Obsidian (`.obsidian/` is automatically ignored and excluded in `.gitignore`).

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

## Quick Start

### 1. Install with your AI agent (recommended)

In Claude Code, Codex CLI, or Antigravity (`agy`), paste this single prompt to install `labmemo` from GitHub, link `SKILL.md` for your client, initialize `~/.labmemo/`, and register your project:

> Install `labmemo` from `https://github.com/t-0hmura/labmemo` following `docs/guide.md`, link `SKILL.md` for this client, initialize `~/.labmemo/`, and register my current project.

To also organize existing research records and session logs in the same pass, use:

> I want to start running agents with `https://github.com/t-0hmura/labmemo`. Set up `labmemo` for this client, then analyze `<paths to drafts, DOCX/PPTX revisions with comments, minutes, and papers>` together with our Claude, Codex, and Gemini session logs in parallel and migrate them into `labmemo`.

Original files stay untouched. Imported records start `unverified` (`generated` only), so review them before sharing with a team.

### 2. Manual installation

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

## Usage & Examples

Once `SKILL.md` is linked, talk to your agent in natural language—it runs `labmemo` behind the scenes.

### Recall across projects

**Prompt:**

> What did the other projects decide about reaction solvents?

**Agent runs:**

```bash
labmemo search "reaction solvent"
```

```text
[Decision] /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md | Measure reaction rates in water at 298 K (stable, human-reviewed)
  # Decision Measure reaction rates in water at 298 K rather than ethanol. # Basis and Premises - runs/solvent-check/README.md Table 1 (yield 92% vs 64%) …
```

### Record a decision

**Prompt:**

> Measure reaction rates in water at 298 K rather than ethanol (Table 1: yield 92% vs 64%), and record it as verified.

**Agent runs:**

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

### File documents on the bookshelf

**Prompt:**

> File this PDF on the bookshelf and note how it bears on this project.

The agent writes a four-section summary, extracts searchable `pages.txt`, updates `index.md`, and links it to the active project.

## Compatibility

| | Details |
| --- | --- |
| **AI Agents** | Claude Code, Codex CLI, Antigravity (`agy`) — CLI, `SKILL.md`, and minimal read-only hooks |
| **Platform** | Linux and macOS · Python 3.11+ |
| **Dependencies** | `PyYAML` only (`labmemo[pdf]` adds `pypdf` for PDF page extraction) |

## Documentation

- [Guide](docs/guide.md): Solo and team setup, Git sharing and conflict resolution, bundle conventions, bookshelf workflow, minimal hook configs for Claude Code / Codex CLI / Antigravity, and periodic consistency audits.
- [Reference](docs/reference.md): All CLI commands, OKF v0.3 schema fields, hook limits, and environment variables.

## Help

Questions, bug reports, and feature requests are welcome in [Issues](https://github.com/t-0hmura/labmemo/issues).

## License

The `labmemo` skill is distributed under the [Apache License 2.0](LICENSE) (see also [NOTICE](NOTICE)). It includes ideas adapted from [projectmem](https://github.com/riponcm/projectmem) (MIT License) and follows the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format).
