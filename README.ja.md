<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill v1.0.1

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

[English](README.md) | 日本語

**`labmemo`** は、研究チームの AI エージェントが、決定・実行記録・規則・ノウハウ・資料をプロジェクトをまたいで記録・想起するための skill です。個人での利用はもちろん、研究室や少人数の研究チームで [Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/open-knowledge-format) の Markdown バンドルを共有して運用できます。

<img src="docs/figures/overview.ja.svg" alt="左：個人のセッションでClaude Code・Codex・agyがSKILL.mdと任意のhook設定を使う。中央：単一のローカルSQLite索引（記録・log・本棚pages.txt・参照グラフ）がsearch・showへ1件2行の要約一覧を返し、最小限のhookへ最小限の提示を渡し、record・shelfが書き込む。右：個人バンドル（~/.labmemo/）と任意の共有バンドル（Git・共有dir）のOKF v0.3ファイルが唯一の正本となる。" width="840">

## 3 つの柱

### 1. Cross-project context（プロジェクト横断の文脈共有）

各プロジェクトの記憶を独立して管理しつつ、共通のノウハウ・規則・文献をプロジェクト横断で参照できます。エージェント起動のたびに各プロジェクトのディレクトリへ `cd` する必要もありません。

- 既定の個人バンドル `~/.labmemo/` に加え、チーム用の共有ディレクトリや Git リポジトリを `labmemo bundle add DIR` で併用できます。
- プロジェクト固有の `projects/<名>/` と、共通の `rules/`・`notes/`・`incidents/`・`bookshelf/` を明確に分けて管理します。

### 2. Record & Recall（記録と想起）

決定・失敗・実行結果をプレーン Markdown として残し（**Record**）、必要なときだけ検索して呼び出す（**Recall**）Pull 主体の設計です。

- **非破壊の OKF v0.3 Markdown 記録**：ユーザーの発言原文・前提・根拠・信頼状態（`generated` / `verified`）を保存し、置き換え時は消さずに `status: deprecated`＋`superseded_by` を付けて依存レコードを通知します。
- **2 行要約の全文検索**：単一のローカル SQLite FTS5 索引が、各記録・`log.md`・本棚本文（`pages.txt`）を横断検索し、1 件 2 行の要約一覧だけを返します。
- **任意の最小限の hook**：バンドルを書き換えず操作も拒否しません。コンテキスト圧縮後に制約と直近のマスク済み発言を復元し、対象ファイル編集前やツールエラー一致時に 1 件 1 行で警告します。

### 3. Markdown Bookshelf（階層索引付きの本棚）

論文・学位論文・スライド・ポスター・報告書・様式、および独自区分の資料をプロジェクト記憶の隣で一元管理します。

- PDF（`labmemo[pdf]` の `pypdf`）・Office（PPTX / DOCX / XLSX）・HTML・Markdown から検索用の抽出本文（`pages.txt`）を生成します。
- 各資料を 4 節の要約 Markdown（要約・プロジェクトとの関わり・注意と要点・使った数値と出典）にまとめ、`bookshelf/<topic>/<slug>.md` と各階層の `index.md` で整理します。

## バンドルの中身（実例）

記録はすべて YAML frontmatter と相対リンクを持つプレーン Markdown のため、通常のエディタや Obsidian でもそのまま閲覧・管理できます（`.obsidian/` は自動除外され、`.gitignore` にも含まれます）。

```text
~/.labmemo/
├── index.md                             # バンドル全体の地図
├── rules/                               # 全プロジェクト共通の規則
├── notes/                               # プロジェクト横断のノウハウ
├── incidents/                           # 共通の再発防止メモ
├── bookshelf/<topic>/<slug>.md          # 4 節の要約（+ <slug>/pages.txt）
└── projects/catalyst-study/
    ├── index.md                         # 再開時に読む現状と残課題（1 画面）
    ├── log.md                           # 最新順の履歴
    ├── rules/constraints.md             # プロジェクト固有の制約
    ├── decisions/conditions/water-298k.md
    └── incidents/raw-csv-overwrite.md
```

決定ファイルの例（`projects/catalyst-study/decisions/conditions/water-298k.md`）：

```markdown
---
type: Decision
title: 298 K 水溶媒での測定
description: 反応速度の測定はエタノールではなく 298 K の水溶媒で行う。
status: stable
generated:
  by: agent/labmemo
  at: '2026-12-29T09:50:07Z'
verified:
- by: human:alice
  at: '2026-12-29T09:50:07Z'
x-labmemo-quote: '反応速度の測定は 298 K の水溶媒で統一して（表 1：収率 92% vs 64%）。'
---

# 決定

反応速度の測定はエタノールではなく 298 K の水溶媒で行う。

# 根拠・前提

- runs/solvent-check/README.md 表1（収率 92% vs 64%）
```

## クイックスタート

### 1. AI エージェントから GitHub 経由で導入（推奨）

Claude Code・Codex CLI・Antigravity（`agy`）のいずれかで、次の 1 文をそのまま渡すと、GitHub からの導入・`SKILL.md` 配置・`~/.labmemo/` 初期化・現在のプロジェクト登録までまとめて進められます。

> `https://github.com/t-0hmura/labmemo` を `docs/guide.ja.md` に沿って導入して。このクライアント向けに `SKILL.md` を配置し、`~/.labmemo/` を初期化して、現在のプロジェクトを登録して。

すでに進めている研究テーマの過去資料やセッションログも同時に移行する場合は、次の指示を使います（変更履歴・コメント付きの DOCX・PPTX や、Claude・Codex・Gemini のセッションログを並列分析して移行できます）。

> `https://github.com/t-0hmura/labmemo` を使用したエージェントの運用を開始したい。このクライアント向けに `labmemo` を導入したうえで、`<資料フォルダや DOCX・PPTX のパス>` などの資料と、Claude・Codex・Gemini のセッションログを並列に分析して `labmemo` に移行しておいて。

元のファイルは変更しません。取り込んだ記録は未確認（`generated` のみ）で保存されるため、共有前に内容と機密の有無を確認してください。

### 2. 手動でインストールする場合

```bash
pip install "labmemo[pdf]"   # PDF 本文抽出が不要なら `pip install labmemo`
labmemo init --language ja
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "触媒反応の速度解析"

# 同梱の SKILL.md を配置（利用クライアントの 1 行を実行）
mkdir -p ~/.claude/skills/labmemo        && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md        # Claude Code
mkdir -p ~/.agents/skills/labmemo        && ln -sf "$(labmemo skill-path)" ~/.agents/skills/labmemo/SKILL.md        # Codex CLI
mkdir -p ~/.gemini/config/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.gemini/config/skills/labmemo/SKILL.md # Antigravity
```

プラグイン導入（`.claude-plugin/`・`.codex-plugin/`）、最小限の hook 設定、チーム共有バンドル（`labmemo bundle add DIR`）の詳細は [ガイド](docs/guide.ja.md) を参照してください。

## 使用例

`SKILL.md` を配置すれば、普段どおり自然言語で話しかけるだけでエージェントが裏側で `labmemo` を実行します。

### ほかのプロジェクトの決定を検索（Recall）

**ユーザーからの依頼例**

> ほかのプロジェクトでは反応溶媒をどう決めましたか？

**エージェントが実行するコマンドと出力**

```bash
labmemo search "反応溶媒"
```

```text
[Decision] /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md | 298 K 水溶媒での測定 (stable, human-reviewed)
  # 決定 反応速度の測定はエタノールではなく 298 K の水溶媒で行う。 # 根拠・前提 - runs/solvent-check/README.md 表1（収率 92% vs 64%） …
```

### 根拠と発言原文付きの決定記録（Record）

**ユーザーからの依頼例**

> 反応速度の測定はエタノールではなく 298 K の水溶媒で統一して（表 1：収率 92% vs 64%）。確認済みで記録して

**エージェントが実行するコマンドと出力**

```bash
labmemo record decide catalyst-study \
  "反応速度の測定はエタノールではなく 298 K の水溶媒で行う。" \
  --quote "反応速度の測定は 298 K の水溶媒で統一して（表 1：収率 92% vs 64%）。" \
  --topic conditions --slug water-298k --title "298 K 水溶媒での測定" \
  --evidence "runs/solvent-check/README.md 表1（収率 92% vs 64%）" --verified
```

```text
Recorded decision: /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md
```

### 本棚への資料登録（Markdown Bookshelf）

**ユーザーからの依頼例**

> この PDF を本棚に保存して、このプロジェクトとの関わりをメモしてください。

エージェントが 4 節の要約 Markdown・検索用の抽出本文（`pages.txt`）・`index.md` を作成し、現在のプロジェクトと紐づけて保存します。

## 動作環境

| 項目 | 内容 |
| --- | --- |
| 対応エージェント | Claude Code、Codex CLI、Antigravity（`agy`）— CLI・`SKILL.md`・最小限の hook |
| 動作環境 | Linux / macOS、Python 3.11 以降 |
| 依存パッケージ | `PyYAML` のみ（`labmemo[pdf]` で PDF 本文抽出用の `pypdf` を追加） |

## ドキュメント

- **[ガイド](docs/guide.ja.md)**：個人・チーム導入、共有 Git バンドルの衝突解決、バンドル規約、本棚の運用、Claude Code / Codex CLI / Antigravity 向け最小限 hook 設定、定期的な並列矛盾監査
- **[参照資料](docs/reference.ja.md)**：すべての CLI コマンド、OKF v0.3 スキーマ、hook 上限、環境変数一覧

## ヘルプ

質問、不具合の報告、機能の要望は [Issues](https://github.com/t-0hmura/labmemo/issues) に投稿してください。

## ライセンス

`labmemo` skill は [Apache License 2.0](LICENSE) で配布しています（[NOTICE](NOTICE) も参照）。[projectmem](https://github.com/riponcm/projectmem)（MIT License）に着想を得ており、[Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/open-knowledge-format) に準拠しています。
