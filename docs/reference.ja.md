# labmemo 参照資料

[English](reference.md) | 日本語

## 1. CLI コマンド（5 群）

`hook` を除くすべてのコマンドは `--json` による機械可読出力に対応します。

### 初期化・構成
- `labmemo setup [--client claude|codex|agy|all]... [--dir DIR] [--language en|ja] [--home DIR] [--hook-command CMD] [--no-init] [--no-skill] [--no-hook] [--no-prompt] [--copy-skill] [--dry-run]`
  バンドル初期化（既定 `~/.labmemo/`）・同梱 `SKILL.md` の配置・軽量 hook 設定・クライアント常時ルール（`~/.claude/CLAUDE.md`・`~/.codex/AGENTS.md`・`~/.gemini/config/AGENTS.md`）への `<!-- labmemo:start -->` … `<!-- labmemo:end -->` 追記を一括かつ冪等に実行します。`--client` 省略時は導入済みクライアントを自動検出します（未検出時は全 3 クライアント）。
- `labmemo init [DIR] [--name NAME] [--title TITLE] [--description DESC] [--language en|ja] [--no-register]`
  OKF v0.3 バンドルを作成します（既定 `~/.labmemo/`、`.gitignore` と `.gitattributes` を自動生成）。`--no-register` を付けると `~/.config/labmemo/config.json` への自動登録を省きます（共有バンドル作成後に `bundle add` で登録する場合に便利）。
- `labmemo skill-path`
  同梱 `SKILL.md` のインストール先パスを出力します。
- `labmemo project add <name> [--dir PATH] [--alias ALIAS]... [--purpose TEXT] [--bundle BUNDLE]`
  `projects/<name>/`（`index.md`・`rules/constraints.md`・`decisions/`・`incidents/`・`log.md`）を作成し、作業ディレクトリを `~/.config/labmemo/config.json` に紐づけます。対象プロジェクトが既存の場合は、`--dir`・`--alias` を省略すると既存の値を保ちつつローカルの紐づけのみ更新します（`--readonly` バンドルでも動作）。
- `labmemo project list` / `labmemo project remove <name> [--bundle BUNDLE]`
  プロジェクト登録の一覧・解除（Markdown ファイルは削除しません）。
- `labmemo bundle add <path> [--name NAME] [--readonly]` / `labmemo bundle list` / `labmemo bundle remove <name>`
  共有リポジトリなど追加の OKF v0.3 バンドルを登録・一覧・解除します。既存パスへ `bundle add` を再実行すると登録名と `--readonly` フラグが上書きされます。

複数バンドルに同名プロジェクトがある場合は、`--bundle BUNDLE`（プロジェクト名に `/` を使えない `project add` では必須）または `<bundle>/<project>`（`status` 等。例：`chem-lab/catalyst-study`）で指定します。`--bundle` を省略した `common`・`shelf add`・`verify` は、作業ディレクトリのバンドル、なければ既定バンドルを対象にします。`<ref>` は絶対パス・バンドル相対パス・一意なファイル名（拡張子なし）を受け付けます（`<bundle>:<id>` は `show` と `verify` のみ対応）。

### 記録（Record）
- `labmemo record decide <project> <decision> [quote] [--quote QUOTE] [--topic TOPIC] [--title TITLE] [--slug SLUG] [--description DESC] [--depends REF]... [--evidence TEXT] [--reopen-when TEXT] [--supersedes REF] [--tags TAG]... [--bundle BUNDLE] [--verified]`
  `decisions/<topic>/<slug>.md` を作成し（既定は `unverified`、`--verified` 指定時は発言・回答引用 `--quote` または根拠 `--evidence` が必須で `verified`。根拠は過去の決定の引用も可だが可能な限り一次資料を優先）、`--depends` をバンドルルートパスへ正規化し、`log.md` と `index.md` を更新します。ユーザー発言の原文は位置引数または `--quote` のいずれでも指定できます。`--supersedes` 指定時は旧ファイルを `status: deprecated`＋`superseded_by` へ非破壊更新し、その決定を前提とする有効な記録を警告します。
- `labmemo record reject <project> <proposal> <reason> [--title TITLE] [--slug SLUG] [--quote QUOTE] [--reopen-when TEXT] [--tags TAG]... [--bundle BUNDLE] [--verified]`
  `decisions/rejected/<slug>.md` を作成します。
- `labmemo record rule <project|common> <text> [--label LABEL] [--quote QUOTE] [--topic TOPIC] [--bundle BUNDLE] [--verified]`
  `projects/<project>/rules/constraints.md`（共通はルート `rules/<topic>.md`）へ常に守る制約を 1 行追記します（`--verified` 指定時は `--quote` 必須）。確認状態は箇条書き（行）単位で保持され、未確認の行のみ `[unverified]` が付きます（`labmemo verify` を実行するとファイル内の全行が確認済みになります）。
- `labmemo record incident <project|common> <title> <what> [--slug SLUG] [--cause TEXT] [--resolution TEXT] [--on PATTERN]... [--rule TEXT] [--error SUBSTR] [--tags TAG]... [--bundle BUNDLE]`
  パスやエラー文字列で警告する再発防止規則付きの失敗記録 `incidents/<slug>.md` を作成します。
- `labmemo record note <project|common> <title> <summary> [--slug SLUG] [--details TEXT] [--quote QUOTE] [--topic TOPIC] [--tags TAG]... [--bundle BUNDLE] [--verified]`
  `common` 指定時は横断ノウハウのノートをルート `notes/`（`--topic` 指定時は `notes/<topic>/`）に、プロジェクト指定時は計画・手順・作業や試行のまとめ・分析結果のまとめを `projects/<project>/notes/`（`--topic` 指定時は `projects/<project>/notes/<topic>/`）に作成します（`--verified` 指定時は `--details` または `--quote` 必須）。
- `labmemo record log <project|common> <kind> <summary> [--date YYYY-MM-DD] [--bundle BUNDLE]`
  `log.md` に最新順で 1 行追記します。
- `labmemo record conflict <project|common> <title> <summary> --ours TEXT --theirs TEXT [--slug SLUG] [--target PATH] [--tags TAG]... [--bundle BUNDLE]`
  ユーザー同士の合意が必要な意味的衝突（`type: Conflict`・`status: draft`）を `conflicts/<slug>.md` に記録し、双方のプロジェクトセッション（`common` は親ディレクトリ開始・`map`・`check`）へ自動通知できるようにします。
- `labmemo record resolve <project|common> <ref> <resolution> [--merged-into REF] [--bundle BUNDLE]`
  合意とマージ後に衝突記録を `status: deprecated`（任意で `superseded_by` 付き）へ更新します。
- `labmemo record retract <project|common> <ref> <reason> [--bundle BUNDLE]`
  ファイルを消さずに `status: deprecated` と撤回理由（`x-labmemo-retracted-reason`）を付与します。
- `labmemo verify <ref> [--quote QUOTE] [--evidence EVIDENCE] [--project P] [--bundle B]`
  対話または一次資料で確認された概念ファイルの `verified` リストへ確認エントリ（`by: agent/labmemo`）を追記し、`trust_tier` を `verified` に更新します（ファイル内に既存の根拠・引用があるか、`--quote` / `--evidence` で根拠を追記することが必須）。

### 想起（Recall・Pull 主体）
- `labmemo map` — 登録バンドル・プロジェクト・件数（未解決衝突がある場合はその件数も）・作業ディレクトリ対応を一覧表示。
- `labmemo status [project]` — `projects/<name>/index.md`・未解決衝突（ある場合）・`rules/constraints.md` 本文・直近 `log.md` 5 件を表示。
- `labmemo search <query> [--project P] [--bundle B] [--type T]... [--include-deprecated] [--no-logs] [--limit N]` — 全バンドルの記録（`--type`：`Decision`・`Rejected`・`Rule`・`Incident`・`Note`・`Conflict`・本棚区分）・ページ単位索引の本棚 `pages.txt`（`#pN`）・`log.md` をローカル語彙索引（SQLite FTS5：英単語＋日本語 2 文字分割、単語出現頻度 TF を反映した BM25 順位。日英や同義語はクエリに並記して検索）で横断検索し、1 件 2 行の要約で表示（全文は `show`）。DOI を含む検索では `doi` エッジの完全一致を最優先します（DOI 単体クエリで完全一致があれば FTS5 の分割ノイズを除外）。`--project` 指定時は共通の記録と本棚本文を、`--type` 指定時は `log.md` を対象から外します。
- `labmemo show <ref>` — 全文・信頼状態・参照先・被参照を表示。`log.md` 検索結果の `<path>:<line>` 指定にも対応。
- `labmemo for-path <path> [--error TEXT] [--project P] [--bundle B]` — 指定パスまたはエラー文字列に一致する有効な再発防止規則を表示。

### 本棚（Bookshelf）
- `labmemo shelf add [file] [--doi DOI] --topic TOPIC [--type TYPE] [--title TITLE] [--summary TEXT] [--relevance TEXT] [--caveats TEXT] [--citations TEXT] [--slug SLUG] [--tags TAG]... [--external-only] [--no-pages] [--verified] [--bundle B]`
  `bookshelf/<topic>/<slug>.md` を作成し、`.pptx`・`.docx`・`.xlsx`・`.html`・`.htm`・`.md`・`.txt`・`.pdf`（任意 `pypdf`）から本文を抽出できた場合は `bookshelf/<topic>/<slug>/pages.txt` に保存してページ単位で全文索引化します（`--no-pages` 指定時は `pages.txt` を保存せず要約とメタデータのみ記録。`--verified` 指定時は `file` または `--doi` が必須。論文中の例示文字列への誤検知を避けるため秘密情報検査はメタデータと要約のみ対象）。原本は既定でバンドルへコピーします（共有 Git バンドルで論文 PDF や機密・大容量資料をコピーしない場合は `--external-only`、抽出本文も共有 Git に入れない場合は `--external-only --no-pages` を指定）。既定の `--type` は `document`（標準区分は `document`・`form`・`slides`・`paper`・`thesis`・`poster`、32 文字以内の任意の小文字区分名も利用可能）。
- `labmemo shelf search <query> [--topic TOPIC] [--type T]... [--bundle B] [--limit N]` — 本棚の要約とページ番号付き抽出本文を検索。
- `labmemo shelf verify <ref> [--doi DOI] [--bundle B]` — 原本確認後に本棚項目の `verified` リストへ確認記録（`by: agent/labmemo`）を追記（`resource`・`sources`/DOI・`pages.txt` のいずれかが記録済みであるか、`--doi DOI` の指定が必須）。

### 検査・hook
- `labmemo check [--bundle B] [--project P] [--quiet-warnings] [--reindex] [--tidy [--apply]] [--max-topic-files N]` — OKF v0.3 準拠・ルート `okf_version`・相対リンクと `sources`・`deprecated` になった前提への依存・20 件超の `decisions/` フォルダ・10,000 字超の `projects/<name>/index.md`（8,000 字以内に整理するよう警告）を検査し、SQLite キャッシュを更新します。終了コード 1 になるのは ERROR があるときのみ（警告・廃止済み前提・未解決衝突のみでは 0）。`--project`（`-p`）で単一プロジェクトのみを検査・`--reindex`・`--tidy` でき、`--quiet-warnings`（`-q`）で個別 `WARN:` 行を抑止して要約件数だけ表示します。`--reindex` 時は書き込み可能バンドルの `index.md` 一覧・件数を再生成したうえで SQLite キャッシュを再構築します。`--tidy` で前月以前の `log.md` を `log/YYYY-MM.md` へ退避します（既定は事前表示、`--apply` で実行）。
- `labmemo hook <start|prompt|pretool|posttool|claude|codex|agy> [--format plain|claude|codex|agy] [--cwd DIR]` — 最小限の hook を実行します（バンドルは変更せず、有効イベントでは予期せぬ例外時も標準出力・標準エラー出力を汚さず `<state_dir>/hook-errors.log` に上限 64 KiB で記録して終了コード 0、不正なイベントやフラグでは拒否コード 2 を避けて 1 で終了）。

## 2. OKF v0.3 スキーマと拡張キー

OKF v0.3 標準フィールド：`okf_version`（ルート `index.md` のみ）、`type`（記録ファイル必須）、`title`、`description`、`resource`、`tags`、`status`（`draft` | `stable` | `deprecated`）、`superseded_by`、`stale_after`、`generated`、`verified`、`sources`。

labmemo 拡張キー（任意指定 6 種と、`record retract`・`record resolve` 実行時に自動付与される `x-labmemo-retracted-reason`、箇条書き `Rule` ファイルに自動付与される `x-labmemo-bullet-trust` の 2 種）：

| キー | 対象 `type` | 用途 |
|---|---|---|
| `x-labmemo-quote` | `Decision`, `Rejected` | ユーザー発言の原文（`record rule` の引用は `constraints.md` 本文へ記載） |
| `x-labmemo-depends` | `Decision` | 前提とする概念へのバンドルルート `/...` パス |
| `x-labmemo-reopen-when` | `Decision`, `Rejected` | 決定・却下を見直す条件 |
| `x-labmemo-on` | `Incident` | `pretool` 警告の対象ファイル・glob パターン |
| `x-labmemo-rule` | `Incident` | hook が出力する 1 行の再発防止規則 |
| `x-labmemo-error` | `Incident` | `posttool` がエラー出力と照合する文字列 |

## 3. 最小限の hook の仕様と標準入力 JSON

hook は登録済み・明示指定のバンドル（`config.json`・`LABMEMO_HOME`/`LABMEMO_BUNDLE`・既定の `~/.labmemo/`）のみを読み込み、未登録の作業ツリー内 `.labmemo/` は自動読み込みしません。未確認の制約・失敗防止ルールには `[unverified]` / `(unverified)` を付与します。共有バンドルでは、ローカルの `config.json` に紐づけた担当プロジェクトのみを自動一覧・言及照合の対象とします（個人バンドル内のプロジェクトは全件対象）。出力順は「未解決衝突 → 制約 → 目次 → 概要」とし、10,000 字以下は文字数制限なしで全文出力、10,000 字を超えた場合のみ衝突・制約・目次を優先して行単位で 8,000 字以内に調整し末尾に `labmemo status` 案内を添えます。ユーザーの発言本文はローカル状態に保存しません。

| イベント | 出力するコンテキスト内容 | 抑止・上限 |
|---|---|---|
| `start`（`startup`・`resume`・`clear`・プロジェクト配下） | 未解決衝突（ある場合）・固有 `rules/*.md`＋共通 `rules/*.md`・生成済み `index.md` から読むフォルダ目次（トピック別の有効決定件数・却下件数・ノート題名・失敗記録件数）・`projects/<名>/index.md` の手書き節（`## 目次` / `## Contents` を除く） | 10,000 字以下は全文出力（超過時のみ 8,000 字以内に調整）・既出状態を初期化 |
| `start`（`startup`・`resume`・`clear`・親 dir 等） | 共通分と対象プロジェクト分の未解決衝突＋共通 `rules/*.md`＋共通ノートと本棚のトピック別目次＋対象プロジェクト一覧（名前・別名・1 文目的） | 10,000 字以下は全文出力（超過時のみ 8,000 字以内に調整）・既出状態を初期化 |
| `start`（圧縮後 `compact`） | 対象プロジェクトの文脈（親 dir 起動時は共有文脈＋セッション内で提示済みの全プロジェクト文脈） | 10,000 字以下は全文復元（超過時のみ全制約・目次を優先して 8,000 字以内に調整）・失敗防止ルールの既出状態をリセット |
| `prompt` | 通常は `0` 字。未提示の対象プロジェクト名または別名が発言に出た初回のみ（コードブロック、空白・パス・フラグを含むインラインコード、URL、ファイルパス、`labmemo <サブコマンド>` 呼び出しは除外）、未解決衝突（ある場合）・固有制約・フォルダ目次・概要を出力 | 通常 `0` 字・初回言及時は 1 プロジェクト 1 セッション 1 回出力（10,000 字超時は 8,000 字以内に調整） |
| `pretool` | 編集対象 `file_path` / `path` / `apply_patch` パッチ先パスに一致するすべての再発防止規則を出力（シェル解析なし・拒否なし） | 10,000 字以下は全文出力（超過時のみ 8,000 字以内に調整）・同じ失敗記録の警告は 1 セッション 1 回まで（圧縮でリセット） |
| `posttool` | ツールエラー出力に一致するすべての再発防止規則を出力（Claude Code の `PostToolUseFailure`、Codex CLI の `Bash` 対象 `PostToolUse`、Antigravity の `PostToolUse`） | 10,000 字以下は全文出力（超過時のみ 8,000 字以内に調整）・同一呼び出し内で重複除去 |

`labmemo hook` の標準入力 JSON とクライアント別出力形式：
- `claude`・`codex` は `hook_event_name` または `event`（`SessionStart`・`UserPromptSubmit`・`PreToolUse`、Claude は `PostToolUseFailure`、Codex は `PostToolUse`）でイベントを振り分け、入力イベント名に合わせた `{"hookSpecificOutput": {"hookEventName": ..., "additionalContext": ...}}` JSON で返します。
- `agy` は Antigravity の camelCase 入力（`hookEventName`：`SessionStart`・`PreInvocation`・`PreToolUse`・`PostToolUse`、`conversationId`・`rootConversationId`・`cwd`・`transcriptPath`・`lastUserInput`・`invocationNum`・`toolCall: {name, args}`・`result`）を解釈し、`PreToolUse`・`PostToolUse` の警告を次回 `PreInvocation` 用にキュー保存して `transcriptPath` の `CHECKPOINT` から圧縮を検出し、サブエージェント（`conversationId != rootConversationId`）では開始時・プロジェクト言及時・圧縮時の自動注入を抑止してそのサブエージェント自身の `PreToolUse`・`PostToolUse` 警告のみを配信し、`{"injectSteps": [{"systemMessage": {"systemMessage": ...}}]}` JSON で返します。
- `start`：`cwd`、`source` または `reason`（`compact` のときセッション内で提示済みのプロジェクト文脈を復元）、`session_id`（未指定時は `cwd` のハッシュを使用）。
- `prompt`：`cwd`、`session_id`、`prompt`（または `user_prompt`・`message`・`lastUserInput`）。
- `pretool`：`cwd`、`tool_name`（明示された非編集ツールは無視）、`tool_input.{file_path|path|target_file|TargetFile|Path|FilePath|notebook_path|AbsolutePath}`、または `apply_patch` のファイル見出し（`*** Update File:`・`*** Add File:`・`*** Delete File:`・`*** Move to:`）。
- `posttool`：`cwd`、`error`・`stderr`・`tool_response`（文字列または `{exit_code,is_error,error,stderr,output,stdout}`、`result` も対応）。

## 4. 設定ファイルと環境変数

設定ファイル：`~/.config/labmemo/config.json`（JSON キー：`language`, `user`, `bundles`, `projects`、任意で `cache_dir`, `state_dir`）。

| 環境変数 | 効果 |
|---|---|
| `LABMEMO_HOME` / `LABMEMO_BUNDLE` | 既定バンドル `~/.labmemo/` の保存先を変更 |
| `LABMEMO_CONFIG` | 設定 JSON ファイルのパスを変更（既定：`$XDG_CONFIG_HOME/labmemo/config.json` または `~/.config/labmemo/config.json`） |
| `LABMEMO_CACHE_DIR` | 使い捨てローカル SQLite キャッシュの保存先を変更（既定：`<tmp>/labmemo-okf-<uid>`、非 symlink・実行ユーザー所有・権限 `0700` を検証） |
| `LABMEMO_STATE_DIR` | hook のセッション既出管理状態および例外診断ログ（`hook-errors.log`、最大 64 KiB）の保存先を変更（既定：`$XDG_STATE_HOME/labmemo` または `~/.local/state/labmemo`） |
| `LABMEMO_USER` | `config.json` のユーザー名および移行（`migrate`）記録の名義を変更（`config.json` より優先） |
| `LABMEMO_PYTHON` | プラグイン起動スクリプト `bin/labmemo` が使う Python 3.11+ のパスを指定 |
| `LABMEMO_LOCK_TIMEOUT` | バンドル書き込みロック取得の最大待機秒数（既定：`30`） |
| `LABMEMO_LOCK_STALE_SECONDS` | 別ホスト所有の古いロックディレクトリを自動回収するまでの経過秒数（既定：`300`） |
