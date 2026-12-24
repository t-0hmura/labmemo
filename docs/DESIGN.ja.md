# 設計と構成

[English](DESIGN.md) | 日本語

labmemo は、プロジェクト・本棚・共通記録に置かれた平文の Markdown ファイルを索引化し、常駐サーバーを持たずに CLI と各クライアント（Claude Code・Codex・agy）の hook が同じ記録を読み書きできるように構成されています。

## データの流れと保存先

1. **正本ファイル**：登録された各プロジェクトは `AGENTS.md`（目的、最新の現状、今後の作業、制約）、`DECISIONS.md`（話題ごとの有効な決定と却下。置き換え済みの行は `log/decisions_replaced.md` に保管）、`LOG.md`（作業履歴、試行、incident。前月以前は `log/YYYY-MM.md` に分割）を持ちます。共通の記録は front matter 付きの Markdown として `store/` に、文献は `bookshelves/` に、プロジェクト横断の知見は `knowledge/` に置きます。
2. **解析キャッシュ（`cache_dir`）**：`Memory.refresh()`（`core.py`）が登録済みの source を走査し、`(mtime_ns, size)` の署名が変わったファイルだけを再解析して、記録と語数を `cache_dir`（`cache-v6.json` と `cache-v6/terms/`）に保存します。ネットワーク共有ファイルシステムを使う環境では、`"cache_dir"` または環境変数 `LABMEMO_CACHE_DIR` を各計算機のローカルディスク（`/var/tmp` など）に向けることで、正本と `state_dir` を共有したままキャッシュの書き込み競合を避けられます。
3. **SQLite 参照索引（`index_dir`）**：hook はプロジェクト名、別名、論文の題名、DOI、arXiv ID、キーワード表、試行履歴、incident の指示を WAL モードの SQLite ファイル（`index.py` の `index-<tag>-v13.sqlite`）から引きます。これにより、発言やツール呼び出しのたびに全ファイルを走査する必要がありません。記録コマンドは書き込み後に索引を更新し、hook が署名の変化を見つけたときは切り離した子プロセスで再構築して即座に制御を返します。
4. **セッション状態（`state_dir/hook/`）**：クライアントの session ごとに小さな JSON 状態ファイルを持ち、現在の圧縮区間で出力済みの状態・作業別規則・参照・一時停止履歴を記録します。同じ場所に `<session>.ledger.jsonl` を置き、ユーザーの発言と質問への回答を控えます。

## キャッシュのキーと差分保守

`Words.cache_key`（`words.py`）は、使用言語と `CACHE_KEYS` に列挙された構文キー（見出し、行頭辞、区切り記号、正規表現など、Markdown や本棚カタログの解析結果に影響する項目）だけをハッシュ化します。CLI のヘルプ、エラーメッセージ、報告書の定型文を変更しても `cache_key` は変わらないため、表示文言の修正によって解析キャッシュや SQLite 参照索引が無効化されることはありません。

日次保守（`nightly.py` の `labmemo nightly --apply`）は、`LOG.md` の月次移動、8 KB を超えた `AGENTS.md` の古い現状行の移動、本棚 `CATALOG.tsv` の更新、保存期間を過ぎた発言控えと検索空振りログの整理に加えて、`index.prune_old_indexes()` を呼び出し、旧形式または 7 日を超えて使われていない `index-*-v*.sqlite` ファイルを削除します。

## hook の処理と文字数上限

`Hook`（`hook.py`）と `selector.py` は 2 種類のイベントを処理します。

- **会話イベント（`SessionStart`・`UserPromptSubmit`・`PreCompact`）**：作業中または切り替わったプロジェクトの状態（クライアントが `AGENTS.md` を直接読み込む開始時は省略）、記録名やキーワードに一致した 1 行参照、段階計画（`PLAN.md`）、圧縮後のユーザー発言の復元、および圧縮後の不具合率上昇時や区切りでの引き継ぎ案内を出力します。
- **ツールイベント（`PreToolUse`・`PostToolUse`・`Stop`）**：ツール呼び出しの 1 行要約（`<Tool> <target>`）を、作業別の規則（`scenes`）、ファイルの試行履歴、ファイル・ディレクトリの incident 指示と照合します。`hold` または `stop:` が指定された規則では呼び出しを 1 回止めて指示を返し、エージェントが読んでから再実行するようにします。設定で `"hook": {"prompt_word_rules": false}` を指定すると、発言内の単語による規則予約を止め、実際のコマンド・パス・操作に一致したときだけ規則を出します。

層ごとの文字数上限（`hook.layers`）と全体の文字数上限（`hook.total_max`）によって 1 回あたりの注入量を制限します。agy には発言イベントやツール呼び出し後の文脈注入がないため、`agy.py` が履歴ファイルの差分から圧縮と通知開始ターンを検出し、ツール呼び出しに伴う文脈を次の `PreInvocation` でまとめて渡します。

## 並行書き込みと空間の分離

- **プロジェクトファイル（`writer.py`）**：書き込みのたびに `<project>/.record.lock` で排他 POSIX lock（`fcntl.flock`）を取得し、直前にファイルを読み直して前提条件（`USERS.md` の優先順位や `--if-revision` の版一致）を検査したうえで、一時ファイルへの書き込みと rename で原子的に更新します。`decide` の実行時には、同じ見出し下の有効な決定に加えて、同じプロジェクトの別見出しにある関連決定（`refs.same_project_related`）と他プロジェクトの関連決定（`refs.related`）を提示します。
- **共通の記録（`store.py`）**：一時ファイルへ書き込んで `fsync` した後に `os.link` で `<store>/<project>/<id>.md` に配置するため、書きかけのファイルが見えたり既存の記録が上書きされたりすることはありません。`reviews.md` への追記もファイルロック下で実行します。
- **個人用と共用用の空間（`spaces.py`）**：`spaces.resolve()` が作業ディレクトリを含む最も内側の空間（または `--space NAME`）を選びます。個人空間での作業中は、`spaces.inherited()` が継承対象の共用空間から本棚・共通規則・全体ノウハウを読み取り専用の `_inherited` source として接続します。共用空間（`"shared": true`）ではディレクトリを setgid 付きの `2775`、ファイルをグループ書き込み可能な `0664` で作成します。

## モジュール構成

| モジュール | 役割 |
|---|---|
| `cli.py` | コマンドライン引数の解析と各サブコマンドへの振り分け |
| `core.py` | `Memory` の読み込み、`(mtime_ns, size)` による差分キャッシュ、語の一致による検索採点 |
| `sources.py` | `AGENTS.md`・`DECISIONS.md`・`LOG.md`・本棚・skill・HTML 報告書の構文解析 |
| `words.py` | 英語・日本語の構文定義、表示用定型文、および `CACHE_KEYS` |
| `index.py` | WAL モードの SQLite 参照索引（`RefIndex`）と古い索引ファイルの整理 |
| `hook.py`・`selector.py`・`agy.py` | 各クライアントの hook 入出力変換、規則・参照の選択、文字数上限、agy 履歴連携 |
| `writer.py`・`premises.py`・`users.py` | ロック付きのプロジェクトファイル更新、前提・異議の印、複数ユーザーの優先順位判定 |
| `store.py`・`spaces.py` | front matter 形式の共通記録と review 台帳、個人用・共用用空間の解決 |
| `verify.py` | 認証情報の検出と、Claude Code・Codex・agy の session 記録による終了値検証 |
| `checks.py`・`nightly.py`・`judge.py`・`comply.py` | 設定と記録形式の検査、日次保守と日本語連結語の集計、軽量モデル下書き、評価 |
| `fulltext.py`・`visualize.py` | PDF と過去 session の全文検索、単体 HTML による時系列・参照地図の書き出し |
