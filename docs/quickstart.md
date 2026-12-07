# Quick start

English | [日本語](quickstart.ja.md)

In about five minutes, these five steps set up a sample project, show what the agent receives and record a first decision. In the outputs below, `~` stands for your home directory.

**1. Installation.** [uv](https://docs.astral.sh/uv/) installs `memo-cross` in an isolated environment and downloads Python if needed.

```bash
uv tool install git+https://github.com/t-0hmura/memo-cross
memo-cross init                      # writes ~/.config/memo-cross/config.json
```

Without uv, clone the repository and install it in a virtual environment:

```bash
git clone https://github.com/t-0hmura/memo-cross && cd memo-cross
python3 -m venv "$HOME/.venvs/memo-cross"
"$HOME/.venvs/memo-cross/bin/python" -m pip install .
source "$HOME/.venvs/memo-cross/bin/activate"
memo-cross init
```

**2. Sample project.** A project is a directory with three Markdown files: `AGENTS.md`, `DECISIONS.md` and `LOG.md`. `AGENTS.md` is the project track, with the purpose, state, to-dos and constraints.

```bash
mkdir -p ~/work/petase-path && cd ~/work/petase-path
cat > AGENTS.md <<'EOF'
# petase-path — Project track

## Purpose
Find the reaction path of PETase with an MLIP (TS and IRC) and compute the barrier with DFT single points.

## State
- 2026-11-26: The MLIP scan gave three TS candidates.

## To-do
1. Confirm each TS candidate with IRC.

## Constraints
S1 Use the frozen-atom list of the cluster model in every calculation.
EOF
printf '# petase-path — Decisions\n\n## Decisions\n' > DECISIONS.md
printf '# petase-path — Log\n' > LOG.md
```

Register the project in `config.json` and verify the setup. The command below replaces the file that `memo-cross init` wrote.

```bash
cat > ~/.config/memo-cross/config.json <<'EOF'
{
  "store": "~/.memo-cross",
  "hook": {"mode": "layers"},
  "record": {"confirm_similar": true},
  "sources": [
    {"type": "project", "name": "petase-path", "root": "~/work/petase-path"}
  ]
}
EOF
memo-cross check
```

```text
config ~/.config/memo-cross/config.json: 1 projects, 4 records
no problems
```

For an existing project directory, `memo-cross add DIR` does this in one step: it registers the directory in `sources` and creates `DECISIONS.md` and `LOG.md` with starter headings if missing.

**3. Preview of what the agent receives.** Use `--dry-run` to print what the hook adds to a prompt without needing a client:

```bash
memo-cross hook claude --dry-run --prompt "Let's continue the TS search in petase-path." --cwd ~
```

```text
## UserPromptSubmit (582 characters, limit 9500)
memo-cross: state of project petase-path (~/work/petase-path/AGENTS.md) · updated 2026-12-05
If a record, the files or code, a decision and a constraint disagree, report it.
# petase-path — Project track

## Purpose
Find the reaction path of PETase with an MLIP (TS and IRC) and compute the barrier with DFT single points.
…
```

**4. First decision.** Pass the project name, the decision and your own words, then search for it:

```bash
memo-cross record decide petase-path "Use ωB97M-V/def2-TZVPD for the barrier" "Use ωB97M-V/def2-TZVPD single points for the barrier."
memo-cross search "def2-TZVPD"
```

```text
Current decisions under ## Decisions: none
Added to DECISIONS.md (~/work/petase-path/DECISIONS.md):
D1 2026-12-05 · Use ωB97M-V/def2-TZVPD for the barrier · "Use ωB97M-V/def2-TZVPD single points for the barrier."

petase-path:D1  [decision/active] Decisions
    Use ωB97M-V/def2-TZVPD for the barrier · "Use ωB97M-V/def2-TZVPD single points for the barrier."
    ~/work/petase-path/DECISIONS.md:4  (matched: def2-tzvpd)
total: 1
```

**5. Agent connection.** Preview the changes first, then run with `--apply` to install the hooks and the skill. For Codex or agy, use `codex` or `agy` instead of `claude`.

```bash
memo-cross setup claude
memo-cross setup claude --apply
```

Alternatively, install the plugin, which bundles the same hooks and skill. The command below is for Claude Code 2.1.275 or later. For earlier versions and for Codex, see [setup.md](setup.md#plugin).

```text
/plugin install memo-cross --marketplace t-0hmura/memo-cross
```

Restart your client. Mention the project name in your prompts and work as usual. When you make a decision, the agent records it.

See [setup.md](setup.md) for configuration keys, manual hook setup and daily maintenance.
