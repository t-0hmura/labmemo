# 利用・研究室・チーム共有ガイド

[English](guide.md) | 日本語 · [README](../README.ja.md) · [参照資料](reference.ja.md)

`labmemo` は、プロジェクトごとの決定・制約・過去の失敗を踏まえた再発防止の指示・拡張可能な本棚・横断知見をプレーンな Markdown ファイルに保ち、ホストローカルの SQLite で高速に索引化します。個人の研究者による単独利用（クリアランス設定不要）から、大学の研究室や企業の研究チーム（10 人規模まで）での共同利用まで、**Claude Code**・**Codex CLI**・**Antigravity（`agy`）** を併用する運用に対応します。

## 1. 個人環境の導入（4コマンド・クリアランス設定不要）

個人単独で使う場合、Vault 分離やクリアランスに関する設定は一切不要です。`labmemo init` は最小限の個人設定（`~/.config/labmemo/config.json`）を作成し、単一のローカル SQLite 索引だけで動作します。

```bash
uv tool install labmemo
labmemo init --language ja
labmemo project add ~/work/solubility-qsar --alias qsar --domain cheminfo
labmemo setup all --apply
```

- `labmemo project add` は対象ディレクトリに `AGENTS.md`・`DECISIONS.md`・`LOG.md` が無い場合のみ雛形を作成し、既存ファイルは上書きしません。記録はプロジェクトのディレクトリに置く lock ファイル `.record.lock` の下で書き込むため、プロジェクトが Git リポジトリの場合は `.gitignore` に加えます。
- `labmemo setup <claude|codex|agy|all>` は既定で変更内容の事前表示（dry-run）を行います。`--apply` を付けると既存設定の `.bak` 控えを作った上で hook と skill を登録します。
- `labmemo check` は空間別 SQLite 索引を差分同期し、設定と参照グラフの整合を検査します。

## 2. 研究室・研究チームの統一 Vault 構成

研究室や企業チームでは、メンバーごとに使うクライアントや個人の LLM 契約・端末が異なります。チーム全体で共有する対象は **`labmemo` 本体** と、相対パスだけで完結する **統一 Vault ディレクトリ** の 2 つだけです。学内 NFS 共有でも社内 Git リポジトリでも、同じディレクトリ構造のまま設定を変更せずに利用できます。

```text
/shared/chem-lab/               # NFS 共用フォルダでも Git クローンでも同一構造
├── .labmemo/config.json        # Vault ルートからの相対パスのみ（個人パス・秘密情報なし）
├── RULES.md                    # 研究分野・チームの共通規則（任意）
├── skills/                     # Claude / Codex / agy の 3 種へ一括同期する独自 skill 群
│   ├── qsar-split/SKILL.md
│   └── mol-standardize/SKILL.md
├── bookshelf/                  # 本棚（paper / thesis / slides / poster / document / form ＋ 任意区分）
├── knowledge/                  # プロジェクト横断の知見・ノート（*.md）
├── inbox/                      # 昇格提案の受付フォルダ（sticky 権限 03775）
├── mol-prep/                   # 共用プロジェクト（AGENTS.md, DECISIONS.md, LOG.md）
└── virtual-screen/             # 共用プロジェクト（AGENTS.md, DECISIONS.md, LOG.md）
```

| 区分 | チームで共有するか | 内容 |
|---|---|---|
| 記憶エンジン・配線 CLI | 共有する（PyPI / Git） | `labmemo`（3 受動 hook、空間別 SQLite FTS5＋参照グラフ、アトミック書込） |
| 独自 skill・Vault 記録 | 共有する（Git / NFS） | `skills/*/SKILL.md`、`RULES.md`、`bookshelf/`、`knowledge/`、`inbox/`、共用プロジェクト |
| LLM 契約・クライアント設定 | 個人ごとに分離 | Claude / Codex / `agy` のログイン・API キー・利用枠・サブエージェント起動スクリプト |
| 個人試行・ローカル SQLite | 個人ごとに分離 | 個人の試行プロジェクト（`~/work/*`）、`~/.config/labmemo/config.json`、ローカル `vault-*.sqlite` |

### 共用 Vault の初期化と 2 コマンド参加

管理者（PI やチームリーダー）が共用 Vault を 1 回初期化します（企業 NDA 案件など完全隔離が必要な場合は `--isolated` を付与）。

```bash
labmemo init --shared /shared/chem-lab --language ja
labmemo join /shared/chem-lab
labmemo --space chem-lab project add /shared/chem-lab/mol-prep
labmemo --space chem-lab project add /shared/chem-lab/virtual-screen
```

各メンバーは NFS パスまたは `git clone` 先を指定して 2 コマンドを実行するだけで参加できます。

```bash
labmemo join /shared/chem-lab --language ja
labmemo setup all --apply
```

Claude Code（`~/.claude/skills/`）・Codex CLI（`~/.agents/skills/`）・Antigravity（`~/.gemini/config/skills.json`）はいずれも `skills/<name>/SKILL.md` 形式を読み込みます。`labmemo setup` は個人設定と非隔離の共用 Vault にある独自 skill を一括リンクし、メンバーが手で作った既存 skill は保護します。複数アカウントの切り替えには `CLAUDE_CONFIG_DIR`・`CODEX_HOME`・`GEMINI_CONFIG_DIR` が利用できます。

## 3. 3 段クリアランス・権限管理・記録の 2 モード昇格

### 空間別 SQLite 分離とクリアランス境界（共用・NDA 利用時）

個人単独利用ではローカル SQLite は 1 つだけで、本節の設定は不要です。`labmemo join` 等で共用または NDA Vault を追加したときのみ、各 Vault の索引が別々のローカル SQLite ファイル（`vault-<space>-<hash>-v2.sqlite`、権限 `0600`）に自動分離され、次の 3 段クリアランスに従って参照範囲を制御します。

1. 個人セッション（`~/work/...`）：`personal` に加え、非隔離の共用 Vault（`chem-lab`）を読み取り専用で横断検索できます。`--depends "chem-lab/mol-prep:D-..."` の依存指定も可能で、`isolated` な NDA Vault の DB は開かれません。共用プロジェクトへ記録するのは、`--space chem-lab` または `chem-lab/mol-prep` の形で Vault を明示したときだけです。
2. 共用チームセッション（`/shared/chem-lab/...` または `--space chem-lab`）：`chem-lab` のみを検索・更新し、個人の未整理メモが混入しません。共用 Vault の決定 ID は分散 ID（`D-20261225-alice-9f1a`）が既定で、Git ブランチで並行して記録しても連番の取り合いが起きません。
3. 完全隔離 NDA Vault（`labmemo init --shared /nda/client-x --isolated` で作成し、各メンバーが `labmemo join /nda/client-x` で参加。隔離は参加したアカウントで有効になります）：他空間との双方向の検索・参照・`promote` を遮断し、共同研究データや顧客 NDA データの漏洩を構造的に防ぎます。

### POSIX / Git 権限と 2 モードの `labmemo promote`

権限管理には独自の序列ファイルを作らず、OS の POSIX 権限と Git の PR レビューを使います。個人領域は `0700`、フラットなチームは `02775`/`0664`、管理者承認制の研究室は正本 `02755` ＋ sticky `03775` の `inbox/` で運用できます。`labmemo init --shared` が Vault の初期権限を設定し、その後 `labmemo` は既存のファイルとディレクトリの権限を変更しません。新規のファイルとディレクトリは親ディレクトリの権限に従うため、管理者は `chmod -R g-w <project>` でプロジェクトごとに書き込みを絞れます。Vault のグループは、親ディレクトリに setgid が無ければ作成したアカウントのグループになるため、`chgrp -R <group> /shared/chem-lab` でチームのグループに変更します。

個人で検証した決定・知見・本棚資料・プロジェクトを共用 Vault へ移す際、`promote` はプロジェクト内の絶対パスを相対パスへ変換し、API キー等の秘密情報・私的ホームパス・クリアランス違反を検査します。

```bash
# モード 1（既定）：共用 Vault の inbox/ へ提案バンドルを出力（まず確認、--apply で出力）
labmemo promote solubility-qsar:D3 --to chem-lab --project virtual-screen
labmemo promote solubility-qsar:D3 --to chem-lab --project virtual-screen --apply

# 管理者が保留中の提案一覧を確認し、承認して正本へ反映
labmemo promote --to chem-lab --list
labmemo promote --to chem-lab --accept 20261225_alice_Scaffold-split_4f2a91c03b7d5e68 --apply

# モード 2（--direct）：書込権限を持つメンバーやフラットなチームで正本へ即時反映
labmemo promote solubility-qsar --to chem-lab --direct --apply
```

## 4. 正本 Markdown 書式と拡張可能な本棚

### `AGENTS.md`・`DECISIONS.md`・`LOG.md` の構成

各プロジェクトは 3 つの Markdown ファイルで構成されます（日英どちらの見出しも自動認識します）。

```markdown
# solubility-qsar — 決定

## 評価プロトコル
D3 2026-12-25 · [骨格分割での評価] テスト評価には Bemis-Murcko 骨格分割を使う · "評価は骨格分割で統一して"
  - replaces: D1
  - depends: chem-lab/mol-prep:D-20261220-bob-4c1e
  - evidence: runs/split-check/README.md 表1（random RMSE 0.48 vs scaffold RMSE 0.61 logS; 10.1021/jm9602928）
  - reopen_when: 単一骨格内の SAR 補間のみを評価する場合
  - by: alice
```

属性はインデント箇条書きで保持されるため、化学式（`DFT-D3(BJ)`）や括弧・セミコロンをそのまま記述できます。項目の続きは、字下げした行に書けます。`AGENTS.md` は `##` の見出しで読み分けます。目的（`目的`、`概要`、`Purpose`）、現状（`現状`、`State`、`Status`）、今後の作業（`今後の作業`、`課題`、`Open work`、`To-do`）、制約（`制約`、`Constraints`、`Rules`）です。最初の見出しのダッシュより後ろ（`# mol-prep — SMILES の標準化と脱塩`）は、参照の行に表示する説明になります。`LOG.md` の項目は `## <日付>` の見出しで始まり、次の見出しで終わります。コードブロックの中の見出しは本文として扱います。置き換えた旧決定は `log/decisions_replaced.md` へ移動し、前提が失効した決定には `check-premise` が付きます。`〔保留〕`（`[Pending]`）を付けた決定は保留として扱い、有効な決定の一覧に含めず、置き換えも行いません。`LOG.md` の incident に記録する `対象:`（`On:`）はプロジェクト相対パス（`scripts/featurize.py`）で保存されるため、別メンバーの環境でも同じファイルを編集・実行する直前に指示が出ます。

### 本棚の既定 6 区分と任意のカスタム区分追加

`labmemo record shelf` は次の既定 6 区分を備えるほか、`--type <任意の区分名>`（英小文字・数字・ハイフン・アンダースコア）を渡すだけで新しい区分を自由に追加できます。

| 区分 | 想定する資料 |
|---|---|
| `paper` | 学術論文・プレプリント |
| `thesis` | 博論・修論・卒論（学位論文） |
| `slides` | 学会発表・講演・進捗報告のスライド |
| `poster` | 学会ポスター（A0 `.pptx`・`.pdf` 等） |
| `document` | レポート・ゼミ資料・短めの報告書 |
| `form` | 事務資料・各種申請書・奨学金や研究費（科研費・学振等）の申請書・実験 SOP・機器マニュアル |
| `<任意の区分>` | `--type grant`・`--type protocol`・`--type patent` など任意の区分名（`config.json` の `"shelf_types"` への記載も可） |

```bash
labmemo record shelf ~/talks/qsar-seminar.pptx --type slides --title "QSAR分割ゼミ発表" --summary "スライド4で骨格リークを比較"
labmemo record shelf ~/posters/icbbs-a0.pptx --type poster --title "ICBBS学会ポスター"
labmemo record shelf ~/grants/jsps-dc2.docx --type grant --title "学振DC2申請書"
labmemo --space chem-lab record shelf /nas/theses/smith-phd-2026.pdf --type thesis --title "Smith博論" --external-only
labmemo search "骨格リーク" -k shelf
```

登録時に標準ライブラリだけで `.pptx`（スライド番号と発表ノート）・`.docx`・`.xlsx`（シート名とセル）・`.html`・`.md` の本文を `.pages/<stem>.txt` へ自動抽出します（`pypdf` 導入時は `.pdf` も抽出）。Git で Vault を共有する場合、`--external-only` を付けると重い PDF や PPTX 原本を NAS 等に置いたまま、軽量な `SUMMARY.md` と抽出テキストだけをリポジトリで共有できます。

### 場面別規則（`scenes.tsv`）

6 列の `scenes.tsv`（`場面名`・`prompt正規表現`・`コマンド正規表現`・`対象glob`・`対象範囲`・`規則ファイル.md#節名`）を置くと、該当する作業に入った時点で、最後の列が指す節（`#節名` を省いた場合は `## 必須`／`## Required` の節）を hook が提示します（見本は [../examples/RULES.md](../examples/RULES.md) と [../examples/config.example.json](../examples/config.example.json)）。

## 5. 定期保守と安全な解除手順

`labmemo check --tidy` を実行すると、前月以前の `LOG.md` 項目の `log/YYYY-MM.md` への月次移動、8 KB を超えた `AGENTS.md` の古い未参照 `現状` 行の移動、本棚に追加された資料の本文抽出、7 日以上未参照のローカル SQLite ファイルの掃除を一括で行います。

個人や共用 Vault の Markdown 記録を一切消さずに、クライアントの hook 登録と `labmemo` 管理下の skill リンクだけを解除するには次を実行します。

```bash
labmemo setup all --uninstall --apply
uv tool uninstall labmemo
```

解除の後も、`labmemo` のディレクトリが 2 つ残ります。索引した記録の写しであるローカルの索引ファイル（`LABMEMO_CACHE_DIR`、または一時ディレクトリの `labmemo-<uid>`）と、セッションの状態ファイル（`~/.local/state/labmemo`）です。写しも消す場合は、この 2 つを削除します。
