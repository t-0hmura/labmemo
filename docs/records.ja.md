# 記録

[English](records.md) | 日本語

記録の正本は手元の Markdown ファイル（プロジェクトの 3 つのファイルと、後述する store のファイル）のままです。research-mem 自身は正本を持たず、cache や、hook の参照に使う索引（SQLite ファイル）はファイルから作り直せます。変更されたファイルは要求のたびに読み直します。大きなファイル（HTML の報告など）は読み取った本文を `~/.local/state/research-mem/` に cache として保存し、使用前に元のファイルの大きさと更新時刻を確認します。

通常の見出しとその下の文章はそのまま読み込みますが、以下に挙げる構造化された行には決まった書式があります。決定の `D<n>` と incident の項目は `record` で書き込み、制約の `S<n>` は track に直接書きます。`research-mem check --records` は、参照先のない LOG への参照や、見直しが済んでいない incident などを報告します。

<img src="figures/files-index.ja.svg" alt="1 つのプロジェクトにある 3 つのファイル。AGENTS.md には目的、現状、今後の作業、制約がある。DECISIONS.md には決定が 1 件 1 行（ID、日付、決定、ユーザーの言葉）で並び、却下もある。LOG.md には日付付きの項目が並ぶ。その下に索引がある。表 rec は記録 1 件につき 1 行、term は各記録の語、name は文中に現れうる名前、src は読み込んだファイル。session の控えには、ユーザーの prompt と回答が残る。" width="830">

## source

### `project` source

`root` 配下の次のファイルを読み込みます（[`records_dir`](setup.ja.md#設定) を設定した場合は、`AGENTS.md` と日付付きの作業ディレクトリ以外は `<records_dir>/<name>/` 配下から読み込みます）。

| ファイル | 記録 |
|---|---|
| `DECISIONS.md` | `D<n> YYYY-MM-DD · text · "words"` または `D<n> YYYY-MM-DD · text · (agent's choice)` の決定行と、`× YYYY-MM-DD · proposal · reason` の却下行を、それぞれ 1 行につき 1 件とする。直前の `##` 見出しが決定の話題になる。 |
| `log/decisions_replaced.md` | 古い決定。見出し `## YYYY-MM-DD corrected by D<n>`・`## YYYY-MM-DD replaced by D<n>`・`## YYYY-MM-DD retracted: reason` が状態を決め、後継の決定があればそれに関連付ける。ほかの見出しの下にある決定は保管扱いとする。 |
| `AGENTS.md` | プロジェクトの track。`##` 節ごとに 1 件（`Purpose`・`State`・`To-do` など）。`## Constraints` の下にある `S<n> text` の行（箇条書きも可）は、1 行につき 1 件の制約とする。 |
| `LOG.md`、`log/YYYY-MM.md` | 日付の節 `## YYYY-MM-DD title` ごとに 1 件。題が `incident` で始まる節は incident の記録、`attempt (failed\|partial\|worked): FILE: what was tried` の節はそのファイルに対する試行の記録になる。置き換え・訂正・撤回された決定がどちらの決定ファイルにもない場合は、月別ログからも読み取る。 |
| `ARCHIVE.md` | 節 `## A<n> YYYY-MM-DD section` ごとに 1 件。track で短縮された項目の原文（[プロジェクトのファイルへの書き込み](#プロジェクトのファイルへの書き込み)を参照）。 |
| `YYYYMMDD_name/`（日付付きの作業ディレクトリ） | メモ。対象ファイルの `##` 節ごと（HTML では `<h1>` または `<h2>` ごと）に 1 件とし、最初の見出しより前に本文があればその部分も 1 件とする。対象は、直下の `README.md`・`report*.md`・`report*.html`、1 階層下の `README.md`、および `report*` ディレクトリ内の `.md` と `.html`。日付はディレクトリ名から取得する。source に `"dated": false` を指定すると読み込まない。 |

決定、制約、アーカイブされた項目の ID は番号から決まります（`petase-path:D12`、`petase-path:S3`、`petase-path:A7` など）。却下と LOG の節の ID は、日付と本文（または題）の hash から生成されるため、前後に行を追加しても変わりません。

### ほかの source

- `markdown` source は、root 配下（隠しディレクトリを除く）のすべての `.md` ファイルから、`##` 節ごとに 1 件の記録を作成します。
- `bookshelf` source は、論文ごとに 1 つのディレクトリを設け、それぞれに `ABSTRACT.md` を置いた本棚です。各論文は種類 `paper`、ID `shelf:<directory name>` の記録になります。root に `CATALOG.tsv` がある場合は、そこに記載された論文のみが対象になります。1 列目は root から論文ディレクトリへの相対パスで、同じ行の筆頭著者・年・題・DOI・arXiv ID が各論文の記録に入ります。論文ディレクトリより上位にある各 `INDEX.md` は、種類 `shelf` の記録になります。論文の全文検索では、`research-mem papers --update` によって source の `"pages"` ディレクトリ（既定は `~/.local/state/research-mem/` 配下）に抽出された PDF 本文を、ページごとに検索します。
- `harness` source は、所定の配置にある次のファイルを読み込みます。
  - `desk/projects.tsv`：プロジェクトの地図（英語列名は `project`・`aliases`・`track`・`domain` と、省略可能な `description`）。
  - `AGENTS.md` と `ORIGINS.md`：常時適用される規則とその由来（種類 `origin`）。
  - `RESEARCH.md` と `skills/` 以下の Markdown：研究分野の共通規則（分野が `research` のプロジェクトに適用）と skill。`RESEARCH.md` と各 skill の `Required rules` 節にある箇条書きは、項目ごとに 1 件の規則になる。
  - `knowledge/*/*.md` と `knowledge/*/INDEX.md`：知識ファイルと、一覧（`INDEX.md`）の各行。
  - `bookshelf/`：本棚（抽出したページの本文は `state/bookshelf_text/`）。
  - `scenes.tsv`：hook が読み込む場面のファイル（英語列名は `scene`・`source`・`prompt words`・`command`・`path`・`project`）。

  これらの Markdown では、8,000 字を超える `##` 節を、`###` 見出しで区切った部分ごとに 1 件の記録にします。

  - 隠すファイル：`state/flagged.tsv` に記載されたファイル、および `hooks/zones.tsv` に記載された root 配下のファイルのうち README・依頼のメモ・プロジェクトの記録（`AGENTS.md`・`DECISIONS.md`・`LOG.md`・`log/`）以外のもの。
- 過去の session は、`~/.claude/projects/*/*.jsonl` と `~/.codex/sessions/`（または `"sessions": {"claude": [...], "codex": [...]}` で指定したディレクトリ）から読み込みます。

### 読み取り範囲と検索順位

research-mem を実行するエージェントは、どれも同じ記録を読めます。`exclude_paths`（パスまたは glob）に一致するファイルは、ID を指定した `read` も含め、hook およびすべてのコマンドから隠されます。

検索順位は、記録が検索語の何割を含むかで決まり、日付には依存しません。研究では数か月前の結果も現在の判断を左右するため、記録は新しい決定で置き換え・訂正されるまで同じ重みで検索結果に出ます。

### 記録の出所

- ユーザーの決定には、第 3 欄にユーザーの言葉を引用します。第 3 欄のない以前の決定もユーザーの決定として扱い、どちらも従来どおり表示します。
- エージェントが選んだ記録には、第 3 欄に `（agent が選択）`（英語では `(agent's choice)`）が入ります。どちらの言語設定でも英語と日本語の両方の印を読み取れます。CLI と hook では `［agent が選択］`（英語では `[agent's choice]`）と表示します。
- それ以外（知識ファイル、論文、メモ、持ち主がまだ承認していない共有規則の案）は参照資料です。hook は該当する知識ファイルと論文を、1 件 1 行の参照として示します。論文名から参照を出すには、prompt に文献に関する語、DOI、arXiv ID のいずれかが必要です。ほかの資料は、エージェントが必要に応じて引きます。

JSON では、決定の `by` 欄に `user` または `agent` が入ります。

## プロジェクトのファイルへの書き込み

`"write_project_files": false` の場合、`record decide` と `record incident`（`--minor` を含む）は記録を store に保存し、その ID とパスを表示します。保存した記録は `search` と `read ID` で参照できます。一方、`decisions` の一覧はプロジェクトのファイルにある決定だけを対象とします。`decide --topic`、`--replaces`、`--corrects` など、プロジェクトの記録を編集する操作は書き込み前に停止します。`--keywords` で指定したキーワードは、引き続き設定のキーワード表に保存します。この設定は `record` にのみ適用され、`add`、`rotate`、`nightly --apply` はプロジェクトのファイルを変更できます。

既定では、`research-mem record decide|premises|keywords|reject|retract|done|log|incident|rule|attempt|index|archive` は、research-mem が読み込む書式で行を書き込みます。

- `decide` は、`DECISIONS.md` の `## Decisions` または話題別の `##` 見出しの下に、`D<n> YYYY-MM-DD · text · "words"` の形式で決定を追加します。番号には、プロジェクトの決定ファイルとログファイルにある最大の `D<n>` の次の番号を使います。
  - `--by agent` を指定すると、引用の位置に `(agent's choice)`（日本語では `（agent が選択）`）が入ります。ユーザーの決定にはユーザーの言葉を指定します。`--by user` は省略できます。
  - 決定本文の先頭に `[Pending]` を付けると、有効な決定の索引から除外されます。`--title T` を指定すると、本文の前に短い題が `[T] ` の形式で入り、hook の 1 行参照にはこの題が表示されます。
  - 前の決定を変更するときは、本文を `replaces D3:` または `corrects D3:` で始められます。`--replaces` または `--corrects` を指定すると、変更前の行を `log/decisions_replaced.md` へ移します。本文に `replaces D3:` や `corrects D3:` と書いただけで残っている変更前の行は、`nightly` が一覧表示します。`record index PROJECT --move-replaced` を実行すると、後継の決定の日付と番号を含む見出しの下へ、それらの行を原文のまま移します（`--dry-run` は一覧表示のみ）。
  - `--rests-on "D3, other-project:D5"` を指定すると、この決定の前提となる有効な決定が記録され、ユーザーの言葉の前に ` (rests on D3, other-project:D5)`（日本語では `（前提：D3、other-project:D5）`）が入ります。前提には、変更されたときにこの決定の見直しが必要になる決定だけを挙げます。前提が変わると、この決定は有効なまま `[check: premise …]`（日本語では `［要確認：前提 …］`）の印が付きます。成り立たなくなった場合は決定を置き換え、引き続き成り立つ場合は `record premises PROJECT D<n> "D7, other-project:D5"` で前提を更新します。前提の一覧全体を置き換えるため、変わっていない前提も指定します（`none` ですべて削除）。
  - `--replaces`・`--corrects`・`retract` の実行後には、変更した決定を前提とするか引用している有効な決定を 10 件まで一覧表示します。全件は `research-mem dependents PROJECT D<n>` で出力します。`--rests-on` を付けずに記録された決定も、本文で引用している番号から検出します。
  - `"record": {"confirm_similar": true}` の設定では、新しい決定の語の半分以上（`record.similar_min`、既定 0.5）、かつ 4 語以上を含む有効な決定がプロジェクト内にある場合、`record decide` はその決定を表示して停止します。`--replaces`・`--corrects`・`--beside D<n>`（並べて残す）のいずれかを指定して記録し直します。
- `reject` は、`DECISIONS.md` の `## Rejected` の下に、`× YYYY-MM-DD · proposal · reason` の形式で却下を追加します。`--reopen-when "条件"` を指定すると、行末に ` · reopen when: 条件`（日本語では ` · 再検討の条件：条件`）が付きます。
- `log` は、`LOG.md` に `## YYYY-MM-DD title` の項目を追加します。client の session が分かる場合は、末尾にその session を示す `session:` 行が付きます。
- `incident` は、`LOG.md` の `## YYYY-MM-DD incident: title` の下に、`Problem:`・`Impact:`・`Cause:`・`Fix:` の各行を書きます。続けて `Rule:`（`--rule` の文。対象に対してエージェントが必ず守る 1 文）、`On:`（`--on` のパス。同じ失敗が起こりうるファイル・ディレクトリ、なければ `none`）、および `--error` ごとに `Error:`（エラー出力の一部。8 字以上）を書きます。`--affects "search method: result"`（または `--affects none "reason"`）を指定すると `Affects:` 行も書き込みます。その場で気づいて修正し、session の外に影響がない誤りは見出し 1 行のみで記録できます。`record incident --minor PROJECT "title"` は `## YYYY-MM-DD incident (minor): title` を書き込み、この項目は `Affects:` の検査と incident の総点検の対象外になります。
- `rule` は、`LOG.md` または `log/YYYY-MM.md` にある記録済みの incident に `Rule:`・`On:`・`Error:` の行を追加します（既存の行は置き換えます）。
- `done` は、`## To-do` の番号付き項目を原文のまま `LOG.md` 先頭の `## YYYY-MM-DD Done: To-do <n>` へ移します。
- `archive` は、原文を失わずに track を短く保ちます。`## State` と `## To-do` の項目のうち 1 文より長いものを、先頭の 1 文（300 字を超える場合は先頭 300 字に `…`）と `[A7]` のような印に短縮し、元の行をそのまま `ARCHIVE.md` 末尾の `## A7 YYYY-MM-DD State` へ移します。原文は `research-mem read petase-path:A7` で読めるほか、`search` でも見つかります。1 文の項目はそのまま残り、`## State` の下には印の読み方を示す 1 行が置かれます。短縮された項目に文を追加すると、次の番号で再度移されます。設定で `"record": {"archive": true}` を指定すると、`keywords` 以外の `record` で書き込むたびに、対象プロジェクトでこの処理が実行されます。

`record` による書き込み後（`archive` と `keywords` を除く）と `research-mem nightly --apply` の実行時に track が 8 KB（8,192 バイト）を超えている場合、まず日付付きの現状行を、上限内に収まるか移せる行がなくなるまで古い順に `LOG.md` へ移します。ただし、最新の 3 件と「今後の作業」から参照されている項目は残します。参照とみなすのは、D・S の番号、パス、日付付きディレクトリ名、バッククォートで囲まれた名前の一致です。短縮された項目については、保管先の原文に書かれた参照も含めます。

移動後も上限を超える場合は、`record.archive` が無効であっても、「目的と結論」「現状」「今後の作業」「参照先」の項目を必要な分だけ短縮します。track には先頭の 1 文と原文の番号を残し、収まらなければ冒頭をさらに短くして `…` を付けます。原文は `ARCHIVE.md` に保管し、制約は全文を track に残します。それでも収まらない場合、どちらのコマンドも超過分と、大きい順に最大 3 節のバイト数を表示します。`research-mem nightly` を `--apply` なしで実行すると、変更内容を事前に確認できます。

`research-mem rotate` は、`LOG.md` から前月以前の項目を `log/YYYY-MM.md` へ移します。

複数のエージェントが同時に書き込めます。書き込みのたびに `<project>/.record.lock`（harness 自身の `record` ツールが使う lock）で POSIX lock を取得し、更新の直前に各ファイルを読み直したうえで一時ファイルに書き込み、元のファイル名に付け替えます。読み取り後にファイルが変更されていた場合は書き込みを 1 回やり直し、再度変更されていれば書き込みを拒否します。`record` は、`exclude_paths` や harness によって隠されたファイルには書き込みません。

## 日本語の記録

`"language": "ja"` を設定すると、日本語の書式とメッセージを使用します。

| 要素 | 日本語の書式 |
|---|---|
| track の見出し | `## 目的と結論`・`## 現状`・`## 今後の作業`・`## 本 project 固有の制約` |
| 決定 | `D<n> YYYY-MM-DD · text · 「words」` |
| 前の決定を変更する決定の本文 | `D<n> を置き換え`・`D<n> を訂正` |
| 保留項目の印、題 | `〔保留〕`・`【題】` |
| 却下の見出し | `## 却下` |
| `log/decisions_replaced.md` の見出し | `## YYYY-MM-DD D<n> で置き換え`・`## YYYY-MM-DD D<n> で訂正`・`## YYYY-MM-DD 撤回：理由` |
| incident の欄 | `問題：`・`影響：`・`原因：`・`対処：`・`指示：`・`対象：`・`エラー文：`・`影響先：`（`--affects` には `"検索の方法：結果"` を指定） |
| 軽微な incident | `## YYYY-MM-DD incident（軽微）：題` |
| 試行 | `試行（失敗\|一部成功\|成功）：FILE：試したこと` |
| `ARCHIVE.md` の原文を指す印 | `〔A7〕` |
| harness の地図の列 | `別名`・`分野`・`中身` |
| skill と場面の `Required rules` の見出し | `必須` |

## store

プロジェクトのファイルに置かないノウハウ、提案された規則、メモは store に格納します。store の記録は短い front matter を付けて `<store>/<project>/<id>.md` に保存し、プロジェクトに属さない記録は `<store>/_shared/` に置きます（ファイル名では ID 中の `:` が `_` になります）。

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

store の記録を修正するときは、`supersedes` を付けて新しい記録を作成します。store は Git リポジトリに置いても、共有ファイルシステムに置いてもかまいません。research-mem は各ファイルを一時ファイルへ書き込み、disk に反映してから hard link で所定の名前に配置するため、記録が書きかけになったり上書きされたりすることはありません。`reviews.md` への追記時は lock を取得するため、同時に追記しても 1 行の中で内容が混ざることはありません。

## 規則の承認

エージェントは `research-mem note rule "…"` で規則を提案できます。提案された規則は `candidate` のままで、`recall` には出ません。状態と範囲は `research-mem review` で設定します。

```bash
research-mem read shared:r-20261127-1a2b3c
research-mem review shared:r-20261127-1a2b3c trial  --scope project:petase-path --note "try on the current TS search"
research-mem review shared:r-20261127-1a2b3c active --scope global              --note "held on two projects"
research-mem review shared:r-20261127-1a2b3c retired --note "the job script does this now"
```

`<store>/reviews.md` の各行には、1 回の review とその時点での記録の revision が残ります。review 後に記録の題または本文が変更されると `needs-review` になり、`research-mem check` が一覧に表示します。review 済みの記録を新しい記録で置き換えても、古い記録の状態は変わりません。古い記録を保管扱いにするには、その記録自体を再度 review してください。

`research-mem review` は実行者を確認しないため、shell を使えるエージェントも実行できますが、skill ではエージェントに実行させず持ち主に任せるよう指示しています。元のファイルから読み込んだ規則に review は不要です。
