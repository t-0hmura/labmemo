# クイックスタート

[English](quickstart.md) | 日本語

次の5つの手順は、約5分で実行できます。見本のプロジェクトを1つ用意し、エージェントに渡る内容を確認して、最初の決定を記録します。以下の出力では、ホームディレクトリを `~` と表記しています。

**1. インストール。** [uv](https://docs.astral.sh/uv/)は、コマンドを専用の環境にインストールし、対応するPythonが無ければ取得します。

```bash
uv tool install git+https://github.com/t-0hmura/research-mem
research-mem init                      # ~/.config/research-mem/config.json を書く
```

uvを使わない場合は、リポジトリをcloneし、research-memを仮想環境にインストールします。

```bash
git clone https://github.com/t-0hmura/research-mem && cd research-mem
python3 -m venv "$HOME/.venvs/research-mem"
"$HOME/.venvs/research-mem/bin/python" -m pip install .
source "$HOME/.venvs/research-mem/bin/activate"
research-mem init
```

**2. 見本のプロジェクト。** プロジェクトは、`AGENTS.md`・`DECISIONS.md`・`LOG.md` の3つのMarkdownファイルを持つディレクトリです。`AGENTS.md` はプロジェクトのtrackで、目的、現状、今後の作業、守るべき制約を記載します。

```bash
mkdir -p ~/work/petase-path && cd ~/work/petase-path
cat > AGENTS.md <<'EOF'
# petase-path — PETase の反応経路

## 目的と結論
PETase の反応経路を MLIP で求め（TS・IRC）、障壁を DFT の一点計算で出す。

## 現状
- 2026-11-26：MLIP の scan で TS の候補が 3 つ得られた。

## 今後の作業
1. TS の候補をそれぞれ IRC で確認する。

## 本 project 固有の制約
S1 cluster model の固定原子の一覧を全部の計算で使う。
EOF
printf '# petase-path — 決定\n\n## 決定\n' > DECISIONS.md
printf '# petase-path — LOG\n' > LOG.md
```

プロジェクトを `config.json` に登録し、設定を確認します。次のコマンドは、`research-mem init` が作成したファイルを置き換えます。`"language": "ja"` を指定すると、見出しと出力が日本語になります。

```bash
cat > ~/.config/research-mem/config.json <<'EOF'
{
  "store": "~/.research-mem",
  "language": "ja",
  "record": {"confirm_similar": true},
  "sources": [
    {"type": "project", "name": "petase-path", "root": "~/work/petase-path"}
  ]
}
EOF
research-mem check
```

```text
設定 ~/.config/research-mem/config.json：project 1 件、記録 4 件
問題なし
```

既存のディレクトリは、`research-mem add DIR` を1回実行すれば登録できます。このコマンドは、`sources` に1行を追加し、`DECISIONS.md` と `LOG.md` が無ければ見出しだけのファイルを作成します。

**3. エージェントに渡る内容の確認。** `--dry-run` を指定すると、clientを使わずに、hookがpromptに追加する内容を表示します。

```bash
research-mem hook claude --dry-run --prompt "petase-path の TS 探索を続けよう。" --cwd ~
```

```text
## UserPromptSubmit（402 字、上限 9500）
research-mem：project petase-path の状態（~/work/petase-path/AGENTS.md） · 更新 2026-12-05
記録と file・code、決定、制約の食い違いは報告が必要
# petase-path — PETase の反応経路

## 目的と結論
PETase の反応経路を MLIP で求め（TS・IRC）、障壁を DFT の一点計算で出す。
…
```

**4. 最初の決定。** プロジェクト名の次の引数に決定、その次にユーザーの言葉を指定し、記録した決定を検索します。

```bash
research-mem record decide petase-path "障壁は ωB97M-V/def2-TZVPD の一点計算で出す" "障壁は ωB97M-V/def2-TZVPD の一点計算で出して。"
research-mem search "def2-TZVPD"
```

```text
同じ話題（## 決定）の今の決定：無し
DECISIONS.md に足した行（~/work/petase-path/DECISIONS.md）：
D1 2026-12-05 · 障壁は ωB97M-V/def2-TZVPD の一点計算で出す · 「障壁は ωB97M-V/def2-TZVPD の一点計算で出して。」

petase-path:D1  [decision/active] 決定
    障壁は ωB97M-V/def2-TZVPD の一点計算で出す · 「障壁は ωB97M-V/def2-TZVPD の一点計算で出して。」
    ~/work/petase-path/DECISIONS.md:4  (一致した語：def2-tzvpd)
件数：1
```

**5. エージェントの接続。** 1つ目のコマンドは変更内容を表示します。`--apply` を付けると、hookとskillをインストールします。Codexとagyでは、`claude` をそれぞれ `codex`、`agy` に置き換えます。

```bash
research-mem setup claude
research-mem setup claude --apply
```

この手順の代わりに、プラグインをインストールすることもできます。プラグインには同じhookとskillが含まれます。次のコマンドはClaude Code 2.1.275以降向けです。それより前の版とCodexのコマンドは[setup.ja.md](setup.ja.md#プラグイン)に記載しています。

```text
/plugin install research-mem --marketplace t-0hmura/research-mem
```

clientを再起動します。以後は、promptにプロジェクト名を含めて、いつもどおり作業します。何かを決めると、エージェントが記録します。

設定キー、hookの手動設定方法、毎日の点検については、[setup.ja.md](setup.ja.md)で説明しています。
