# クイックスタート

[English](quickstart.md) | 日本語

以下の 6 つの手順を進めると、エージェントは応答前にプロジェクトの現状を読み込み、決定事項を記録し、失敗から作った規則を、同じファイルの編集・実行直前に受け取るようになります。出力例の `~` はホームディレクトリを指します。

## 1. インストール

[uv](https://docs.astral.sh/uv/) を使うと専用の環境にインストールされ、Python がなければあわせて導入されます。`pipx install research-mem` や `pip install research-mem` でも同様に導入できます。

```bash
uv tool install research-mem
research-mem init --language ja
```

```text
research-mem：~/.config/research-mem/config.json を作成（store ~/.research-mem）
```

`--language ja` を付けると、記録・出力・ヘルプが日本語になります。手順 4 で設定する hook のコマンドにはインストール先の絶対パスが入るため、クライアント側で仮想環境を有効にする必要はありません。

## 2. プロジェクトの登録

プロジェクトは、3 つの Markdown ファイルを含むディレクトリです。`AGENTS.md` には目的・現状・今後の作業・制約、`DECISIONS.md` には決定、`LOG.md` には経緯を書きます。`research-mem add` はディレクトリを登録し、存在しないファイルを見出し付きで作成します。

```bash
cd ~/work/search-api                  # 新しいプロジェクトなら先に mkdir -p する
research-mem add .
```

```text
research-mem：~/work/search-api を search-api として ~/.config/research-mem/config.json に登録
research-mem：~/work/search-api/DECISIONS.md を作成
research-mem：~/work/search-api/LOG.md を作成
research-mem：~/work/search-api/AGENTS.md を作成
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

hook はこの 4 つのセクションを見出し名で読み取ります（`add` が作成する見出しは `目的と結論`・`現状`・`今後の作業`・`本 project 固有の制約` ですが、`目的` や `制約` のように省略しても認識されます）。`制約` の下で `S` と数字から始まる行は、それぞれ 1 件の記録として扱われます。`research-mem check` は設定を読み込み、認識された内容と状態を表示します。

```bash
research-mem check
```

```text
設定 ~/.config/research-mem/config.json：project 1 件、記録 4 件
hook：実行の記録なし（client が次に実行したときに書かれる）
問題なし
```

## 3. エージェントが受け取る内容

`--dry-run` を付けると、hook がプロンプトに追加する内容をクライアントなしで表示できます。

```bash
research-mem hook claude --dry-run --prompt "search-api の索引はどこまで進んでた？" --cwd ~
```

```text
hook の出力：計 309 字

## UserPromptSubmit（309 字、上限 9500）
research-mem：project search-api の状態（~/work/search-api/AGENTS.md） · 更新 2026-12-11
記録と file・code、決定、制約の食い違いは報告が必要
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
research-mem setup claude
```

```text
導入：research-mem の skill（~/.claude/skills/research-mem）
設定：hook の項目（~/.claude/settings.json）
変更は未適用です。適用するには research-mem setup claude --apply を実行してください。
```

```bash
research-mem setup claude --apply
```

Claude Code では、同じ hook と skill をプラグインとして導入することもできます。その手順や手動での設定方法は [setup.ja.md](setup.ja.md#プラグイン) を参照してください。

クライアントを再起動し、受け取った内容をエージェントに尋ねます。

```text
research-mem から渡された内容で、search-api の現状と制約を要約して。
```

毎晩の索引の作り直しと要求の本文に触れた回答が返ってくれば、プロジェクトは正しく登録され、読み込まれています。手順 3 では、hook 自身が追加する内容を確認できます。あとは普段どおり作業し、プロンプトではプロジェクト名を挙げてください。

## 5. 決定の記録

決定事項を自分の言葉でエージェントに伝えると、エージェントがファイルに記録します。このとき実行されるコマンドは、プロジェクト名・決定内容・ユーザーの言葉を引数に取ります。

```bash
research-mem record decide search-api "文書の索引は SQLite の FTS5 で作る" "索引は SQLite の FTS5 で作って。"
```

```text
同じ話題（## 決定）の今の決定：無し
DECISIONS.md に足した行（~/work/search-api/DECISIONS.md）：
D1 2026-12-11 · 文書の索引は SQLite の FTS5 で作る · 「索引は SQLite の FTS5 で作って。」
```

```bash
research-mem search "FTS5"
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
| 1 つのプロジェクトの決定・経緯・制約・現状 | `record` | そのプロジェクトの `DECISIONS.md`・`LOG.md`・`AGENTS.md`。直接読んで編集できる Markdown の行 |
| プロジェクトをまたいで使う知識・規則・場面 | `note` | store（`~/.research-mem`）。1 件 1 ファイル |

`note rule` で作成した規則案はまず候補として登録され、`research-mem review ID active` による承認は人が行います。承認後に規則が有効になります。ほかの種類の note は、作成した時点で有効です。それぞれの記録の種類と書式は [records.ja.md](records.ja.md) を参照してください。

## 6. 失敗から作る規則

問題が起きたら、関連するファイルと、再発を防ぐ 1 文を添えて記録します。

```bash
research-mem record incident search-api "移行の script が動いている索引を消した" \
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

これ以降、エージェントがそのファイルを編集・実行する直前に、会話ごとに 1 回、次の内容が渡されます。

```text
research-mem：この file・dir での指示（過去の incident から）
- 移行のコマンドは、流す前にデータベースのファイルを指定する（~/work/search-api/migrate.py · search-api:log:2026-12-11:0762ff）
```

`research-mem precheck PATH` を使うと、指定したファイルやディレクトリの規則と、記録済みの失敗をその場で確認できます。

```bash
research-mem precheck ~/work/search-api/migrate.py
```

```text
~/work/search-api/migrate.py
  2026-12-11 指示：移行のコマンドは、流す前にデータベースのファイルを指定する · search-api:log:2026-12-11:0762ff
  2026-12-11 incident：移行の script が動いている索引を消した · search-api:log:2026-12-11:0762ff
```

`--error "エラー出力の一部"` を付けて記録すると、同じ文字列を含むエラーでツールの呼び出しが失敗したときにも、ファイルを問わず同じ規則が返されます。

規則は個別のファイルではなく、作業の種類（場面）に結びつけることもできます。場面には、発火条件（プロンプトの語句・コマンド・ファイルのパターン）と、`必須` の見出しの下に規則を書いたファイルを指定します。同梱の [examples/config.example.json](../examples/config.example.json) には 2 つの場面の例があり、規則の本文は英語の見出しで [examples/RULES.md](../examples/RULES.md) に記載されています（日本語の設定では、規則ファイルの見出しを `必須` にします）。1 つ目の場面では、`alembic upgrade head` の実行直前に次の内容が渡されます。

```text
research-mem：場面「migration」の規則の指示（全文は ~/work/search-api/RULES.md の「Migrations」 の「必須」）
migration:1 流す前にデータベースのファイルを指定する
```

2 つ目の場面では、`"step": "stop:each:\\bpytest\\b"` により、同じ会話で `pytest` の呼び出しがあるまでリリースのコマンドが拒否されます。場面の書式は [reference.ja.md](reference.ja.md#場面と共通の規則) を参照してください。

## 次に読むページ

- [setup.ja.md](setup.ja.md)：設定項目、各クライアントの hook を手動で設定する手順、日次で実行する `nightly`。
- [records.ja.md](records.ja.md)：決定・規則・incident・note の書式と、エージェントに記録させる方法。
- [reference.ja.md](reference.ja.md)：全コマンドの一覧。人が直接実行するものを先頭に掲載。
- [migrate.ja.md](migrate.ja.md)：複数のプロジェクトを束ねた既存の作業環境を `init --harness` で引き継ぐ手順。
