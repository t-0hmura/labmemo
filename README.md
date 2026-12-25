# labmemo — Portable Markdown memory for researchers, laboratories, and R&D teams

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest)

English | [日本語](README.ja.md) · [Guide](docs/guide.md) | [Reference](docs/reference.md)

**labmemo** gives AI coding agents (**Claude Code**, **Codex CLI**, and **Antigravity `agy`**) persistent memory across research projects while keeping plain Markdown files on disk as the sole source of truth. Designed for individual researchers, university laboratories, and industrial R&D teams (up to ~10 members), each person runs their own preferred LLM client and account while sharing project decisions, custom `SKILL.md` workflows, and bookshelves over Git or a shared filesystem.

For autonomous research workflows, `labmemo` provides:

- Plain Markdown project files storing current state and constraints (`AGENTS.md`), active decisions with the user's words and indented attributes (`DECISIONS.md`), and chronological work logs with project-relative failure rules (`LOG.md`).
- Host-local SQLite indexing combining FTS5 full-text search (English, chemical identifiers, and Japanese two-character terms) with a typed reference graph (`replaces`, `corrects`, `depends`, `mentions`, `cites_doi`, `rule_on`). Solo users get a single zero-config local database; mounting shared or `--isolated` NDA vaults automatically separates per-vault SQLite indexes by clearance tier.
- Three passive hooks that add project state on session start or compaction, one-line `file:line` pointers when a prompt mentions another project or document, and past-failure rules right before editing or running matching files (on `agy`, at the next model invocation).
- An extensible `bookshelf` covering six built-in categories (`paper`, `thesis` for PhD/Master's/Bachelor's theses, `slides`, `poster`, `document` for reports/seminar handouts/short memos, and `form` for office documents/SOPs/applications including fellowship & grant proposals) plus any user-defined custom category (`--type <custom>`), storing summaries, project notes, and stdlib-extracted text (`.pptx`, `.docx`, `.xlsx`, `.html`, `.md`, plus optional `pypdf`).
- Optional team sharing over Git or NFS using unified relative-path vaults, one-command onboarding (`labmemo join`), custom `skills/` synchronization across all three coding clients (`labmemo setup`), and two-mode sanitized promotion (`inbox/` proposals with maintainer `--accept`, or `--direct`).

Runs on Linux and macOS with Python 3.11 or later using only the Python standard library (optional `pip install "labmemo[pdf]"` adds PDF page extraction).

<img src="docs/figures/overview.svg" alt="Left: Personal session running Claude Code, Codex, or agy with AGENTS.md and custom skills linked by labmemo setup and join. Center: labmemo on the local host with 3 passive hooks, a local SQLite index separated per vault when shared, and atomic record and promote writers. Right: Authoritative Markdown files, custom skills, and extensible bookshelves across personal projects and optional shared vaults on Git or NFS." width="820">

## Examples

When a prompt mentions another project or a document on the shared bookshelf, the hook adds one-line `file:line` pointers instead of loading whole files into the context:

> Match the salt-stripping protocol to `mol-prep`, and check whether the Bemis-Murcko paper (`10.1021/jm9602928`) covers ring systems with exocyclic double bonds.

```text
labmemo · Relevant references:
- [project] chem-lab/mol-prep · Standardized SMILES desalting and tautomer canonicalization (/shared/chem-lab/mol-prep/AGENTS.md:1)
- [paper] chem-lab/paper:paper/bemis-murcko-1996 · The Properties of Known Drugs. 1. Molecular Frameworks (/shared/chem-lab/bookshelf/paper/bemis-murcko-1996/SUMMARY.md:1)
```

When a scientific or engineering decision is settled, the agent records it atomically in `DECISIONS.md` with its premises and supporting evidence, and `labmemo` lists related active decisions across projects:

```bash
labmemo record decide solubility-qsar \
  "Use Bemis-Murcko scaffold split rather than random split for test evaluation" \
  "Evaluate generalization on Bemis-Murcko scaffolds" \
  --title "Scaffold split" \
  --depends "chem-lab/mol-prep:D-20261220-bob-4c1e" \
  --evidence "runs/split-check/README.md Table 1 (random RMSE 0.48 vs scaffold RMSE 0.61 logS)"
```

```text
Recorded solubility-qsar:D3 in /home/alice/work/solubility-qsar/DECISIONS.md:
D3 2026-12-25 · [Scaffold split] Use Bemis-Murcko scaffold split rather than random split for test evaluation · "Evaluate generalization on Bemis-Murcko scaffolds"
  - depends: chem-lab/mol-prep:D-20261220-bob-4c1e
  - evidence: runs/split-check/README.md Table 1 (random RMSE 0.48 vs scaffold RMSE 0.61 logS)
  - by: alice
Related active decisions:
  - chem-lab/virtual-screen:D-20261218-carol-8a2b: Hold out Murcko scaffolds shared with known actives
```

## Quick start

### Individual researcher (zero clearance configuration)

Solo use requires no vault or clearance configuration: `labmemo init` writes your personal configuration, and a single local SQLite index is built on first use.

```bash
uv tool install labmemo                 # or: pipx install labmemo / pip install labmemo
labmemo init
labmemo project add ~/work/solubility-qsar
labmemo setup all --apply               # or select one client: claude | codex | agy
labmemo check
```

### University laboratory or R&D team

1. A maintainer initializes a shared vault once on a team Git repository or shared NFS directory (creating `.labmemo/config.json`, `skills/`, `bookshelf/`, `knowledge/`, and a sticky `03775` `inbox/`):

```bash
labmemo init --shared /shared/chem-lab
labmemo join /shared/chem-lab
labmemo --space chem-lab project add /shared/chem-lab/mol-prep
```

2. Each team member joins the vault and wires their coding client(s) in two commands:

```bash
labmemo join /shared/chem-lab
labmemo setup all --apply
```

See [docs/guide.md](docs/guide.md) for solo and team workflows, extensible bookshelves, `inbox/` and `--direct` promotion, and safe uninstallation, and [docs/reference.md](docs/reference.md) for all 10 commands, configuration keys, and hook contracts.

## License

Apache License 2.0. Includes ideas adapted from [projectmem](https://github.com/riponcm/projectmem) (MIT License); see [LICENSE](LICENSE) and [NOTICE](NOTICE).
