# セットアップ

[English](setup.md) | 日本語

labmemo には、Linux または macOS と、Python 3.11 以降が必要です。実行時は標準ライブラリのみを使用します。全文検索用に PDF 論文から本文を抽出する場合（`labmemo papers --update`）は、`pypdf` も必要です。本体と同時にインストールする場合は `pip install "labmemo[pdf]"`、個別にインストールする場合は `pip install pypdf` を実行します。本棚の目録と `shelf check` では PDF ファイルから表題と DOI を読み取り、PyMuPDF がある環境では PyMuPDF を使用します。

## インストール

[uv](https://docs.astral.sh/uv/) を使うと、コマンド 1 つで `labmemo` を専用環境にインストールできます。対応する Python がなければ uv が取得します。

```bash
uv tool install labmemo
labmemo init --language ja        # ~/.config/labmemo/config.json（または $LABMEMO_CONFIG）を書く
```

`pipx install labmemo` や `pip install labmemo` でも同様にインストールできます。uv でインストールした場合の更新は `uv tool upgrade labmemo` です。開発版をインストールするには、リポジトリを指定します（`uv tool install git+https://github.com/t-0hmura/labmemo`）。

`labmemo setup` が書き込む hook の設定には、実行に使う Python の絶対パスが記録されます。そのため、デスクトップのランチャーや別のターミナルから起動したクライアントでも、仮想環境の有効化や `PATH` の設定は不要です。

クローンしたリポジトリからインストールする場合は `setuptools>=77` が必要です。環境になければ pip が PyPI から取得します。すでに `setuptools>=77` がある環境では、`pip install --no-build-isolation .` でオフラインでもインストールできます。

記録と出力の言語は、既定では英語（`"en"`）です。日本語で使う場合は `labmemo init --language ja` を実行します。エージェントが labmemo をインストールする際、ユーザーが日本語を使っていれば、日本語に設定するかを確認します。

## 設定

設定ファイルにプロジェクトなどの読み込み元を追加します。`"store"` には共通の記録の保存先を指定します。

```json
{
  "store": "~/.labmemo",
  "keywords": "~/.labmemo/keywords.tsv",
  "language": "ja",
  "sources": [
    {"type": "project", "name": "solubility-qsar", "root": "~/work/solubility-qsar", "aliases": ["溶解度予測"], "domains": ["research"]},
    {"type": "project", "name": "mol-prep", "root": "~/work/mol-prep", "domains": ["research"]},
    {"type": "project", "name": "virtual-screen", "root": "~/work/virtual-screen", "domains": ["research"]},
    {"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"},
    {"type": "bookshelf", "root": "~/papers"}
  ],
  "exclude_paths": ["~/work/mol-prep/private"]
}
```

`labmemo add DIR` は `sources` にプロジェクトを登録し、`AGENTS.md`、`DECISIONS.md`、`LOG.md` のうち存在しないファイルを作成します（[移行手順](migrate.ja.md#プロジェクトに必要なファイルと設定)）。

source の種類によっては、次の項目も指定できます。

- `project`：`"dated": false` にすると、日付付きの作業ディレクトリを読み込まない。
- `bookshelf`：`"pages"` で、PDF から抽出した本文の保存先を指定する。
- `"harness"`：`"decisions_project"` で、既存の作業環境の skill や規則が `D3` のように番号だけで参照する決定を、どのプロジェクトのものとして扱うかを指定する。

設定内の相対パスは、設定ファイルのあるディレクトリを基準に解決されます。最上位のキーはすべて省略可能です。

| キー | 既定値 | 説明 |
|---|---|---|
| `language` | `"en"` | 記録の書式、出力、通知、コマンドのヘルプに使う言語。日本語で記録する場合は `"ja"` を指定する（`labmemo init --language ja` で設定される）。 |
| `words` | `{}` | 選択したプリセットの語を個別に置き換える。 |
| `write_project_files` | `true` | `false` の場合、`record decide` と `record incident` は新しい記録を [共通の記録](records.ja.md#共通の記録) に保存し、`record` はプロジェクトの記録を編集する操作を拒否する。なお、`note` は設定にかかわらず `knowhow`、`rule`、`note` を共通の記録に保存する。 |
| `timezone` | システムの時間帯（種類が `"harness"` の source があれば `Asia/Tokyo`） | プロジェクトのファイルに記録する日付を決める時間帯。 |
| `state_dir` | `$XDG_STATE_HOME/labmemo`（`~/.local/state/labmemo`） | hook の状態と報告を置くディレクトリ（キャッシュの既定の保存先でもある）。 |
| `cache_dir` | `state_dir` | 解析済みの記録と語数のキャッシュ（および `index_dir` 未設定時の参照用索引）を置くディレクトリ。環境変数 `LABMEMO_CACHE_DIR` がこのキーより優先される。`state_dir` がネットワーク上のファイルシステムにある場合は、`cache_dir` をローカルディスクに置く。 |
| `records_dir` | 各プロジェクトの `root` | 全プロジェクトの記録をプロジェクト外にまとめて置くディレクトリ。たとえばプロジェクト `solubility-qsar` では、`DECISIONS.md`・`LOG.md`・`log/` と、既存の `ARCHIVE.md` があればそれも `<records_dir>/solubility-qsar/` 配下に置く。`AGENTS.md` はクライアントが読み込むため、プロジェクトの `root` に残る。このキーを設定する際は、既存のファイルを対応するディレクトリへ移動する。 |
| `projects` | — | 設定済みのプロジェクト（既存の作業環境から読み込むものを含む）に追加する `aliases` や `domains`（例：`{"solubility-qsar": {"aliases": ["溶解度予測"]}}`）。 |
| `hook` | — | hook の動作、上限、状態の保存先（各項目は表の下を参照）。 |
| `index_dir` | `cache_dir` の指定時はその場所、未指定時はシステムの一時ディレクトリ配下のユーザーごとのディレクトリ | 参照用の索引（記録から作成する SQLite ファイル）を置くディレクトリ。ローカルディスクに置く。 |
| `sessions` | `~/.claude`、`~/.codex` | labmemo が過去のセッションを探すクライアントごとのディレクトリ（Claude Code は `projects/`、Codex は `sessions/` の下を探す）。キーは `claude` と `codex`。 |
| `scenes`、`domain_rules`、`core_rules` | — | hook の規則（[作業別の規則と共通の規則](reference.ja.md#作業別の規則と共通の規則)を参照）。 |
| `judge` | — | 判定に使うモデルのコマンド。`{"command": [...], "timeout": 120}` の形で指定する（[設定](reference.ja.md#設定) を参照）。 |
| `keywords` | `"store"` 配下の `keywords.tsv`（`labmemo init` が設定） | キーワード表のパス（複数の場合はパスのリスト）。キーワードは記録の検索と [hook](reference.ja.md#hook) での呼び出しに使う。 |

`hook` には次の項目があります。

- `layers`：hook の文字数の上限、閾値、および文献に関する語。`hook.layers.literature_words` に `["paper", "論文"]` のようなリストを設定すると、英語と日本語の既定語を置き換える。DOI と arXiv ID は設定にかかわらず判定に使われる。
- `native_track`（既定は `"auto"`）：Claude Code 自身が読み込む project の現状を出力から省く（[hook](reference.ja.md#hook)）。`"off"` にすると通常どおり状態を出力する。
- `ledger`（既定は `true`）：`false` にすると発言の保存と再表示を停止する。
- `recall_words`：hook にプロジェクトの状態を再出力させるプロンプトに一致する正規表現。
- `startup_track`：[hook](reference.ja.md#hook) を参照。
- `state_dir` と `scene_log`：それぞれ hook の状態と、出力した規則の記録の保存先。

### 既存の記録

既存のプロジェクトを取り込む手順は [migrate.ja.md](migrate.ja.md) を参照してください。この節では、そこで使うファイルの配置と設定を説明します。

各プロジェクトは次のように構成します。

- プロジェクトのルートに、project の現状を記す `AGENTS.md` と経緯を記す `LOG.md` を置く。
- `DECISIONS.md` では、既定の見出し `## 決定`（英語では `## Decisions`）を使うか、話題ごとに `##` 見出しを設けて決定の記録時に `--topic` で指定する。
- `## 本 project 固有の制約`（英語では `## Constraints`）では、各制約の先頭（箇条書きでは記号の直後）に `S1` や `S2` のような番号を付ける。

Claude Code の v2.1.277 以降は、作業ディレクトリおよびその上位ディレクトリに `CLAUDE.md` がなければ、Claude Code 自身が `AGENTS.md` を読み込みます。`CLAUDE.md` があるプロジェクトや、それより前のバージョンでは、`CLAUDE.md` に `@AGENTS.md` の行を追加します。

既存の記録でプリセットと異なる見出しを使っている場合は、`words` を設定します。たとえば次の設定では、project の現状の `## 現在の状態` と `## やること` を読み込み、`record done` は後者を使います。

```json
{
  "language": "ja",
  "words": {
    "track_state": "現在の状態",
    "track_todo": "やること"
  }
}
```

見出しのキーには、ほかに `track_purpose`、`track_constraints`、`decision_heading`、`rejected_heading`、`must_heading` があります。`affects_label` は labmemo が書き込みや検査を行う incident の欄名を変更し、`hook_head` や `decision_written` などのキーは出力の雛形を上書きします。すべてのキーとプリセット値は [words.py](../src/labmemo/words.py) に定義されています。

上書きする値には空でない文字列を指定し、出力の雛形に含まれるプレースホルダーと、読み取りパターンのキャプチャグループは残してください。`words` の設定は設定ファイル内のすべての source に適用されるため、既存のファイルに合うものを選んでください。

### 設定の確認

設定を確認し、自分の記録にある語で検索を試します。

```bash
labmemo check
labmemo search "骨格分割"
```

`check` は設定ファイルがない場合やプロジェクトが未登録の場合に終了コード 1 を返します。設定ファイルは `labmemo init` で作成し、プロジェクトは `labmemo add DIR` で登録します。`labmemo check --records` では記録の書式と参照も点検します。

### 個人用と共用用の記録

1 つの labmemo で、記録を「空間（space）」ごとに分けて管理できます。個人用の空間が 1 つと、研究室・研究所・チームなどの共用用の空間が 1 つ以上です。共用空間のディレクトリ配下で作業するとその共用空間を使い、それ以外の場所では個人用の空間を使います。

```bash
labmemo space add chem-lab /shared/chem-lab --user sato   # 共用プロジェクトを置くディレクトリ
labmemo space                                             # 空間の一覧。* は作業ディレクトリの空間
labmemo --space chem-lab search "骨格分割"                # どこからでも空間を指定（LABMEMO_SPACE でも可）
```

`space add` は `/shared/chem-lab/.labmemo/config.json` を作成し（すでにある場合はそのまま使い）、そのディレクトリ配下にある登録済みのプロジェクトを個人の設定から共用の設定へ移します。`/shared/chem-lab/.labmemo/` は Git リポジトリで共有しても（メンバーはクローン後に同じ `space add` を実行します）、共用ファイルシステム上に直接置いてもかまいません。共用ディレクトリにグループの書き込み権限または setgid ビット（`2775`）が付いている場合、labmemo はファイルを `0664`、ディレクトリを `2775` の権限で作成するため、同じ Unix グループのメンバーが同時に記録を更新できます。

| | 個人用の空間 | 共用用の空間 |
|---|---|---|
| 設定 | `~/.config/labmemo/config.json` | `<ディレクトリ>/.labmemo/config.json`（Git または共用ディスクで共有） |
| 共通の記録（`note`） | `~/.labmemo` | `<ディレクトリ>/.labmemo/records`（Git または共用ディスクで共有） |
| 保存した発言・キャッシュ・索引 | 自分の端末（`<state_dir>`） | 自分の端末の空間別ディレクトリ（`<state_dir>/spaces/<名前>`） |
| 記録者名 | 個人の設定の `"user"` | 個人の設定の `spaces` 項目にある `"user"` |

- **書き込み先の分離と共用知識の参照**：書き込み（`record`・`note`）と保存した発言は、常に現在の空間だけに記録されます。一方、個人用の空間で作業している間も、共用空間の本棚（`bookshelf`）、規則（`scenes`・`core_rules`・`domain_rules`）、全体向けのノウハウ（`records/_shared/`）は既定で参照できるため、個人プロジェクトからも研究室の本棚にある論文や共通規則を参照できます。個人作業中に特定の共用空間を参照しない場合は、`space add` に `--no-inherit` を付けるか、個人の設定の `spaces` 項目に `"inherit": false` を指定します。
- **入れ子のディレクトリ**：空間が入れ子になっている場合や、共用ディスクのディレクトリ内に個人用のプロジェクトを登録した場合は、最も深いディレクトリに一致する空間または個人プロジェクトが選ばれ、外側の空間からは自動的に除外されます。
- **空間をまたぐ規則提示と混入防止**：別の空間のファイルを指定したツール操作には、Claude Code・Codex・agy のいずれでもその空間の作業別規則と incident の指示をあわせて提示します。また、別の空間の記録 ID（`my-screen:D3` など）やパスを含む文は、`record` でも `note` でも書き込みを拒否します。ID やパスを含まず内容だけを書いた場合は自動検出されないため、共用空間に記録する文面は確認してください。
- **共用設定で指定できる範囲**：共用の設定ファイルで指定できるのは、言語、プロジェクト、本棚、メモ、共通の記録、作業別の規則、表示に関する項目です。コマンドの実行（`judge`）、共用ディレクトリの外からの読み取りや外への書き込み、端末内の状態保存先の上書き、記録者名の変更に当たる項目は無視され、`labmemo check` で報告されます。
- **権限**：空間は記録の保存先を分ける仕組みであり、閲覧権限は制限しません。共用ディレクトリやリポジトリを読めるユーザーは、その記録も読めます。

## エージェントへの接続

Claude Code と Codex は、プラグイン、`labmemo setup`、手動での設定のいずれかで接続します。agy（Antigravity CLI）は、`labmemo setup` または手動での設定で接続します。hook の二重実行を避けるため、各クライアントではいずれか 1 つの方法だけを使います。

labmemo には登録が必要なサーバーはなく、エージェントはシェルから `labmemo` コマンドを実行します。`CLAUDE_CONFIG_DIR` または `CODEX_HOME` を設定している場合、以下に示す `~/.claude` や `~/.codex` 配下のファイルはそれぞれの指定先ディレクトリに置かれ、`labmemo setup` もそこへ書き込みます。

### プラグイン

プラグインには、skill と、`labmemo setup` で設定されるものと同じ hook が含まれます。先に[インストール](#インストール)の手順でコマンドをインストールし、`labmemo init` を実行してください。設定ファイルが作成されるまで、プラグインの hook は何も出力しません。

**Claude Code**

```bash
claude plugin marketplace add t-0hmura/labmemo
claude plugin install labmemo@labmemo
```

Claude Code 2.1.275 以降のセッションでは、`/plugin install labmemo --marketplace t-0hmura/labmemo` で両方の手順を一度に実行できます。インストール後は、新しいセッションを開始するか、現在のセッションで `/reload-plugins` を実行します。

**Codex**

```bash
codex plugin marketplace add t-0hmura/labmemo
codex plugin add labmemo@labmemo
```

新しいセッションを開始し、`/hooks` またはデスクトップアプリの **Settings > Hooks** で labmemo の hook を確認して信頼済みにします。Codex の hook を明示的に無効にしている場合は、`config.toml` の `[features]` で `hooks = true` に戻します。

プラグインの hook は、`PATH` から Python 3.11 以降を探すランチャーを使って同梱のコードを実行します。見つからない場合は、クライアントを起動する環境で Python 3.11 以降のパスを `LABMEMO_PYTHON` に設定してください。利用可能な Python がなければ、hook は何も出力しません。Claude Code の Bash ツールからは、プラグイン同梱の `labmemo` も呼び出せます。

`labmemo setup` からプラグインに切り替える際は、`~/.claude/settings.json`（コマンド末尾が `hook claude` の項目）または `~/.codex/hooks.json`（コマンド末尾が `hook codex` の項目）から labmemo の古い設定を削除します。セッションに読み込まれた項目は、各クライアントのプラグインや hook の画面で確認できます。

### `labmemo setup`

`labmemo setup claude`、`labmemo setup codex`、`labmemo setup agy` のいずれかを実行すると、hook の設定と skill のインストール内容を確認できます。`--apply` を付けると変更を実際に適用します。agy では、`~/.gemini/config/hooks.json` に `labmemo` という名前の hook を、`~/.gemini/config/skills/` に skill を書き込みます。setup は実行に使った Python で labmemo を起動するコマンド（`python -m labmemo`）を登録するため、仮想環境が `PATH` になくてもクライアントから labmemo を実行できます。既存の hook 設定は保持し、設定ファイルを初めて変更する際にはバックアップ（`.bak`）を作成します。`--config PATH` を指定すると、hook に labmemo の設定ファイルを渡せます。

変更を反映するにはクライアントを再起動してください。Codex で確認画面が表示された場合は、新しい hook の内容を確認してください。

### 手動での設定

クライアントの `PATH` から `labmemo` を実行できることを確認します。リポジトリのルートで、使用するクライアントに対応する行を実行して skill をコピーし、続いて既存の項目を残したまま設定ファイルに使用するクライアントに対応する JSON 例を追加します。

```bash
mkdir -p ~/.claude/skills && cp -r skills/labmemo ~/.claude/skills/   # Claude Code
mkdir -p ~/.codex/skills && cp -r skills/labmemo ~/.codex/skills/     # Codex
mkdir -p ~/.gemini/config/skills && cp -r skills/labmemo ~/.gemini/config/skills/   # agy
```

**Claude Code**（`~/.claude/settings.json`）

```json
{"hooks": {
  "SessionStart": [{"matcher": "startup|clear|compact|resume", "hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "PreToolUse": [{"matcher": "Bash|Read|Grep|Glob|Edit|Write|NotebookEdit|Agent|Skill|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "PostToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "PostToolUseFailure": [{"matcher": "Bash|Read|Grep|Glob|Edit|Write|NotebookEdit|Agent|Skill|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "PreCompact": [{"hooks": [{"type": "command", "command": "labmemo hook claude"}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "labmemo hook claude"}]}]
}}
```

**Codex**（`~/.codex/hooks.json`）

`~/.codex/config.toml` の `[features]` に `hooks = true` を設定します。以下の例のように `additionalContextLimit`（8000）を指定すると、長いプロジェクト概要が途中で省略されるのを防げます。

```json
{"hooks": {
  "SessionStart": [{"hooks": [{"type": "command", "command": "labmemo hook codex", "additionalContextLimit": 8000}], "matcher": "startup|clear|compact|resume"}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "labmemo hook codex", "additionalContextLimit": 8000}]}],
  "PreToolUse": [{"hooks": [{"type": "command", "command": "labmemo hook codex"}], "matcher": "Bash|exec_command|apply_patch"}]
}}
```

**agy**（`~/.gemini/config/hooks.json`）

```json
{"labmemo": {
  "SessionStart": [{"type": "command", "command": "labmemo hook agy"}],
  "PreInvocation": [{"type": "command", "command": "labmemo hook agy"}],
  "PreToolUse": [{"matcher": "run_command|read_file|view_file|view_file_outline|view_code_item|write_file|write_to_file|create_file|edit_file|replace_file_content|multi_replace_file_content|str_replace_editor|grep_search|find_by_name|list_dir|invoke_subagent|read_url_content|search_web", "hooks": [{"type": "command", "command": "labmemo hook agy"}]}],
  "PostToolUse": [{"matcher": "ask_question", "hooks": [{"type": "command", "command": "labmemo hook agy"}]}],
  "Stop": [{"type": "command", "command": "labmemo hook agy"}]
}}
```

次のコマンドを実行すると、設定済みの `solubility-qsar` プロジェクト名をプロンプトに含めた場合と、続けて評価スクリプトを呼び出した場合の hook の出力を確認できます。

```bash
labmemo hook codex --dry-run --prompt 'solubility-qsar で D-MPNN を評価して' --cwd "$PWD" --tool-command 'python evaluate.py --split splits/scaffold_seed0.csv'
```

### system prompt への追加

エージェントが毎回のセッションで labmemo を使うよう、system prompt（Claude Code は `~/.claude/CLAUDE.md`、Codex は `~/.codex/AGENTS.md`、agy は `~/.gemini/config/AGENTS.md`）に次の内容を追加してください。

```markdown
## labmemo
- `labmemo:` で始まる context は、プロジェクトの記録から hook が加えたもの。示された制約と規則に従い、1 行の参照は path の file を読んでから使う。
- 過去の決定・結果・作業の状態を述べる前と、手法・設定を選ぶ前に、`labmemo search "語"`・`labmemo recall <project> --task "作業"` で記録を引く。
- 同じ turn に記録する：ユーザーの決定は言葉のまま `record decide`、作業の区切りは `record log`、うまくいかなかった修正は `record attempt`、誤りは `record incident`（同じ誤りが起こりうる file・dir を `--on`、そこで必ず守る指示を `--rule`）。
- ファイルの修正をやり直す前に `labmemo precheck FILE` を実行し、その出力を読む。
- 引数の書き方は labmemo skill と `labmemo record` の使い方の表示に従う。
```

## 毎日の点検

毎日の点検（`labmemo nightly`）を cron で 03:30 に実行する場合は、次のように設定します。`/path/to/venv/bin/python` は、labmemo をインストールした Python のパスに置き換えてください。

```cron
30 3 * * * /path/to/venv/bin/python -m labmemo nightly > /dev/null 2>&1
```
