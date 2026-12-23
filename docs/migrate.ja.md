# 既存プロジェクトの取り込み

[English](migrate.md) | 日本語

すでに `AGENTS.md` や `CLAUDE.md`、決定の記録、changelog、論文フォルダがあるプロジェクトを labmemo に取り込む手順です。labmemo は所定の書式の Markdown を読み込むため、ファイルの種類ごとに書式を整えていきます。labmemo 自体は何も削除しませんが、この手順では既存ファイルを編集するため、別ブランチで作業するかバックアップを残してください。以下の例は日本語設定（`"language": "ja"`）の書式です。英語の書式は [英語版](migrate.md) を参照してください。

## エージェントへの依頼

この作業はエージェントに任せられます。以下のプロンプト内のパスを自分の環境に合わせて書き換え、貼り付けてください。

> labmemo の docs/migrate.ja.md を読んで、~/work/petase-md のプロジェクトを labmemo に取り込んで。既存のファイルは残して。変更する前に計画を見せて。各決定の日付と私の言葉は、元のメモから取って。最後に `labmemo check --records` を実行して、表示された内容を教えて。

## プロジェクトに必要なファイルと設定

プロジェクトのルートに次の 3 つのファイルを置き、設定ファイルに 1 項目を登録します。

| ファイル | labmemo が読み込む書式 |
|---|---|
| `AGENTS.md` | project の現状を記すファイル。`## 目的と結論`、`## 現状`、`## 今後の作業`、`## 本 project 固有の制約` の各節を設けます。 |
| `DECISIONS.md` | `## 決定` または話題ごとの見出しの下に、`D<n> YYYY-MM-DD · 本文 · 「言葉」` の形式で決定を 1 件 1 行で書きます。 |
| `LOG.md` | 項目ごとに `## YYYY-MM-DD 題` の見出しで 1 つの節を書きます。 |

不足しているファイルは `labmemo check` で確認できます。`DECISIONS.md` がない状態では、`labmemo record` は決定を書き込みません。まずは `labmemo add` を実行してください。設定にプロジェクトが登録され、見出しのみの 2 ファイルが作成されます。

```bash
labmemo add ~/work/petase-md
```

```text
labmemo：/home/you/work/petase-md を petase-md として /home/you/.config/labmemo/config.json に登録
labmemo：/home/you/work/petase-md/DECISIONS.md を作成
labmemo：/home/you/work/petase-md/LOG.md を作成
```

`--name` を指定しない場合、プロジェクト名にはディレクトリ名が使われます。見出しは設定の `language` に従って作成されます。既存のファイルや設定内の他の項目は変更されません。

見つけにくい記録には、`labmemo record keywords ID "a, b"` で別の検索語を追加できます。

書式の詳細は [records.ja.md](records.ja.md) を参照してください。

## 形式の異なる project の現状

**`CLAUDE.md` のみのプロジェクト。** プロジェクトの記述を `AGENTS.md` に移し、`CLAUDE.md` の内容は `@AGENTS.md` の 1 行だけにします。Claude Code はこの行から project の現状を読み込み、Codex は `AGENTS.md` を直接読み込みます。

**見出しが異なる場合。** hook が出力するのは、目的・現状・今後の作業・制約の各節です。他の見出しの節はそのままファイルに残ります。見出し名が異なる節をこれら 4 節として読み込ませる方法は 2 つあります。

1 つ目は、見出しを `## 目的と結論`、`## 現状`、`## 今後の作業`、`## 本 project 固有の制約` に変更する方法です。プロジェクトごとに見出しが異なる場合はこちらが適しています。

2 つ目は、設定の `words` で見出しを対応づける方法です。この設定は全プロジェクトに適用されるため、すべてのプロジェクトで共通の見出しを使っている場合に向いています。

```json
{
  "language": "ja",
  "words": {"track_purpose": "概要", "track_state": "今の状態", "track_todo": "やること", "track_constraints": "決まり"}
}
```

`words` の他のキーについては [setup.ja.md](setup.ja.md#既存の記録) を参照してください。

**現状の項目。** 各項目は `- 2026-11-22：200 ns の本計算を 3 本終えた。` のように日付で始まる箇条書きにします。hook は最新の 2 項目を出力します。

**制約。** 各制約には `S1 本計算の軌跡は消さない（ほかの project が読む）。` のように番号を付けます。番号のない制約は `labmemo check --records` で報告されます。

```text
問題：~/work/petase-md/AGENTS.md:13	形に合わない行（本 project 固有の制約）	- 本計算の軌跡は消さない（ほかの project が読む）。
```

## メモ、既存の記録、会話ログにある決定

決定は `DECISIONS.md` に 1 件 1 行で記録し、番号、日付、決定内容、「」で囲んだユーザーの言葉を書きます。元のファイルはそのまま残して構いません。

**過去の決定。** この書式で、決定日の古い順に `DECISIONS.md` へ記入します。決定を記録したファイルからは日付とタイトルを取り、理由を述べた一文を引用します。

```markdown
## 設定
D1 2026-10-02 · 力場は ff14SB、水は TIP3P にする（docs/adr/0001-force-field.md） · 「前の計算と同じ設定で」
```

**前の決定の置き換え。** 本文を `D<n> を置き換え：` で始めます。これにより前の決定は無効になり、以下の 2 つ目のコマンドを実行すると、無効になった行が `log/decisions_replaced.md` へ移動します。

```bash
printf 'D2 2026-11-05 · D1 を置き換え：力場は ff19SB、水は OPC にする · 「ff19SB には OPC」\n' >> DECISIONS.md
labmemo record index petase-md --move-replaced
labmemo history petase-md D2
```

**会話ログにある決定。** `labmemo sessions -q TEXT` を使うと、Claude Code の過去のセッションからユーザーの発言を検索できます。Codex のセッションを検索するには `--codex` を付けます。見つかった決定をエージェントに日付付きで一覧化させ、エージェントが書き込む前に確認してください。

**今後の決定。** 新しい決定は `labmemo record decide` で記録します。番号と日付が自動で付き、同じ `##` 見出しの下にある有効な決定が表示されます。新しい話題の決定を記録する前に、対応する見出しを追加します。

```bash
labmemo record decide petase-md "本計算は 1 本 200 ns 流す" "毎回 200 ns まで流して" --topic 設定
```

## changelog や日誌から `LOG.md` への移行

`LOG.md` では項目ごとに 1 つの節を設け、各見出しを日付で始めます。既存の changelog や日誌の見出しをこの書式に書き換えてください。

```markdown
## 2026-11-01 プロトン化状態の設定
- 触媒の His を HID にした。

## 2026-10-10 系の作成
- PET の断片が結合した PETase の系を組んだ。
```

labmemo は新しい項目を先頭に追加します。`labmemo nightly --apply` を実行すると前月以前の節が `log/YYYY-MM.md` へ移動しますが、移動後も `labmemo search` で検索できます。

## 複数のプロジェクト

設定ファイルを新しく作るときに `labmemo init --harness ~/work` を実行すると、既存の作業環境を種類が `"harness"` の source として追加します。ファイルの配置は [records.ja.md](records.ja.md#ほかの-source) を参照してください。

各プロジェクトは設定の `sources` に 1 件ずつ登録します。`labmemo add` で追加するほか、手動で記述しても構いません。`aliases`（`labmemo add` では `--alias`）には、プロンプト内でそのプロジェクトを指す際に使う別名を指定します。

```json
{
  "language": "ja",
  "sources": [
    {"type": "project", "name": "petase-path", "root": "~/work/petase-path", "aliases": ["PETase path", "TS 探索"]},
    {"type": "project", "name": "petase-md", "root": "~/work/petase-md"},
    {"type": "project", "name": "mlip-bench", "root": "~/work/mlip-bench"}
  ],
  "exclude_paths": ["~/work/petase-md/private"]
}
```

labmemo は、プロジェクトのルートにある日付付きの作業ディレクトリ（`20261120_ts_scan/` など）内の `README.md` や報告も読み込みます。読み込ませない場合は、そのプロジェクトの設定に `"dated": false` を追加します。

## メモと論文

**メモと知識のファイル。** `markdown` ソースは、ルート配下のすべての `.md` ファイルから、`##` の節ごとに 1 件の記録を作成します。

```json
{"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"}
```

**本棚。** `bookshelf` ソースには論文や資料を置けます。論文や資料ごとにディレクトリを 1 つ作り、その中に `ABSTRACT.md` を置きます。最初の見出しがタイトルになり、`- 著者:` や `- 年:` の行の値が一覧での著者と年になります。

```markdown
# MACE: Higher Order Equivariant Message Passing Neural Networks for Fast and Accurate Force Fields

- 著者: Batatia I, Kovács D P, Simm G N C, Ortner C, Csányi G
- 年: 2022
- arXiv: 2206.07697

## 要約
MACE は、高次の多体 message を使う等変な message passing neural network である。
```

```json
{"type": "bookshelf", "root": "~/papers"}
```

`labmemo shelf catalog` を実行すると、本棚のルートに `CATALOG.tsv` が作成されます。このファイルがある場合は記載された項目のみが記録の対象となるため、論文や資料を追加した際は再実行してください。`labmemo nightly --apply` でも同じ処理が実行されます。また、`labmemo check --records` では、論文や資料のディレクトリより上位の各ディレクトリに、内容を一覧にした `INDEX.md` が必要です。全文検索用に PDF の本文を抽出するには `labmemo papers --update` を実行します。この機能には `pypdf` が必要です。

## 結果の確認

移行元と移行後の決定を、ID、元の文言、状態、置き換え先で照合します。欠落、重複、余分な記録の件数を数えてから、次のコマンドで確認します。

```bash
labmemo check                      # プロジェクト、記録、不足しているファイル
labmemo check --records            # 記録の書式と参照
labmemo decisions petase-md        # 有効な決定を 1 件 1 行で
labmemo search "プロトン化"        # 自分の記録にある語
labmemo recall petase-md --task "軌跡をクラスタリングする"
labmemo hook claude --dry-run --prompt "petase-md の軌跡をクラスタリングして。" --cwd ~
```

`recall` は、そのプロジェクトに関して hook がエージェントに渡す内容を表示するとともに、hook が 1 行の参照に使う名前の索引も更新します。`recall` を実行しない場合、hook がファイルの変更を確認する頻度は最大でも 2 分に 1 回のため、追加したばかりの論文やプロジェクトは直後のプロンプトの参照に含まれないことがあります。

最後のコマンドは、プロジェクト名を含むプロンプトに付与される内容を表示します。

```text
labmemo：project petase-md の状態（~/work/petase-md/AGENTS.md） · 更新 2026-11-22
記録と file・code、決定、制約の食い違いは報告が必要
スライド・報告・配布物には、記録の番号や計算の略号（D12、V05 など）を絶対に入れない。返答では内容を書き、番号が必要なときだけ「障壁に ωB97M-V を使う決定（D12）」のように後ろに添える。
# petase-md — PETase の MD

## 目的と結論
PET の断片が結合した PETase の MD を流す。
…
```

## 元に戻す手順

記録は手元のファイルに保存されているため、labmemo がなくてもそのまま読めます。labmemo を外す際は、以下の場所に作成・変更された内容を元に戻します。

| 場所 | labmemo が作成・変更したもの | 元に戻す方法 |
|---|---|---|
| プロジェクト | `record` が `DECISIONS.md`、`LOG.md`、`AGENTS.md` に追加した行、`log/` 配下のファイル、空の `.record.lock` | 記録は通常の Markdown のため、残しても問題ありません。導入前の状態に戻す場合は、バージョン管理を使って復元します。 |
| 本棚 | `CATALOG.tsv` | 削除します。 |
| クライアント | `~/.claude/settings.json` の hook 設定。Codex では `~/.codex/hooks.json` の項目と `~/.codex/config.toml` の `hooks = true`。`skills/labmemo` のスキル | `labmemo setup` 実行時に、元の設定ファイルと同じディレクトリへ `.bak` のバックアップが保存されています。バックアップから戻すか、`labmemo hook` を実行する項目を削除します。あわせてスキルのディレクトリも削除します。 |
| 設定 | `~/.config/labmemo/config.json` | 削除します。 |
| 共通の記録 | `~/.labmemo`（`labmemo note` で記録したノウハウやメモを格納） | メモが必要なら残し、不要なら削除します。 |
| 状態 | `~/.local/state/labmemo`、およびシステムの一時ディレクトリ内の `labmemo-*` ディレクトリ | 削除します。キャッシュと索引は labmemo がファイルから再生成しますが、状態のディレクトリにある保存した発言と検索語の記録は復元できません。 |

`labmemo nightly` を cron に登録していた場合は、その項目も削除します。
