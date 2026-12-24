# Records

English | [日本語](records.ja.md)

Your Markdown files—in each project and in shared records—are the source of truth. labmemo keeps nothing else: it builds its cache and the hooks' SQLite reference index from those files, re-reading any that changed on each request. Parsed text from large files (such as HTML reports) is cached under `~/.local/state/labmemo/` and reused only when the source file's size and modification time are unchanged.

Headings and prose are read as written, while structured entries follow fixed formats: `record` writes entries such as decisions (`D<n>`) and incidents for you, whereas you write constraints (`S<n>`) directly in `AGENTS.md`. `labmemo check --records` reports problems in the records, such as broken log references or incidents missing a review.

<img src="figures/files-index.svg" alt="Project files and index layout. The three project files are AGENTS.md (purpose, state, to-dos, and constraints), DECISIONS.md (one line per decision with ID, date, decision, and the user's words, plus rejections), and LOG.md (dated entries). Below them is the index: tables rec (one row per record), term (words in each record), name (names a text can contain), and src (files read). Saved messages include the user's prompts and answers." width="830">

## Sources

### `project` sources

labmemo reads the following files under `root` when present. If [`records_dir`](setup.md#configuration) is set, all of them except `AGENTS.md` and dated working directories live under `<records_dir>/<name>/` instead.

| File | Records |
|---|---|
| `DECISIONS.md` | One record per decision line (`D<n> YYYY-MM-DD · text · "words"` or `D<n> YYYY-MM-DD · text · (agent's choice)`) and one per rejection line (`× YYYY-MM-DD · proposal · reason`). The preceding `##` heading sets a decision's topic. |
| `log/decisions_replaced.md` | Superseded or retired decisions. Headings `## YYYY-MM-DD corrected by D<n>`, `## YYYY-MM-DD replaced by D<n>`, and `## YYYY-MM-DD retracted: reason` set the status and link to any successor; other headings mark retired decisions. |
| `AGENTS.md` | The project status file. One record per `##` section (such as `Purpose`, `State`, and `To-do`). Under `## Constraints`, each `S<n> text` line (plain or bulleted) becomes a separate constraint. |
| `LOG.md`, `log/YYYY-MM.md` | One record per `## YYYY-MM-DD title` section. Titles starting with `incident` yield incident records; titles matching `attempt (failed\|partial\|worked): FILE: what was tried` yield attempt records for that file. Monthly logs also supply replaced, corrected, or retracted decisions missing from both decision files. |
| `ARCHIVE.md` | One record per `## A<n> YYYY-MM-DD section`, from an existing archive. Use `labmemo read solubility-qsar:A7` to open the full text. |
| `YYYYMMDD_name/` (dated working directories) | Notes dated from the directory name. Reads `README.md`, `report*.md`, and `report*.html` directly in the directory; `README.md` one level down; and `.md` or `.html` files in `report*` subdirectories. Each file yields one note per `##` section (`<h1>` or `<h2>` in HTML), plus one for any text before the first heading. Set `"dated": false` on the source to skip these directories. |

Decisions, constraints, and archived items take their IDs from their numbers (for example, `solubility-qsar:D3`, `solubility-qsar:S1`, `solubility-qsar:A7`). Rejections and log sections derive theirs from the date and a hash of the text or title. IDs stay stable when surrounding lines are added.

### Other sources

- A `markdown` source yields one record per `##` section in every `.md` file under `root`, excluding hidden directories.
- A `bookshelf` source holds papers and other documents in individual directories, each containing `ABSTRACT.md`, and creates a `paper` record with ID `shelf:<directory name>`. If `CATALOG.tsv` exists at the root, only listed items become records: the first column gives the item's relative directory path, and the row supplies its first author, year, title, DOI, and arXiv ID. Any `INDEX.md` in a parent directory above the document directories yields `shelf` records. Full-text search scans, page by page, the PDF text extracted by `labmemo papers --update` into the source's `"pages"` directory (under `~/.local/state/labmemo/` by default).
- A source of type `"harness"` reads an existing workspace with a fixed directory layout.
  - `desk/projects.tsv`: project map (English columns `project`, `aliases`, `track`, `domain`, and optional `description`).
  - `AGENTS.md` and `ORIGINS.md`: always-on rules and their origins (kind `origin`).
  - `RESEARCH.md` and Markdown files under `skills/`: shared research rules (applied to projects in the `research` domain) and skills. Each bullet under `Required rules` in `RESEARCH.md` or a skill becomes a rule.
  - `knowledge/*/*.md` and `knowledge/*/INDEX.md`: knowledge files and index rows.
  - `bookshelf/`: bookshelf for papers and other documents, with extracted page text in `state/bookshelf_text/`.
  - `scenes.tsv`: task rules read by the hooks (English columns `scene`, `source`, `prompt words`, `command`, `path`, and `project`).
  - `state/flagged.tsv` and `hooks/zones.tsv`: hidden files—any file listed in `state/flagged.tsv`, plus files under roots in `hooks/zones.tsv` other than READMEs, task notes, and project records (`AGENTS.md`, `DECISIONS.md`, `LOG.md`, and `log/`).

  In these Markdown files, any `##` section longer than 8,000 characters is split at `###` headings, yielding one record per part.
- Past sessions are read from `~/.claude/projects/*/*.jsonl` and `~/.codex/sessions/`, or from the directories configured in `"sessions": {"claude": [...], "codex": [...]}`.

### Visibility and ranking

Every agent running labmemo has the same access to records. Paths or globs in `exclude_paths` hide matching files from hooks and all commands, including `read` by ID.

Search ranks records by the share of query words they contain rather than by date: a result from months ago can still inform today's choices, so a record keeps its weight until a newer decision replaces or corrects it.

### Record origins

- User decisions carry the user's quoted words in the third field; older decisions without a third field also count as user decisions. Both use the standard display.
- Agent choices carry `(agent's choice)` in the third field (`（agent が選択）` in Japanese). Either form is recognized under any language setting, and the CLI and hooks label them `[agent's choice]` (`［agent が選択］` in Japanese).
- Reference material covers everything else: knowledge files, papers, notes, and unreviewed shared-rule proposals. Hooks cite matching knowledge files and papers as one-line pointers; a paper name in a prompt triggers a pointer when the prompt contains a literature term, DOI, or arXiv ID. Agents look up everything else on demand.

In JSON output, decision records include a `by` field set to `user` or `agent`.

## Project file updates

By default, `labmemo record decide|premises|challenge|resolve|keywords|reject|retract|done|log|incident|rule|attempt|index` writes entries in the formats labmemo reads. `record` and `note` write nothing when the text holds a recognized credential (see `ledger.redact_patterns` in [reference.md](reference.md)); the message shows at most its first four characters.

- `decide` appends `D<n> YYYY-MM-DD · text · "words"` under `## Decisions` (or the topic's `##` heading) in `DECISIONS.md`, using the next number after the highest `D<n>` across the project's decision and log files, and lists active decisions under that heading together with matching active decisions in other sections of the project and in other projects.
  - Pass `--by agent` to write `(agent's choice)` instead of quoted words. For a user decision, supply the user's words, with or without `--by user`.
  - Prefix the text with `[Pending]` to omit it from the active decision index. Pass `--title T` to prepend `[T] `, which appears in the hook's one-line references.
  - A decision that changes an earlier one can start with `replaces D2:` or `corrects D2:`; passing `--replaces` or `--corrects` also moves the earlier lines to `log/decisions_replaced.md`. If earlier lines remain because only the text prefix was written, `nightly` reports them and `record index PROJECT --move-replaced` moves them verbatim under the replacing decision's date and number (`--dry-run` previews).
  - Pass `--rests-on "D2, mol-prep:D3"` to record active decisions whose change would make you reconsider this one; this inserts ` (rests on D2, mol-prep:D3)` before the user's words. When a premise changes, the decision is marked `[check: premise …]` and stays in force: replace it if it no longer holds, or update its premises with `record premises PROJECT D<n> "D2, mol-prep:D3"`. Because the new list replaces the old one, include all unchanged premises (`none` removes them all).
  - After `--replaces`, `--corrects`, or `retract`, the command lists up to ten active decisions that rest on or cite the changed decision; `labmemo dependents PROJECT D<n>` lists them all (finding decisions recorded without `--rests-on` by the numbers they cite).
  - Pass `--if-revision "D3=<revision>, mol-prep:D3=<revision>"` to `decide`, `premises`, `challenge`, `resolve` or `retract` to write only if those decisions are still active and unchanged since you read them; `labmemo read` prints each revision. If one was edited, replaced or retracted, nothing is written and the command shows its current text and revision.
  - Use `--evidence PATH` to cite the evidence and `--reopen-when "condition"` to record when to reconsider.
- `record challenge PROJECT D<n> "reason" [--evidence PATH]` marks a decision as challenged. It stays listed as active with a warning to wait for the user's decision, and cannot be used as a new premise. Use `record resolve PROJECT D<n> "user's words"` if the user decides to keep it, or `record decide … --replaces D<n>` if the user chooses a replacement.
- `reject` appends `× YYYY-MM-DD · proposal · reason` under `## Rejected` in `DECISIONS.md`. With `--reopen-when "condition"`, the line ends with ` · reopen when: condition`.
- `log` appends `## YYYY-MM-DD title` to `LOG.md`, ending with a `session:` line naming the client session when known.
- `incident` appends `## YYYY-MM-DD incident: title` to `LOG.md` with `Problem:`, `Impact:`, `Cause:`, and `Fix:` lines, followed by:
  - `Rule:` (from `--rule`): one sentence an agent must follow at the target.
  - `On:` (from `--on`): files or directories where the mistake could recur, or `none`.
  - `Error:` (one per `--error`): an error output excerpt of eight characters or more.
  - `Affects:` (optional, via `--affects "search method: result"` or `--affects none "reason"`).

  For a slip caught and fixed immediately with no effect outside the session, `record incident --minor PROJECT "title"` writes only `## YYYY-MM-DD incident (minor): title`, skipping the `Affects:` check and incident review.
- `attempt` appends `## YYYY-MM-DD attempt (outcome): FILE: what was tried` to `LOG.md`. Add `--check "command"` to a `worked` attempt to record it only if that command succeeded in this session after the file last changed; the entry then ends with `(checked: command)`. labmemo reads the exit status from the session log of Claude Code, Codex, or agy and does not run the command. Run it in a call of its own, without a pipe, `;`, `||` or `&`, which can hide a failure. `labmemo precheck` marks a success without a check as `(reported, no check)`.
- `rule` sets or replaces the `Rule:`, `On:`, and `Error:` lines on an existing incident in `LOG.md` or `log/YYYY-MM.md`.
- `done` moves a numbered item verbatim from `## To-do` into `## YYYY-MM-DD Done: To-do <n>` at the top of `LOG.md`.

With `"write_project_files": false`, `record decide` and `record incident` (including `--minor`) write to shared records and print the record ID and path; use `search` and `read ID` to retrieve them, as the `decisions` list covers only project files. Commands that edit project records—including `decide --topic`, `--replaces`, `--corrects`, and adding decision details with `--evidence` or `--reopen-when`—fail before writing, though `--keywords` still updates the config's keyword table. This setting applies only to `record`, so `add`, `rotate`, and `nightly --apply` can still modify project files.

After writing project records and during `labmemo nightly --apply`, labmemo checks whether the project status exceeds 8 KB (8,192 bytes).

1. It moves whole dated status lines to `LOG.md`, oldest first, until the file fits or no eligible lines remain. It preserves the three newest dated entries and any entry an open to-do refers to by D or S number, path, dated directory name, or backticked name (including references in existing archived text).
2. If the project status still exceeds 8 KB, it reports the excess and the sizes of the largest sections (up to three).

Run `labmemo nightly` without `--apply` to preview these changes. `labmemo rotate` moves earlier months from `LOG.md` to `log/YYYY-MM.md`.

Multiple agents can write concurrently. Each write holds a POSIX lock on `<project>/.record.lock` (shared with the existing workspace's `record` tool), re-reads each file just before replacing it, writes to a temporary file, and renames that file into place. If a file changed after its initial read, the write retries once; if it changes again, the write is refused. `record` respects `exclude_paths` and the existing workspace's visibility rules.

## Several people

Each person sets a short name with `"user": "sato"` in their own configuration, or with the `LABMEMO_USER` environment variable. Everything labmemo then writes names its recorder: decisions as ` (recorded by: sato)`, `LOG.md` entries as a `recorded by:` line, and objections next to their date. Without a name, records look as they do for one person.

To settle whose decision stands, put `USERS.md` beside `DECISIONS.md` and share it with the records:

```markdown
# Users
1. mori
2. sato, ito
3. kato

## Topics
- Evaluation: kato

Unrecorded: sato
```

- A smaller number stands above a larger one, and people on one line are equal. The owner of a topic, a `##` heading of `DECISIONS.md`, stands above everyone else on that topic.
- `--replaces`, `--corrects` and `retract` on a decision of someone who stands above you change nothing: labmemo records your proposal as an objection and exits with code 3. Only its recorder, or someone of the same or a higher rank, can `resolve` it or change its premises.
- `Unrecorded` names the person that decisions without a recorder belong to. Without that line they belong to the first rank.
- Once `USERS.md` exists, labmemo refuses writes from a name it does not list.

`labmemo conflicts PROJECT` lists the objections waiting for you and for others, decisions that rest on another person's changed decision, and pairs of decisions by two people on one subject. The pairs are found by shared words, so read both before calling them a conflict. Hooks tell you about objections waiting for you when you enter a project.

Names are what each person set, not proof of identity, and `USERS.md` does not stop someone from editing the files directly. Protect the branch that holds the records if you need that.

## Japanese records

Set `"language": "ja"` to use Japanese syntax and messages:

| Element | Japanese syntax |
|---|---|
| Project status headings | `## 目的と結論`, `## 現状`, `## 今後の作業`, `## 本 project 固有の制約` |
| Decisions | `D<n> YYYY-MM-DD · text · 「words」` |
| Text of a replacement or correction | `D<n> を置き換え`, `D<n> を訂正` |
| Pending prefix and title | `〔保留〕`, `【題】` |
| Rejections heading | `## 却下` |
| `log/decisions_replaced.md` headings | `## YYYY-MM-DD D<n> で置き換え`, `## YYYY-MM-DD D<n> で訂正`, `## YYYY-MM-DD 撤回：理由` |
| Incident fields | `問題：`, `影響：`, `原因：`, `対処：`, `指示：`, `対象：`, `エラー文：`, `影響先：` (pass `"検索の方法：結果"` to `--affects`) |
| Minor incident | `## YYYY-MM-DD incident（軽微）：題` |
| Attempt | `試行（失敗\|一部成功\|成功）：FILE：試したこと` |
| `ARCHIVE.md` marker | `〔A7〕` |
| Existing workspace map columns | `別名`, `分野`, `中身` |
| `Required rules` heading in skills and task rule files | `必須` |

## Shared records

Know-how, proposed rules, and notes that do not belong in a project file go into shared records. Each record is written to `<store>/<project>/<id>.md` (`<store>/_shared/` for records without a project, with `:` in the ID replaced by `_` in the filename) with front matter:

```markdown
---
id: solubility-qsar:k-20261224-1a2b3c
project: solubility-qsar
scope: project
kind: knowhow
title: Fit feature scalers on the training fold only
date: 2026-12-24
conditions: continuous 2D molecular descriptors
sources: ["solubility-qsar:D3"]
---
Fitting standardization parameters before scaffold splitting leaks test-fold statistics into feature scaling.
```

To correct a record there, write a new one with `supersedes`. Shared records can live in a Git repository or on a shared filesystem: labmemo writes each file under a temporary name, flushes it to disk, and links it into place so records are never partially written or overwritten, and locks `reviews.md` during appends so concurrent appends cannot mix text within a line.

## Rule approval

An agent can propose a rule with `labmemo note rule "…"`. It remains a `candidate`, hidden from `recall`, until you set its status and scope with `labmemo review`:

```bash
labmemo read shared:r-20261224-9c5d8b
labmemo review shared:r-20261224-9c5d8b trial  --scope project:solubility-qsar --note "try on the D-MPNN comparison"
labmemo review shared:r-20261224-9c5d8b active --scope global                  --note "held on two projects"
labmemo review shared:r-20261224-9c5d8b retired --note "enforced by the evaluation script"
```

Each line in `<store>/reviews.md` records a review and the record's revision at that time. If the title or body changes afterward, the record becomes `needs-review` and `labmemo check` flags it. Superseding a reviewed record leaves the older record's status unchanged; review the older record again to retire it.

`labmemo review` does not check who runs it, so an agent with shell access can invoke it; the skill instructs agents to leave reviews to the owner. Rules read from source files require no review.
