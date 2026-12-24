# CLI・設定・Hook 参照資料

[English](reference.md) | 日本語 · [README](../README.ja.md) · [ガイド](guide.ja.md)

## 1. 共通オプション

```bash
labmemo [--version | -V] [--config PATH] [--space NAME] <COMMAND> ...
```

- `--config PATH`：個人設定ファイルのパス（既定：`~/.config/labmemo/config.json` または `$LABMEMO_CONFIG`）。
- `--space NAME`：対象 Vault（`personal`、マウントした共用 Vault 名 `chem-lab` 等、または `personal` と非隔離の共用 Vault を横断検索する `all`）。省略時は現在の作業ディレクトリを含む Vault（該当なしは `personal`）が選ばれます。

## 2. コマンド一覧（全10コマンド）

### `labmemo init`
個人設定（`0600`）または共用／NDA Vault（ディレクトリ `02775`、sticky `03775` の `inbox/`、設定 `0664`）を初期化します。

```bash
labmemo init [--shared DIR] [--isolated] [--language {en,ja}] [--user NAME] [--json]
```

### `labmemo join`
新メンバー向けの 1 コマンド参加コマンドです。個人設定が未作成なら自動初期化した上で、共用または NDA Vault（NFS パスまたはローカル Git クローン）をマウントします。

```bash
labmemo join <DIRECTORY> [--name NAME] [--isolated] [--language {en,ja}] [--user NAME] [--dry-run] [--json]
```

### `labmemo setup`
各クライアントへの 3 受動 hook、`skills/labmemo/SKILL.md`、および共用・個人の独自 `skills/` の登録内容を確認・適用・解除します。既定は dry-run で、`--apply` 指定時は既存設定の `.bak` 控えを作成してから更新します。

```bash
labmemo setup {claude,codex,agy,all} [--apply] [--uninstall] [--json]
```

| クライアント | Hook 設定先 | Skill 同期先 |
|---|---|---|
| `claude` | `${CLAUDE_CONFIG_DIR:-~/.claude}/settings.json`（`SessionStart`, `UserPromptSubmit`, `PreToolUse` ＋ `claude-md-and-agents-md`） | `${CLAUDE_CONFIG_DIR:-~/.claude}/skills/<name>` |
| `codex` | `${CODEX_HOME:-~/.codex}/hooks.json` ＋ `config.toml`（`[features] codex_hooks = true`） | `~/.agents/skills/<name>` |
| `agy` | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/hooks.json`（`"labmemo"` グループ：`SessionStart`, `PreInvocation`, `PreToolUse`） | `${GEMINI_CONFIG_DIR:-~/.gemini/config}/skills.json` ＋ `skills/labmemo/SKILL.md` |

### `labmemo project`
プロジェクトの登録、Vault・資産一覧の表示、共用／NDA Vault のマウントを行います。

```bash
labmemo project add [DIRECTORY] [--name NAME] [--alias ALIAS ...] [--domain DOMAIN] [--json]
labmemo project list [--json]
labmemo project space [list] [--json]
labmemo project space add <NAME> <DIRECTORY> [--isolated] [--dry-run] [--json]
```

### `labmemo search`
クリアランス範囲内の Vault にわたり、決定・却下・制約・現状・今後の作業・履歴・incident・ノート・知見・規則・本棚資料を BM25 全文検索します。

```bash
labmemo search [QUERY ...] [-p|--project PROJECT] [-k|--kind KIND] [-s|--status STATUS] [-n|--limit N] [--json]
```

- `--kind`：`decision`, `rejection`, `constraint`, `status`, `todo`, `log`, `incident`, `note`, `knowhow`, `rule`, `shelf`（カスタム区分を含む本棚資料すべて）, `paper`, `thesis`, `slides`, `poster`, `document`, `admin`, または任意のカスタム本棚区分（`grant` 等）。
- `--status`：`active`（既定）, `superseded`, `retracted`, `all`。

### `labmemo show`
記録 ID（`solubility-qsar:D3`、`chem-lab/mol-prep:D-20261220-bob-4c1e`）、プロジェクト名／パス、またはファイルパスに紐づく再発防止の指示を表示します。対象省略時は作業ディレクトリのプロジェクトを表示します。

```bash
labmemo show [TARGET ...] [--history] [--refs] [--task TEXT] [--command CMD] [--brief] [--json]
```

- `--history`：決定の `replaces` / `corrects` による置き換え・訂正系譜を時系列で表示します。
- `--refs`：対象から出る参照、被引用一覧、および可視 Vault を横断して依存関係を最大 3 ホップたどった有効な依存先を表示します。
- `--task TEXT` / `--command CMD`：プロジェクト表示時に、作業内容に合う記録と `scenes.tsv` の作業規則を併記します。
- `--brief`：サブエージェント引き継ぎ向けに長い現状本文を省いた要約を出力します。

### `labmemo record`
`fcntl.lockf` ロック下で Markdown 正本をアトミックに更新し、対象 Vault の SQLite 索引を差分同期します。共用 Vault ではブランチ間で重複しない分散 ID（`D-YYYYMMDD-user-hash`）、個人プロジェクトでは連番 `D<n>` が既定になります。

```bash
labmemo record decide <PROJECT> <SUMMARY> [QUOTE] [--by {user,agent}] [--by-agent] [--title TITLE] [--topic TOPIC] \
  [--replaces IDS] [--corrects IDS] [--depends|--rests-on IDS] [--evidence TEXT] [--reopen-when TEXT] \
  [--keywords WORDS] [--git-id] [--sequential-id] [--json]
labmemo record reject <PROJECT> <PROPOSAL> <REASON> [--reopen-when TEXT] [--json]
labmemo record retract <PROJECT> <DECISION_ID> <REASON> [--json]
labmemo record done <PROJECT> <NUMBER> [--json]
labmemo record log <PROJECT> <TITLE> <LINE> [LINE ...] [--json]
labmemo record incident [--minor] <PROJECT> <TITLE> [LINE ...] [--rule TEXT] [--on PATH ...] [--affects TEXT] [--json]
labmemo record note {knowhow,rule,note} <TITLE> [--body TEXT|-] [--project PROJECT] [--on PATH] [--json]
labmemo record shelf <FILE> [--type TYPE] [--title TITLE] [--slug SLUG] \
  [--summary TEXT] [--external-only] [--json]
```

### `labmemo promote`
個人の記録（決定・知見・5 区分本棚資料）または個人プロジェクト一式を、私的パス・秘密情報・クリアランス境界を検査した上で共用 Vault へ昇格します。既定では `<shared>/inbox/` に提案を出力し、管理者が `--accept` で反映します（権限者は `--direct` で即時反映可能。いずれも `--apply` なしは dry-run）。

```bash
labmemo promote <TARGET> --to <SHARED_SPACE> [--project SHARED_PROJECT] [--direct] [--apply] [--json]
labmemo promote --to <SHARED_SPACE> --list [--json]
labmemo promote --to <SHARED_SPACE> --accept <PROPOSAL> [--apply] [--json]
```

### `labmemo check`
可視 Vault のローカル SQLite 索引を更新し、ディレクトリ実在、共用設定の安全性、保留中の `inbox/` 提案件数、前提の失効（非有効／欠落した決定への `depends`）、置換済み決定の引用、規則対象パスの整合を検査します。

```bash
labmemo check [--tidy] [--json]
```

- `--tidy`：前月以前の `LOG.md` 項目の `log/YYYY-MM.md` への月次移動、ファイル全体が 8192 バイトを超えた `AGENTS.md` からの未参照 `現状` 項目の退避、本棚資料（`.pptx`, `.docx`, `.xlsx`, `.html`, `.md` および `pypdf` 導入時の `.pdf`）からの `.pages/*.txt` 本文抽出、7 日超未更新のローカル SQLite 索引と 30 日超の古いセッション状態の掃除を実行します。

### `labmemo hook`
標準入力からクライアントのイベント JSON を受け取る内部アダプタおよび `--dry-run` 確認用コマンドです。予期しない例外時も常に終了コード `0` で通過（fail-open）し、エージェントのセッションを止めません。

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
| `shelf_types` | `string[]` | 既定 6 区分（`paper`, `thesis`, `slides`, `poster`, `document`, `admin`）に追加する任意のカスタム本棚区分一覧（省略時も `--type <区分>` で随時追加可） |
| `knowledge` | `string[]` | プロジェクト横断の Markdown 知見ディレクトリ（既定：`~/.labmemo/knowledge`） |
| `rules` | `string[]` | 常時索引化する全体・分野別の規則 Markdown ファイル |
| `excludes` | `string[]` | 全 Vault を通して索引から除外するディレクトリ（個人の除外設定が常に最優先） |
| `max_chars` | `integer` | 1 回の hook 呼び出しで注入する最大文字数（既定：`2400`） |

多プロジェクト運用の拡張キー：`scenes`（`scenes.tsv` パス）、`keywords`（`keywords.tsv` パス）、`core_rules`、`domain_rules`（`{分野: パス}`）、`restricted_lists`（`LABMEMO_WORKER=1` 時に作業役から隠す一覧）、`keep_prompts`（既定 `true`）、`state_dir`、`path_aliases`。

### 共用 Vault 設定 `<shared_dir>/.labmemo/config.json`

許可キー：`language`, `isolated`, `projects`, `skills`, `bookshelves`, `shelf_types`, `knowledge`, `rules`, `scenes`, `keywords`, `excludes`（および旧互換 `sources`）。共用設定内のパスはすべて `<shared_dir>` からの相対パスかつ Vault ルート内に限定され、個人・実行系キー（`user`, `spaces`, `judge`, `sessions`, `cache_dir`, `state_dir`, `index_dir`, `restricted_lists`）は警告を出して無視されます。

### 環境変数とローカル SQLite 保存先

- `LABMEMO_CONFIG`：個人設定 `config.json` のパスを上書きします。
- `LABMEMO_USER`：記録者名を上書きします。
- `LABMEMO_CACHE_DIR` / `LABMEMO_INDEX_DIR`：空間別ローカル SQLite ファイル（`vault-<space>-<hash>-v2.sqlite`、OS ローカル一時領域にディレクトリ `0700`・DB `0600` で作成）の保存先を上書きします。NFS・Lustre・GPFS・SMB 等のネットワークマウントは自動回避されます。
- `LABMEMO_WORKER`：非空（`1`）のとき、`restricted_lists` に含まれるプロジェクト・ファイルをサブエージェントの検索結果や表示内容に出さないようにします。

## 4. 空間別 SQLite 索引と参照グラフ

各 Vault のローカル SQLite 索引は使い捨て可能な派生キャッシュであり、正本 Markdown の `mtime_ns` と `size` の変化から自動更新されます（`files`, `records`, `records_fts`, `edges`, `rules`, `names`, `keywords`, `scenes`）。`edges(src_id, rel, dst_id)` の関係種別：

- `replaces`, `corrects`：対象の旧決定を `superseded`（置換済み）にします。
- `depends`：同一 Vault またはマウント済み共用 Vault 上の依存先が欠落した場合、または `superseded`・`retracted` になった際、依存元の決定に `stale_premise = 1`（`[check-premise]`）を付けます。
- `mentions`：本文中の記録参照（`mol-prep:D2`、`D3`）。化学表記・学年表記（`DFT-D3`、`D3(BJ)`、`vitamin D3` 等）は誤検出防止フィルタで除外します。
- `cites_doi`：本文中の DOI（`10.xxxx/...`）および `arxiv:...` 識別子。
- `rule_on`：incident や規則の記録と、`On:`（`対象:`）にプロジェクト相対パスで指定されたファイル／ディレクトリを結びます。
