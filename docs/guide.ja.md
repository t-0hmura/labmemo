# labmemo ガイド

[English](guide.md) | 日本語

## 1. クイックスタート（個人）

最短の導入方法は、Claude Code・Codex CLI・Antigravity（`agy`）から GitHub URL を指定してエージェントにセットアップを依頼することです。

> `https://github.com/t-0hmura/labmemo` を `docs/guide.ja.md` に沿って導入して。このクライアント向けに `SKILL.md` の配置と軽量 hook（第 5 節）を設定し、`~/.labmemo/` を初期化して、現在のプロジェクトを登録して。

すでに進めている研究テーマの過去資料（変更履歴・コメント付きの DOCX・PPTX や論文・議事録）と、Claude・Codex・Gemini のセッションログも同時に並列移行する場合は、次の指示を使います。

> `https://github.com/t-0hmura/labmemo` を使用したエージェントの運用を開始したい。このクライアント向けに `labmemo` を導入したうえで、`<資料フォルダや DOCX・PPTX のパス>` などの資料と、Claude・Codex・Gemini のセッションログを並列に分析して `labmemo` に移行しておいて。

元のファイルは変更せず、取り込んだ記録は未確認（`generated` のみ）で保存されるため、チームへ共有する前に内容と機密の有無を確認してください。

手動でコマンドを実行する場合は次のとおりです。

```bash
pip install "labmemo[pdf]"
labmemo init --language ja
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "触媒反応の速度解析"
labmemo record rule catalyst-study "分光測定の生 CSV ファイルは上書きせず、加工結果は derived/ に保存する" --label "生データ保護" --verified
labmemo record decide catalyst-study \
  "反応速度の測定はエタノールではなく 298 K の水溶媒で行う。" \
  --quote "反応速度の測定は 298 K の水溶媒で統一して" \
  --topic conditions --slug water-298k --title "298 K 水溶媒での測定" --verified
labmemo status catalyst-study
labmemo search "298 K 水溶媒"
labmemo check
```

既定では `~/.labmemo/` にバンドルを作成します。環境変数 `LABMEMO_HOME` または `labmemo init DIR` で任意のフォルダや Git リポジトリを指定できます。`labmemo record decide` の発言原文は `--quote` または第 3 位置引数のいずれでも渡せます。日本語など非 ASCII のタイトルを記録するときは、短い英字 `--slug` を指定するとファイル名が整理しやすくなります（`decide`・`reject`・`incident`・`note`・`conflict`・`shelf add` 共通）。

### エージェントへのスキル登録

`pip install` で同梱される `SKILL.md` のパスは `labmemo skill-path` で取得できます。利用するエージェントのスキルフォルダへリンクを貼るか、リポジトリ同梱の `.claude-plugin/`・`.codex-plugin/` をプラグインとして導入します。

```bash
# Claude Code（Linux / macOS）
mkdir -p ~/.claude/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md

# Codex CLI（Linux / macOS）
mkdir -p ~/.agents/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.agents/skills/labmemo/SKILL.md

# Antigravity (agy) — 利用環境のスキルフォルダへリンク
mkdir -p ~/.gemini/config/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.gemini/config/skills/labmemo/SKILL.md
```

Windows（PowerShell）では、対応フォルダへ `SKILL.md` をコピーして配置します（例：`New-Item -ItemType Directory -Force "$HOME\.claude\skills\labmemo"; Copy-Item (labmemo skill-path) "$HOME\.claude\skills\labmemo\SKILL.md"`。Codex CLI は `.agents\skills\labmemo`、Antigravity は `.gemini\config\skills\labmemo`）。

リポジトリ同梱の POSIX 向けプラグイン起動スクリプト（`bin/labmemo`）を使う場合、`PATH` 上の `python3`・`python3.11`〜`python3.15` のいずれも 3.11 以上かつ `PyYAML` 導入済みでないときは、環境変数 `LABMEMO_PYTHON` に実行環境を指定します。Windows では `pip install "labmemo[pdf]"` で導入し、`labmemo` コマンドを直接呼び出します。

スキルを登録したら、続けて [第 5 節（最小限の hook 設定）](#5-最小限の-hook-設定) に従い、利用クライアントへ `labmemo` の軽量 hook を設定します（Claude Code・Codex プラグイン導入時は同梱の hook が自動で有効になります）。

## 2. チーム共有とアクセス範囲

研究室や少人数の研究チームでは、共有 Git リポジトリや共有ディレクトリに OKF v0.3 バンドルを置いて共有します。

```bash
# 管理者：共有 Git リポジトリ内にバンドルを作成してプロジェクトを登録
git init ~/shared/chem-lab-memory
labmemo init ~/shared/chem-lab-memory --title "chem-lab memory" --language ja --no-register
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab
labmemo project add team-proj --bundle chem-lab --purpose "チーム共有研究"
# リポジトリを push し、各メンバーが clone して使う

# 各メンバー（clone 後）：個人の ~/.labmemo/ に加えて共有バンドルを登録
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab
# この clone への直接記録を防ぐ場合は --readonly で登録（更新は書き込み可能な別 clone のブランチ・PR で行う）
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab --readonly

# 既存の共有プロジェクトへ自分の作業ディレクトリを紐づけ（ローカルの config.json のみ更新、--readonly でも動作）
labmemo project add team-proj --dir ~/work/team-proj --bundle chem-lab
```

`labmemo init` は Git 運用向けの `.gitignore` と `.gitattributes` を自動生成し、共有ファイルの権限は環境の `umask` に従います。個人の作業ディレクトリパスは各メンバーの `~/.config/labmemo/config.json` にだけ保存され、共有の `index.md` には書き込まれません。共有バンドルでは、自分の `config.json` に紐づけた担当プロジェクトのみが hook の自動提示対象となり（個人バンドル内のプロジェクトは全件対象）、他メンバーのプロジェクトは `labmemo map`・`labmemo search`・`labmemo status` から必要なときに参照できます。複数の PR をマージした後は `labmemo check --reindex` で各 `index.md` の一覧・件数とローカル SQLite キャッシュを再生成できます。

### 人間向けの閲覧・管理 UI（Obsidian など）

OKF バンドルはプレーン Markdown と標準的な Markdown リンクで構成されているため、記録の中身を人間が閲覧・管理したい場合は Obsidian などの Markdown ノートアプリで `~/.labmemo/` や共有バンドルをそのまま開けます。

### 共有バンドルの衝突の防ぎ方と解消手順

OKF v0.3 では決定・失敗記録・ノート・本棚要約が 1 件 1 ファイルに分かれるため、複数メンバーが別々の記録を追加するだけなら本文同士は衝突しにくい構造です。共有 Git バンドルでは、次の手順で衝突を安全に処理します。

1. **個人ごとにローカル commit、作業の区切りで push**：各自が作業中にローカルへ commit し、区切りごとに `git pull --rebase`（または `git pull`）→ `git push` で同期します。
2. **機械的に解決できる衝突と軽微な編集はエージェントが自動マージ**：
   - 自動生成されるフォルダの `index.md`（および `projects/<名>/index.md` 内の `## 目次` 節）：どちらか一方を採用してマージを続行した後に `labmemo check --reindex` を実行し、一覧と件数を再生成します。`projects/<名>/index.md` の手書き節（「目的と結論」「現在の状態」「残課題」「正本・関連リンク」）は片側を捨てず、双方の編集を統合します。
   - `log.md`：双方の行を残して統合し、新しい日付順に並んでいるか確認します（`.gitattributes` に `merge=union` を設定済み）。
   - 同じ記録の軽微な言い換え・誤字修正・リンク追記：双方の変更を統合し、`log.md` に 1 行記録します。
3. **ユーザー同士の合意が必要な意味的衝突（`conflicts/` による双方通知）**：
   - 同じ決定・制約・プロジェクト方針に対して相反する変更が起きた場合、どちらか一方を黙って上書きせず、合意まで対象ファイルは従来の版を保ちます。
   - 衝突を検出した側のエージェントが `conflicts/` に双方の案（`--ours`＝自分の案、`--theirs`＝相手の案。なお `git pull --rebase` 中は Git の ours/theirs が逆転する点に注意）を記録して共有バンドルへ反映（commit・push）します。
     ```bash
     labmemo record conflict team-proj "反応溶媒方針の衝突" \
       "反応溶媒の選定方針について相反する更新が発生" \
       --ours "298 K の水溶媒を使う" --theirs "310 K のエタノールを使う" \
       --slug solvent-choice-conflict \
       --target projects/team-proj/decisions/conditions/solvent.md
     ```
   - 相手側のエージェントも次回の `git pull` 後、最小限の hook を設定していればプロジェクトのセッション（開始時・プロジェクト名初出時）で自動的に通知します。hook 未設定時は `labmemo status`・`labmemo map`・`labmemo check` で確認できます。
   - ユーザー同士が合意したら対象ファイルをマージして `labmemo check --reindex` を実行し、`record conflict` が表示したパスを指定して解消を記録します。
     ```bash
     labmemo record resolve team-proj projects/team-proj/conflicts/solvent-choice-conflict.md \
       "298 K の水溶媒で合意" --merged-into projects/team-proj/decisions/conditions/solvent.md
     ```

`config.json` は閲覧制限ではありません。シェルを使えるエージェントは同じファイルシステム上のファイルを直接読め、手動の CLI 呼び出しは作業ツリー内のバンドルも自動検出するため、機密案件を外部モデルや他メンバーから隔離するには OS の権限・別アカウント・別マシンで分離します。一方、hook は `config.json` に登録されたバンドル（または明示環境変数・既定の `~/.labmemo/`）のみを読み込み、clone しただけの未登録リポジトリ内の `.labmemo/` を自動注入しません。

## 3. バンドル構造と中身の書き方

```text
~/.labmemo/
├── index.md                    # バンドル全体の地図（唯一フロントマターを持つ index.md）
├── log.md                      # 全体の時系列履歴（最新順、フロントマターなし）
├── rules/                      # 全プロジェクト共通の常に守る制約（話題別 1〜3 ファイル）
├── notes/                      # プロジェクト横断のノウハウ・ツールや計算機の知見
├── incidents/                  # 共通の再発防止メモ（失敗記録）
├── conflicts/                  # バンドル横断の意味的衝突（発生時のみ作成）
├── bookshelf/                  # 資料の要約・抽出本文（<topic>/<slug>.md + <slug>/pages.txt）
└── projects/
    └── <project>/
        ├── index.md            # 再開時に読む現状（30〜60 行、最新の内容に書き換える）
        ├── log.md              # プロジェクト履歴（前月以前は check --tidy --apply で退避）
        ├── rules/constraints.md # プロジェクト固有の常に守る制約（1 ファイルに箇条書き）
        ├── decisions/<topic>/  # 決定（置換済みは deprecated）と却下（rejected/）
        ├── incidents/          # パスまたはエラー一致で 1 行警告する失敗記録
        ├── conflicts/          # プロジェクト内の意味的衝突（発生時のみ作成）
        └── notes/              # プロジェクト固有の長い手順書（必要なときだけ作成）
```

### 記録漏れとコンテキスト汚染の両方を防ぐ運用

- `decisions/` は Pull 専用：決定本文は hook で自動注入されないため、迷ったら `decisions/` に記録します。複数案からの選択・手法やパラメータの固定・ユーザーの方針指定は必ず記録し、既存決定を置き換えるときは消さずに `--supersedes` で `status: deprecated`＋`superseded_by` を付けます（依存する有効レコードがある場合は自動で警告します）。1 話題が 20 件を超えたらサブフォルダへ分割します（`labmemo check` が通知します）。
- `log.md` も全文検索対象：その場限りの実行指示（「実行して」など）や軽微な操作ミスは `log.md` の 1 行（`labmemo record log`、または `* **Kind**: ...` 形式）に留めます。`labmemo search` は `log.md` も含めて横断検索するため情報が消えません。
- `projects/<name>/index.md` の編集規則：「目的と結論」「現在の状態」「残課題」「正本・関連リンク」は最新の内容へ直接書き換えます。`## 目次`（または `## Contents`）の節だけは `record`・`check --reindex` 時に自動更新されます（他の `##` 節は保持されます）。
- 未確認と人間確認済みの区別：OKF の `generated` と `verified` により、AI の下書きや原本未読の本棚項目は `unverified` として区別されます。記録コマンド（`decide`・`reject`・`rule`・`shelf add`）は既定で未確認（`record decide` は `--by agent`）として書き込み、人間が確認したときに `--verified` を付けるか、後から `labmemo verify <ref>`（本棚は `labmemo shelf verify <ref>`）で確定します。

## 4. 本棚の使い方

`labmemo shelf add` は、PDF（`labmemo[pdf]` の `pypdf`）・Office（PPTX・DOCX・XLSX。DOCX は本文テキストのみ抽出し、コメントや変更履歴の削除部分は対象外）・HTML・Markdown から検索用の抽出本文（`pages.txt`）を生成し、各資料を 4 節の要約 Markdown（要約・プロジェクトとの関わり・注意・特筆すべき点・使った数値・記述と出典）にまとめて `bookshelf/<topic>/<slug>.md` と各階層の `index.md` で整理します。

```bash
labmemo shelf add ~/papers/best2005.pdf --topic path-sampling --type paper \
  --title "Best & Hummer 2005" \
  --summary "遷移軌道上の確率 p(TP|r) による反応座標の評価手法。" \
  --doi 10.1073/pnas.0408098102
labmemo shelf search "transition path"
labmemo shelf verify bookshelf/path-sampling/best-hummer-2005.md
```

大きい PDF やスライドを Git に入れたくない場合は `--external-only` を付けると、原本をコピーせず 4 節の要約・抽出テキスト `pages.txt`・原本の場所（外部参照）を保存します。`--type grant`・`--type protocol` など任意の区分名や、`--topic catalyst-study/kinetics` のような入れ子トピック（3 階層まで）もそのまま使えます。

## 5. 最小限の hook 設定

標準導入では、セッション開始・圧縮・別プロジェクト言及・ファイル編集前・ツール失敗時に制約や失敗防止ルールを自動提示するため、利用クライアントへ以下の軽量 hook を設定します（hook を設定せず CLI だけで運用することも可能です）。venv や conda 環境へ導入していて通常シェルの `PATH` に `labmemo` が無い場合は、`"command"` に `which labmemo`（Windows は `where.exe labmemo`）の絶対パスを指定してください。

### 作動条件

hook はバンドル内のファイルを変更せず、コマンドや編集を拒否（ブロック）もしません。登録済みまたは明示指定されたバンドルだけを読み込み、未登録の作業ツリー内 `.labmemo/` は自動読み込みしません。バンドル内の記録（`index.md` の手書き節・制約・プロジェクト一覧の 1 文説明・フォルダ目次・未解決衝突・失敗防止ルール）は文字数制限や途中省略なしで全文出力し、圧縮前のユーザー発言控えのみ長文貼り付け保護の上限を設けています。`decisions/` の本文は自動注入せず、必要なときにエージェントが CLI で引き出します。未確認（`unverified`）の制約・失敗防止ルールは `[unverified]` / `(unverified)` を付けて確認済みと区別します。

| 契機 | 作動条件 | 自動提示される内容 | 抑止・備考 |
| --- | --- | --- | --- |
| セッション開始（`SessionStart`: `startup` / `clear` / `resume`） | バンドルが 1 件以上登録されているとき | 作業ディレクトリがプロジェクト内なら `projects/<名>/index.md` の手書き節（自動管理の `## 目次` 節を除く）・未解決衝突・固有 `rules/*.md` と共通 `rules/*.md` の両方・フォルダ目次（トピック別の決定件数・却下件数・ノート題名・失敗記録件数）。プロジェクト外（親ディレクトリ等）なら共通分と対象プロジェクト分の未解決衝突・共通制約・対象プロジェクト一覧（個人バンドル全件＋共有バンドルのうちローカル `config.json` に紐づけた担当分の名前・別名・1 文説明）・共有ノートの目次と本棚のトピック別目次 | 文字数切り詰めなしで全文出力。セッション内の既出状態を初期化。未確認の制約ファイルには `[unverified]` を付与 |
| 会話の圧縮後（`SessionStart`: `compact`、Antigravity は `CHECKPOINT` 検出時） | コンテキスト圧縮後の初回再開時 | プロジェクト内では対象プロジェクトの全文脈、親ディレクトリ起動時は共有文脈＋現セッションで提示済みの全プロジェクト文脈を全文復元し、続けてローカル状態へ保存した直近のユーザー発言（定型 7 種の秘密情報パターンに一致する文字列を `[REDACTED]` にマスク、システム通知は除外）を付与 | バンドル記録は全文復元。圧縮前の直近発言控えのみ合計最大 900 字（1 件最大 220 字）。発言はローカル端末に権限 `0600` で保存され、定型以外のパスワードや個人名はマスクされない |
| 別プロジェクトへの初回言及（`UserPromptSubmit`、Antigravity は `PreInvocation`） | ユーザー入力に、現セッションで未提示の対象プロジェクト名または別名（`aliases`）が含まれるとき（コードブロック、空白・パス・フラグを含むインラインコード、URL、ファイルパス、`labmemo <サブコマンド>` 呼び出しは照合から除外。共有バンドルはローカル `config.json` に紐づけた担当プロジェクトのみ照合） | 言及されたすべての新規プロジェクトについて、`index.md` 手書き節・未解決衝突通知（ある場合）・固有制約・フォルダ目次を全文出力 | 1 プロジェクトにつき 1 セッション 1 回全文出力（圧縮後は再復元、非該当ターンは `0` 字） |
| ファイル編集前（`PreToolUse`） | 編集系ツール（`Edit`/`Write`/`MultiEdit`/`NotebookEdit`/`apply_patch`/`edit_file`/`write_file` 等）の対象パスが、失敗記録の `x-labmemo-on` パターンに一致するとき | 一致するすべての `[labmemo incident] <ファイル名>: <防止ルール> (<絶対パス>)` を全文出力（未確認は `[labmemo incident (unverified)]`） | 同一の失敗記録は 1 セッションにつき 1 回限り（圧縮でリセット）。プロジェクト外のパスは共有失敗記録のみ照合 |
| ツール・コマンド失敗時（Claude Code は `PostToolUseFailure`、Codex CLI・Antigravity は `PostToolUse`） | 非 0 終了時の出力、エラー応答、または `Bash` 失敗出力が失敗記録の `x-labmemo-error` 文字列を含むとき（大文字小文字は区別しない。親ディレクトリ起動時は現セッションで提示済みのプロジェクトと共有失敗記録を照合） | 一致するすべての `[labmemo incident] <防止ルール> (<絶対パス>)` を全文出力（未確認は `[labmemo incident (unverified)]`） | 全文出力。Claude Code・Codex CLI（`Bash`）・Antigravity で動作 |

Antigravity（`agy`）では `PreToolUse` と `PostToolUse` の警告をキューへ溜め、直後の `PreInvocation` でまとめて配信します。サブエージェント会話（`conversationId != rootConversationId`）では開始時とプロジェクト言及時の自動注入を抑止し、そのサブエージェント自身の `PreToolUse`・`PostToolUse` 失敗防止ルールのみを配信します。

### Claude Code（`~/.claude/settings.json`）

Claude Code プラグインとして導入した場合は同梱の `hooks/hooks.json` が自動で読み込まれるため、二重登録を避けるため以下の手動設定は不要です。

```json
{
  "hooks": {
    "SessionStart": [{ "matcher": "startup|clear|compact|resume", "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }],
    "PreToolUse": [{ "matcher": "Edit|Write|MultiEdit|NotebookEdit", "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }],
    "PostToolUseFailure": [{ "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }]
  }
}
```

### Codex CLI（`~/.codex/hooks.json`）

`.codex-plugin/` 経由で導入した場合は同梱の `hooks/codex.json` が読み込まれます。`~/.codex/hooks.json` へ直接書く場合は、対応する 4 イベントに `labmemo hook codex` を指定します（`"additionalContextLimit": 0` により Codex 既定の 2,500 トークン上限による一時ファイル退避・省略を無効化し、全文を渡します）。

```json
{
  "hooks": {
    "SessionStart": [{ "matcher": "startup|clear|compact|resume", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }],
    "PreToolUse": [{ "matcher": "apply_patch|edit_file|write_file", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }],
    "PostToolUse": [{ "matcher": "Bash", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }]
  }
}
```

### Antigravity（`agy`、`~/.gemini/config/hooks.json`）

`SessionStart`・`PreInvocation`・`PreToolUse`・`PostToolUse` に `labmemo hook agy` を登録します（`PreToolUse`・`PostToolUse` の警告は次回の `PreInvocation` でまとめて配信され、`transcriptPath` の `CHECKPOINT` から圧縮を検出します）。

```json
{
  "labmemo": {
    "SessionStart": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }],
    "PreInvocation": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }],
    "PreToolUse": [{ "matcher": "write_file|write_to_file|create_file|edit_file|replace_file_content|multi_replace_file_content|str_replace_editor", "hooks": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }] }],
    "PostToolUse": [{ "matcher": "*", "hooks": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }] }]
  }
}
```

受け取る標準入力 JSON の仕様と発言控えの上限は [参照資料](reference.ja.md) を参照してください。

## 6. 定期的な並列矛盾監査

`labmemo check` は構造・frontmatter・リンク切れ・明示的な `superseded_by` の連鎖を機械検証します。一方、「制約と後続決定の意味的矛盾」「`--supersedes` を付け忘れた暗黙の置き換え」「完了済み課題の残存」は、プロジェクトの節目や記録が増えたタイミングで LLM を使ってオンデマンド監査します（毎ターンは実行しません）。

1. **小〜中規模プロジェクト（アクティブ記録 100 件未満）**：`index.md`・`rules/constraints.md`・`status: deprecated` を除いた `decisions/`・`incidents/` を 1 コマンドでまとめて読み込み、1 体で通読監査します。
2. **大規模プロジェクト（100 件以上、または 10 万字超）**：2 段で並列監査します。まず `rules/constraints.md` と各階層の `index.md`（Level 1 目次）を 1 コマンドで俯瞰して怪しい組を抽出し、次に本文の精査をプロジェクトやトピック単位（大きいトピックは 50〜100 ファイル単位）で重複なく切り分けて複数の読み取り専用エージェントへ並列投入します。
3. **編集前の仕分け**：後継決定が明確な機械的退役（`--supersedes` による非破壊 `deprecated` 化）と、方針や科学的判断を伴う意味的矛盾を分け、後者は必ずユーザーの承認を得てから更新します。

## 7. 保守とアンインストール

```bash
labmemo check --tidy           # 前月以前の log.md 退避予定を表示
labmemo check --tidy --apply   # 実際に log/YYYY-MM.md へ移動
pip uninstall labmemo          # Markdown バンドルはプレーンファイルのまま残ります
```

アンインストール後は、クライアントの hook 設定から `labmemo hook ...` の行を外し、作成した `SKILL.md` のシンボリックリンクを削除してください。ローカル設定・hook 状態も不要であれば `~/.config/labmemo` と `~/.local/state/labmemo` を削除します。
