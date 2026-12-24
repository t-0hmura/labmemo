# リファレンス

[English](reference.md) | 日本語

## hook

<img src="figures/session-hooks.ja.svg" alt="chat の画面で表した 1 つの session。プロジェクト名が出た prompt にはその状態を、別のプロジェクトに触れたり論文について尋ねたりする prompt には 1 行の参照を、本棚にある論文の web 検索には本棚の写しを加え、通常の prompt には何も加えない。評価コマンドには作業別の規則を加える。失敗の後に incident 未記録のまま終わった turn は 1 回差し戻し、記録を求める。圧縮の後には、状態、ユーザーの発言、session で記録した決定を戻す。" width="830">

hook は、エージェントが tool を呼ばなくても会話に context を追加します。各ブロックは `labmemo：` で始まります。通常の prompt には何も追加しません。hook は、参照の索引（`index_dir` の SQLite ファイル）から名前を引きます。記録が変わると、`labmemo` のコマンドや、hook が切り離して起動する子プロセスが索引を再構築します。

### hook が追加する context

- **状態**：project の現状（`AGENTS.md`）からプロジェクトの目的、最新の現状 2 項目、今後の作業、制約に続けて、有効な決定の件数と一覧の引き方を出力します（6,000 字まで）。共通の規則を持つ分野のプロジェクトでは、分野の規則ファイルにあるそのプロジェクトの行もあわせて出力します（例：既存の作業環境にある研究分野の規則の行）。また、ファイルの最終更新日を示し、記録、ファイル・コード、決定、制約の間に食い違いがあるときは報告するよう案内します（この案内は `recall` のテキスト出力にも表示されます）。
  - 作業の開始：session がプロジェクトの作業を始めたとみなすのは、作業中のプロジェクトがない状態で prompt がプロジェクト名に触れたとき（2 件まで）、後の prompt で作業がそのプロジェクトに移ったとき（「次は mol-prep」「solubility-qsar に戻る」）、または tool がそのプロジェクトで決定・ログ・アーカイブの記録以外のファイルに書き込んだときです。
  - compaction の後：最後に作業していたプロジェクトの短い状態を出力します。内容は、題の行、project の制約、分野の規則、決定の引き方です。session で触れたほかのプロジェクトは、名前と現状のファイルのパスを 1 行にまとめ、そのプロジェクトに最初に書き込むときに短い状態を出力します。前回の compaction 以降のユーザーの発言に関わる制約と規則は、関わりの強い順に全文を出力し（`compact_state_max` 字まで。既定は 1,500 字）、それ以外は ID と冒頭の句だけを出力します。
  - 状態の再表示：resume では会話がそのまま戻るため、前回の出力後に現状のファイルが更新されたプロジェクトの状態だけを再出力します。前の決定を尋ねる prompt（英語の設定では "do you remember"・"what did we decide"、`"language": "ja"` では「覚えてる？」「前に決めた」など。`"hook": {"recall_words": "…"}` でパターンを変更できます）でも状態を再出力します。ファイルが変更されただけでは再出力しません。
  - 段の一覧：`AGENTS.md` の今後の作業が指す `PLAN.md` は、session が書き込んだプロジェクトについてのみ、context ごとに 1 回出力します。session の開始時と compaction の後に表示履歴をリセットし、resume では履歴を保持します。
- **規則**：tool の呼び出しが作業別の規則の条件に該当すると、規則ファイルの `## 必須` 見出し下にある各行の指示（矢印より後の部分。日付と引用は除く）と全文のパスを出力します。出力は context ごとに 1 回で、compaction の後は該当する次の tool 呼び出しで再出力します。Claude Code と Codex では、この文は呼び出しの結果と一緒にモデルへ届くため、効くのは次の呼び出しからです。最初の呼び出しを実行する前に規則を読ませるには、`step` を `hold` にします。
  - 後の呼び出し：作業別の規則の `operation` に一致すると、直前の compaction 以降にまだ示していない指示だけを短縮版で出力します。短縮版は 1 規則 1 行で指示のみを出力します（「起きたこと → 対処」形式の incident の行は矢印より後だけとし、日付を含む括弧は除きます）。1 回の呼び出しで出力する短縮版は、合計 `op_max` 字（既定は 400 字）までです。
  - きっかけと subagent：prompt が作業別の規則の `prompt` に一致したときは、次の tool 呼び出しで規則を出力します。新しい subagent への依頼（Claude Code の `Agent`。context を共有する fork は除く）が作業別の規則の条件に該当したときは、規則を示して依頼を 1 回だけ差し戻すため、エージェントは該当する内容を依頼文に含めて出し直します。シェルの呼び出しでプロジェクト名を照合するときは、実行コマンド名の `labmemo` を除き、引数をそのまま使います。
- **参照**：prompt が別のプロジェクト、知識のファイル、skill、決定の番号（`D3`、`solubility-qsar:D3`）に触れると、参照先のパスを添えて 1 件 1 行で出力します（5 行・600 字まで）。決定には記録の日付を表示します。ファイルには、最終更新日が判明しており、選択された参照全体が上限に収まる場合に日付を添えます。
  - 論文と本棚：論文や本棚の参照は、prompt に「論文」や `paper` などの語、DOI、arXiv ID のいずれかが含まれるときに出力します。論文は記録の名前、題の固有の語、DOI、arXiv ID で特定します。Web の検索・取得やダウンロードのコマンドが本棚にある論文を指すときも、実行前に同じ行を出力します。
  - キーワードの表：キーワードの表（設定の `"keywords"`）がある場合、prompt や subagent への依頼に記録のキーワードが含まれるときも、その記録の行を出力します。表は 1 記録 1 行とし、記録の ID（`solubility-qsar:D3`、`skill:qsar-eval`、または `labmemo search` が表示する ID）、タブ、コンマ区切りのキーワードの順に書きます。`project:mol-prep` の行に一致すると、hook はそのプロジェクトを指す 1 行の参照を出力し、そのプロジェクトを作業中にはしません。プロジェクトの決定と制約は、そのプロジェクトが作業中のときだけ出力します。既定ではキーワード 1 つの一致で出力されますが、`hook.layers` の `keyword_hits` に数を指定すると、その数のキーワードが含まれるときだけ出力します（記録の種類ごとに指定する場合は `{"skill": 1, "project": 1, "*": 2}`）。新しい決定の行は `record decide … --keywords "a, b"` で追加できます（そのプロジェクトの行がある表、なければ最初の表に追加されます）。
- **過去の失敗**：tool の呼び出しで変更するファイルや実行するスクリプトに、失敗または一部成功した試行の記録がある場合、ファイルごとに件数と最新の 1 件を 1 行で出力します（context ごとに 1 回。件数や最新の記録が変わったときは再出力）。labmemo 自身を実行する呼び出しでは、その実行ファイルと引数については出力しません。全件は `labmemo precheck FILE` で確認できます。
- **incident の指示**：tool の呼び出しで書き込み・実行するファイルやディレクトリが incident の指示の対象（`対象：` の行）に当たるとき、または対象のディレクトリで build・試験・公開・変更の command（`make`・`pytest`・`git commit`・`git push`、書き込みを含むインラインのコードなど）を実行するとき、指示（`指示：` の行）を対象と記録の ID とともに出力します（context ごとに 1 回）。指示の対象になっているファイルへの最初の呼び出しは、context ごとに 1 回止まります。呼び出しは実行されず、エージェントは指示を読んでからやり直します。止めない場合は、`hook.layers` に `"hold": false` を設定します。読み取り専用の呼び出し（Read・Grep・Glob や、`cat`・`grep`・`ls`・`git log` などのみのシェルコマンド）の前には出力しません。ファイルへの指示を優先し、次に上位ディレクトリへの指示を出力します。同じ日付ディレクトリ（`YYYYMMDD_…`）内の別のファイルへの指示は `precheck` でのみ表示します。2 つ以上のプロジェクトを含むディレクトリへの指示は、配下のパスには適用されません。1 回に出力する指示は `ref_lines` 件（既定は 5 件）までで、合計 `rule_max` 字に収めます。収まらない指示は件数のみを示し、一覧を表示する `labmemo precheck` のコマンドを添えます。
  - 失敗の直後：Claude Code では、tool の呼び出しが失敗した直後に、指示を 4 件まで出力します。記録されたエラー文（`エラー文：`）がエラー出力に含まれる指示を優先し、次に呼び出し対象のファイルへの指示を出力します（ディレクトリへの指示と、エラー出力にのみ現れるパスは対象外です）。呼び出し前に出力した指示も、ここで再度出力されることがあります。中断された呼び出しには出力しません。
- **保存した発言**：既定では、prompt と質問への回答を session の状態ファイルと同じディレクトリ（`<state_dir>/hook/<session>.ledger.jsonl`）に控えます（1 件 4,000 字まで）。保存した発言と過去の session のキャッシュでは、検出した認証情報を `[REDACTED]` に置き換えます。`ledger.redact` を `false` にすると置き換えを停止します。検出する認証情報の正規表現は `ledger.redact_patterns` に追加できます（既定は `[]`）。`labmemo nightly --apply` で保存した発言と session のキャッシュを `<state_dir>/archive/` に移すまでの日数（最終更新からの経過日数）は、`ledger.keep_days` で指定します（既定の `0` ではすべて元の場所に残します）。compaction の後には、未完了の turn の発言と質問への回答（同じ質問を再度尋ねたときは最新の回答）、Codex 以外では前回の compaction 以降の発言を古い順に出力し、残りを保存したファイルのパスを示します（4,000 字まで。収まらないときは新しい発言を優先）。あわせて、要約内の承認や回答は、原文がここの発言・回答、保存したファイル、記録済みの決定のどれかにあるときだけ根拠にするよう求める 1 行と、その session で記録した決定の ID を示します。`"hook": {"ledger": false}` で発言の保存と再表示を停止します。Claude Code では、compaction の前に、常時の規則にある Compact Instructions を要約の指示に追加します。
- **引き継ぎ**：Claude Code では、compaction 後の各 prompt で、transcript から tool の呼び出し回数と不具合（guard の拒否、ユーザーの拒否、incident の記録）の件数を数えます。次のいずれかに該当すると、compaction で区切られた区間ごとに 1 回、`AGENTS.md` と日付ディレクトリの README に引き継ぎを書き、新しい session で続けることをユーザーに提案するようエージェントに求めます。1 つ目は、区間の不具合発生率が session 全体の `clear_ratio` 倍（既定は 1.5 倍）以上で、区間内の呼び出しが `clear_calls` 回（既定は 30 回）以上、不具合が `clear_events` 件（既定は 3 件）以上あるときです。2 つ目は、作業の区切り（「ありがとう」「ここまで」などの締めの言葉や、別のプロジェクトへの移動）です。あわせて、compaction の後に track に書き込んだかどうかも示します。
- **未記録の失敗**：失敗の兆候（guard に拒否された tool の呼び出しや、誤りを認めるエージェント自身の発言）があり、incident を記録しないまま Claude の turn が終わると、incident を記録するか該当しない理由を述べるようエージェントに 1 回求めます。

### 設定

- **開始時の project の現状**：作業ディレクトリを含むプロジェクトの状態は、開始時には出力しません。client がそのプロジェクトの `AGENTS.md` を自身で読み込むためです（Claude Code の v2.1.277 以降は、作業ディレクトリとその上位に `CLAUDE.md` がなければ直接読み込み、あれば `@AGENTS.md` の行から読み込みます）。開始時にも出力する場合は、設定に `"hook": {"startup_track": true}` を指定します。
- **上限**：`"hook": {"layers": {…}}` で、各出力の上限（`state_max`、`state_entries`、`compact_state_max`、`rule_max`、`op_max`、`ref_lines`、`ref_max`、`ledger_max`）と引き継ぎの基準（`clear_ratio`、`clear_calls`、`clear_events`）を変更できます。`"hook": {"total_max": N}` で 1 回の hook 出力全体の文字数上限を指定でき、`"hook": {"prompt_word_rules": false}` を設定すると発言内の語による規則予約を止め、実際のコマンド・パス・操作に一致したときだけ作業別の規則を出します。
- **キャッシュの置き場**：`"cache_dir"`（環境変数 `LABMEMO_CACHE_DIR` が優先、既定は `state_dir`）で、解析済みの記録と語数キャッシュの保存先を指定します。hook の状態、保存した発言、報告は `state_dir` に残ります。
- **判定のモデル**：`"judge": {"command": ["claude", "-p", "--model", "haiku"], "timeout": 120}` で、prompt を標準入力から読み取り JSON を 1 つ出力するコマンドを指定します。`labmemo judge` と `nightly` が、指示の下書き作成と記録の判定にこのモデルを使います。hook はこのモデルを呼びません。指定がないときは、これらの手順を省きます。
- **既存の作業環境**：種類が `"harness"` の source を使うときは、既存の作業環境と labmemo のいずれか一方の hook を有効にします。
- **agy**：agy の hook には prompt や compaction のイベントがなく、tool の呼び出し時に context を追加することもできません。そのため hook は、turn の最初のモデル呼び出し（`PreInvocation`）の前に prompt を読み取って context を渡し、tool 呼び出しに伴う context は次のモデル呼び出しの前に渡します。圧縮や、ユーザーの発言ではなく通知で始まった turn は、agy の履歴ファイルから判別します。止めるべき tool の呼び出しには理由とともに `"decision": "deny"` を返し、それ以外の呼び出しには何も出力しないため、agy 自身の承認が適用されます。

### client 自身のメモリ

- **Claude Code が読み込む現状のファイル**：Claude Code（v2.1.277 以降）は、session を開始したディレクトリとその上位ディレクトリの `AGENTS.md` を自身で読み込み、compaction の後にも読み直します。このようなファイルに対して、hook は状態の代わりに、ファイルを示す 1 行、決定の引き方、分野の規則だけを出力します。判定はファイルに基づいて行います。ファイルが session を開始したディレクトリかその上位にあり、そこから上位に `CLAUDE.md`・`.claude/CLAUDE.md`・`CLAUDE.local.md` がないことが条件です（ユーザーの `~/.claude/CLAUDE.md` は対象外です。プロジェクトディレクトリの `CLAUDE.md` が `@AGENTS.md` を取り込んでいれば、現状のファイルは読み込まれます）。
- **session のディレクトリより下のプロジェクト**：session を開始したディレクトリより下位にあるプロジェクトの `AGENTS.md` は、エージェントがそのプロジェクトのファイルを読んだときに Claude Code が読み込みます。このようなファイルに対して、hook は状態の代わりにその旨を伝える 1 行、決定の引き方、分野の規則を出力し、compaction の後には短い状態を出力します。プロジェクトのディレクトリ、および session を開始したディレクトリとその上位に、`CLAUDE.md`・`.claude/CLAUDE.md`・`CLAUDE.local.md` が代わりに置かれていないことが条件です。
- **例外と Codex**：Claude Code の `claudeMdExcludes` が指す現状のファイルには状態を出力します。古い Claude Code を使う場合や **Project instructions** の設定を変更している場合は、`"hook": {"native_track": "off"}` を指定して状態を出力させてください。Codex と agy の session には通常の状態を出力します。
- **auto memory**：Claude Code の auto memory は、エージェントが書いたメモをリポジトリおよび端末ごとに `~/.claude/projects/<project>/memory/` に保存し、有効な場合は `MEMORY.md` の先頭から 200 行または 25 KB（先に達した方）までを読み込みます。Codex のメモリは `$CODEX_HOME` に生成され、既定では無効です。labmemo はどちらのメモリも読み書きしません。守るべき決定や規則は、`labmemo record` を使い、決定としてプロジェクトのファイルに残してください。

### 作業別の規則と共通の規則

作業別の規則は、適用条件と、`必須` の節に規則を書いたファイルを組にして定義します（`"language": "en"` では `Required rules`。見出しの語は [records.ja.md](records.ja.md) の表にあります）。種類が `"harness"` の source は定義を `scenes.tsv` から読み込みます。設定の `"scenes"` に定義を追加できます。

```json
"scenes": [{"name": "featurize", "prompt": "特徴量|記述子", "command": "featurize\\.py",
            "paths": ["*features*.parquet"], "operation": "^Bash .*\\bfeaturize\\.py\\b",
            "step": "stop:each:\\bpytest\\b", "projects": "*",
            "rules": "~/work/solubility-qsar/RULES.md#特徴量変換"}]
```

- `prompt` と `command`：正規表現（大文字と小文字を区別しない）。
- `paths`：tool が読み書きするファイル名またはパス全体と照合する glob。
- `rules`：規則ファイルのパス。末尾に `#` と、`必須` の見出しを含む節の題を続けられます。
- `operation`（`scenes.tsv` では `操作`）：`[n,…:]正規表現`。tool 呼び出しごとの 1 行 `<tool 名> <対象>` と照合します。対象はシェルのコマンド、ファイルのパス、`Agent <種類> <説明>`、`Skill <名前>`、または検索語や URL です。先頭の番号で、短縮版として出力する規則を選べます（省略時はすべて）。操作の組ごとに、同じ名前と規則ファイルで条件を複数定義できます。
- `step`（`手順`）：`[stop:][each:|context:]正規表現`。同じ 1 行と照合し、操作の前に必要な手順を表します。`labmemo eval --scenes` で集計します。`context`（既定）では同じ context 内のそれより前に、`each:` では操作のたびにその前に手順が実行されていれば、手順を守ったと数えます。値を `hold` にすると、前に必要な手順は指定せず、作業別の規則に当たる最初の呼び出しを context ごとに 1 回だけ規則と一緒に差し戻し、次の呼び出しは通します。`stop:` を付けると、hook は手順を踏んでいない操作を止め、必要な手順と作業別の規則を理由として示します。compaction の後や新しい context では、手順が再度必要になります。ただし Claude Code の compaction 後、client が全文を再添付する skill（1 つ 5,000 token、合計 25,000 token まで、新しい順）の手順は完了扱いのまま維持されます。skill を起動する prompt（`/write …`）は、手順 `Skill write` として数えます。
- `projects`：`*`、コンマ区切りのプロジェクト名、または `domain=<name>`。プロジェクト名を指定した規則は、そのプロジェクト（prompt で名前が出たもの、session 内で先に出たもの、操作対象のファイルを含むもの）にのみ適用されます。

Claude Code で手順の失敗が通知されると、完了扱いが取り消されます。手順が `Bash` でファイルを検査するものであれば、`Edit` や `Write` などでそのファイルを編集する際にも完了扱いが取り消されます。照合には、`Bash` のコマンドに含まれるファイル名を使います。Codex と agy では、手順の失敗が labmemo の hook に通知されません。

分野の共通の規則は `"domain_rules": {"<domain>": "<file>"}`（既存の作業環境では研究分野の `RESEARCH.md`）から、常時の規則は `"core_rules": "<file>"`（既存の作業環境の `AGENTS.md`）から読み込みます。

### 作業役への context

作業役のエージェントにプロジェクトの context を渡すときは、依頼文を stdin から `labmemo brief <dir> -` に入力し、その出力を依頼文の前に付けます。出力には、プロジェクトの制約、決定の引き方、依頼文に該当する作業別の規則が含まれます。

## コマンド

<img src="figures/agent-commands.ja.svg" alt="エージェントが実行するコマンド。labmemo search と recall で記録を調べる。labmemo record の decide、incident、done で、ユーザーの言葉を付けた決定、エージェント自身の選択、incident、完了した作業をプロジェクトのファイルに書く。labmemo reconcile は、ファイルと照合する記録を一覧にする。labmemo note rule で共通の規則を提案し、ユーザーが labmemo review で承認する。" width="830">

主にユーザーが実行するコマンドは、導入用の `init`・`add`・`setup`・`check`、エージェントの提案を承認する `review`・`judge approve`、毎日の保守を行う `nightly` の 7 つです。残りはエージェントが skill 経由で実行しますが（主に `recall`・`search`・`read`・`precheck`・`record`）、どのコマンドもユーザーが直接実行できます。

### 設定とプロジェクト

| コマンド | 説明 |
|---|---|
| `init [--store DIR] [--harness DIR] [--language en\|ja] [--force]` | 設定ファイルを作成する。共通の記録の保存先と言語を指定でき、既存の作業環境を source に追加できる。`--force` で設定を上書きすると、`sources`、`exclude_paths`、`sessions` を引き継ぎ、引き継いだ項目名を表示する。 |
| `add [DIR] [--name NAME] [--alias A]… [--domain D]…` | ディレクトリ（省略時は作業ディレクトリ）をプロジェクトとして登録する。設定の `sources` に 1 行追加し、ほかの行は元のまま残す。`AGENTS.md`、`DECISIONS.md`、`LOG.md` のうち、存在しないファイルを作成する。`recall` は `AGENTS.md` からプロジェクトの現状を読み込む。登録済みのディレクトリでは設定を変更せず、ほかのプロジェクトが使っている名前では何も変更しない。 |
| `space [list]`、`space add NAME DIR [--user NAME] [--no-inherit]` | [個人用と共用用の空間](setup.ja.md#個人用と共用用の記録)の一覧を表示する、または研究室・研究所・チームなどの共用空間を追加する。`--no-inherit` を付けると、個人作業中にその空間の本棚・規則・全体ノウハウを参照しない。どのコマンドも、先頭に `--space NAME` を付けると、作業ディレクトリの空間の代わりに指定した空間を使う。 |
| `setup claude\|codex\|agy [--apply] [--config PATH]` | ユーザー単位の hook と skill に対する変更内容と、適用するコマンドを表示する。`--apply` を付けると適用する。 |
| `check [--records] [--json]` | プロジェクトと記録の件数、問題を報告し、設定ファイルがない場合やプロジェクトが未登録の場合など、問題があれば終了コード 1 を返す。`AGENTS.md` と `CLAUDE.md`・`.claude/CLAUDE.md`・`CLAUDE.local.md` のいずれかが併存し、どのファイルにも `@AGENTS.md` の取り込みがないプロジェクトや、Claude Code が推奨する 200 行または Codex が読み込む指示ファイル全体の上限（`~/.codex/config.toml` の `project_doc_max_bytes`、既定は 32 KiB）を超えた現状のファイルを検出する。`--records` を付けると、`LOG.md` の行番号への参照、過去 14 日間の incident で `影響先：`（`Affects:`）の行がないもの、16 KB を超え話題も索引もない `DECISIONS.md`、壊れた参照、置き換え済みの決定への参照も示す。さらに、hook が最後に記録した呼び出しを表示し、記録された失敗や、最後の成功から 14 日以上経過していることも報告する。 |

### 検索と参照

| コマンド | 説明 |
|---|---|
| `recall PROJECT [--task TEXT] [--command CMD] [--path FILE] [--json]` | プロジェクトの状態、command か path が該当する作業別の規則、task が名前を挙げた記録および task に該当する記録の行を出力する。該当する記録としては、そのプロジェクトの決定や incident などの記録（8 件まで）、名前か目的が task に合う skill（最高点の skill の 1/3 以上の点数のもの）、task の語を 2 つ以上かつ 2 割以上含む共通の規則と知識、ほかのプロジェクトの記録（4 件まで）を選ぶ。skill と共通の規則に件数の上限はなく、関連の強さで決まる。`--json` は、該当した記録を本文付きで返す。 |
| `search QUERY [-p PROJECT] [-k KIND] [-s STATUS] [-n LIMIT] [--json]` | 日本語か英語の語、`solubility-qsar:D3` のような ID、題、表のキーワードで検索する。`-s` を付けない検索で該当する記録がなかった検索語は、保存した発言と同様に認証情報を伏せ、1 件 300 字・合計 1 MiB まで `<state_dir>/search-misses.jsonl` に保存する（`"search": {"log_misses": false}` で停止）。`-p` を省略すると、全プロジェクト・共通の規則・skill・論文を検索する。query が空のときに `-p` か `-k` を指定すると、該当する記録を順に並べる（決定は番号順）。 |
| `read ID… [--history] [--json]` | 各記録の現在の本文をファイルから読み直し、その revision とともに出力する。`--history` を付けると、その記録が置き換えた前の記録と、その記録を置き換えた後の記録も出力する。 |
| `refs TARGET`、`refs --check`、`refs --cites FILE [--edges]`、`refs --used-in PAPER [--edges]`、`map [words]`、`decisions PROJECT [--offset N]` | 参照、地図の行、有効な決定の一覧を出力する。 |
| `dependents PROJECT D<n>…` | 指定した決定を前提とするか引用している有効な決定を、全プロジェクトから一覧表示する。前提に挙げている決定を先に並べる。 |
| `conflicts PROJECT [--limit N] [--json]` | 未解決の異議、前提にしたほかの人の決定が変わった決定、2 人が同じ話題で書いた決定の組を一覧表示する（[複数のユーザー](records.ja.md#複数のユーザー)を参照）。 |
| `history PROJECT D<n>`、`related DIR` | `history` は指定した決定の前後の置き換え・訂正・撤回のつながりを示す。`related` は stdin の文と同じ主題を持つ、ほかのプロジェクトの有効な決定（`record` が決定の後に示すもの）を示す。 |
| `papers words…`、`papers --update`、`sessions [-q TEXT] [--codex]`、`shelf catalog`、`shelf check INBOX` | 論文の全文検索、PDF の本文抽出、過去の session の検索、本棚の `CATALOG.tsv` の作成、新しい PDF と本棚の照合を行う。 |
| `precheck FILE… [--json]` | ファイルごとに、そのファイルまたは上位ディレクトリへの指示を先に出し、次に試行の記録とそのファイルを挙げた incident をそれぞれ新しい順に出力する。索引や参照元のログを読めない場合はエラーで終了する。 |

検索では、漢字やカタカナの連続は 1 文字ずつずらした 2 文字の組に分け、1 文字だけの箇所はそのまま単位にし、ASCII の語は語全体で照合します。英字（ASCII）のみの 1〜4 文字の語は、検索語がすべて小文字のときだけ、すべて大文字の表記と区別します。たとえば、`smi` は `Smi` に一致しますが、`SMI` には一致しません。一方、`Smi` や `SMI` は、`smi`・`Smi`・`SMI` のいずれにも一致します。5 文字以上の語と記録の ID では、大文字と小文字を区別しません。1 文字の単位は、検索語にそれより長い単位がないときだけ使うため、「層」だけでも記録が見つかり、語による検索の順位は変わりません。メモ（種類が `note` の記録。日付ディレクトリの記録など）は数が多く本文も長いため、点数に 0.7 を掛けます。置き換え済み・撤回・保管の記録は、`-s` でその状態を指定したときだけ表示されます。

### 記録と review

| コマンド | 説明 |
|---|---|
| `note KIND TITLE [--project P] [--body TEXT\|-] [--conditions TEXT] [--source ID\|PATH] [--supersedes ID] [--key KEY]` | `knowhow`・`rule`・`note` を共通の記録に書き込み、関連する他プロジェクトの記録を 3 件まで返す。同じ `--key` と同じ入力で再実行すると、初回の呼び出しで書き込んだ内容を返す。 |
| `record decide PROJECT "decision" ("words" [--by user] \| --by agent) [--topic T] [--title T] [--keywords "a, b"] [--rests-on "D<n>, …"] [--evidence PATH] [--reopen-when "condition"] [--replaces D<n> \| --corrects D<n>]`<br>`record premises PROJECT D<n> "D<n>, …"\|none`<br>`record challenge PROJECT D<n> "reason" [--evidence PATH]`<br>`record resolve PROJECT D<n> "user words"`<br>`record keywords ID "a, b"`<br>`record reject PROJECT "proposal" "reason" [--reopen-when "condition"]`<br>`record retract PROJECT D<n> "reason"`<br>`record done PROJECT N`<br>`record log PROJECT "title" "line"…`<br>`record incident PROJECT "title" "line"… --rule "rule" --on PATH… [--error "excerpt"] --affects "search: result"`<br>`record rule PROJECT ID --rule "rule" --on PATH… [--error "excerpt"]`<br>`record incident --minor PROJECT "title"`<br>`record attempt PROJECT FILE "what was tried" failed\|partial\|worked [--check "command"]`<br>`record index PROJECT [--dry-run] [--move-replaced]`<br>`rotate [--month YYYY-MM] [--min-age SECONDS] LOG.md…` | 既定ではプロジェクトのファイルに書き込む（[プロジェクトのファイルへの書き込み](records.ja.md#プロジェクトのファイルへの書き込み)を参照）。`--by agent` はエージェント自身の選択を記録するため、ユーザーの言葉を省略できる。`record premises` は既存の決定の前提を設定する。見つけにくい記録には `record keywords ID "a, b"` で検索語を追加できる。`record rule` は記録済みの incident に指示の行を追加する。`decide`・`premises`・`challenge`・`resolve`・`retract` に `--if-revision "D<n>=<版>, …"` を付けると、指定した決定が読んだ時点から変わっていない場合だけ書き込む。 |
| `review ID STATE` | 提案された規則など、共通の記録の review 状態を設定する（[規則の承認](records.ja.md#規則の承認)を参照）。 |

### 保守・hook・評価

| コマンド | 説明 |
|---|---|
| `nightly [--apply] [--no-rotate] [--no-catalog] [--out FILE]` | 毎日の点検を一括で実行する。`--apply` を付けない限り記録は変更しない。`--apply` を付けると、各 `LOG.md` から前月以前の項目を移し、8 KB を超えた `AGENTS.md` の現状行も古い順にその `LOG.md` へ移す。あわせて、各本棚の `CATALOG.tsv` の書き出し、保存した発言と session のキャッシュのうち `ledger.keep_days` より古いファイルのアーカイブへの移動、30 日より古い検索語記録の削除、旧形式または 7 日を超えて未使用の SQLite 参照索引の削除を行う。点検は `--apply` の有無にかかわらず実行し、後の決定が本文で置き換え・訂正したのに `DECISIONS.md` に残っている決定の行、置き換え済みの決定への参照、異議への判断が残っている決定、前提が変わった有効な決定、直近 7 日間に変わった決定を引用する有効な決定、直近 30 日間の検索のうち今も該当する記録がないもの、壊れた参照、記録の形式の問題、incident の総ざらいの期限を報告する。また、承認済みの指示のうち、指示の変更・削除や対象の消失で hook がその対象に対して出力しなくなったものや、消えたファイル・記録日より後に 3 回以上の commit で変わったファイルを挙げている決定および incident の指示も報告する。さらに語の重なりから、似た incident のまとまり、複数のプロジェクトに共通する決定・制約（共通の規則の候補）と、`labmemo reconcile` を既定の引数で実行した場合の候補件数も示す。判定のモデルを指定している場合は、指示の下書き、原因が共通する incident の束とその指示行の差分も加える。報告は `<state_dir>/nightly.txt`（`--out` 指定時はそのファイル）にも書き出す。なお、題に `incident の総ざらい` を含む LOG 項目（`labmemo record log PROJECT "incident の総ざらい" …`）が総ざらいの記録となる。 |
| `judge rules [-p PROJECT] [--limit N]`、`judge groups`、`judge approve N [--rule R] [--on PATH]…`、`judge cases`、`judge stale` | 実在するパスを挙げているが指示のない incident について、判定のモデルで指示を下書きする（下書きには、incident から写した文と実在する対象が必要）。原因が共通する incident の束についても指示を下書きし、番号を付ける。`approve` は提案された指示を（`--rule`・`--on` で修正した場合はその形で）incident に書き込み、承認済みの例として控える。`cases` は、指示の変更・削除や対象の消失により hook がその対象に対して出力しなくなった承認済みの指示を、`stale` は、記録後に消えたファイルか、記録後に 3 回以上の commit で変わったファイルを挙げている記録を一覧表示する。 |
| `reconcile [PROJECT] [--limit N] [--json]` | 有効な記録のうち、元のファイルと照合すべき候補を、記録を変更せずに一覧表示する。`PROJECT` を省略すると設定済みの全プロジェクトを対象とする。対象は有効な決定、制約、`AGENTS.md` の現状と今後の作業の項目で、LOG、日付ディレクトリの記録、置き換え済みの決定は経緯として除外する。存在しないパスを指す記録、指しているファイル（設定済みのプロジェクトまたはホーム内）が記録日より後に更新された記録、記録日から 180 日を超えた有効な決定を、この優先順（同条件なら日付の古い順）で既定 20 件まで表示する。各行には ID・日付・理由・記録のファイルと行番号を示す。原文に番号がない現状・今後の作業も、表示された ID で該当する節を開ける。`--json` では同じ項目を持つオブジェクトの一覧を返す。 |
| `statements [--older-than DAYS] [--archive] [--delete]` | 保存した発言の件数、合計バイト数、最古・最新の更新日、`DAYS` 日（既定は 30 日）より古いファイルの件数を表示する。`--archive` は該当ファイルを `<state_dir>/archive/hook/` に移し、`--delete` は削除する（いずれか一方のみ指定可能）。`--older-than 0` は保存した発言をすべて対象とする。 |
| `visualize [-p PROJECT] [-o FILE] [--open]` | 記録の 3 画面（全プロジェクトの一覧、プロジェクトの時系列、プロジェクト間の参照と記録が挙げたファイルの地図）を、オフラインで開ける 1 つの HTML ファイルに書き出す。`-p` を付けると、そのプロジェクトだけを収録して時系列から開く。既定の出力先は `<state_dir>/visualize.html`。 |
| `hook claude\|codex\|agy`、`brief DIR [-]` | `hook` は各 client の hook を実行し、`brief` は作業役への依頼文の前に付ける context を出力する。 |
| `hook claude\|codex\|agy --dry-run --prompt TEXT [--cwd DIR] [--tool-command CMD]` | 保存済みの状態を読み書きせずに、新しい session での出力内容、文字数、該当した項目、文字数上限で省かれた項目を表示する。 |
| `eval cases.json [--strict]`、`eval --scenes [FILE…] [--days N] [--codex] [--json] [--examples K]` | 検索事例の一覧について、期待する記録との一致と誤検出を報告する。`--scenes` では、記録された session において、作業別の規則が対象とする操作の前に手順が実行されていた割合を報告する。 |

## 評価

**検索の事例**：`labmemo eval cases.json` は、`[{"query": "骨格分割", "projects": ["solubility-qsar"], "expect": ["solubility-qsar:D3"]}]` のような JSON に並べた検索事例を実行します。期待する ID のいずれかが上位の結果（既定は 5 件。`-k` で変更できます）に含まれていれば合格です。`expect` が空の事例では、結果が 1 件でも出れば誤検出として数えます。`--strict` を付けると、1 件でも不合格なら終了値が 1 になり、記録・設定・labmemo の変更を CI で止められます。事例は、実際の作業で失敗した検索から作ります。回答の試験は別に行い、必要な記録がすべてそろった質問、正しく答えた質問、根拠が足りないため正しく回答を保留した質問の数を分けて数えます。方法を比べる前に質問と期待する根拠を固定し、どの方法も同じ記録と読み手を使い、入力の上限をそろえます。

**作業別の手順の遵守**：`labmemo eval --scenes` は、記録された session を再生し、`operation` と `step` の両方を持つ規則の設定行ごとに、手順の後に実行された操作の数を報告します。解析対象は指定した FILE で、指定がない場合は `sessions` ディレクトリから直近 N 日間（既定は 7 日間）の transcript（Claude Code の session とその subagent、`--codex` では Codex の rollout）を読み込みます。tool の呼び出しは hook と同じ形式で読み取り、transcript 1 本を 1 つの context として扱い、compaction で新しい context に切り替えます。出力では、行ごとに作業名、操作のパターン、操作の数、手順の後に実行された数、割合、transcript の数を示し、手順がなかった操作を K 件まで（既定は 3 件）`file:line` と操作内容で示します。`--json` では各行をオブジェクトで返します。

## 開発

```bash
python scripts/verify.py
PYTHONPATH=src:tests python -m unittest discover -s tests
```

テストでは、`tests/fixtures/` にある 2 つの架空プロジェクトの配置と、一時ディレクトリを使います。
