# research-mem — AIエージェントのための、研究プロジェクトをまたぐ共有メモリ

[![License](https://img.shields.io/github/license/t-0hmura/research-mem)](LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/research-mem)](https://github.com/t-0hmura/research-mem/releases/latest)

[English](README.md) | 日本語

**AIエージェント**が、プロジェクトごとの**決定・規則・ノウハウ**を記録し、**研究プロジェクトをまたいで**想起するためのツールです。あるプロジェクトで作業するエージェントが、ほかのプロジェクトで以前に決めたこと、試したこと、読んだ論文を調べられます。

研究プロジェクトの自律実行に向けた機能として、次を備えます。

- プロジェクトの記録：現状・今後の作業・制約（`AGENTS.md`）、決定とユーザーの言葉（`DECISIONS.md`）、作業の経緯と失敗（`LOG.md`）をMarkdownのまま索引化
- 共通の規則とskill：全体・分野別の規則と作業の手順を、道具を使う直前にその呼び出しに当たる分だけ提示
- 失敗からの指示：過去のincidentに付けた指示を、対象のファイルや対象のディレクトリの中のファイルに書き込む・実行するときと、道具の呼び出しが失敗した直後に提示
- bookshelf：論文や文献、資料のファイルを、要約とプロジェクトにかかわるメモと一緒に保存
- 知識：プロジェクトをまたぐ知見とメモ
- 想起：作業の開始時と圧縮の後に、プロジェクトの状態とユーザーの発言の原文をhookがセッションに追加

Claude Code・Codex・agyのhook、コマンド、skillからなり、LinuxとmacOSのPython 3.11以降があれば標準ライブラリのみで動作します。

設定や出力には2つの用語が登場します。*track*は各プロジェクトの`AGENTS.md`、*harness*は複数のプロジェクトを束ねる既存の作業環境を指します。既存環境の移行手順は[docs/migrate.ja.md](docs/migrate.ja.md)を参照してください。

<img src="docs/figures/overview.ja.svg" alt="ユーザーがエージェントに指示し、エージェントはユーザーに質問する。A：エージェントは research-mem record で決定・却下・LOG項目・incidentを、research-mem note でノウハウと規則の案を記録する。AGENTS.md には現状・今後の作業・制約、DECISIONS.md には決定・ユーザーの言葉・却下した案、LOG.md には作業の経緯・incident・完了した作業、store にはノウハウ・規則の案・メモが入る。これらのファイルはプロジェクトごとにある。プロジェクト横断の索引は、これらのファイルと、プロジェクト共通の規則（全体・分野別）・skill（作業手順）・bookshelf（論文とPDF）・知識（知見とメモ）から作られる。B：1つのセッション内で、hookは作業開始時にプロジェクトの状態を、記録への言及時に1件1行の参照を、ツールを使う直前に作業の規則を追加する。会話の圧縮後には、想起済みの状態・規則とユーザー発言の原文を再度追加する。それ以外は、エージェントが recall、search、read で調べる。" width="830">


## 使用例

プロンプトに別のプロジェクトや論文の名前が含まれると、hookがその記録を指す1行の参照をエージェントに渡します。

> プロトン化状態は petase-md に合わせて。MACE の論文（arXiv 2206.07697）は参考になる？

```text
research-mem：参照（使用前に path を参照）
- project petase-md · PET の断片が結合した PETase の MD を流す · 発言に名前が出た別の project。track ~/work/petase-md/AGENTS.md · 2026-11-22
- 本棚にある論文 Batatia_et_al_2022_mace · MACE: Higher Order Equivariant Message Passing Neural Networks for Fas · ~/papers/mlip/Batatia_et_al_2022_mace/ABSTRACT.md · 2026-11-22
```

---

デフォルトでは、エージェントは決定をユーザーの言葉とともに`DECISIONS.md`に記録します。その際、research-memは同じ話題に関する現在の決定と、別プロジェクトにおける同じ主題の決定を提示します。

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

```bash
uv tool install research-mem        # pipx install research-mem、pip install research-mem でも入る
research-mem init --language ja
```

続いて、hookとskillをクライアントに接続します。6ステップの導入ガイドは[docs/quickstart.ja.md](docs/quickstart.ja.md)、プラグインや手動での設定手順は[docs/setup.ja.md](docs/setup.ja.md)を参照してください。また、AIエージェントに「https://github.com/t-0hmura/research-mem をインストールして」と指示して導入することもできます。

この手順は[0.3.0](docs/reference.ja.md#030-の変更点)向けです。インストール済みのバージョンは`research-mem --version`で確認できます。プロジェクトを登録したら`research-mem check`を実行してください。なお、`"write_project_files": false`に設定すると、新しい決定とincidentはstoreに保存されます。


## 使い方

クライアントを再起動し、プロンプトにプロジェクト名を入れて、いつもどおり作業してください。hookが作業開始時にプロジェクトの状態を、ツールを使う直前に作業の規則を、会話の圧縮後にユーザーの発言を渡します。

サンプルプロジェクトで試す手順は[docs/quickstart.ja.md](docs/quickstart.ja.md)、既存プロジェクトの移行は[docs/migrate.ja.md](docs/migrate.ja.md)、hookとコマンドの一覧は[docs/reference.ja.md](docs/reference.ja.md)を参照してください。


## ライセンス

research-memはApache License 2.0の下で配布されています。[projectmem](https://github.com/riponcm/projectmem)（MIT License）を基にしたコードを含みます。詳細は[LICENSE](LICENSE)と[NOTICE](NOTICE)を参照してください。


## ヘルプ

質問、問題の報告、機能の要望は[Issues](https://github.com/t-0hmura/research-mem/issues)へお寄せください。
