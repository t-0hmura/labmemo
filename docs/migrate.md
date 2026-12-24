# Migration of existing projects

English | [日本語](migrate.ja.md)

This guide explains how to adapt existing project files—such as `AGENTS.md` or `CLAUDE.md`, decision records, a changelog, or a folder of papers—to the Markdown formats labmemo expects. labmemo never deletes files, but migration modifies existing ones, so work on a branch or keep a backup.

## Delegation to an agent

Your agent can handle the migration for you. Paste a prompt like this, substituting your own project path:

> Read labmemo's docs/migrate.md and migrate the project at ~/work/mol-prep into labmemo. Keep my existing files and show me a plan before changing anything. For each decision, use the date and my original wording from the source note. Finally, run `labmemo check --records` and show me the output.

## Required files and config

Each project requires a config entry and three files in its root directory:

| File | Expected content |
|---|---|
| `AGENTS.md` | Project status file with `## Purpose`, `## State`, `## To-do`, and `## Constraints`. |
| `DECISIONS.md` | One line per decision under `## Decisions` or a topic heading: `D<n> YYYY-MM-DD · text · "words"`. |
| `LOG.md` | One section per entry: `## YYYY-MM-DD title`. |

See [records.md](records.md) for the full format specification.

`labmemo check` flags missing files, and `labmemo record` refuses to write decisions without `DECISIONS.md`. Run `labmemo add` to register the project in the config and create heading-only starter `DECISIONS.md` and `LOG.md` files:

```bash
labmemo add ~/work/mol-prep
```

```text
labmemo: registered ~/work/mol-prep as mol-prep in ~/.config/labmemo/config.json
labmemo: wrote ~/work/mol-prep/DECISIONS.md
labmemo: wrote ~/work/mol-prep/LOG.md
```

The project name defaults to the directory name (override with `--name`); existing files and other config entries are left untouched. Add alternative search terms to hard-to-find records with `labmemo record keywords ID "a, b"`.

## Project status in another format

**Projects with only `CLAUDE.md`.** Move your project notes into `AGENTS.md` and leave a single `@AGENTS.md` line in `CLAUDE.md`. Claude Code loads `AGENTS.md` through that reference, while Codex and agy read `AGENTS.md` directly.

**Custom headings.** The hook includes the purpose, state, to-do, and constraints sections; any other sections in `AGENTS.md` remain untouched. To have labmemo recognize custom headings for those four sections, either:

1. **Rename them** to `## Purpose`, `## State`, `## To-do`, and `## Constraints` (recommended when headings vary across projects).
2. **Map them in the config with `words`**, which applies to every configured project (use this when all your projects share the same headings):

```json
{
  "words": {"track_purpose": "Overview", "track_state": "Current state", "track_todo": "To do", "track_constraints": "Rules"}
}
```

See [setup.md](setup.md#existing-notes) for other `words` keys.

**State entries.** Format each entry as a dated list item, such as `- 2026-11-22: Standardized 9,800 public solubility compounds.` The hook includes the two most recent entries.

**Constraints.** Prefix each constraint with an ID, such as `S1 Do not overwrite clean_compounds.parquet; downstream projects read it.` `labmemo check --records` flags constraints without an ID:

```text
problem: ~/work/mol-prep/AGENTS.md:13	Malformed line (Constraints)	- Do not overwrite clean_compounds.parquet; downstream projects read it.
```

## Decisions in notes, decision record files and chat logs

Each decision is a single line in `DECISIONS.md` containing an ID, date, summary, and your original wording in quotes. Source notes and decision files can stay where they are.

**Past decisions.** Add existing decisions chronologically (oldest first) using their original dates. For a decision record file, use its date and title and quote the sentence stating the rationale:

```markdown
## Setup
D1 2026-10-02 · Drop salt-containing entries before canonicalization (docs/adr/0001-salts.md) · "drop salts in the first pass"
```

**Replaced decisions.** Start the new decision text with `replaces D<n>:` to mark the earlier decision inactive. Then run `labmemo record index` with `--move-replaced` to archive superseded lines to `log/decisions_replaced.md`, and `labmemo history` to inspect the replacement chain:

```bash
printf 'D2 2026-11-05 · replaces D1: Strip counterions with RDKit SaltRemover and canonicalize parent SMILES · "strip counterions to the parent SMILES"\n' >> DECISIONS.md
labmemo record index mol-prep --move-replaced
labmemo history mol-prep D2
```

**Decisions in chat logs.** `labmemo sessions -q TEXT` searches your messages in past Claude Code sessions. Add `--codex` to search Codex sessions. Ask your agent to list the decisions it finds with their dates, and review the list before the agent writes them to `DECISIONS.md`.

**Future decisions.** Record new decisions with `labmemo record decide`, which assigns the next ID and date and shows existing active decisions under the same `##` heading. Add the heading before recording the first decision under a new topic.

```bash
labmemo record decide mol-prep "Aggregate duplicate standardized SMILES by median rather than mean" "use the median so outliers don't pull it" --topic Setup
```

## A changelog or a journal as `LOG.md`

`LOG.md` contains one `##` section per entry, with each heading starting with the date. Reformat existing changelog or journal headings to match:

```markdown
## 2026-11-05 Counterion stripping enabled
- Switched to RDKit SaltRemover and re-standardized parent structures.

## 2026-10-10 Raw dataset imported
- Loaded 11,400 aqueous solubility entries from public sources.
```

labmemo inserts new entries at the top. `labmemo nightly --apply` archives entries from earlier months to `log/YYYY-MM.md`, where `labmemo search` continues to find them.

## Multiple projects

To import an existing workspace when creating a config, run `labmemo init --harness ~/work`. This adds a source of type `"harness"` for the existing workspace layout described in [records.md](records.md#other-sources).

Register each project under `sources` in the config, either via `labmemo add` or by editing the file directly. Use `aliases` (`--alias` in `labmemo add`) for alternate names used in prompts:

```json
{
  "sources": [
    {"type": "project", "name": "solubility-qsar", "root": "~/work/solubility-qsar", "aliases": ["solubility QSAR", "logS model"]},
    {"type": "project", "name": "mol-prep", "root": "~/work/mol-prep"},
    {"type": "project", "name": "virtual-screen", "root": "~/work/virtual-screen"}
  ],
  "exclude_paths": ["~/work/mol-prep/private"]
}
```

By default, labmemo also reads `README.md` and reports in dated working directories (such as `20261120_salt_audit/`) under each project root. Set `"dated": false` on a source to skip dated directories.

## Notes and papers

**Notes and knowledge files.** A `markdown` source indexes each `##` section of every `.md` file under its root as a record:

```json
{"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"}
```

**Bookshelf.** A `bookshelf` source can hold papers and other documents. Give each item a directory with an `ABSTRACT.md`.

```json
{"type": "bookshelf", "root": "~/papers"}
```

In `ABSTRACT.md`, the first heading provides the title, and metadata lines such as `- Authors:`, `- Year:`, `- DOI:`, and `- arXiv:` populate the catalog:

```markdown
# Analyzing Learned Molecular Representations for Property Prediction

- Authors: Yang K, Swanson K, Jin W, Coley C W, Eiden P, Gao H, Guzman-Perez A, Hopper T, Kelley B, Mathea M, Palmer A, Settels V, Jaakkola T, Jensen K, Barzilay R
- Year: 2019
- DOI: 10.1021/acs.jcim.9b00237
- arXiv: 1904.01561

## Summary
Compares directed message passing neural networks (D-MPNN) with fixed molecular descriptors across public and industrial property datasets using scaffold splits.
```

- `labmemo shelf catalog` writes `CATALOG.tsv` in the shelf root. Once `CATALOG.tsv` exists, only listed items become records, so re-run the command after adding an item (`labmemo nightly --apply` also runs it).
- `labmemo check --records` expects an `INDEX.md` in each directory above the document directories, listing its entries.
- `labmemo papers --update` extracts text from PDFs for full-text search (requires `pypdf`).

## Verification

Compare the source and migrated decisions by ID, original wording, status, and successor. Count missing, duplicate, and extra records, then run the checks below.

```bash
labmemo check                      # projects, records and missing files
labmemo check --records            # the form of the records and the references
labmemo decisions mol-prep         # the active decisions, one line each
labmemo search "duplicate"         # a word from your own notes
labmemo recall mol-prep --task "export stereoisomer summary"
labmemo hook claude --dry-run --prompt "Export the stereoisomer summary in mol-prep." --cwd ~
```

`recall` prints the context that the hook injects for a project and refreshes the name index used for one-line references. Without this refresh, a newly added project or paper may be missing from the next prompt's references because the hook checks for changed files at most once every two minutes.

The last command previews what the hook injects when a prompt mentions the project:

```text
labmemo: state of project mol-prep (~/work/mol-prep/AGENTS.md) · updated 2026-11-22
If a record, the files or code, a decision and a constraint disagree, report it.
Never put record numbers or labels of runs (D3, run2) in slides, reports or anything handed to others. In a reply, write the content; only when the number is needed, add it after: "scaffold split for evaluation (D3)".
# mol-prep — Project status

## Purpose
Standardize SMILES, strip salts, and merge duplicates.
…
```

## Removal

Because labmemo stores records directly in your Markdown files, your notes remain readable without it. To remove labmemo, clean up the locations below:

| Location | What labmemo wrote | How to undo it |
|---|---|---|
| Project | Lines added by `record` to `DECISIONS.md`, `LOG.md`, and `AGENTS.md`, files under `log/`, and an empty `.record.lock` | Keep the Markdown files or revert them with version control. |
| Paper shelf | `CATALOG.tsv` | Delete it. |
| Client | Hook entries in `~/.claude/settings.json`, `~/.codex/hooks.json` (plus `hooks = true` in `~/.codex/config.toml`), or `~/.gemini/config/hooks.json`, and the skill in `skills/labmemo` | Restore the `.bak` backup saved by `labmemo setup` next to each pre-existing settings file, or remove the entries whose commands run `labmemo hook`. Delete `skills/labmemo`. |
| Config | `~/.config/labmemo/config.json` (and `<shared_dir>/.labmemo/` for any shared spaces) | Delete it. |
| Shared records | `~/.labmemo` (know-how and notes written with `labmemo note`) | Keep it if you want those notes, or delete it. |
| Cache and state | `~/.local/state/labmemo` and `labmemo-*` directories under the system temporary directory | Delete them. labmemo rebuilds caches and indexes from your files, but the saved messages and searches in the state directory are gone for good. |

If you added a cron job for `labmemo nightly`, remove it as well.
