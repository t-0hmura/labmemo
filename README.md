# memo-cross — Shared memory for AI agents across projects

[![License](https://img.shields.io/github/license/t-0hmura/memo-cross)](https://github.com/t-0hmura/memo-cross/blob/main/LICENSE) [![Release](https://img.shields.io/github/v/release/t-0hmura/memo-cross)](https://github.com/t-0hmura/memo-cross/releases/latest)

English | [日本語](https://github.com/t-0hmura/memo-cross/blob/main/README.ja.md)

**memo-cross** lets **AI agents** record and recall the **decisions, rules and know-how** of each project, **across projects**. Each project keeps its records in Markdown files of a fixed format. memo-cross indexes the records of all projects together with the sources they share: rules for all projects or for one research domain, skills that set out the procedures for tasks, a bookshelf of papers and their PDFs, and knowledge files and notes on the methods and software you use. An agent at work in one project can therefore find what was decided, tried or read in another. On top of the instruction file that Claude Code and Codex load by themselves (`CLAUDE.md` or `AGENTS.md`), memo-cross gives the agent the state of other projects, decisions in your own words, the rules of a task right before the tool call, and what you said before a compaction.

memo-cross is a set of hooks, a command line and a skill that read and write the projects' own files (`AGENTS.md`, `DECISIONS.md` and `LOG.md`). The hooks give the agent a small part of the records, and the agent looks up the rest with the command line. memo-cross uses no embedding model, vector database or server, and runs on a POSIX system with Python 3.11 or later and its standard library.

<img src="https://raw.githubusercontent.com/t-0hmura/memo-cross/main/docs/figures/overview.svg" alt="You prompt the agent, and the agent asks you questions. A: the agent records decisions, rejections, log entries and incidents with memo-cross record, and know-how and rule proposals with memo-cross note. AGENTS.md holds the state, to-dos and constraints, DECISIONS.md the decisions with your words and the rejections, LOG.md the work log, incidents and finished to-dos, and the store know-how, rule proposals and notes. Every project has its own set of these files. An index across projects is built from them and from what all projects share: rules for all projects or a domain, skills with procedures, a bookshelf of papers and PDFs, and knowledge files with facts and notes. B: in one session, the hooks add the project state on project start, one-line references when a record is mentioned, the task rules before a tool call, matching records before a question, and, after a compaction, the state and rules again with your prompts verbatim. The agent runs recall, search and read for the rest." width="830">


## Installation

Ask your AI agent to "install https://github.com/t-0hmura/memo-cross". You can install it and connect the hooks and the skill to your client with the steps in [this document](https://github.com/t-0hmura/memo-cross/blob/main/docs/setup.md). Then restart the client, name the project in a prompt and work as usual. When you decide something, the agent records it.

memo-cross is on PyPI:

```bash
pip install memo-cross
```

[docs/quickstart.md](https://github.com/t-0hmura/memo-cross/blob/main/docs/quickstart.md) walks through one sample project in five steps: it shows what the agent will receive and records a first decision.


## How it works

**Work starts on a project.** When a prompt names a project, or a tool writes a file in it, the hook gives the agent the project's state: the purpose, the two newest status entries, the open work and the constraints.

> Let's continue the TS search in petase-path.

```text
memo-cross: state of project petase-path (~/work/petase-path/AGENTS.md) · updated 2026-11-26
If a record, the files or code, a decision and a constraint disagree, report it.
# petase-path — Project track

## Purpose
Find the reaction path of PETase with an MLIP (TS and IRC) and compute the barrier with DFT single points.

## State
- 2026-11-26: The MLIP scan gave three TS candidates.
- 2026-11-24: The cluster model is cut from a petase-md snapshot.

## To-do
1. Confirm each TS candidate with IRC.
2. Delete the old cluster-model test runs.

## Constraints
S1 Use the frozen-atom list of the cluster model in every calculation (~/work/petase-path/model/frozen_atoms.txt).
2 active decisions. List: `memo-cross search "" -p petase-path -k decision`; text: ~/work/petase-path/DECISIONS.md by D number
```

**A prompt names something else.** Another project, a paper on your shelf, a knowledge file, a skill or a decision number gets one line that points to it. The agent reads the file when the work needs it.

> Match the protonation states to petase-md. Is the MACE paper (arXiv 2206.07697) worth reading for this?

```text
memo-cross: references (read the path before relying on one)
- project petase-md · Run MD of PETase with a bound PET fragment. · named in the message, not the project in work; its track ~/work/petase-md/AGENTS.md · 2026-11-22
- paper on the shelf Batatia_et_al_2022_mace · MACE: Higher Order Equivariant Message Passing Neural Networks for Fas · ~/papers/mlip/Batatia_et_al_2022_mace/ABSTRACT.md · 2026-11-22
```

**Right before a tool call.** If you define a scene for a kind of task (for example, the command `sbatch`; see [docs/reference.md](https://github.com/t-0hmura/memo-cross/blob/main/docs/reference.md#hooks)), the hook gives its rules in full right before the first matching tool call, and then one line per rule, with only its instruction, before each later call of the kind that the rules govern.

**Before a question to you.** When a recorded decision already covers what the agent is about to ask, the hook hands the question back once, with the decision's line.

```text
memo-cross: records on this question (not the user's reply). Read them first; if they answer it, do not ask. If it is still needed, ask again (the second call goes through).
- decision petase-path:D2 · 2026-11-24 Check each TS with IRC before reporting · ~/work/petase-path/DECISIONS.md:5
```

**After compaction.** When the client condenses a long conversation, the hook gives back what you said in the session, word for word, and a short state of the project in work, in which the constraints that concern what you said come in full and the others by their first words.

**When the agent needs more.** The agent runs `memo-cross recall`, `memo-cross search` or `memo-cross sessions` from its shell to look through other projects, shared rules, skills, papers and past sessions.

**When you decide something.** The agent records it. memo-cross writes the decision to `DECISIONS.md` with your words and returns the current decisions on the same topic and the decisions of other projects on the same subject.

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

When the agent chooses something on its own, it records the choice with `--by agent`, and the line ends with `(agent's choice)` instead of your words.

**When a record gets old.** memo-cross does not rewrite records by itself. `memo-cross reconcile` lists the records to check (records that point to a missing path or to a file changed after the record, and decisions more than 180 days old), and the agent checks each one against the files and proposes a fix.

```text
petase-path:S1	unrecorded	Missing path: ~/work/petase-path/model/frozen_atoms.txt	~/work/petase-path/AGENTS.md:14
```


## The files

memo-cross reads and writes plain Markdown. The search index it builds from these files can be rebuilt at any time. You can read, edit and version the files as before.

```markdown
<!-- AGENTS.md: the project track -->
## Purpose
Find the reaction path of PETase with an MLIP (TS and IRC) and compute the barrier with DFT single points.
## State
- 2026-11-26: The MLIP scan gave three TS candidates.
## To-do
1. Confirm each TS candidate with IRC.
## Constraints
S1 Use the frozen-atom list of the cluster model in every calculation.

<!-- DECISIONS.md: one line per decision, with your words -->
## Path
D1 2026-11-20 · Start the path from a petase-md snapshot · "start from the MD"

<!-- LOG.md: dated entries, newest first -->
## 2026-11-26 TS candidates from the MLIP scan
- Three candidates; none is confirmed by IRC yet.
```

memo-cross can also read knowledge files, notes in Markdown, a shelf of papers and the past sessions of your clients. It keeps a catalog of the shelf and searches the full text of its PDFs. [docs/records.md](https://github.com/t-0hmura/memo-cross/blob/main/docs/records.md) describes every file and format.


## Commands

The agent runs the command line (`memo-cross recall`, `search`, `read`, `record` and others) to look records up and to write them. [docs/reference.md](https://github.com/t-0hmura/memo-cross/blob/main/docs/reference.md) lists all hooks and commands.


## Existing projects

If your projects already have an `AGENTS.md` or a `CLAUDE.md`, decision records, a changelog or a folder of papers, you do not need to start over. [docs/migrate.md](https://github.com/t-0hmura/memo-cross/blob/main/docs/migrate.md) gives the procedure, with a prompt that you can paste to your agent.


## Limits

- memo-cross matches by words, not embeddings. The hooks point only to records whose names, or words from the keywords table, appear in the prompt or the tool call. For the rest, the agent runs `memo-cross search` or `recall` in its own words when it judges that the work needs them ([docs/reference.md](https://github.com/t-0hmura/memo-cross/blob/main/docs/reference.md#hooks)).
- The check before a question rarely fires: in a replay of eight of our sessions, it handed back 3 of 124 questions.
- memo-cross shows the date of each record and lists the records to check, but it does not verify them.
- The presets for record syntax and messages are English and Japanese.
- The hooks run only in Claude Code and Codex.


## License

memo-cross is distributed under the Apache License 2.0. See [LICENSE](https://github.com/t-0hmura/memo-cross/blob/main/LICENSE) and [NOTICE](https://github.com/t-0hmura/memo-cross/blob/main/NOTICE) for details. The per-file failure warning and `memo-cross visualize` are based on [projectmem](https://github.com/riponcm/projectmem) (MIT License).


## Help

If you have questions, bug reports or feature requests, please post them in the repository's [Issues](https://github.com/t-0hmura/memo-cross/issues).
