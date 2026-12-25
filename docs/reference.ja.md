# CLI・設定・Hook 参照資料

[English](reference.md) | 日本語 · [README](../README.ja.md) · [ガイド](guide.ja.md)

## 1. 共通オプション

```bash
labmemo [--version | -V] [--config PATH] [--space NAME] <COMMAND> ...
```

- `--config PATH`：個人設定ファイルのパス（既定：`~/.config/labmemo/config.json` または `$LABMEMO_CONFIG`）。
- `--space NAME`：対象 Vault（`personal`、マウントした共用 Vault 名 `chem-lab` 等、または `personal` と非隔離の共用 Vault を横断検索する `all`。共用 Vault の中では、`all` はその Vault だけを指します）。省略時は現在の作業ディレクトリを含む Vault（該当なしは `personal`）が選ばれます。別の Vault のプロジェクトに記録するときは、`--space NAME` を付けるか、`<vault>/<project>` の形またはプロジェクトのディレクトリのパスで指定します。プロジェクト名は alias より優先され、どのプロジェクトにも一致しない名前はエラーになります。
- オプション名は省略せずに書きます。`--conf` のような短縮形はエラーになります。

## 2. コマンド一覧（全10コマンド）

### `labmemo init`
個人設定を初期化します。`--shared` を付けると共用 Vault を初期化します。

```bash
labmemo init [--shared DIR] [--isolated] [--language {en,ja}] [--user NAME] [--json]
```

- `--shared` なし：個人設定（`0600`）を作成します。設定が既にある場合はそのまま残し、効果の無かったオプションを表示します。
- `--shared DIR`：Vault を作成し（ディレクトリ `02775`、sticky `03775` の `inbox/`、設定 `0664`。`.gitignore` が無ければ `labmemo` の lock ファイルを除外する `.gitignore` も作成）、Vault のグループと、次に実行する `labmemo join` のコマンドを表示します。Vault はそのディレクトリのグループに属します。変更するには `chgrp -R GROUP DIR` を実行します。
- `--isolated` は `--shared` と併せて指定し、グループ外のユーザーから読めない NDA Vault（`02770`、`03770`）を作ります。隔離は、Vault に参加した各アカウントで有効になります。隔離 Vault のルートまたは `inbox/` がグループ外のユーザーに開いている場合、`init`・`join`・`check` は警告を出し、権限は変更しません。
- 初期化後の権限：`labmemo` は既存のファイルとディレクトリの権限を変更しません。新規のファイルとディレクトリは umask に従い、setgid かつグループ書き込み可のディレクトリの中ではグループ書き込み可になり、親ディレクトリより広い権限にはなりません。

### `labmemo join`
新メンバー向けの 1 コマンド参加コマンドです。個人設定が未作成なら作成した上で、共用または NDA Vault（NFS のディレクトリまたはローカルの Git クローン）をマウントします。

```bash
labmemo join <DIRECTORY> [--name NAME] [--isolated] [--language {en,ja}] [--user NAME] [--dry-run] [--json]
```

- `DIRECTORY` には `.labmemo/config.json` が必要です。Vault は `labmemo init --shared DIRECTORY` で作成します。
- Vault 名はディレクトリ名または `--name` で、ASCII の英数字・`-`・`_` を使います。別のディレクトリで使用済みの名前は拒否されます。
- Vault 自身の設定に `isolated` がある場合は、`--isolated` を付けなくても隔離 Vault としてマウントします。
- Vault の中に個人プロジェクトがある場合、`join` はその名前を表示します。以後、それらは個人プロジェクトとしては無視され、Vault のものとして扱われます。

### `labmemo setup`
各クライアントへの 3 受動 hook、`skills/labmemo/SKILL.md`、および共用・個人の独自 `skills/` の登録内容を確認・適用・解除します。`--apply` を付けない場合は dry-run です。

```bash
labmemo setup {claude,codex,agy,all} [--apply] [--uninstall] [--json]
```

| クライアント | Hook 設定先 | Skill 同期先 |
|---|---|---|
| `claude` | `${CLAUDE_CONFIG_DIR:-~/.claude}/settings.json`（`SessionStart`, `UserPromptSubmit`, `PreToolUse` ＋ `claude-md-and-agents-md`） | `${CLAUDE_CONFIG_DIR:-~/.claude}/skills/<name>` |
| `codex` | `${CODEX_HOME:-~/.codex}/hooks.json`（`SessionStart`, `UserPromptSubmit`, `PreToolUse`。初回に `/hooks` で信頼） | `~/.agents/skills/<name>` |
| `agy` | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/hooks.json`（`"labmemo"` グループ：`SessionStart`, `PreInvocation`, `PreToolUse`） | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/skills.json` ＋ `skills/labmemo/SKILL.md` |

- `--apply` は、最初の書き込みの前に全クライアントのファイルを検査します。クライアントのファイルを初めて変更する前に、その内容を `<file>.bak`（控えが既にあれば `<file>.<n>.bak`）に残し、パスを表示します。
- hook は、`setup` を実行した `labmemo` を絶対パスで起動します。既定以外の設定ファイルを使っている場合は `--config` も付きます。`labmemo` を別の場所に入れ直した後は `labmemo setup all --apply` を再実行します（Codex では `/hooks` で変更後の hook を信頼し直します）。
- `--uninstall` は、`setup` が登録した hook・skill ファイル・リンクだけを削除し、Claude Code の `AGENTS.md` 読み込みオプションを元の値に戻します。
- labmemo 0.1 が入れた `SKILL.md` は、編集されていなければ置き換えるか削除します（`--uninstall` でも同じ）。
- 共用 Vault の skill のうち Vault の外へ解決されるものはリンクしません。`agy` はディレクトリ全体を読むため、そのような skill を含む共用の skill ディレクトリは `agy` に登録しません。

### `labmemo project`
プロジェクトの登録、現在のセッションから見える Vault と資産の一覧表示、共用／NDA Vault のマウントを行います。

```bash
labmemo project add [DIRECTORY] [--name NAME] [--alias ALIAS]... [--domain DOMAIN] [--json]
labmemo project list [--json]
labmemo project space [list] [--json]
labmemo project space add <NAME> <DIRECTORY> [--isolated] [--dry-run] [--json]
```

- プロジェクト名は記録 ID に含まれるため、ASCII の英数字・`-`・`_` を使います。それ以外のディレクトリ名の場合は `--name` で名前を指定し、ディレクトリ名は `--alias`（`/` と `:` を含まない任意の文字列）に残します。
- `project add` は、同じ Vault の別のプロジェクトが使用中の名前と alias（大文字と小文字を区別しない）、マウント済みの Vault の中にある個人プロジェクト（`--space <vault>` で登録）、参加していない隔離 Vault の中のディレクトリを拒否します。
- 同じディレクトリを再登録すると、既存の alias と domain を残して新しいものを追加します。`projects` が `projects.tsv` 台帳を指す場合は、その表に行を手で追加します。
- `project space add` は、`join` と同じ規則で Vault をマウントします。

### `labmemo search`
クリアランス範囲内の Vault にわたり、決定・却下・制約・現状・今後の作業・履歴・incident・ノート・知見・規則・本棚資料を BM25 全文検索します。本棚資料の抽出本文に一致した結果は、`.pages/*.txt` の該当行を指します。DOI だけを指定した検索は、その DOI 全体を含む記録だけを返します。

```bash
labmemo search [QUERY ...] [-p|--project PROJECT] [-k|--kind KIND] [-s|--status STATUS] [-n|--limit N] [--json]
```

- `--kind`：`decision`, `rejection`, `constraint`, `status`, `todo`, `log`, `incident`, `note`, `knowhow`, `rule`, `shelf`（カスタム区分を含む本棚資料すべて）, `paper`, `thesis`, `slides`, `poster`, `document`, `form`, または任意のカスタム本棚区分（`grant` 等）。
- `--status`：`active`（既定）, `pending`（保留の決定：`〔保留〕`・`[Pending]`・`- status: pending`）, `superseded`, `retracted`, `all`。
- `-p`・`-k`・`-s` に指定できる値はそれぞれ 1 つです。同じ絞り込みの重複と、存在しない種類はエラーになります。

### `labmemo show`
記録 ID（`solubility-qsar:D3`、`chem-lab/mol-prep:D-20261220-bob-4c1e`）、プロジェクト名またはプロジェクトのルートディレクトリ、あるいはファイルやサブディレクトリに紐づく再発防止の指示を表示します。対象省略時は作業ディレクトリのプロジェクトを表示します。記録 ID は大文字と小文字を区別せずに照合します。

```bash
labmemo show [TARGET ...] [--history] [--refs] [--task TEXT] [--command CMD] [--brief] [--json]
```

- `--history`：決定の `replaces` / `corrects` による置き換え・訂正系譜を時系列で表示します。
- `--refs`：対象から出る参照、対象を引用または前提とする記録、および対象に間接的に依存する有効な決定（`depends` を最大 3 ホップ、可視 Vault を横断してたどる）を表示します。
- `--task TEXT` / `--command CMD`：プロジェクト表示時に、作業内容に合う記録と、`scenes.tsv` の該当する作業規則の本文を併記します（`max_chars` まで。`--json` では全文）。
- `--brief`：サブエージェント引き継ぎ向けに、目的と現状を省いた要約を出力します。付けない場合、`show PROJECT` はすべての制約を表示します。

### `labmemo record`
`fcntl.lockf` ロック下で Markdown 正本をアトミックに更新し、対象 Vault の SQLite 索引を差分同期します。共用 Vault では分散 ID（`D-YYYYMMDD-user-hash`。プロジェクト内の既存の ID と照合して採番）、個人プロジェクトでは連番 `D<n>` が既定になります。

```bash
labmemo record decide <PROJECT> <SUMMARY> [QUOTE] [--by {user,agent}] [--by-agent] [--title TITLE] [--topic TOPIC] \
  [--replaces IDS] [--corrects IDS] [--depends|--rests-on IDS] [--evidence TEXT] [--reopen-when TEXT] \
  [--keywords WORDS] [--git-id | --sequential-id] [--json]
labmemo record reject <PROJECT> <PROPOSAL> <REASON> [--reopen-when TEXT] [--json]
labmemo record retract <PROJECT> <DECISION_ID> <REASON> [--json]
labmemo record done <PROJECT> <NUMBER> [--json]
labmemo record log <PROJECT> <TITLE> <LINE> [LINE ...] [--json]
labmemo record incident [--minor] <PROJECT> <TITLE> [LINE ...] [--rule TEXT] [--on PATH]... [--affects TEXT] [--json]
labmemo record note {knowhow,rule,note} <TITLE> [--body TEXT|-] [--project PROJECT] [--on PATH] [--json]
labmemo record shelf <FILE> [--type TYPE] [--title TITLE] [--slug SLUG] \
  [--summary TEXT] [--external-only] [--json]
```

- `--replaces`・`--corrects`・`record retract` に渡せるのは、対象プロジェクトの決定 ID だけです。保留の決定には `--replaces` と `--corrects` を付けられません。付けずに記録し、決定した時点で旧決定を置き換えます。
- 決定を保留にするには、要約を `〔保留〕`（または `[Pending]`）で始めます。状態を表す語だけ（`Pending`・`Replaced`・`Retracted` など）の `--title` は拒否します。
- `--by agent` は agent の自律的な選択を示します。同時に渡した引用は `(agent) "..."` の形で保存します。`--topic` は、その名前と一致する見出しの下に決定を置き、見出しが無ければ追加します。存在しない ID を `--depends` に渡すと、警告を出して保存します。
- `--keywords` には、その決定を呼び出す語を渡します。`labmemo search` はこの語でも決定を検索でき、プロンプトにそのうち 2 語が含まれると、hook が決定を 1 行で示します。語は、`keywords` を設定していなければ `knowledge/keywords.tsv` に保存されます。
- `--minor` を付けない `record incident` には `--rule` と `--on` が必要です（複数のパスには `--on` を繰り返し、該当するパスが無ければ `--on none`）。`--minor` にはどちらも付けられません。`--on` の対象はその下のファイルも含み、ディレクトリは後から作成しても構いません。
- `record note --on` の相対パスは、`--project` のルート（`--project` 省略時は現在のディレクトリ）から解決します。
- 記録ファイル・`log/`・`knowledge/` が Vault の外（共用 Vault では同じディレクトリの外も含む）へ向かうリンクの場合、`record` と `check --tidy` は処理を拒否します。`record` はエラーで停止し、`--tidy` はそのプロジェクトを対象外として表示して何も移動しません。
- UTF-8 でない記録ファイルへの書き込みは拒否し、ファイルを変更しません。ファイルの改行コードはそのまま保ちます。`--json` の `write_warnings` には、記録の保存後に失敗したキーワードや索引の更新が入ります（終了コードは `0` のまま）。
- `record shelf` は、別の資料が使用中の slug を拒否します（`--slug` で指定）。同じファイルを再登録すると、編集後でもその資料を更新します。`--title` と `--summary` は自分の登録で `record shelf` が書いた内容だけを置き換え、`SUMMARY.md` に追加した欄と本文は残ります。共用 Vault で他のメンバーが登録した資料は、題と要約をそのまま残し、自分の `--summary` を名前と日付を付けて下に追加します。そのような資料の原本を差し替えるには、資料のフォルダに新しいファイルを置き、そのファイルを `--type` と `--slug <フォルダ名>` を付けて登録します。
- 共用 Vault への `record shelf` は、文書の全体に秘密情報と私的パスの検査をかけます。対象は、テキストと HTML のファイル、`.docx`・`.pptx`・`.xlsx` の全パート、`pypdf` 導入時の PDF の各ページです。画像、PDF の属性と注釈、`pypdf` が無いときの PDF、その他のバイナリ形式は、検査せずに登録します。`--external-only` は、ホームディレクトリ・個人プロジェクト・隔離 Vault にある原本を拒否します。UTF-8 でないテキストファイルと、展開後に 64 MB を超える Office 文書は登録できません。索引が読み飛ばすディレクトリと同じ名前（`cache`・`state`・`inbox` など）の文書は、名前に `_doc` を付けたフォルダに登録します。

### `labmemo promote`
個人の有効な記録（決定・知見・本棚資料）または個人プロジェクト一式を、私的パス・秘密情報・クリアランス境界を検査した上で共用 Vault へ昇格します。既定では `<shared>/inbox/` に提案を出力し、管理者が `--accept` で反映します（権限者は `--direct` で即時反映可能。いずれも `--apply` なしは dry-run）。

```bash
labmemo promote <TARGET> --to <SHARED_SPACE> [--project SHARED_PROJECT] [--direct] [--apply] [--json]
labmemo promote --to <SHARED_SPACE> --list [--json]
labmemo promote --to <SHARED_SPACE> --accept <PROPOSAL> [--apply] [--json]
```

- 共用 Vault の中から実行するときは、`--space personal` で昇格元を指定します。隔離 Vault は昇格元にも昇格先にもできません。1 つの記録の昇格は 1 回です。昇格先に有効な写しがある間、2 回目の昇格は拒否します。
- 提案 ID の末尾は、提案の内容の hash です。出力した後に変更された提案は一覧に出ず、受理もできないため、提案し直します。`--list` と事前表示は、制御文字を見える形で表示し、提案ファイルの所有者も示します。
- `--accept` には `--list` が表示する提案 ID を渡します。提案は 1 回だけ適用され、受理の記録は `inbox/accepted/` に残ります。受理した記録の `by:` は提案者です。ディレクトリ名やマウント名の違う Git クローンからでも受理できます。
- 昇格先に同名の資料やプロジェクトがある場合はエラーになります。プロジェクトの昇格では `AGENTS.md`・`DECISIONS.md`・`LOG.md` を写します。プロジェクト名は記録 ID に使える名前である必要があります（使えない場合は `--project NAME` を指定）。決定の昇格では、昇格先の Vault にある前提だけを引き継ぎ、残りは引き継がなかった前提として表示します。本文に `D1` のような Vault 名なしの ID があると昇格先の別の記録を指すことになるため、事前表示で警告します。規則の `on:` が個人プロジェクト内のパスの場合は、`--project` の同じパスに読み替えます。

### `labmemo check`
可視 Vault のローカル SQLite 索引を更新し、ディレクトリ実在、共用設定の安全性、保留中の `inbox/` 提案件数、記録 ID の重複、UTF-8 でない記録ファイル、前提の失効（非有効／欠落した決定への `depends`）、置換済み決定の引用、規則対象パスの整合を検査します。設定の欠落・読み込み不能・誤りが原因で対象外になっているマウント済みの Vault は、理由とともに表示します。

```bash
labmemo check [--tidy] [--json]
```

- `--tidy`（対象は作業ディレクトリの Vault。ほかは `--space NAME` または `--space all` で指定）：日付のある前月以前の `LOG.md` 項目の `log/YYYY-MM.md` への月次移動、ファイル全体が 8192 バイトを超えた `AGENTS.md` からの未参照 `現状` 項目の退避、本棚資料（`.pptx`, `.docx`, `.xlsx`, `.html`, `.md` および `pypdf` 導入時の `.pdf`。共用 Vault では Vault 内の原本だけ）からの `.pages/*.txt` 本文抽出、7 日間使われていない `labmemo` 自身のローカル SQLite 索引（現在の設定の索引、他のプログラムのファイル、使用中の索引は対象外）と 30 日間更新のないセッション状態の削除を実行します。変更したファイルは種類ごとに表示します。

### `labmemo hook`
標準入力からクライアントのイベント JSON を受け取る内部アダプタおよび `--dry-run` 確認用コマンドです。予期しない例外時も常に終了コード `0` で通過（fail-open）し、エージェントのセッションを止めません。直近の失敗は状態ディレクトリの `hook-error.log` に残ります。

```bash
labmemo hook {claude,codex,agy} [--dry-run] [--prompt TEXT] [--cwd DIR] [--path FILE] [--command CMD]
```

- `--dry-run` は、セッション開始時に追加される内容を表示します。`--prompt` は参照と場面別規則、`--path` と `--command` はファイルの規則と場面別規則を事前表示します。エラー時は終了コード `2` を返します。
- `SessionStart` は記録ファイルをその時点の内容で読みます。それ以後のイベントは、最大 30 秒前の索引を再利用します。
- 一部を省いたブロックは、末尾に印と残りを表示するコマンドを付けます（`… 3 more: labmemo show PROJECT`）。状態ディレクトリが使えない場合、ブロックは 1 回だけでなく繰り返し表示されます。
- `agy` では、`PreToolUse` で見つかった規則は次のモデル呼び出しの時点でエージェントに届きます。

## 3. 設定ファイル仕様

### 個人設定 `~/.config/labmemo/config.json`

| キー | 型 | 説明 |
|---|---|---|
| `user` | `string` | `- by:` に記録するユーザー識別子（既定：`$LABMEMO_USER` または OS ログイン名） |
| `language` | `"en" \| "ja"` | 新規作成する見出しの既定言語（読み取りは常に日英両対応） |
| `projects` | `object \| string` | `{名前: パス \| {path, aliases, domains}}` または `projects.tsv` 台帳へのパス |
| `spaces` | `object` | マウントする共用／NDA Vault `{名前: "/shared/chem-lab" \| {"path": "/nda/x", "isolated": true}}`（個人単独利用では設定不要） |
| `isolated` | `boolean` | NDA Vault 用の完全隔離フラグ（個人単独利用では設定不要） |
| `skills` | `string[]` | `labmemo setup` で同期する個人の独自 skill ディレクトリ（`skills/<name>/SKILL.md`） |
| `bookshelves` | `string[]` | `<type>/<slug>/SUMMARY.md`（`ABSTRACT.md`・`CATALOG.tsv` も対応）を格納する本棚ディレクトリ |
| `shelf_types` | `string[]` | 既定 6 区分（`paper`, `thesis`, `slides`, `poster`, `document`, `form`）に追加する任意のカスタム本棚区分一覧（省略時も `--type <区分>` で随時追加可） |
| `knowledge` | `string[]` | プロジェクト横断の Markdown 知見ディレクトリ（既定：`~/.labmemo/knowledge`） |
| `rules` | `string[]` | 常時索引化する全体・分野別の規則 Markdown ファイル |
| `excludes` | `string[]` | 全 Vault を通して索引から除外するディレクトリ、または `~/notes/private*` のような glob（個人の除外設定が常に最優先） |
| `max_chars` | `integer` | 1 回の hook 呼び出しで注入する最大文字数（既定：`2400`） |

多プロジェクト運用の拡張キー：`scenes`（`scenes.tsv` パス）、`keywords`（`keywords.tsv` パス）、`core_rules`、`domain_rules`（`{分野: パス}`）、`restricted_lists`（`LABMEMO_WORKER=1` 時に作業役から隠す一覧）、`keep_prompts`（既定 `true`。圧縮後に再掲するプロンプトの抜粋を Vault ごとに保存し、`false` では保存しません）、`state_dir`、`index_dir`（ホストローカルの索引ディレクトリ）、`path_aliases`。

labmemo 0.1 が書いた設定はそのまま読み込みます。`store` と `exclude_paths`（glob を含む）は引き続き有効です。`"write_project_files": false` がある場合、labmemo 0.2 は記録をプロジェクトのディレクトリに置くため、`record` は理由を示して停止します。

### 共用 Vault 設定 `<shared_dir>/.labmemo/config.json`

許可キー：`language`, `isolated`, `projects`, `skills`, `bookshelves`, `shelf_types`, `knowledge`, `rules`, `scenes`, `keywords`, `excludes`（および旧互換 `sources`）。共用設定内のパスはすべて `<shared_dir>` からの相対パスかつ Vault ルート内に限定され、個人・実行系キー（`user`, `spaces`, `judge`, `sessions`, `cache_dir`, `state_dir`, `index_dir`, `restricted_lists`）は警告を出して無視されます。それ以外のキーも警告を出して無視されます。`isolated` が真偽値でない場合は隔離 Vault として扱い、設定が無い、または読み込めない Vault は、修復されるまで空の隔離 Vault として扱います。

### 環境変数とローカル SQLite 保存先

- `LABMEMO_CONFIG`：個人設定 `config.json` のパスを上書きします。
- `LABMEMO_USER`：記録者名を上書きします。
- `LABMEMO_CACHE_DIR` / `LABMEMO_INDEX_DIR`：空間別ローカル SQLite ファイル（`vault-<space>-<hash>-v2.sqlite`、OS ローカル一時領域にディレクトリ `0700`・DB `0600` で作成）の保存先を上書きします。NFS・Lustre・GPFS・SMB 等のネットワークマウント（Linux で判定）は自動回避されます。ここで指定した既存のディレクトリは権限を変更せず、他のユーザーが書き込めない場合にだけ使います。指定したディレクトリを使わなかった場合は、`check` が警告します。書き込めないディレクトリは使いません。書き込める自分専用のローカルディレクトリが無い場合、`search`・`show`・hook は既存の索引を読み、結果が古い可能性を stderr に示します。ほかのコマンドと、索引が無いときのこの 3 つは、この変数を示すエラーで停止します。
- `LABMEMO_WORKER`：非空（`1`）のとき、`restricted_lists` に含まれるプロジェクト・ファイルをサブエージェントの検索結果や表示内容に出さないようにします。本棚資料の原本かディレクトリが一覧にあれば、その資料の要約・抽出本文・参照をまとめて隠します。

## 4. 空間別 SQLite 索引と参照グラフ

各 Vault のローカル SQLite 索引は使い捨て可能な派生キャッシュであり、正本 Markdown と抽出本文の `mtime_ns` と `size` の変化から自動更新されます（`files`, `records`, `records_fts`, `pages`, `edges`, `rules`, `names`, `keywords`, `scenes`, `duplicates`）。`edges(src_id, rel, dst_id)` の関係種別：

- `replaces`, `corrects`：対象の旧決定を `superseded`（置換済み）にします（`pending` の決定は置き換えを行いません）。関係は字下げした属性から読み取ります。旧来の 1 行書式では決まった位置だけを読み、本文や引用の中の `D1 を置き換え` のような語句は関係として扱いません。決定の一部だけを指す関係（`D1 の一部`、`part of D1`）は、その決定を有効のまま残し、言及として記録します。
- `depends`：同一 Vault またはマウント済み共用 Vault 上の依存先が欠落した場合、または `pending`・`superseded`・`retracted` になった際、依存元の決定に `stale_premise = 1`（表示は `check-premise`）を付けます。
- `mentions`：本文中の記録参照（`mol-prep:D2`、`D3`）。化学表記・学年表記（`DFT-D3`、`D3(BJ)`、`vitamin D3` 等）と、図表の番号や受容体名などの科学的な表記（`Table S2`、`D2 receptor`、`S1 pocket`）は誤検出防止フィルタで除外します。
- `cites_doi`：本文中の DOI（`10.xxxx/...`）および `arxiv:...` 識別子。
- `rule_on`：incident の記録と、`On:`（`対象:`）にプロジェクト相対パスで指定されたファイル／ディレクトリを結びます。規則ノートは、`on:` に Vault ルートからの相対パスまたは絶対パスで指定された対象と結びます。

履歴の項目と incident の ID（`solubility-qsar:log:2026-12-25:f93ad6`）は、labmemo 0.1 と同じく日付と見出しから決まります。本文の編集、上への項目の追加、`log/YYYY-MM.md` への移動では変わらず、見出しを変えたときだけ変わります。日付と見出しが同じ項目は、ファイルの下から順に番号（`~2`）を付けます。
