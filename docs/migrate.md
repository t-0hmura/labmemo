# Migration of existing projects

English | [日本語](migrate.ja.md)

This guide covers projects that already have notes, such as an `AGENTS.md` or `CLAUDE.md`, decision records, a changelog or a folder of papers. memo-cross expects Markdown in a fixed format; each section below shows how to adapt one type of file. memo-cross deletes nothing, but these steps modify your existing files, so work on a branch or keep a backup.

## Delegation to an agent

Your agent can handle the migration for you. Paste a prompt like this one, using your own path:

> Read memo-cross's docs/migrate.md and bring the project at ~/work/petase-md into memo-cross. Keep my existing files and show me the plan before changing anything. For each decision, take the date and my original wording from the note where it was made. At the end, run `memo-cross check --records` and show me the output.

## Required files and config

A project is a directory with three files in its root and one entry in the config.

| File | What memo-cross expects |
|---|---|
| `AGENTS.md` | The project track, containing `## Purpose`, `## State`, `## To-do` and `## Constraints`. |
| `DECISIONS.md` | One line per decision under `## Decisions` or a topic heading: `D<n> YYYY-MM-DD · text · "words"`. |
| `LOG.md` | One section per entry: `## YYYY-MM-DD title`. |

`memo-cross check` flags missing files, and `memo-cross record` refuses to write a decision if `DECISIONS.md` does not exist. Run `memo-cross add` to register the project in the config and create starter `DECISIONS.md` and `LOG.md` files with only their headings:

```bash
memo-cross add ~/work/petase-md
```

```text
memo-cross: registered /home/you/work/petase-md as petase-md in /home/you/.config/memo-cross/config.json
memo-cross: wrote /home/you/work/petase-md/DECISIONS.md
memo-cross: wrote /home/you/work/petase-md/LOG.md
```

By default, the project takes the directory name (override with `--name`). Existing files and the rest of the config are left untouched.

Ask the agent to add alternative search terms to frequently used records with `memo-cross record keywords ID "a, b"`.

See [records.md](records.md) for the full format specification.

## A track in another format

**Projects with only `CLAUDE.md`.** Move your project notes into `AGENTS.md` and leave a single line, `@AGENTS.md`, in `CLAUDE.md`. Claude Code loads the track through that line, and Codex reads `AGENTS.md` directly.

**Custom headings.** The hook shows the sections for purpose, state, to-dos and constraints; sections with other headings remain in the file untouched. To have memo-cross recognize your headings, choose one of two options:

1. **Rename them** to `## Purpose`, `## State`, `## To-do` and `## Constraints`. Prefer this when your projects use different headings.
2. **Map them in the config with `words`.** Because this mapping applies to every project in the config, use it when all your projects share the same headings:

```json
{
  "words": {"track_purpose": "Overview", "track_state": "Current state", "track_todo": "To do", "track_constraints": "Rules"}
}
```

See [setup.md](setup.md#existing-notes) for the other `words` keys.

**State entries.** Write each entry as a list item starting with its date, such as `- 2026-11-22: Three 200 ns production runs are done.` The hook shows the two newest entries.

**Constraints.** Prefix each constraint with an ID, such as `S1 Keep the production trajectories; other projects read them.` Constraints without an ID are flagged by `memo-cross check --records`:

```text
problem: ~/work/petase-md/AGENTS.md:13	Malformed line (Constraints)	- Keep the production trajectories; other projects read them.
```

## Decisions in notes, decision record files and chat logs

Each decision becomes one line in `DECISIONS.md`: its ID, date, what was decided and your wording in quotation marks. The file where it was written can stay where it is.

**Past decisions.** Add them to `DECISIONS.md` in this form, oldest first, using their original dates. For a decision record file, take the date and title from the file and quote the sentence that states the rationale:

```markdown
## Setup
D1 2026-10-02 · Use ff14SB with TIP3P water (docs/adr/0001-force-field.md) · "the same setup as the earlier runs"
```

**Replacement of an earlier decision.** Start the decision text with `replaces D<n>:` to mark the earlier decision inactive, then run the second command below to move the replaced line to `log/decisions_replaced.md`:

```bash
printf 'D2 2026-11-05 · replaces D1: Use ff19SB with OPC water · "ff19SB goes with OPC"\n' >> DECISIONS.md
memo-cross record index petase-md --move-replaced
memo-cross history petase-md D2
```

**Decisions in chat logs.** `memo-cross sessions -q TEXT` searches what you said in past Claude Code and Codex sessions. Ask the agent to list the decisions it finds with their dates, and review the list before it writes them.

**Future decisions.** Record new decisions with `memo-cross record decide`. It assigns the next ID, dates the entry and shows active decisions under the same topic. A topic is a `##` heading in `DECISIONS.md`; add the heading before recording the first decision under it:

```bash
memo-cross record decide petase-md "Run each production run for 200 ns" "200 ns for every run" --topic Setup
```

## A changelog or a journal as `LOG.md`

`LOG.md` holds one `##` section per entry, with each heading starting with the date. Reformat existing changelog or journal headings to match:

```markdown
## 2026-11-01 Protonation states set
- The catalytic His as HID.

## 2026-10-10 System built
- PETase with a bound PET fragment.
```

memo-cross adds new entries at the top. `memo-cross nightly` archives entries from earlier months to `log/YYYY-MM.md`, where `memo-cross search` still finds them.

## Multiple projects

Each project is an entry in `sources`, added via `memo-cross add` or edited directly. Use `aliases` (`--alias` in `memo-cross add`) for alternate names you use in prompts.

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

By default, memo-cross also reads `README.md` and reports inside dated working directories (such as `20261120_ts_scan/`) under a project root. Set `"dated": false` on a source to skip them.

## Notes and papers

**Notes and knowledge files.** A `markdown` source turns each `##` section of every `.md` file under its root into a record:

```json
{"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"}
```

**A shelf of papers.** A `bookshelf` source expects one directory per paper containing an `ABSTRACT.md`. The first heading provides the title, and lines such as `- Authors:` and `- Year:` populate the catalog:

```markdown
# MACE: Higher Order Equivariant Message Passing Neural Networks for Fast and Accurate Force Fields

- Authors: Batatia I, Kovács D P, Simm G N C, Ortner C, Csányi G
- Year: 2022
- arXiv: 2206.07697

## Summary
MACE is an equivariant message passing neural network that uses higher body order messages.
```

```json
{"type": "bookshelf", "root": "~/papers"}
```

- `memo-cross shelf catalog` writes `CATALOG.tsv` in the shelf root. Once this file exists, only papers listed in it become records, so re-run the command after adding a paper (`memo-cross nightly` also runs it).
- `memo-cross check --records` expects an `INDEX.md` listing the entries of each directory above the paper folders.
- `memo-cross papers --update` extracts text from PDF files for full-text search (requires `pypdf`).

## Verification

```bash
memo-cross check                      # projects, records and missing files
memo-cross check --records            # the form of the records and the references
memo-cross decisions petase-md        # the active decisions, one line each
memo-cross search "protonation"       # a word from your own notes
memo-cross recall petase-md --task "cluster the trajectories"
memo-cross hook claude --dry-run --prompt "Cluster the trajectories of petase-md." --cwd ~
```

`recall` prints what the hook injects for the project and refreshes the name index used for one-line references. Without it, the hook checks for changed files at most once every two minutes, so a newly added project or paper may be missing from the references in the next prompt.

The last command previews what a prompt naming the project receives:

```text
memo-cross: state of project petase-md (~/work/petase-md/AGENTS.md) · updated 2026-11-22
If a record, the files or code, a decision and a constraint disagree, report it.
# petase-md — Project track

## Purpose
Run MD of PETase with a bound PET fragment.
…
```

## Removal

Because memo-cross stores records in your own files, they stay readable without it. To remove memo-cross, clean up the locations below:

| Location | What memo-cross wrote | How to undo it |
|---|---|---|
| Project | Lines added by `record` to `DECISIONS.md`, `LOG.md` and `AGENTS.md`, files under `log/`, and an empty `.record.lock` | The Markdown files can stay, or you can revert them with version control. |
| Paper shelf | `CATALOG.tsv` | Delete it. |
| Client | Hook entries in `~/.claude/settings.json` (or `~/.codex/hooks.json` plus `hooks = true` in `~/.codex/config.toml`) and the skill in `skills/memo-cross` | Restore the `.bak` copy saved by `memo-cross setup` next to each pre-existing settings file, or remove the entries running `memo_cross hook`. Delete `skills/memo-cross`. |
| Config | `~/.config/memo-cross/config.json` | Delete it. |
| Store | `~/.memo-cross` (know-how and notes written with `memo-cross note`) | Keep it if you want those notes, or delete it. |
| Cache and state | `~/.local/state/memo-cross` and `memo-cross-*` directories under the system temporary directory | Delete them. memo-cross rebuilds caches and indexes from your files. |

If you added a cron job for `memo-cross nightly`, remove it as well.
