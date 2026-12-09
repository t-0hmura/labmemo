# 既存プロジェクトの取り込み

[English](migrate.md) | 日本語

`AGENTS.md` や `CLAUDE.md`、決定の記録、changelog、論文のフォルダがすでにあるプロジェクト向けの手順です。research-mem は決まった書式の Markdown を読み込むため、以下の各節でファイルの種類ごとに書式を整えます。research-mem は何も削除しませんが、この手順ではファイルを編集するため、branch で作業するか、写しを残してください。以下の例は日本語設定（`"language": "ja"`）の書式です。英語の書式は [英語版](migrate.md) にあります。

## エージェントへの依頼

この手順はエージェントに任せられます。以下の prompt の path を自分の path に書き換えて貼り付けてください。

> research-mem の docs/migrate.ja.md を読んで、~/work/petase-md のプロジェクトを research-mem に取り込んで。既存のファイルは残して。変更の前に計画を見せて。各決定の日付と私の言葉は、その決定を書いたメモから取って。最後に `research-mem check --records` を実行して、表示された内容を教えて。

## プロジェクトに必要なファイルと設定

プロジェクトは、root に 3 つのファイルを置き、設定に 1 項目を登録したディレクトリです。

| ファイル | research-mem が読み込む書式 |
|---|---|
| `AGENTS.md` | プロジェクトの track。`## 目的と結論`、`## 現状`、`## 今後の作業`、`## 本 project 固有の制約` の節を持ちます。 |
| `DECISIONS.md` | `## 決定` または話題の見出しの下に、決定 1 件を 1 行で書きます：`D<n> YYYY-MM-DD · 本文 · 「言葉」`。 |
| `LOG.md` | 項目ごとに 1 つの節を書きます：`## YYYY-MM-DD 題`。 |

`research-mem check` は不足しているファイルを報告します。`DECISIONS.md` が無い間、`research-mem record` は決定を書き込みません。`research-mem add` は、設定に項目を追加し、見出しのみの 2 つのファイルを作成します。これで始められます。

```bash
research-mem add ~/work/petase-md
```

```text
research-mem：/home/you/work/petase-md を petase-md として /home/you/.config/research-mem/config.json に登録
research-mem：/home/you/work/petase-md/DECISIONS.md を作成
research-mem：/home/you/work/petase-md/LOG.md を作成
```

`--name` を指定しない場合、プロジェクト名にはディレクトリ名が使われます。見出しは設定の `language` の言語で作成されます。既存のファイルと設定のほかの行は変更されません。

よく参照する記録には、`research-mem record keywords ID "a, b"` で別の検索語を追加するようエージェントに指示します。

すべての書式は [records.ja.md](records.ja.md) で説明しています。

## 形式の異なる track

**`CLAUDE.md` のみのプロジェクト。** プロジェクトの記述を `AGENTS.md` に移し、`CLAUDE.md` には `@AGENTS.md` の 1 行を残します。Claude Code はこの行から track を読み込み、Codex は `AGENTS.md` を直接読み込みます。

**見出しが異なる場合。** hook が出力するのは、目的、現状、今後の作業、制約の節です。ほかの見出しの節はそのままファイルに残ります。見出しが異なる節を読み込ませる方法は 2 つあります。

1 つは、見出しを `## 目的と結論`、`## 現状`、`## 今後の作業`、`## 本 project 固有の制約` に改める方法です。プロジェクトごとに見出しが異なる場合は、こちらが適しています。

もう 1 つは、設定の `words` で見出しを対応づける方法です。この対応づけは設定内の全プロジェクトに適用されるため、すべてのプロジェクトで同じ見出しを使っている場合に使用します。

```json
{
  "language": "ja",
  "words": {"track_purpose": "概要", "track_state": "今の状態", "track_todo": "やること", "track_constraints": "決まり"}
}
```

`words` のほかのキーは [setup.ja.md](setup.ja.md#既存の記録) にあります。

**現状の項目。** 各項目は、`- 2026-11-22：200 ns の本計算を 3 本終えた。` のように日付で始まる箇条書きにします。hook は新しい 2 項目を出力します。

**制約。** 各制約には、`S1 本計算の軌跡は消さない（ほかの project が読む）。` のように番号を付けます。番号の無い制約は、`research-mem check --records` が報告します。

```text
問題：~/work/petase-md/AGENTS.md:13	形に合わない行（本 project 固有の制約）	- 本計算の軌跡は消さない（ほかの project が読む）。
```

## メモ、決定を書き留めたファイル、会話の log にある決定

決定は、`DECISIONS.md` に 1 件 1 行で記録します。番号、日付、決定内容、「」で囲んだユーザーの言葉を書きます。決定が書かれていた元のファイルは、そのまま残せます。

**過去の決定。** この書式を使い、決定した日の日付で古い順に `DECISIONS.md` へ書きます。決定を書き留めたファイルからは日付と題を取り、理由を述べた文を引用します。

```markdown
## 設定
D1 2026-10-02 · 力場は ff14SB、水は TIP3P にする（docs/adr/0001-force-field.md） · 「前の計算と同じ設定で」
```

**前の決定の置き換え。** 本文を `D<n> を置き換え：` で始めます。前の決定は無効になり、2 つ目のコマンドがその行を `log/decisions_replaced.md` へ移動します。

```bash
printf 'D2 2026-11-05 · D1 を置き換え：力場は ff19SB、水は OPC にする · 「ff19SB には OPC」\n' >> DECISIONS.md
research-mem record index petase-md --move-replaced
research-mem history petase-md D2
```

**会話の log にある決定。** `research-mem sessions -q TEXT` は、Claude Code と Codex の過去の session でのユーザーの発言を検索します。そこで見つかった決定をエージェントに日付とともに一覧化させ、書き込む前に確認してください。

**今後の決定。** 新しい決定は `research-mem record decide` で記録します。このコマンドは番号と日付を付与し、同じ話題の現在の決定を表示します。話題は `DECISIONS.md` の `##` 見出しです。その話題の最初の決定を記録する前に、見出しをファイルに追加してください。

```bash
research-mem record decide petase-md "本計算は 1 本 200 ns 流す" "毎回 200 ns まで流して" --topic 設定
```

## changelog や日誌から `LOG.md` への移行

`LOG.md` は項目ごとに 1 つの節を持ち、各見出しは日付で始まります。changelog や日誌の見出しをこの書式に書き直します。

```markdown
## 2026-11-01 プロトン化状態の設定
- 触媒の His を HID にした。

## 2026-10-10 系の作成
- PET の断片が結合した PETase の系を組んだ。
```

research-mem は新しい項目を先頭に追加します。`research-mem nightly` は、前月以前の節を `log/YYYY-MM.md` へ移動します。移動した節も `research-mem search` で見つかります。

## 複数のプロジェクト

各プロジェクトは `sources` に 1 行ずつ記述します。`research-mem add` で追加できますが、手動で記述しても構いません。`aliases`（`research-mem add` の `--alias`）には、prompt でそのプロジェクトを指す別名を指定します。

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

research-mem は、プロジェクトの root にある日付付きの作業ディレクトリ（`20261120_ts_scan/` など）の `README.md` と報告も読み込みます。読み込ませない場合は、source に `"dated": false` を追加します。

## メモと論文

**メモと知識のファイル。** `markdown` source は、root 配下のすべての `.md` ファイルから、`##` 節ごとに 1 件の記録を作成します。

```json
{"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"}
```

**論文の棚。** `bookshelf` source は、論文ごとに 1 つのディレクトリがあり、その中に `ABSTRACT.md` が置かれている構成を前提とします。最初の見出しが題になり、`- 著者:` や `- 年:` の行の値が、一覧の著者と年になります。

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

`research-mem shelf catalog` は、棚の root に `CATALOG.tsv` を作成します。このファイルが作成されると、そこに載っている論文のみが記録の対象となるため、論文を追加した際はもう一度実行してください。`research-mem nightly` も同じ処理を実行します。`research-mem check --records` は、論文より上の各ディレクトリに、中身を一覧にした `INDEX.md` を求めます。`research-mem papers --update` は、全文検索のために PDF の本文を抽出します。この機能には `pypdf` が必要です。

## 結果の確認

```bash
research-mem check                      # プロジェクト、記録、不足しているファイル
research-mem check --records            # 記録の書式と参照
research-mem decisions petase-md        # 有効な決定を 1 件 1 行で
research-mem search "プロトン化"        # 自分の記録にある語
research-mem recall petase-md --task "軌跡をクラスタリングする"
research-mem hook claude --dry-run --prompt "petase-md の軌跡をクラスタリングして。" --cwd ~
```

`recall` は、そのプロジェクトについて hook がエージェントに渡す内容を表示し、hook が 1 行の参照に使う名前の索引も更新します。`recall` を実行しない場合、hook がファイルの変更を確認するのは最大でも 2 分に 1 回なので、追加したばかりの論文やプロジェクトは、次の prompt の参照に含まれないことがあります。

最後のコマンドは、プロジェクト名を含めた prompt に付与される内容を表示します。

```text
research-mem：project petase-md の状態（~/work/petase-md/AGENTS.md） · 更新 2026-11-22
記録と file・code、決定、制約の食い違いは報告が必要
# petase-md — PETase の MD

## 目的と結論
PET の断片が結合した PETase の MD を流す。
…
```

## 復帰

記録は自分のファイルにあるため、research-mem が無くても読めます。research-mem を外す際は、次の場所に書き込まれた物を元に戻します。

| 場所 | research-mem が書き込んだ物 | 復元方法 |
|---|---|---|
| プロジェクト | `record` が `DECISIONS.md`、`LOG.md`、`AGENTS.md` に追加した行、`log/` 配下のファイル、空の `.record.lock` | 通常の Markdown のため、残しても問題ありません。前のファイルに戻す場合は、バージョン管理を使います。 |
| 棚 | `CATALOG.tsv` | 削除します。 |
| client | `~/.claude/settings.json` の hook 項目。Codex では `~/.codex/hooks.json` の項目と `~/.codex/config.toml` の `hooks = true`。`skills/research-mem` の skill | `research-mem setup` は、既存の設定ファイルと同じディレクトリに `.bak` の写しを保存しています。その写しを戻すか、コマンドが `research_mem hook` を実行する項目を削除します。skill のディレクトリも削除します。 |
| 設定 | `~/.config/research-mem/config.json` | 削除します。 |
| store | `~/.research-mem`。`research-mem note` で記録したノウハウとメモが入っています | メモが必要なら残し、不要なら削除します。 |
| 状態 | `~/.local/state/research-mem` と、システムの一時ディレクトリ内の `research-mem-*` ディレクトリ | 削除します。cache と索引は、research-mem がファイルから再生成します。 |

`research-mem nightly` の cron の行を追加していた場合は、その行も削除します。
