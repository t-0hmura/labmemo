# リファレンス

[English](reference.md) | 日本語

## 0.3.0 の変更点

- `record decide --replaces`・`--corrects` または `record retract` で決定を変更すると、その決定を前提とする、または引用する有効な決定を、全プロジェクトから 10 件まで一覧にします。全件は `dependents PROJECT D<n>` でいつでも出力できます。`nightly` は、前提が変わった決定と、直近 7 日に変わった決定を引用する決定を報告します。
- `record decide --rests-on "D3, other-project:D5"` で、新しい決定の前提になる決定を指定できます。前提の決定が変わると、`decisions`・`read`・`search`・`recall` と hook の 1 行参照が、その決定に要確認の印を付けます。既存の決定の前提は `record premises` で設定・更新します。
- `record reject --reopen-when "条件"` で、却下した案を再検討する条件を記録できます。
- `search` は、該当する記録が無かった検索語を保存します。`nightly` は、そのうち今も該当する記録が無い検索語を一覧にし、キーワードに追加できるようにします。
- agy の hook は、圧縮の後に状態とユーザーの発言を再び渡します。また、バックグラウンドの作業の通知で turn が始まったときに、同じ prompt を二重に保存しなくなりました。

## hook

<img src="figures/session-hooks.ja.svg" alt="chat の画面で表した 1 つの session。プロジェクト名が出た prompt にはその状態を、別のプロジェクトに触れたり論文について尋ねたりする prompt には 1 行の参照を、本棚にある論文の web 検索には本棚の写しを加え、通常の prompt には何も加えない。sbatch のコマンドには場面の規則を加える。tool の呼び出しが拒否された turn は 1 回差し戻し、incident の記録を求める。圧縮の後には、状態、ユーザーの発言、session で記録した決定を戻す。" width="830">

hook は、エージェントが tool を呼ばなくても、会話に context を追加します。各 block は `research-mem：` で始まります。通常の prompt には何も追加しません。hook は、名前を参照の索引（`index_dir` の SQLite ファイル）から引きます。索引は、記録が変わると `research-mem` のコマンドと、hook が切り離して起動する子 process が再構築します。

### hook が追加する context

- **状態**：track（`AGENTS.md`）からプロジェクトの目的、最新の現状 2 項目、今後の作業、制約を出力し、続けて有効な決定の件数と一覧の引き方を出力します（6,000 字まで）。共通の規則を持つ分野のプロジェクトでは、分野の規則ファイルにあるそのプロジェクトの行も、状態とあわせて出力します（例：harness の研究分野の規則の行）。状態には track の最終更新日を示し、記録とファイル・コード、決定、制約が食い違うときは報告するよう案内します（案内は `recall` のテキスト出力にも表示します）。
  - 作業の開始：session がプロジェクトの作業を始めたとみなすのは、作業中のプロジェクトが無い状態で prompt がプロジェクト名に触れたとき（2 件まで）、後の prompt で作業がそのプロジェクトに移るとき（「次は petase-md」「petase-path に戻る」）、または tool がそのプロジェクトで決定・ログ・アーカイブの記録以外のファイルに書き込むときです。
  - compaction の後：作業中のプロジェクトの短い状態を出力します。内容は、題の行、track の制約と分野の規則、決定の引き方です。作業ディレクトリのプロジェクトは残し、最後に触れたのが前回の compaction より前のプロジェクトは除外します。前回の compaction 以降のユーザーの発言に関わる制約と規則は、関わりの強い順に全文を出力し（track ごとに `compact_state_max` 字まで。既定は 1,500 字）、それ以外は ID と冒頭の句だけを出力します。
  - 状態の再表示：resume では会話がそのまま戻るため、前回の出力後に track が更新されたプロジェクトの状態だけを再度出力します。前の決定を尋ねる prompt（英語の設定では "do you remember"・"what did we decide"、`"language": "ja"` では「覚えてる？」「前に決めた」など。`"hook": {"recall_words": "…"}` で pattern を変更できます）でも、状態を再度出力します。ファイルが変わっても再出力しません。
  - 段の一覧：track の今後の作業が指す `PLAN.md` は、session が書き込んだプロジェクトについてだけ、同じ context で 1 回出力します。compaction の後を含め、session の開始時に表示の履歴をリセットし、resume では履歴を保持します。
- **規則**：tool の呼び出しが場面の条件に該当すると、その呼び出しの直前に、場面の `## 必須` の見出しの下の各行の指示（矢印の後。日付と引用を除く）と、全文の path を出力します。context ごとに 1 回です。compaction の後は、その場面に該当する次の tool の呼び出しの直前に、もう一度出力します。
  - 後の呼び出し：場面の `operation` に一致すると、直前の compaction 以降にまだ示していない指示だけを短縮版で出力します。短縮版は 1 規則 1 行で、指示だけを示します（「起きたこと → 対処」の形の incident の行は矢印の後だけを示し、日付を含む括弧は除きます）。1 回の呼び出しで出力する短縮版は、合わせて `op_max` 字（既定は 400 字）までです。
  - きっかけと subagent：prompt が場面の `prompt` に一致したときは、次の tool の呼び出しの直前に規則を出力します。新しい subagent への依頼（Claude Code の `Agent`。context を共有する fork は除く）が場面に該当したときは、規則を示して依頼を 1 回だけ差し戻すので、エージェントは該当する内容を依頼文に書いて出し直します。shell の呼び出しでプロジェクト名を照合するときは、実行名の `research-mem` を除き、引数はそのまま使います。
- **参照**：prompt が別のプロジェクト、知識のファイル、skill、決定の番号（`D12`、`petase-path:D12`）に触れると、読む場所のパスを付けて 1 件 1 行で出力します（5 行・600 字まで）。決定には記録の日付を表示します。ファイルには、最終更新日が分かり、選ばれた参照とともに上限に収まる場合に日付を付けます。
  - 論文と本棚：論文や本棚の参照は、prompt に「論文」や `paper` などの語、DOI、arXiv ID のいずれかが含まれるときに出力します。論文は記録の名前、題の固有の語、DOI、arXiv ID で特定します。web の検索・取得やダウンロードのコマンドが本棚にある論文を指すときも、実行の前に同じ行を出力します。
  - キーワードの表：キーワードの表（設定の `"keywords"`）がある場合、prompt や subagent への依頼に記録のキーワードが含まれるときも、その記録の行を出力します。表は 1 記録 1 行とし、記録の ID（`petase-path:D12`、`skill:sbatch`、または `research-mem search` が表示する ID）、tab、コンマ区切りのキーワードを書きます。`project:petase-md` の行があると、hook はそのプロジェクトを指す 1 行の参照を出力し、そのプロジェクトを作業中にはしません。プロジェクトの決定と制約は、そのプロジェクトが作業中のときだけ出力します。記録はキーワード 1 つで出力されます。`hook.layers` の `keyword_hits` に数を指定すると、その数のキーワードが出たときだけ出力します（記録の種類ごとに指定する場合は `{"skill": 1, "project": 1, "*": 2}`）。新しい決定の行は `record decide … --keywords "a, b"` で追加できます（そのプロジェクトの行がある表、無ければ最初の表に入ります）。
- **過去の失敗**：tool の呼び出しで変更するファイルや実行するスクリプトに、失敗・一部成功の試行の記録がある場合、ファイルごとに件数と最新の 1 件を 1 行で出力します（context ごとに 1 回と、件数や最新の記録が変わったとき）。research-mem 自身を実行する呼び出しでは、その実行ファイルと引数についてはこの行を出力しません。全件はエージェントが `research-mem precheck FILE` で読みます。
- **incident の指示**：tool の呼び出しで書き込み・実行するファイルやディレクトリ、またはその作業ディレクトリが incident の指示の対象（`対象：` の行）に当たると、指示（`指示：` の行）を対象と記録の ID とともに出力します（context ごとに 1 回）。読むだけの呼び出し（Read・Grep・Glob と、`cat`・`grep`・`ls`・`git log` などだけのシェルの行）の前には出しません。ファイルへの指示を優先し、次に上のディレクトリへの指示を示します。同じ日付ディレクトリ（`YYYYMMDD_…`）内の別のファイルへの指示は `precheck` だけに表示します。2 つ以上のプロジェクトを含むディレクトリへの指示は、その下には当たりません。1 回に出す指示は `ref_lines` 件（既定は 5 件）までで、合わせて `rule_max` 字に収めます。入りきらない指示は件数だけを示し、一覧を出す `research-mem precheck` のコマンドを添えます。
  - 失敗の直後：Claude Code では、tool の呼び出しが失敗した直後に、指示を 4 件まで出力します。記録したエラー文（`エラー文：`）がエラーの出力に含まれる指示を先に、次に呼び出しの対象の path への指示を出します（エラーの出力にだけ出てくる path は照合しません）。呼び出しの前に出した指示も、ここでもう一度出ることがあります。中断した呼び出しには出力しません。
- **発言**：既定では、prompt と質問への答えを session の状態ファイルと同じディレクトリのファイル（`<state_dir>/hook/<session>.ledger.jsonl`。本人だけが読めます）に控えます（1 件 4,000 字まで）。発言の控えと過去の session のキャッシュでは、検出した認証情報を `[REDACTED]` に置き換えます。`ledger.redact` を `false` にすると置き換えを停止します。検出する認証情報の正規表現は `ledger.redact_patterns` に追加できます（既定は `[]`）。`research-mem nightly --apply` が、発言の控えと session のキャッシュを最終更新から何日で `<state_dir>/archive/` に移すかは、`ledger.keep_days` で指定します。既定の `0` では、すべてのファイルを元の場所に残します。compaction の後には、終わっていない turn の発言（Codex 以外では前の compaction より後の発言も含む）と、すべての質問への答え（同じ質問を再び尋ねたときは最新の答え）を古い順に出力します（4,000 字まで。入りきらないときは新しい発言を優先します）。あわせて、要約にある承認や答えは、ここに出した発言と答え、または記録した決定にあるときだけ根拠にするよう求める 1 行と、その session で記録した決定の ID を示します。`"hook": {"ledger": false}` で発言の保存と再表示を停止します。Claude Code では、compaction の前に、常時の規則の Compact Instructions を要約の指示に追加します。
- **引き継ぎ**：Claude Code では、compaction の後の各 prompt で、transcript から tool の呼び出しと不具合（guard の拒否、ユーザーの拒否、incident の記録）を数えます。次のどちらかに当たると、compaction の間の区間ごとに 1 回、track と日付のディレクトリの README に引き継ぎを書き、新しい session で続けるようユーザーに提案することをエージェントに求めます。1 つは、区間の不具合の率が session 全体の `clear_ratio` 倍（既定は 1.5 倍）以上で、区間に呼び出しが `clear_calls` 回（既定は 30 回）以上、不具合が `clear_events` 件（既定は 3 件）以上あるとき、もう 1 つは作業の区切り（「ありがとう」「ここまで」などの締めの言葉、別のプロジェクトへの移動）です。あわせて、compaction の後に track を書いたかを示します。
- **未記録の失敗**：失敗の兆候（guard に拒否された tool の呼び出し、誤りを認めるエージェント自身の言葉）があり、incident を記録しないまま Claude の turn が終わると、記録するか、incident に該当しない理由を述べるよう、エージェントに 1 回求めます。

### 設定

- **開始時の track**：作業ディレクトリを含むプロジェクトの状態は、開始時には出力しません。client がそのプロジェクトの `AGENTS.md` を自身で読み込むためです（Claude Code の v2.1.277 以降は、作業ディレクトリとその上に `CLAUDE.md` が無ければ直接読み込み、あれば `@AGENTS.md` の行から読み込みます）。開始時にも出力する場合は、設定に `"hook": {"startup_track": true}` を書きます。
- **上限**：`"hook": {"layers": {…}}` で、上限（`state_max`、`state_entries`、`compact_state_max`、`rule_max`、`op_max`、`ref_lines`、`ref_max`、`ledger_max`）と、引き継ぎの基準（`clear_ratio`、`clear_calls`、`clear_events`）を変更できます。
- **cache の置き場**：`"cache_dir"`（環境変数 `RESEARCH_MEM_CACHE_DIR` が優先、既定は `state_dir`）で、解析済みの記録と語数の cache の保存先を指定します。hook の状態、発言の控え、報告は `state_dir` に残ります。
- **判定のモデル**：`"judge": {"command": ["claude", "-p", "--model", "haiku"], "timeout": 120}` で、prompt を標準入力から読み、JSON を 1 つ出力するコマンドを指定します。`research-mem judge` と `nightly` が、指示の下書きの作成と記録の判定にこのモデルを使います。hook はこのモデルを呼びません。指定が無いときは、これらの手順を省きます。
- **harness source**：`harness` source を使うときは、harness 自身の hook と research-mem の hook のどちらか一方だけを有効にしてください。
- **agy**：agy の hook には prompt と compaction の event が無く、tool の呼び出しで context も追加できません。hook は、turn の最初のモデル呼び出し（`PreInvocation`）の前に prompt を読み取ってその context を渡し、tool の呼び出しの context は次のモデル呼び出しの前に渡します。圧縮と、ユーザーの発言でなく通知で始まった turn は、agy の履歴のファイルから判別します。止める tool の呼び出しには理由とともに `"decision": "deny"` を返し、それ以外の呼び出しには何も出力しないため、agy 自身の承認が適用されます。

### client 自身のメモリ

- **Claude Code が読み込む track**：Claude Code（v2.1.277 以降）は、session を始めたディレクトリとその上のディレクトリの `AGENTS.md` を自身で読み込み、compaction の後にも読み直します。この track には、hook は状態の代わりに、ファイルを示す 1 行、決定の引き方、分野の規則だけを出力します。判定はファイルで行います。track が session を始めたディレクトリかその上にあり、そこから上に `CLAUDE.md`・`.claude/CLAUDE.md`・`CLAUDE.local.md` が無いことが条件です（ユーザー自身の `~/.claude/CLAUDE.md` は数えません。プロジェクトのディレクトリの `CLAUDE.md` が `@AGENTS.md` を取り込んでいれば、track は読み込まれます）。
- **session のディレクトリより下のプロジェクト**：session を始めたディレクトリより下にあるプロジェクトの track は、エージェントがそこのファイルを読んだときに Claude Code が読み込みます。この track には、hook は状態の代わりにそのことを伝える 1 行と、決定の引き方、分野の規則を出力し、compaction の後には短い状態を出力します。条件は、プロジェクトのディレクトリにも、session を始めたディレクトリとその上にも、`CLAUDE.md`・`.claude/CLAUDE.md`・`CLAUDE.local.md` が代わりに置かれていないことです。
- **例外と Codex**：Claude Code の `claudeMdExcludes` が指す track には状態を出力します。古い Claude Code を使う場合や **Project instructions** の設定を変更している場合は、`"hook": {"native_track": "off"}` を指定して状態を出力させます。Codex と agy の session には通常の状態を出力します。
- **auto memory**：Claude Code の auto memory は、エージェントが書いたメモをリポジトリごと、端末ごとに `~/.claude/projects/<project>/memory/` に保存し、有効な場合は `MEMORY.md` の先頭 200 行または 25 KB のうち先に達する方までを読み込みます。Codex のメモリは `$CODEX_HOME` に生成され、既定では無効です。research-mem はどちらのメモリも読み書きしません。守るべき決定や規則は、`research-mem record` で決定としてプロジェクトのファイルに残してください。

### 場面と共通の規則

場面には、きっかけと、規則を `必須` の節に書いたファイルを指定します（`"language": "en"` では `Required rules`。見出しの語は [records.ja.md](records.ja.md) の表にあります）。`harness` source は場面を `scenes.tsv` から読み込みます。設定に場面を追加することもできます。

```json
"scenes": [{"name": "sbatch", "prompt": "sbatch|submit", "command": "sbatch", "paths": ["*.slurm"],
            "operation": "^Bash .*\\bsbatch\\s", "step": "each:\\bsinfo\\b",
            "projects": "*", "rules": "~/work/petase-path/RULES.md#Jobs"}]
```

- `prompt` と `command`：正規表現（大文字と小文字を区別しない）。
- `paths`：tool が読み書きするファイルの名前か全体のパスに照合する glob。
- `rules`：ファイルのパス。後に `#` と、`必須` の見出しを含む節の題を続けられます。
- `operation`（`scenes.tsv` では `操作`）：`[n,…:]正規表現`。tool の呼び出しごとの 1 行 `<tool 名> <対象>` に照合します。対象は shell のコマンド、ファイルのパス、`Agent <種類> <説明>`、`Skill <名前>`、または検索語や URL です。先頭の番号は短縮版で出力する規則を選びます（無ければすべて）。操作の組ごとに、同じ名前と規則ファイルで場面を複数書けます。
- `step`（`手順`）：`[stop:][each:|context:]正規表現`。同じ 1 行に照合し、操作の前に必要な手順を表します。`research-mem eval --scenes` が数えます。`context`（既定）では同じ context でそれより前に、`each:` では操作のたびにその前に手順があれば、守ったと数えます。`stop:` を付けると、hook は手順の無い操作を止め、手順と場面の規則を理由に示します。compaction の後と新しい context では、手順をもう一度求めます。ただし Claude Code の compaction の後、クライアントが全文を添付し直す skill（1 つ 5,000 token、合計 25,000 token まで、新しい順）の手順は済んだままにします。skill を起動する prompt（`/write …`）は、手順 `Skill write` として数えます。
- `projects`：`*`、コンマ区切りのプロジェクト名、または `domain=<name>`。プロジェクト名を指定した場面は、そのプロジェクト（prompt で名前を出したもの、session で前に出したもの、作業で触れるファイルを含むもの）にだけ適用されます。

分野の共通の規則は `"domain_rules": {"<domain>": "<file>"}`（harness では研究分野の `RESEARCH.md`）から、常時の規則は `"core_rules": "<file>"`（harness の `AGENTS.md`）から読み込みます。

### 作業役への context

作業役のエージェントにプロジェクトの context を渡すときは、依頼文を stdin で `research-mem brief <dir> -` に渡し、出力を依頼文の前に付けます。出力には、プロジェクトの制約、決定の引き方、依頼文に該当する場面の規則が含まれます。

## コマンド

<img src="figures/agent-commands.ja.svg" alt="エージェントが実行するコマンド。research-mem search と recall で記録を調べる。research-mem record の decide、incident、done で、ユーザーの言葉を付けた決定、エージェント自身の選択、incident、完了した作業をプロジェクトのファイルに書く。research-mem reconcile は、ファイルと照合する記録を一覧にする。research-mem note rule で共通の規則を提案し、ユーザーが research-mem review で承認する。" width="830">

人が実行するコマンドは 7 つです。導入の `init`・`add`・`setup`・`check`、エージェントの提案を承認する `review`・`judge approve`、毎日の保守の `nightly`。残りはエージェントが skill 経由で実行します（主に `recall`・`search`・`read`・`precheck`・`record`）。どのコマンドも人が実行できます。

### 設定とプロジェクト

| コマンド | 説明 |
|---|---|
| `init [--store DIR] [--harness DIR] [--language en\|ja] [--force]` | 設定ファイルを作成する。store と言語を指定でき、既存の harness を source に追加できる。`--force` で設定を上書きすると、`sources`、`exclude_paths`、`sessions` を引き継ぎ、引き継いだ項目名を表示する。 |
| `add [DIR] [--name NAME] [--alias A]… [--domain D]…` | ディレクトリ（省略時は作業ディレクトリ）をプロジェクトとして登録する。設定の `sources` に 1 行を追加し、設定のほかの行は書かれたまま残す。`AGENTS.md`、`DECISIONS.md`、`LOG.md` のうち、存在しないファイルを作成する。`recall` は `AGENTS.md` からプロジェクトの現状を読み込む。登録済みのディレクトリでは設定を変更せず、ほかのプロジェクトが使っている名前では何も変更しない。 |
| `setup claude\|codex\|agy [--apply] [--config PATH]` | ユーザー単位の hook と skill の変更内容と、適用するコマンドを表示する。`--apply` を付けると導入する。 |
| `check [--records] [--json]` | 件数と問題を報告する。設定ファイルがない場合やプロジェクトが未登録の場合など、問題があれば終了コード 1 を返す。`AGENTS.md` と `CLAUDE.md`・`.claude/CLAUDE.md`・`CLAUDE.local.md` のいずれかが併存し、どのファイルにも `@AGENTS.md` の取り込みが無いプロジェクトを報告する。Claude Code が推奨する 200 行か、Codex が読み込む指示ファイル全体の上限（`~/.codex/config.toml` の `project_doc_max_bytes`、既定は 32 KiB） を超えた track も報告する。`--records` を付けると、`LOG.md` の行番号への参照、過去 14 日の incident で `Affects:` の行が無いもの、16 KB を超え話題も索引も無い `DECISIONS.md`、壊れた参照、置き換え済みの決定への参照も示す。hook が最後に記録した呼び出しも表示し、記録された失敗と、最後の成功から 14 日以上経っていることも報告する。 |

### 検索と参照

| コマンド | 説明 |
|---|---|
| `recall PROJECT [--task TEXT] [--command CMD] [--path FILE] [--json]` | プロジェクトの状態、command か path が該当する場面の規則、task が名前を挙げた記録と task に該当する記録の行を出力する。該当する記録は、そのプロジェクトの記録を 8 件まで、名前か目的が task に合う skill（最もよく合う skill の点数の 1/3 以上のもの）、task の語を 2 つ以上、かつ task の語の 2 割以上含む共通の規則と知識、ほかのプロジェクトの記録を 4 件まで。skill と共通の規則に件数の上限は無く、関連の強さで決まる。`--json` は、該当した記録を本文付きで返す。 |
| `search QUERY [-p PROJECT] [-k KIND] [-s STATUS] [-n LIMIT] [--json]` | 日本語か英語の語、`petase-path:D12` のような ID、題、表のキーワードで検索する。`-s` を付けない検索で該当する記録が無かった検索語は、発言の控えと同じように認証情報を伏せ、300 字まで、合計 1 MiB まで `<state_dir>/search-misses.jsonl` に保存する（`"search": {"log_misses": false}` で停止）。`-p` を省略すると、全プロジェクト・共通の規則・skill・論文を検索する。query が空のときに `-p` か `-k` を指定すると、該当する記録を順に並べる（決定は番号順）。 |
| `read ID… [--history] [--json]` | 各記録の現在の本文をファイルから読み直して、その revision とともに出力する。`--history` を付けると、この記録が置き換えた記録と、この記録を置き換えた記録も出力する。 |
| `refs TARGET`、`refs --check`、`refs --cites FILE [--edges]`、`refs --used-in PAPER [--edges]`、`map [words]`、`decisions PROJECT [--offset N]` | 参照、地図の行、有効な決定の一覧を出力する。 |
| `dependents PROJECT D<n>…` | 指定した決定を前提とする、または引用する有効な決定を、全プロジェクトから一覧にする。前提に挙げている決定を先に並べる。 |
| `history PROJECT D<n>`、`related DIR` | ある決定の前後の置き換え・訂正・撤回のつながりを示す。stdin の文と同じ主題の、ほかのプロジェクトの有効な決定（`record` が決定の後に示すもの）を示す。 |
| `papers words…`、`papers --update`、`sessions [-q TEXT] [--codex]`、`shelf catalog`、`shelf check INBOX` | 論文の全文検索、PDF の本文の抽出、過去の session の検索、本棚の `CATALOG.tsv` の作成、新しい PDF と本棚の照合。 |
| `precheck FILE… [--json]` | ファイルごとに、そのファイルか上のディレクトリへの指示を先に、次に試行の記録とそのファイルを挙げた incident を、それぞれ新しい順に出力する。索引か参照元のログを読めない場合はエラーで終了する。 |

検索では、漢字やカタカナの連なりを 1 文字ずつずらした 2 文字の組に分け、1 文字の連なりはそのまま単位にし、ASCII の語は語全体で照合します。英字（ASCII）だけの 1〜4 文字の語は、検索語がすべて小文字のときだけ、すべて大文字の表記を区別します。たとえば、`scp` は `Scp` に一致し、`SCP` には一致しません。`His` と `HIS` は、`his`・`His`・`HIS` のどれにも一致します。5 文字以上の語と記録の ID では大文字と小文字を区別しません。1 文字の単位は、検索語にそれより長い単位が無いときだけ使うため、「層」だけでも記録が見つかり、語による検索の順位は変わりません。メモ（種類 `note` の記録。日付付きディレクトリの記録など）は数が多く本文も長いため、点数に 0.7 を掛けます。置き換え済み・撤回・保管の記録は、`-s` でその状態を指定したときだけ表示されます。

### 記録と review

| コマンド | 説明 |
|---|---|
| `note KIND TITLE [--project P] [--body TEXT\|-] [--conditions TEXT] [--source ID\|PATH] [--supersedes ID] [--key KEY]` | `knowhow`・`rule`・`note` を store に書き込み、ほかのプロジェクトの関係する記録を 3 件まで返す。同じ `--key` と同じ入力でやり直すと、最初の呼び出しが書いた内容を返す。 |
| `record decide PROJECT "decision" ("words" [--by user] \| --by agent) [--topic T] [--title T] [--keywords "a, b"] [--rests-on "D<n>, …"] [--replaces D<n> \| --corrects D<n> \| --beside D<n>]`<br>`record premises PROJECT D<n> "D<n>, …"\|none`<br>`record keywords ID "a, b"`<br>`record reject PROJECT "proposal" "reason" [--reopen-when "condition"]`<br>`record retract PROJECT D<n> "reason"`<br>`record done PROJECT N`<br>`record log PROJECT "title" "line"…`<br>`record incident PROJECT "title" "line"… --rule "rule" --on PATH… [--error "excerpt"] --affects "search: result"`<br>`record rule PROJECT ID --rule "rule" --on PATH… [--error "excerpt"]`<br>`record incident --minor PROJECT "title"`<br>`record attempt PROJECT FILE "what was tried" failed\|partial\|worked`<br>`record index PROJECT [--dry-run] [--move-replaced]`<br>`record archive PROJECT`<br>`rotate [--month YYYY-MM] [--min-age SECONDS] LOG.md…` | 既定ではプロジェクトのファイルに書き込む（[プロジェクトのファイルへの書き込み](records.ja.md#プロジェクトのファイルへの書き込み)を参照）。`--by agent` はエージェントが選んだ内容を記録し、ユーザーの言葉を省略できる。`record premises` は既存の決定の前提を設定する。`record keywords ID "a, b"` は既存の記録にキーワードを追加する。`record rule` は、記録済みの incident に指示の行を付ける。 |
| `review ID STATE` | 提案された規則など、store の記録の review の状態を設定する（[規則の承認](records.ja.md#規則の承認)を参照）。 |

### 保守・hook・評価

| コマンド | 説明 |
|---|---|
| `nightly [--apply] [--no-rotate] [--no-catalog] [--out FILE]` | 毎日の点検を 1 回で実行する。`--apply` を付けない限り記録は変更しない。`--apply` を付けると、各 `LOG.md` から今月より前の月の項目を移し、8 KB を超えた track の現状行を古い順にその `LOG.md` へ移し、各本棚の `CATALOG.tsv` を書き出し、`ledger.keep_days` より古い発言の控えと session のキャッシュをアーカイブへ移し、30 日より古い検索語の記録を削除する。点検はどちらでも実行し、後の決定が本文で置き換え・訂正したのに `DECISIONS.md` に残る決定の行、置き換え済みの決定への参照、前提が変わった有効な決定、直近 7 日に変わった決定を引用する有効な決定、直近 30 日の検索のうち今も該当する記録が無いもの、壊れた参照、記録の形式の問題、incident の総ざらいの期限を報告する。語の重なりから、同じ主題の有効な決定の組、似た incident のまとまり、複数のプロジェクトに共通する決定・制約（共通の規則の候補）も示し、`research-mem reconcile` を既定の引数で実行した場合の候補件数も示す。報告は `<state_dir>/nightly.txt`（`--out` を指定するとそのファイル）にも書き出す。題が `incident review` の LOG の項目（`research-mem record log PROJECT "incident review" …`）が総ざらいの記録になる。承認済みの指示のうち、指示の変更・削除や対象の消失で、hook がその対象について出力しなくなった物と、決定と incident の指示のうち、消えたファイルか、記録の日より後に 3 回以上の commit で変わったファイルを挙げる物も挙げる。判定のモデルを指定すると、指示の下書き、同じ主題の決定の組の関係、原因が共通の incident の束とその指示の行の差分も加える。 |
| `judge rules [-p PROJECT] [--limit N]`、`judge groups`、`judge approve N [--rule R] [--on PATH]…`、`judge cases`、`judge stale` | 実在する path を挙げていて指示の無い incident について、判定のモデルで指示を下書きする（下書きには、incident から写した文と実在する対象が必要）。原因が共通の incident の束についても指示を下書きし、番号を付ける。`approve` は提案を、`--rule`・`--on` で直した場合はその形で incident に書き込み、承認済みの例として控える。`cases` は、指示の変更・削除や対象の消失で hook がその対象について出力しなくなった承認済みの指示を、`stale` は、記録の後に消えたファイルか、記録の後に 3 回以上の commit で変わったファイルを挙げる記録を一覧にする。 |
| `reconcile [PROJECT] [--limit N] [--json]` | 今も有効な記録のうち、元のファイルと照合する候補を、記録を変更せずに一覧にする。`PROJECT` を省略すると、設定済みの全プロジェクトが対象。対象は有効な決定、制約、track の現状と今後の作業の項目で、LOG、日付ディレクトリの記録、置き換え済みの決定は経緯として対象から外す。存在しないパスを指す記録、指しているファイル（設定済みのプロジェクトまたはホーム内）が記録日より後に更新された記録、記録日から 180 日を超えた有効な決定を示す。この順に優先し、条件が同じ場合は日付の古い順に、既定で 20 件まで表示する。各行に ID・日付・理由・記録のファイルと行番号を示す。原文の番号が無い現状・今後の作業は、ID で該当する節を開ける。`--json` では同じ項目を持つオブジェクトの一覧を返す。 |
| `statements [--older-than DAYS] [--archive] [--delete]` | 発言の控えの件数・合計バイト数・最古と最新の更新日・`DAYS` 日より古いファイルの件数を表示する（既定は 30 日）。`--archive` は該当ファイルを `<state_dir>/archive/hook/` に移し、`--delete` は削除する。指定できるのはどちらか一方。`--older-than 0` は発言の控えをすべて対象とする。 |
| `visualize [-p PROJECT] [-o FILE] [--open]` | 記録の 3 画面（全プロジェクトの一覧、プロジェクトの時系列、プロジェクト間の参照と記録が挙げたファイルの地図）を、オフラインで開ける 1 つの HTML ファイルに書き出す。`-p` を付けると、そのプロジェクトだけを載せて時系列から開く。既定のファイルは `<state_dir>/visualize.html`。 |
| `hook claude\|codex\|agy`、`brief DIR [-]` | hook を実行するか、作業役への依頼文の前に付ける context を出力する。 |
| `hook claude\|codex\|agy --dry-run --prompt TEXT [--cwd DIR] [--tool-command CMD]` | 保存された状態を読み書きせずに、新しい session での出力、文字数、該当した項目、字数の上限で省いた項目を出力する。 |
| `eval cases.json`、`eval --scenes [FILE…] [--days N] [--codex] [--json] [--examples K]` | 検索の事例の一覧について、期待した記録との一致と誤検出を報告する。`--scenes` では、記録された session で、各場面の操作のうち、先に手順が実行されていた割合を報告する。 |

## 評価

**検索の事例**　`research-mem eval cases.json` は、`[{"query": "IRC", "projects": ["petase-path"], "expect": ["petase-path:D12"]}]` のような JSON に並べた検索の事例を実行します。期待した ID のいずれかが上位の結果（既定は 5 件。`-k` で変更できます）に含まれていれば合格です。`expect` が空の事例では query の結果が無いことを期待し、結果が 1 件でも出れば誤検出として数えます。

**場面の手順の遵守**　`research-mem eval --scenes` は、記録された session を再生し、`operation` と `step` の両方を持つ場面の行ごとに、手順の後に来た操作の数を報告します。読み込むのは指定した FILE で、指定が無い場合は直近 N 日（既定は 7 日）の transcript です。Claude Code の session とその subagent、`--codex` では Codex の rollout を、`sessions` のディレクトリから読み込みます。tool の呼び出しは hook と同じ形で読み、transcript 1 本を 1 つの context とし、compaction で新しい context に入ります。出力は、行ごとに場面、操作の pattern、操作の数、手順の後に来た数、割合、transcript の数を示し、手順が無かった操作を K 件まで（既定は 3 件）`file:line` と操作で示します。`--json` では行をオブジェクトで返します。release の前に `research-mem eval --scenes --days 7` を実行し、前回の release と割合を比べます。

## 開発

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests
```

試験では、`tests/fixtures/` にある架空の 2 つのプロジェクトの配置と、一時ディレクトリを使います。
