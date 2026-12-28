# labmemo 参照資料

[English](reference.md) | 日本語

## 1. CLI コマンド（6 群）

`hook` を除くすべてのコマンドは `--json` による機械可読出力に対応します。

### 初期化・構成
- `labmemo init [DIR] [--name NAME] [--title TITLE] [--description DESC] [--language en|ja] [--no-register]`
  OKF v0.3 バンドルを作成します（既定 `~/.labmemo/`、`.gitignore` と `.gitattributes` を自動生成）。
- `labmemo skill-path`
  同梱 `SKILL.md` のインストール先パスを出力します。
- `labmemo project add <name> [--dir PATH] [--alias ALIAS]... [--purpose TEXT] [--bundle BUNDLE]`
  `projects/<name>/`（`index.md`・`rules/constraints.md`・`decisions/`・`incidents/`・`log.md`）を作成し、作業ディレクトリを `~/.config/labmemo/config.json` に紐づけます。対象プロジェクトが既存の場合は省略した `--dir`・`--alias` を保持しつつローカルの紐づけのみ更新します（`--readonly` バンドルでも動作）。
- `labmemo project list` / `labmemo project remove <name> [--bundle BUNDLE]`
  プロジェクト登録の一覧・解除（Markdown ファイルは削除しません）。
- `labmemo bundle add <path> [--name NAME] [--readonly]` / `labmemo bundle list` / `labmemo bundle remove <name>`
  共有リポジトリなど追加の OKF v0.3 バンドルを登録・一覧・解除します。

複数バンドルに同名プロジェクトがある場合は、`--bundle BUNDLE` または `<bundle>/<project>`（例：`chem-lab/catalyst-study`）で指定します。

### 記録（Record）
- `labmemo record decide <project> <decision> [quote] [--topic TOPIC] [--title TITLE] [--slug SLUG] [--description DESC] [--depends REF]... [--evidence TEXT] [--reopen-when TEXT] [--supersedes REF] [--tags TAG]... [--bundle BUNDLE] [--by agent|user] [--verified]`
  `decisions/<topic>/<slug>.md` を作成し（既定は `--by agent`・未確認、`--verified` 指定時のみ人間確認済み）、`--depends` をバンドルルートパスへ正規化し、`log.md` と `index.md` を更新します。`--supersedes` 指定時は旧ファイルを `status: deprecated`＋`superseded_by` へ非破壊更新し、依存中の有効記録を警告します。
- `labmemo record reject <project> <proposal> <reason> [--title TITLE] [--quote QUOTE] [--reopen-when TEXT] [--tags TAG]... [--bundle BUNDLE] [--verified]`
  `decisions/rejected/<slug>.md` を作成します。
- `labmemo record rule <project|common> <text> [--label LABEL] [--quote QUOTE] [--topic TOPIC] [--bundle BUNDLE] [--verified]`
  `projects/<project>/rules/constraints.md`（共通はルート `rules/<topic>.md`）へ不変制約を 1 行追記します。
- `labmemo record incident <project|common> <title> <what> [--cause TEXT] [--resolution TEXT] [--on PATTERN]... [--rule TEXT] [--error SUBSTR] [--tags TAG]... [--bundle BUNDLE]`
  `incidents/<slug>.md` を作成します。
- `labmemo record note <project|common> <title> <summary> [--details TEXT] [--topic TOPIC] [--tags TAG]... [--bundle BUNDLE]`
  横断ノウハウ（ルート `notes/`）またはプロジェクト固有の手順メモ（`projects/<project>/notes/`）を作成します。
- `labmemo record log <project|common> <kind> <summary> [--date YYYY-MM-DD] [--bundle BUNDLE]`
  `log.md` に最新順で 1 行追記します。
- `labmemo record conflict <project|common> <title> <summary> --ours TEXT --theirs TEXT [--target PATH] [--tags TAG]... [--bundle BUNDLE]`
  ユーザー同士の合意が必要な意味的衝突（`type: Conflict`・`status: draft`）を `conflicts/<slug>.md` に記録し、双方のプロジェクトセッションへ自動通知できるようにします。
- `labmemo record resolve <project|common> <ref> <resolution> [--merged-into REF] [--bundle BUNDLE]`
  合意とマージ後に衝突記録を `status: deprecated`（任意で `superseded_by` 付き）へ更新します。
- `labmemo record retract <project|common> <ref> <reason> [--bundle BUNDLE]`
  ファイルを消さずに `status: deprecated` と撤回理由を付与します。
- `labmemo verify <ref> [--by NAME] [--project P] [--bundle B]`
  任意の概念ファイルの `verified` リストへ人間確認済み（`{by: human:<user>, at: ...}`）を追記します。

### 想起（Recall・Pull 主体）
- `labmemo map` — 登録バンドル・プロジェクト・件数（未解決衝突がある場合はその件数も）・作業ディレクトリ対応を一覧表示。
- `labmemo status [project]` — `projects/<name>/index.md`・未解決衝突（ある場合）・`rules/constraints.md` 本文・直近 `log.md` 5 件を表示。
- `labmemo search <query> [--project P] [--bundle B] [--type T]... [--include-deprecated] [--no-logs] [--limit N]` — 全バンドルの概念・本棚 `pages.txt`・`log.md` を SQLite FTS5 で横断検索し、2 行の段階的開示形式で返却。
- `labmemo show <ref>` — 全文・信頼状態・参照先・被参照を表示。`log.md` 検索結果の `<path>:<line>` 指定にも対応。
- `labmemo for-path <path> [--error TEXT] [--project P] [--bundle B]` — 指定パスまたはエラー文字列に一致する有効な失敗防止規則を表示。

### 本棚（Bookshelf）
- `labmemo shelf add [file] [--doi DOI] --topic TOPIC [--type TYPE] [--title TITLE] [--summary TEXT] [--relevance TEXT] [--caveats TEXT] [--citations TEXT] [--slug SLUG] [--tags TAG]... [--external-only] [--verified] [--bundle B]`
  `.pptx`・`.docx`・`.xlsx`・`.html`・`.md`・`.pdf`（任意 `pypdf`）から本文を抽出して `<slug>/pages.txt` と `bookshelf/<topic>/<slug>.md` を作成します。既定区分は `paper`・`thesis`・`slides`・`poster`・`document`・`form`、任意の小文字区分名も利用可能です。
- `labmemo shelf search <query> [--topic TOPIC] [--type T]... [--bundle B] [--limit N]` — 本棚の要約と頁番号付き抽出本文を検索。
- `labmemo shelf verify <ref> [--by NAME] [--bundle B]` — 原本確認後に本棚項目の `verified` リストへ確認記録を追記。

### 検査・移行・hook
- `labmemo check [--bundle B] [--reindex] [--tidy [--apply]] [--max-topic-files N]` — OKF v0.3 準拠・ルート `okf_version`・相対リンクと `sources`・失効前提への依存・1 話題 20 件超フォルダを検査し、SQLite キャッシュを更新（`--reindex` 時は全件再構築）。`--tidy` で前月以前の `log.md` を `log/YYYY-MM.md` へ退避（既定は事前表示、`--apply` で実行）。
- `labmemo migrate <old_root> [--to DIR] [--project NAME] [--bookshelf DIR] [--knowledge DIR] [--copy-assets] [--language en|ja] [--register] [--force] [--dry-run]` — 旧形式（`AGENTS.md`・`DECISIONS.md`・`LOG.md`・`bookshelf`・`knowledge`）を読み取り専用で OKF v0.3 バンドルへ変換（既存プロジェクトがある場合は `--force` なしで上書きを拒否）。
- `labmemo hook <start|prompt|pretool|posttool|claude|codex|agy> [--format plain|claude|codex|agy] [--cwd DIR]` — 読み取り専用の極小 hook を実行（有効イベントでは常に終了コード 0、不正なイベントやフラグでは拒否コード 2 を避けて 1 で終了）。

## 2. OKF v0.3 スキーマと拡張 6 キー

OKF v0.3 標準フィールド：`okf_version`（ルート `index.md` のみ）、`type`（概念ファイル必須）、`title`、`description`、`resource`、`tags`、`status`（`draft` | `stable` | `deprecated`）、`superseded_by`、`stale_after`、`generated`、`verified`、`sources`。

labmemo 拡張キー（6 種・すべて任意。`record retract` 実行時は `x-labmemo-retracted-reason` も自動付与）：

| キー | 対象 `type` | 用途 |
|---|---|---|
| `x-labmemo-quote` | `Decision`, `Rejected` | ユーザー発言の原文（`record rule` の引用は `constraints.md` 本文へ記載） |
| `x-labmemo-depends` | `Decision` | 前提とする概念へのバンドルルート `/...` パス |
| `x-labmemo-reopen-when` | `Decision`, `Rejected` | 決定・却下を見直す条件 |
| `x-labmemo-on` | `Incident` | `pretool` 警告の対象ファイル・glob パターン |
| `x-labmemo-rule` | `Incident` | hook が出力する 1 行の再発防止規則 |
| `x-labmemo-error` | `Incident` | `posttool` がエラー出力と照合する文字列 |

## 3. 極小 hook の出力上限と標準入力 JSON

| イベント | 標準出力に出す内容 | 上限 |
|---|---|---|
| `start`（通常開始・プロジェクト配下） | カレントプロジェクトの概要（`index.md` 要約）・未解決衝突（ある場合）・`rules/constraints.md`＋共通 `rules/*.md`・生成済み `index.md` のみを読む O(1) OKF Level 1 目次（決定トピック見出しと件数・却下件数・ノート題名・失敗記録件数） | `2,200` 字 |
| `start`（通常開始・親 dir 等） | 全バンドルの未解決衝突（ある場合）＋共通制約＋登録プロジェクト全件一覧（名前・別名・1 行目的）＋共通ノートと本棚トピック目次 | `2,500` 字 |
| `start`（圧縮後 `compact`） | 対象またはセッション内で提示済みのプロジェクト情報＋圧縮前のユーザー発言原文（1,600 字以内） | `4,000` 字 |
| `prompt` | 通常は `0` 字（圧縮後復元用に機密マスク済み発言を 1 件 500 字・直近 40 件までローカル状態へ保存）。未提示のプロジェクト名または別名が発言に出たセッション初回のみ、そのプロジェクトの概要・制約・Level 1 目次を 1 回出力 | `0` / `2,200` 字 |
| `pretool` | 編集対象 `file_path` / `path` / `apply_patch` パッチ先パスに一致する失敗規則最大 3 件をセッション内初回 1 回のみ出力（シェル解析なし・拒否なし） | `500` 字 |
| `posttool` | ツールエラー出力に一致する失敗規則最大 2 件 | `400` 字 |

`labmemo hook` の標準入力 JSON とクライアント別出力形式：
- `claude`・`codex` は `hook_event_name` または `event`（`SessionStart`・`UserPromptSubmit`・`PreToolUse`・`PostToolUse`・`PostToolUseFailure`）でイベントを振り分け、`{"hookSpecificOutput": {"hookEventName": ..., "additionalContext": ...}}` JSON で返します。
- `agy` は Antigravity の camelCase 入力（`hookEventName`：`SessionStart`・`PreInvocation`・`PreToolUse`・`PostToolUse`、`conversationId`・`rootConversationId`・`cwd`・`transcriptPath`・`lastUserInput`・`invocationNum`・`toolCall: {name, args}`・`result`）を解釈し、`PreToolUse`・`PostToolUse` の警告を次回 `PreInvocation` 用にキュー保存して `transcriptPath` の `CHECKPOINT` から圧縮を検出し、`{"injectSteps": [{"systemMessage": {"systemMessage": ...}}]}` JSON で返します。
- `start`：`cwd`、`source` または `reason`（`compact` のとき保存済み発言を復元）、`session_id`（未指定時は `cwd` のハッシュを使用）。
- `prompt`：`cwd`、`session_id`、`prompt`（または `user_prompt`・`message`・`lastUserInput`）。
- `pretool`：`cwd`、`tool_name`（明示された非編集ツールは無視）、`tool_input.{file_path|path|target_file|TargetFile|Path|FilePath|notebook_path|AbsolutePath}`、または `apply_patch` のファイル見出し（`*** Update File:`・`*** Add File:`・`*** Delete File:`・`*** Move to:`）。
- `posttool`：`cwd`、`error`・`stderr`・`tool_response.{exit_code,is_error,error,stderr,output,stdout}`（または `result`）。

## 4. 設定ファイルと環境変数

設定ファイル：`~/.config/labmemo/config.json`（JSON キー：`language`, `user`, `bundles`, `projects`、任意で `cache_dir`, `state_dir`）。

| 環境変数 | 効果 |
|---|---|
| `LABMEMO_HOME` / `LABMEMO_BUNDLE` | 既定バンドル `~/.labmemo/` の保存先を変更 |
| `LABMEMO_CONFIG` | 設定 JSON ファイルのパスを変更 |
| `LABMEMO_CACHE_DIR` | 使い捨てローカル SQLite キャッシュの保存先を変更 |
| `LABMEMO_STATE_DIR` | hook の発言履歴保存先を変更 |
| `LABMEMO_USER` | `verified: human:<user>` に使うユーザー名を変更（`config.json` より優先） |
| `LABMEMO_PYTHON` | プラグイン起動スクリプト `bin/labmemo` が使う Python 3.11+ のパスを指定 |
