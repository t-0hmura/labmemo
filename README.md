# `labmemo` skill v0.2.1

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest)

English | [日本語](README.ja.md)

This **skill** lets the **AI agents** of a research team **record and recall** a shared memory of **decisions, rules, know-how and documents** **across projects**. An agent working on one project can look up what was decided, tried or read in another. It works for a single researcher, and for a laboratory or a team of up to about ten people who share a vault.

For running research projects autonomously, labmemo provides:

- Project records: the state and constraints (`AGENTS.md`), decisions with your words, their premises and evidence (`DECISIONS.md`), and the work log with rules from past failures (`LOG.md`), kept as plain Markdown files
- Hooks: the project state at session start and after a compaction, one-line `file:line` pointers when a prompt names another project or a document, and past-failure rules before a matching file is edited or run
- Bookshelf: papers, theses, slides, posters, reports, forms and categories of your own, stored with a summary, project notes and the extracted text
- Local index: full-text search over English, chemical identifiers and Japanese, and the references between records; one index for solo use, and one per vault for shared and isolated NDA vaults
- Team sharing: vaults on Git or a shared filesystem, so that each member keeps their own AI client and account while sharing decisions, custom skills, knowledge notes and bookshelves

labmemo includes a CLI, a skill, and hooks for Claude Code, Codex CLI and Antigravity (`agy`). It runs on Linux and macOS with Python 3.11 or later, using only the standard library (`labmemo[pdf]` adds the page text of PDF files).

<img src="docs/figures/overview.svg" alt="Left: Personal session running Claude Code, Codex, or agy with AGENTS.md and custom skills linked by labmemo setup and join. Center: labmemo on the local host with 3 passive hooks, a local SQLite index separated per vault when shared, and atomic record and promote writers. Right: Authoritative Markdown files, custom skills, and extensible bookshelves across personal projects and optional shared vaults on Git or NFS." width="820">


## Examples

When a prompt names another project or a document on the bookshelf, a hook gives the agent one-line `file:line` pointers instead of whole files.

> Match the salt-stripping protocol to `mol-prep`, and check whether the Bemis-Murcko paper (`10.1021/jm9602928`) covers ring systems with exocyclic double bonds.

```text
labmemo · Relevant references:
- [project] chem-lab/mol-prep · Standardized SMILES desalting and tautomer canonicalization (/shared/chem-lab/mol-prep/AGENTS.md:1)
- [paper] chem-lab/paper:paper/bemis-murcko-1996 · The Properties of Known Drugs. 1. Molecular Frameworks (/shared/chem-lab/bookshelf/paper/bemis-murcko-1996/SUMMARY.md:1)
```

---

When you make a decision, the agent records it in `DECISIONS.md` with your exact words, its premises and its evidence, and labmemo lists related active decisions of other projects.

> Evaluate generalization on Bemis-Murcko scaffolds.

```text
Recorded solubility-qsar:D3 in /home/alice/work/solubility-qsar/DECISIONS.md:
D3 2026-12-25 · [Scaffold split] Use Bemis-Murcko scaffold split rather than random split for test evaluation · "Evaluate generalization on Bemis-Murcko scaffolds"
  - depends: chem-lab/mol-prep:D-20261220-bob-4c1e
  - evidence: runs/split-check/README.md Table 1 (random RMSE 0.48 vs scaffold RMSE 0.61 logS)
  - by: alice
Related active decisions:
  - chem-lab/virtual-screen:D-20261218-carol-8a2b: Hold out Murcko scaffolds shared with known actives
```


## Installation

Ask your AI agent to follow the [guide](docs/guide.md).

> Install labmemo from https://github.com/t-0hmura/labmemo, connect it to this client, and register this project.

A laboratory or a team shares its records through a vault on Git or NFS. The guide covers the setup of the maintainer and of each member.


## Usage

Restart your client, open or name a registered project, and work as usual. The hooks automatically give the agent the project state, pointers to the records a prompt names, and past-failure rules.

Ask the agent, for example:

> Record this as a decision of solubility-qsar: evaluate on Bemis-Murcko scaffolds.

> What did the other projects decide about data splits?

> File this PDF on the bookshelf and note how it bears on this project.

See the [guide](docs/guide.md) for solo and team workflows, the bookshelf, promotion into a shared vault and uninstallation, and the [reference](docs/reference.md) for all commands, configuration keys and hooks.


## License

The `labmemo` skill is distributed under the Apache License 2.0. It includes ideas adapted from [projectmem](https://github.com/riponcm/projectmem) (MIT License). See [LICENSE](LICENSE) and [NOTICE](NOTICE) for details.


## Help

If you have questions, bug reports or feature requests, please post them in [Issues](https://github.com/t-0hmura/labmemo/issues).
