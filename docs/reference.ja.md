# リファレンス

[English](reference.md) | 日本語

## hook

<img src="figures/session-hooks.ja.svg" alt="chatの画面で表した1つのsession。プロジェクトの名前が出たpromptにはその状態を、別のプロジェクトに触れたり論文について尋ねたりするpromptには1行の参照を、棚にある論文のweb検索には棚の写しを加え、通常のpromptには何も加えない。決定で答えが出ている質問は差し戻し、sbatchのコマンドには場面の規則を加え、道具の呼び出しが拒否されたturnは1回差し戻し、incidentの記録を求める。圧縮の後には、状態、ユーザーが述べたこと、sessionで記録した決定を戻す。" width="830">

hook は、エージェントが tool を呼ばなくても、会話に context を足します。各 block は `memo-cross：` で始まります。

- **状態**：session がプロジェクトの作業を始めると、track（`AGENTS.md`）から目的、新しい現状 2 項目、今後の作業、制約を出し、続けて有効な決定の件数と一覧の引き方を出します（6,000 字まで）。作業を始めたと扱うのは、作業中のプロジェクトが無いときに prompt がプロジェクトの名前に触れたとき（2 件まで）、後の prompt で作業がそのプロジェクトに移るとき（「次は petase-md」「petase-path に戻る」）、tool がそのプロジェクトの決定・ログ・アーカイブの記録を除くファイルを書くときです。compaction の後は、作業中のプロジェクトの短い状態を出します。中身は題の行、track の制約と分野の規則、決定の引き方です。前回の compaction からのユーザーの発言に関わる制約と規則は、関わりの強い順に全文で出し（track ごとに `compact_state_max` 字まで。既定は 1,500 字）、ほかは ID と冒頭の句だけを出します。カレントディレクトリのプロジェクトは残し、最後に触れたのが前回の compaction より前のプロジェクトは外します。resume では会話がそのまま戻るので、出した後で track が更新されたプロジェクトの状態だけを、もう一度出します。前の決定を尋ねる prompt（英語の設定では "do you remember"・"what did we decide"、`"language": "ja"` では「覚えてる？」「前に決めた」など。`"hook": {"recall_words": "…"}` で pattern を変えられます）でもう一度出します。ファイルが変わっても出し直しません。状態には track の最終更新日を示し、記録とファイル・コード、決定、制約が食い違うときは報告するよう案内します（案内は `recall` のテキスト出力にも表示します）。段の一覧（track の今後の作業が指す `PLAN.md`）は、session が書き込んだプロジェクトについてだけ、同じ context で 1 回出します。compaction の後を含め、session の開始時に表示の履歴をリセットします。resume では履歴を保ちます。
- **規則**：tool の呼び出しが場面の条件に当たると、その呼び出しの直前に、場面の `## Required rules` の見出しの下の行を出します。context ごとに 1 回です。その後も、場面の `operation` に当たる呼び出しのたびに、規則を短い形でもう一度出します。短い形は 1 規則 1 行で、指示だけを示します（「起きたこと → 対処」の形の incident の行は矢印の後だけを示し、日付を含む括弧は除きます）。1 回の呼び出しの短い形は、合わせて `op_max` 字（既定は 400 字）までです。shell の呼び出しでプロジェクト名を照合するときは、実行名の `memo-cross` を除き、引数はそのまま使います。prompt が場面の `prompt` に当たったときは、次の tool の呼び出しの直前に出します。subagent への依頼（Claude Code の `Agent`）が当たったときは、規則を示して依頼を 1 回だけ差し戻すので、エージェントは当てはまる内容を依頼文に書いて出し直します。compaction の後は、各場面の規則の全文を、その場面に当たる次の tool の呼び出しの直前にもう一度出します。共通の規則を持つ分野のプロジェクトでは、分野の規則のファイルにあるそのプロジェクトの行も、状態と一緒に出します（例：harness の研究分野の規則の行）。
- **参照**：prompt が別のプロジェクト、知識のファイル、skill、決定の番号（`D12`、`petase-path:D12`）に触れると、読む場所のパスを付けて 1 件 1 行で出します。論文や文献の棚の参照は、prompt に「論文」や `paper` などの語、DOI、arXiv ID のいずれかがあるときに出します。論文は記録の名前、題の固有の語、DOI、arXiv ID で特定します。参照は 5 行・600 字までです。web の検索・取得やダウンロードのコマンドが棚にある論文を指すときも、実行の前に同じ行を出します。決定には記録の日付を表示し、ファイルには最終更新日が分かり、選ばれた参照とともに上限に収まる場合に日付を付けます。キーワードの表（設定の `"keywords"`）があれば、prompt や subagent への依頼に記録のキーワードが出たときも、その記録の行を出します。表は 1 記録 1 行で、記録の ID（`petase-path:D12`、`skill:sbatch`、または `memo-cross search` が表示する ID）、tab、コンマ区切りのキーワードを書きます。`project:petase-md` の行は、そのプロジェクトを指す 1 行の参照を出します（作業中にはしません）。プロジェクトの決定と制約は、そのプロジェクトが作業中のときだけ出します。記録はキーワード 1 つで出ます。`hook.layers` の `keyword_hits` に数を書くと、その数のキーワードが出たときだけ出します（記録の種類ごとに書くときは `{"skill": 1, "project": 1, "*": 2}`）。新しい決定の行は `record decide … --keywords "a, b"` で足せます（そのプロジェクトの行がある表、無ければ最初の表に入ります）。
- **過去の失敗**：tool の呼び出しで変更するファイルや実行するスクリプトに、失敗・一部成功の試行や incident の記録があれば、ファイルごとに件数と最新の 1 件を 1 行で出します。会話ごとに 1 回です。memo-cross 自身を実行する呼び出しでは、その実行ファイルと引数についてはこの行を出しません。全部はエージェントが `memo-cross precheck FILE` で読みます。
- **質問**：エージェントがユーザーに質問する直前（Claude Code の `AskUserQuestion`）に、質問と選択肢を、作業中のプロジェクトの有効な決定・却下・制約と比べます。ほかのプロジェクトの決定・却下・制約と共通の規則とも、高い閾値で比べます。エージェントが選んだと記録された決定は、ユーザーの答えの代わりにならないので比べる対象から外します。記録がその質問に関わるときは、記録の行を 3 件まで示して、質問を 1 回だけ差し戻します。同じ質問をもう一度出すと通ります。
- **発言**：既定では、prompt と質問への答えを session の状態の隣のファイル（`<state_dir>/hook/<session>.ledger.jsonl`。本人だけが読めます）に原文のまま控えます（1 件 4,000 字まで）。compaction の後に古い順で出し（4,000 字まで。入りきらないときは新しい発言を優先します）、その session で記録した決定の ID も示します。`"hook": {"ledger": false}` で発言の保存と再表示を停止します。`memo-cross statements` は発言の控えの件数・容量・日付を表示し、`--delete` を付けると最終更新から 30 日を超えたファイルを削除します。Claude Code では、compaction の前に、常時の規則の Compact Instructions を要約の指示に足します。
- **失敗の兆候（guard に断られた tool の呼び出し、誤りを認めるエージェント自身の言葉）があり、incident を記録しないまま Claude の turn が終わる**と、記録するか、incident に当たらない理由を述べるよう、エージェントに 1 回求めます。

通常の prompt には何も付きません。作業ディレクトリを含むプロジェクトの状態は、開始時には出しません。client がそのプロジェクトの `AGENTS.md` を自分で読むためです（Claude Code の v2.1.277 以降は、作業ディレクトリとその上に `CLAUDE.md` が無ければ直接読み、あれば `@AGENTS.md` の行から読みます）。開始時にも出すときは、設定に `"hook": {"startup_track": true}` を書きます。`"hook": {"layers": {…}}` で上限を変えられます（`state_max`、`state_entries`、`compact_state_max`、`rule_max`、`op_max`、`ref_lines`、`ref_max`、`ledger_max` と、質問の照合の閾値 `ask_work`、`ask_other`、`ask_units`、`ask_lines`）。`"hook": {"mode": "layers"}` が無いときは、名前の出たプロジェクトの track の全文と決定の索引を出し、参照・質問の照合・発言の控えはありません。`harness` source を使うときは、harness 自身の hook と memo-cross の hook のどちらか一方だけを有効にしてください。

**client 自身のメモリとの併用**　Claude Code（v2.1.277 以降）は、session を始めたディレクトリとその上のディレクトリの `AGENTS.md` を自分で読み込み、compaction の後にも読み直します。この track には、hook は状態の代わりに、ファイルを示す 1 行、決定の引き方、分野の規則だけを出します。判定はファイルで行います。track が session を始めたディレクトリかその上にあり、そこから上に `CLAUDE.md`・`.claude/CLAUDE.md`・`CLAUDE.local.md` が無いことが条件です（ユーザー自身の `~/.claude/CLAUDE.md` は数えません。プロジェクトのディレクトリの `CLAUDE.md` が `@AGENTS.md` を取り込んでいれば、track は読み込まれます）。古い Claude Code を使うときや **Project instructions** の設定を変えているときは、`"hook": {"native_track": "off"}` で状態を出すようにします。Codex の session には今までどおり状態を出します。Claude Code の auto memory は、エージェントが書いたメモをリポジトリごと、端末ごとに `~/.claude/projects/<project>/memory/` に保存し、有効な場合は `MEMORY.md` の先頭 200 行または 25 KB のうち先に達する方までを読み込みます。Codex のメモリは `$CODEX_HOME` に生成され、既定では無効です。memo-cross はどちらのメモリも読み書きしません。守るべき決定や規則は `memo-cross record` で決定としてプロジェクトのファイルに残してください。session を始めたディレクトリより下にあるプロジェクトの track は、エージェントがそこのファイルを読んだときに Claude Code が読み込みます。この track には、hook は状態の代わりにそのことを伝える 1 行と、決定の引き方、分野の規則を出し、compaction の後には短い状態を出します。条件は、プロジェクトのディレクトリにも、session を始めたディレクトリとその上にも、`CLAUDE.md`・`.claude/CLAUDE.md`・`CLAUDE.local.md` が代わりに置かれていないことです。Claude Code の `claudeMdExcludes` が指す track には状態を出します。

hook は、名前を参照の索引（`index_dir` の SQLite のファイル）から引きます。索引は、記録が変わると `memo-cross` のコマンドと、hook が切り離して起動する子 process が作り直します。

場面には、きっかけと、規則を `Required rules` の節に書いたファイルを指定します。`harness` source は場面を `scenes.tsv` から取ります。設定に場面を足すこともできます。

```json
"scenes": [{"name": "sbatch", "prompt": "sbatch|submit", "command": "sbatch", "paths": ["*.slurm"],
            "operation": "^Bash .*\\bsbatch\\s", "step": "each:\\bsinfo\\b",
            "projects": "*", "rules": "~/work/petase-path/RULES.md#Jobs"}]
```

`prompt` と `command` は正規表現（大文字と小文字を区別しない）、`paths` は tool が読み書きするファイルの名前か全体のパスに当てる glob、`rules` はファイルのパスで、`#` と、`Required rules` の見出しを含む節の題を続けられます。`operation`（`scenes.tsv` では `操作`）は `[n,…:]正規表現` で、tool の呼び出しごとの 1 行 `<tool 名> <対象>` に当てます。対象は shell のコマンド、ファイルのパス、`Agent <種類> <説明>`、`Skill <名前>`、または検索語や URL です。番号は短い形で出す規則を選びます（無ければ全部）。操作の組ごとに、同じ名前と規則のファイルで場面を複数書けます。`step`（`手順`）は `[each:|context:]正規表現` で、同じ 1 行に当てます。操作の前に必要な手順を表し、`memo-cross eval --scenes` が数えます。`context`（既定）では同じ context でそれより前に、`each:` では操作のたびにその前に、手順があれば守ったと数えます。`projects` は `*`、コンマ区切りのプロジェクト名、または `domain=<name>` です。プロジェクト名を指定した場面は、そのプロジェクト（prompt で名前を出したもの、session で前に出したもの、作業で触れるファイルを含むもの）にだけ効きます。分野の共通の規則は `"domain_rules": {"<domain>": "<file>"}`（harness では研究分野の `RESEARCH.md`）、常時の規則は `"core_rules": "<file>"`（harness の `AGENTS.md`）から取ります。

作業役のエージェントにプロジェクトの context を渡すときは、依頼文を stdin で `memo-cross brief <dir> -` に渡し、出力を依頼文の前に付けます。出力には、プロジェクトの制約、決定の引き方、依頼文に当たる場面の規則が入ります。

## コマンド

<img src="figures/agent-commands.ja.svg" alt="エージェントが実行するコマンド。memo-cross search と recall で記録を調べる。memo-cross record の decide、incident、done で、ユーザーの言葉を付けた決定、エージェント自身の選択、incident、完了した作業をプロジェクトのファイルに書く。memo-cross reconcile は、ファイルと照合する記録を一覧にする。memo-cross note rule で共通の規則を提案し、ユーザーが memo-cross review で承認する。" width="830">

| コマンド | 働き |
|---|---|
| `recall PROJECT [--task TEXT] [--command CMD] [--path FILE] [--json]` | プロジェクトの状態、command か path が当たる場面の規則、task が名前を挙げた記録と task に当たる記録の行を出す。当たる記録は、そのプロジェクトの記録を 8 件まで、名前か目的が task に合う skill（最もよく合う skill の点数の 1/3 以上のもの）、task の語を 2 つ以上含み、その語の 2 割以上を含む共通の規則と知識、ほかのプロジェクトの記録を 4 件まで。skill と共通の規則に件数の上限は無く、関連の強さで決まる。`--json` は、当たった記録を本文つきで返す。 |
| `search QUERY [-p PROJECT] [-k KIND] [-s STATUS] [-n LIMIT] [--json]` | 日本語か英語の語、`petase-path:D12` のような ID、題、表のキーワードで検索する。`-p` を省くと、全プロジェクト・共通の規則・skill・論文を検索する。query が空のときは、`-p` か `-k` を指定すると、当たる記録を順に並べる（決定は番号順）。 |
| `read ID… [--history] [--json]` | 各記録の今の本文をファイルから読み直して出し、その revision も出す。`--history` を付けると、この記録が置き換えた記録と、この記録を置き換えた記録も出す。 |
| `note KIND TITLE [--project P] [--body TEXT\|-] [--conditions TEXT] [--source ID\|PATH] [--supersedes ID] [--key KEY]` | `knowhow`・`rule`・`note` を store に書き、ほかのプロジェクトの関係する記録を 3 件まで返す。同じ `--key` と同じ入力でやり直すと、最初の呼び出しが書いた内容を返す。 |
| `record decide PROJECT "decision" ("words" [--by user] \| --by agent) [--topic T] [--title T] [--keywords "a, b"] [--replaces D<n> \| --corrects D<n> \| --beside D<n>]`、`record keywords ID "a, b"`、`record reject PROJECT "proposal" "reason"`、`record retract PROJECT D<n> "reason"`、`record done PROJECT N`、`record log PROJECT "title" "line"…`、`record incident PROJECT "title" "line"… --affects "search: result"`、`record incident --minor PROJECT "title"`、`record attempt PROJECT FILE "what was tried" failed\|partial\|worked`、`record index PROJECT [--dry-run] [--move-replaced]`、`record archive PROJECT`、`rotate [--month YYYY-MM] [--min-age SECONDS] LOG.md…` | プロジェクトのファイルに書く（[プロジェクトのファイルへの書き込み](records.ja.md#プロジェクトのファイルへの書き込み)を参照）。`--by agent` はエージェントが選んだ内容を記録し、ユーザーの言葉は省略できる。 `record keywords ID "a, b"` は既存の記録にキーワードを追加する。 |
| `refs TARGET`、`refs --check`、`refs --cites FILE [--edges]`、`refs --used-in PAPER [--edges]`、`map [words]`、`decisions PROJECT [--offset N]` | 参照、地図の行、有効な決定の一覧。 |
| `history PROJECT D<n>`、`lines words… [--limit N]`、`related DIR` | ある決定の前後の置き換え・訂正・撤回のつながり。全プロジェクトの有効な決定・却下・制約の行と LOG の項目（前の月を含む）の検索（当たりが同じなら新しい順）。stdin の文と同じ主題の、ほかのプロジェクトの有効な決定（`record` が決定の後に示すもの）。 |
| `nightly [--no-rotate] [--no-catalog] [--out FILE]` | 毎日の点検を 1 回で行う。各 `LOG.md` から今月より前の月の項目を移し、各棚の `CATALOG.tsv` を書き、後の決定が本文で置き換えた・訂正したのに `DECISIONS.md` に残る決定の行、置き換え済みの決定への参照、壊れた参照、記録の形の問題、incident の総ざらいの期限を報告する。語の重なりから、同じ主題の有効な決定の組、似た incident の束、複数のプロジェクトに共通する決定・制約（共通の規則の候補）も示す。`memo-cross reconcile` を既定の引数で実行した場合の候補件数も示す。報告は `<state_dir>/nightly.txt`（`--out` を付けるとその file）にも書く。題が `incident review` の LOG の項目（`memo-cross record log PROJECT "incident review" …`）が総ざらいの記録になる。 |
| `reconcile [PROJECT] [--limit N] [--json]` | 今も有効な記録のうち、元のファイルと照合する候補を一覧にする。`PROJECT` を省くと、設定済みの全プロジェクトが対象。対象は有効な決定、制約、track の現状と今後の作業の項目で、LOG、日付ディレクトリの記録、置き換え済みの決定は経緯として対象から外す。存在しないパスを指す記録、指しているファイル（設定済みのプロジェクトまたはホーム内）が記録日より後に更新された記録、記録日から 180 日を超えた有効な決定を示す。この順に優先し、条件が同じなら古い日付から、既定で 20 件まで表示する。各行に ID・日付・理由・記録のファイルと行番号を示す。原文の番号がない現状・今後の作業は、ID で該当する節を開ける。`--json` では同じ項目を持つオブジェクトの一覧を返す。記録の読み取りだけを行う。 |
| `statements [--older-than DAYS] [--delete]` | 発言の控えの件数・合計バイト数・最古と最新の更新日・`DAYS` 日より古いファイルの件数を表示する。既定は 30 日。`--delete` を付けると hook の状態ディレクトリにある該当ファイルを削除し、`--older-than 0 --delete` を指定すると、そこにある発言の控えをすべて削除する。 |
| `papers words…`、`papers --update`、`sessions [-q TEXT] [--codex]`、`shelf catalog`、`shelf check INBOX` | 論文の全文検索、PDF の本文の取り出し、過去の session、棚の `CATALOG.tsv`、新しい PDF と棚の照合。 |
| `hook claude\|codex`、`brief DIR [-]` | hook と、作業役への依頼文の前に付ける context。 |
| `hook claude\|codex --dry-run --prompt TEXT [--cwd DIR] [--tool-command CMD]` | 保存された状態を読み書きせずに、新しい session での出力、文字数、当たったもの、量のために削ったものを出す。 |
| `setup claude\|codex [--apply] [--config PATH]` | user 単位の hook と skill について、変更の内容を示すか、変更する。 |
| `init [--store DIR] [--harness DIR] [--language en\|ja] [--force]` | 設定ファイルを書く。store と言語を指定でき、既存の harness を source に追加できる。既存の設定を上書きするには `--force` を付ける。 |
| `add [DIR] [--name NAME] [--alias A]… [--domain D]…` | ディレクトリ（省くと作業ディレクトリ）をプロジェクトとして登録する。設定の `sources` に 1 行を足し、設定のほかの行は書かれたまま残す。`DECISIONS.md` と `LOG.md` が無ければ、見出しだけのファイルを書く。登録済みのディレクトリでは設定を変えず、ほかのプロジェクトが使っている名前では何も変えない。 |
| `review ID STATE` | 提案された規則など、store の記録の review の状態を決める（[規則の承認](records.ja.md#規則の承認)を参照）。 |
| `check [--records]` | 件数と問題を報告する。`AGENTS.md` と `CLAUDE.md`・`.claude/CLAUDE.md`・`CLAUDE.local.md` のいずれかが併存し、どのファイルにも `@AGENTS.md` の取り込みが無いプロジェクトを報告する。Claude Code が推奨する 200 行か、Codex が読み込む指示ファイル全体の既定の上限 32 KiB を超えた track も報告する。`--records` を付けると、`LOG.md` の行番号への参照、過去 14 日の incident で `Affects:` の行の無いもの、16 KB を超え話題も索引も無い `DECISIONS.md`、壊れた参照、置き換え済みの決定への参照も示す。 |
| `precheck FILE… [--json]` | ファイルごとに、試行の記録とそのファイルを挙げた incident を新しい順に出す。 |
| `visualize [-p PROJECT] [-o FILE] [--open]` | 記録の 3 画面（全プロジェクトの一覧、プロジェクトの時系列、記録が挙げたファイルの地図）を、オフラインで開ける 1 つの HTML ファイルに書き出す。`-p` を付けると、そのプロジェクトだけを載せて時系列から開く。既定のファイルは `<state_dir>/visualize.html`。 |
| `eval cases.json`、`eval --scenes [FILE…] [--days N] [--codex] [--json] [--examples K]` | 検索の事例の一覧について、期待した記録との一致と誤検出を報告する。`--scenes` では、記録された session で、各場面の操作が手順の後に来た割合を報告する。 |

検索は、漢字やカタカナの連なりを 1 文字ずつずらした 2 文字の組に分け、ASCII の語は語全体で当てます。メモ（種類 `note` の記録。日付のついたディレクトリのものなど）は数が多く、本文も長いので、点数に 0.7 を掛けます。置き換え済み・撤回・保管の記録は、`-s` でその状態を指定したときだけ出ます。

## 評価

`memo-cross eval cases.json` は、`[{"query": "IRC", "projects": ["petase-path"], "expect": ["petase-path:D12"]}]` のような JSON の検索の事例の一覧を流します。期待した ID のどれかが上位の結果（既定は 5 件。`-k` で変えられます）にあれば合格です。`expect` が空の事例では query の結果が無いはずで、結果が 1 件でも出れば誤検出に数えます。

`memo-cross eval --scenes` は、記録された session を再生し、`operation` と `step` の両方を持つ場面の行ごとに、手順の後に来た操作の数を報告します。読むのは指定した FILE、無ければ直近 N 日（既定は 7 日）の transcript です。Claude Code の session とその subagent、`--codex` では Codex の rollout を、`sessions` のディレクトリから読みます。tool の呼び出しは hook と同じ形で読み、transcript 1 本を 1 つの context とし、compaction で新しい context に入ります。出力は、行ごとに場面、操作の pattern、操作の数、手順の後に来た数、割合、transcript の数を示し、手順の無かった操作を K 件まで（既定は 3 件）`file:line` と操作で示します。`--json` では行をオブジェクトで返します。release の前に `memo-cross eval --scenes --days 7` を実行し、前の release と割合を比べます。

## 開発

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests
```

試験は、`tests/fixtures/` の架空の 2 つのプロジェクトの配置と、一時ディレクトリを使います。
