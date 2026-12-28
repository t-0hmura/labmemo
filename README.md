# `labmemo` skill v0.3.2

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest)

English | [日本語](README.ja.md)

This **skill** lets the **AI agents** of a research team **record and recall** a shared memory of **decisions, rules, know-how and documents** **across projects**. An agent working on one project can look up what was decided, tried, or read in another. It works for a single researcher, and for a laboratory or a team of up to about ten people who share an [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/okf) Markdown bundle.

For running research projects autonomously, labmemo provides three pillars:

- Cross-project OKF v0.3 bundle: one portable Markdown bundle (default `~/.labmemo/`, or any folder or shared Git repository via `labmemo init DIR`) holding `projects/<name>/`, shared `rules/`, cross-project `notes/`, shared `incidents/`, and `bookshelf/`
- Pull-first record and recall: non-destructive Markdown records (`status: deprecated` + `superseded_by`, `generated`/`verified` trust tiers, user quote, premises, and failure rules) searched through a single local SQLite FTS5 index (including `log.md`), paired with one minimal read-only hook that preserves constraints across compaction and warns on matching files or errors without blocking commands
- Markdown bookshelf: papers, theses, slides, posters, reports, forms, and custom categories stored as four-section summaries with extracted text (`pages.txt`) from PPTX, DOCX, XLSX, HTML, Markdown, and PDF (`labmemo[pdf]`)

labmemo includes a CLI, a skill, and minimal read-only hooks for Claude Code, Codex CLI, and Antigravity (`agy`). It runs on Linux and macOS with Python 3.11 or later and depends only on `PyYAML` (`labmemo[pdf]` adds PDF page extraction via `pypdf`).

<img src="docs/figures/overview.svg" alt="Left: Personal session running Claude Code, Codex, or agy with SKILL.md and optional hook config. Center: Local SQLite FTS5 index (concepts, logs, bookshelf pages.txt, and reference edges) serving pull-first search/show and one minimal read-only hook, plus record and shelf writers. Right: Personal OKF v0.3 bundle (~/.labmemo/) and optional shared bundles on Git or a shared directory as the sole source of truth." width="820">


## Examples

Before choosing a method or parameter, the agent searches across projects, bookshelf pages, and logs and receives compact two-line results instead of whole files.

> What did the other projects decide about reaction solvents?

```bash
labmemo search "water solvent 298 K"
```

```text
[Decision] /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/measure-reaction-rates-in-water-at-298-k.md | Measure reaction rates in water at 298 K (stable, human-reviewed)
  Measure reaction rates in water at 298 K rather than ethanol.
```

---

When you make a decision, the agent records it as an OKF v0.3 Markdown concept with your exact words, premises, and evidence, updates `index.md` and `log.md`, and warns about dependent records when superseding an earlier choice.

> Measure reaction rates in water at 298 K.

```bash
labmemo record decide catalyst-study \
  "Measure reaction rates in water at 298 K rather than ethanol." \
  "Measure reaction rates in water at 298 K." \
  --topic conditions --title "Measure reaction rates in water at 298 K" \
  --evidence "runs/solvent-check/README.md Table 1 (yield 92% vs 64%)" --verified
```

```text
Recorded decision: /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/measure-reaction-rates-in-water-at-298-k.md
```


## Installation

Ask your AI agent to follow the [guide](docs/guide.md), or install directly:

```bash
pip install labmemo           # core (PyYAML only)
pip install "labmemo[pdf]"    # with PDF page-text extraction (pypdf)
```

Initialize your personal bundle (`~/.labmemo/`), link the bundled `SKILL.md` into your agent's skills directory, and register a project:

```bash
labmemo init
mkdir -p ~/.claude/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "Catalyst reaction kinetics"
```

For Codex CLI (`~/.agents/skills/labmemo/SKILL.md`), Antigravity, plugin installation, team sharing (`labmemo init DIR` + `labmemo bundle add DIR`), minimal hooks, and migration, see the [guide](docs/guide.md).


## Usage

Ask the agent, for example:

> Record this as a decision of catalyst-study: measure reaction rates in water at 298 K.

> What did the other projects decide about reaction solvents?

> File this PDF on the bookshelf and note how it bears on this project.

See the [guide](docs/guide.md) for solo and team workflows, content conventions, minimal hook configuration, and migration, and the [reference](docs/reference.md) for all commands, OKF v0.3 schema fields, and hook limits.


## License

The `labmemo` skill is distributed under the Apache License 2.0. It includes ideas adapted from [projectmem](https://github.com/riponcm/projectmem) (MIT License) and follows the [Open Knowledge Format (OKF v0.3)](https://github.com/open-knowledge-format/okf). See [LICENSE](LICENSE) and [NOTICE](NOTICE) for details.


## Help

If you have questions, bug reports, or feature requests, please post them in [Issues](https://github.com/t-0hmura/labmemo/issues).
