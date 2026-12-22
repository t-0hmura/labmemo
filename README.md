# research-mem — Shared memory for AI agents across research projects

[![License](https://img.shields.io/github/license/t-0hmura/research-mem)](https://github.com/t-0hmura/research-mem/blob/main/LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/research-mem)](https://github.com/t-0hmura/research-mem/releases/latest)

English | [日本語](https://github.com/t-0hmura/research-mem/blob/main/README.ja.md)

**research-mem** lets **AI agents** record **decisions, rules and know-how** and recall them **across research projects**. An agent working on one project can look up what was previously decided, tried or read in another.

For running research projects autonomously, research-mem provides:

- Project records: the state, next steps and constraints (`AGENTS.md`), decisions with the user's words (`DECISIONS.md`), and the history of the work and its failures (`LOG.md`), indexed as they are in Markdown
- Shared rules and skills: rules for all projects or for one field, and work procedures; right before a tool call, a hook shows only those that apply to it
- Rules from past failures: the rule recorded with a past incident, shown when the agent writes or runs a file the rule is for or a file in a directory it is for and right after a tool call fails
- Bookshelf: papers, literature and other documents, stored with a summary and notes on how they bear on each project
- Knowledge: findings and notes shared across projects
- Recall: at the start of work and after a compaction, a hook adds the project's state and the user's own words to the session

research-mem includes a CLI, a skill, and hooks for Claude Code, Codex, and agy. It runs on Linux and macOS with Python 3.11 or later, using only the standard library.

Two terms appear in configuration and output: a project's *track* is its `AGENTS.md`, and a *harness* is an existing multi-project workspace (see [docs/migrate.md](https://github.com/t-0hmura/research-mem/blob/main/docs/migrate.md) to migrate one).

<img src="https://raw.githubusercontent.com/t-0hmura/research-mem/main/docs/figures/overview.svg" alt="You prompt the agent, and the agent asks you questions. A: the agent records decisions, rejections, log entries and incidents with research-mem record, and know-how and rule proposals with research-mem note. AGENTS.md holds project state, to-dos and constraints; DECISIONS.md holds decisions (with your exact words) and rejections; LOG.md holds the work log, incidents and finished to-dos; and the store holds know-how, rule proposals and notes. Every project has its own set of these files. A cross-project index combines them with shared resources: global or domain rules, skills with procedures, a bookshelf of papers and PDFs, and knowledge files with facts and notes. B: during a session, the hooks add project state at project start, one-line references when a record is mentioned, task rules before a tool call, and the state, rules and your verbatim prompts again after compaction. The agent runs recall, search and read for the rest." width="830">


## Examples

When a prompt mentions another project or a paper, a hook gives the agent a one-line reference to its record.

> Match the protonation states to petase-md. Is the MACE paper (arXiv 2206.07697) worth reading for this?

```text
research-mem: references (read the path before relying on one)
- project petase-md · Run MD of PETase with a bound PET fragment. · named in the message, not the project in work; its track ~/work/petase-md/AGENTS.md · 2026-11-22
- paper on the shelf Batatia_et_al_2022_mace · MACE: Higher Order Equivariant Message Passing Neural Networks for Fas · ~/papers/mlip/Batatia_et_al_2022_mace/ABSTRACT.md · 2026-11-22
```

---

When you make a decision, the agent records it in `DECISIONS.md` by default, preserving your exact words. research-mem also shows active decisions on the same topic and matching decisions from other projects.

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


## Installation

```bash
uv tool install research-mem        # or pipx install research-mem, or pip install research-mem
research-mem init
```

Next, connect the hooks and skill to your client: follow the six-step guide in [docs/quickstart.md](https://github.com/t-0hmura/research-mem/blob/main/docs/quickstart.md), see [docs/setup.md](https://github.com/t-0hmura/research-mem/blob/main/docs/setup.md) for plugin and manual setup, or ask your AI agent to "install https://github.com/t-0hmura/research-mem".

After registering a project, run `research-mem check` to verify the setup. Set `"write_project_files": false` to save new decisions and incidents in the store instead of project files.

These instructions apply to [0.3.0](https://github.com/t-0hmura/research-mem/blob/main/docs/reference.md#changes-in-030) (check your version with `research-mem --version`).


## Usage

Restart your client, name the project in a prompt, and work as usual. Hooks automatically give the agent the project's state when work starts, applicable rules right before a tool call, and your earlier prompts after compaction.

See [docs/quickstart.md](https://github.com/t-0hmura/research-mem/blob/main/docs/quickstart.md) for a sample project walkthrough, [docs/migrate.md](https://github.com/t-0hmura/research-mem/blob/main/docs/migrate.md) for migrating existing projects, and [docs/reference.md](https://github.com/t-0hmura/research-mem/blob/main/docs/reference.md) for all hooks and commands.


## License

research-mem is distributed under the Apache License 2.0. It includes code based on [projectmem](https://github.com/riponcm/projectmem) (MIT License). See [LICENSE](https://github.com/t-0hmura/research-mem/blob/main/LICENSE) and [NOTICE](https://github.com/t-0hmura/research-mem/blob/main/NOTICE) for details.


## Help

Please post questions, bug reports, or feature requests in [Issues](https://github.com/t-0hmura/research-mem/issues).
