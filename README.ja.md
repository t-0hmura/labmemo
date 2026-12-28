<p align="center">
  <img src="docs/figures/labmemo-logo-plate.svg" alt="labmemo" width="546">
</p>

# `labmemo` skill v0.3.2

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest) [![PyPI](https://img.shields.io/pypi/v/labmemo)](https://pypi.org/project/labmemo/)

[English](README.md) | 日本語

**`labmemo`** は、研究チームで運用する AI エージェントが、共用の**プロジェクトをまたぐメモリ**（決定・実行記録・規則・ノウハウ・資料）を記録・想起するための skill です。個人での利用はもちろん、研究室や 10 人規模までの研究チームで [Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/open-knowledge-format) の Markdown バンドルを共有して運用できます。

| 柱 | 概要 |
| --- | --- |
| **1. Cross-project context**<br>プロジェクト横断の文脈共有 | 各プロジェクトの記憶を独立して管理しつつ横断参照でき、作業ディレクトリを行き来せずに共通ノウハウや知見を転用できる |
| **2. Record & Recall**<br>記録と想起 | 決定・実行記録・結果を OKF v0.3 の Markdown で残し、参照グラフ・ローカル SQLite FTS5・任意の極小 hook で必要なときに呼び出して同じ失敗を防ぐ |
| **3. Markdown Bookshelf**<br>階層索引付きの本棚 | PDF・Office・HTML・Markdown の資料を、4 節の要約 Markdown・自動抽出本文・階層ごとの索引で整理し、そのまま横断検索できる |

<img src="docs/figures/overview.ja.svg" alt="左：個人のセッションでClaude Code・Codex・agyがSKILL.mdと任意のhook設定を使う。中央：単一のローカルSQLite索引（概念・log・本棚pages.txt・参照グラフ）がsearch・showへ2行要約一覧を返し、極小hook（読み取り専用）へ最小限の提示を渡し、record・shelfが書き込む。右：個人バンドル（~/.labmemo/）と任意の共有バンドル（Git・共有dir）のOKF v0.3ファイルが唯一の正本となる。" width="840">

## 3 つの柱

### 1. Cross-project context（プロジェクト横断の文脈共有）

研究では、複数のプロジェクトに共通するノウハウや別のテーマへ転用できる知見が多く生まれます。`labmemo` は各プロジェクトの記憶を独立して管理しつつ、必要なタイミングでプロジェクト横断に参照できるようにします。エージェントを立ち上げるたびにプロジェクトごとの作業ディレクトリへ移動する必要もなくなります。

知識は既定の個人バンドル `~/.labmemo/`（または `labmemo init DIR` で作成した任意のフォルダ・共有 Git リポジトリ）の 1 か所に OKF v0.3 形式の Markdown で集約されます。

- `projects/<名>/`：プロジェクトごとの記録
- `rules/`：プロジェクト共通の規則
- `notes/`：プロジェクト横断のノート・ノウハウ
- `incidents/`：共通のインシデント
- `bookshelf/`：資料を管理する本棚

チームでの運用では、共有バンドルを `labmemo bundle add DIR` で追加し、個人メモとチーム共有の知識を併用できます。

### 2. Record & Recall（記録と想起）

セッション中の意思決定や試行錯誤を構造化して残し（**Record**）、別の作業や後日のセッションで必要な情報だけを過不足なく呼び出す（**Recall**）Pull 主体の設計です。

- **Record（OKF v0.3 Markdown による非破壊の記録）**
  - ユーザーとエージェントの決定・実行記録・結果を [Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/open-knowledge-format) の Markdown として記録し、`index.md` と作業履歴（`log.md`）を更新します。
  - 既存のファイルを上書き消去せず履歴を残し（`status: deprecated` + `superseded_by`）、信頼状態（`generated` / `verified`）やユーザーの発言原文・前提・根拠・失敗規則もあわせて保存します。
  - 既存の決定を置き換えたときは、その決定を前提として依存している別の有効な決定も知らせます。
- **Recall（参照グラフ・全文検索・極小 hook による想起）**
  - **軽量な参照グラフとローカル SQLite（FTS5）全文検索**：OKF の Markdown リンクによる軽量な参照グラフと単一のローカル SQLite FTS5 索引により、各プロジェクトの記録・本棚本文（`pages.txt`）・作業履歴（`log.md`）を横断検索できます。検索時はファイル全文ではなく **2 行の要約一覧** が返るため、進捗状況・所持文献・ノウハウ・過去の失敗規則をコンテキストを圧迫せずに適切なタイミングで呼び出せます。
  - **任意の読み取り専用・極小 hook（1 種同梱）**：コンテキスト圧縮後の制約やユーザーの発言原文を復元し、対象ファイルの編集前やエラー一致時に該当する失敗規則を 1 行だけ提示することで、プロジェクト固有の同じ失敗を防ぎます。読み取り専用のため、エージェントの操作を拒否することはありません。

### 3. Markdown Bookshelf（階層索引付きの本棚）

論文・学位論文・スライド・ポスター・報告書・様式、および独自区分の資料を `bookshelf/` で一元管理できます。対応形式は **PDF**（`labmemo[pdf]` の導入で `pypdf` による本文抽出に対応）・**Office（PPTX / DOCX / XLSX）**・**HTML**・**Markdown** です。

- **4 節の要約 Markdown（`<slug>.md`）**：資料の要点やプロジェクトとの関わりを 4 節の統一形式で整理し、素早く把握できます。
- **自動抽出本文（`pages.txt`）**：資料から本文を自動抽出し、ローカル SQLite（FTS5）による横断検索の対象にします。
- **階層ディレクトリ構造と統一索引（`index.md`）**：プロジェクト・トピック別の階層ディレクトリ構造で資料を配置し、OKF v0.3 と統一された階層ごとの索引（`index.md`）によって効率的に管理・参照できます。

## 使用例

エージェントに自然言語で話しかけると、裏側で `labmemo` コマンドを実行して記録（Record）や横断検索（Recall）を行います。

### 根拠と発言原文付きの決定記録（Record）

方針が決まると、エージェントがユーザーの発言原文・前提・根拠とともに OKF v0.3 の Markdown ファイルへ記録し、`index.md` と `log.md` を更新します。既存の決定を置き換えたときは、その決定を前提として依存している別の有効な決定も知らせます。

**ユーザーからの依頼例**

> 反応速度の測定は 298 K の水溶媒で統一して

**エージェントが実行するコマンドと出力**

```bash
labmemo record decide catalyst-study \
  "反応速度の測定はエタノールではなく 298 K の水溶媒で行う。" \
  "反応速度の測定は 298 K の水溶媒で統一して" \
  --topic conditions --title "298 K 水溶媒での測定" \
  --evidence "runs/solvent-check/README.md 表1（収率 92% vs 64%）" --verified
```

```text
Recorded decision: /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/298-k.md
```

### ほかのプロジェクトの決定の検索（Recall）

方針やパラメータを選ぶ前に、エージェントがプロジェクト横断の記録・本棚本文・作業履歴を検索します。ファイル全文ではなく **2 行の要約一覧** が返るため、必要な情報だけを効率よく判断できます。

**ユーザーからの依頼例**

> ほかのプロジェクトでは反応溶媒をどう決めましたか？

**エージェントが実行するコマンドと出力**

```bash
labmemo search "水溶媒 298 K"
```

```text
[Decision] /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/298-k.md | 298 K 水溶媒での測定 (stable, human-reviewed)
  反応速度の測定はエタノールではなく 298 K の水溶媒で行う。
```

## 構成と動作環境

| 項目 | 内容 |
| --- | --- |
| 構成要素 | CLI、skill、極小 hook（任意・読み取り専用） |
| 対応エージェント | Claude Code、Codex CLI、Antigravity（`agy`） |
| 動作環境 | Linux / macOS、Python 3.11 以降 |
| 必須依存 | `PyYAML` のみ |
| 任意依存 | `labmemo[pdf]`（`pypdf` による PDF 本文抽出を追加） |

## クイックスタート

直接コマンドで導入するか、AI エージェントに [ガイド](docs/guide.ja.md) に沿ってセットアップを依頼してください。

### 1. インストール

```bash
pip install labmemo           # コア（PyYAML のみ）
pip install "labmemo[pdf]"    # PDF の頁テキスト抽出を追加（pypdf）
```

### 2. 初期化・スキル配置・プロジェクト登録

個人バンドル（`~/.labmemo/`）を初期化し、同梱の `SKILL.md` をエージェントのスキルフォルダへ配置して、プロジェクトを登録します（以下は Claude Code の例です）。

```bash
# 個人バンドルを初期化
labmemo init --language ja

# 同梱の SKILL.md を Claude Code のスキルフォルダへ配置
mkdir -p ~/.claude/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md

# プロジェクトを登録
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "触媒反応の速度解析"
```

### 3. 既存の研究記録・セッションログからの移行

すでに進めている研究テーマへ導入する場合は、過去の資料や AI エージェントのセッションログを複数エージェントに並列で分析させ、まとめて `labmemo` へ移行できます。対象には、これまでの研究資料・文献・論文・議事録に加え、論文や学会発表資料の執筆時に学生と指導教員の間で往復した**変更履歴やコメント付きの DOCX・PPTX**、さらに Claude Code・Codex・Gemini（Antigravity）の既存セッションログも含められます。

最新の Claude・Codex・Gemini モデルを使っていれば、次のような指示を渡すだけで導入と既存記録の移行をまとめて進められます。

> `https://github.com/t-0hmura/labmemo` を使用したエージェントの運用を開始したい。これに伴い、これまでの研究記録も整理したいので、`<資料フォルダや DOCX・PPTX のパス>` などの資料と、Claude・Codex・Gemini のセッションログを並列に分析して、`labmemo` に移行しておいて。

ベンダー中立な [Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/open-knowledge-format) の Markdown として整理しておけば、将来 `labmemo` 以外のツールへ移行する場合でも agentic memory としてそのまま扱いやすくなります。

### その他の環境・チームでの導入

以下の手順は [ガイド](docs/guide.ja.md) を参照してください。

- Codex CLI（`~/.agents/skills/labmemo/SKILL.md`）・Antigravity・プラグインによる導入
- チーム共有バンドルの作成と追加（`labmemo init DIR`、`labmemo bundle add DIR`）
- 極小 hook の設定
- 旧形式からの移行

## 使い方とドキュメント

導入後はコマンドを直接打つ必要はなく、エージェントに普段どおり自然言語で依頼するだけで利用できます。

- **決定の記録（Record）**
  > catalyst-study の決定として、反応速度の測定を 298 K の水溶媒で行うことを記録してください。
- **他プロジェクトの知見検索（Cross-project context / Recall）**
  > ほかのプロジェクトでは、反応溶媒についてどう決めましたか？
- **本棚への資料登録（Markdown Bookshelf）**
  > この PDF を本棚に保存して、このプロジェクトとの関わりをメモしてください。

より詳しい運用方法や仕様は、次のドキュメントを参照してください。

- **[ガイド](docs/guide.ja.md)**：個人とチームでの運用、各ファイルの中身の書き方、極小 hook 設定、旧形式からの移行
- **[参照資料](docs/reference.ja.md)**：すべてのコマンド、OKF v0.3 規約、hook 上限

## ライセンス

`labmemo` skill は Apache License 2.0 で配布しています。[projectmem](https://github.com/riponcm/projectmem)（MIT License）に着想を得た設計と、[Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/open-knowledge-format) への準拠を含みます。詳細は [LICENSE](LICENSE) と [NOTICE](NOTICE) を参照してください。

## ヘルプ

質問、不具合の報告、機能の要望は [Issues](https://github.com/t-0hmura/labmemo/issues) に投稿してください。
