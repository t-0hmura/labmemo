# クイックスタート

[English](quickstart.md) | 日本語

以下の 6 手順で、エージェントは答える前にプロジェクトの現状を読み、決めたことを記録し、失敗の後に書いた規則を、同じファイルに触る直前に出すようになります。以下の出力の `~` はホームディレクトリを指します。

## 1. インストール

[uv](https://docs.astral.sh/uv/) は専用の環境に入れ、Python が無ければ一緒に入れます。`pipx install research-mem` と `pip install research-mem` でも同じものが入ります。

```bash
uv tool install research-mem
research-mem init --language ja
```

```text
research-mem：~/.config/research-mem/config.json を作成（store ~/.research-mem）
```

`--language ja` を付けると、記録・出力・ヘルプが日本語になります。手順 4 で書き込む hook のコマンドにはこのインストール先の絶対パスが入るので、client 側で仮想環境を有効にする必要はありません。

## 2. プロジェクトの登録

プロジェクトは、3 つの Markdown ファイルを持つディレクトリです。`AGENTS.md` に目的・現状・今後の作業・制約、`DECISIONS.md` に決定、`LOG.md` に経緯を書きます。`research-mem add` はディレクトリを登録し、無いファイルを見出しつきで作ります。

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

プロジェクトの名前はディレクトリ名です。別の名前にするとき、またはディレクトリ名に空白が入るときは `--name 名前` を付けます。`AGENTS.md` の各見出しの下に、同僚に話すときの言葉で 1〜2 行ずつ書きます。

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

hook はこの 4 つの見出しを名前で読みます（`add` が作る見出しは `目的と結論`・`現状`・`今後の作業`・`本 project 固有の制約` で、`目的`・`制約` と短く書いても読みます）。`制約` の下の `S` と数字で始まる行は、それぞれ 1 件の記録になります。`research-mem check` は設定を読み、分かったことを報告します。

```bash
research-mem check
```

```text
設定 ~/.config/research-mem/config.json：project 1 件、記録 4 件
hook：実行の記録なし（client が次に実行したときに書かれる）
問題なし
```

## 3. エージェントが受け取る内容

`--dry-run` を付けると、hook が prompt に足す内容を、client 無しで表示します。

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

上の作業ディレクトリはホームディレクトリで、プロジェクトの中ではありません。プロジェクトの中では Claude Code 自身が `AGENTS.md` を読むため、hook は現状の代わりに、そのファイルと決定の調べ方を示す 1 行を渡します。現状が届くのは、作業がほかのプロジェクトに移ったとき、または prompt がプロジェクトの名前を挙げたときです。

## 4. エージェントへの接続

`setup` は変更の予定と、それを適用するコマンドを表示します。Codex と agy では `claude` の代わりに `codex`・`agy` を指定します。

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

Claude Code では、同じ hook と skill をプラグインとして入れることもできます。その手順と、設定を自分で書く手順は [setup.ja.md](setup.ja.md#プラグイン) にあります。

client を再起動し、受け取った内容を尋ねます。

```text
research-mem から渡された内容で、search-api の現状と制約を要約して。
```

毎晩の作り直しと要求の本文に触れた答えが返れば、プロジェクトは登録され、読まれています。hook 自身が足す内容は、手順 3 で表示したものです。あとは普段どおり作業し、prompt ではプロジェクトの名前を挙げてください。

## 5. 決定の記録

決めたことを自分の言葉でエージェントに伝えると、エージェントが行を書きます。そのときに走るコマンドは、プロジェクト名・決定・あなたの言葉を取ります。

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

記録の置き場は 2 つで、コマンドがどちらかを決めます。

| 記録の種類 | コマンド | 置き場 |
|---|---|---|
| 1 つのプロジェクトの決定・経緯・制約・現状 | `record` | そのプロジェクトの `DECISIONS.md`・`LOG.md`・`AGENTS.md`。読んで直せる Markdown の行 |
| プロジェクトをまたいで使う知識・規則・場面 | `note` | store（`~/.research-mem`）。1 件 1 ファイル |

`note rule` で出した規則の案は候補から始まり、`research-mem review ID active` で承認するのが人の役です。ほかの種類の note は、書いた時点で有効です。両方の置き場の種類と書式は [records.ja.md](records.ja.md) にあります。

## 6. 失敗から作る規則

問題が起きたら、関わるファイルと、それを防ぐ 1 文を添えて記録します。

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

これ以降、エージェントがそのファイルを編集・実行する直前に、会話ごとに 1 回、次の行が届きます。

```text
research-mem：この file・dir での指示（過去の incident から）
- 移行のコマンドは、流す前にデータベースのファイルを指定する（~/work/search-api/migrate.py · search-api:log:2026-12-11:0762ff）
```

`research-mem precheck PATH` は、ファイルまたはディレクトリの規則と、記録された失敗をその場に出します。

```bash
research-mem precheck ~/work/search-api/migrate.py
```

```text
~/work/search-api/migrate.py
  2026-12-11 指示：移行のコマンドは、流す前にデータベースのファイルを指定する · search-api:log:2026-12-11:0762ff
  2026-12-11 incident：移行の script が動いている索引を消した · search-api:log:2026-12-11:0762ff
```

`--error "エラー出力の一部"` を付けて記録すると、同じ文字列を含むエラーで tool の呼び出しが失敗したときにも、ファイルを問わず同じ規則が返ります。

規則は、1 つのファイルではなく作業の種類に結びつけることもできます。場面には、きっかけ（prompt の語・コマンド・ファイルの形）と、規則を `必須` の節に書いたファイルを指定します（同梱の [examples/config.example.json](../examples/config.example.json) に 2 つの例があり、規則の本文は英語の見出しで [examples/RULES.md](../examples/RULES.md) にあります。日本語の設定では、規則のファイルの見出しを `必須` にします）。1 つ目の場面は、`alembic upgrade head` が走る直前に次を渡します。

```text
research-mem：場面「migration」の規則の指示（全文は ~/work/search-api/RULES.md の「Migrations」 の「必須」）
migration:1 流す前にデータベースのファイルを指定する
```

2 つ目の場面は `"step": "stop:each:\\bpytest\\b"` により、同じ会話で `pytest` の呼び出しがあるまで release のコマンドを拒みます。場面の書式は [reference.ja.md](reference.ja.md#場面と共通の規則) にあります。

## 次に読むページ

- [setup.ja.md](setup.ja.md)：設定の項目、各 client の hook を自分で書く手順、毎日の `nightly`。
- [records.ja.md](records.ja.md)：決定・規則・incident・note の書式と、エージェントに書かせる形。
- [reference.ja.md](reference.ja.md)：全コマンド。人が自分で実行するものが先頭。
- [migrate.ja.md](migrate.ja.md)：複数のプロジェクトを束ねた既存の作業環境を `init --harness` で引き継ぐ手順。
