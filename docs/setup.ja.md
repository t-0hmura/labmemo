# セットアップ

[English](setup.md) | 日本語

memo-cross には、Linux などの POSIX のシステムと Python 3.11 以降が必要です。実行時は標準ライブラリだけを使います。全文検索のために PDF の論文の本文を取り出す（`memo-cross papers --update`）には、`pypdf` も必要です（`pip install pypdf`）。

## インストール

[uv](https://docs.astral.sh/uv/) を使うと、1 つのコマンドで `memo-cross` を専用の環境に入れられます。合う Python が無ければ uv が取得します。

```bash
uv tool install git+https://github.com/t-0hmura/memo-cross
memo-cross init                      # ~/.config/memo-cross/config.json（または $MEMO_CROSS_CONFIG）を書く
```

記録と出力は、既定では英語です。memo-cross をインストールする agent は、ユーザーが日本語で書いていれば日本語にするかを尋ね、日本語にするなら `memo-cross init --language ja` を実行します。

更新は `uv tool upgrade memo-cross` です。uv を使わない場合は、リポジトリを clone し、memo-cross を仮想環境にインストールします。

```bash
git clone https://github.com/t-0hmura/memo-cross && cd memo-cross
python3 -m venv "$HOME/.venvs/memo-cross"
"$HOME/.venvs/memo-cross/bin/python" -m pip install .
source "$HOME/.venvs/memo-cross/bin/activate"
memo-cross init
```

既定では、pip は memo-cross のビルドに必要な `setuptools>=77` を PyPI から取得します。オフラインでそのバージョン以降の setuptools が仮想環境に入っている場合は、`pip install` に `--no-build-isolation` を付けます。

## プラグインとしてインストール

プラグインには、skillと、`memo-cross setup` が入れるのと同じhookが入っています。先に上の手順でコマンドを入れ、`memo-cross init` を実行します。設定ファイルができるまで、プラグインのhookは何も出力しません。

Claude Code

```bash
claude plugin marketplace add t-0hmura/memo-cross
claude plugin install memo-cross@memo-cross
```

Claude Code 2.1.275以降のセッションでは、`/plugin install memo-cross --marketplace t-0hmura/memo-cross` で両方の手順を一度に実行できます。

Claude Codeで新しいセッションを開始するか、開いているセッションで `/reload-plugins` を実行します。

Codex

```bash
codex plugin marketplace add t-0hmura/memo-cross
codex plugin add memo-cross@memo-cross
```

Codexで新しいセッションを開始し、`/hooks` またはデスクトップアプリの **Settings > Hooks** でmemo-crossのhookを確認して信頼済みにします。Codexのhookを明示的に無効にしている場合は、`config.toml` の `[features]` で `hooks = true` に戻します。

プラグインのhookは、プラグインに同梱したコードを、`PATH` からPython 3.11以降を探すランチャーで実行します。見つからない場合は、クライアントを起動する環境で `MEMO_CROSS_PYTHON` に合うPythonのpathを設定します。合うPythonが無ければ、hookは何も出力しません。Claude CodeのBashツールでは、プラグインの `memo-cross` も呼び出せます。

hookの二重実行を避けるため、各クライアントではプラグインと `memo-cross setup` のどちらか一方を使います。プラグインに切り替えるときは、`~/.claude/settings.json`（コマンドの末尾が `hook claude`）または `~/.codex/hooks.json`（末尾が `hook codex`）からmemo-crossの古い項目を削除します。`CLAUDE_CONFIG_DIR` または `CODEX_HOME` を指定している場合は、そのディレクトリ内のファイルを編集します。セッションが読み込んだ項目は、各クライアントのプラグインとhookの画面で確認できます。

## 設定

設定ファイルにプロジェクトを書き足します（例は [examples/config.example.json](../examples/config.example.json)）。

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

`memo-cross add DIR` は、`sources` にプロジェクトの 1 行を足し、そのプロジェクトの `DECISIONS.md` と `LOG.md` が無ければ見出しだけのファイルを書きます（[migrate.ja.md](migrate.ja.md#プロジェクトに必要な物)）。

設定の中の相対パスは、設定ファイルのあるディレクトリを基準に解決します。ほかのキーはすべて省略できます。

| キー | 既定値 | 働き |
|---|---|---|
| `language` | `"en"` | 記録の書式、出力、通知、command の help の言語を選ぶ。日本語の記録には `"ja"` を使う（`memo-cross init --language ja` で書く）。 |
| `words` | `{}` | 選んだ preset の語を 1 つずつ置き換える。 |
| `write_project_files` | `true` | `false` にすると、`memo-cross note` はプロジェクトのファイルを書き換えない。決定と incident は store に入り、却下・撤回・済んだ作業・LOG の項目の記録は断る。 |
| `timezone` | システムの時間帯（`harness` source があれば `Asia/Tokyo`） | プロジェクトのファイルに書く日付の時間帯。 |
| `state_dir` | `$XDG_STATE_HOME/memo-cross`（`~/.local/state/memo-cross`） | cache と hook の状態を置くディレクトリ。 |
| `records_dir` | 各プロジェクトの `root` | すべてのプロジェクトの記録を、プロジェクトの外にまとめて置くディレクトリ。プロジェクト `petase-path` の `DECISIONS.md`・`LOG.md`・`log/`・`ARCHIVE.md` を `<records_dir>/petase-path/` で読み書きする。`AGENTS.md` は client が読むので、プロジェクトの `root` に残る。設定するときは、既にあるファイルをそこへ移す。 |
| `projects` | | 設定したプロジェクト（`harness` source が挙げるものなど）に足す `aliases` や `domains`：`{"petase-path": {"aliases": ["PETase path"]}}`。 |
| `hook` | | `mode`（`memo-cross init` が書く `"layers"` で、[hook](reference.ja.md#hook) に書いた動作になる。無いときは track の全文を出す）、`layers`（その hook の字数の上限、閾値、文献に関する語）、`startup_track`、`recall_words`（hook に状態をもう一度出させる prompt に当たる正規表現）、`state_dir` と `scene_log`（hook の状態と、出した規則の記録の置き場所）。`native_track` の既定は `"auto"` で、Claude Code が自分で読み込む track の状態を省く（[hook](reference.ja.md#hook)）。`"off"` にすると通常の状態を出す。`ledger` の既定は `true`。`false` にすると発言の保存と再表示を停止する。`hook.layers.literature_words` に `["paper", "論文"]` のような語のリストを設定すると、英語と日本語の既定語を置き換える。DOI と arXiv ID はどの設定でも判定に使う。 |
| `record` | | `confirm_similar`（`memo-cross init` が書く `true` で、同じ話題の有効な決定がプロジェクトにあると `record decide` が止まる）と `similar_min`（新しい決定の語のうち、既存の決定が持つ割合。既定は 0.5）。`archive`（`true` にすると、`record` の書き込みのたびに、track の現状と今後の作業の項目を先頭の 1 文にして原文を `ARCHIVE.md` へ移す。`record archive` と同じ動作で、既定は無効）。 |
| `index_dir` | システムの一時ディレクトリの下の、ユーザーごとのディレクトリ | 参照の索引（記録から作る SQLite のファイル）を置くディレクトリ。手元の disk に置く。 |
| `sessions` | `~/.claude`、`~/.codex` | 過去の session を探す client のディレクトリ（Claude Code は `projects/`、Codex は `sessions/` を探す）。キーは `claude` と `codex`。 |
| `scenes`、`domain_rules`、`core_rules` | | hook の規則（[hook](reference.ja.md#hook) を参照）。 |
| `keywords` | `store` 内の `keywords.tsv`（`memo-cross init` が設定） | キーワードの表のパス（複数のときはパスのリスト）。キーワードは記録の検索と [hook](reference.ja.md#hook) での呼び出しに使う。 |

`project` source には `"dated": false`（日付のついた作業ディレクトリを読まない）、`bookshelf` source には `"pages"`（PDF から取り出した本文の置き場所）、`harness` source には `"decisions_project"`（harness 自身の skill と規則が `D12` のように番号だけで引く決定を、どのプロジェクトの決定とするか）も指定できます。

### 既存の記録

既存のプロジェクトを取り込む手順は[migrate.ja.md](migrate.ja.md)にあります。この節では、その手順で使う設定を説明します。

各プロジェクトの root に、track を記す `AGENTS.md` と、経緯を記す `LOG.md` を置きます。`DECISIONS.md` では、既定の見出し `## Decisions` を使うか、話題ごとの `##` 見出しを設けて、決定を記録するときに `--topic` で指定します。`## Constraints` では、各制約の先頭（箇条書きでは記号の直後）に `S1` や `S2` のような番号を付けます。Claude Code の v2.1.277 以降は、作業ディレクトリとその上に `CLAUDE.md` が無ければ `AGENTS.md` を自分で読みます。`CLAUDE.md` があるプロジェクトと、それより前の版では、`CLAUDE.md` に `@AGENTS.md` の行を追加します。

既存の記録が preset と違う見出しを使うときは `words` を使います。たとえば次の設定では、track の `## Current state` と `## To do` を読み、`record done` は後者を使います。

```json
{
  "language": "en",
  "words": {
    "track_state": "Current state",
    "track_todo": "To do"
  }
}
```

見出しのキーには、ほかに `track_purpose`、`track_constraints`、`decision_heading`、`rejected_heading`、`must_heading` があります。`affects_label` は、memo-cross が書いて検査する incident の欄の名前を変えます。`hook_head` や `decision_written` のようなキーは出力の雛形を上書きします。すべてのキーと preset の値は [words.py](../src/memo_cross/words.py) の語の表にあります。上書きの値は空でない文字列にしてください。出力の雛形の placeholder と、読み取りの pattern の capture group は、上書きしても残してください。語は 1 つの設定のすべての source に効くので、既存のファイルに合うものを選んでください。

設定を確認し、自分の記録にある語で検索を試します。

```bash
memo-cross check
memo-cross search "自分の記録にある語"
```

`memo-cross check --records` では、記録の書式や参照も詳しく点検します。

## エージェントへの接続

`memo-cross setup claude` または `memo-cross setup codex` で、hook の設定と skill のインストールの内容を確認できます。`--apply` を付けると実際に変更します。setup は、setup の実行に使った Python（`python -m memo_cross`）を登録するので、仮想環境が PATH に無くても client は memo-cross を見つけられます。既存の hook の項目は残し、設定ファイルを初めて変えるときに `.bak` の写しを残します。`--config PATH` を付けると、hook に memo-cross の設定ファイルを渡します。変更を読み込ませるには client を再起動し、Codex では確認を求められたら新しい hook を確認してください。

`CLAUDE_CONFIG_DIR` や `CODEX_HOME` が設定されている場合、setup はその設定に従います。memo-cross には登録する server がありません。エージェントは shell から `memo-cross` コマンドを実行します。前の版が MCP サーバーを登録していた場合は、setup が外し方を示します。

手で設定するときは、skill を写し、hook の block の読み方と、どのコマンドを実行するかがエージェントに分かるようにします。

```bash
mkdir -p ~/.claude/skills && cp -r skills/memo-cross ~/.claude/skills/   # Claude Code
mkdir -p ~/.codex/skills && cp -r skills/memo-cross ~/.codex/skills/     # Codex
```

Claude Code の hook（`~/.claude/settings.json`）は次のとおりです。

```json
{"hooks": {
  "SessionStart": [{"matcher": "startup|clear|compact|resume", "hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "PreToolUse": [{"matcher": "Bash|Read|Edit|Write|NotebookEdit|Agent|AskUserQuestion|WebSearch|WebFetch", "hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "PostToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "PreCompact": [{"hooks": [{"type": "command", "command": "memo-cross hook claude"}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "memo-cross hook claude"}]}]
}}
```

Codex（`~/.codex/hooks.json`。`~/.codex/config.toml` の `[features]` に `hooks = true` を書く）では、上の例の `SessionStart`、`UserPromptSubmit`、`PreToolUse` の項目を使い、コマンドを `memo-cross hook codex`、`PreToolUse` の matcher を `Bash|exec_command|apply_patch` にします。`SessionStart` と `UserPromptSubmit` の handler には `"additionalContextLimit": 8000` を足します。Codex は既定で、約 2,500 token を超える hook の context を preview に置き換えるためです（`memo-cross setup codex` はこの値を書きます）。

clone したリポジトリで、設定した petase-path プロジェクトの名前を prompt に含めたときと、続けて tool を呼んだときの hook の出力を確認します。

```bash
memo-cross hook codex --dry-run --prompt 'Check the IRC jobs of petase-path' --cwd "$PWD" --tool-command 'sbatch irc_ts1.sh'
```

## 毎日の点検

毎日の点検（`memo-cross nightly`）を cron で 03:30 に流すときは、`/path/to/venv/bin/python` を memo-cross を入れた Python に置き換えてください。

```cron
30 3 * * * /path/to/venv/bin/python -m memo_cross nightly > /dev/null 2>&1
```
