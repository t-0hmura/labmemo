# labmemo — 個人・大学研究室・研究チームをまたぐMarkdown共有記憶基盤

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest)

[English](README.md) | 日本語 · [ガイド](docs/guide.ja.md) | [参照資料](docs/reference.ja.md)

**labmemo** は、手元の Markdown ファイル（`AGENTS.md`・`DECISIONS.md`・`LOG.md`）を唯一の正本としたまま、AI エージェント（**Claude Code**・**Codex CLI**・**Antigravity `agy`**）がプロジェクトをまたいで決定・再発防止の指示・資料・知見を想起・記録できるようにする共有記憶基盤です。個人の研究者、大学の研究室、企業の研究チーム（10 人規模まで）を想定しています。LLM の契約やクライアント環境は個人ごとに分離したまま、**`labmemo`** と **独自 `skills/` ＋ 共用 Markdown 記録** の 2 つを Git や共用ディスク（NFS 等）で共有できます。

研究プロジェクトの自律実行に向けた機能として、次の仕組みを備えています。

- プロジェクトごとの現状・今後の作業・制約（`AGENTS.md`）、ユーザーの言葉と前提・根拠を残す決定（`DECISIONS.md`）、作業経緯に加え、対象をプロジェクト相対パスで示す再発防止の指示（`LOG.md`）をプレーンテキストで保持
- ホストローカルの SQLite 索引（FTS5 全文検索＋参照グラフ `edges` 表）による英語・化学識別子・日本語熟語の高速検索（個人単独利用ではクリアランス設定不要で単一 DB で完結し、共用・NDA Vault 接続時のみ空間別に自動分離）
- セッション開始・圧縮後の現状と直前発言の復元、別プロジェクトや資料への言及時の 1 行参照（`file:line`）、編集・実行前の再発防止規則の提示（`agy` では次のモデル呼び出し時）を担う 3 つの受動 hook
- 論文や文献、資料のファイルを要約とプロジェクトにかかわるメモと一緒に保存した bookshelf（既定の 6 区分：論文 `paper`・博論/修論/卒論 `thesis`・スライド `slides`・ポスター `poster`・レポート/ゼミ資料/短報 `document`・事務資料/SOP/各種申請書や奨学金・研究費の申請書 `form` に加え、`--type <任意の区分>` で自由に区分を追加でき、標準ライブラリによる `.pptx` / `.docx` / `.xlsx` / `.html` / `.md` 本文抽出に対応）
- 新メンバーが 2 コマンドで参加できる `labmemo join` ＋ `labmemo setup`（3 クライアントへの独自 `skills/` 一括同期）と、POSIX/Git 権限に合わせて記録を共用 Vault へ反映する 2 モードの `labmemo promote`（既定の `inbox/` 提案＋管理者 `--accept`、および権限者向け `--direct`）

Linux と macOS の Python 3.11 以降で、標準ライブラリのみで動作します（任意の `pip install "labmemo[pdf]"` で PDF ページ抽出に対応）。

<img src="docs/figures/overview.ja.svg" alt="左：各自の環境でClaude Code・Codex・agyを動かし、labmemo setupとjoinでAGENTS.mdと独自skillを接続する。中央：ローカルのSQLite索引（個人単独では1つ、共有時はVault別に自動分離）から3つの受動hookへ抜粋を渡し、search・showが横断検索の結果を返し、record・promoteがMarkdownを更新する。右：個人のプロジェクトと任意の共用Vault（skills/・共用project・拡張可能なbookshelf/）のファイルが唯一の正本となる。" width="820">

## 使用例

プロンプトで別プロジェクトや共用本棚の資料に言及すると、hook が全文を詰め込まずに `file:line` 付きの 1 行参照だけを渡します。

> 塩除去の前処理は `mol-prep` に揃えて。環外二重結合の扱いは Bemis-Murcko の論文（`10.1021/jm9602928`）にある？

```text
labmemo · Relevant references:
- [project] chem-lab/mol-prep · Standardized SMILES desalting and tautomer canonicalization (/shared/chem-lab/mol-prep/AGENTS.md:1)
- [paper] chem-lab/paper:paper/bemis-murcko-1996 · The Properties of Known Drugs. 1. Molecular Frameworks (/shared/chem-lab/bookshelf/paper/bemis-murcko-1996/SUMMARY.md:1)
```

評価方針や計算条件を決めた際は、エージェントが `DECISIONS.md` にユーザーの言葉・前提決定・根拠をアトミックに追記し、他プロジェクトの関連決定も同時に提示します。

```bash
labmemo record decide solubility-qsar \
  "テスト評価にはランダム分割でなく Bemis-Murcko 骨格分割を使う" \
  "評価は Bemis-Murcko の骨格分割で統一して" \
  --title "骨格分割での評価" \
  --depends "chem-lab/mol-prep:D-20261220-bob-4c1e" \
  --evidence "runs/split-check/README.md 表1（random RMSE 0.48 vs scaffold RMSE 0.61 logS）"
```

```text
Recorded solubility-qsar:D3 in /home/alice/work/solubility-qsar/DECISIONS.md:
D3 2026-12-25 · [骨格分割での評価] テスト評価にはランダム分割でなく Bemis-Murcko 骨格分割を使う · "評価は Bemis-Murcko の骨格分割で統一して"
  - depends: chem-lab/mol-prep:D-20261220-bob-4c1e
  - evidence: runs/split-check/README.md 表1（random RMSE 0.48 vs scaffold RMSE 0.61 logS）
  - by: alice
Related active decisions:
  - chem-lab/virtual-screen:D-20261218-carol-8a2b: 既知活性化合物と同じ Murcko 骨格を検証セットへ分離する
```

## クイックスタート

### 個人の導入手順（クリアランス設定不要）

個人単独で使う場合は Vault 分離やクリアランスの設定は一切不要で、インストール後は下の `labmemo` 4 コマンドだけで完結します。

```bash
uv tool install labmemo                 # pipx install labmemo / pip install labmemo も可
labmemo init --language ja
labmemo project add ~/work/solubility-qsar
labmemo setup all --apply               # 個別指定も可: claude | codex | agy
labmemo check
```

### 研究室・研究チームでの共有手順

1. 管理者が共用 Vault（Git リポジトリまたは NFS 共用領域）を 1 回初期化します。`.labmemo/config.json`・`skills/`・`bookshelf/`・`knowledge/` と、sticky 権限 `03775` の提案箱 `inbox/` が作成されます。

```bash
labmemo init --shared /shared/chem-lab --language ja
labmemo join /shared/chem-lab
labmemo --space chem-lab project add /shared/chem-lab/mol-prep
```

2. 各メンバーは `join` と `setup` の 2 コマンドで参加し、自分のクライアントに 3 つの受動 hook を登録して共用 `skills/` を一括同期します。

```bash
labmemo join /shared/chem-lab --language ja
labmemo setup all --apply
```

個人利用と統一 Vault 共有の運用手順・記録の 2 モード昇格・6 区分＋任意拡張の本棚・安全な解除手順は [docs/guide.ja.md](docs/guide.ja.md) を参照してください。全 10 コマンドと設定キーの仕様は [docs/reference.ja.md](docs/reference.ja.md) にまとめています。

## ライセンス

Apache License 2.0 で配布しています。[projectmem](https://github.com/riponcm/projectmem)（MIT License）に着想を得た設計を含みます。詳細は [LICENSE](LICENSE) と [NOTICE](NOTICE) を参照してください。
