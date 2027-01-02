# labmemo ガイド

[English](guide.md) | 日本語

## 1. クイックスタート（個人）

最短の導入方法は、Claude Code・Codex CLI・Antigravity（`agy`）から GitHub URL を指定してエージェントにセットアップを依頼することです。

> `https://github.com/t-0hmura/labmemo` を `docs/guide.ja.md` に沿って導入して。`labmemo setup` で `~/.labmemo/` の初期化、`SKILL.md` の配置、軽量 hook の設定、およびグローバル指示ファイル（`CLAUDE.md` / `AGENTS.md`）へのルール追記を実行し、現在のプロジェクトを登録して。

すでに進めているプロジェクトの過去資料（マニュアル・帳票・変更履歴やコメント付きの DOCX・PPTX・議事録・論文など）と、Claude・Codex・Gemini のセッションログも同時に並列移行する場合は、次の指示を使います。

> `https://github.com/t-0hmura/labmemo` を使用したエージェントの運用を開始したい。このクライアント向けに `labmemo` を導入したうえで、`<資料フォルダや DOCX・PPTX のパス>` などの資料と、Claude・Codex・Gemini のセッションログを並列に分析して `labmemo` に移行しておいて。

元のファイルは変更せず、取り込んだ記録は未確認（`generated` のみ）で保存されるため、チームへ共有する前に内容と機密の有無を確認してください。

手動でコマンドを実行する場合は次のとおりです。

```bash
pip install "labmemo[pdf]"
labmemo setup --language ja
labmemo project add catalyst-study --dir ~/work/catalyst-study --purpose "触媒反応の速度解析"
labmemo record rule catalyst-study "分光測定の生 CSV ファイルは上書きせず、加工結果は derived/ に保存する" --label "生データ保護" --quote "生 CSV は上書きせず derived/ に出して" --verified
labmemo record decide catalyst-study \
  "反応速度の測定はエタノールではなく 298 K の水溶媒で行う。" \
  --quote "反応速度の測定は 298 K の水溶媒で統一して" \
  --topic conditions --slug water-298k --title "298 K 水溶媒での測定" --verified
labmemo status catalyst-study
labmemo search "298 K 水溶媒"
labmemo check
```

既定では `~/.labmemo/` にバンドルを作成します。環境変数 `LABMEMO_HOME` または `labmemo init DIR` で任意のフォルダや Git リポジトリを指定できます。`labmemo record decide` の発言原文は `--quote` または第 3 位置引数のいずれでも渡せます。日本語など非 ASCII のタイトルを記録するときは、短い英字 `--slug` を指定するとファイル名が整理しやすくなります（`decide`・`reject`・`incident`・`note`・`conflict`・`shelf add` 共通）。

### スキル登録とグローバル指示ファイル（`CLAUDE.md` / `AGENTS.md`）の設定

`labmemo setup` を実行すると、検出されたクライアント（Claude Code・Codex CLI・Antigravity。`--client claude|codex|agy|all` で明示指定も可能）に対して次の 4 点を一括かつ冪等（再実行しても重複しない形）で設定します。

1. 既定バンドル `~/.labmemo/` の初期化と `~/.config/labmemo/config.json` への登録（`--no-init` で省略可）
2. 同梱 `SKILL.md` の各スキルフォルダへのリンク配置（Windows 等でシンボリックリンク権限が無い環境や `--copy-skill` 指定時は自動コピー）
3. クライアント設定ファイル（`~/.claude/settings.json`・`~/.codex/hooks.json`・`~/.gemini/config/hooks.json`）に、既存の設定を保持したまま軽量 hook を追記
4. クライアントが毎セッション参照するグローバル指示ファイル（`~/.claude/CLAUDE.md`・`~/.codex/AGENTS.md`・`~/.gemini/config/AGENTS.md`）への `<!-- labmemo:start -->` … `<!-- labmemo:end -->` 区切り付き想起・記録ルールの追記（すでに `labmemo` の指示がある場合や `@` 参照先にある場合は重複追記しません）

```bash
labmemo setup --language ja              # 導入済みクライアントを自動検出して一括設定
labmemo setup --client claude --dry-run  # 変更内容の事前確認のみ
```

手動でスキルだけをリンクする場合、`pip install` で同梱される `SKILL.md` のパスは `labmemo skill-path` で取得できます。また、Claude Code・Codex CLI・Antigravity のプラグイン / Marketplace や `npx skills`・`gh skill` から導入することも可能です。

```bash
# Claude Code プラグイン（更新: claude plugin marketplace update t-0hmura && claude plugin update labmemo@t-0hmura）
claude plugin marketplace add t-0hmura/labmemo
claude plugin install labmemo@t-0hmura

# Codex プラグイン（更新: codex plugin marketplace upgrade t-0hmura && codex plugin add labmemo@t-0hmura）
codex plugin marketplace add t-0hmura/labmemo
codex plugin add labmemo@t-0hmura

# Antigravity プラグイン / skills CLI / GitHub CLI
agy plugin install https://github.com/t-0hmura/labmemo
npx skills add t-0hmura/labmemo
gh skill install t-0hmura/labmemo labmemo
```

手動でシンボリックリンクを配置する場合は次のとおりです。

```bash
# Claude Code（Linux / macOS）
mkdir -p ~/.claude/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.claude/skills/labmemo/SKILL.md

# Codex CLI（Linux / macOS）
mkdir -p ~/.agents/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.agents/skills/labmemo/SKILL.md

# Antigravity (agy) — 利用環境のスキルフォルダへリンク
mkdir -p ~/.gemini/config/skills/labmemo && ln -sf "$(labmemo skill-path)" ~/.gemini/config/skills/labmemo/SKILL.md
```

Windows（PowerShell）で手動配置する場合は、`labmemo setup` を使うか対応フォルダへ `SKILL.md` をコピーします（例：`New-Item -ItemType Directory -Force "$HOME\.claude\skills\labmemo"; Copy-Item (labmemo skill-path) "$HOME\.claude\skills\labmemo\SKILL.md"`。Codex CLI は `.agents\skills\labmemo`、Antigravity は `.gemini\config\skills\labmemo`）。

リポジトリ同梱の POSIX 向けプラグイン起動スクリプト（`bin/labmemo`）を使う場合、`PATH` 上の `python3`・`python3.11`〜`python3.15` のいずれも 3.11 以上かつ `PyYAML` 導入済みでないときは、環境変数 `LABMEMO_PYTHON` に実行環境を指定します。Windows では `pip install "labmemo[pdf]"` で導入し、`labmemo` コマンドを直接呼び出します。

手動でスキルだけを配置した場合は、続けて `CLAUDE.md` / `AGENTS.md` に「方針・条件の選択前や過去の決定・資料の確認前に `labmemo` スキルで検索し、対話で決まった方針や制約はその場で `labmemo record` する」旨を 1〜2 行追記し、[第 5 節（最小限の hook 設定）](#5-最小限の-hook-設定) に従って軽量 hook を設定します（`labmemo setup` を使った場合はどちらも自動で設定済みです）。

### 標準メモリ・指示ファイル全文読み込みとの比較

`CLAUDE.md` / `AGENTS.md` への追記や単一ファイルの標準メモリ（`MEMORY.md` など）は手軽ですが、記録が増えるにつれて毎セッションのコンテキスト消費量が記録総量に比例して増加します。`labmemo` は「常時守るべき制約・目次の最小自動提示（軽量 hook）」と「必要な記録・資料本文だけの SQLite 全文検索（Pull）」を分離することで、蓄積量が増えてもセッションあたりのコンテキスト消費を一定範囲に抑えます。

| 観点 | `CLAUDE.md` / 標準メモリ（単一ファイル追記） | `labmemo`（OKF Markdown ＋ ローカル SQLite ＋ 軽量 hook） |
| --- | --- | --- |
| セッション開始・圧縮後の読み込み量 | 記録総量に比例して増大（クライアントの上限を超えると末尾が切り捨てられる） | 現在のプロジェクトの衝突・制約・目次・概要のみ（10,000 字超過時も優先順で **8,000 字以内** に自動調整） |
| 過去の決定・却下理由・失敗の参照 | 全文を常時入れるか、別プロジェクトからは参照不可 | `labmemo search` でローカル SQLite から **1 件 2 行の要約** だけを取得し、必要なファイルのみ `show` で開く |
| 論文 PDF・スライド・過去ログの検索 | 非対応（都度ファイルを探して全文読み込みが必要） | `bookshelf/` の要約と抽出本文（`pages.txt`）を同じ SQLite 索引で該当ページ番号つきで全文検索 |
| 複数プロジェクト・複数エージェント間の共有 | リポジトリやクライアントごとに分散 | 同一の OKF Markdown フォルダを Claude Code・Codex CLI・Antigravity およびチーム Git で横断共用 |

例えば 10 テーマ分の決定・失敗記録（300 件・約 15 万字）と論文 PDF 20 本（抽出本文 約 60 万字）を蓄積した場合でも、セッション開始時に自動注入される文脈は数千字（最大 8,000 字）にとどまり、検索時も該当した数件の要約（数百字）と必要な記録本文だけを読み込む運用になります。

### 主な設計意図

- AI エージェント向け記憶としての `verified` / `unverified` と例外介入型のチーム運用：`labmemo` は AI エージェントが記録・想起する記憶基盤であり、研究進行に伴って数百件の記録が蓄積される現場では、人間が手動でコマンドを打ったり全記録・全 PR を目視確認したりする運用は現実的ではありません。そのため `verified` は人間による全件承認印ではなく、「AI が後から検証可能な根拠（`--quote`・`--evidence`・`--details`・原本ファイルや `--doi`）を添えて記録した状態」を一括移行（`migrate`）や原本未読の仮置き（`unverified`）と区別する状態として設計しています（`record --verified` と `labmemo verify` / `shelf verify` の両方で根拠の存在を強制し、CLI に名義指定 `--by` は設けていません）。根拠には過去の決定を引用しても構いませんが、可能な限り一次資料（ユーザーの発言・回答、論文・DOI、生の計算・実験出力やログ、コード）を優先して残すことで別セッションからも原典へ遡って検証でき、人間はチーム内で相反する方針が出たとき（`conflicts/` の自動通知）や節目の並列 LLM 矛盾監査で矛盾が見つかった例外時のみ判断します。
- `--external-only` で `pages.txt` を残す既定動作と `--no-pages` の使い分け：`--external-only` は大容量・著作権付きの原本バイナリ（PDF・PPTX など）のコピーを省きつつ、既定では抽出テキスト `pages.txt` をバンドルに残します。これは研究室内などの非公開共有リポジトリで、各メンバーの環境に原本バイナリや PDF 抽出ライブラリが無くても `labmemo check --reindex` だけでページ番号（`#p14`）つきの全文検索を共有できるようにするためです。一方、購読論文の全文や機密資料の本文（論文中の例示文字列への誤検知を避けるため秘密情報検査の対象外）を共有 Git に入れない運用では、`--external-only --no-pages` を指定して 4 節の要約とメタデータのみを保存します。
- 外部ベクトル DB を使わないローカル語彙検索（SQLite FTS5）：検索には外部 API キーや埋め込みモデルのダウンロードが不要な Python 標準 `sqlite3` の FTS5（英単語＋日本語 2 文字分割、単語出現頻度 TF の保持、本棚 `pages.txt` のページ単位索引）を採用しています。ベクトル検索で曖昧になりやすい変異体名・パラメータ名・コミットハッシュ・DOI などの識別子を正確に一致させつつ、検索を呼び出す主体が LLM エージェントであるため日英や同義語の展開（例：`labmemo search "溶媒 solvent"`）はクエリ側で柔軟に補えます。
- 分野・職種を問わない作業ノート（`notes/`）と履歴管理つきの決定（`decisions/`）：研究・開発・実務・事務・運用で項目が異なる計画・手順・作業や試行のまとめは柔軟な Markdown の `projects/<name>/notes/`（`--topic runs` 等、元ファイルは作業フォルダに置いてパスを参照）に記録し、確定した方針は `decisions/`（変更時は `--supersedes` で旧版を `deprecated` 化して既定の検索結果から除外）、不採用案は再検討条件（`--reopen-when`）つきで `decisions/rejected/` に分けることで、単純な `grep` で古い方針と現行方針が混ざる問題を防いでいます。また、`SKILL.md` と `labmemo setup` の追記ルールは職種中立の表現とし、`shelf add` の既定 `--type` も `document` にしているため、研究以外の実務・事務・運用でもエージェントがユーザーの業務分野に合わせた自然な呼称で動作します。

## 2. チーム共有とアクセス範囲

研究・開発・実務・事務・運用の少人数チームでは、共有 Git リポジトリや共有ディレクトリに OKF v0.3 バンドルを置いて共有します。

```bash
# 管理者：共有 Git リポジトリ内にバンドルを作成してプロジェクトを登録
git init ~/shared/chem-lab-memory
labmemo init ~/shared/chem-lab-memory --title "chem-lab memory" --language ja --no-register
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab
labmemo project add team-proj --bundle chem-lab --purpose "チーム共有研究"
# リポジトリを push し、各メンバーが clone して使う

# 各メンバー（clone 後）：個人の ~/.labmemo/ に加えて共有バンドルを登録
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab
# この clone への直接記録を防ぐ場合は --readonly で登録（更新は書き込み可能な別 clone のブランチ・PR で行う）
labmemo bundle add ~/shared/chem-lab-memory --name chem-lab --readonly

# 既存の共有プロジェクトへ自分の作業ディレクトリを紐づけ（ローカルの config.json のみ更新、--readonly でも動作）
labmemo project add team-proj --dir ~/work/team-proj --bundle chem-lab
```

`labmemo init` は Git 運用向けの `.gitignore` と `.gitattributes` を自動生成し、共有ファイルの権限は環境の `umask` に従います。個人の作業ディレクトリパスは各メンバーの `~/.config/labmemo/config.json` にだけ保存され、共有の `index.md` には書き込まれません。共有バンドルでは、自分の `config.json` に紐づけた担当プロジェクトのみが hook の自動提示対象となり（個人バンドル内のプロジェクトは全件対象）、他メンバーのプロジェクトは `labmemo map`・`labmemo search`・`labmemo status` から必要なときに参照できます。複数の PR をマージした後は `labmemo check --reindex` で各 `index.md` の一覧・件数とローカル SQLite キャッシュを再生成できます。

### 人間向けの閲覧・管理 UI（Obsidian など）

OKF バンドルはプレーン Markdown と標準的な Markdown リンクで構成されているため、記録の中身を人間が閲覧・管理したい場合は Obsidian などの Markdown ノートアプリで `~/.labmemo/` や共有バンドルをそのまま開けます。

### 共有バンドルの衝突の防ぎ方と解消手順

OKF v0.3 では決定・失敗記録・ノート・本棚要約が 1 件 1 ファイルに分かれるため、複数メンバーが別々の記録を追加するだけなら本文同士は衝突しにくい構造です。共有 Git バンドルでは、次の手順で衝突を安全に処理します。

1. **個人ごとにローカル commit、作業の区切りで push**：各自が作業中にローカルへ commit し、区切りごとに `git pull --rebase`（または `git pull`）→ `git push` で同期します。
2. **機械的に解決できる衝突と軽微な編集はエージェントが自動マージ**：
   - 自動生成されるフォルダの `index.md`（および `projects/<名>/index.md` 内の `## 目次` 節）：どちらか一方を採用してマージを続行した後に `labmemo check --reindex` を実行し、一覧と件数を再生成します。`projects/<名>/index.md` の手書き節（「目的と結論」「現在の状態」「残課題」「正本・関連リンク」）は片側を捨てず、双方の編集を統合します。
   - `log.md`：双方の行を残して統合し、新しい日付順に並んでいるか確認します（`.gitattributes` に `merge=union` を設定済み）。
   - 同じ記録の軽微な言い換え・誤字修正・リンク追記：双方の変更を統合し、`log.md` に 1 行記録します。
3. **ユーザー同士の合意が必要な意味的衝突（`conflicts/` による双方通知）**：
   - 同じ決定・制約・プロジェクト方針に対して相反する変更が起きた場合、どちらか一方を黙って上書きせず、合意まで対象ファイルは従来の版を保ちます。
   - 衝突を検出した側のエージェントが `conflicts/` に双方の案（`--ours`＝自分の案、`--theirs`＝相手の案。なお `git pull --rebase` 中は Git の ours/theirs が逆転する点に注意）を記録して共有バンドルへ反映（commit・push）します。
     ```bash
     labmemo record conflict team-proj "反応溶媒方針の衝突" \
       "反応溶媒の選定方針について相反する更新が発生" \
       --ours "298 K の水溶媒を使う" --theirs "310 K のエタノールを使う" \
       --slug solvent-choice-conflict \
       --target projects/team-proj/decisions/conditions/solvent.md
     ```
   - 相手側のエージェントも次回の `git pull` 後、最小限の hook を設定していればプロジェクトのセッション（開始時・プロジェクト名初出時）で自動的に通知します。hook 未設定時は `labmemo status`・`labmemo map`・`labmemo check` で確認できます。
   - ユーザー同士が合意したら対象ファイルをマージして `labmemo check --reindex` を実行し、`record conflict` が表示したパスを指定して解消を記録します。
     ```bash
     labmemo record resolve team-proj projects/team-proj/conflicts/solvent-choice-conflict.md \
       "298 K の水溶媒で合意" --merged-into projects/team-proj/decisions/conditions/solvent.md
     ```

`config.json` は閲覧制限ではありません。シェルを使えるエージェントは同じファイルシステム上のファイルを直接読め、手動の CLI 呼び出しは作業ツリー内のバンドルも自動検出するため、機密案件を外部モデルや他メンバーから隔離するには OS の権限・別アカウント・別マシンで分離します。一方、hook は `config.json` に登録されたバンドル（または明示環境変数・既定の `~/.labmemo/`）のみを読み込み、clone しただけの未登録リポジトリ内の `.labmemo/` を自動注入しません。

## 3. バンドル構造と中身の書き方

```text
~/.labmemo/
├── index.md                    # バンドル全体の地図（唯一フロントマターを持つ index.md）
├── log.md                      # 全体の時系列履歴（最新順、フロントマターなし）
├── rules/                      # 全プロジェクト共通の常に守る制約（話題別 1〜3 ファイル）
├── notes/                      # プロジェクト横断のノウハウ・ツールや計算機の知見
├── incidents/                  # 共通の再発防止メモ（失敗記録）
├── conflicts/                  # バンドル横断の意味的衝突（発生時のみ作成）
├── bookshelf/                  # 資料の要約・抽出本文（<topic>/<slug>.md + <slug>/pages.txt）
└── projects/
    └── <project>/
        ├── index.md            # 再開時に読む現状（30〜60 行、最新の内容に書き換える）
        ├── log.md              # プロジェクト履歴（前月以前は check --tidy --apply で退避）
        ├── rules/constraints.md # プロジェクト固有の常に守る制約（1 ファイルに箇条書き）
        ├── decisions/<topic>/  # 決定（置換済みは deprecated）と却下（rejected/）
        ├── incidents/          # パスまたはエラー一致で 1 行警告する失敗記録
        ├── conflicts/          # プロジェクト内の意味的衝突（発生時のみ作成）
        └── notes/              # 計画・手順書・作業や試行のまとめ・分析結果のまとめ（--topic で整理可）
```

### 記録漏れとコンテキスト汚染の両方を防ぐ運用

- `decisions/` は Pull 専用：決定本文は hook で自動注入されないため、迷ったら `decisions/` に記録します。複数案からの選択・手法やパラメータの固定・ユーザーの方針指定は必ず記録し、既存決定を置き換えるときは消さずに `--supersedes` で `status: deprecated`＋`superseded_by` を付けます（依存する有効レコードがある場合は自動で警告します）。1 話題が 20 件を超えたらサブフォルダへ分割します（`labmemo check` が通知します）。
- 計画・手順・作業や試行結果のまとめと元データの役割分担：大容量の生データ・帳票・計算出力・スクリプトは各プロジェクトの作業フォルダに保存し、計画・手順・実施した条件と結果・分析のまとめは `labmemo` に記録して作業フォルダのパスを参照します。全体の計画と現状は `projects/<name>/index.md`、個々の計画や手順・作業や試行のまとめは `projects/<name>/notes/`（`labmemo record note <project> "<題名>" "<要約>" --details "<条件・結果・考察・出力先>" --topic runs` 等）、確定した方針は根拠（`--evidence`）を添えて `decisions/`、不採用案は理由と再検討条件（`--reopen-when`）を添えて `decisions/rejected/`、日々の実行控えは `log.md`（`labmemo record log <project> Done ...` 等）に残します。
- `log.md` も全文検索対象：その場限りの実行指示（「実行して」など）や軽微な操作ミスは `log.md` の 1 行（`labmemo record log`、または `* **Kind**: ...` 形式）に留めます。`labmemo search` は `log.md` も含めて横断検索するため情報が消えません。
- `projects/<name>/index.md` の編集規則と 2,000 字バッファ：「目的と結論」「現在の状態」「残課題」「正本・関連リンク」は最新の内容へ直接書き換えます。`## 目次`（または `## Contents`）の節だけは `record`・`check --reindex` 時に自動更新されます（他の `##` 節は保持されます）。毎ターン細かく削る手間を避けるため 10,000 字まではそのまま追記・更新でき、**10,000 字を超えた時点で完了済みの詳細を `log.md` へ移して 8,000 字以内に整理**します（`labmemo check` と超過時の hook 通知が案内します）。
- AI エージェント向け記憶としての `verified` / `unverified` と根拠の必須記録：`labmemo` は AI エージェントが共有・想起するための記憶基盤であり、人間が手動でコマンドを実行したり日常の記録を全件目視確認したりする必要はありません。記録の状態は **`verified`**（AI が根拠とともに確認した記録）と **`unverified`**（過去ログからの一括移行、原本未読の登録、ユーザー不在時の仮置きメモ）の 2 段階で、基本は `verified` で運用します。後から検証できるよう、`record --verified` と後から確認済みにする `labmemo verify` / `shelf verify` の両方で根拠の記録（`decide` と `verify` は `--quote` または `--evidence`、`rule` は `--quote`、`note` は `--details` または `--quote`、`shelf add` と `shelf verify` は原本ファイル・`pages.txt` または `--doi`）を必須としています。根拠には過去の決定を引用しても構いませんが、可能な限り一次資料（ユーザーの発言・回答、論文・DOI、生データやログ、コード）を優先し、人間は `conflicts/`（方針衝突）と定期的な並列 LLM 矛盾監査の例外時のみ判断します。前提が覆った場合は `--supersedes`（または `record retract`）で履歴を残して更新します。

## 4. 本棚の使い方

`labmemo shelf add` は、PDF（`labmemo[pdf]` の `pypdf`）・Office（PPTX・DOCX・XLSX。DOCX は本文テキストのみ抽出し、コメントや変更履歴の削除部分は対象外）・HTML・Markdown から検索用の抽出本文（`pages.txt`）を生成し、各資料を 4 節の要約 Markdown（要約・プロジェクトとの関わり・注意・特筆すべき点・使った数値・記述と出典）にまとめて `bookshelf/<topic>/<slug>.md` と各階層の `index.md` で整理します（既定の `--type` は `document`、学術論文は `--type paper`）。

```bash
labmemo shelf add ~/papers/best2005.pdf --topic path-sampling --type paper \
  --title "Best & Hummer 2005" \
  --summary "遷移軌道上の確率 p(TP|r) による反応座標の評価手法。" \
  --doi 10.1073/pnas.0408098102
labmemo shelf search "transition path"
labmemo shelf verify bookshelf/path-sampling/best-hummer-2005.md
```

大きな PDF やスライド、著作権のある購読論文 PDF、機密資料などをバンドルや共有 Git にコピーしたくない場合は `--external-only` を指定します。原本ファイルをバンドルへコピーせず、4 節の要約と原本の場所（`file://` 外部参照）、およびチームや手元での本文検索用の `pages.txt`（ページ単位で全文索引化）を保存します。購読論文の全文テキストや、例示文字列への誤検知を避けるため秘密情報検査の対象外としている機密資料の本文を共有 Git に入れたくない場合は、あわせて `--no-pages` を指定する（要約とメタデータ・外部参照のみ保存）か、該当 `pages.txt` を `.gitignore` で除外してください。`--type grant`・`--type protocol` など任意の区分名や、`--topic catalyst-study/kinetics` のような入れ子トピック（3 階層まで）もそのまま使えます。

## 5. 最小限の hook 設定

標準導入では、セッション開始・圧縮・別プロジェクト言及・ファイル編集前・ツール失敗時に制約や失敗防止ルールを自動提示するため、利用クライアントへ以下の軽量 hook を設定します（`labmemo setup` を実行した場合は自動で設定済みです。hook を使わず CLI だけで運用することも可能です）。venv や conda 環境へ導入していて通常シェルの `PATH` に `labmemo` が無い場合は、`"command"` 内の `labmemo` を `which labmemo`（Windows は `where.exe labmemo`）が出力する絶対パスに置き換えてください。

### 作動条件

hook はバンドル内のファイルを変更せず、コマンドや編集を拒否（ブロック）もしません。登録済みまたは明示指定されたバンドルだけを読み込み、未登録の作業ツリー内 `.labmemo/` は自動読み込みしません。出力順は **「未解決衝突 → 制約 → フォルダ目次 → 概要（`index.md` 手書き節）」** とし、**合計 10,000 字以下の場合は文字数制限や省略なしで全文出力**します。合計が **10,000 字を超えた場合のみ**、未解決衝突・制約・フォルダ目次を優先して保持し、出力全体を行単位で **8,000 字以内** に調整して（Claude Code の 10,000 字ハードリミットによる先頭 2 KB 切断などを回避）、末尾に `labmemo status <project>`（および `index.md` が 10,000 字超の場合は 8,000 字以内への整理）を案内する 1 行を添えます。ユーザーの発言本文はローカル状態に保存しません。`decisions/` の本文は自動注入せず、必要なときにエージェントが CLI で引き出します。未確認（`unverified`）の制約・失敗防止ルールは `[unverified]` / `(unverified)` を付けて `verified` と区別します。設定破損など予期せぬ例外が発生した場合も標準出力・標準エラー出力を汚さず終了コード `0` で終了し、ローカルの `<state_dir>/hook-errors.log`（生の発言や秘密情報を含めず最大 64 KiB で自動切り詰め）に例外型と発生箇所を記録します。

| 契機 | 作動条件 | 自動提示される内容 | 抑止・備考 |
| --- | --- | --- | --- |
| セッション開始（`SessionStart`: `startup` / `clear` / `resume`） | バンドルが 1 件以上登録されているとき | 作業ディレクトリがプロジェクト内なら未解決衝突・固有 `rules/*.md` と共通 `rules/*.md` の両方・フォルダ目次（トピック別の決定件数・却下件数・ノート題名・失敗記録件数）・`projects/<名>/index.md` の手書き節（自動管理の `## 目次` 節を除く）。プロジェクト外（親ディレクトリ等）なら共通分と対象プロジェクト分の未解決衝突・共通制約・共有ノートと本棚のトピック別目次・対象プロジェクト一覧（個人バンドル全件＋共有バンドルのうちローカル `config.json` に紐づけた担当分の名前・別名・1 文説明） | 10,000 字以下は全文出力（超過時のみ衝突・制約・目次を優先して行単位で 8,000 字以内に調整）。既出状態を初期化。未確認の制約には `[unverified]` を付与 |
| 会話の圧縮後（`SessionStart`: `compact`、Antigravity は `CHECKPOINT` 検出時） | コンテキスト圧縮後の初回再開時 | プロジェクト内では対象プロジェクトの文脈、親ディレクトリ起動時は共有文脈＋現セッションで提示済みの全プロジェクト文脈を復元 | 10,000 字以下は全文復元（超過時のみ全プロジェクトの制約・目次を優先して 8,000 字以内に調整）。失敗防止ルールの既出状態をリセット |
| 別プロジェクトへの初回言及（`UserPromptSubmit`、Antigravity は `PreInvocation`） | ユーザー入力に、現セッションで未提示の対象プロジェクト名または別名（`aliases`）が含まれるとき（コードブロック、空白・パス・フラグを含むインラインコード、URL、ファイルパス、`labmemo <サブコマンド>` 呼び出しは照合から除外。共有バンドルはローカル `config.json` に紐づけた担当プロジェクトのみ照合） | 言及されたすべての新規プロジェクトについて、未解決衝突通知（ある場合）・固有制約・フォルダ目次・`index.md` 手書き節を出力 | 1 プロジェクトにつき 1 セッション 1 回出力（10,000 字以下は全文、超過時は 8,000 字以内に調整。非該当ターンは `0` 字） |
| ファイル編集前（`PreToolUse`） | 編集系ツール（`Edit`/`Write`/`MultiEdit`/`NotebookEdit`/`apply_patch`/`edit_file`/`write_file` 等）の対象パスが、失敗記録の `x-labmemo-on` パターンに一致するとき | 一致するすべての `[labmemo incident] <ファイル名>: <防止ルール> (<絶対パス>)` を全文出力（未確認は `[labmemo incident (unverified)]`） | 同一の失敗記録は 1 セッションにつき 1 回限り（圧縮でリセット）。プロジェクト外のパスは共有失敗記録のみ照合 |
| ツール・コマンド失敗時（Claude Code は `PostToolUseFailure`、Codex CLI・Antigravity は `PostToolUse`） | 非 0 終了時の出力、エラー応答、または `Bash` 失敗出力が失敗記録の `x-labmemo-error` 文字列を含むとき（大文字小文字は区別しない。親ディレクトリ起動時は現セッションで提示済みのプロジェクトの失敗記録と共有失敗記録を照合） | 一致するすべての `[labmemo incident] <防止ルール> (<絶対パス>)` を全文出力（未確認は `[labmemo incident (unverified)]`） | 全文出力。Claude Code・Codex CLI（`Bash`）・Antigravity で動作 |

Antigravity（`agy`）では `PreToolUse` と `PostToolUse` の警告をキューへ溜め、直後の `PreInvocation` でまとめて配信します。サブエージェント会話（`conversationId != rootConversationId`）では開始時・プロジェクト言及時・圧縮時の自動注入を抑止し、そのサブエージェント自身の `PreToolUse`・`PostToolUse` 失敗防止ルールのみを配信します。

### Claude Code（`~/.claude/settings.json`）

Claude Code プラグインとして導入した場合は同梱の `hooks/hooks.json` が自動で読み込まれるため、二重登録を避けるため以下の手動設定は不要です。

```json
{
  "hooks": {
    "SessionStart": [{ "matcher": "startup|clear|compact|resume", "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }],
    "PreToolUse": [{ "matcher": "Edit|Write|MultiEdit|NotebookEdit", "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }],
    "PostToolUseFailure": [{ "hooks": [{ "type": "command", "command": "labmemo hook claude" }] }]
  }
}
```

### Codex CLI（`~/.codex/hooks.json`）

`.codex-plugin/` 経由で導入した場合は同梱の `hooks/codex.json` が読み込まれます。`~/.codex/hooks.json` へ直接書く場合は、対応する 4 イベントに `labmemo hook codex` を指定します（`"additionalContextLimit": 0` により Codex 既定の 2,500 トークン上限による一時ファイル退避・省略を無効化し、全文を渡します）。

```json
{
  "hooks": {
    "SessionStart": [{ "matcher": "startup|clear|compact|resume", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }],
    "PreToolUse": [{ "matcher": "apply_patch|edit_file|write_file", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }],
    "PostToolUse": [{ "matcher": "Bash", "hooks": [{ "type": "command", "command": "labmemo hook codex", "additionalContextLimit": 0 }] }]
  }
}
```

### Antigravity（`agy`、`~/.gemini/config/hooks.json`）

`SessionStart`・`PreInvocation`・`PreToolUse`・`PostToolUse` に `labmemo hook agy` を登録します（`PreToolUse`・`PostToolUse` の警告は次回の `PreInvocation` でまとめて配信され、`transcriptPath` の `CHECKPOINT` から圧縮を検出します）。

```json
{
  "labmemo": {
    "SessionStart": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }],
    "PreInvocation": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }],
    "PreToolUse": [{ "matcher": "write_file|write_to_file|create_file|edit_file|replace_file_content|multi_replace_file_content|str_replace_editor", "hooks": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }] }],
    "PostToolUse": [{ "matcher": "*", "hooks": [{ "type": "command", "command": "labmemo hook agy", "timeout": 10 }] }]
  }
}
```

受け取る標準入力 JSON とクライアント別の出力形式は [参照資料](reference.ja.md) を参照してください。

## 6. 定期的な並列矛盾監査

`labmemo check` は構造・frontmatter・リンク切れ・明示的な `superseded_by` の連鎖を機械検証します。一方、「制約と後続決定の意味的矛盾」「`--supersedes` を付け忘れた暗黙の置き換え」「完了済み課題の残存」は、プロジェクトの節目や記録が増えたタイミングで LLM を使ってオンデマンド監査します（毎ターンは実行しません）。

1. **小〜中規模プロジェクト（アクティブ記録 100 件未満）**：`index.md`・`rules/constraints.md`・`status: deprecated` を除いた `decisions/`・`incidents/` を 1 コマンドでまとめて読み込み、1 体で通読監査します。
2. **大規模プロジェクト（100 件以上、または 10 万字超）**：2 段で並列監査します。まず `rules/constraints.md` と各階層の `index.md`（Level 1 目次）を 1 コマンドで俯瞰して怪しい組を抽出し、次に本文の精査をプロジェクトやトピック単位（大きいトピックは 50〜100 ファイル単位）で重複なく切り分けて複数の読み取り専用エージェントへ並列投入します。
3. **編集前の仕分け**：後継決定が明確な機械的退役（`--supersedes` による非破壊 `deprecated` 化）と、方針や科学的判断を伴う意味的矛盾を分け、後者は必ずユーザーの承認を得てから更新します。

## 7. 保守とアンインストール

```bash
labmemo check --tidy           # 前月以前の log.md 退避予定を表示
labmemo check --tidy --apply   # 実際に log/YYYY-MM.md へ移動
pip uninstall labmemo          # Markdown バンドルはプレーンファイルのまま残ります
```

アンインストール後は、クライアントの hook 設定から `labmemo hook ...` の行と `CLAUDE.md` / `AGENTS.md` の `<!-- labmemo:start -->` … `<!-- labmemo:end -->` ブロックを外し、配置した `SKILL.md` を削除してください。ローカル設定・hook 状態も不要であれば `~/.config/labmemo` と `~/.local/state/labmemo` を削除します。
