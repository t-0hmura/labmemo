# Records

English | [日本語](records.ja.md)

Your Markdown files—in each project and in the store—are the source of truth. research-mem keeps nothing else: it builds its cache and the hooks' SQLite reference index from those files, re-reading any that changed on each request. Parsed text from large files (such as HTML reports) is cached under `~/.local/state/research-mem/` and reused only when the source file's size and modification time are unchanged.

Headings and prose are read as written, while structured entries follow fixed formats: `record` writes entries such as decisions (`D<n>`) and incidents for you, whereas you write constraints (`S<n>`) in the track yourself. `research-mem check --records` reports problems in the records, such as broken log references or incidents missing a review.

<img src="figures/files-index.svg" alt="Project files and index layout. The three project files are AGENTS.md (purpose, state, to-dos, and constraints), DECISIONS.md (one line per decision with ID, date, decision, and the user's words, plus rejections), and LOG.md (dated entries). Below them is the index: tables rec (one row per record), term (words in each record), name (names a text can contain), and src (files read). A session ledger stores the user's prompts and answers." width="830">

## Sources

### `project` sources

research-mem reads the following files under `root` when present. If [`records_dir`](setup.md#configuration) is set, all of them except `AGENTS.md` and dated working directories live under `<records_dir>/<name>/` instead.

| File | Records |
|---|---|
| `DECISIONS.md` | One record per decision line (`D<n> YYYY-MM-DD · text · "words"` or `D<n> YYYY-MM-DD · text · (agent's choice)`) and one per rejection line (`× YYYY-MM-DD · proposal · reason`). The preceding `##` heading sets a decision's topic. |
| `log/decisions_replaced.md` | Superseded or retired decisions. Headings `## YYYY-MM-DD corrected by D<n>`, `## YYYY-MM-DD replaced by D<n>`, and `## YYYY-MM-DD retracted: reason` set the status and link to any successor; other headings mark retired decisions. |
| `AGENTS.md` | The project track. One record per `##` section (such as `Purpose`, `State`, and `To-do`). Under `## Constraints`, each `S<n> text` line (plain or bulleted) becomes a separate constraint. |
| `LOG.md`, `log/YYYY-MM.md` | One record per `## YYYY-MM-DD title` section. Titles starting with `incident` yield incident records; titles matching `attempt (failed\|partial\|worked): FILE: what was tried` yield attempt records for that file. Monthly logs also supply replaced, corrected, or retracted decisions missing from both decision files. |
| `ARCHIVE.md` | One record per `## A<n> YYYY-MM-DD section`, holding the full text of a shortened track item (see [Project file updates](#project-file-updates)). |
| `YYYYMMDD_name/` (dated working directories) | Notes dated from the directory name. Reads `README.md`, `report*.md`, and `report*.html` directly in the directory; `README.md` one level down; and `.md` or `.html` files in `report*` subdirectories. Each file yields one note per `##` section (`<h1>` or `<h2>` in HTML), plus one for any text before the first heading. Set `"dated": false` on the source to skip these directories. |

Decisions, constraints, and archived items take their IDs from their numbers (for example, `petase-path:D12`, `petase-path:S3`, `petase-path:A7`). Rejections and log sections derive theirs from the date and a hash of the text or title. IDs stay stable when surrounding lines are added.

### Other sources

- A `markdown` source yields one record per `##` section in every `.md` file under `root`, excluding hidden directories.
- A `bookshelf` source stores one directory per paper, each containing `ABSTRACT.md`, and creates a `paper` record with ID `shelf:<directory name>`. If `CATALOG.tsv` exists at the root, only listed papers become records: the first column gives the paper's relative directory path, and the row supplies its first author, year, title, DOI, and arXiv ID. Any `INDEX.md` in a parent directory above the papers yields `shelf` records. Full-text search scans, page by page, the PDF text extracted by `research-mem papers --update` into the source's `"pages"` directory (under `~/.local/state/research-mem/` by default).
- A `harness` source reads a fixed directory layout:
  - `desk/projects.tsv`: project map (English columns `project`, `aliases`, `track`, `domain`, and optional `description`).
  - `AGENTS.md` and `ORIGINS.md`: always-on rules and their origins (kind `origin`).
  - `RESEARCH.md` and Markdown files under `skills/`: shared research rules (applied to projects in the `research` domain) and skills. Each bullet under `Required rules` in `RESEARCH.md` or a skill becomes a rule.
  - `knowledge/*/*.md` and `knowledge/*/INDEX.md`: knowledge files and index rows.
  - `bookshelf/`: paper shelf, with extracted page text in `state/bookshelf_text/`.
  - `scenes.tsv`: read by the hooks (English columns `scene`, `source`, `prompt words`, `command`, `path`, and `project`).
  - `state/flagged.tsv` and `hooks/zones.tsv`: hidden files—any file listed in `state/flagged.tsv`, plus files under roots in `hooks/zones.tsv` other than READMEs, task notes, and project records (`AGENTS.md`, `DECISIONS.md`, `LOG.md`, and `log/`).

  In these Markdown files, any `##` section longer than 8,000 characters is split at `###` headings, yielding one record per part.
- Past sessions are read from `~/.claude/projects/*/*.jsonl` and `~/.codex/sessions/`, or from the directories configured in `"sessions": {"claude": [...], "codex": [...]}`.

### Visibility and ranking

Every agent running research-mem has the same access to records. Paths or globs in `exclude_paths` hide matching files from hooks and all commands, including `read` by ID.

Search ranks records by the share of query words they contain rather than by date: a result from months ago can still inform today’s choices, so a record keeps its weight until a newer decision replaces or corrects it.

### Record origins

- User decisions carry the user's quoted words in the third field; older decisions without a third field also count as user decisions. Both use the standard display.
- Agent choices carry `(agent's choice)` in the third field (`（agent が選択）` in Japanese). Either form is recognized under any language setting, and the CLI and hooks label them `[agent's choice]` (`［agent が選択］` in Japanese).
- Reference material covers everything else: knowledge files, papers, notes, and unreviewed shared-rule proposals. Hooks cite matching knowledge files and papers as one-line pointers; a paper name in a prompt triggers a pointer when the prompt contains a literature term, DOI, or arXiv ID. Agents look up everything else on demand.

In JSON output, decision records include a `by` field set to `user` or `agent`.

## Project file updates

By default, `research-mem record decide|premises|keywords|reject|retract|done|log|incident|rule|attempt|index|archive` writes entries in the formats research-mem reads:

- `decide` appends `D<n> YYYY-MM-DD · text · "words"` under `## Decisions` (or the topic's `##` heading) in `DECISIONS.md`, using the next number after the highest `D<n>` across the project's decision and log files.
  - Pass `--by agent` to write `(agent's choice)` instead of quoted words. For a user decision, supply the user's words, with or without `--by user`.
  - Prefix the text with `[Pending]` to omit it from the active decision index. Pass `--title T` to prepend `[T] `, which appears in the hook's one-line references.
  - A decision that changes an earlier one can start with `replaces D3:` or `corrects D3:`; passing `--replaces` or `--corrects` also moves the earlier lines to `log/decisions_replaced.md`. If earlier lines remain because only the text prefix was written, `nightly` reports them and `record index PROJECT --move-replaced` moves them verbatim under the replacing decision's date and number (`--dry-run` previews).
  - Pass `--rests-on "D3, other-project:D5"` to record active decisions whose change would make you reconsider this one; this inserts ` (rests on D3, other-project:D5)` before the user's words. When a premise changes, the decision is marked `[check: premise …]` and stays in force: replace it if it no longer holds, or update its premises with `record premises PROJECT D<n> "D7, other-project:D5"`. Because the new list replaces the old one, include all unchanged premises (`none` removes them all).
  - After `--replaces`, `--corrects`, or `retract`, the command lists up to ten active decisions that rest on or cite the changed decision; `research-mem dependents PROJECT D<n>` lists them all (finding decisions recorded without `--rests-on` by the numbers they cite).
  - With `"record": {"confirm_similar": true}`, `record decide` stops and lists any active decision in the project sharing at least four words that make up half of the new decision's words or more (`record.similar_min`, default 0.5). Re-run with `--replaces`, `--corrects`, or `--beside D<n>` (to keep both active).
- `reject` appends `× YYYY-MM-DD · proposal · reason` under `## Rejected` in `DECISIONS.md`. With `--reopen-when "condition"`, the line ends with ` · reopen when: condition`.
- `log` appends `## YYYY-MM-DD title` to `LOG.md`, ending with a `session:` line naming the client session when known.
- `incident` appends `## YYYY-MM-DD incident: title` to `LOG.md` with `Problem:`, `Impact:`, `Cause:`, and `Fix:` lines, followed by:
  - `Rule:` (from `--rule`): one sentence an agent must follow at the target.
  - `On:` (from `--on`): files or directories where the mistake could recur, or `none`.
  - `Error:` (one per `--error`): an error output excerpt of eight characters or more.
  - `Affects:` (optional, via `--affects "search method: result"` or `--affects none "reason"`).

  For a slip caught and fixed immediately with no effect outside the session, `record incident --minor PROJECT "title"` writes only `## YYYY-MM-DD incident (minor): title`, skipping the `Affects:` check and incident review.
- `rule` sets or replaces the `Rule:`, `On:`, and `Error:` lines on an existing incident in `LOG.md` or `log/YYYY-MM.md`.
- `done` moves a numbered item verbatim from `## To-do` into `## YYYY-MM-DD Done: To-do <n>` at the top of `LOG.md`.
- `archive` shortens multi-sentence items in `## State` and `## To-do` to their first sentence (up to 300 characters, then `…`) plus a marker such as `[A7]`, moving the full text verbatim to the end of `ARCHIVE.md` under `## A7 YYYY-MM-DD State`. Single-sentence items stay as-is, and a note under `## State` explains the markers. Archived text remains searchable via `search` and readable via `research-mem read petase-path:A7`. If a shortened item grows again, it is archived again under the next number. With `"record": {"archive": true}`, every `record` write except `keywords` runs this on the target project.

With `"write_project_files": false`, `record decide` and `record incident` (including `--minor`) write to the store instead and print the record ID and path; use `search` and `read ID` to retrieve them, as the `decisions` list covers only project files. Commands that edit project records—including `decide --topic`, `--replaces`, and `--corrects`—fail before writing, though `--keywords` still updates the config's keyword table. This setting applies only to `record`, so `add`, `rotate`, and `nightly --apply` can still modify project files.

After a `record` write (other than `archive` and `keywords`) and during `research-mem nightly --apply`, research-mem checks whether the track exceeds 8 KB (8,192 bytes). If it does:

1. It moves dated state lines to `LOG.md`, oldest first, until the track fits or no eligible lines remain. It preserves the three newest dated entries and any entry an open to-do refers to by D or S number, path, dated directory name, or backticked name (including references in the archived originals of shortened items).
2. If the track is still too large, it shortens items in Purpose, State, To-do, and References as needed—even when `record.archive` is off—saving full texts in `ARCHIVE.md` while keeping each item's archive number and first sentence (or a shorter opening followed by `…` when the first sentence does not fit). Constraints stay in full.
3. If the track still exceeds 8 KB, it reports the excess and the sizes of the largest sections (up to three).

Run `research-mem nightly` without `--apply` to preview these changes. `research-mem rotate` moves earlier months from `LOG.md` to `log/YYYY-MM.md`.

Multiple agents can write concurrently. Each write holds a POSIX lock on `<project>/.record.lock` (shared with the harness's `record` tool), re-reads each file just before replacing it, writes to a temporary file, and renames that file into place. If a file changed after its initial read, the write retries once; if it changes again, the write is refused. `record` never writes to files hidden by `exclude_paths` or the harness.

## Japanese records

Set `"language": "ja"` to use Japanese syntax and messages:

| Element | Japanese syntax |
|---|---|
| Track headings | `## 目的と結論`, `## 現状`, `## 今後の作業`, `## 本 project 固有の制約` |
| Decisions | `D<n> YYYY-MM-DD · text · 「words」` |
| Text of a replacement or correction | `D<n> を置き換え`, `D<n> を訂正` |
| Pending prefix and title | `〔保留〕`, `【題】` |
| Rejections heading | `## 却下` |
| `log/decisions_replaced.md` headings | `## YYYY-MM-DD D<n> で置き換え`, `## YYYY-MM-DD D<n> で訂正`, `## YYYY-MM-DD 撤回：理由` |
| Incident fields | `問題：`, `影響：`, `原因：`, `対処：`, `指示：`, `対象：`, `エラー文：`, `影響先：` (pass `"検索の方法：結果"` to `--affects`) |
| Minor incident | `## YYYY-MM-DD incident（軽微）：題` |
| Attempt | `試行（失敗\|一部成功\|成功）：FILE：試したこと` |
| `ARCHIVE.md` marker | `〔A7〕` |
| Harness map columns | `別名`, `分野`, `中身` |
| `Required rules` heading in skills and scenes | `必須` |

## Store

Know-how, proposed rules, and notes that do not belong in a project file go into the store. Each record is written to `<store>/<project>/<id>.md` (`<store>/_shared/` for records without a project, with `:` in the ID replaced by `_` in the filename) with front matter:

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

To correct a store record, write a new one with `supersedes`. The store can live in a Git repository or on a shared file system: research-mem writes each file under a temporary name, flushes it to disk, and links it into place so records are never partially written or overwritten, and locks `reviews.md` during appends so concurrent appends cannot mix text within a line.

## Rule approval

An agent can propose a rule with `research-mem note rule "…"`. It remains a `candidate`, hidden from `recall`, until you set its status and scope with `research-mem review`:

```bash
research-mem read shared:r-20261127-1a2b3c
research-mem review shared:r-20261127-1a2b3c trial  --scope project:petase-path --note "try on the current TS search"
research-mem review shared:r-20261127-1a2b3c active --scope global              --note "held on two projects"
research-mem review shared:r-20261127-1a2b3c retired --note "the job script does this now"
```

Each line in `<store>/reviews.md` records a review and the record's revision at that time. If the title or body changes afterward, the record becomes `needs-review` and `research-mem check` flags it. Superseding a reviewed record leaves the older record's status unchanged; review the older record again to retire it.

`research-mem review` does not check who runs it, so an agent with shell access can invoke it; the skill instructs agents to leave reviews to the owner. Rules read from source files require no review.
