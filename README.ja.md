# `labmemo` skill v0.3.2

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest)

[English](README.md) | 日本語

研究チームで運用されている**AIエージェント**が、共用の、**プロジェクトをまたぐメモリ**（決定・規則・ノウハウ・資料）を**記録・想起**するための**skill**です。あるプロジェクトで作業するエージェントが、ほかのプロジェクトで決めたこと、試したこと、読んだ資料を調べられます。個人で使うことも、研究室や10人規模までの研究チームで[Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/okf)のMarkdownバンドルを共有して使うこともできます。

研究プロジェクトの自律実行に向けて、次の3つの柱を備えます。

- プロジェクト横断のOKF v0.3バンドル：既定の `~/.labmemo/`（または `labmemo init DIR` で作成した任意フォルダ・共有Gitリポジトリ）1つに、`projects/<名>/`・共通 `rules/`・横断 `notes/`・共通 `incidents/`・`bookshelf/` を集約
- Pull主体の記録と想起：非破壊のMarkdown記録（`status: deprecated`＋`superseded_by`、`generated`/`verified` 信頼状態、発言原文・前提・失敗規則）を単一ローカルSQLite FTS5で横断検索（`log.md` も検索対象）。圧縮後の制約・発言原文復元と、対象ファイル編集前・エラー一致の失敗規則1行のみを返す読み取り専用の極小hook 1種を同梱（操作拒否なし）
- Markdown本棚：論文・学位論文・スライド・ポスター・報告書・様式および独自区分の資料を4節の要約と自動抽出本文（`pages.txt`：PPTX・DOCX・XLSX・HTML・Markdown・`labmemo[pdf]` でPDF）で管理

labmemoは、CLI、skill、およびClaude Code・Codex CLI・Antigravity（`agy`）向けの極小hookからなります。LinuxとmacOSのPython 3.11以降で動作し、必須依存は `PyYAML` のみです（`labmemo[pdf]` で `pypdf` によるPDF本文抽出を追加できます）。

<img src="docs/figures/overview.ja.svg" alt="左：個人のセッションでClaude Code・Codex・agyがSKILL.mdと任意のhook設定を使う。中央：単一のローカルSQLite索引（概念・log・本棚pages.txt・参照グラフ）がsearch・showへ2行要約一覧を返し、極小hook（読み取り専用）へ最小限の提示を渡し、record・shelfが書き込む。右：個人バンドル（~/.labmemo/）と任意の共有バンドル（Git・共有dir）のOKF v0.3ファイルが唯一の正本となる。" width="820">


## 使用例

方針やパラメータを選ぶ前に、エージェントがプロジェクト・本棚本文・作業履歴を横断検索し、ファイル全文ではなく2行の要約一覧で要否を判断します。

> ほかのプロジェクトでは反応溶媒をどう決めましたか？

```bash
labmemo search "water solvent 298 K"
```

```text
[Decision] /home/alice/.labmemo/projects/catalyst-study/decisions/conditions/measure-reaction-rates-in-water-at-298-k.md | Measure reaction rates in water at 298 K (stable, human-reviewed)
  Measure reaction rates in water at 298 K rather than ethanol.
```

---

何かを決めると、エージェントがユーザーの言葉の原文・前提・根拠とともにOKF v0.3のMarkdownファイルへ記録し、`index.md` と `log.md` を更新します。既存の決定を置き換えたときは、前提として依存している別の有効な決定を知らせます。

> 反応速度の測定は 298 K の水溶媒で統一して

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


## インストール方法

AIエージェントに[ガイド](docs/guide.ja.md)に沿って導入を依頼するか、直接インストールします。

```bash
pip install labmemo           # コア（PyYAML のみ）
pip install "labmemo[pdf]"    # PDF の頁テキスト抽出を追加（pypdf）
```

個人バンドル（`~/.labmemo/`）を初期化し、同梱の `SKILL.md` を利用するエージェントのスキルフォルダへ配置して、プロジェクトを登録します。

```bash
labmemo init --language ja
mkdir -p ~/.claude/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "触媒反応の速度解析"
```

Codex CLI（`~/.agents/skills/labmemo/SKILL.md`）・Antigravity・プラグイン導入、チーム共有（`labmemo init DIR` と `labmemo bundle add DIR`）、極小 hook 設定、旧形式からの移行は[ガイド](docs/guide.ja.md)を参照してください。


## 使い方

エージェントには、たとえば次のように依頼します。

> catalyst-study の決定として、反応速度の測定を 298 K の水溶媒で行うことを記録してください。

> ほかのプロジェクトでは、反応溶媒についてどう決めましたか？

> この PDF を本棚に保存して、このプロジェクトとの関わりをメモしてください。

個人とチームでの運用、各ファイルの中身の書き方、極小hook設定、旧形式からの移行は[ガイド](docs/guide.ja.md)を、すべてのコマンド・OKF v0.3規約・hook上限は[参照資料](docs/reference.ja.md)を参照してください。


## ライセンス

`labmemo` skillはApache License 2.0で配布しています。[projectmem](https://github.com/riponcm/projectmem)（MIT License）に着想を得た設計と、[Open Knowledge Format（OKF v0.3）](https://github.com/open-knowledge-format/okf)への準拠を含みます。詳細は[LICENSE](LICENSE)と[NOTICE](NOTICE)を参照してください。


## ヘルプ

質問、不具合の報告、機能の要望は[Issues](https://github.com/t-0hmura/labmemo/issues)に投稿してください。
