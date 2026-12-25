# CLI・設定・Hook 参照資料

[English](reference.md) | 日本語 · [README](../README.ja.md) · [ガイド](guide.ja.md)

## 1. 共通オプション

```bash
labmemo [--version | -V] [--config PATH] [--space NAME] <COMMAND> ...
```

- `--config PATH`：個人設定ファイルのパス（既定：`~/.config/labmemo/config.json` または `$LABMEMO_CONFIG`）。
- `--space NAME`：対象 Vault（`personal`、マウントした共用 Vault 名 `chem-lab` 等、または `personal` と非隔離の共用 Vault を横断検索する `all`。共用 Vault の中では、`all` はその Vault だけを指します）。省略時は現在の作業ディレクトリを含む Vault（該当なしは `personal`）が選ばれます。別の Vault のプロジェクトに記録するときは、`--space NAME` を付けるか、`<vault>/<project>` の形またはプロジェクトのディレクトリのパスで指定します。プロジェクト名は alias より優先され、どのプロジェクトにも一致しない名前はエラーになります。

## 2. コマンド一覧（全10コマンド）

### `labmemo init`
個人設定（`0600`）を初期化します。`--shared` を付けると共用 Vault（ディレクトリ `02775`、sticky `03775` の `inbox/`、設定 `0664`）を初期化します。`--isolated` は `--shared` と併せて指定し、グループ外のユーザーから読めない NDA Vault（`02770`、`03770`）を作ります。Vault に `.gitignore` が無い場合は、`labmemo` の lock ファイルを除外する `.gitignore` を作成します。隔離 Vault のルートまたは `inbox/` がグループ外のユーザーに開いている場合、`init`・`join`・`check` は警告を出し、権限は変更しません。初期化の後、`labmemo` は既存のファイルとディレクトリの権限を変更しません。新規のファイルとディレクトリは umask に従い、setgid かつグループ書き込み可のディレクトリの中ではグループ書き込み可になり、親ディレクトリより広い権限にはなりません。

```bash
labmemo init [--shared DIR] [--isolated] [--language {en,ja}] [--user NAME] [--json]
```

### `labmemo join`
新メンバー向けの 1 コマンド参加コマンドです。個人設定が未作成なら自動初期化した上で、共用または NDA Vault（NFS パスまたはローカル Git クローン）をマウントします。Vault 自身の設定に `isolated` がある場合は、`--isolated` を付けなくても隔離 Vault としてマウントします。別のディレクトリで使用済みの名前は拒否されるため、`--name` で別名を指定します。Vault の中に個人プロジェクトがある場合、`join` はその名前を表示します。以後、それらは個人プロジェクトとしては無視され、Vault のものとして扱われます。

```bash
labmemo join <DIRECTORY> [--name NAME] [--isolated] [--language {en,ja}] [--user NAME] [--dry-run] [--json]
```

### `labmemo setup`
各クライアントへの 3 受動 hook、`skills/labmemo/SKILL.md`、および共用・個人の独自 `skills/` の登録内容を確認・適用・解除します。既定は dry-run です。`--apply` は、クライアントの設定ファイルを初めて変更する前の内容を `.bak` に残します。hook は、`setup` を実行した `labmemo` を絶対パスで起動するため、`labmemo` を別の場所に入れ直した後は `labmemo setup all --apply` を再実行します（Codex では `/hooks` で変更後の hook を信頼し直します）。`--config` または `LABMEMO_CONFIG` で選んだ設定ファイルは、hook のコマンドにも書き込まれます。`--uninstall` は、`setup` が登録した hook・skill ファイル・リンクだけを削除し、Claude Code の `AGENTS.md` 読み込みオプションを元の値に戻します。共用 Vault の skill のうち Vault の外へ解決されるものはリンクしません。`agy` はディレクトリ全体を読むため、そのような skill を含む共用の skill ディレクトリは `agy` に登録しません。

```bash
labmemo setup {claude,codex,agy,all} [--apply] [--uninstall] [--json]
```

| クライアント | Hook 設定先 | Skill 同期先 |
|---|---|---|
| `claude` | `${CLAUDE_CONFIG_DIR:-~/.claude}/settings.json`（`SessionStart`, `UserPromptSubmit`, `PreToolUse` ＋ `claude-md-and-agents-md`） | `${CLAUDE_CONFIG_DIR:-~/.claude}/skills/<name>` |
| `codex` | `${CODEX_HOME:-~/.codex}/hooks.json`（`SessionStart`, `UserPromptSubmit`, `PreToolUse`。初回に `/hooks` で信頼） | `~/.agents/skills/<name>` |
| `agy` | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/hooks.json`（`"labmemo"` グループ：`SessionStart`, `PreInvocation`, `PreToolUse`） | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/skills.json` ＋ `skills/labmemo/SKILL.md` |

### `labmemo project`
プロジェクトの登録、現在のセッションから見える Vault と資産の一覧表示、共用／NDA Vault のマウントを行います。

```bash
labmemo project add [DIRECTORY] [--name NAME] [--alias ALIAS]... [--domain DOMAIN] [--json]
labmemo project list [--json]
labmemo project space [list] [--json]
labmemo project space add <NAME> <DIRECTORY> [--isolated] [--dry-run] [--json]
```

- `project add` は、同じ Vault の別のプロジェクトが使用中の名前と alias を、大文字と小文字を区別せずに拒否します（`--name` で指定）。マウント済みの Vault の中にあるディレクトリは、個人プロジェクトとして登録できません（`--space <vault>` で登録）。同じディレクトリを再登録すると、既存の alias と domain を残して新しいものを追加します。`projects` が `projects.tsv` 台帳を指す場合は、その表に行を手で追加します。

### `labmemo search`
クリアランス範囲内の Vault にわたり、決定・却下・制約・現状・今後の作業・履歴・incident・ノート・知見・規則・本棚資料を BM25 全文検索します。本棚資料の抽出本文に一致した結果は、`.pages/*.txt` の該当行を指します。

```bash
labmemo search [QUERY ...] [-p|--project PROJECT] [-k|--kind KIND] [-s|--status STATUS] [-n|--limit N] [--json]
```

- `--kind`：`decision`, `rejection`, `constraint`, `status`, `todo`, `log`, `incident`, `note`, `knowhow`, `rule`, `shelf`（カスタム区分を含む本棚資料すべて）, `paper`, `thesis`, `slides`, `poster`, `document`, `form`, または任意のカスタム本棚区分（`grant` 等）。
- `--status`：`active`（既定）, `pending`（保留の決定：`〔保留〕`・`[Pending]`・`- status: pending`）, `superseded`, `retracted`, `all`。

### `labmemo show`
記録 ID（`solubility-qsar:D3`、`chem-lab/mol-prep:D-20261220-bob-4c1e`）、プロジェクト名またはプロジェクトのルートディレクトリ、あるいはファイルやサブディレクトリに紐づく再発防止の指示を表示します。対象省略時は作業ディレクトリのプロジェクトを表示します。記録 ID は大文字と小文字を区別せずに照合します。

```bash
labmemo show [TARGET ...] [--history] [--refs] [--task TEXT] [--command CMD] [--brief] [--json]
```

- `--history`：決定の `replaces` / `corrects` による置き換え・訂正系譜を時系列で表示します。
- `--refs`：対象から出る参照、対象を引用または前提とする記録、および対象に間接的に依存する有効な決定（`depends` を最大 3 ホップ、可視 Vault を横断してたどる）を表示します。
- `--task TEXT` / `--command CMD`：プロジェクト表示時に、作業内容に合う記録と `scenes.tsv` の作業規則を併記します。
- `--brief`：サブエージェント引き継ぎ向けに長い現状本文を省いた要約を出力します。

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
- 記録ファイル・`log/`・`knowledge/` が Vault の外（共用 Vault では同じディレクトリの外も含む）へ向かうリンクの場合、`record` と `check --tidy` は処理を拒否します。`record` はエラーで停止し、`--tidy` はそのプロジェクトを対象外として表示して何も移動しません。
- `--keywords` には、その決定を呼び出す語を渡します。プロンプトにそのうち 2 語が含まれると、hook が決定を 1 行で示します。語は、`keywords` を設定していなければ `knowledge/keywords.tsv` に保存されます。
- UTF-8 でない記録ファイルへの書き込みは拒否し、ファイルを変更しません。`--json` の `write_warnings` には、記録の保存後に失敗したキーワードや索引の更新が入ります（終了コードは `0` のまま）。
- `--minor` を付けない `record incident` には `--rule` と `--on` が必要です（複数のパスには `--on` を繰り返し、該当するパスが無ければ `--on none`）。
- `record note --on` の相対パスは、`--project` のルート（`--project` 省略時は現在のディレクトリ）から解決します。
- `record shelf` は、別の資料が使用中の slug を拒否します（`--slug` で指定）。同じファイルを再登録すると、編集後でもその資料を更新します。`--title` と `--summary` は `record shelf` が書いた内容だけを置き換え、`SUMMARY.md` に追加した欄と本文は残ります。他のメンバーが登録した資料は、資料のフォルダにある原本を差し替え、そのファイルを `--type` と `--slug <フォルダ名>` を付けて登録すると更新できます。UTF-8 でないテキストファイルは登録できません。共用 Vault の `--external-only` は、ホームディレクトリ・個人プロジェクト・隔離 Vault にある原本を拒否します。

### `labmemo promote`
個人の有効な記録（決定・知見・本棚資料）または個人プロジェクト一式を、私的パス・秘密情報・クリアランス境界を検査した上で共用 Vault へ昇格します。既定では `<shared>/inbox/` に提案を出力し、管理者が `--accept` で反映します（権限者は `--direct` で即時反映可能。いずれも `--apply` なしは dry-run）。

```bash
labmemo promote <TARGET> --to <SHARED_SPACE> [--project SHARED_PROJECT] [--direct] [--apply] [--json]
labmemo promote --to <SHARED_SPACE> --list [--json]
labmemo promote --to <SHARED_SPACE> --accept <PROPOSAL> [--apply] [--json]
```

- 共用 Vault の中から実行するときは、`--space personal` で昇格元を指定します。隔離 Vault は昇格元にも昇格先にもできません。
- `--accept` には `--list` が表示する提案 ID を渡します。提案は 1 回だけ適用され、受理の記録は `inbox/accepted/` に残ります。
- 昇格先に同名の資料やプロジェクトがある場合はエラーになります。プロジェクトの昇格では `AGENTS.md`・`DECISIONS.md`・`LOG.md` を写します。決定の昇格では、昇格先の Vault にある前提だけを引き継ぎ、残りは引き継がなかった前提として表示します。規則の `on:` が個人プロジェクト内のパスの場合は、`--project` の同じパスに読み替えます。

### `labmemo check`
可視 Vault のローカル SQLite 索引を更新し、ディレクトリ実在、共用設定の安全性、保留中の `inbox/` 提案件数、記録 ID の重複、前提の失効（非有効／欠落した決定への `depends`）、置換済み決定の引用、規則対象パスの整合を検査します。

```bash
labmemo check [--tidy] [--json]
```

- `--tidy`（対象は作業ディレクトリの Vault。ほかは `--space NAME` または `--space all` で指定）：前月以前の `LOG.md` 項目の `log/YYYY-MM.md` への月次移動、ファイル全体が 8192 バイトを超えた `AGENTS.md` からの未参照 `現状` 項目の退避、本棚資料（`.pptx`, `.docx`, `.xlsx`, `.html`, `.md` および `pypdf` 導入時の `.pdf`。共用 Vault では Vault 内の原本だけ）からの `.pages/*.txt` 本文抽出、7 日間使われていない `labmemo` 自身のローカル SQLite 索引（現在の設定の索引、他のプログラムのファイル、使用中の索引は対象外）と 30 日間更新のないセッション状態の削除を実行します。

### `labmemo hook`
標準入力からクライアントのイベント JSON を受け取る内部アダプタおよび `--dry-run` 確認用コマンドです。予期しない例外時も常に終了コード `0` で通過（fail-open）し、エージェントのセッションを止めません。直近の失敗は状態ディレクトリの `hook-error.log` に残ります。`--dry-run` では、エラー時に終了コード `2` を返します。`agy` では、`PreToolUse` で見つかった規則は次のモデル呼び出しの時点でエージェントに届きます。

```bash
labmemo hook {claude,codex,agy} [--dry-run] [--prompt TEXT] [--cwd DIR] [--path FILE] [--command CMD]
```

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
| `excludes` | `string[]` | 全 Vault を通して索引から除外するディレクトリ（個人の除外設定が常に最優先） |
| `max_chars` | `integer` | 1 回の hook 呼び出しで注入する最大文字数（既定：`2400`） |

多プロジェクト運用の拡張キー：`scenes`（`scenes.tsv` パス）、`keywords`（`keywords.tsv` パス）、`core_rules`、`domain_rules`（`{分野: パス}`）、`restricted_lists`（`LABMEMO_WORKER=1` 時に作業役から隠す一覧）、`keep_prompts`（既定 `true`。圧縮後に再掲するプロンプトの抜粋を Vault ごとに保存し、`false` では保存しません）、`state_dir`、`index_dir`（ホストローカルの索引ディレクトリ）、`path_aliases`。

### 共用 Vault 設定 `<shared_dir>/.labmemo/config.json`

許可キー：`language`, `isolated`, `projects`, `skills`, `bookshelves`, `shelf_types`, `knowledge`, `rules`, `scenes`, `keywords`, `excludes`（および旧互換 `sources`）。共用設定内のパスはすべて `<shared_dir>` からの相対パスかつ Vault ルート内に限定され、個人・実行系キー（`user`, `spaces`, `judge`, `sessions`, `cache_dir`, `state_dir`, `index_dir`, `restricted_lists`）は警告を出して無視されます。それ以外のキーも警告を出して無視されます。`isolated` が真偽値でない場合は隔離 Vault として扱い、設定が無い、または読み込めない Vault は、修復されるまで空の隔離 Vault として扱います。

### 環境変数とローカル SQLite 保存先

- `LABMEMO_CONFIG`：個人設定 `config.json` のパスを上書きします。
- `LABMEMO_USER`：記録者名を上書きします。
- `LABMEMO_CACHE_DIR` / `LABMEMO_INDEX_DIR`：空間別ローカル SQLite ファイル（`vault-<space>-<hash>-v2.sqlite`、OS ローカル一時領域にディレクトリ `0700`・DB `0600` で作成）の保存先を上書きします。NFS・Lustre・GPFS・SMB 等のネットワークマウント（Linux で判定）は自動回避されます。ここで指定した既存のディレクトリは権限を変更せず、他のユーザーが書き込めない場合にだけ使います。指定したディレクトリを使わなかった場合は、`check` が警告します。自分専用のローカルディレクトリを確保できない場合、コマンドはこの変数を示すエラーで停止します。
- `LABMEMO_WORKER`：非空（`1`）のとき、`restricted_lists` に含まれるプロジェクト・ファイルをサブエージェントの検索結果や表示内容に出さないようにします。

## 4. 空間別 SQLite 索引と参照グラフ

各 Vault のローカル SQLite 索引は使い捨て可能な派生キャッシュであり、正本 Markdown と抽出本文の `mtime_ns` と `size` の変化から自動更新されます（`files`, `records`, `records_fts`, `pages`, `edges`, `rules`, `names`, `keywords`, `scenes`, `duplicates`）。`edges(src_id, rel, dst_id)` の関係種別：

- `replaces`, `corrects`：対象の旧決定を `superseded`（置換済み）にします（`pending` の決定は置き換えを行いません）。関係は字下げした属性から読み取ります。旧来の 1 行書式では決まった位置だけを読み、本文や引用の中の `D1 を置き換え` のような語句は関係として扱いません。
- `depends`：同一 Vault またはマウント済み共用 Vault 上の依存先が欠落した場合、または `pending`・`superseded`・`retracted` になった際、依存元の決定に `stale_premise = 1`（表示は `check-premise`）を付けます。
- `mentions`：本文中の記録参照（`mol-prep:D2`、`D3`）。化学表記・学年表記（`DFT-D3`、`D3(BJ)`、`vitamin D3` 等）は誤検出防止フィルタで除外します。
- `cites_doi`：本文中の DOI（`10.xxxx/...`）および `arxiv:...` 識別子。
- `rule_on`：incident の記録と、`On:`（`対象:`）にプロジェクト相対パスで指定されたファイル／ディレクトリを結びます。規則ノートは、`on:` に Vault ルートからの相対パスまたは絶対パスで指定された対象と結びます。

履歴の項目と incident の ID（`solubility-qsar:log:2026-12-25:f93ad6`）は、日付・見出し・本文から決まります。項目の追記や `log/YYYY-MM.md` への移動では変わらず、項目を編集すると変わります。
