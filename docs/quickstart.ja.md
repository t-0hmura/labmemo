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
cd ~/work/solubility-qsar             # 新しいプロジェクトなら先に mkdir -p する
labmemo add .
```

```text
labmemo：~/work/solubility-qsar を solubility-qsar として ~/.config/labmemo/config.json に登録
labmemo：~/work/solubility-qsar/DECISIONS.md を作成
labmemo：~/work/solubility-qsar/LOG.md を作成
labmemo：~/work/solubility-qsar/AGENTS.md を作成
```

プロジェクト名にはディレクトリ名が使われます。別の名前にする場合や、ディレクトリ名に空白が含まれる場合は `--name 名前` を指定します。`AGENTS.md` の各見出しの下には、同僚に説明するような言葉で 1〜2 行ずつ書きます。

```markdown
# solubility-qsar

## 目的と結論

標準化済みの分子構造から水溶解度（logS）を予測するモデルを構築・比較する。

## 現状

- ECFP4 と Random Forest でベースラインを学習した（RMSE 0.74 logS 単位）。

## 今後の作業

1. 同じ骨格分割で D-MPNN モデルを学習して比較する。

## 制約

S1 評価セットはスケーラーの学習や特徴量選択に使わない。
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
labmemo hook claude --dry-run --prompt "solubility-qsar のベースラインはどこまで進んだ？" --cwd ~
```

```text
hook の出力：計 483 字

## UserPromptSubmit（483 字、上限 9500）
labmemo：project solubility-qsar の状態（~/work/solubility-qsar/AGENTS.md） · 更新 2026-12-24
記録と file・code、決定、制約の食い違いは報告が必要
スライド・報告・配布物には、記録の番号や実行の略号（D3、run2 など）を絶対に入れない。返答では内容を書き、番号が必要なときだけ「評価に骨格分割を使う決定（D3）」のように後ろに添える。
# solubility-qsar

## 目的と結論

標準化済みの分子構造から水溶解度（logS）を予測するモデルを構築・比較する。

## 現状
- ECFP4 と Random Forest でベースラインを学習した（RMSE 0.74 logS 単位）。

## 今後の作業

1. 同じ骨格分割で D-MPNN モデルを学習して比較する。

## 制約

S1 評価セットはスケーラーの学習や特徴量選択に使わない。

## 当たった project
- solubility-qsar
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
labmemo から渡された内容で、solubility-qsar の現状と制約を要約して。
```

ECFP4 のベースラインと、評価セットをスケーラーの学習や特徴量選択に使わない制約に触れた回答が返ってくれば、プロジェクトは正しく登録され、読み込まれています。手順 3 では、hook 自身が追加する内容を確認できます。あとは普段どおり作業し、プロンプトではプロジェクト名を挙げてください。

## 5. 決定の記録

決定事項を自分の言葉でエージェントに伝えると、エージェントがファイルに記録します。このとき実行されるコマンドは、プロジェクト名・決定内容・ユーザーの言葉を引数に取ります。

```bash
labmemo record decide solubility-qsar "評価の分割は Bemis-Murcko 骨格分割にする" "評価は Murcko 骨格分割で出して。"
```

```text
同じ話題（## 決定）の今の決定：無し
DECISIONS.md に足した行（~/work/solubility-qsar/DECISIONS.md）：
D1 2026-12-24 · 評価の分割は Bemis-Murcko 骨格分割にする · 「評価は Murcko 骨格分割で出して。」
```

```bash
labmemo search "骨格分割"
```

```text
solubility-qsar:D1  [decision/active] 決定
    評価の分割は Bemis-Murcko 骨格分割にする · 「評価は Murcko 骨格分割で出して。」
    ~/work/solubility-qsar/DECISIONS.md:4  (一致した語：骨格, 格分, 分割)
solubility-qsar:track:今後の作業  [todo/active] 今後の作業
    1. 同じ骨格分割で D-MPNN モデルを学習して比較する。
    ~/work/solubility-qsar/AGENTS.md:11  (一致した語：骨格, 格分, 分割)
件数：2
```

記録の保存先は 2 種類あり、使用するコマンドによって決まります。

| 記録の種類 | コマンド | 保存先 |
|---|---|---|
| プロジェクトの決定・経緯・完了した作業 | `record` | `DECISIONS.md` または `LOG.md`。完了した作業は project の現状（`AGENTS.md`）から移す。 |
| プロジェクトをまたいで使うノウハウ・規則の案・メモ | `note` | 共通の記録（`~/.labmemo`）。1 件 1 ファイル |

`note rule` で作成した規則案はまず候補として登録され、`labmemo review ID active` による承認はユーザーが行います。承認後に規則が有効になります。ほかの種類の note は、作成した時点で有効です。それぞれの記録の種類と書式は [records.ja.md](records.ja.md) を参照してください。

## 6. 失敗から作る規則

問題が起きたら、関連するファイルと、再発を防ぐ 1 文を添えて記録します。

```bash
labmemo record incident solubility-qsar "評価データの変換で学習用スケーラーを上書きした" \
  "問題：test.smi の変換で --fit を付けて featurize.py を実行し、scaler.json を上書きした。" \
  --on ~/work/solubility-qsar/featurize.py \
  --rule "検証・評価データの変換では --fit を付けず、--scaler scaler.json を渡す" \
  --affects none "script 1 本"
```

```text
LOG.md に足した項目（~/work/solubility-qsar/LOG.md）：
## 2026-12-24 incident：評価データの変換で学習用スケーラーを上書きした
- 問題：test.smi の変換で --fit を付けて featurize.py を実行し、scaler.json を上書きした。
- 指示：検証・評価データの変換では --fit を付けず、--scaler scaler.json を渡す
- 対象：~/work/solubility-qsar/featurize.py
- 影響先 なし（script 1 本）
```

これ以降、エージェントがそのファイルを編集・実行する最初の呼び出しは、会話ごとに 1 回止まります。エージェントは次の規則を読んでから、同じ操作をやり直します。

```text
labmemo：この操作はまだ実行していない。下の規則を読み、当てはまる点を直してから、もう一度操作する（次は通る）。

labmemo：この file・dir での指示（過去の incident から）
- 検証・評価データの変換では --fit を付けず、--scaler scaler.json を渡す（~/work/solubility-qsar/featurize.py · solubility-qsar:log:2026-12-24:05178f）
```

`labmemo precheck PATH` を使うと、指定したファイルやディレクトリの規則と、記録済みの失敗をその場で確認できます。

```bash
labmemo precheck ~/work/solubility-qsar/featurize.py
```

```text
~/work/solubility-qsar/featurize.py
  2026-12-24 指示：検証・評価データの変換では --fit を付けず、--scaler scaler.json を渡す · solubility-qsar:log:2026-12-24:05178f
  2026-12-24 incident：評価データの変換で学習用スケーラーを上書きした · solubility-qsar:log:2026-12-24:05178f
```

`--error "エラー出力の一部"` を付けて記録すると、Claude Code でツールの呼び出しが同じ文字列を含むエラーで失敗したときにも、ファイルを問わず規則が表示されます。

作業別の規則には、適用条件（プロンプトの語句・コマンド・ファイルのパターン）と、規則を書いたファイルを指定します。[examples/RULES.md](../examples/RULES.md) は英語設定の見本ですが、日本語の設定（`"language": "ja"`）では節の見出しを `## 評価`、規則の見出しを `### 必須` にして日本語で規則を書きます。`"scenes"` の項目で `"operation": "^Bash .*(train|evaluate)\\.py"` と `"step": "hold"` を指定し、`"rules"` で `~/work/solubility-qsar/RULES.md#評価` を参照すると、最初の `python evaluate.py` は、エージェントが次の規則を読むまで止まります。`"step": "hold"` を付けない場合、規則はその呼び出しの結果と一緒に届きます。

```text
labmemo：「evaluate」の作業の規則の指示（全文は ~/work/solubility-qsar/RULES.md の「評価」 の「必須」）
evaluate:1 学習と評価には Murcko 骨格分割のファイルを使う。
evaluate:2 塩除去済みの標準化 SMILES だけを入力する。
```

特徴量変換や公開前の操作に `"step": "stop:each:\\bpytest\\b"` を設定すると、操作のたびに `pytest` が必要になります。手順の動作と書式は [reference.ja.md](reference.ja.md#作業別の規則と共通の規則) を参照してください。

## 次に読むページ

- [setup.ja.md](setup.ja.md)：設定項目、個人用と共用用の空間、各クライアントの hook を手動で設定する手順、日次で実行する `nightly`。
- [records.ja.md](records.ja.md)：決定・規則・incident・note の書式と、エージェントに記録させる方法。
- [reference.ja.md](reference.ja.md)：全コマンドの一覧。ユーザーが直接実行するものを先頭に掲載。
- [migrate.ja.md](migrate.ja.md)：既存のプロジェクトを labmemo に取り込む手順。
