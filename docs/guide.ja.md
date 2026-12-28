# labmemo ガイド

[English](guide.md) | 日本語

## 1. クイックスタート（個人）

```bash
pip install "labmemo[pdf]"
labmemo init --language ja
labmemo project add solubility-qsar --dir ~/work/solubility-qsar --purpose "水溶解度 QSAR 解析"
labmemo record rule solubility-qsar "テストデータに特徴量スケーラーを fit しない" --label "スケーラー" --verified
labmemo record decide solubility-qsar \
  "テスト評価にはランダム分割でなく Bemis-Murcko 骨格分割を使う。" \
  "評価は Bemis-Murcko の骨格分割で統一して" \
  --topic eval --title "骨格分割での評価" --verified
labmemo status solubility-qsar
labmemo search "Bemis-Murcko"
labmemo check
```

既定では `~/.labmemo/` にバンドルを作成します。環境変数 `LABMEMO_HOME` または `labmemo init DIR` で任意のフォルダや Git リポジトリを指定できます。

### エージェントへのスキル登録

`pip install` で同梱される `SKILL.md` のパスは `labmemo skill-path` で取得できます。利用するエージェントのスキルフォルダへリンクを貼るか、リポジトリ同梱の `.claude-plugin/`・`.codex-plugin/` をプラグインとして導入します。

```bash
# Claude Code
mkdir -p ~/.claude/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md

# Codex CLI
mkdir -p ~/.agents/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.agents/skills/labmemo/SKILL.md

# Antigravity (agy) — 利用環境のスキルフォルダへリンク
mkdir -p ~/.gemini/antigravity/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.gemini/antigravity/skills/labmemo/SKILL.md
```

## 2. チーム共有と閲覧境界の考え方

研究室やチームでは、共有 Git リポジトリや共有ディレクトリに OKF v0.3 バンドルを置いて共有します。

```bash
# 管理者：共有 Git リポジトリ内にバンドルを作成
labmemo init ~/shared/chem-lab-memory --title "chem-lab memory" --language ja --no-register

# 各メンバー：個人の ~/.labmemo/ に加えて共有バンドルを登録
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab
# PR 経由で更新したい場合は読み取り専用で登録
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab --readonly

# 既存の共有プロジェクトへ自分の作業ディレクトリを紐づけ（ローカルの config.json のみ更新、--readonly でも動作）
labmemo project add team-proj --dir ~/work/team-proj --bundle chem-lab
```

`labmemo init` は Git 運用向けに `.gitignore`（`.labmemo.lock`・`.tmp-*` 除外）と `.gitattributes`（`log.md merge=union`）を生成し、共有ファイルには `0600` を強制せず環境の `umask` を保ちます。個人の作業ディレクトリパスは各メンバーの `~/.config/labmemo/config.json` にだけ保存され、共有の `index.md` には書き込まれません。並列 PR のマージ後は `labmemo check --reindex` で各 `index.md` の一覧と件数を再生成できます。

閲覧の分離は OS の権限・別ディレクトリ・別マシン・クライアント側の設定に委ねます。labmemo は `~/.config/labmemo/config.json` に登録されたバンドル（または作業ディレクトリ配下と `~/.labmemo/`）だけを読みます。外部モデルや別メンバーから隔離したい案件は別ディレクトリにバンドルを分け、その環境の設定に載せないことで分離します。

## 3. バンドル構造と中身の書き方

```text
~/.labmemo/
├── index.md                    # バンドル全体の地図（唯一フロントマターを持つ index.md）
├── log.md                      # 全体の時系列履歴（最新順、フロントマターなし）
├── rules/                      # 全プロジェクト共通の絶対制約（話題別 1〜3 ファイル）
├── notes/                      # プロジェクト横断のノウハウ・ツールや計算機の知見
├── incidents/                  # 共通の再発防止メモ
├── bookshelf/                  # 資料の要約・抽出本文（<topic>/<slug>.md + <slug>/pages.txt）
└── projects/
    └── <project>/
        ├── index.md            # プロジェクト再開の 1 枚（30〜60 行、現在形へ上書き更新）
        ├── log.md              # プロジェクト履歴（前月以前は log/YYYY-MM.md へ月次退避）
        ├── rules/constraints.md # プロジェクト固有の絶対制約（1 ファイルに箇条書き）
        ├── decisions/<topic>/  # 決定（置換済みは deprecated）と却下（rejected/）
        ├── incidents/          # パスまたはエラー一致で 1 行警告する失敗記録
        └── notes/              # プロジェクト固有の長い手順書（必要なときだけ作成）
```

### 記録漏れとコンテキスト汚染の両方を防ぐ運用

- `decisions/` は Pull 専用：hook で自動注入されないため、迷ったときは `decisions/` に書く側に倒します。複数案からの選択・手法やパラメータの固定・ユーザーの方針指定は必ず記録し、1 話題が 20 件を超えたらサブフォルダへ分割します（`labmemo check` が通知します）。
- `log.md` も全文検索対象：単発の実行合図や軽微な操作ミスは `log.md` の 1 行に留めます。`labmemo search` は `log.md` も含めて横断検索するため情報が消えません。
- `projects/<name>/index.md` の編集規則：「目的と結論」「現在の状態」「残課題」「正本・関連リンク」は現在形へ直接上書き編集します。`## 目次`（または `## Contents`）の節だけは `record`・`check --reindex` 時に自動更新されます（他の `##` 節は保持されます）。
- 未確認と人間確認済みの区別：OKF の `generated` と `verified` により、AI の下書きや原本未読の本棚項目は `unverified` として区別されます。記録コマンドは既定で `--by agent`（未確認）で書き込み、人間が確認したときに `--verified` を付けるか、後から `labmemo verify <ref>`（本棚は `labmemo shelf verify <ref>`）で確定します。

## 4. 本棚の使い方

```bash
labmemo shelf add ~/papers/best2005.pdf --topic path-sampling --type paper \
  --title "Best & Hummer 2005" \
  --summary "反応座標の妥当性を committor 分布で検証する原典。" \
  --doi 10.1073/pnas.0408098102
labmemo shelf search "committor"
labmemo shelf verify bookshelf/path-sampling/best-hummer-2005.md
```

大きい PDF やスライドを Git に入れたくない場合は `--external-only` を付けると、原本をコピーせず外部参照と抽出テキスト `pages.txt` のみを保存します。`--type grant`・`--type protocol` など任意の区分名もそのまま使えます。

## 5. 任意の極小 hook 設定

hook を登録しなくても CLI だけで運用できます。圧縮後の制約・発言原文復元と、対象ファイル編集前・エラー一致時の 1 行警告（操作拒否なし）を有効にしたい場合は、利用クライアントの設定へ追加します。

### Claude Code（`~/.claude/settings.json`）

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

`.codex-plugin/` 経由で導入した場合は同梱の `hooks/codex.json` が読み込まれます。`~/.codex/hooks.json` へ直接書く場合は `labmemo hook codex` を指定します。

```json
{
  "hooks": {
    "SessionStart": [{ "matcher": "startup|clear|compact|resume", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 4000 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 2200 }] }],
    "PreToolUse": [{ "matcher": "apply_patch|edit_file|write_file", "hooks": [{ "type": "command", "command": "labmemo hook codex" }] }],
    "PostToolUseFailure": [{ "hooks": [{ "type": "command", "command": "labmemo hook codex" }] }]
  }
}
```

### Antigravity（`agy`）

Antigravity の hook 設定から各イベント JSON を標準入力経由で `labmemo hook agy`（または個別に `labmemo hook start`・`prompt`・`pretool`・`posttool`）へ渡します。受け取る標準入力 JSON の仕様と出力上限は[参照資料](reference.ja.md)を参照してください。

## 6. 旧形式（v0.1 / v0.2）からの非破壊移行

元のディレクトリには書き込まず、OKF v0.3 バンドルへ変換します。

```bash
labmemo migrate ~/work/legacy-project --to ~/.labmemo --project legacy-project \
  --bookshelf ~/legacy-bookshelf --dry-run
labmemo migrate ~/work/legacy-project --to ~/.labmemo --project legacy-project \
  --bookshelf ~/legacy-bookshelf
labmemo check
```

## 7. 保守とアンインストール

```bash
labmemo check --tidy           # 前月以前の log.md 退避予定を表示
labmemo check --tidy --apply   # 実際に log/YYYY-MM.md へ移動
pip uninstall labmemo          # Markdown バンドルはプレーンファイルのまま残ります
```
