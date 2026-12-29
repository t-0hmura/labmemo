<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill v1.0.0

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

English | [日本語](README.ja.md)

This **skill** lets the **AI agents** of a research team **record and recall** a shared memory of **decisions, rules, know-how and documents** **across projects**. Built on the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format), it stores project records, shared know-how, and document summaries in one portable Markdown bundle for a solo researcher, a laboratory, or a small research team.

<img src="docs/figures/overview.svg" alt="Left: Personal session running Claude Code, Codex, or agy with SKILL.md and optional hook config. Center: Local SQLite FTS5 index (concepts, logs, bookshelf pages.txt, and reference edges) serving pull-first search/show and one minimal hook, plus record and shelf writers. Right: Personal OKF v0.3 bundle (~/.labmemo/) and optional shared bundles on Git or a shared directory as the sole source of truth." width="840">

## Core Pillars

### 1. Cross-Project Context

Research know-how, conventions, and lessons often carry over between projects. `labmemo` manages each project's context independently while letting agents recall relevant knowledge from other projects at the right moment, so you no longer need to `cd` into a separate working directory for each project when launching an agent.

- One portable OKF v0.3 bundle, stored in `~/.labmemo/` by default, or in any shared directory or Git repository initialized with `labmemo init DIR` and attached via `labmemo bundle add DIR`.
- Isolated projects with shared memory, organized into per-project `projects/<name>/` directories alongside shared `rules/`, cross-project `notes/`, shared `incidents/`, and `bookshelf/`.

### 2. Record & Recall

Decisions, runs, and outcomes from both users and agents are recorded as [OKF v0.3](https://github.com/open-knowledge-format/open-knowledge-format) Markdown; superseded records are marked `deprecated` rather than deleted. During a session, `labmemo` recalls project status, literature, know-how, and failure-prevention rules at the right time to prevent repeated project-specific mistakes.

- Auditable Markdown records capture exact user quotes, premises, evidence, failure-prevention rules, trust state (`generated` / `verified`), and deprecation links (`status: deprecated` + `superseded_by`). Each record command updates `index.md` and `log.md` and warns about dependent records when superseding a prior choice.
- Lightweight reference graph and SQLite FTS5 search index OKF Markdown links, records, `log.md`, and bookshelf pages in one local database; search returns compact two-line summaries per hit instead of whole files.
- One optional minimal hook never modifies bundle files and never blocks commands: it preserves active constraints and recent redacted user prompts across context compaction (storing redacted prompts only in local state) and surfaces one-line warnings on matching edited files or tool errors.

### 3. Markdown Bookshelf

Manage research literature and reference files directly alongside your project memory, following the same OKF v0.3 layout so both humans and agents can browse and search them efficiently.

- Broad document support indexes PDFs (`labmemo[pdf]` via `pypdf`), Office files (PPTX/DOCX/XLSX), HTML, and Markdown across papers, theses, slides, posters, reports, forms, and custom categories.
- Each entry pairs a four-section Markdown summary (Summary, Project Relevance, Caveats and Notes, Numbers and Citations Used) with extracted full text (`pages.txt`) searchable through the local SQLite FTS5 index.
- OKF v0.3 hierarchy organizes entries under `bookshelf/<topic>/<slug>.md` (where `<topic>` can be nested by project or subject) with per-level `index.md` files.

## Compatibility

| | Details |
| --- | --- |
| **AI Agents** | Claude Code, Codex CLI, Antigravity (`agy`) — CLI, `SKILL.md`, and minimal read-only hooks |
| **Platform** | Linux and macOS · Python 3.11+ |
| **Dependencies** | `PyYAML` only (`labmemo[pdf]` adds `pypdf` for PDF page extraction) |

## Quick Start

> **Tip:** You can ask your AI agent to follow the [Guide](docs/guide.md) to set everything up for you, or install directly below.

### 1. Install

```bash
pip install labmemo           # core (PyYAML only)
pip install "labmemo[pdf]"    # with PDF page-text extraction (pypdf)
```

### 2. Initialize and connect your agent

Initialize your personal bundle (`~/.labmemo/`), link `SKILL.md` for Claude Code, and register a project:

```bash
labmemo init
mkdir -p ~/.claude/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "Catalyst reaction kinetics"
```

Other setups:

- For Codex CLI, symlink `SKILL.md` to `~/.agents/skills/labmemo/SKILL.md`.
- For Antigravity (`agy`), plugins, and minimal hooks, see the [Guide](docs/guide.md).
- For team sharing over ordinary Git or a shared directory, initialize a shared bundle with `labmemo init DIR --no-register` and attach it with `labmemo bundle add DIR` (details in the [Guide](docs/guide.md)).

### 3. Onboarding existing research records and session logs

If you are adopting `labmemo` for ongoing research, you can have multiple agents analyze your existing materials in parallel and turn them into bundle records. Useful sources include papers, literature, meeting minutes, **revised DOCX and PPTX drafts with tracked changes or advisor–student review comments**, and prior session logs from Claude Code, Codex, or Gemini (Antigravity).

With recent Claude, Codex, or Gemini models, a single prompt can handle both setup and onboarding:

> I want to start running agents with `https://github.com/t-0hmura/labmemo`. Organize our past research records by analyzing `<paths to drafts, DOCX/PPTX revisions, minutes, and papers>` together with our Claude, Codex, and Gemini session logs in parallel, and migrate them into `labmemo`.

Original files stay untouched. Imported records start unverified (`generated` only), so review their content and check for private details before sharing. Because records follow the vendor-neutral [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format), your agentic memory stays readable Markdown even if you later move to tools other than `labmemo`. If you want to inspect and manage records directly, opening `~/.labmemo/` (or a shared bundle) in Obsidian or a similar Markdown app is a convenient option; hidden directories such as `.obsidian/` are ignored by `labmemo` and excluded in `.gitignore`.

## Usage & Examples

Once the skill is linked, talk to your AI agent in natural language; it runs `labmemo` commands behind the scenes.

### Recall across projects

Before choosing a method or parameter, the agent searches across projects, bookshelf pages, and logs, getting compact two-line summaries per hit without switching directories or reading whole files.

**Prompt:**

> What did the other projects decide about reaction solvents?

**Agent runs:**

```bash
labmemo search "reaction solvent"
```

```text
[Decision] /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/measure-reaction-rates-in-water-at-298-k.md | Measure reaction rates in water at 298 K (stable, human-reviewed)
  # Decision Measure reaction rates in water at 298 K rather than ethanol. # Basis and Premises - runs/solvent-check/README.md Table 1 (yield 92% vs 64%) …
```

### Record a decision

When you confirm a decision, the agent saves an OKF v0.3 Markdown record (first argument: decision summary; second argument: your exact words) with premises and evidence, updates `index.md` and `log.md`, and warns about dependent records when superseding an earlier choice.

**Prompt:**

> Measure reaction rates in water at 298 K rather than ethanol (Table 1: yield 92% vs 64%), and record it as verified.

**Agent runs:**

```bash
labmemo record decide catalyst-study \
  "Measure reaction rates in water at 298 K rather than ethanol." \
  "Measure reaction rates in water at 298 K rather than ethanol (Table 1: yield 92% vs 64%), and record it as verified." \
  --topic conditions --title "Measure reaction rates in water at 298 K" \
  --evidence "runs/solvent-check/README.md Table 1 (yield 92% vs 64%)" --verified
```

```text
Recorded decision: /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/measure-reaction-rates-in-water-at-298-k.md
```

### File documents on the bookshelf

Ask the agent to summarize and index papers, slides, reports, or other documents, creating a four-section summary, extracted `pages.txt`, and `index.md` entry, and link them to your active project:

**Prompt:**

> File this PDF on the bookshelf and note how it bears on this project.

## Documentation

- [Guide](docs/guide.md): Solo and team workflows, agent and plugin setup (Claude Code, Codex CLI, Antigravity), team sharing and conflict resolution, content conventions, and minimal hook configuration.
- [Reference](docs/reference.md): All CLI commands, OKF v0.3 schema fields, and hook limits.

## Help

Questions, bug reports, and feature requests are welcome in [Issues](https://github.com/t-0hmura/labmemo/issues).

## License

The `labmemo` skill is distributed under the [Apache License 2.0](LICENSE) (see also [NOTICE](NOTICE)). It includes ideas adapted from [projectmem](https://github.com/riponcm/projectmem) (MIT License) and follows the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/open-knowledge-format).
