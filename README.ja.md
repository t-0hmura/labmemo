<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

[English](README.md) | 日本語

**`labmemo`**（ラボメモ）は、個人やチームが運用する AI エージェントが、進行に伴う決定・作業や試行の記録・規則・ノウハウ・資料を**プロジェクトをまたいで記録・想起**するための skill です。研究・開発・実務・事務・運用で幅広く利用でき、デフォルトのメモリ機能（`MEMORY.md` など）では扱えない量の一貫した記憶をエージェントに持たせることができます。

## 背景と 3 本の柱

<img src="docs/figures/motivation.ja.svg" alt="左：導入前。プロジェクトA・B・Cのそれぞれに会話ログ・記憶・決定・資料が別々に閉じ込められて散逸し、別テーマやチーム間で活かせない。中央：labmemo。右：labmemo導入後。研究者や研究チームの複数プロジェクトから、決定・失敗・資料をOKF v0.3準拠の共有Markdownバンドルへ記録し、必要な場面で想起できる。プロジェクト横断の文脈管理、記録と想起、文献・資料の本棚の3つの柱を備える。" width="840">

研究・開発・実務・事務・運用で AI エージェントを継続して使うと、進行に伴って決めた方針・手順・試行結果・失敗や、参照する資料が日々蓄積されます。しかし通常の運用では、こうした記録が会話やプロジェクトごとに散らばり、別のセッションや別案件、チームメンバーへ引き継がれません。

`labmemo` は、こうした記録と想起のフレームワークを、Google Cloud 発の [Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/open-knowledge-format) に沿ったプレーン Markdown のバンドル（フォルダ）と skill にまとめたものです。毎回全文が読み込まれる `CLAUDE.md` などの指示ファイルや、単一ツールに閉じた標準メモリとは異なり、必要な記録だけを複数のエージェントから呼び出せます。記録自体は Markdown なので、特別なアプリは不要で、ユーザーも普段のエディタや Obsidian、Git などでそのまま閲覧・共有できます。

### 1. プロジェクト横断の文脈管理

複数のプロジェクトや業務が並行して進んでも、それぞれの固有文脈を混ぜずに一括管理できます。共通のノウハウ・規則・資料は別の案件からそのまま参照できるため、ディレクトリを切り替えずに 1 つのセッションから複数のプロジェクトを行き来できます。

### 2. 記録と想起

会話の中で決まった方針や手順・実験条件、うまくいかなかった理由や注意点を、発言の意図や根拠と一緒に残し、必要な場面で素早く呼び出せます。方針を更新しても過去の判断履歴は消えずにたどれます。

`labmemo` の軽量 hook を有効にすると、セッション開始時・会話の圧縮後・別プロジェクトへの初回言及時・ファイル編集前・エラー発生時に動作し、該当する制約や過去の失敗防止ルールだけを自動で提示します（出力が 10,000 字を超える場合も、制約と目次を優先して 8,000 字以内に自動調整します）。

### 3. 文献・資料の本棚

マニュアル・Excel 帳票・報告書・スライド・論文 PDF などの資料をプロジェクトの記録の隣にまとめて整理でき、要約と本文検索の両方からすぐ探せます。どの資料がどのプロジェクトとどう関わるかも一緒に残るため、根拠や規定、数値を探す手間が減ります。

## 個人からチームまでの運用

まずは個人の PC で手軽に使い始められます。さらに Git リポジトリや共有フォルダに記録を置けば、研究・開発・実務・事務・運用の少人数チームで共通のコンテキストと資料を共有し、各メンバーが普段使う Claude Code・Codex CLI・Antigravity（`agy`）から記録・呼び出しできます。

新しく記録を始めるだけでなく、すでに蓄積されてきた資料（マニュアル・帳票・議事録・スライド・文書ファイル・論文など）や、これまでの AI とのセッションログも、OKF に沿った記録と「本棚」へまとめて整理・移行できます。

チーム共有や詳しい運用の手順は [ガイド](docs/guide.ja.md) にまとめています。

## インストールと使い方

### 1 行で導入

Claude Code・Codex CLI・Antigravity（`agy`）のいずれかで、次の 1 行を伝えるだけで導入できます。

> `https://github.com/t-0hmura/labmemo` を導入して。

導入時には、バンドルの初期化・スキルの登録・軽量 hook の設定に加えて、エージェントが常時参照する指示ファイル（`CLAUDE.md` や `AGENTS.md`）へ記憶の検索・記録ルールを重複なく追記します。対応環境は Linux / macOS / Windows、Python 3.11 以降です。手動での CLI 導入、プラグイン導入、hook 設定、チーム共有の手順は [ガイド](docs/guide.ja.md) を参照してください。

<details>
<summary>任意：手動で CLI を導入する場合（pip install）</summary>

パッケージ本体は `pip` で直接導入でき、`labmemo setup` 1 コマンドで初期設定が完了します（PDF の本文抽出も含める場合は `labmemo[pdf]`）。

```bash
pip install labmemo          # PDF 抽出も含める場合: pip install "labmemo[pdf]"
labmemo setup                # バンドル初期化・SKILL.md 配置・軽量 hook・CLAUDE.md / AGENTS.md 追記を一括実行
```

個別クライアントの指定や手動設定の手順は [ガイド](docs/guide.ja.md) を参照してください。

</details>

<details>
<summary>任意：プラグイン / Marketplace から導入する場合</summary>

Claude Code・Codex CLI・Antigravity のプラグイン機能や `npx skills` からも導入できます（CLI 本体を使う場合はあわせて `pip install labmemo` を実行します）。

```bash
# Claude Code
claude plugin marketplace add t-0hmura/labmemo
claude plugin install labmemo@t-0hmura
# （または Claude Code 内で: /plugin install labmemo --marketplace t-0hmura/labmemo）

# Codex CLI
codex plugin marketplace add t-0hmura/labmemo
codex plugin add labmemo@t-0hmura

# Antigravity / skills CLI
agy plugin install https://github.com/t-0hmura/labmemo
npx skills add t-0hmura/labmemo
```

更新コマンドや詳細は [ガイド](docs/guide.ja.md) を参照してください。

</details>

<details>
<summary>任意：すでにある資料や過去の AI セッションログもまとめて移行する場合</summary>

導入時に次のように伝えると、既存の資料や過去の会話ログもあわせて取り込めます（元のファイルは変更されません）。

> `https://github.com/t-0hmura/labmemo` を導入して、`<資料フォルダのパス>` にある過去資料と、これまでの Claude・Codex・Gemini のセッションログも `labmemo` に移行して。

取り込んだ記録は既定で「未確認（unverified）」として保存されます。チームへ共有する前に内容と機密の有無を確認してください（詳細は [ガイド](docs/guide.ja.md) を参照）。

</details>

### 使い方のイメージ

導入後は普段どおり自然言語で話しかけるだけで使えます。**ユーザーがコマンドを覚えたり打ったりする必要はありません**。AI エージェントが裏側で `labmemo` コマンドを自動実行します。

#### 1. 根拠つきの方針の記録

**あなたの指示：**

> 反応溶媒はエタノールではなく 298 K の水で統一しよう（表 1：収率 92% vs 64%）。これを記録しておいて。

**エージェントの実行：** `labmemo record decide catalyst-study ...`

**結果：** 発言原文と根拠を添えた Markdown の決定記録が保存され、次回以降のセッションや別プロジェクトからも検索できるようになります。

#### 2. 別プロジェクトからの決定呼び出し

**あなたの指示：**

> ほかのプロジェクトでは反応溶媒をどう決めましたか？

**エージェントの実行：** `labmemo search "反応溶媒"`

**結果：** 過去の全履歴を読み込まずに該当プロジェクトの決定要約（「298 K の水で統一」、根拠：表 1 収率 92% vs 64%）だけが返り、そのまま回答に活かされます。

```text
[Decision] ~/.labmemo/projects/catalyst-study/decisions/conditions/water-298k.md | 反応溶媒は 298 K の水で統一する (stable, verified)
  反応溶媒はエタノールではなく 298 K の水で統一する。
```

#### 3. 論文・資料の本棚整理

**あなたの指示：**

> この PDF を本棚に保存して、このプロジェクトとの関わりをメモしておいて。

**エージェントの実行：** `labmemo shelf add ...`

**結果：** 資料の要約と検索用の抽出本文が作成され、現在のプロジェクトと紐づけて本棚に整理されます。

## 内部のアーキテクチャ

<img src="docs/figures/overview.ja.svg" alt="左：個人のセッションでClaude Code・Codex・agyがSKILL.mdと任意のhook設定を使う。中央：ローカルSQLite索引（記録・log・本棚pages.txt・参照グラフ）がsearch・showへ1件2行の要約一覧を返し、最小限のhookへ最小限の提示を渡し、record・shelfが書き込む。右：個人バンドル（~/.labmemo/）と任意の共有バンドル（Git・共有dir）のOKF v0.3ファイルが唯一の正本となる。" width="840">

すべての記録と資料の正本は、ローカル（`~/.labmemo/`）やチーム共有（Git / 共有フォルダ）に置かれた OKF v0.3 準拠のプレーン Markdown ファイルです。手元の軽量な SQLite 索引と任意の hook を介して、各 AI エージェントのセッションから必要な情報だけを高速に検索・記録します。ベクトル DB や RAG のような重い依存を必要とせず、ローカルのキーワード検索だけでシンプルに運用できます。

<details>
<summary>バンドルのフォルダ構成と決定ファイルの実例</summary>

フォルダ構成（`~/.labmemo/`）：

```text
~/.labmemo/
├── index.md                                    # バンドル全体の地図
├── log.md                                      # 全体の時系列履歴
├── rules/                                      # 全プロジェクト共通の制約
├── notes/                                      # プロジェクト横断のノウハウ
├── incidents/                                  # 共通の失敗防止ルール
├── bookshelf/<topic>/<slug>.md                 # 資料の要約（抽出本文は <slug>/pages.txt）
└── projects/catalyst-study/
    ├── index.md                                # 現在の状態・残課題
    ├── log.md                                  # プロジェクト履歴（最新順）
    ├── rules/constraints.md                    # プロジェクト固有の制約
    ├── decisions/conditions/water-298k.md      # 決定記録
    └── incidents/raw-csv-overwrite.md          # 失敗防止ルール
```

決定ファイルの実例（`projects/catalyst-study/decisions/conditions/water-298k.md`）：

```markdown
---
type: Decision
title: 反応溶媒は 298 K の水で統一する
description: 反応溶媒はエタノールではなく 298 K の水で統一する。
status: stable
generated:
  by: agent/labmemo
  at: '2026-12-29T09:50:07Z'
verified:
- by: agent/labmemo
  at: '2026-12-29T09:50:07Z'
x-labmemo-quote: '反応溶媒はエタノールではなく 298 K の水で統一しよう（表 1：収率 92% vs 64%）。'
---

# 決定

反応溶媒はエタノールではなく 298 K の水で統一する。

# 根拠と前提

- runs/solvent-check/README.md 表 1（収率 92% vs 64%）
```

`labmemo` は AI エージェント向けの記憶基盤であり、人間が CLI コマンドを実行したり、何百件も蓄積される日常の記録や PR を全件目視レビューしたりすることは前提としません。対話での指示・回答（`--quote`）や実験数値・生データ出力先（`--evidence` / `--details`）、原本資料・DOI といった一次資料へのポインタを添えてエージェントが確認した記録を `verified`（一括移行や未読の仮置き `unverified` との区別）として残すことで別セッションからも原典へ遡って検証でき、人間はチーム内で相反する方針が出たとき（`conflicts/` の自動通知）や定期的な並列 LLM 矛盾監査の例外時のみ判断します。進行に伴って前提が覆った場合は `--supersedes` で履歴を残して更新します。

</details>

## ドキュメント

- [ガイド](docs/guide.ja.md)：個人・チームでの導入、共有 Git 運用、本棚の使い方、hook 設定と作動条件、定期監査の手順
- [参照資料](docs/reference.ja.md)：全 CLI コマンド、OKF v0.3 スキーマ、hook の仕様・上限、環境変数一覧

## フィードバック

質問、不具合の報告、機能の要望は [Issues](https://github.com/t-0hmura/labmemo/issues) までお寄せください。

## ライセンス

`labmemo` skill は [Apache License 2.0](LICENSE) で配布しています（[NOTICE](NOTICE) も参照）。[projectmem](https://github.com/riponcm/projectmem)（MIT License）に着想を得ており、Google Cloud 発の [Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/open-knowledge-format) に準拠しています。
