# labmemo — Shared memory for AI agents across research projects

[![License](https://img.shields.io/github/license/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/blob/main/LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/labmemo)](https://github.com/t-0hmura/labmemo/releases/latest)

English | [日本語](https://github.com/t-0hmura/labmemo/blob/main/README.ja.md)

**labmemo** lets **AI agents** record **decisions, rules and know-how** and recall them **across research projects**. An agent working on one project can look up what was previously decided, tried or read in another.

For running research projects autonomously, labmemo provides:

- Project records: the state, next steps and constraints (`AGENTS.md`), decisions with the user's words (`DECISIONS.md`), and the history of the work and its failures (`LOG.md`), indexed as they are in Markdown
- Shared rules and skills: rules for all projects or for one field, and work procedures; right before a tool call, a hook shows only those that apply to it
- Rules from past failures: the rule recorded with a past incident, shown when the agent writes or runs a file the rule is for or a file in a directory it is for and right after a tool call fails
- Bookshelf: papers, literature and other documents, stored with a summary and notes on how they bear on each project
- Knowledge: findings and notes shared across projects
- Recall: at the start of work and after a compaction, a hook adds the project's state and the user's own words to the session

labmemo includes a CLI, a skill, and hooks for Claude Code, Codex, and agy. It runs on Linux and macOS with Python 3.11 or later, using only the standard library.

<img src="https://raw.githubusercontent.com/t-0hmura/labmemo/main/docs/figures/overview.svg" alt="You prompt the agent, and the agent asks you questions. The agent uses labmemo record for project decisions, rejections, log entries and incidents, and labmemo note for know-how and rule proposals in shared records. The index combines project files with shared rules, skills, a bookshelf of papers and other documents, and knowledge files. Hooks add project status at the start of work, one-line references when a record is mentioned, task rules before a tool call, and project status, rules and saved messages after compaction. The agent uses recall, search and read to look up other records." width="830">


## Examples

When a prompt mentions another project or a paper, a hook gives the agent a one-line reference to its record.

> Match the protonation states to petase-md. Is the MACE paper (arXiv 2206.07697) worth reading for this?

```text
labmemo: references (read the path before relying on one)
- project petase-md · Run MD of PETase with a bound PET fragment. · named in the message, not the project in work; its status file ~/work/petase-md/AGENTS.md · 2026-11-22
- on the bookshelf Batatia_et_al_2022_mace · MACE: Higher Order Equivariant Message Passing Neural Networks for Fas · ~/papers/mlip/Batatia_et_al_2022_mace/ABSTRACT.md · 2026-11-22
```

---

When you make a decision, the agent records it in `DECISIONS.md` by default, preserving your exact words. labmemo also shows active decisions on the same topic and matching decisions from other projects.

> Use ωB97M-V/def2-TZVPD single points for the barrier.

```text
Current decisions under ## Path (2; use --replaces D<n> to replace one):
  D2 2026-11-24 · Check each TS with IRC before reporting · "IRC every TS"
  D1 2026-11-20 · Start the path from a petase-md snapshot · "start from the MD"
Added to DECISIONS.md (~/work/petase-path/DECISIONS.md):
D3 2026-11-28 · Use ωB97M-V/def2-TZVPD for the barrier · "Use ωB97M-V/def2-TZVPD single points for the barrier."
Active decisions of other projects on the same subject (matched by words):
mlip-bench D1 ~/work/mlip-bench/DECISIONS.md:4 Use ωB97M-V/def2-TZVPD for the reference · "the level of the training data"
```

A decision can also carry its evidence, its scope and the condition for reconsidering it. With `--scope barrier`, labmemo first shows the active decisions of that scope and stops before writing, so that the agent notices a conflict. When new evidence speaks against a decision, `record challenge` marks it as challenged, and no other decision can rest on it until you decide.

## Installation

```bash
uv tool install labmemo        # or pipx install labmemo, or pip install labmemo
labmemo init
```

Next, connect the hooks and skill to your client. Follow the six-step guide in [docs/quickstart.md](https://github.com/t-0hmura/labmemo/blob/main/docs/quickstart.md), see [docs/setup.md](https://github.com/t-0hmura/labmemo/blob/main/docs/setup.md) for plugin and manual setup, or ask your AI agent to "install https://github.com/t-0hmura/labmemo".

After registering a project, run `labmemo check` to verify the setup. Set `"write_project_files": false` to save new decisions and incidents in shared records.

These instructions apply to labmemo 0.1.0. Check your version with `labmemo --version`.


## Usage

Restart your client, name the project in a prompt, and work as usual. Hooks automatically give the agent the project status when work starts, applicable task rules right before a tool call, and your earlier prompts after compaction.

See [docs/quickstart.md](https://github.com/t-0hmura/labmemo/blob/main/docs/quickstart.md) for a sample project walkthrough, [docs/migrate.md](https://github.com/t-0hmura/labmemo/blob/main/docs/migrate.md) for migrating existing projects, and [docs/reference.md](https://github.com/t-0hmura/labmemo/blob/main/docs/reference.md) for all hooks and commands.


## License

labmemo is distributed under the Apache License 2.0. It includes code based on [projectmem](https://github.com/riponcm/projectmem) (MIT License). See [LICENSE](https://github.com/t-0hmura/labmemo/blob/main/LICENSE) and [NOTICE](https://github.com/t-0hmura/labmemo/blob/main/NOTICE) for details.


## Help

Please post questions, bug reports, or feature requests in [Issues](https://github.com/t-0hmura/labmemo/issues).
