# Records

English | [日本語](records.ja.md)

Your Markdown files remain the source of truth. memo-cross keeps nothing that the files do not hold: on each request it re-reads the files that changed, and its cache and the hooks' reference index (a SQLite file) are rebuilt from them. It caches the parsed text of large files (such as HTML reports) under `~/.local/state/memo-cross/` and checks each source file's size and modification time before using its cached text.

<img src="figures/files-index.svg" alt="The three files of one project: AGENTS.md with the purpose, the state, the to-dos and the constraints, DECISIONS.md with one line per decision (ID, date, decision, the user's words) and the rejections, and LOG.md with dated entries. Below them, the index: the table rec with one row per record, term with the words of each record, name with the names a text can contain, and src with the files that were read. A session's ledger keeps the user's prompts and answers." width="830">

## What it reads

For a `project` source, memo-cross reads the following files if they exist under `root` (with [`records_dir`](setup.md#configure) set, all but `AGENTS.md` and the dated directories are under `<records_dir>/<name>/` instead):

| File | Records |
|---|---|
| `DECISIONS.md` | One per decision line `D<n> YYYY-MM-DD · text · "words"` or `D<n> YYYY-MM-DD · text · (agent's choice)`, and one per rejection line `× YYYY-MM-DD · proposal · reason`. The preceding `##` heading gives a decision its topic. |
| `log/decisions_replaced.md` | Old decisions. Headings `## YYYY-MM-DD corrected by D<n>`, `## YYYY-MM-DD replaced by D<n>` and `## YYYY-MM-DD retracted: reason` give the status and link to a successor when one exists. Other headings mark retired decisions. |
| `AGENTS.md` | One per `##` section, for example `Purpose`, `State` and `To-do`. Each `S<n> text` line (which can be a list item) under `## Constraints` is a separate constraint. |
| `LOG.md`, `log/YYYY-MM.md` | One per dated section `## YYYY-MM-DD title`. Sections whose titles start with `incident` become incident records, and sections `attempt (failed\|partial\|worked): FILE: what was tried` become attempts on that file. |
| `ARCHIVE.md` | One per section `## A<n> YYYY-MM-DD section`: the full text of a state or to-do item that the track holds as its first sentence (see [Writing into project files](#writing-into-project-files)). Its ID is, for example, `petase-path:A7`. |
| `YYYYMMDD_name/` (dated working directories) | Notes. Each matching file yields one note per `##` section (per `<h1>` or `<h2>` in HTML) and one for any text before the first heading. Matching files are top-level `README.md`, `report*.md` and `report*.html` files, `README.md` files one level down, and `.md` and `.html` files in directories named `report*`. Each note takes its date from the directory name. Set `"dated": false` on the source to skip them. |

Decisions and constraints take their IDs from their numbers, for example `petase-path:D12` and `petase-path:S3`. Rejections and log sections take theirs from the date and a hash of the text or title. IDs do not change when lines are added around them.

For a `markdown` source, memo-cross creates one record per `##` section of every `.md` file under its root, outside hidden directories.

A `bookshelf` source is a library with one directory per paper, each holding an `ABSTRACT.md`. Each paper becomes one record of kind `paper` with the ID `shelf:<directory name>`. If the root contains `CATALOG.tsv`, only the papers it lists become records: its first column lists them by directory path relative to the root, and each paper's record includes the first author, year, title, DOI and arXiv ID from its row. Each `INDEX.md` in a directory above the papers yields records of kind `shelf`. memo-cross searches page by page through the PDF text that `memo-cross papers --update` extracts into the source's `"pages"` directory (by default under `~/.local/state/memo-cross/`).

A `harness` source reads files from a fixed directory layout: a project map `desk/projects.tsv` (English columns `project`, `aliases`, `track`, `domain` and optional `description`), the always-on rules in `AGENTS.md` and their origins in `ORIGINS.md` (kind `origin`), the shared research rules `RESEARCH.md`, the Markdown files under `skills/`, the knowledge files `knowledge/*/*.md`, the rows of each `knowledge/*/INDEX.md` and the shelf of papers `bookshelf/` (page text in `state/bookshelf_text/`). Each bullet under `Required rules` in `RESEARCH.md` or a skill becomes a rule. The research rules apply to projects in the `research` domain. Files listed in `state/flagged.tsv` are hidden, and so are files under the roots listed in `hooks/zones.tsv` other than READMEs, task notes and the project records (`AGENTS.md`, `DECISIONS.md`, `LOG.md` and `log/`). The hooks also read `scenes.tsv` (English columns `scene`, `source`, `prompt words`, `command`, `path` and `project`).

Past sessions are read from `~/.claude/projects/*/*.jsonl` and `~/.codex/sessions/` (or the directories in `"sessions": {"claude": [...], "codex": [...]}`).

All agents that run memo-cross have the same access to records. `exclude_paths` (paths or globs) hides files from the hooks and all commands, including `read` by ID.

Search ranks a record by the share of the query's words it holds, not by its date: in research a result from months ago can still decide today's choice, so a record keeps its place until a newer decision replaces or corrects it.

### Where a record comes from

- A user decision has the user's words as a quotation in the last field. Older decisions with no third field also count as user decisions. Both keep their usual display and can be used to check a question before it is asked.
- An agent's choice has `(agent's choice)` in the last field (`（agent が選択）` in Japanese). The CLI and hook mark it with `[agent's choice]` (`［agent が選択］` in Japanese). The question check skips it.
- Reference material is everything else: knowledge files, papers, notes and shared-rule proposals that the owner has not reviewed. The hook points to matching knowledge files and papers in one line each. A paper name in a prompt calls up a reference when the prompt contains a literature term, DOI or arXiv ID. The agent looks the rest up on demand. The question check skips reference material.

Both forms of the marker can be read with either language setting. Decision records in JSON carry `by` with the value `user` or `agent`.

## Writing into project files

Pass `--by agent` to `record decide` to write `(agent's choice)` in place of the quotation. For a user decision, supply the user's words, with or without `--by user`.

`memo-cross record decide|reject|retract|done|log|incident|index|archive` adds lines in the formats that memo-cross reads:

- A decision goes under `## Decisions` or its topic's `##` heading in `DECISIONS.md` as `D<n> YYYY-MM-DD · text · "words"`. It gets the next decision number after the largest `D<n>` in the project's decision and log files. A decision that changes an earlier one can start its text with `replaces D3:` or `corrects D3:`. The writer moves the earlier lines to `log/decisions_replaced.md` when given `--replaces` or `--corrects`. Earlier lines left behind by a decision that only says `replaces D3:` or `corrects D3:` in its text are listed by `nightly`, and `record index PROJECT --move-replaced` moves them verbatim under the replacing decision's date and number (`--dry-run` lists them). Use `[Pending]` at the start of the decision text to omit it from the active decision index. `--title T` puts a short title in front of the text as `[T] `, which the hook's one-line references show. With `"record": {"confirm_similar": true}`, `record decide` stops when an active decision of the project shares half or more of the new decision's words, and lists it. Run it again with `--replaces`, `--corrects` or `--beside D<n>` (both stay in force).
- A rejection goes under `## Rejected` as `× YYYY-MM-DD · proposal · reason`.
- A log entry goes under `## YYYY-MM-DD title` in `LOG.md`, ending with a `session:` line that names the client session when one is known. An incident goes under `## YYYY-MM-DD incident: title` and has lines labeled `Problem:`, `Impact:`, `Cause:` and `Fix:`. Pass `--affects "search method: result"` (or `--affects none "reason"`) to write its `Affects:` line. A slip noticed and fixed at once, with no effect outside the session, can be a single heading line instead: `record incident --minor PROJECT "title"` writes `## YYYY-MM-DD incident (minor): title`, which the `Affects:` check and the incident review skip.
- `done` moves a numbered item from `## To-do`, verbatim, into `## YYYY-MM-DD Done: To-do <n>` at the top of `LOG.md`.
- `archive` keeps the track short without losing text. Every item of `## State` and `## To-do` that is longer than one sentence is cut to its first sentence and a mark such as `[A7]`, and the item's lines move, as they were, to the end of `ARCHIVE.md` under `## A7 YYYY-MM-DD State`. `memo-cross read petase-path:A7` gives the full text, and `search` finds it. An item of one sentence stays as it is, and a line under `## State` says how to read the marks. A cut item that grows again moves again under the next number. With `"record": {"archive": true}` in the config, every `record` write does this to the project it writes to.
- After a write, if the track is over 8 KB, its dated state lines older than 14 days that no open to-do refers to move to `LOG.md`, oldest first. `memo-cross rotate` moves earlier months of `LOG.md` to `log/YYYY-MM.md`.

Several agents can write at the same time. Each write holds a POSIX lock on `<project>/.record.lock` (the lock the harness's own `record` tool takes), reads each file again just before replacing it, writes it under a temporary name and renames it into place. If a file changed after it was read, the write starts over once; if it changes again, the write is refused. `record` never writes files hidden by `exclude_paths` or by the harness.

## Japanese records

Set `"language": "ja"` to use the Japanese syntax and messages. Tracks use `## 目的と結論`, `## 現状`, `## 今後の作業` and `## 本 project 固有の制約`. Decisions use `D<n> YYYY-MM-DD · text · 「words」`. A decision that changes an earlier one says `D<n> を置き換え` or `D<n> を訂正` in its text, pending items start with `〔保留〕`, and a title is written as `【題】`. Rejections go under `## 却下`. Headings in `log/decisions_replaced.md` are `## YYYY-MM-DD D<n> で置き換え`, `## YYYY-MM-DD D<n> で訂正` and `## YYYY-MM-DD 撤回：理由`. Incident fields are `問題：`, `影響：`, `原因：`, `対処：` and `影響先：`. Pass `"検索の方法：結果"` to `--affects`. A minor incident is `## YYYY-MM-DD incident（軽微）：題`. An attempt is `試行（失敗|一部成功|成功）：FILE：試したこと`. The mark that points to a full text in `ARCHIVE.md` is `〔A7〕`. The harness map uses `別名`, `分野` and `中身`, and skills and scenes use `必ず守る`.

## Store

Know-how, proposed rules and notes that do not belong in a project file go into the store. Each store record is written to `<store>/<project>/<id>.md` (`<store>/_shared/` for records without a project; `:` in the ID becomes `_` in the file name) with brief front matter:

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

To correct a store record, write a new one with `supersedes`. You can keep the store in a Git repository or put it on a shared file system. memo-cross writes each file under a temporary name, flushes it to disk and then links it into place, so a record is never half-written or overwritten. Lines appended to `reviews.md` are written under a lock, so concurrent appends cannot mix text within a line.

## Approving rules

An agent can propose a rule with `memo-cross note rule "…"`. It remains a `candidate`, hidden from `recall`. Use `memo-cross review` to set its status and scope:

```bash
memo-cross read shared:r-20261127-1a2b3c
memo-cross review shared:r-20261127-1a2b3c trial  --scope project:petase-path --note "try on the current TS search"
memo-cross review shared:r-20261127-1a2b3c active --scope global              --note "held on two projects"
memo-cross review shared:r-20261127-1a2b3c retired --note "the job script does this now"
```

Each line in `<store>/reviews.md` records a review and the record's revision at the time. If the record's title or body changes after the review, it becomes `needs-review` and `memo-cross check` lists it. Superseding a reviewed record leaves its status unchanged. Review the older record again to retire it.

`memo-cross review` does not check who runs it, so an agent with shell access can run it; the skill tells the agent to leave it to the owner. Rules read from source files need no review.
