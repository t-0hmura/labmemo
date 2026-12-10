# research-mem — AIエージェントのための、研究プロジェクトをまたぐ共有メモリ

[![License](https://img.shields.io/github/license/t-0hmura/research-mem)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/research-mem)](https://github.com/t-0hmura/research-mem/releases/latest)

[English](README.md) | 日本語

**AIエージェント**が、プロジェクトごとの**決定・規則・ノウハウ**を記録し、**研究プロジェクトをまたいで**想起するためのツールです。あるプロジェクトで作業するエージェントが、ほかのプロジェクトで以前に決めたこと、試したこと、読んだ論文を調べられます。

各プロジェクトの記録はMarkdown（`AGENTS.md`、`DECISIONS.md`、`LOG.md`）のまま索引化され、共通の規則・skill・本棚の論文も同じ索引から引けます。Claude Code・Codex・agyのhook、コマンド、skillからなり、Python 3.11以降の標準ライブラリだけで動作します。

<img src="docs/figures/overview.ja.svg" alt="ユーザーがエージェントに指示し、エージェントはユーザーに質問する。A：エージェントは research-mem record で決定・却下・LOG項目・incidentを、research-mem note でノウハウと規則の案を記録する。AGENTS.md には現状・今後の作業・制約、DECISIONS.md には決定・ユーザーの言葉・却下した案、LOG.md には作業の経緯・incident・完了した作業、store にはノウハウ・規則の案・メモが入る。これらのファイルはプロジェクトごとにある。プロジェクト横断の索引は、これらのファイルと、プロジェクト共通の規則（全体・分野別）・skill（作業の手順）・bookshelf（論文とPDF）・知識（知見とメモ）から作る。B：1つのsessionで、hookは作業開始時にプロジェクトの状態、記録への言及時に1件1行の参照、道具を使う直前に作業の規則を加える。圧縮後には、想起済みの状態・規則とユーザーの発言の原文を再び加える。残りは、エージェントが recall、search、read で調べる。" width="830">


## 使用例

promptに別のプロジェクトや論文の名前が出ると、hookがその記録を指す1行をエージェントに渡します。

> プロトン化状態は petase-md に合わせて。MACE の論文（arXiv 2206.07697）は参考になる？

```text
research-mem：参照（使用前に path を参照）
- project petase-md · PET の断片が結合した PETase の MD を流す · 発言に名前が出た別の project。track ~/work/petase-md/AGENTS.md · 2026-11-22
- 本棚にある論文 Batatia_et_al_2022_mace · MACE: Higher Order Equivariant Message Passing Neural Networks for Fas · ~/papers/mlip/Batatia_et_al_2022_mace/ABSTRACT.md · 2026-11-22
```

---

何かを決めると、エージェントがユーザーの言葉とともに `DECISIONS.md` に記録し、同じ話題の現在の決定と、ほかのプロジェクトの同じ主題の決定を示します。

> 障壁は ωB97M-V/def2-TZVPD の一点計算で出して。

```text
同じ話題（## 経路）の今の決定 2 件（置き換えるなら --replaces D<n>）：
  D2 2026-11-24 · 障壁を報告する前に、TS を毎回 IRC で確認する · 「TS は毎回 IRC で確認して」
  D1 2026-11-20 · 経路は petase-md の snapshot から始める · 「MD から始めて」
DECISIONS.md に足した行（~/work/petase-path/DECISIONS.md）：
D3 2026-11-28 · 障壁は ωB97M-V/def2-TZVPD の一点計算で出す · 「障壁は ωB97M-V/def2-TZVPD の一点計算で出して。」
ほかの project の同じ主題の決定（有効な行。語の一致で選んだ候補）：
mlip-bench D1 ~/work/mlip-bench/DECISIONS.md:4 参照の計算の水準は ωB97M-V/def2-TZVPD にする · 「学習データと同じ水準で」
```


## インストール方法

AIエージェントに「https://github.com/t-0hmura/research-mem をインストールして」と指示してください。[docs/setup.ja.md](docs/setup.ja.md)の手順に従って、hookとskillをclientに接続します。PyPIからは `pip install research-mem` でインストールできます。


## 使い方

clientを再起動し、promptにプロジェクト名を入れて、いつもどおり作業してください。hookは、作業開始時にプロジェクトの状態を、道具を使う直前に作業の規則を、会話の圧縮後にユーザーの発言を渡します。

見本のプロジェクトで試す手順は[docs/quickstart.ja.md](docs/quickstart.ja.md)、既存のプロジェクトの移行は[docs/migrate.ja.md](docs/migrate.ja.md)、hookとコマンドの一覧は[docs/reference.ja.md](docs/reference.ja.md)にあります。


## ライセンス

research-memは、Apache License 2.0 の下で配布されます。[projectmem](https://github.com/riponcm/projectmem)（MIT License）を基にしたコードを含みます。詳細は [LICENSE](LICENSE) と [NOTICE](NOTICE) を参照してください。


## ヘルプ

質問、問題の報告や機能の要望は [Issues](https://github.com/t-0hmura/research-mem/issues) へお寄せください。
