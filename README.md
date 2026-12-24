# labmemo — Shared memory for AI agents across research projects

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/blob/main/LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest)

English | [日本語](https://github.com/t-0hmura/labmemo/blob/main/README.ja.md)

**labmemo** lets **AI agents** record **decisions, rules and know-how** and recall them **across research projects**. An agent working on one project can look up what was previously decided, tried or read in another.

For running research projects autonomously, labmemo provides:

- Project records: the state, next steps and constraints (`AGENTS.md`), decisions with the user's words (`DECISIONS.md`), and the history of the work and its failures (`LOG.md`), indexed as they are in Markdown
- Shared rules and skills: rules for all projects or for one field, and work procedures; a hook gives the agent only those that apply to its tool call, and holds the operations you choose until the agent has read them
- Rules from past failures: the first time the agent writes or runs a file with a rule from a past incident, the call waits until the agent has read the rule; rules for a directory come with the call, and rules for an error right after a call fails
- Bookshelf: papers, literature and other documents, stored with a summary and notes on how they bear on each project
- Knowledge: findings and notes shared across projects, with personal and shared lab spaces kept separate
- Recall: at the start of work and after a compaction, a hook adds the project's state and the user's own words to the session

labmemo includes a CLI, a skill, and hooks for Claude Code, Codex, and agy. It runs on Linux and macOS with Python 3.11 or later, using only the standard library.

<img src="https://raw.githubusercontent.com/t-0hmura/labmemo/main/docs/figures/overview.svg" alt="You prompt the agent, and the agent asks you questions. The agent uses labmemo record for project decisions, rejections, log entries and incidents, and labmemo note for know-how and rule proposals in shared records. The index combines project files with shared rules, skills, a bookshelf of papers and other documents, and knowledge files. Hooks add project status at the start of work, one-line references when a record is mentioned, task rules at a tool call, and project status and saved messages after compaction. The agent uses recall, search and read to look up other records." width="830">


## Examples

When a prompt mentions another project or a paper, a hook gives the agent a one-line reference to its record.

> Match duplicate-SMILES aggregation to mol-prep, and check the split setup in the D-MPNN paper (arXiv 1904.01561).

```text
labmemo: references (read the path before relying on one)
- project mol-prep · Standardize SMILES, strip salts, and merge duplicates. · named in the message, not the project in work; its status file ~/work/mol-prep/AGENTS.md · 2026-12-24
- on the bookshelf Yang_et_al_2019_dmpnn · Yang K 2019 Analyzing Learned Molecular Representations for Property P · ~/papers/cheminfo/Yang_et_al_2019_dmpnn/ABSTRACT.md · 2026-12-24
```

---

When you make a decision, the agent records it in `DECISIONS.md` by default, preserving your exact words. labmemo also shows active decisions on the same topic and matching decisions from other projects.

> Use Bemis-Murcko scaffold split rather than random split for evaluation.

```text
Current decisions under ## Evaluation (2; use --replaces D<n> to replace one):
  D2 2026-11-24 · Use 2048-bit radius-2 Morgan fingerprints (ECFP4) for the baseline · "2048-bit ECFP4 for the baseline"
  D1 2026-11-20 · Use standardized SMILES from mol-prep (~/work/mol-prep/data/clean_v1.parquet) · "match preprocessing to mol-prep"
Added to DECISIONS.md (~/work/solubility-qsar/DECISIONS.md):
D3 2026-12-24 · Use Bemis-Murcko scaffold split for evaluation · "Use Bemis-Murcko scaffold split rather than random split for evaluation."
Active decisions of other projects on the same subject (matched by words):
virtual-screen D1 ~/work/virtual-screen/DECISIONS.md:4 Select models by RMSE on a Bemis-Murcko scaffold split · "rank models by scaffold-split RMSE"
```

A decision can also carry its evidence and the condition for reconsidering it. When new evidence speaks against a decision, `record challenge` marks it as challenged: every later lookup says so, and no other decision can rest on it until you decide.

## Installation

```bash
uv tool install labmemo        # or pipx install labmemo, or pip install labmemo
labmemo init
```

Next, connect the hooks and skill to your client. Follow the six-step guide in [docs/quickstart.md](https://github.com/t-0hmura/labmemo/blob/main/docs/quickstart.md), see [docs/setup.md](https://github.com/t-0hmura/labmemo/blob/main/docs/setup.md) for plugin, manual, and shared-space setup, or ask your AI agent to "install https://github.com/t-0hmura/labmemo".

After registering a project, run `labmemo check` to verify the setup. Set `"write_project_files": false` to save new decisions and incidents in shared records.

These instructions apply to labmemo 0.1.2. Check your version with `labmemo --version`.


## Usage

Restart your client, name the project in a prompt, and work as usual. Hooks automatically give the agent the project status when work starts, the task rules that apply to a tool call, and your earlier prompts after compaction.

See [docs/quickstart.md](https://github.com/t-0hmura/labmemo/blob/main/docs/quickstart.md) for a sample project walkthrough, [docs/migrate.md](https://github.com/t-0hmura/labmemo/blob/main/docs/migrate.md) for migrating existing projects, and [docs/reference.md](https://github.com/t-0hmura/labmemo/blob/main/docs/reference.md) for all hooks and commands. Design principles, architecture, and trust boundaries are documented in [docs/PRODUCT.md](https://github.com/t-0hmura/labmemo/blob/main/docs/PRODUCT.md), [docs/DESIGN.md](https://github.com/t-0hmura/labmemo/blob/main/docs/DESIGN.md), and [docs/SECURITY.md](https://github.com/t-0hmura/labmemo/blob/main/docs/SECURITY.md).


## License

labmemo is distributed under the Apache License 2.0. It includes code based on [projectmem](https://github.com/riponcm/projectmem) (MIT License). See [LICENSE](https://github.com/t-0hmura/labmemo/blob/main/LICENSE) and [NOTICE](https://github.com/t-0hmura/labmemo/blob/main/NOTICE) for details.


## Help

Please post questions, bug reports, or feature requests in [Issues](https://github.com/t-0hmura/labmemo/issues).
