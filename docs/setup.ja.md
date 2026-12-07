# セットアップ

[English](setup.md) | 日本語

memo-cross には、Linux などの POSIX システムと Python 3.11 以降が必要です。実行時は標準ライブラリのみを使用します。全文検索用に PDF 論文から本文を抽出する（`memo-cross papers --update`）には、`pypdf`（`pip install pypdf`）も必要です。

## インストール

[uv](https://docs.astral.sh/uv/) を使うと、1 つのコマンドで `memo-cross` を専用環境にインストールできます。該当する Python がなければ uv が取得します。

```bash
uv tool install git+https://github.com/t-0hmura/memo-cross
memo-cross init                      # ~/.config/memo-cross/config.json（または $MEMO_CROSS_CONFIG）を書く
```

更新するには `uv tool upgrade memo-cross` を実行します。

uv を使わない場合は、リポジトリを clone し、memo-cross を仮想環境にインストールします。

```bash
git clone https://github.com/t-0hmura/memo-cross && cd memo-cross
python3 -m venv "$HOME/.venvs/memo-cross"
"$HOME/.venvs/memo-cross/bin/python" -m pip install .
source "$HOME/.venvs/memo-cross/bin/activate"
memo-cross init
```

既定では、pip は memo-cross のビルドに必要な `setuptools>=77` を PyPI から取得します。オフライン環境で、同バージョン以降の setuptools が仮想環境にインストール済みの場合は、`pip install` に `--no-build-isolation` を指定します。

記録と出力は、既定では英語です。日本語にするには `memo-cross init --language ja` を実行します。memo-cross をインストールするエージェントは、ユーザーが日本語で書いていれば、日本語にするかをユーザーに確認します。

## 設定

設定ファイルにプロジェクトを追加します（設定例は [examples/config.example.json](../examples/config.example.json)）。

```json
{
  "store": "~/.memo-cross",
  "keywords": "~/.memo-cross/keywords.tsv",
  "language": "en",
  "hook": {"mode": "layers"},
  "record": {"confirm_similar": true},
  "sources": [
    {"type": "project", "name": "petase-path", "root": "~/work/petase-path", "aliases": ["PETase path"], "domains": ["research"]},
    {"type": "markdown", "name": "notes", "root": "~/notes", "scope": "global"},
    {"type": "bookshelf", "root": "~/papers"}
  ],
  "exclude_paths": ["~/work/petase-path/private"]
}
```

`memo-cross add DIR` は、`sources` にプロジェクトの 1 行を追加し、そのプロジェクトに `DECISIONS.md` と `LOG.md` がなければ見出しのみのファイルを作成します（[migrate.ja.md](migrate.ja.md#プロジェクトに必要なファイルと設定)）。

source の種類によっては、次の項目も指定できます。

- `project`：`"dated": false` で、日付付きの作業ディレクトリを読み込まない。
- `bookshelf`：`"pages"` で、PDF から抽出した本文の保存先を指定する。
- `harness`：`"decisions_project"` で、harness 自身の skill と規則が `D12` のように番号だけで参照する決定を、どのプロジェクトの決定とするかを指定する。

設定内の相対パスは、設定ファイルのあるディレクトリを基準に解決します。最上位のキーはすべて省略できます。

| キー | 既定値 | 説明 |
|---|---|---|
| `language` | `"en"` | 記録の書式、出力、通知、コマンドのヘルプに使う言語を指定する。日本語で記録する場合は `"ja"` を使う（`memo-cross init --language ja` で設定される）。 |
| `words` | `{}` | 選択した preset の語を 1 つずつ置き換える。 |
| `write_project_files` | `true` | `false` にすると、`memo-cross note` はプロジェクトのファイルを書き換えない。決定と incident は store に保存し、却下・撤回・完了した作業・LOG の項目の記録は受け付けない。 |
| `timezone` | システムの時間帯（`harness` source があれば `Asia/Tokyo`） | プロジェクトのファイルに記録する日付を決める時間帯。 |
| `state_dir` | `$XDG_STATE_HOME/memo-cross`（`~/.local/state/memo-cross`） | cache と hook の状態を置くディレクトリ。 |
| `records_dir` | 各プロジェクトの `root` | すべてのプロジェクトの記録をプロジェクト外にまとめて置くディレクトリ。プロジェクト `petase-path` の `DECISIONS.md`・`LOG.md`・`log/`・`ARCHIVE.md` を `<records_dir>/petase-path/` で読み書きする。`AGENTS.md` は client が読み込むため、プロジェクトの `root` に残る。このキーを設定するときは、既存のファイルをそこへ移動する。 |
| `projects` | — | 設定したプロジェクト（`harness` source が列挙するものなど）に追加する `aliases` や `domains`（例：`{"petase-path": {"aliases": ["PETase path"]}}`）。 |
| `hook` | — | hook の動作、上限、状態の置き場所（項目は表の下）。 |
| `record` | — | `record` で書き込むときの、似た決定の確認と、track の項目の原文の `ARCHIVE.md` への移動（項目は表の下）。 |
| `index_dir` | システムの一時ディレクトリ配下のユーザーごとのディレクトリ | 参照用の索引（記録から作成する SQLite ファイル）を置くディレクトリ。手元の disk に置く。 |
| `sessions` | `~/.claude`、`~/.codex` | memo-cross が過去の session を探す、client ごとのディレクトリ（Claude Code は `projects/`、Codex は `sessions/` の下を探す）。キーは `claude` と `codex`。 |
| `scenes`、`domain_rules`、`core_rules` | — | hook の規則（[hook](reference.ja.md#hook) を参照）。 |
| `keywords` | `store` 内の `keywords.tsv`（`memo-cross init` が設定） | キーワード表のパス（複数の場合はパスのリスト）。キーワードは記録の検索と [hook](reference.ja.md#hook) での呼び出しに使う。 |

`hook` には次の項目があります。

- `mode`：`memo-cross init` が設定する `"layers"` で、[hook](reference.ja.md#hook) に記載の動作になる。未指定時は track の全文を出力する。
- `layers`：その hook の文字数の上限、閾値、文献に関する語。`hook.layers.literature_words` に `["paper", "論文"]` のような語のリストを設定すると、英語と日本語の既定語を置き換える。DOI と arXiv ID は設定にかかわらず判定に使う。
- `native_track`（既定は `"auto"`）：Claude Code 自身が読み込む track の状態を省く（[hook](reference.ja.md#hook)）。`"off"` にすると通常の状態を出力する。
- `ledger`（既定は `true`）：`false` にすると発言の保存と再表示を停止する。
- `recall_words`：hook に状態を再出力させる prompt に一致する正規表現。
- `startup_track`：[hook](reference.ja.md#hook) を参照。
- `state_dir` と `scene_log`：hook の状態と、出力した規則の記録の保存先。

`record` には次の項目があります。

- `confirm_similar`（`memo-cross init` が設定する `true`）：同じ話題の有効な決定がプロジェクトにあると、`record decide` が停止する。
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

見出しのキーには、ほかに `track_purpose`、`track_constraints`、`decision_heading`、`rejected_heading`、`must_heading` があります。`affects_label` は memo-cross が書き込んで検査する incident の欄の名前を変更し、`hook_head` や `decision_written` のようなキーは出力の雛形を上書きします。すべてのキーと preset の値は [words.py](../src/memo_cross/words.py) の語の表にあります。

上書きする値は空でない文字列にし、出力の雛形の placeholder と、読み取りの pattern の capture group を残してください。語の設定は 1 つの設定内のすべての source に適用されるため、既存のファイルに合うものを選んでください。

### 設定の確認

設定を確認し、自分の記録にある語で検索を試します。

```bash
memo-cross check
memo-cross search "自分の記録にある語"
```

`memo-cross check --records` では、記録の書式や参照も詳しく点検します。

## エージェントへの接続

Claude Code や Codex は、プラグイン、`memo-cross setup`、手動での設定のいずれかで接続します。agy（Antigravity CLI）は、`memo-cross setup` か手動での設定で接続します。hook の二重実行を避けるため、各 client では 1 つの方法だけを使います。

memo-cross には登録するサーバーがありません。エージェントは shell から `memo-cross` コマンドを実行します。`CLAUDE_CONFIG_DIR` または `CODEX_HOME` を設定している場合、以下の `~/.claude` と `~/.codex` の下のファイルはそのディレクトリ内にあり、`memo-cross setup` もそこに書き込みます。

### プラグイン

プラグインには、skill と、`memo-cross setup` が設定するものと同じ hook が含まれます。先に[インストール](#インストール)の手順でコマンドをインストールし、`memo-cross init` を実行します。設定ファイルが作成されるまで、プラグインの hook は何も出力しません。

**Claude Code**

```bash
claude plugin marketplace add t-0hmura/memo-cross
claude plugin install memo-cross@memo-cross
```

Claude Code 2.1.275 以降の session では、`/plugin install memo-cross --marketplace t-0hmura/memo-cross` で両方の手順を一度に実行できます。新しい session を開始するか、開いている session で `/reload-plugins` を実行します。

**Codex**

```bash
codex plugin marketplace add t-0hmura/memo-cross
codex plugin add memo-cross@memo-cross
```

新しい session を開始し、`/hooks` またはデスクトップアプリの **Settings > Hooks** で memo-cross の hook を確認して信頼済みにします。Codex の hook を明示的に無効にしている場合は、`config.toml` の `[features]` で `hooks = true` に戻します。

プラグインの hook は、`PATH` から Python 3.11 以降を探すランチャーを使い、同梱されたコードを実行します。見つからない場合は、client を起動する環境で、該当する Python のパスを `MEMO_CROSS_PYTHON` に設定します。該当する Python がなければ、hook は何も出力しません。Claude Code の Bash tool では、プラグインの `memo-cross` も呼び出せます。

`memo-cross setup` からプラグインに切り替えるときは、`~/.claude/settings.json`（コマンドの末尾が `hook claude`）または `~/.codex/hooks.json`（コマンドの末尾が `hook codex`）から memo-cross の古い項目を削除します。session が読み込んだ項目は、各 client のプラグインと hook の画面で確認できます。

### `memo-cross setup`

`memo-cross setup claude`、`memo-cross setup codex`、`memo-cross setup agy` のいずれかで、hook の設定と skill のインストール内容を確認できます。`--apply` を付けると変更を実際に適用します。agy では、`~/.gemini/config/hooks.json` に `memo-cross` という名前の hook を、`~/.gemini/config/skills/` に skill を書き込みます。setup は、実行に使った Python で memo-cross を起動するコマンド（`python -m memo_cross`）を登録するため、仮想環境が `PATH` になくても client は memo-cross を見つけられます。既存の hook の項目は残し、設定ファイルを初めて変更するときに `.bak` の写しを作成します。`--config PATH` を指定すると、hook に memo-cross の設定ファイルを渡します。以前のバージョンが MCP サーバーを登録していた場合は、setup が解除方法を示します。

変更を反映するには client を再起動してください。Codex で確認を求められた場合は、新しい hook を確認してください。

### 手動での設定

skill を写し、hook の block の読み方と、実行するコマンドがエージェントに分かるようにします。

```bash
mkdir -p ~/.claude/skills && cp -r skills/memo-cross ~/.claude/skills/   # Claude Code
mkdir -p ~/.codex/skills && cp -r skills/memo-cross ~/.codex/skills/     # Codex
```

Claude Code の hook（`~/.claude/settings.json`）は次のとおりです。

```json
{"hooks": {
  "SessionStart": [{"matcher": "startup|clear|compact|resume", "hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "PreToolUse": [{"matcher": "Bash|Read|Edit|Write|NotebookEdit|Agent|Skill|AskUserQuestion|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "PostToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "PreCompact": [{"hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "memo-cross hook claude"}]}]
}}
```

Codex では、`~/.codex/config.toml` の `[features]` に `hooks = true` を設定したうえで、`~/.codex/hooks.json` に上の例の `SessionStart`、`UserPromptSubmit`、`PreToolUse` の項目を書きます。その際、コマンドを `memo-cross hook codex`、`PreToolUse` の matcher を `Bash|exec_command|apply_patch` にします。また、`SessionStart` と `UserPromptSubmit` の handler には `"additionalContextLimit": 8000` を追加します。Codex は既定で、約 2,500 token を超える hook の context を preview に置き換えるためです（`memo-cross setup codex` はこの値を書き込みます）。

agy では、skill を `~/.gemini/config/skills/` に写し、`~/.gemini/config/hooks.json` に `memo-cross` という名前の hook を追加します。この hook は、`SessionStart`、`PreInvocation`、`PreToolUse`（matcher は `run_command|read_file|view_file|view_file_outline|view_code_item|write_file|write_to_file|create_file|edit_file|replace_file_content|multi_replace_file_content|str_replace_editor|read_url_content|search_web|ask_question`）、`PostToolUse`（matcher は `ask_question`）、`Stop` で `memo-cross hook agy` を実行します。

clone したリポジトリで、設定した petase-path プロジェクトの名前を prompt に含めた場合と、続けて tool を呼び出した場合の hook の出力を確認します。

```bash
memo-cross hook codex --dry-run --prompt 'Check the IRC jobs of petase-path' --cwd "$PWD" --tool-command 'sbatch irc_ts1.sh'
```

## 毎日の点検

毎日の点検（`memo-cross nightly`）を cron で 03:30 に実行するときは、`/path/to/venv/bin/python` を、memo-cross をインストールした Python のパスに置き換えてください。

```cron
30 3 * * * /path/to/venv/bin/python -m memo_cross nightly > /dev/null 2>&1
```
