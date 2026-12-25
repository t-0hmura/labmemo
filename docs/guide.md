# User, Laboratory & Team Guide

English | [日本語](guide.ja.md) · [README](../README.md) · [Reference](reference.md)

`labmemo` keeps project decisions, constraints, failure rules, extensible bookshelves, and cross-project know-how in plain Markdown files while indexing them in host-local SQLite. It scales from an individual researcher (zero clearance configuration required) to university laboratories and industrial R&D teams (up to ~10 people) working across **Claude Code**, **Codex CLI**, and **Antigravity (`agy`)**.

## 1. Personal setup in four commands (zero clearance setup)

When working solo, you never configure vaults or clearance tiers: `labmemo init` writes a minimal `~/.config/labmemo/config.json` and maintains a single local SQLite index automatically.

```bash
uv tool install labmemo
labmemo init
labmemo project add ~/work/solubility-qsar --alias qsar --domain cheminfo
labmemo setup all --apply
```

- `labmemo project add` creates `AGENTS.md`, `DECISIONS.md`, and `LOG.md` when missing without overwriting existing files. Records are written under a lock file `.record.lock` in the project directory; list it in `.gitignore` when the project is a Git repository.
- `labmemo setup <claude|codex|agy|all>` previews planned edits by default; adding `--apply` writes hook settings (saving `.bak` backups) and links custom skills.
- `labmemo check` incrementally refreshes per-vault SQLite indexes and checks configuration and reference integrity.

## 2. Unified Vault architecture for labs and R&D teams

Members of a research group often use different coding agents, personal LLM accounts, and personal laptops alongside shared HPC clusters or Git repositories. Everything shared across a group lives in **two portable items**: `labmemo` itself and a self-contained **Unified Vault** directory using strictly relative paths:

```text
/shared/chem-lab/               # works identically on an NFS mount or a Git clone
├── .labmemo/config.json        # relative paths only (zero personal paths or secrets)
├── RULES.md                    # optional shared domain or team rules
├── skills/                     # custom workflows synced across Claude, Codex, and agy
│   ├── qsar-split/SKILL.md
│   └── mol-standardize/SKILL.md
├── bookshelf/                  # extensible shelf (paper, thesis, slides, poster, document, form, + custom)
├── knowledge/                  # shared cross-project notes and know-how (*.md)
├── inbox/                      # sticky (03775) staging folder for promotion proposals
├── mol-prep/                   # shared project (AGENTS.md, DECISIONS.md, LOG.md)
└── virtual-screen/             # shared project (AGENTS.md, DECISIONS.md, LOG.md)
```

| Layer | Shared across team? | Contents |
|---|---|---|
| Memory & wiring CLI | Yes (PyPI / Git) | `labmemo` (3 passive hooks, per-vault SQLite FTS5 + graph index, atomic writer) |
| Custom skills & Vault records | Yes (Git or NFS) | `skills/*/SKILL.md`, `RULES.md`, `bookshelf/`, `knowledge/`, `inbox/`, shared projects |
| LLM clients & accounts | Personal only | Claude Code / Codex / `agy` logins, API keys, model quotas, subagent wrappers |
| Drafts & local SQLite files | Personal only | Personal projects (`~/work/*`), `~/.config/labmemo/config.json`, host-local `vault-*.sqlite` |

### Initializing and joining a shared vault

A PI or team lead initializes the shared vault once (pass `--isolated` for a confidential NDA project vault):

```bash
labmemo init --shared /shared/chem-lab
labmemo join /shared/chem-lab
labmemo --space chem-lab project add /shared/chem-lab/mol-prep
labmemo --space chem-lab project add /shared/chem-lab/virtual-screen
```

Each member joins in 60 seconds with two commands (whether `/shared/chem-lab` is an NFS path or a local `git clone`):

```bash
labmemo join /shared/chem-lab
labmemo setup all --apply
```

Claude Code (`~/.claude/skills/`), Codex CLI (`~/.agents/skills/`), and Antigravity (`~/.gemini/config/skills.json`) all read the same `skills/<name>/SKILL.md` format. `labmemo setup` links every custom skill from personal and non-isolated shared vaults without touching hand-authored user skills. Multiple personal client profiles are respected via `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, and `GEMINI_CONFIG_DIR`.

## 3. Three-tier clearance, permissions, and two-mode promotion

### Per-vault SQLite isolation and clearance rules (team & NDA use)

Solo users have only one personal SQLite file and can skip this section. When shared or NDA vaults are mounted via `labmemo join`, each vault is indexed into its own `0600` local SQLite file (`vault-<space>-<hash>-v2.sqlite`) so clearance boundaries hold automatically:

1. Personal session (`~/work/...`): reads and searches `personal` plus non-isolated shared vaults (`chem-lab`), allowing `--depends "chem-lab/mol-prep:D-..."`. Isolated NDA vaults are never opened. A record goes into a shared project only when the command names the vault (`--space chem-lab` or `chem-lab/mol-prep`).
2. Shared lab/team session (`/shared/chem-lab/...` or `--space chem-lab`): searches and writes only inside `chem-lab` so private personal drafts never mix into shared work. Shared decisions default to distributed IDs (`D-20261225-alice-9f1a`), so decisions recorded on concurrent Git branches do not compete for the next sequence number.
3. Isolated NDA vault (`labmemo init --shared /nda/client-x --isolated`, then `labmemo join /nda/client-x` on each member's account, which puts the isolation into effect there): strictly isolated in both directions; neither `personal` nor `--space all` queries cross into or out of an `isolated` vault, and promotion into or out of it is blocked.

### POSIX / Git permissions and two-mode `labmemo promote`

`labmemo` delegates access control to OS POSIX permissions (`0700` personal, `02775`/`0664` group-writable shared projects, or `02755` maintainer-writable canonical directories with a `03775` sticky `inbox/`) and Git branch protection, eliminating custom user-rank files. `labmemo init --shared` sets the initial modes of a vault; after that `labmemo` never changes the mode of an existing file or directory, and a new one follows its parent directory, so a maintainer narrows write access to a project with `chmod -R g-w <project>`. A vault belongs to the group of the account that creates it unless its parent directory carries the setgid bit; give it to the team with `chgrp -R <group> /shared/chem-lab`.

When promoting a personal decision, note, bookshelf item, or project to a shared vault, `promote` strips project-internal absolute paths to relative paths and blocks credentials, private home paths, and cross-clearance references:

```bash
# Mode 1 (Default): stage a sanitized proposal bundle in <shared>/inbox/ (works on NFS and Git PRs)
labmemo promote solubility-qsar:D3 --to chem-lab --project virtual-screen
labmemo promote solubility-qsar:D3 --to chem-lab --project virtual-screen --apply

# Maintainer reviews pending inbox proposals and accepts one into canonical shared files
labmemo promote --to chem-lab --list
labmemo promote --to chem-lab --accept 20261225_alice_Scaffold-split_4f2a91c03b7d5e68 --apply

# Mode 2 (--direct): write immediately when you hold direct write permission
labmemo promote solubility-qsar --to chem-lab --direct --apply
```

## 4. Authoritative Markdown files and extensible bookshelf

### `AGENTS.md`, `DECISIONS.md`, and `LOG.md`

Every project uses three readable Markdown files (English and Japanese headings are parsed interchangeably):

```markdown
# solubility-qsar — Decisions

## Evaluation protocol
D3 2026-12-25 · [Scaffold split] Use Bemis-Murcko scaffold split for evaluation · "Use scaffold split"
  - replaces: D1
  - depends: chem-lab/mol-prep:D-20261220-bob-4c1e
  - evidence: runs/split-check/README.md Table 1 (random RMSE 0.48 vs scaffold RMSE 0.61 logS; 10.1021/jm9602928)
  - reopen_when: evaluating strictly within a single congeneric series
  - by: alice
```

Indented attributes allow chemical formulas (`DFT-D3(BJ)`), parentheses, and semicolons without escaping, and an entry may continue on indented lines. `AGENTS.md` is read by its `##` headings: purpose (`Purpose`, `Objective`, `目的`), state (`State`, `Status`, `Progress`, `現状`), open work (`Open work`, `To-do`, `Next steps`, `Future work`, `今後の作業`), and constraints (`Constraints`, `Rules`, `制約`). The text after the dash in its first heading (`# mol-prep — Standardized SMILES desalting`) is the description that pointers show. An entry of `LOG.md` starts at a `## <date>` heading and ends at the next one; a heading inside a code fence is text. Replaced decisions move verbatim to `log/decisions_replaced.md`, and dependent active decisions are marked `check-premise`. A decision marked `[Pending]` (or `〔保留〕`) is held: it is not listed among the active decisions and replaces nothing. Incident rules in `LOG.md` store project-relative `On:` paths (`On: scripts/featurize.py`) so every clone receives the warning before editing that file.

### Extensible `bookshelf` (6 built-in categories + custom categories)

`labmemo record shelf` ships with six standard categories and also accepts any custom category slug (`--type <custom>`):

| Category | Typical contents |
|---|---|
| `paper` | Journal articles, preprints |
| `thesis` | Doctoral (PhD), master's, and bachelor's theses / dissertations |
| `slides` | Talk, conference, and progress-report slide decks |
| `poster` | Conference posters (A0 `.pptx` or `.pdf`) |
| `document` | Reports, group-meeting / seminar handouts, short technical memos |
| `form` | Administrative documents, applications, fellowship and research-grant proposals, lab SOPs, manuals |
| `<custom>` | Any user- or lab-defined slug (`--type grant`, `--type protocol`, `--type patent`, or `"shelf_types"` in `config.json`) |

```bash
labmemo record shelf ~/talks/qsar-seminar.pptx --type slides --title "QSAR Split Seminar" --summary "Slide 4 covers scaffold leakage"
labmemo record shelf ~/posters/icbbs-a0.pptx --type poster --title "ICBBS Poster"
labmemo record shelf ~/grants/jsps-dc2.docx --type grant --title "JSPS Fellowship Application"
labmemo --space chem-lab record shelf /nas/theses/smith-phd-2026.pdf --type thesis --title "Smith PhD Thesis" --external-only
labmemo search "scaffold leakage" -k shelf
```

`record shelf` writes `bookshelf/<type>/<slug>/SUMMARY.md` and extracts searchable text into `.pages/<stem>.txt` using Python's standard library (`.pptx` slide numbers and speaker notes, `.docx` paragraphs, `.xlsx` sheet names and cells, `.html` headings/text, `.md`) plus optional `pypdf` for `.pdf`. Passing `--external-only` leaves large `.pdf`/`.pptx` binaries on NAS/shared storage while keeping `SUMMARY.md` and `.pages/*.txt` small enough to commit to Git.

### Task rules (`scenes.tsv`)

An optional six-column `scenes.tsv` (`scene`, `prompt_re`, `cmd_re`, `path_globs`, `scope`, `source.md#Section`) injects the section named in its last column (without `#Section`, the `## Required` or `## 必須` section) when matching prompts, commands, or file globs appear; see [../examples/RULES.md](../examples/RULES.md) and [../examples/config.example.json](../examples/config.example.json).

## 5. Upkeep and safe uninstallation

Run `labmemo check --tidy` periodically to rotate prior-month `LOG.md` entries into `log/YYYY-MM.md`, archive oldest unreferenced `State` bullets when `AGENTS.md` exceeds 8 KB, extract text from newly added bookshelf files, and prune stale local SQLite caches.

To remove client hooks and managed skill links without deleting any personal or shared Markdown records:

```bash
labmemo setup all --uninstall --apply
uv tool uninstall labmemo
```

Two directories of `labmemo` remain afterwards: the local index files, which are copies of the indexed records (`LABMEMO_CACHE_DIR`, or `labmemo-<uid>` in the temporary directory), and the session files (`~/.local/state/labmemo`). Delete them to remove those copies.
