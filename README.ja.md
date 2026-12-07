# memo-cross — AIエージェントのための、プロジェクトをまたぐ共有メモリ

[![License](https://img.shields.io/github/license/t-0hmura/memo-cross)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/memo-cross)](https://github.com/t-0hmura/memo-cross/releases/latest)

[English](README.md) | 日本語

**AIエージェント**が、プロジェクトごとの**決定・規則・ノウハウ**を記録（record）し、**プロジェクトをまたいで**想起（recall）するためのツールです。各プロジェクトの記録は決まった形のMarkdownのファイルです。memo-crossは、すべてのプロジェクトの記録と、プロジェクトに共通する資料から、ひとつの索引を作ります。共通の資料は、すべてのプロジェクトまたは研究分野ごとに守る規則、作業の手順を書いたskill、論文とそのPDFを集めた論文の棚、使う手法やソフトウェアについての知識のファイルとノートです。そのため、あるプロジェクトで作業するエージェントは、ほかのプロジェクトで決めたこと、試したこと、読んだことを調べられます。Claude CodeやCodexが自分で読み込む指示ファイル（`CLAUDE.md` や `AGENTS.md`）に加えて、別のプロジェクトの状態、ユーザーの言葉を添えた決定、道具を使う直前の作業の規則、会話が圧縮される前にユーザーが述べたことをエージェントに渡します。

hook、コマンド、skillからなり、プロジェクトのファイル（`AGENTS.md`、`DECISIONS.md`、`LOG.md`）をそのまま読み書きします。hookは一部の記録だけをエージェントに渡し、残りはエージェントがコマンドで調べます。embeddingのモデル、ベクトルデータベース、サーバーは使わず、POSIXのシステムとPython 3.11以降の標準ライブラリだけで動きます。

<img src="docs/figures/overview.ja.svg" alt="ユーザーがエージェントに指示し、エージェントはユーザーに質問する。A：エージェントは memo-cross record で決定・却下・LOG項目・incidentを、memo-cross note でノウハウと規則の案を記録する。AGENTS.md には現状・今後の作業・制約、DECISIONS.md には決定とユーザーの言葉と却下した案、LOG.md には作業の経緯・incident・完了した作業、store にはノウハウ・規則の案・メモが入る。これらのファイルはプロジェクトごとにある。プロジェクト横断の索引は、これらのファイルと、プロジェクト共通の規則（全体・分野別）・skill（作業の手順）・論文の棚（論文とPDF）・知識（知見とメモ）から作る。B：1つのsessionで、hookは、作業開始時にプロジェクトの状態、記録への言及時に1件1行の参照、道具を使う直前に作業の規則、質問の直前に該当する記録、圧縮の後に想起済みの状態・規則とユーザーの発言の原文を再び加える。残りは、エージェントが recall、search、read で調べる。" width="830">


## インストール方法

AIエージェントに、「https://github.com/t-0hmura/memo-cross をインストールして」と指示してください。[このドキュメント](docs/setup.ja.md)の手順でインストールし、hookとskillをclientに接続できます。その後はclientを再起動し、promptにプロジェクトの名前を入れて、いつもどおり作業します。何かを決めると、エージェントが記録します。

memo-crossはPyPIからもインストールできます：

```bash
pip install memo-cross
```

[docs/quickstart.ja.md](docs/quickstart.ja.md)では、見本のプロジェクトを使って、エージェントに渡る内容の確認と最初の決定の記録までを5つの手順で試せます。


## 仕組み

**プロジェクトの作業を始めるとき。** promptにプロジェクトの名前が出るか、道具がそのプロジェクトのファイルに書き込むと、hookはプロジェクトの状態（目的、新しい現状2項目、今後の作業、制約）をエージェントに渡します。

> petase-path の TS 探索を続けよう。

```text
memo-cross：project petase-path の状態（~/work/petase-path/AGENTS.md） · 更新 2026-11-26
記録と file・code、決定、制約の食い違いは報告が必要
# petase-path — PETase の反応経路

## 目的と結論
PETase の反応経路を MLIP で求め（TS・IRC）、障壁を DFT の一点計算で出す。

## 現状
- 2026-11-26：MLIP の scan で TS の候補が 3 つ得られた。
- 2026-11-24：petase-md の snapshot から cluster model を切り出した。

## 今後の作業
1. TS の候補をそれぞれ IRC で確認する。
2. 古い cluster model の試験の計算を消す。

## 本 project 固有の制約
S1 cluster model の固定原子の一覧を全部の計算で使う（~/work/petase-path/model/frozen_atoms.txt）。
有効な決定 2 件。一覧は `memo-cross search "" -p petase-path -k decision`、本文は ~/work/petase-path/DECISIONS.md を D の番号で参照
```

**promptにほかの記録の名前が出たとき。** 別のプロジェクト、棚の論文、知識のファイル、skill、決定の番号については、それを指す1行だけを渡します。エージェントは、作業に必要なときにそのファイルを読みます。

> プロトン化状態は petase-md に合わせて。MACE の論文（arXiv 2206.07697）は参考になる？

```text
memo-cross：参照（使用前に path を参照）
- project petase-md · PET の断片が結合した PETase の MD を流す · 発言に名前が出た別の project。track ~/work/petase-md/AGENTS.md · 2026-11-22
- 棚にある論文 Batatia_et_al_2022_mace · MACE: Higher Order Equivariant Message Passing Neural Networks for Fas · ~/papers/mlip/Batatia_et_al_2022_mace/ABSTRACT.md · 2026-11-22
```

**道具を使う直前。** ある種類の作業（たとえば `sbatch` の実行）に場面を定義しておくと（定義の方法は[docs/reference.ja.md](docs/reference.ja.md#hook)）、hookは、その場面に当たる最初の道具の呼び出しの直前に場面の規則の全文を渡し、その後は規則が対象とする呼び出しのたびに、1規則1行で指示だけを渡します。

**ユーザーへの質問の直前。** 記録済みの決定で答えが出ている質問をエージェントが出そうとすると、hookはその質問を1回だけ差し戻し、決定の行を示します。

```text
memo-cross：この質問に関わる記録（ユーザーの返答とは別）。先に参照し、答えがあれば質問は不要。まだ必要なら同じ質問を再送（2 回目は通過）
- 決定 petase-path:D2 · 2026-11-24 障壁を報告する前に、TS を毎回 IRC で確認する · ~/work/petase-path/DECISIONS.md:5
```

**会話が圧縮された後。** clientが長い会話を圧縮すると、hookは、そのsessionでユーザーが述べたことを原文のまま戻し、作業中のプロジェクトの短い状態も渡します。ユーザーの発言に関わる制約は全文で、ほかは冒頭の句だけを示します。

**エージェントにさらに記録が必要なとき。** エージェントはshellから `memo-cross recall`、`memo-cross search`、`memo-cross sessions` を実行して、ほかのプロジェクト、共通の規則、skill、論文、過去のsessionを調べます。

**何かを決めたとき。** エージェントが記録します。memo-crossはその決定をユーザーの言葉とともに `DECISIONS.md` に書き、同じ話題の今の決定と、ほかのプロジェクトの同じ主題の決定を返します。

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

エージェントが自分で選んだことは `--by agent` を付けて記録し、その行は、ユーザーの言葉の代わりに `（agent が選択）` で終わります。

**記録が古くなったとき。** memo-crossは、記録を自動では書き換えません。`memo-cross reconcile` が照合が必要な記録（存在しないpathを指す記録、記録より後に変わったファイルを指す記録、180日より古い決定）を一覧にし、エージェントが1件ずつファイルと照合して修正を提案します。

```text
petase-path:S1	未記録	存在しない path: ~/work/petase-path/model/frozen_atoms.txt	~/work/petase-path/AGENTS.md:14
```


## ファイル

memo-crossが読み書きするのは普通のMarkdownです。そこから作る検索用の索引は、いつでも作り直せます。ファイルは、これまでどおり読み、編集し、版を管理できます。

```markdown
<!-- AGENTS.md：プロジェクトの track -->
## 目的と結論
PETase の反応経路を MLIP で求め（TS・IRC）、障壁を DFT の一点計算で出す。
## 現状
- 2026-11-26：MLIP の scan で TS の候補が 3 つ得られた。
## 今後の作業
1. TS の候補をそれぞれ IRC で確認する。
## 本 project 固有の制約
S1 cluster model の固定原子の一覧を全部の計算で使う。

<!-- DECISIONS.md：決定 1 件が 1 行。ユーザーの言葉を添える -->
## 経路
D1 2026-11-20 · 経路は petase-md の snapshot から始める · 「MD から始めて」

<!-- LOG.md：日付つきの項目。新しい順 -->
## 2026-11-26 MLIP の scan で TS の候補が得られた
- 候補は 3 つ。まだ IRC で確認していない。
```

知識のファイル、Markdownのノート、論文の棚、clientの過去のsessionも読めます。論文の棚からは一覧を作り、PDFを全文検索できます。すべてのファイルと書式は[docs/records.ja.md](docs/records.ja.md)で説明しています。


## コマンド

エージェントは、記録を調べるときと書くときにコマンド（`memo-cross recall`、`search`、`read`、`record` など）を実行します。hookとコマンドの一覧は[docs/reference.ja.md](docs/reference.ja.md)にあります。


## 既存のプロジェクト

プロジェクトに `AGENTS.md` や `CLAUDE.md`、決定の記録、changelog、論文のフォルダが既にあっても、最初から作り直す必要はありません。手順と、エージェントに貼って渡せるpromptは[docs/migrate.ja.md](docs/migrate.ja.md)にあります。


## 制限

- memo-crossは語の一致で探し、embeddingは使いません。hookが自動で示すのは、promptや道具の呼び出しに、名前かキーワードの表の語が出た記録だけです。それ以外は、エージェントが作業に必要だと判断したときに、自分の語で `memo-cross search` や `recall` を実行して調べます（[docs/reference.ja.md](docs/reference.ja.md#hook)）。
- 質問の直前の照合は、まれにしか働きません。私たちのsession 8本では、124件の質問のうち3件を差し戻しました。
- memo-crossは各記録の日付を示し、照合が必要な記録を一覧にしますが、記録が正しいかは確認しません。
- 記録の書式と出力のpresetは、英語と日本語です。
- hookが動くのは、Claude CodeとCodexだけです。


## ライセンス

memo-crossは、Apache License 2.0 の下で配布されます。詳細は [LICENSE](LICENSE) と [NOTICE](NOTICE) を見てください。ファイルごとの失敗の警告と `memo-cross visualize` は、[projectmem](https://github.com/riponcm/projectmem)（MIT License）を土台にしています。


## ヘルプ

質問、問題の報告や機能の要望は、このリポジトリの[Issues](https://github.com/t-0hmura/memo-cross/issues)へお寄せください。
