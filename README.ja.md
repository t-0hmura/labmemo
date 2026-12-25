# `labmemo` skill v0.2.1

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest)

[English](README.md) | 日本語

研究チームで運用されている**AIエージェント**が、共用の、**プロジェクトをまたぐメモリ**（決定・規則・ノウハウ・資料）を**記録・想起**するための**skill**です。あるプロジェクトで作業するエージェントが、ほかのプロジェクトで決めたこと、試したこと、読んだ資料を調べられます。個人でも、研究室や10人規模までの研究チームでVaultを共有しても使えます。

研究プロジェクトの自律実行に向けた機能として、次を備えます。

- プロジェクトの記録：現状と制約（`AGENTS.md`）、ユーザーの言葉・前提・根拠を残す決定（`DECISIONS.md`）、作業の経緯と過去の失敗からの規則（`LOG.md`）を、プレーンなMarkdownファイルのまま保持
- hook：セッションの開始時と会話の圧縮後にプロジェクトの現状を、プロンプトが別のプロジェクトや資料に言及したときに1行の`file:line`参照を、対象のファイルを編集・実行する前に過去の失敗からの規則を提示
- 本棚：論文、学位論文、スライド、ポスター、レポート、申請書・様式と、独自の区分の資料を、要約・プロジェクトにかかわるメモ・抽出した本文と一緒に保存
- ローカル索引：英語・化学識別子・日本語の全文検索と、記録間の参照。個人利用では1つの索引、共用Vaultと隔離のNDA VaultではVaultごとの索引を使用
- チームでの共有：Gitや共有ファイルシステム上のVaultを通じて、各自のAIクライアントとアカウントはそのままに、決定・独自skill・知見のメモ・本棚を共有

labmemoは、CLI、skill、およびClaude Code・Codex CLI・Antigravity（`agy`）向けのhookからなります。LinuxとmacOSのPython 3.11以降で、標準ライブラリのみで動作します（`labmemo[pdf]`でPDFファイルのページの本文を抽出できます）。

<img src="docs/figures/overview.ja.svg" alt="左：各自の環境でClaude Code・Codex・agyを動かし、labmemo setupとjoinでAGENTS.mdと独自skillを接続する。中央：ローカルのSQLite索引（個人単独では1つ、共有時はVault別に自動分離）から3つの受動hookへ抜粋を渡し、search・showが横断検索の結果を返し、record・promoteがMarkdownを更新する。右：個人のプロジェクトと任意の共用Vault（skills/・共用project・拡張可能なbookshelf/）のファイルが唯一の正本となる。" width="820">


## 使用例

プロンプトが別のプロジェクトや本棚の資料に言及すると、hookがファイルの全文ではなく、1行の`file:line`参照をエージェントに渡します。

> 塩除去の前処理は `mol-prep` に揃えて。環外二重結合の扱いは Bemis-Murcko の論文（`10.1021/jm9602928`）にある？

```text
labmemo · Relevant references:
- [project] chem-lab/mol-prep · Standardized SMILES desalting and tautomer canonicalization (/shared/chem-lab/mol-prep/AGENTS.md:1)
- [paper] chem-lab/paper:paper/bemis-murcko-1996 · The Properties of Known Drugs. 1. Molecular Frameworks (/shared/chem-lab/bookshelf/paper/bemis-murcko-1996/SUMMARY.md:1)
```

---

何かを決めると、エージェントがユーザーの言葉の原文・前提・根拠とともに`DECISIONS.md`に記録し、labmemoがほかのプロジェクトの関連する有効な決定を示します。

> 評価は Bemis-Murcko の骨格分割で統一して

```text
Recorded solubility-qsar:D3 in /home/alice/work/solubility-qsar/DECISIONS.md:
D3 2026-12-25 · [骨格分割での評価] テスト評価にはランダム分割でなく Bemis-Murcko 骨格分割を使う · "評価は Bemis-Murcko の骨格分割で統一して"
  - depends: chem-lab/mol-prep:D-20261220-bob-4c1e
  - evidence: runs/split-check/README.md 表1（random RMSE 0.48 vs scaffold RMSE 0.61 logS）
  - by: alice
Related active decisions:
  - chem-lab/virtual-screen:D-20261218-carol-8a2b: 既知活性化合物と同じ Murcko 骨格を検証セットへ分離する
```


## インストール方法

AIエージェントに、[ガイド](docs/guide.ja.md)に沿って導入するよう依頼してください。

> https://github.com/t-0hmura/labmemo から labmemo をインストールし、このクライアントに接続して、このプロジェクトを登録してください。

研究室やチームでは、GitまたはNFS上のVaultを通じて記録を共有します。管理者と各メンバーの設定手順もガイドにあります。


## 使い方

クライアントを再起動し、登録したプロジェクトを開くか名前を挙げて、いつもどおり作業してください。hookが、プロジェクトの現状、プロンプトが言及した記録への参照、過去の失敗からの規則を、自動でエージェントに渡します。

エージェントには、たとえば次のように依頼します。

> solubility-qsar の決定として、Bemis-Murcko 骨格で評価することを記録してください。

> ほかのプロジェクトでは、データ分割についてどう決めましたか？

> この PDF を本棚に保存して、このプロジェクトとの関わりをメモしてください。

個人とチームでの運用、本棚、共用Vaultへの昇格、アンインストールは[ガイド](docs/guide.ja.md)を、すべてのコマンド・設定キー・hookは[参照資料](docs/reference.ja.md)を参照してください。


## ライセンス

`labmemo` skillは、Apache License 2.0で配布しています。[projectmem](https://github.com/riponcm/projectmem)（MIT License）に着想を得た設計を含みます。詳細は[LICENSE](LICENSE)と[NOTICE](NOTICE)を参照してください。


## ヘルプ

質問、不具合の報告、機能の要望は[Issues](https://github.com/t-0hmura/labmemo/issues)に投稿してください。
