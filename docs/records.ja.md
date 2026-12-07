# 記録

[English](records.md) | 日本語

記録の正本は手元の Markdown のファイルのままです。memo-cross は、ファイルに無い情報を持ちません。要求のたびに変わったファイルを読み直し、cache と hook の参照の索引（SQLite のファイル）は、ファイルから作り直せます。大きなファイル（HTML の報告など）は読み取った本文を `~/.local/state/memo-cross/` に cache し、使う前に元のファイルの大きさと更新時刻を確認します。

<img src="figures/files-index.ja.svg" alt="1つのプロジェクトの3つのファイル。AGENTS.md には目的、現状、今後の作業、制約がある。DECISIONS.md には決定が1件1行（ID、日付、決定、ユーザーの言葉）で並び、却下もある。LOG.md には日付つきの項目が並ぶ。その下に索引がある。表recは記録1件に1行、termは各記録の語、nameは文中に現れうる名前、srcは読み込んだファイル。sessionの控えには、ユーザーのpromptと答えが残る。" width="830">

## 読むファイル

`project` source では、`root` の下にある次のファイルを読みます（[`records_dir`](setup.ja.md#設定) を設定すると、`AGENTS.md` と日付のディレクトリ以外は `<records_dir>/<name>/` の下で読みます）。

| ファイル | 記録 |
|---|---|
| `DECISIONS.md` | `D<n> YYYY-MM-DD · text · "words"` または `D<n> YYYY-MM-DD · text · (agent's choice)` の決定の行と、`× YYYY-MM-DD · proposal · reason` の却下の行を、それぞれ 1 行で 1 件と数える。直前の `##` の見出しが決定の話題。 |
| `log/decisions_replaced.md` | 古い決定。見出し `## YYYY-MM-DD corrected by D<n>`・`## YYYY-MM-DD replaced by D<n>`・`## YYYY-MM-DD retracted: reason` が状態を決め、後継の決定があればその決定につなぐ。ほかの見出しの下の決定は保管扱い。 |
| `AGENTS.md` | `##` の節ごとに 1 件（`Purpose`・`State`・`To-do` など）。`## Constraints` の下の `S<n> text` の行（箇条書きでもよい）は 1 行ずつ別の制約。 |
| `LOG.md`、`log/YYYY-MM.md` | 日付の節 `## YYYY-MM-DD title` ごとに 1 件。題が `incident` で始まる節は incident の記録、`attempt (failed\|partial\|worked): FILE: what was tried` の節はそのファイルの試行の記録。 |
| `ARCHIVE.md` | 節 `## A<n> YYYY-MM-DD section` ごとに 1 件。track が先頭の 1 文で持つ現状・今後の作業の項目の原文（[プロジェクトのファイルへの書き込み](#プロジェクトのファイルへの書き込み)を参照）。ID は `petase-path:A7` の形。 |
| `YYYYMMDD_name/`（日付のついた作業ディレクトリ） | メモ。当てはまるファイルの `##` の節ごと（HTML では `<h1>` か `<h2>` ごと）に 1 件と、最初の見出しより前に本文があればその部分に 1 件。当てはまるのは、直下の `README.md`・`report*.md`・`report*.html`、1 段下の `README.md`、`report*` という名前のディレクトリの `.md` と `.html`。日付はディレクトリの名前から取る。source に `"dated": false` を書くと読まない。 |

決定と制約の ID は番号から決まります（`petase-path:D12`、`petase-path:S3` など）。却下と LOG の節の ID は、日付と本文または題の hash から作ります。前後に行を足しても ID は変わりません。

`markdown` source では、root の下の、隠しディレクトリ以外のすべての `.md` ファイルの `##` の節ごとに 1 件の記録を作ります。

`bookshelf` source は、論文ごとに 1 つのディレクトリを持ち、それぞれに `ABSTRACT.md` を置いた文献の棚です。論文はそれぞれ種類 `paper`、ID `shelf:<directory name>` の記録になります。root に `CATALOG.tsv` があれば、そこに挙げた論文だけが記録になります。その 1 列目は論文のディレクトリを root からの相対パスで挙げ、各論文の記録にはその行の筆頭著者・年・題・DOI・arXiv ID が入ります。論文のディレクトリより上にある各 `INDEX.md` は、種類 `shelf` の記録になります。論文の全文検索では、`memo-cross papers --update` が source の `"pages"` のディレクトリ（既定は `~/.local/state/memo-cross/` の下）に取り出した PDF の本文を頁ごとに検索します。

`harness` source は決まった配置のファイルを読みます。プロジェクトの地図 `desk/projects.tsv`（英語の列 `project`・`aliases`・`track`・`domain` と、省略できる `description`）、常時の規則 `AGENTS.md` とその由来 `ORIGINS.md`（種類 `origin`）、研究分野の共通の規則 `RESEARCH.md`、`skills/` の下の Markdown、知識のファイル `knowledge/*/*.md`、各 `knowledge/*/INDEX.md` の行、文献の棚 `bookshelf/`（頁の本文は `state/bookshelf_text/`）です。`RESEARCH.md` と各 skill の `Required rules` の節の箇条書きは、1 つずつ規則になります。研究分野の規則は、分野が `research` のプロジェクトに効きます。`state/flagged.tsv` に挙げたファイルは隠し、`hooks/zones.tsv` に挙げた root の下のファイルも、README、依頼のメモ、プロジェクトの記録（`AGENTS.md`・`DECISIONS.md`・`LOG.md`・`log/`）を除いて隠します。hook は `scenes.tsv`（英語の列 `scene`・`source`・`prompt words`・`command`・`path`・`project`）も読みます。

過去の session は `~/.claude/projects/*/*.jsonl` と `~/.codex/sessions/`（または `"sessions": {"claude": [...], "codex": [...]}` のディレクトリ）から読みます。

memo-cross を実行するエージェントは、どれも同じ記録を読めます。`exclude_paths`（パスか glob）に当たるファイルは、ID を指定した `read` も含め、hook とすべてのコマンドから隠します。

検索の順位は、問いの語を記録が何割含むかで決まり、日付には依りません。研究では数か月前の結果も今の判断を左右するので、記録は新しい決定で置き換え・訂正されるまで同じ重みで検索に出ます。

### 記録の出所

- ユーザーの決定には、第 3 欄にユーザーの言葉を引用します。第 3 欄のない従来の決定も、ユーザーの決定として扱います。どちらも従来どおり表示し、質問前の照合に使います。
- エージェントが選んだ記録には、第 3 欄に `（agent が選択）`（英語では `(agent's choice)`）が入ります。CLI と hook には `［agent が選択］`（英語では `[agent's choice]`）と表示します。質問前の照合からは外します。
- それ以外は参照資料です。知識ファイル、論文、ノート、持ち主がまだ承認していない共有規則の案が当たります。hook は、該当する知識ファイルと論文を 1 件 1 行の参照で示します。論文の名前から参照を出すには、prompt に文献に関する語、DOI、arXiv ID のいずれかが必要です。ほかの資料はエージェントが必要なときに引きます。参照資料は質問前の照合から外します。

どちらの言語設定でも、英語と日本語の両方の印を読み取れます。JSON では決定の `by` 欄に `user` または `agent` が入ります。

## プロジェクトのファイルへの書き込み

`record decide` に `--by agent` を付けると、引用の位置に `(agent's choice)`（日本語では `（agent が選択）`）が入ります。ユーザーの決定にはユーザーの言葉を指定します。`--by user` は省略できます。

`memo-cross record decide|reject|retract|done|log|incident|index|archive` は、memo-cross が読む書式で行を足します。

- 決定は `DECISIONS.md` の `## Decisions` か話題の `##` の見出しの下に、`D<n> YYYY-MM-DD · text · "words"` の形で入ります。番号は、プロジェクトの決定と log のファイルにある最大の `D<n>` の次です。前の決定を変える決定は、本文を `replaces D3:` か `corrects D3:` で始められます。`--replaces` か `--corrects` を付けると、前の行を `log/decisions_replaced.md` へ移します。本文に `replaces D3:` か `corrects D3:` と書いただけで残った前の行は `nightly` が一覧にし、`record index PROJECT --move-replaced` が、置き換えた側の決定の日付と番号の見出しの下へ原文のまま移します（`--dry-run` は一覧だけ）。決定の本文の先頭に `[Pending]` を付けると、有効な決定の索引から外します。`--title T` を付けると、本文の前に短い題を `[T] ` の形で入れ、hook の 1 行の参照はこの題を示します。`"record": {"confirm_similar": true}` のときは、新しい決定の語の半分以上を持つ有効な決定がプロジェクトにあると、`record decide` はその決定を示して止まります。`--replaces`・`--corrects`・`--beside D<n>`（並べて残す）のどれかを付けて記録し直します。
- 却下は `## Rejected` の下に `× YYYY-MM-DD · proposal · reason` の形で入ります。
- LOG の項目は `LOG.md` の `## YYYY-MM-DD title` の下に入り、client の session が分かれば、最後にその session を示す `session:` の行が付きます。incident は `## YYYY-MM-DD incident: title` の下に、`Problem:`・`Impact:`・`Cause:`・`Fix:` の見出しを付けた行で入ります。`--affects "search method: result"`（または `--affects none "reason"`）を渡すと `Affects:` の行を書きます。その場で気づいて直し、session の外に影響の無い誤りの記録は、見出しの 1 行だけにもできます。`record incident --minor PROJECT "title"` は `## YYYY-MM-DD incident (minor): title` を書き、`Affects:` の検査と incident の総ざらいはこの行を数えません。
- `done` は `## To-do` の番号つきの項目を、原文のまま `LOG.md` の先頭の `## YYYY-MM-DD Done: To-do <n>` へ移します。
- `archive` は、文を失わずに track を短く保ちます。`## State` と `## To-do` の項目のうち 1 文より長いものを、先頭の 1 文と `[A7]` のような印にし、項目の行をそのまま `ARCHIVE.md` の末尾の `## A7 YYYY-MM-DD State` へ移します。原文は `memo-cross read petase-path:A7` で読め、`search` でも見つかります。1 文の項目はそのまま残り、印の読み方の 1 行を `## State` の下に置きます。短くした項目に文を足すと、次の番号でもう一度移します。設定に `"record": {"archive": true}` と書くと、`record` の書き込みのたびに、書き込んだプロジェクトでこれを行います。
- 書き込みの後に track が 8 KB を超えていれば、14 日より古い日付つきの現状の行のうち、「今後の作業」の項目から指されていないものを、古い順に `LOG.md` へ移します。`memo-cross rotate` は `LOG.md` の今月より前の月の項目を `log/YYYY-MM.md` へ移します。

複数のエージェントが同時に書き込めます。書き込みのたびに `<project>/.record.lock`（harness 自身の `record` の道具が取る lock）に POSIX の lock を取り、置き換える直前に各ファイルを読み直し、仮の名前のファイルに書いてから、元の名前に付け替えます。読んだ後にファイルが変わっていたら書き込みを 1 回やり直し、また変わっていたら書き込みを断ります。`record` は、`exclude_paths` や harness が隠したファイルには書きません。

## 日本語の記録

`"language": "ja"` にすると、日本語の書式とメッセージを使います。track の見出しは `## 目的と結論`・`## 現状`・`## 今後の作業`・`## 本 project 固有の制約` です。決定は `D<n> YYYY-MM-DD · text · 「words」` の形です。前の決定を変えるときは本文に `D<n> を置き換え` か `D<n> を訂正` を書き、保留の項目には `〔保留〕` を付け、題は `【題】` の形で書きます。却下は `## 却下` の下に入ります。`log/decisions_replaced.md` の見出しは `## YYYY-MM-DD D<n> で置き換え`・`## YYYY-MM-DD D<n> で訂正`・`## YYYY-MM-DD 撤回：理由` です。incident の欄は `問題：`・`影響：`・`原因：`・`対処：`・`影響先：` で、`--affects` には `"検索の方法：結果"` を渡します。軽微な incident は `## YYYY-MM-DD incident（軽微）：題` です。試行は `試行（失敗|一部成功|成功）：FILE：試したこと` の形です。`ARCHIVE.md` の原文を指す印は `〔A7〕` です。harness の地図は `別名`・`分野`・`中身` を、skill と場面は `必ず守る` を使います。

## store

プロジェクトのファイルに置かないノウハウ、提案された規則、メモは store に入ります。store の記録は、短い front matter を付けて `<store>/<project>/<id>.md` に書きます（プロジェクトの無い記録は `<store>/_shared/`。ID の `:` はファイル名では `_` になります）。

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

store の記録を直すときは、`supersedes` を付けて新しい記録を書きます。store は Git のリポジトリに置いても、共有のファイルシステムに置いてもかまいません。memo-cross は各ファイルを仮の名前で書いて disk に書き出してから hard link で所定の名前に置くので、記録が書きかけになることも上書きされることもありません。`reviews.md` への追記は lock を取って書くので、同時に追記しても 1 行の中で文が混ざりません。

## 規則の承認

エージェントは `memo-cross note rule "…"` で規則を提案できます。提案した規則は `candidate` のままで、`recall` には出ません。状態と範囲は `memo-cross review` で決めます。

```bash
memo-cross read shared:r-20261127-1a2b3c
memo-cross review shared:r-20261127-1a2b3c trial  --scope project:petase-path --note "try on the current TS search"
memo-cross review shared:r-20261127-1a2b3c active --scope global              --note "held on two projects"
memo-cross review shared:r-20261127-1a2b3c retired --note "the job script does this now"
```

`<store>/reviews.md` の各行は、1 回の review と、そのときの記録の revision を残します。review の後に記録の題か本文が変わると `needs-review` になり、`memo-cross check` が一覧に出します。review した記録を新しい記録で置き換えても、古い記録の状態は変わりません。古い記録を保管扱いにするには、その記録をもう一度 review してください。

`memo-cross review` は誰が実行したかを確認しないので、shell を使えるエージェントも実行できます。skill では、エージェントに実行させず、持ち主に任せるよう指示しています。元のファイルから読んだ規則には review は要りません。
