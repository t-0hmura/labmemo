# クイックスタート

[English](quickstart.md) | 日本語

以下の 6 つの手順を進めると、エージェントは応答前にプロジェクトの現状を読み込み、決定事項を記録し、失敗から作った規則を、同じファイルを編集・実行する前に読むようになります。出力例の `~` はホームディレクトリを指します。

## 1. インストール

[uv](https://docs.astral.sh/uv/) を使うと専用の環境にインストールされ、Python がなければあわせて導入されます。`pipx install labmemo` や `pip install labmemo` でも同様に導入できます。

```bash
uv tool install labmemo
labmemo init --language ja
```

```text
labmemo：~/.config/labmemo/config.json を作成（store ~/.labmemo）
```

`--language ja` を付けると、記録・出力・ヘルプが日本語になります。手順 4 で設定する hook のコマンドにはインストール先の絶対パスが入るため、クライアント側で仮想環境を有効にする必要はありません。

## 2. プロジェクトの登録

プロジェクトは、3 つの Markdown ファイルを含むディレクトリです。`AGENTS.md` には目的・現状・今後の作業・制約、`DECISIONS.md` には決定、`LOG.md` には経緯を書きます。`labmemo add` はディレクトリを登録し、存在しないファイルを見出し付きで作成します。

```bash
cd ~/work/search-api                  # 新しいプロジェクトなら先に mkdir -p する
labmemo add .
```

```text
labmemo：~/work/search-api を search-api として ~/.config/labmemo/config.json に登録
labmemo：~/work/search-api/DECISIONS.md を作成
labmemo：~/work/search-api/LOG.md を作成
labmemo：~/work/search-api/AGENTS.md を作成
```

プロジェクト名にはディレクトリ名が使われます。別の名前にする場合や、ディレクトリ名に空白が含まれる場合は `--name 名前` を指定します。`AGENTS.md` の各見出しの下には、同僚に説明するような言葉で 1〜2 行ずつ書きます。

```markdown
# search-api

## 目的と結論

チームの文書に全文検索で答える小さなサービス。

## 現状

- 索引は毎晩、文書の保管場所から作り直している。

## 今後の作業

1. 1 秒あたり 100 件の問い合わせでの応答時間を測る。

## 制約

S1 要求の本文はログに残さない。
```

hook はこの 4 つのセクションを見出し名で読み取ります（`add` が作成する見出しは `目的と結論`・`現状`・`今後の作業`・`本 project 固有の制約` ですが、`目的` や `制約` のように省略しても認識されます）。`制約` の下で `S` と数字から始まる行は、それぞれ 1 件の記録として扱われます。`labmemo check` は設定を読み込み、認識された内容と状態を表示します。

```bash
labmemo check
```

```text
設定 ~/.config/labmemo/config.json：project 1 件、記録 4 件
hook：実行の記録なし（client が次に実行したときに書かれる）
問題なし
```

## 3. エージェントが受け取る内容

`--dry-run` を付けると、hook がプロンプトに追加する内容をクライアントなしで表示できます。

```bash
labmemo hook claude --dry-run --prompt "search-api の索引はどこまで進んでた？" --cwd ~
```

```text
hook の出力：計 309 字

## UserPromptSubmit（309 字、上限 9500）
labmemo：project search-api の状態（~/work/search-api/AGENTS.md） · 更新 2026-12-11
記録と file・code、決定、制約の食い違いは報告が必要
スライド・報告・配布物には、記録の番号や計算の略号（D12、V05 など）を絶対に入れない。返答では内容を書き、番号が必要なときだけ「障壁に ωB97M-V を使う決定（D12）」のように後ろに添える。
# search-api

## 目的と結論

チームの文書に全文検索で答える小さなサービス。

## 現状
- 索引は毎晩、文書の保管場所から作り直している。

## 今後の作業

1. 1 秒あたり 100 件の問い合わせでの応答時間を測る。

## 制約

S1 要求の本文はログに残さない。

## 当たった project
- search-api
```

上の例では、作業ディレクトリはプロジェクト外のホームディレクトリです。プロジェクト内では Claude Code 自身が `AGENTS.md` を読み込むため、hook は現状の代わりに、そのファイルと決定の参照方法を示す 1 行を渡します。現状が渡されるのは、作業がほかのプロジェクトに移ったとき、またはプロンプトでプロジェクト名を挙げたときです。

## 4. エージェントへの接続

`setup` は予定される変更内容と適用コマンドを表示します。Codex や agy を使う場合は、`claude` の代わりに `codex` または `agy` を指定します。

```bash
labmemo setup claude
```

```text
導入：labmemo の skill（~/.claude/skills/labmemo）
設定：hook の項目（~/.claude/settings.json）
変更は未適用です。適用するには labmemo setup claude --apply を実行してください。
```

```bash
labmemo setup claude --apply
```

Claude Code では、同じ hook と skill をプラグインとして導入することもできます。その手順や手動での設定方法は [setup.ja.md](setup.ja.md#プラグイン) を参照してください。

クライアントを再起動し、受け取った内容をエージェントに尋ねます。

```text
labmemo から渡された内容で、search-api の現状と制約を要約して。
```

毎晩の索引の作り直しと要求の本文に触れた回答が返ってくれば、プロジェクトは正しく登録され、読み込まれています。手順 3 では、hook 自身が追加する内容を確認できます。あとは普段どおり作業し、プロンプトではプロジェクト名を挙げてください。

## 5. 決定の記録

決定事項を自分の言葉でエージェントに伝えると、エージェントがファイルに記録します。このとき実行されるコマンドは、プロジェクト名・決定内容・ユーザーの言葉を引数に取ります。

```bash
labmemo record decide search-api "文書の索引は SQLite の FTS5 で作る" "索引は SQLite の FTS5 で作って。"
```

```text
同じ話題（## 決定）の今の決定：無し
DECISIONS.md に足した行（~/work/search-api/DECISIONS.md）：
D1 2026-12-11 · 文書の索引は SQLite の FTS5 で作る · 「索引は SQLite の FTS5 で作って。」
```

```bash
labmemo search "FTS5"
```

```text
search-api:D1  [decision/active] 決定
    文書の索引は SQLite の FTS5 で作る · 「索引は SQLite の FTS5 で作って。」
    ~/work/search-api/DECISIONS.md:4  (一致した語：fts5)
件数：1
```

記録の保存先は 2 種類あり、使用するコマンドによって決まります。

| 記録の種類 | コマンド | 保存先 |
|---|---|---|
| プロジェクトの決定・経緯・完了した作業 | `record` | `DECISIONS.md` または `LOG.md`。完了した作業は project の現状（`AGENTS.md`）から移す。 |
| プロジェクトをまたいで使うノウハウ・規則の案・メモ | `note` | 共通の記録（`~/.labmemo`）。1 件 1 ファイル |

`note rule` で作成した規則案はまず候補として登録され、`labmemo review ID active` による承認は人が行います。承認後に規則が有効になります。ほかの種類の note は、作成した時点で有効です。それぞれの記録の種類と書式は [records.ja.md](records.ja.md) を参照してください。

## 6. 失敗から作る規則

問題が起きたら、関連するファイルと、再発を防ぐ 1 文を添えて記録します。

```bash
labmemo record incident search-api "移行の script が動いている索引を消した" \
  "データベースのファイルを指定せずに移行を流し、索引を空から作り直した。" \
  --on ~/work/search-api/migrate.py \
  --rule "移行のコマンドは、流す前にデータベースのファイルを指定する" \
  --affects none "script 1 本"
```

```text
LOG.md に足した項目（~/work/search-api/LOG.md）：
## 2026-12-11 incident：移行の script が動いている索引を消した
- データベースのファイルを指定せずに移行を流し、索引を空から作り直した。
- 指示：移行のコマンドは、流す前にデータベースのファイルを指定する
- 対象：~/work/search-api/migrate.py
- 影響先 なし（script 1 本）
```

これ以降、エージェントがそのファイルを編集・実行する最初の呼び出しは、会話ごとに 1 回止まります。エージェントは次の規則を読んでから、同じ操作をやり直します。

```text
labmemo：この操作はまだ実行していない。下の規則を読み、当てはまる点を直してから、もう一度操作する（次は通る）。

labmemo：この file・dir での指示（過去の incident から）
- 移行のコマンドは、流す前にデータベースのファイルを指定する（~/work/search-api/migrate.py · search-api:log:2026-12-11:0762ff）
```

`labmemo precheck PATH` を使うと、指定したファイルやディレクトリの規則と、記録済みの失敗をその場で確認できます。

```bash
labmemo precheck ~/work/search-api/migrate.py
```

```text
~/work/search-api/migrate.py
  2026-12-11 指示：移行のコマンドは、流す前にデータベースのファイルを指定する · search-api:log:2026-12-11:0762ff
  2026-12-11 incident：移行の script が動いている索引を消した · search-api:log:2026-12-11:0762ff
```

`--error "エラー出力の一部"` を付けて記録すると、Claude Code でツールの呼び出しが同じ文字列を含むエラーで失敗したときにも、ファイルを問わず規則が表示されます。

作業別の規則には、適用条件（プロンプトの語句・コマンド・ファイルのパターン）と、規則を書いたファイルを指定します。[examples/RULES.md](../examples/RULES.md) の `Migrations` 節を使う場合、日本語の設定では `Required rules` を `必須` に変更します。`"scenes"` の項目で `"operation": "^Bash .*alembic"` と `"step": "hold"` を指定し、`"rules"` でその節を参照すると、最初の `alembic upgrade head` は、エージェントが次の規則を読むまで止まります。`"step": "hold"` を付けない場合、規則はその呼び出しの結果と一緒に届きます。

```text
labmemo：「migration」の作業の規則の指示（全文は ~/work/search-api/RULES.md の「Migrations」 の「必須」）
migration:1 name the database file in the migration command before running it.
migration:2 rebase the new migration onto the current head before committing it.
```

リリースの操作に `"step": "stop:each:\\bpytest\\b"` を設定すると、操作のたびに `pytest` が必要になります。手順の動作と書式は [reference.ja.md](reference.ja.md#作業別の規則と共通の規則) を参照してください。

## 次に読むページ

- [setup.ja.md](setup.ja.md)：設定項目、各クライアントの hook を手動で設定する手順、日次で実行する `nightly`。
- [records.ja.md](records.ja.md)：決定・規則・incident・note の書式と、エージェントに記録させる方法。
- [reference.ja.md](reference.ja.md)：全コマンドの一覧。人が直接実行するものを先頭に掲載。
- [migrate.ja.md](migrate.ja.md)：複数のプロジェクトを束ねた既存の作業環境を `init --harness` で引き継ぐ手順。
