# Quick start

English | [日本語](quickstart.ja.md)

After these six steps, your agent will read your project's state before answering, record the decisions you make, and read the rules from past failures before editing or running the affected files again. In the outputs below, `~` stands for your home directory.

## 1. Installation

Install `labmemo` and initialize its configuration. [uv](https://docs.astral.sh/uv/) installs the tool in an isolated environment and downloads Python if needed; `pipx install labmemo` and `pip install labmemo` also work.

```bash
uv tool install labmemo
labmemo init
```

```text
labmemo: wrote ~/.config/labmemo/config.json (store ~/.labmemo)
```

Pass `--language ja` to `labmemo init` for Japanese records, output, and help. The hook commands written in step 4 use the absolute path to this installation, so your client needs no virtual environment of its own.

## 2. Your project

A project is a directory with three Markdown files: `AGENTS.md` (purpose, current state, to-dos, and constraints), `DECISIONS.md` (decisions), and `LOG.md` (events and incidents). `labmemo add` registers the directory and creates any missing files with their default headings.

```bash
cd ~/work/solubility-qsar             # mkdir -p it first for a new project
labmemo add .
```

```text
labmemo: registered ~/work/solubility-qsar as solubility-qsar in ~/.config/labmemo/config.json
labmemo: wrote ~/work/solubility-qsar/DECISIONS.md
labmemo: wrote ~/work/solubility-qsar/LOG.md
labmemo: wrote ~/work/solubility-qsar/AGENTS.md
```

By default, the project takes the directory's name; use `--name NAME` to set a custom one (required if the directory name contains spaces). Add a line or two under each heading in `AGENTS.md`, phrased as you would explain it to a colleague:

```markdown
# solubility-qsar

## Purpose

Predict aqueous solubility (logS) from standardized molecular structures.

## State

- Trained the ECFP4 Random Forest baseline (RMSE 0.74 logS units).

## To-do

1. Compare a D-MPNN model on the same scaffold split.

## Constraints

S1 Never fit feature scalers or select features on the test fold.
```

The hook reads these four headings by name, and each line under `Constraints` starting with `S` and a number becomes an individual record. Run `labmemo check` to verify your configuration:

```bash
labmemo check
```

```text
config ~/.config/labmemo/config.json: 1 projects, 4 records
hook: no record yet (it is written the next time a client runs it)
no problems
```

## 3. The context the agent receives

Use `--dry-run` to preview what the hook adds to a prompt without running a client:

```bash
labmemo hook claude --dry-run --prompt "Where did we leave the baseline in solubility-qsar?" --cwd ~
```

```text
Hook output: 783 characters total

## UserPromptSubmit (783 characters, limit 9500)
labmemo: state of project solubility-qsar (~/work/solubility-qsar/AGENTS.md) · updated 2026-12-24
If a record, the files or code, a decision and a constraint disagree, report it.
Never put record numbers or labels of runs (D3, run2) in slides, reports or anything handed to others. In a reply, write the content; only when the number is needed, add it after: "scaffold split for evaluation (D3)".
# solubility-qsar

## Purpose

Predict aqueous solubility (logS) from standardized molecular structures.

## State
- Trained the ECFP4 Random Forest baseline (RMSE 0.74 logS units).

## To-do

1. Compare a D-MPNN model on the same scaffold split.

## Constraints

S1 Never fit feature scalers or select features on the test fold.

## Matched projects
- solubility-qsar
```

The command above sets the working directory for the preview to your home directory. Inside the project directory, Claude Code reads `AGENTS.md` on its own, so instead of repeating the full state, the hook outputs a single line referencing the file and how to look up decisions. The hook injects the state when work moves to another project or a prompt names one.

## 4. The agent's connection

`setup` previews the changes for your client and shows the command to apply them. Replace `claude` with `codex` or `agy` for those clients.

```bash
labmemo setup claude
```

```text
Install the labmemo skill in ~/.claude/skills/labmemo
Set up hook entries in ~/.claude/settings.json
No changes applied. To apply them, run labmemo setup claude --apply
```

```bash
labmemo setup claude --apply
```

For Claude Code, you can install the same hooks and skill as a plugin instead; see [setup.md](setup.md#plugin) for both plugin and manual setup.

Restart your client and ask it to summarize what it received:

```text
Summarize the state and the constraints of solubility-qsar from what labmemo gave you.
```

If the answer mentions the ECFP4 baseline and keeping the test fold out of feature scaling and selection, the project is registered and the agent has read its state. Step 3 previews what the hook itself adds. From here on, work as usual and mention the project by name in your prompts.

## 5. A recorded decision

Tell the agent what you decided in your own words, and it will record it for you. Under the hood, it runs `labmemo record decide` with the project, the decision, and your exact words—which you can then query with `labmemo search`:

```bash
labmemo record decide solubility-qsar "Use Bemis-Murcko scaffold split for evaluation" "Use Murcko scaffold split for evaluation."
```

```text
Current decisions under ## Decisions: none
Added to DECISIONS.md (~/work/solubility-qsar/DECISIONS.md):
D1 2026-12-24 · Use Bemis-Murcko scaffold split for evaluation · "Use Murcko scaffold split for evaluation."
```

```bash
labmemo search "scaffold"
```

```text
solubility-qsar:D1  [decision/active] Decisions
    Use Bemis-Murcko scaffold split for evaluation · "Use Murcko scaffold split for evaluation."
    ~/work/solubility-qsar/DECISIONS.md:4  (matched: scaffold)
solubility-qsar:track:To-do  [todo/active] To-do
    1. Compare a D-MPNN model on the same scaffold split.
    ~/work/solubility-qsar/AGENTS.md:11  (matched: scaffold)
total: 2
```

Records are stored in one of two places, depending on the command. The command reports where it wrote the record:

| Record | Command | Location |
|---|---|---|
| Project decisions, log entries, and completed to-dos | `record` | `DECISIONS.md` or `LOG.md`. The command moves completed to-dos from the project status file (`AGENTS.md`). |
| Cross-project know-how, rule proposals, or notes | `note` | Shared records (`~/.labmemo`), one file per record |

Rules proposed with `note rule` start as candidates until you approve them with `labmemo review ID active`; all other notes are active immediately. See [records.md](records.md) for all record types and formats.

## 6. A rule from a failure

When something goes wrong, record the incident with the affected file and a one-sentence rule that would have prevented it:

```bash
labmemo record incident solubility-qsar "Test featurization overwrote the training scaler" \
  "Problem: featurize.py ran with --fit on test.smi and overwrote scaler.json." \
  --on ~/work/solubility-qsar/featurize.py \
  --rule "Do not pass --fit on validation or test data; pass --scaler scaler.json" \
  --affects none "one script"
```

```text
Added an entry to LOG.md (~/work/solubility-qsar/LOG.md):
## 2026-12-24 incident: Test featurization overwrote the training scaler
- Problem: featurize.py ran with --fit on test.smi and overwrote scaler.json.
- Rule: Do not pass --fit on validation or test data; pass --scaler scaler.json
- On: ~/work/solubility-qsar/featurize.py
- Affects: none (one script)
```

From now on, the first call in a conversation that edits or runs that file is held, and the agent makes it again after reading this rule:

```text
labmemo: this call has not run yet. Read the rules below, change the call where they apply, and make it again (the next call goes through).

labmemo: rules for this file or directory (from past incidents)
- Do not pass --fit on validation or test data; pass --scaler scaler.json (~/work/solubility-qsar/featurize.py · solubility-qsar:log:2026-12-24:057514)
```

Use `labmemo precheck PATH` to list the rules and recorded attempts and incidents for a file or directory on demand:

```bash
labmemo precheck ~/work/solubility-qsar/featurize.py
```

```text
~/work/solubility-qsar/featurize.py
  2026-12-24 rule: Do not pass --fit on validation or test data; pass --scaler scaler.json · solubility-qsar:log:2026-12-24:057514
  2026-12-24 incident: Test featurization overwrote the training scaler · solubility-qsar:log:2026-12-24:057514
```

Passing `--error "part of the error output"` also shows the rule in Claude Code when a tool call fails with matching text, regardless of the file.

Task rules pair triggers (prompt keywords, commands, or file patterns) with a file whose `Required rules` section holds the rules. For example, set `"operation": "^Bash .*(train|evaluate)\\.py"` in a `"scenes"` entry and point its `"rules"` to the `Evaluation` section of [examples/RULES.md](../examples/RULES.md). With `"step": "hold"`, the first `python evaluate.py` waits until the agent has read these rules; without it, they reach the agent together with the result of that call.

```text
labmemo: rules for evaluate work, instructions only (full text in the "Required rules" section of ~/work/solubility-qsar/RULES.md under "Evaluation")
evaluate:1 use the Murcko scaffold split file for training and evaluation.
evaluate:2 pass only salt-stripped canonical SMILES.
```

For featurization or release scripts, `"step": "stop:each:\\bpytest\\b"` requires `pytest` before each run. See [reference.md](reference.md#task-rules-and-shared-rules) for step behavior and syntax.

## Next pages

- [setup.md](setup.md): Configuration keys, personal and shared lab spaces, manual hook setup for each client, and the daily `nightly` job.
- [records.md](records.md): Formats for decisions, rules, incidents, and notes, and how agents should write them.
- [reference.md](reference.md): Full command reference, starting with the commands you run directly.
- [migrate.md](migrate.md): Migrating existing projects into labmemo.
