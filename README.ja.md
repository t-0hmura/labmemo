# labmemo — AIエージェントのための、研究プロジェクトをまたぐ共有メモリ

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/blob/main/LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest)

[English](https://github.com/t-0hmura/labmemo/blob/main/README.md) | 日本語

**AIエージェント**が、プロジェクトごとの**決定・規則・ノウハウ**を記録し、**研究プロジェクトをまたいで**想起するためのツールです。あるプロジェクトで作業するエージェントが、ほかのプロジェクトで以前に決めたこと、試したこと、読んだ論文を調べられます。

研究プロジェクトの自律実行に向けた機能として、次を備えます。

- プロジェクトの記録：現状・今後の作業・制約（`AGENTS.md`）、決定とユーザーの言葉（`DECISIONS.md`）、作業の経緯と失敗（`LOG.md`）をMarkdownのまま索引化
- 共通の規則とskill：全体・分野別の規則と作業の手順のうち、道具の呼び出しに当たる分だけをhookが提示。選んだ操作は、規則を読むまで1回止める
- 失敗からの指示：過去のincidentに付けた指示を、対象のファイルに書き込む・実行する前に1回止めて提示。ディレクトリへの指示は呼び出しと一緒に、エラーへの指示は失敗の直後に提示
- bookshelf：論文や文献、資料のファイルを、要約とプロジェクトにかかわるメモと一緒に保存
- 知識：プロジェクトをまたぐ知見とメモ（個人の記録と研究室などの共用の記録を分けて管理可能）
- 想起：作業の開始時と圧縮の後に、プロジェクトの状態とユーザーの発言の原文をhookがセッションに追加

Claude Code・Codex・agyのhook、コマンド、skillからなり、LinuxとmacOSのPython 3.11以降があれば標準ライブラリのみで動作します。

<img src="https://raw.githubusercontent.com/t-0hmura/labmemo/main/docs/figures/overview.ja.svg" alt="ユーザーがエージェントに指示し、エージェントはユーザーに質問する。エージェントは labmemo record で project の決定・却下・経緯・incident を、labmemo note で共通の記録にノウハウと規則の案を記録する。索引は各 project のファイルと、共通の規則・skill・本棚（論文と資料）・知識から作られる。hook は作業開始時に project の現状を、記録への言及時に 1 行の参照を、道具の呼び出し時に作業別の規則を、会話の圧縮後に project の現状と保存した発言を追加する。ほかの記録はエージェントが recall、search、read で調べる。" width="830">


## 使用例

プロンプトに別のプロジェクトや論文の名前が含まれると、hookがその記録を指す1行の参照をエージェントに渡します。

> 重複 SMILES の集約は mol-prep に合わせて。D-MPNN の論文（arXiv 1904.01561）の分割設定も確認して。

```text
labmemo：参照（使用前に path を参照）
- project mol-prep · SMILES の標準化、RDKit による塩除去、重複化合物の集約を行う · 発言に名前が出た別の project。現状の file ~/work/mol-prep/AGENTS.md · 2026-12-24
- 本棚の資料 Yang_et_al_2019_dmpnn · Yang K 2019 Analyzing Learned Molecular Representations for Property P · ~/papers/cheminfo/Yang_et_al_2019_dmpnn/ABSTRACT.md · 2026-12-24
```

---

デフォルトでは、エージェントは決定をユーザーの言葉とともに`DECISIONS.md`に記録します。その際、labmemoは同じ話題に関する現在の決定と、別プロジェクトにおける同じ主題の決定を提示します。

> 評価はランダムではなく Murcko 骨格分割で出して。

```text
同じ話題（## 評価）の今の決定 2 件（置き換えるなら --replaces D<n>）：
  D2 2026-11-24 · ベースラインの特徴量は 2048 bit・半径 2 の Morgan fingerprint（ECFP4）にする · 「ベースラインは 2048 bit の ECFP4 で」
  D1 2026-11-20 · 入力構造は mol-prep の標準化済み SMILES（~/work/mol-prep/data/clean_v1.parquet）を使う · 「前処理は mol-prep に揃えて」
DECISIONS.md に足した行（~/work/solubility-qsar/DECISIONS.md）：
D3 2026-12-24 · 評価の分割は Bemis-Murcko 骨格分割にする · 「評価はランダムではなく Murcko 骨格分割で出して。」
ほかの project の同じ主題の決定（有効な行。語の一致で選んだ候補）：
virtual-screen D1 ~/work/virtual-screen/DECISIONS.md:4 モデルの採用基準は Bemis-Murcko 骨格分割での評価 RMSE とする · 「骨格分割の RMSE でモデルを選んで」
```

決定には、根拠と見直す条件も付けられます。決定に反する証拠が出たときは、`record challenge`で異議を付けます。その後の参照には異議があることが表示され、ユーザーが判断するまで、ほかの決定の前提にはできません。

## インストール方法

```bash
uv tool install labmemo        # pipx install labmemo、pip install labmemo でも入る
labmemo init --language ja
```

続いて、hookとskillをクライアントに接続します。6ステップの導入ガイドは[docs/quickstart.ja.md](https://github.com/t-0hmura/labmemo/blob/main/docs/quickstart.ja.md)、プラグイン・手動設定・個人用と共用用の分離は[docs/setup.ja.md](https://github.com/t-0hmura/labmemo/blob/main/docs/setup.ja.md)を参照してください。また、AIエージェントに「https://github.com/t-0hmura/labmemo をインストールして」と指示して導入することもできます。

プロジェクトを登録したら`labmemo check`を実行してください。`"write_project_files": false`に設定すると、新しい決定とincidentは共通の記録に保存されます。

この手順はlabmemo 0.1.2向けです。インストール済みのバージョンは`labmemo --version`で確認できます。


## 使い方

クライアントを再起動し、プロンプトにプロジェクト名を入れて、いつもどおり作業してください。hookが作業開始時にproject の現状を、ツールの呼び出しに当たる作業別の規則を、会話の圧縮後にユーザーの発言を渡します。

サンプルプロジェクトで試す手順は[docs/quickstart.ja.md](https://github.com/t-0hmura/labmemo/blob/main/docs/quickstart.ja.md)、既存プロジェクトの移行は[docs/migrate.ja.md](https://github.com/t-0hmura/labmemo/blob/main/docs/migrate.ja.md)、hookとコマンドの一覧は[docs/reference.ja.md](https://github.com/t-0hmura/labmemo/blob/main/docs/reference.ja.md)を参照してください。基本原則、内部構成、信頼境界は[docs/PRODUCT.ja.md](https://github.com/t-0hmura/labmemo/blob/main/docs/PRODUCT.ja.md)、[docs/DESIGN.ja.md](https://github.com/t-0hmura/labmemo/blob/main/docs/DESIGN.ja.md)、[docs/SECURITY.ja.md](https://github.com/t-0hmura/labmemo/blob/main/docs/SECURITY.ja.md)にまとめています。


## ライセンス

labmemoはApache License 2.0の下で配布されています。[projectmem](https://github.com/riponcm/projectmem)（MIT License）を基にしたコードを含みます。詳細は[LICENSE](https://github.com/t-0hmura/labmemo/blob/main/LICENSE)と[NOTICE](https://github.com/t-0hmura/labmemo/blob/main/NOTICE)を参照してください。


## ヘルプ

質問、問題の報告、機能の要望は[Issues](https://github.com/t-0hmura/labmemo/issues)へお寄せください。
