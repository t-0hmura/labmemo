<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill v1.0.1

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

[English](README.md) | 日本語

**`labmemo`** は、研究者・研究チームで運用する AI エージェントが、プロジェクトの進行に伴う決定・実行記録・規則・ノウハウ・資料をプロジェクトをまたいで記録・想起するための skill です。

## 背景と 3 本の柱

AI エージェントを用いた研究では、進行に伴って生じた決定・試行・結果・失敗や、作成した資料を記録しておき、必要な場面で思い出させられることが欠かせません。履歴をそのまま毎回プロンプトへ流し込むと文脈が肥大化し、別プロジェクトや別クライアントへ移るたびに重要な前提が抜けてしまいます。`labmemo` は、この記録と想起の仕組みを Google Cloud の [Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/open-knowledge-format) に沿ったプレーン Markdown のバンドルと skill にまとめたものです。

### 1. プロジェクト横断の文脈管理

複数の研究テーマが並行して進んでも、各プロジェクト固有の文脈を混ぜずに管理しながら、共通のノウハウ・規則・文献は別のプロジェクトからそのまま参照できます。プロジェクトごとにディレクトリを移動し直さず、1 つのセッションから複数の研究をまたいで作業できます。

### 2. 記録と想起

会話の中で決まった方針や条件、うまくいかなかった理由や注意点を、発言の意図や根拠と一緒に自動で残し、必要な場面で素早く呼び出せます。過去の方針を置き換えても履歴は消えずに残り、長いセッションで会話が圧縮されても重要な制約や過去の失敗を忘れにくくなります。

### 3. Markdown 本棚

論文 PDF・スライド・報告書・様式などの資料をプロジェクトの記録の隣にまとめて整理し、要約と本文検索の両方からすぐ参照できます。どの資料がどのプロジェクトとどう関わるかもあわせて残せるため、根拠や数値を探す手間が減ります。

## 個人から研究チームまでの運用

個人で手軽に使い始めるのはもちろん、研究室や少人数の研究チームで Git リポジトリや共有フォルダに記録を置けば、各メンバーが普段使う Claude Code・Codex CLI・Antigravity（`agy`）から共通の知見や資料をそのまま記録・呼び出しできます。

すでに研究室に蓄積されている資料（変更履歴・コメント付きの Word・PowerPoint や議事録・論文）や、これまでの AI とのセッションログも、標準化された記録と「本棚」へまとめて移行できます。記録はすべてプレーンな Markdown ファイルのため、通常のエディタや Obsidian でもそのまま閲覧・管理できます。

チーム共有や詳しい運用の手順は [ガイド](docs/guide.ja.md) にまとめています。

## インストールと使い方

### AI エージェントから導入（推奨）

Claude Code・Codex CLI・Antigravity（`agy`）のいずれかで、次の 1 文を渡すと、GitHub からの導入・`SKILL.md` 配置・`~/.labmemo/` 初期化・現在のプロジェクト登録までまとめて進められます。

> `https://github.com/t-0hmura/labmemo` を `docs/guide.ja.md` に沿って導入して。このクライアント向けに `SKILL.md` を配置し、`~/.labmemo/` を初期化して、現在のプロジェクトを登録して。

進行中の研究テーマの過去資料やセッションログも同時に移行する場合は、次の指示を使います（変更履歴・コメント付きの DOCX・PPTX や、Claude・Codex・Gemini のセッションログを並列分析して移行できます）。

> `https://github.com/t-0hmura/labmemo` を使用したエージェントの運用を開始したい。このクライアント向けに `labmemo` を導入したうえで、`<資料フォルダや DOCX・PPTX のパス>` などの資料と、Claude・Codex・Gemini のセッションログを並列に分析して `labmemo` に移行しておいて。

元のファイルは変更しません。取り込んだ記録は未確認のまま保存されるため、共有前に内容と機密の有無を確認してください。

### 手動インストール

```bash
pip install "labmemo[pdf]"   # PDF 本文抽出が不要なら `pip install labmemo`
labmemo init --language ja
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "触媒反応の速度解析"

# 同梱の SKILL.md を配置（利用クライアントの 1 行を実行）
mkdir -p ~/.claude/skills/labmemo        && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md        # Claude Code
mkdir -p ~/.agents/skills/labmemo        && ln -sf "$(labmemo skill-path)" ~/.agents/skills/labmemo/SKILL.md        # Codex CLI
mkdir -p ~/.gemini/config/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.gemini/config/skills/labmemo/SKILL.md # Antigravity
```

プラグイン導入、任意の hook 設定、チーム共有バンドルの手順は [ガイド](docs/guide.ja.md) を参照してください。

### 自然言語での使用例

`SKILL.md` を配置すれば、普段どおり自然言語で話しかけるだけでエージェントが裏側で `labmemo` を実行します。

#### プロジェクト横断の検索（Recall）

依頼例：

> ほかのプロジェクトでは反応溶媒をどう決めましたか？

コマンドと出力：

```bash
labmemo search "反応溶媒"
```

```text
[Decision] /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md | 298 K 水溶媒での測定 (stable, human-reviewed)
  # 決定 反応速度の測定はエタノールではなく 298 K の水溶媒で行う。 # 根拠・前提 - runs/solvent-check/README.md 表1（収率 92% vs 64%） …
```

#### 決定の記録（Record）

依頼例：

> 反応速度の測定はエタノールではなく 298 K の水溶媒で統一して（表 1：収率 92% vs 64%）。確認済みで記録して

コマンドと出力：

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

#### 本棚への資料登録

依頼例：

> この PDF を本棚に保存して、このプロジェクトとの関わりをメモしてください。

エージェントが資料の要約と検索用の抽出本文を作成し、現在のプロジェクトと紐づけて保存します。

## 内部構成とバンドル実例

ローカルの SQLite 索引と任意の軽量 hook が、OKF v0.3 バンドルと各 AI エージェントのセッションをつなぎます。

<img src="docs/figures/overview.ja.svg" alt="左：個人のセッションでClaude Code・Codex・agyがSKILL.mdと任意のhook設定を使う。中央：単一のローカルSQLite索引（記録・log・本棚pages.txt・参照グラフ）がsearch・showへ1件2行の要約一覧を返し、最小限のhookへ最小限の提示を渡し、record・shelfが書き込む。右：個人バンドル（~/.labmemo/）と任意の共有バンドル（Git・共有dir）のOKF v0.3ファイルが唯一の正本となる。" width="840">

バンドル構成（`~/.labmemo/`）：

```text
~/.labmemo/
├── index.md                             # バンドル全体の地図
├── rules/                               # 全プロジェクト共通の規則
├── notes/                               # プロジェクト横断のノウハウ
├── incidents/                           # 共通の再発防止メモ
├── bookshelf/<topic>/<slug>.md          # 資料の要約と抽出本文
└── projects/catalyst-study/
    ├── index.md                         # 再開時に読む現状と残課題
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

## 動作環境

| 項目 | 内容 |
| --- | --- |
| 対応エージェント | Claude Code、Codex CLI、Antigravity（`agy`） |
| 動作環境 | Linux / macOS、Python 3.11 以降 |
| 依存パッケージ | `PyYAML` のみ（`labmemo[pdf]` で PDF 本文抽出用の `pypdf` を追加） |

## ドキュメント

- [ガイド](docs/guide.ja.md)：個人・チームでの導入、共有 Git 運用、本棚の使い方、hook 設定、定期監査の手順
- [参照資料](docs/reference.ja.md)：すべての CLI コマンド、OKF v0.3 スキーマ、hook 上限、環境変数一覧

## ヘルプ

質問、不具合の報告、機能の要望は [Issues](https://github.com/t-0hmura/labmemo/issues) に投稿してください。

## ライセンス

`labmemo` skill は [Apache License 2.0](LICENSE) で配布しています（[NOTICE](NOTICE) も参照）。[projectmem](https://github.com/riponcm/projectmem)（MIT License）に着想を得ており、Google Cloud の [Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/open-knowledge-format) に準拠しています。
