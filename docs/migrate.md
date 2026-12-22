# Migration of existing projects

English | [日本語](migrate.ja.md)

This guide explains how to adapt existing project files—such as `AGENTS.md` or `CLAUDE.md`, decision records, a changelog, or a folder of papers—to the Markdown formats research-mem expects. research-mem never deletes files, but migration modifies existing ones, so work on a branch or keep a backup.

## Delegation to an agent

Your agent can handle the migration for you. Paste a prompt like this, substituting your own project path:

> Read research-mem's docs/migrate.md and migrate the project at ~/work/petase-md into research-mem. Keep my existing files and show me a plan before changing anything. For each decision, use the date and my original wording from the source note. Finally, run `research-mem check --records` and show me the output.

## Required files and config

Each project requires a config entry and three files in its root directory:

| File | Expected content |
|---|---|
| `AGENTS.md` | Project track containing `## Purpose`, `## State`, `## To-do`, and `## Constraints`. |
| `DECISIONS.md` | One line per decision under `## Decisions` or a topic heading: `D<n> YYYY-MM-DD · text · "words"`. |
| `LOG.md` | One section per entry: `## YYYY-MM-DD title`. |

See [records.md](records.md) for the full format specification.

`research-mem check` flags missing files, and `research-mem record` refuses to write decisions without `DECISIONS.md`. Run `research-mem add` to register the project in the config and create heading-only starter `DECISIONS.md` and `LOG.md` files:

```bash
research-mem add ~/work/petase-md
```

```text
research-mem: registered /home/you/work/petase-md as petase-md in /home/you/.config/research-mem/config.json
research-mem: wrote /home/you/work/petase-md/DECISIONS.md
research-mem: wrote /home/you/work/petase-md/LOG.md
```

The project name defaults to the directory name (override with `--name`); existing files and other config entries are left untouched. Ask your agent to add alternative search terms to frequently used ones with `research-mem record keywords ID "a, b"`.

## A track in another format

**Projects with only `CLAUDE.md`.** Move your project notes into `AGENTS.md` and leave a single `@AGENTS.md` line in `CLAUDE.md`. Claude Code loads `AGENTS.md` through that reference, while Codex reads it directly.

**Custom headings.** The hook includes the purpose, state, to-do, and constraints sections; any other sections in `AGENTS.md` remain untouched. To have research-mem recognize custom headings for those four sections, either:

1. **Rename them** to `## Purpose`, `## State`, `## To-do`, and `## Constraints` (recommended when headings vary across projects).
2. **Map them in the config with `words`**, which applies to every configured project (use this when all your projects share the same headings):

```json
{
  "words": {"track_purpose": "Overview", "track_state": "Current state", "track_todo": "To do", "track_constraints": "Rules"}
}
```

See [setup.md](setup.md#existing-notes) for other `words` keys.

**State entries.** Format each entry as a dated list item, such as `- 2026-11-22: Three 200 ns production runs are done.` The hook includes the two most recent entries.

**Constraints.** Prefix each constraint with an ID, such as `S1 Keep the production trajectories; other projects read them.` `research-mem check --records` flags constraints without an ID:

```text
problem: ~/work/petase-md/AGENTS.md:13	Malformed line (Constraints)	- Keep the production trajectories; other projects read them.
```

## Decisions in notes, decision record files and chat logs

Each decision is a single line in `DECISIONS.md` containing an ID, date, summary, and your original wording in quotes. Source notes and decision files can stay where they are.

**Past decisions.** Add existing decisions chronologically (oldest first) using their original dates. For a decision record file, use its date and title and quote the sentence stating the rationale:

```markdown
## Setup
D1 2026-10-02 · Use ff14SB with TIP3P water (docs/adr/0001-force-field.md) · "the same setup as the earlier runs"
```

**Replaced decisions.** Start the new decision text with `replaces D<n>:` to mark the earlier decision inactive. Then run `research-mem record index` with `--move-replaced` to archive superseded lines to `log/decisions_replaced.md`, and `research-mem history` to inspect the replacement chain:

```bash
printf 'D2 2026-11-05 · replaces D1: Use ff19SB with OPC water · "ff19SB goes with OPC"\n' >> DECISIONS.md
research-mem record index petase-md --move-replaced
research-mem history petase-md D2
```

**Decisions in chat logs.** `research-mem sessions -q TEXT` searches your messages in past Claude Code sessions. Add `--codex` to search Codex sessions. Ask your agent to list the decisions it finds with their dates, and review the list before the agent writes them to `DECISIONS.md`.

**Future decisions.** Record new decisions with `research-mem record decide`, which assigns the next ID, adds the date, and shows active decisions under the same topic (`##` heading in `DECISIONS.md`). Add any new topic heading before recording its first decision:

```bash
research-mem record decide petase-md "Run each production run for 200 ns" "200 ns for every run" --topic Setup
```

## A changelog or a journal as `LOG.md`

`LOG.md` contains one `##` section per entry, with each heading starting with the date. Reformat existing changelog or journal headings to match:

```markdown
## 2026-11-01 Protonation states set
- The catalytic His as HID.

## 2026-10-10 System built
- PETase with a bound PET fragment.
```

research-mem inserts new entries at the top. `research-mem nightly --apply` archives entries from earlier months to `log/YYYY-MM.md`, where `research-mem search` continues to find them.

## Multiple projects

Register each project under `sources` in the config, either via `research-mem add` or by editing the file directly. Use `aliases` (`--alias` in `research-mem add`) for alternate names used in prompts:

```json
{
  "sources": [
    {"type": "project", "name": "petase-path", "root": "~/work/petase-path", "aliases": ["PETase path", "TS search"]},
    {"type": "project", "name": "petase-md", "root": "~/work/petase-md"},
    {"type": "project", "name": "mlip-bench", "root": "~/work/mlip-bench"}
  ],
  "exclude_paths": ["~/work/petase-md/private"]
}
```

By default, research-mem also reads `README.md` and reports in dated working directories (such as `20261120_ts_scan/`) under each project root. Set `"dated": false` on a source to skip dated directories.

## Notes and papers

**Notes and knowledge files.** A `markdown` source indexes each `##` section of every `.md` file under its root as a record:

```json
{"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"}
```

**A shelf of papers.** A `bookshelf` source expects one directory per paper, each containing an `ABSTRACT.md`:

```json
{"type": "bookshelf", "root": "~/papers"}
```

In `ABSTRACT.md`, the first heading provides the title, and metadata lines such as `- Authors:` and `- Year:` populate the catalog:

```markdown
# MACE: Higher Order Equivariant Message Passing Neural Networks for Fast and Accurate Force Fields

- Authors: Batatia I, Kovács D P, Simm G N C, Ortner C, Csányi G
- Year: 2022
- arXiv: 2206.07697

## Summary
MACE is an equivariant message passing neural network that uses higher body order messages.
```

- `research-mem shelf catalog` writes `CATALOG.tsv` in the shelf root. Once `CATALOG.tsv` exists, only papers listed in it become records, so re-run the command after adding a paper (`research-mem nightly --apply` also runs it).
- `research-mem check --records` expects an `INDEX.md` in each directory above the paper folders, listing its entries.
- `research-mem papers --update` extracts text from PDFs for full-text search (requires `pypdf`).

## Verification

Run the following commands to verify your migrated setup and records:

```bash
research-mem check                      # projects, records and missing files
research-mem check --records            # the form of the records and the references
research-mem decisions petase-md        # the active decisions, one line each
research-mem search "protonation"       # a word from your own notes
research-mem recall petase-md --task "cluster the trajectories"
research-mem hook claude --dry-run --prompt "Cluster the trajectories of petase-md." --cwd ~
```

`recall` prints the context that the hook injects for a project and refreshes the name index used for one-line references. Without this refresh, a newly added project or paper may be missing from the next prompt’s references because the hook checks for changed files at most once every two minutes.

The last command previews what the hook injects when a prompt mentions the project:

```text
research-mem: state of project petase-md (~/work/petase-md/AGENTS.md) · updated 2026-11-22
If a record, the files or code, a decision and a constraint disagree, report it.
# petase-md — Project track

## Purpose
Run MD of PETase with a bound PET fragment.
…
```

## Removal

Because research-mem stores records directly in your Markdown files, your notes remain readable without it. To remove research-mem, clean up the locations below:

| Location | What research-mem wrote | How to undo it |
|---|---|---|
| Project | Lines added by `record` to `DECISIONS.md`, `LOG.md`, and `AGENTS.md`, files under `log/`, and an empty `.record.lock` | Keep the Markdown files or revert them with version control. |
| Paper shelf | `CATALOG.tsv` | Delete it. |
| Client | Hook entries in `~/.claude/settings.json` (or `~/.codex/hooks.json` plus `hooks = true` in `~/.codex/config.toml`) and the skill in `skills/research-mem` | Restore the `.bak` backup saved by `research-mem setup` next to each pre-existing settings file, or remove the entries whose commands run `research_mem hook`. Delete `skills/research-mem`. |
| Config | `~/.config/research-mem/config.json` | Delete it. |
| Store | `~/.research-mem` (know-how and notes written with `research-mem note`) | Keep it if you want those notes, or delete it. |
| Cache and state | `~/.local/state/research-mem` and `research-mem-*` directories under the system temporary directory | Delete them. research-mem rebuilds caches and indexes from your files, but the saved statements and searches in the state directory are gone for good. |

If you added a cron job for `research-mem nightly`, remove it as well.
