# Records

English | [日本語](records.ja.md)

Your Markdown files remain the source of truth: the project's own files and the store's, below. research-mem keeps nothing else, and rebuilds its cache and the hooks' SQLite reference index from them; on each request it re-reads the files that changed. A heading and the prose under it are read as they stand, while the structured lines below follow a format: `record` writes a decision `D<n>` and an incident entry for you, and you write a constraint `S<n>` in the track yourself. `research-mem check --records` reports what it finds wrong in them, such as a log reference that leads nowhere or an incident whose review is missing. Parsed text from large files (such as HTML reports) is cached under `~/.local/state/research-mem/` and reused only when the source file's size and modification time are unchanged.

<img src="figures/files-index.svg" alt="Project files and index layout. The three project files are AGENTS.md (purpose, state, to-dos, and constraints), DECISIONS.md (one line per decision with ID, date, decision, and the user's words, plus rejections), and LOG.md (dated entries). Below them is the index: tables rec (one row per record), term (words in each record), name (names a text can contain), and src (files read). A session ledger stores the user's prompts and answers." width="830">

## Sources

### `project` sources

research-mem reads these files under `root` when present (with [`records_dir`](setup.md#configuration) set, everything except `AGENTS.md` and the dated directories is under `<records_dir>/<name>/` instead):

| File | Records |
|---|---|
| `DECISIONS.md` | One record per decision line (`D<n> YYYY-MM-DD · text · "words"` or `D<n> YYYY-MM-DD · text · (agent's choice)`) and one per rejection line (`× YYYY-MM-DD · proposal · reason`). The preceding `##` heading sets a decision's topic. |
| `log/decisions_replaced.md` | Superseded or retired decisions. Headings `## YYYY-MM-DD corrected by D<n>`, `## YYYY-MM-DD replaced by D<n>`, and `## YYYY-MM-DD retracted: reason` set the status and link to a successor when one exists; other headings mark retired decisions. |
| `AGENTS.md` | The project track. One record per `##` section (for example, `Purpose`, `State`, and `To-do`). Each `S<n> text` line (plain or bulleted) under `## Constraints` is a separate constraint. |
| `LOG.md`, `log/YYYY-MM.md` | One record per dated section `## YYYY-MM-DD title`. Sections whose titles start with `incident` become incident records; sections titled `attempt (failed\|partial\|worked): FILE: what was tried` become attempts on that file. Monthly logs also supply replaced, corrected or retracted decisions missing from both decision files. |
| `ARCHIVE.md` | One record per section `## A<n> YYYY-MM-DD section`, with the full text of a shortened track item (see [Project file updates](#project-file-updates)). |
| `YYYYMMDD_name/` (dated working directories) | Notes, dated from the directory name. Matching files are `README.md`, `report*.md`, and `report*.html` directly inside the directory; `README.md` one level down; and `.md` or `.html` files in `report*` subdirectories. Each file yields one note per `##` section (`<h1>` or `<h2>` in HTML), plus one for any text before the first heading. Set `"dated": false` on the source to skip these directories. |

Decisions, constraints, and archived items take their IDs from their numbers (for example, `petase-path:D12`, `petase-path:S3`, `petase-path:A7`). Rejections and log sections take theirs from the date and a hash of the text or title. IDs do not change when surrounding lines are added.

### Other sources

- A `markdown` source yields one record per `##` section of every `.md` file under `root`, outside hidden directories.
- A `bookshelf` source is a library with one directory per paper, each holding an `ABSTRACT.md`. Each paper becomes a `paper` record with the ID `shelf:<directory name>`. If `CATALOG.tsv` exists at the root, only the papers it lists become records: its first column gives each paper's directory path relative to the root, and its row supplies the record's first author, year, title, DOI, and arXiv ID. Any `INDEX.md` in a directory above the papers yields `shelf` records. Full-text search scans, page by page, the PDF text that `research-mem papers --update` extracts into the source's `"pages"` directory (by default under `~/.local/state/research-mem/`).
- A `harness` source reads a fixed directory layout:
  - `desk/projects.tsv`: the project map (English columns `project`, `aliases`, `track`, `domain`, and optional `description`).
  - `AGENTS.md` and `ORIGINS.md`: the always-on rules and their origins (kind `origin`).
  - `RESEARCH.md` and the Markdown files under `skills/`: the shared research rules (applied to projects in the `research` domain) and the skills. Each bullet under `Required rules` in `RESEARCH.md` or a skill becomes a rule.
  - `knowledge/*/*.md` and `knowledge/*/INDEX.md`: the knowledge files and the rows of each index.
  - `bookshelf/`: the shelf of papers, with extracted page text in `state/bookshelf_text/`.
  - `scenes.tsv`: read by the hooks (English columns `scene`, `source`, `prompt words`, `command`, `path`, and `project`).

In these Markdown files, a `##` section longer than 8,000 characters yields one record per part between its `###` headings.
  - Hidden files: files listed in `state/flagged.tsv`, and files under the roots listed in `hooks/zones.tsv` other than READMEs, task notes, and the project records (`AGENTS.md`, `DECISIONS.md`, `LOG.md`, and `log/`).
- Past sessions are read from `~/.claude/projects/*/*.jsonl` and `~/.codex/sessions/`, or from the directories set in `"sessions": {"claude": [...], "codex": [...]}`.

### Visibility and ranking

Every agent running research-mem has the same access to records. Paths or globs in `exclude_paths` hide files from the hooks and all commands, including `read` by ID.

Search ranks records by the share of query words they contain, not by date: in research, a result from months ago can still decide today's choice, so a record keeps its place until a newer decision replaces or corrects it.

### Record origins

- User decisions carry the user's words as a quotation in the last field; older decisions without a third field also count as user decisions. Both keep their usual display.
- Agent choices carry `(agent's choice)` in the last field (`（agent が選択）` in Japanese). Both forms are recognized under either language setting. The CLI and hook label them `[agent's choice]` (`［agent が選択］` in Japanese).
- Reference material is everything else: knowledge files, papers, notes, and shared-rule proposals that the owner has not reviewed. The hook points to matching knowledge files and papers in one line each. A paper name in a prompt calls up a reference when the prompt contains a literature term, DOI, or arXiv ID. The agent looks up everything else on demand.

In JSON output, decision records include a `by` field set to `user` or `agent`.

## Project file updates

With `"write_project_files": false`, `record decide` and `record incident` (including `--minor`) write to the store and print the record ID and path. Use `search` and `read ID` to retrieve them. The `decisions` list covers only project files. Commands that edit project records, including `decide --topic`, `--replaces` and `--corrects`, fail before writing. Keywords given with `--keywords` still go to the keyword table in the config. This setting applies to `record`, so `add`, `rotate` and `nightly --apply` can still change project files.

By default, `research-mem record decide|premises|keywords|reject|retract|done|log|incident|rule|attempt|index|archive` writes entries in the formats research-mem reads:

- `decide` appends `D<n> YYYY-MM-DD · text · "words"` under `## Decisions` (or the topic's `##` heading) in `DECISIONS.md`, using the next number after the largest `D<n>` in the project's decision and log files.
  - Pass `--by agent` to write `(agent's choice)` instead of a quotation. For a user decision, supply the user's words, with or without `--by user`.
  - Start the text with `[Pending]` to omit it from the active decision index. Pass `--title T` to put a short title in front of the text as `[T] `, which the hook's one-line references show.
  - A decision that changes an earlier one can start its text with `replaces D3:` or `corrects D3:`. Passing `--replaces` or `--corrects` also moves the earlier lines to `log/decisions_replaced.md`. If earlier lines remain because only the text prefix was written, `nightly` lists them, and `record index PROJECT --move-replaced` moves them verbatim under the replacing decision's date and number (`--dry-run` lists them).
  - Pass `--rests-on "D3, other-project:D5"` to name the active decisions this one rests on; the line then holds ` (rests on D3, other-project:D5)` before the user's words. Name only those whose change would make you reconsider this decision. When one changes, the decision is marked `[check: premise …]` and stays in force: replace it if it no longer holds, or renew its premises with `record premises PROJECT D<n> "D7, other-project:D5"`. The list replaces the old one, so include the premises that did not change (`none` removes them all).
  - After `--replaces`, `--corrects` or `retract`, the command lists up to ten active decisions that rest on or cite the changed one; `research-mem dependents PROJECT D<n>` lists them all. Decisions recorded without `--rests-on` are found by the numbers they cite.
  - With `"record": {"confirm_similar": true}`, `record decide` stops and lists any active decision in the project that shares at least half of the new decision's words. Re-run with `--replaces` or `--corrects`, or with `--beside D<n>` to keep both in force.
- `reject` appends `× YYYY-MM-DD · proposal · reason` under `## Rejected` in `DECISIONS.md`. With `--reopen-when "condition"`, the line ends with ` · reopen when: condition`.
- `log` appends `## YYYY-MM-DD title` to `LOG.md`, ending with a `session:` line that names the client session when known.
- `incident` appends `## YYYY-MM-DD incident: title` to `LOG.md` with `Problem:`, `Impact:`, `Cause:`, and `Fix:` lines, then `Rule:` (from `--rule`, one sentence an agent must follow at the target), `On:` (from `--on`, the files or directories where the same mistake could happen again, or `none`) and one `Error:` line for each `--error` (an excerpt of the error output, eight characters or more). Pass `--affects "search method: result"` (or `--affects none "reason"`) to add an `Affects:` line. For a slip noticed and fixed at once with no effect outside the session, `record incident --minor PROJECT "title"` writes a single heading line `## YYYY-MM-DD incident (minor): title`, which the `Affects:` check and the incident review skip.
- `rule` gives an incident already in `LOG.md` or `log/YYYY-MM.md` its `Rule:`, `On:` and `Error:` lines, replacing those it had.
- `done` moves a numbered item verbatim from `## To-do` into `## YYYY-MM-DD Done: To-do <n>` at the top of `LOG.md`.
- `archive` keeps the track short without losing text. Every item in `## State` or `## To-do` longer than one sentence is cut to its first sentence (up to 300 characters, then `…`) plus a mark such as `[A7]`, and its lines move verbatim to the end of `ARCHIVE.md` under `## A7 YYYY-MM-DD State`. `research-mem read petase-path:A7` returns the full text, and `search` finds it. Single-sentence items stay as they are, and a line under `## State` explains how to read the marks. If a cut item grows again, it moves again under the next number. With `"record": {"archive": true}` in the config, every `record` write other than `keywords` does this to the project it writes to.

After a `record` write (other than `archive` and `keywords`) and during `research-mem nightly --apply`, research-mem checks whether the track exceeds 8 KB (8,192 bytes). If it does, research-mem moves dated state lines to `LOG.md`, oldest first, until the track fits or no more lines can move. The three newest dated entries stay, as do entries an open to-do refers to by D or S number, path, dated directory name or name in backticks. References written in the archived originals of shortened items count too.

If the track is still too large, both commands shorten items in Purpose, State, To-do and References as needed, even when `record.archive` is off. Each shortened item keeps its archive number and its first sentence, or a shorter opening followed by `…` when the first sentence does not fit. The full text stays in `ARCHIVE.md`. Constraints stay in full. If the track still exceeds the limit, both commands report the excess and the sizes of the largest sections, up to three. Run `research-mem nightly` without `--apply` to preview the changes.

`research-mem rotate` moves earlier months of `LOG.md` to `log/YYYY-MM.md`.

Several agents can write at the same time. Each write holds a POSIX lock on `<project>/.record.lock` (the lock the harness's own `record` tool takes), re-reads each file just before replacing it, writes it to a temporary file, and renames it into place. If a file changed after it was read, the write starts over once; if it changes again, the write is refused. `record` never writes to files hidden by `exclude_paths` or by the harness.

## Japanese records

Set `"language": "ja"` to use Japanese syntax and messages:

| Element | Japanese syntax |
|---|---|
| Track headings | `## 目的と結論`, `## 現状`, `## 今後の作業`, `## 本 project 固有の制約` |
| Decisions | `D<n> YYYY-MM-DD · text · 「words」` |
| Text of a decision that changes an earlier one | `D<n> を置き換え`, `D<n> を訂正` |
| Pending prefix, title | `〔保留〕`, `【題】` |
| Rejections heading | `## 却下` |
| `log/decisions_replaced.md` headings | `## YYYY-MM-DD D<n> で置き換え`, `## YYYY-MM-DD D<n> で訂正`, `## YYYY-MM-DD 撤回：理由` |
| Incident fields | `問題：`, `影響：`, `原因：`, `対処：`, `指示：`, `対象：`, `エラー文：`, `影響先：` (pass `"検索の方法：結果"` to `--affects`) |
| Minor incident | `## YYYY-MM-DD incident（軽微）：題` |
| Attempt | `試行（失敗\|一部成功\|成功）：FILE：試したこと` |
| Mark that points to the full text in `ARCHIVE.md` | `〔A7〕` |
| Harness map columns | `別名`, `分野`, `中身` |
| `Required rules` heading in skills and scenes | `必須` |

## Store

Know-how, proposed rules, and notes that do not belong in a project file go into the store. Each store record is written to `<store>/<project>/<id>.md` (`<store>/_shared/` for records without a project; `:` in the ID becomes `_` in the file name) with brief front matter:

```markdown
---
id: petase-path:k-20261127-1a2b3c
project: petase-path
scope: project
kind: knowhow
title: Pass the frozen-atom list to the IRC
date: 2026-11-27
conditions: when an IRC starts from a TS of the cluster model
sources: ["petase-path:D12"]
---
Without the frozen atoms, the edge of the cluster model drifts along the IRC.
```

To correct a store record, write a new one with `supersedes`. You can keep the store in a Git repository or on a shared file system. research-mem writes each file under a temporary name, flushes it to disk, and then links it into place, so a record is never half-written or overwritten. Appends to `reviews.md` hold a lock, so concurrent appends cannot mix text within a line.

## Rule approval

An agent can propose a rule with `research-mem note rule "…"`. It stays a `candidate`, hidden from `recall`, until you set its status and scope with `research-mem review`:

```bash
research-mem read shared:r-20261127-1a2b3c
research-mem review shared:r-20261127-1a2b3c trial  --scope project:petase-path --note "try on the current TS search"
research-mem review shared:r-20261127-1a2b3c active --scope global              --note "held on two projects"
research-mem review shared:r-20261127-1a2b3c retired --note "the job script does this now"
```

Each line in `<store>/reviews.md` records a review and the record's revision at the time. If the title or body changes afterward, the record becomes `needs-review` and `research-mem check` lists it. Superseding a reviewed record leaves the older record's status unchanged; review it again to retire it.

`research-mem review` does not check who runs it, so an agent with shell access can run it; the skill tells agents to leave reviews to the owner. Rules read from source files need no review.
