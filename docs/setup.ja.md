# セットアップ

[English](setup.md) | 日本語

research-mem には、Linux か macOS と Python 3.11 以降が必要です。実行時は標準ライブラリのみを使用します。全文検索用に PDF 論文から本文を抽出する（`research-mem papers --update`）には、`pypdf` も必要です。本体と一緒に入れる場合は `pip install "research-mem[pdf]"`、単独で入れる場合は `pip install pypdf` を実行します。本棚の目録と `shelf check` は PDF 本体から題と DOI を読み取り、PyMuPDF が入っている環境ではそちらを使います。

## インストール

[uv](https://docs.astral.sh/uv/) を使うと、1 つのコマンドで `research-mem` を専用環境にインストールできます。該当する Python がなければ uv が取得します。

```bash
uv tool install research-mem
research-mem init                      # ~/.config/research-mem/config.json（または $RESEARCH_MEM_CONFIG）を書く
```

`pipx install research-mem` と `pip install research-mem` でも同じものが入り、更新は `uv tool upgrade research-mem` です。開発中の版を入れるには、リポジトリを指定します（`uv tool install git+https://github.com/t-0hmura/research-mem`）。

`research-mem setup` が書き込む hook の項目には、それを実行する Python の絶対パスが入ります。デスクトップのランチャーや別の端末から起動した client でも、仮想環境の有効化と `PATH` の設定は不要です。

clone からインストールする場合は `setuptools>=77` が必要です。環境に無ければ pip が PyPI から取得します。インストール済みの環境では `pip install --no-build-isolation .` でオフラインでも入ります。

記録と出力は、既定では英語です。日本語にするには `research-mem init --language ja` を実行します。research-mem をインストールするエージェントは、ユーザーが日本語で書いていれば、日本語にするかをユーザーに確認します。

## 設定

設定ファイルにプロジェクトを追加します（設定例は [examples/config.example.json](../examples/config.example.json)）。

```json
{
  "store": "~/.research-mem",
  "keywords": "~/.research-mem/keywords.tsv",
  "language": "en",
  "record": {"confirm_similar": true},
  "sources": [
    {"type": "project", "name": "petase-path", "root": "~/work/petase-path", "aliases": ["PETase path"], "domains": ["research"]},
    {"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"},
    {"type": "bookshelf", "root": "~/papers"}
  ],
  "exclude_paths": ["~/work/petase-path/private"]
}
```

`research-mem add DIR` は `sources` にプロジェクトを登録し、`AGENTS.md`、`DECISIONS.md`、`LOG.md` のうち存在しないファイルを作成します（[移行手順](migrate.ja.md#プロジェクトに必要なファイルと設定)）。

source の種類によっては、次の項目も指定できます。

- `project`：`"dated": false` で、日付付きの作業ディレクトリを読み込まない。
- `bookshelf`：`"pages"` で、PDF から抽出した本文の保存先を指定する。
- `harness`：`"decisions_project"` で、harness 自身の skill と規則が `D12` のように番号だけで参照する決定を、どのプロジェクトの決定とするかを指定する。

設定内の相対パスは、設定ファイルのあるディレクトリを基準に解決します。最上位のキーはすべて省略できます。

| キー | 既定値 | 説明 |
|---|---|---|
| `language` | `"en"` | 記録の書式、出力、通知、コマンドのヘルプに使う言語を指定する。日本語で記録する場合は `"ja"` を使う（`research-mem init --language ja` で設定される）。 |
| `words` | `{}` | 選択した preset の語を 1 つずつ置き換える。 |
| `write_project_files` | `true` | `false` の場合、`record decide` と `record incident` は新しい記録を [store](records.ja.md#store) に保存する。`record` はプロジェクトの記録を編集する操作を拒否する。`note` は設定にかかわらず `knowhow`、`rule`、`note` を store に保存する。 |
| `timezone` | システムの時間帯（`harness` source があれば `Asia/Tokyo`） | プロジェクトのファイルに記録する日付を決める時間帯。 |
| `state_dir` | `$XDG_STATE_HOME/research-mem`（`~/.local/state/research-mem`） | hook の状態と報告を置くディレクトリ（cache の既定の保存先でもある）。 |
| `cache_dir` | `state_dir` | 解析済みの記録と語数の cache（および `index_dir` が未設定のときの参照用の索引）を置くディレクトリ。環境変数 `RESEARCH_MEM_CACHE_DIR` がこのキーより優先される。`state_dir` がネットワーク上のファイルシステムにある場合は、`cache_dir` を手元の disk に置く。 |
| `records_dir` | 各プロジェクトの `root` | すべてのプロジェクトの記録をプロジェクト外にまとめて置くディレクトリ。プロジェクト `petase-path` の `DECISIONS.md`・`LOG.md`・`log/`・`ARCHIVE.md` を `<records_dir>/petase-path/` で読み書きする。`AGENTS.md` は client が読み込むため、プロジェクトの `root` に残る。このキーを設定するときは、既存のファイルをそこへ移動する。 |
| `projects` | — | 設定したプロジェクト（`harness` source が列挙するものなど）に追加する `aliases` や `domains`（例：`{"petase-path": {"aliases": ["PETase path"]}}`）。 |
| `hook` | — | hook の動作、上限、状態の置き場所（項目は表の下）。 |
| `record` | — | `record` で書き込むときの、似た決定の確認と、track の項目の原文の `ARCHIVE.md` への移動（項目は表の下）。 |
| `index_dir` | `cache_dir` の指定時はその場所、未指定時はシステムの一時ディレクトリ配下のユーザーごとのディレクトリ | 参照用の索引（記録から作成する SQLite ファイル）を置くディレクトリ。手元の disk に置く。 |
| `sessions` | `~/.claude`、`~/.codex` | research-mem が過去の session を探す、client ごとのディレクトリ（Claude Code は `projects/`、Codex は `sessions/` の下を探す）。キーは `claude` と `codex`。 |
| `scenes`、`domain_rules`、`core_rules` | — | hook の規則（[hook](reference.ja.md#hook) を参照）。 |
| `judge` | — | 判定のモデルのコマンド。`{"command": [...], "timeout": 120}` の形で指定する（[設定](reference.ja.md#設定) を参照）。 |
| `keywords` | `store` 内の `keywords.tsv`（`research-mem init` が設定） | キーワード表のパス（複数の場合はパスのリスト）。キーワードは記録の検索と [hook](reference.ja.md#hook) での呼び出しに使う。 |

`hook` には次の項目があります。

- `layers`：hook の文字数の上限、閾値、文献に関する語。`hook.layers.literature_words` に `["paper", "論文"]` のような語のリストを設定すると、英語と日本語の既定語を置き換える。DOI と arXiv ID は設定にかかわらず判定に使う。
- `native_track`（既定は `"auto"`）：Claude Code 自身が読み込む track の状態を省く（[hook](reference.ja.md#hook)）。`"off"` にすると通常の状態を出力する。
- `ledger`（既定は `true`）：`false` にすると発言の保存と再表示を停止する。
- `recall_words`：hook に状態を再出力させる prompt に一致する正規表現。
- `startup_track`：[hook](reference.ja.md#hook) を参照。
- `state_dir` と `scene_log`：hook の状態と、出力した規則の記録の保存先。

`record` には次の項目があります。

- `confirm_similar`（`research-mem init` が設定する `true`）：同じ話題の有効な決定がプロジェクトにあると、`record decide` が停止する。
- `similar_min`（既定は `0.5`）：新しい決定の語のうち、既存の決定にも含まれる割合の下限。この値以上で `confirm_similar` が働く。
- `archive`（既定は `false`）：`true` にすると、`record` の書き込みのたびに track の現状と今後の作業の項目を先頭の 1 文にして、原文を `ARCHIVE.md` へ移動する（`record archive` と同じ動作）。

### 既存の記録

既存のプロジェクトを取り込む手順は [migrate.ja.md](migrate.ja.md) にあります。この節では、その手順で使うファイルの配置と設定を説明します。

各プロジェクトでは、次のようにします。

- プロジェクトの root に、track を記す `AGENTS.md` と、経緯を記す `LOG.md` を置く。
- `DECISIONS.md` では、既定の見出し `## Decisions` を使うか、話題ごとの `##` 見出しを設けて、決定を記録するときに `--topic` で指定する。
- `## Constraints` では、各制約の先頭（箇条書きでは記号の直後）に `S1` や `S2` のような番号を付ける。

Claude Code の v2.1.277 以降は、作業ディレクトリとその上位ディレクトリに `CLAUDE.md` がなければ `AGENTS.md` を自身で読み込みます。`CLAUDE.md` があるプロジェクトと、それより前のバージョンでは、`CLAUDE.md` に `@AGENTS.md` の行を追加します。

既存の記録が preset と異なる見出しを使うときは `words` を設定します。たとえば次の設定では、track の `## Current state` と `## To do` を読み込み、`record done` は後者を使います。

```json
{
  "language": "en",
  "words": {
    "track_state": "Current state",
    "track_todo": "To do"
  }
}
```

見出しのキーには、ほかに `track_purpose`、`track_constraints`、`decision_heading`、`rejected_heading`、`must_heading` があります。`affects_label` は research-mem が書き込んで検査する incident の欄の名前を変更し、`hook_head` や `decision_written` のようなキーは出力の雛形を上書きします。すべてのキーと preset の値は [words.py](../src/research_mem/words.py) の語の表にあります。

上書きする値は空でない文字列にし、出力の雛形の placeholder と、読み取りの pattern の capture group を残してください。語の設定は 1 つの設定内のすべての source に適用されるため、既存のファイルに合うものを選んでください。

### 設定の確認

設定を確認し、自分の記録にある語で検索を試します。

```bash
research-mem check
research-mem search "自分の記録にある語"
```

`check` は設定ファイルがない場合やプロジェクトが未登録の場合に終了コード 1 を返します。設定ファイルは `research-mem init` で作成し、プロジェクトは `research-mem add DIR` で登録します。`research-mem check --records` では記録の書式と参照も点検します。

## エージェントへの接続

Claude Code や Codex は、プラグイン、`research-mem setup`、手動での設定のいずれかで接続します。agy（Antigravity CLI）は、`research-mem setup` か手動での設定で接続します。hook の二重実行を避けるため、各 client では 1 つの方法だけを使います。

research-mem には登録するサーバーがありません。エージェントは shell から `research-mem` コマンドを実行します。`CLAUDE_CONFIG_DIR` または `CODEX_HOME` を設定している場合、以下の `~/.claude` と `~/.codex` の下のファイルはそのディレクトリ内にあり、`research-mem setup` もそこに書き込みます。

### プラグイン

プラグインには、skill と、`research-mem setup` が設定するものと同じ hook が含まれます。先に[インストール](#インストール)の手順でコマンドをインストールし、`research-mem init` を実行します。設定ファイルが作成されるまで、プラグインの hook は何も出力しません。

**Claude Code**

```bash
claude plugin marketplace add t-0hmura/research-mem
claude plugin install research-mem@research-mem
```

Claude Code 2.1.275 以降の session では、`/plugin install research-mem --marketplace t-0hmura/research-mem` で両方の手順を一度に実行できます。新しい session を開始するか、開いている session で `/reload-plugins` を実行します。

**Codex**

```bash
codex plugin marketplace add t-0hmura/research-mem
codex plugin add research-mem@research-mem
```

新しい session を開始し、`/hooks` またはデスクトップアプリの **Settings > Hooks** で research-mem の hook を確認して信頼済みにします。Codex の hook を明示的に無効にしている場合は、`config.toml` の `[features]` で `hooks = true` に戻します。

プラグインの hook は、`PATH` から Python 3.11 以降を探すランチャーを使い、同梱されたコードを実行します。見つからない場合は、client を起動する環境で、該当する Python のパスを `RESEARCH_MEM_PYTHON` に設定します。該当する Python がなければ、hook は何も出力しません。Claude Code の Bash tool では、プラグインの `research-mem` も呼び出せます。

`research-mem setup` からプラグインに切り替えるときは、`~/.claude/settings.json`（コマンドの末尾が `hook claude`）または `~/.codex/hooks.json`（コマンドの末尾が `hook codex`）から research-mem の古い項目を削除します。session が読み込んだ項目は、各 client のプラグインと hook の画面で確認できます。

### `research-mem setup`

`research-mem setup claude`、`research-mem setup codex`、`research-mem setup agy` のいずれかで、hook の設定と skill のインストール内容を確認できます。`--apply` を付けると変更を実際に適用します。agy では、`~/.gemini/config/hooks.json` に `research-mem` という名前の hook を、`~/.gemini/config/skills/` に skill を書き込みます。setup は、実行に使った Python で research-mem を起動するコマンド（`python -m research_mem`）を登録するため、仮想環境が `PATH` になくても client は research-mem を見つけられます。既存の hook の項目は残し、設定ファイルを初めて変更するときに `.bak` の写しを作成します。`--config PATH` を指定すると、hook に research-mem の設定ファイルを渡します。以前のバージョンが MCP サーバーを登録していた場合は、setup が解除方法を示します。

変更を反映するには client を再起動してください。Codex で確認を求められた場合は、新しい hook を確認してください。

### 手動での設定

client の `PATH` から `research-mem` を実行できることを確認します。リポジトリのルートで、使う client の行を実行して skill をコピーします。次に、その client の JSON 例を、既存の項目を残して設定に追加します。

```bash
mkdir -p ~/.claude/skills && cp -r skills/research-mem ~/.claude/skills/   # Claude Code
mkdir -p ~/.codex/skills && cp -r skills/research-mem ~/.codex/skills/     # Codex
mkdir -p ~/.gemini/config/skills && cp -r skills/research-mem ~/.gemini/config/skills/   # agy
```

**Claude Code**（`~/.claude/settings.json`）

```json
{"hooks": {
  "SessionStart": [{"matcher": "startup|clear|compact|resume", "hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "PreToolUse": [{"matcher": "Bash|Read|Grep|Glob|Edit|Write|NotebookEdit|Agent|Skill|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "PostToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "PostToolUseFailure": [{"matcher": "Bash|Read|Grep|Glob|Edit|Write|NotebookEdit|Agent|Skill|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "PreCompact": [{"hooks": [{"type": "command", "command": "research-mem hook claude"}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "research-mem hook claude"}]}]
}}
```

**Codex**（`~/.codex/hooks.json`）

`~/.codex/config.toml` の `[features]` に `hooks = true` を設定します。下の例の `additionalContextLimit`（8000）で、長いプロジェクト概要が途中で省略されるのを防げます。

```json
{"hooks": {
  "SessionStart": [{"hooks": [{"type": "command", "command": "research-mem hook codex", "additionalContextLimit": 8000}], "matcher": "startup|clear|compact|resume"}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "research-mem hook codex", "additionalContextLimit": 8000}]}],
  "PreToolUse": [{"hooks": [{"type": "command", "command": "research-mem hook codex"}], "matcher": "Bash|exec_command|apply_patch"}]
}}
```

**agy**（`~/.gemini/config/hooks.json`）

```json
{"research-mem": {
  "SessionStart": [{"type": "command", "command": "research-mem hook agy"}],
  "PreInvocation": [{"type": "command", "command": "research-mem hook agy"}],
  "PreToolUse": [{"matcher": "run_command|read_file|view_file|view_file_outline|view_code_item|write_file|write_to_file|create_file|edit_file|replace_file_content|multi_replace_file_content|str_replace_editor|grep_search|find_by_name|list_dir|invoke_subagent|read_url_content|search_web", "hooks": [{"type": "command", "command": "research-mem hook agy"}]}],
  "PostToolUse": [{"matcher": "ask_question", "hooks": [{"type": "command", "command": "research-mem hook agy"}]}],
  "Stop": [{"type": "command", "command": "research-mem hook agy"}]
}}
```

clone したリポジトリで、設定した petase-path プロジェクトの名前を prompt に含めた場合と、続けて tool を呼び出した場合の hook の出力を確認します。

```bash
research-mem hook codex --dry-run --prompt 'Check the IRC jobs of petase-path' --cwd "$PWD" --tool-command 'sbatch irc_ts1.sh'
```

### system prompt への追加

エージェントが毎回の session で research-mem を使うように、system prompt（Claude Code は `~/.claude/CLAUDE.md`、Codex は `~/.codex/AGENTS.md`、agy は `~/.gemini/config/AGENTS.md`）に次の文を追加してください。

```markdown
## research-mem
- `research-mem:` で始まる context は、プロジェクトの記録から hook が加えたもの。示された制約と規則に従い、1 行の参照は path の file を読んでから使う。
- 過去の決定・結果・作業の状態を述べる前と、手法・設定を選ぶ前に、`research-mem search "語"`・`research-mem recall <project> --task "作業"` で記録を引く。
- 同じ turn に記録する：ユーザーの決定は言葉のまま `record decide`、作業の区切りは `record log`、うまくいかなかった修正は `record attempt`、誤りは `record incident`（同じ誤りが起こりうる file・dir を `--on`、そこで必ず守る指示を `--rule`）。
- ファイルの修正をやり直す前に `research-mem precheck FILE` を実行し、その出力を読む。
- 引数の書き方は research-mem skill と `research-mem record` の使い方の表示に従う。
```

## 毎日の点検

毎日の点検（`research-mem nightly`）を cron で 03:30 に実行するときは、`/path/to/venv/bin/python` を、research-mem をインストールした Python のパスに置き換えてください。

```cron
30 3 * * * /path/to/venv/bin/python -m research_mem nightly > /dev/null 2>&1
```
