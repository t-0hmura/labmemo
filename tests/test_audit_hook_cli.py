"""Regression tests for hook session state, tool-target parsing, output budget, clearance, and CLI parsing."""

from __future__ import annotations

import contextlib
import io
import json
import multiprocessing
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from labmemo.__main__ import _fast_main
from labmemo.cli import main
from labmemo.config import ConfigError, Workspace, atomic_write, load_workspace
from labmemo.db import MemoDB
from labmemo.hook import (
    build_project_brief,
    extract_tool_targets,
    handle_hook_event,
    normalize_client_event,
    queue_for_agy,
    run_hook_cli,
)
from labmemo.setup import init_workspace, mount_shared_space, register_project_in_config
from labmemo.writer import Writer

ENV_KEYS = ("LABMEMO_CONFIG", "LABMEMO_CACHE_DIR", "XDG_STATE_HOME", "LABMEMO_WORKER", "CLAUDE_CONFIG_DIR")


class AuditCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = os.path.realpath(tmp.name)
        self.cfg = os.path.join(self.base, "config", "config.json")
        self.state = os.path.join(self.base, "state", "labmemo")
        env = mock.patch.dict(
            os.environ,
            {
                "LABMEMO_CONFIG": self.cfg,
                "LABMEMO_CACHE_DIR": os.path.join(self.base, "cache"),
                "XDG_STATE_HOME": os.path.join(self.base, "state"),
                "CLAUDE_CONFIG_DIR": os.path.join(self.base, "claude"),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("LABMEMO_WORKER", None)
        init_workspace(config_path=self.cfg, user="alice")
        self.proj = os.path.join(self.base, "work", "solubility-qsar")
        register_project_in_config(load_workspace(self.cfg).personal, "solubility-qsar", self.proj)

    # --- helpers ---
    def add_vault(self, name: str, *, isolated: bool = False, project: str = "mol-prep") -> str:
        root = os.path.join(self.base, name)
        init_workspace(shared_dir=root, isolated=isolated)
        mount_shared_space(load_workspace(self.cfg), name, root, isolated=isolated, apply=True)
        pdir = os.path.join(root, project)
        register_project_in_config(load_workspace(self.cfg).shared_spaces[name], project, pdir)
        return pdir

    def edit_config(self, **keys: object) -> None:
        with open(self.cfg, encoding="utf-8") as fh:
            data = json.load(fh)
        data.update(keys)
        atomic_write(self.cfg, json.dumps(data))

    def add_rule(self, target: str, rule: str, title: str = "Scaler overwrite", project: str = "solubility-qsar") -> None:
        ws = load_workspace(self.cfg)
        with MemoDB(ws) as db:
            Writer(ws, db, today="2026-12-25").incident(project, title, ["Problem: x"], rule=rule, on=[target])

    def event(self, client: str, cwd: str, name: str, **payload: object) -> str:
        """Send one hook event through the same steps as ``labmemo hook`` and return the context text."""
        base = {"hook_event_name": name, "session_id": "s1", "cwd": cwd, **payload}
        ev = normalize_client_event(client, {k: v for k, v in base.items() if v is not None})
        ws = load_workspace(self.cfg, cwd=cwd)
        with MemoDB(ws) as db:
            db.refresh()
            return handle_hook_event(ws, db, ev)[0]

    def edit(self, path: str, client: str = "claude", **payload: object) -> str:
        return self.event(client, self.proj, "PreToolUse", tool_name="Edit", tool_input={"file_path": path}, **payload)

    def cli(self, *args: str, cwd: str | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        old = os.getcwd()
        os.chdir(cwd or self.base)
        try:
            with (
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
                mock.patch.object(sys, "stdin", io.StringIO()),
            ):
                try:
                    rc = main(list(args))
                except SystemExit as exc:
                    rc = int(exc.code or 0)
        finally:
            os.chdir(old)
        return rc, out.getvalue(), err.getvalue()

    def stored_state(self) -> str:
        text = ""
        for root, _, names in os.walk(self.state):
            for fn in names:
                with open(os.path.join(root, fn), encoding="utf-8") as fh:
                    text += fh.read()
        return text


class SessionStateTests(AuditCase):
    def test_prompts_stay_in_the_vault_they_were_typed_in(self) -> None:
        nda = self.add_vault("nda", isolated=True, project="virtual-screen")
        lab = self.add_vault("chem-lab")
        self.event("claude", self.proj, "UserPromptSubmit", prompt="personal-marker")
        self.event("claude", nda, "UserPromptSubmit", prompt="nda-marker")
        for cwd, own in ((nda, "nda-marker"), (lab, None), (self.proj, "personal-marker")):
            out = self.event("claude", cwd, "SessionStart", source="compact")
            for marker in ("nda-marker", "personal-marker"):
                self.assertEqual(marker in out, marker == own, (cwd, marker))

    def test_no_state_without_a_session_id(self) -> None:
        for client in ("claude", "codex", "agy"):
            self.event(client, self.proj, "UserPromptSubmit", prompt="anonymous-marker", session_id=None)
        self.assertNotIn("anonymous-marker", self.stored_state())
        out = self.event("claude", self.proj, "SessionStart", source="compact", session_id=None)
        self.assertNotIn("anonymous-marker", out)

    def test_sessions_with_a_common_id_prefix_and_other_clients_are_separate(self) -> None:
        self.event("claude", self.proj, "UserPromptSubmit", prompt="first-marker", session_id="a" * 70 + "1")
        for client, sid in (("claude", "a" * 70 + "2"), ("codex", "a" * 70 + "1")):
            out = self.event(client, self.proj, "SessionStart", source="compact", session_id=sid)
            self.assertNotIn("first-marker", out)

    def test_secret_across_the_clip_boundary_is_redacted(self) -> None:
        self.event("claude", self.proj, "UserPromptSubmit", prompt="x" * 385 + " sk-proj-" + "a1" * 30)
        self.assertNotIn("sk-proj", self.stored_state())

    def test_private_key_body_is_redacted(self) -> None:
        head, tail = "-----BEGIN RSA " + "PRIVATE KEY-----", "-----END RSA " + "PRIVATE KEY-----"
        self.event("claude", self.proj, "UserPromptSubmit", prompt=f"use {head}\nMIIEkeybody\n{tail} for the server")
        self.event("claude", self.proj, "UserPromptSubmit", prompt=f"cut off {head}\nMIIEkeybody")
        self.assertNotIn("MIIEkeybody", self.stored_state())
        self.assertIn("for the server", self.stored_state())

    def test_parallel_events_of_one_session_keep_every_prompt(self) -> None:
        self.event("claude", self.proj, "SessionStart", source="startup")
        original = MemoDB.match_prompt_references

        def slow(self: MemoDB, *args: object, **kwargs: object) -> object:
            time.sleep(0.1)
            return original(self, *args, **kwargs)

        ctx = multiprocessing.get_context("fork")
        with mock.patch.object(MemoDB, "match_prompt_references", slow):
            procs = [
                ctx.Process(target=self.event, args=("claude", self.proj, "UserPromptSubmit"), kwargs={"prompt": f"parallel-{i}"})
                for i in range(5)
            ]
            for p in procs:
                p.start()
            for p in procs:
                p.join()
        for i in range(5):
            self.assertIn(f"parallel-{i}", self.stored_state())

    def test_rule_shown_to_a_subagent_is_still_shown_to_the_main_agent(self) -> None:
        self.add_rule("scripts/featurize.py", "Never pass --fit on test CSV.")
        target = os.path.join(self.proj, "scripts", "featurize.py")
        self.assertIn("Never pass --fit", self.edit(target, agent_id="sub-1"))
        self.assertIn("Never pass --fit", self.edit(target))
        self.assertEqual(self.edit(target), "")

    def test_compaction_shows_rules_again_in_every_vault(self) -> None:
        lab = self.add_vault("chem-lab")
        self.add_rule("scripts/featurize.py", "Never pass --fit on test CSV.")
        target = os.path.join(self.proj, "scripts", "featurize.py")
        for cwd in (self.proj, lab):
            self.assertIn("Never pass --fit", self.edit(target))
            self.assertEqual(self.edit(target), "")
            self.event("claude", cwd, "SessionStart", source="compact")
        self.assertIn("Never pass --fit", self.edit(target))

    def test_replayed_prompts_are_labelled_as_excerpts(self) -> None:
        self.event("claude", self.proj, "UserPromptSubmit", prompt="scaffold split " * 60)
        out = self.event("claude", self.proj, "SessionStart", source="compact")
        self.assertIn("excerpts", out)
        self.assertIn("…", out)


class ToolTargetTests(AuditCase):
    def setUp(self) -> None:
        super().setUp()
        for rel in ("scripts/f.py", "scripts/g.py", "data/train set.csv", "Makefile"):
            os.makedirs(os.path.dirname(os.path.join(self.proj, rel)), exist_ok=True)
            atomic_write(os.path.join(self.proj, rel), "x\n")

    def targets(self, tool: str, **tool_input: object) -> list[str]:
        return [os.path.relpath(p, self.proj) for p in extract_tool_targets(tool, tool_input, self.proj)[0]]

    def test_codex_patch_in_command(self) -> None:
        patch = (
            "*** Begin Patch\n*** Update File: data/train set.csv\n*** Move to: data/train.csv\n@@\n-python scripts/f.py\n"
            "*** Add File: Makefile\n*** End Patch\n"
        )
        self.assertEqual(self.targets("apply_patch", command=patch), ["data/train set.csv", "data/train.csv", "Makefile"])
        self.assertEqual(extract_tool_targets("apply_patch", {"command": patch}, self.proj)[1], "")
        shell = f"cd data && apply_patch <<'EOF'\n{patch.replace('data/', '')}EOF\n"
        self.assertEqual(self.targets("Bash", command=shell), ["data/train set.csv", "data/train.csv", "data/Makefile"])

    def test_shell_commands(self) -> None:
        for command, expected in (
            ("cat x > scripts/f.py", ["scripts/f.py"]),
            ("cat scripts/g.py >> Makefile 2>&1", ["Makefile"]),
            ("cd scripts && python f.py", ["scripts/f.py"]),
            ("cat scripts/f.py | tee scripts/g.py", ["scripts/g.py"]),
            ("cat scripts/f.py  # see scripts/g.py\npython scripts/g.py", ["scripts/g.py"]),
            ("cat > scripts/f.py <<'EOF'\nit's scripts/g.py\nEOF\npython Makefile.py", ["scripts/f.py", "Makefile.py"]),
            ("python \\\n  scripts/f.py", ["scripts/f.py"]),
            ("cat scripts/f.py; grep x scripts/g.py 2>/dev/null", []),
            ("python scripts/f.py", ["scripts/f.py"]),
            ("echo x>scripts/f.py", ["scripts/f.py"]),
            ("(cd scripts && sed -i s/a/b/ f.py) && ls scripts/g.py", ["scripts/f.py"]),
            ("git commit -m \"$(cat <<'EOF'\nFix scripts/f.py; isn't it\nEOF\n)\"", []),
            ("cd \"$(git rev-parse --show-toplevel)\" && python scripts/f.py", ["scripts/f.py"]),
        ):
            with self.subTest(command=command):
                self.assertEqual(self.targets("Bash", command=command), expected)

    def test_working_directory_of_the_tool_call(self) -> None:
        self.assertEqual(self.targets("exec_command", cmd="python f.py", workdir="scripts"), ["scripts/f.py"])
        self.assertEqual(self.targets("run_command", CommandLine="python f.py", Cwd="scripts"), ["scripts/f.py"])


    def test_command_word_written_as_a_path(self) -> None:
        for command, expected in (
            ("scripts/f.py --fast", ["scripts/f.py"]),
            ("./scripts/f.py", ["scripts/f.py"]),
            (os.path.join(self.proj, "scripts", "f.py"), ["scripts/f.py"]),
            ("cat scripts/g.py | scripts/f.py > data/out.csv", ["data/out.csv", "scripts/f.py"]),
            ("cd scripts && ./f.py; ls ./g.py", ["scripts/f.py"]),
            ("SEED=/tmp/x ./scripts/f.py", ["scripts/f.py"]),
            ("SEED=1 cat scripts/f.py", []),
            ("env SEED=1 ./scripts/f.py", ["scripts/f.py"]),
            ("python -u scripts/f.py", ["scripts/f.py"]),
            ("bash -x ./scripts/f.py", ["scripts/f.py"]),
            ("/bin/cat scripts/f.py", []),
            ("python3.11 -V", []),
            ("f.py", []),
        ):
            with self.subTest(command=command):
                self.assertEqual(sorted(self.targets("Bash", command=command)), expected)

    def test_words_naming_an_existing_file_or_directory(self) -> None:
        for command, expected in (
            ("sed -i s/ok/no/ Makefile", ["Makefile"]),
            ("cd scripts && touch f.py Makefile", ["scripts/f.py"]),
            ("rm -r scripts missing", ["scripts"]),
            ("Makefile", []),
            ("cat Makefile", []),
            ("echo scripts/f.py uses the Makefile", []),
            ("printf '%s' Makefile > data/out.csv", ["data/out.csv"]),
        ):
            with self.subTest(command=command):
                self.assertEqual(self.targets("Bash", command=command), expected)

    def test_rule_for_a_file_run_directly_in_every_client(self) -> None:
        atomic_write(os.path.join(self.proj, "rebuild.sh"), "#!/bin/sh\n")
        self.add_rule("rebuild.sh", "Restore the baseline first.")
        for n, command in enumerate(
            ("./rebuild.sh", "sh ./rebuild.sh", "bash -x ./rebuild.sh", "env SEED=1 ./rebuild.sh", "SEED=1 ./rebuild.sh")
        ):
            for client, tool, key in (("claude", "Bash", "command"), ("codex", "exec_command", "cmd")):
                with self.subTest(client=client, command=command):
                    out = self.event(
                        client, self.proj, "PreToolUse", session_id=f"s{n}", tool_name=tool, tool_input={key: command}
                    )
                    self.assertIn("Restore the baseline first.", out)
            with self.subTest(client="agy", command=command):
                call = {"name": "run_command", "args": {"CommandLine": command}}
                self.event("agy", self.proj, "PreToolUse", session_id=f"s{n}", toolCall=call)
                out = self.event("agy", self.proj, "PreInvocation", session_id=f"s{n}", invocationNum=1)
                self.assertIn("Restore the baseline first.", out)


class OutputBudgetTests(AuditCase):
    def test_any_positive_limit_holds(self) -> None:
        for limit in (1, 10, 14, 15, 23, 24, 60):
            self.edit_config(max_chars=limit)
            out = self.event("claude", self.proj, "SessionStart", source="startup", session_id=f"s{limit}")
            self.assertTrue(out)
            self.assertLessEqual(len(out), limit)

    def test_a_clipped_rule_is_shown_at_the_next_edit(self) -> None:
        self.add_rule("scripts/featurize.py", "First rule. " + "a" * 150, title="One")
        self.add_rule("scripts/featurize.py", "Second rule. " + "b" * 150, title="Two")
        self.edit_config(max_chars=450)
        target = os.path.join(self.proj, "scripts", "featurize.py")
        shown = [self.edit(target) for _ in range(3)]
        for full in ("a" * 150, "b" * 150):
            self.assertEqual(sum(full in out for out in shown), 1)
        self.assertEqual(shown[2], "")

    def test_a_rule_longer_than_the_limit_is_shown_once(self) -> None:
        self.add_rule("scripts/featurize.py", "Long rule. " + "a" * 300)
        self.edit_config(max_chars=200)
        target = os.path.join(self.proj, "scripts", "featurize.py")
        self.assertIn("Long rule.", self.edit(target))
        self.assertEqual(self.edit(target), "")

    def test_agy_queue_keeps_what_did_not_fit(self) -> None:
        self.edit_config(max_chars=400)
        targets = []
        for name, letter in (("one.py", "a"), ("two.py", "b")):
            self.add_rule(f"scripts/{name}", f"Rule {letter * 200}", title=f"Case {name}")
            targets.append(os.path.join(self.proj, "scripts", name))
        for t in targets:
            self.assertEqual(self.edit(t, client="agy"), "")
        shown = [self.event("agy", self.proj, "PreInvocation", invocationNum=n) for n in (1, 2, 3)]
        for letter in "ab":
            self.assertEqual(sum(letter * 200 in out for out in shown), 1)
        self.assertEqual(shown[2], "")


class VisibleCutTests(AuditCase):
    """Whatever a block leaves out or shortens is marked, with the way to read the rest, within ``max_chars``."""

    def write_track(self, *, state: list[str], constraints: list[str]) -> None:
        body = "\n".join(["# p", "", "## State", *state, "", "## Constraints", *constraints, ""])
        atomic_write(os.path.join(self.proj, "AGENTS.md"), body)

    def test_constraints_and_premises_come_before_a_long_state(self) -> None:
        self.write_track(
            state=[f"- state-{i} " + "x" * 410 for i in range(6)], constraints=[f"S{i} Constraint {i}." for i in range(1, 6)]
        )
        ws = load_workspace(self.cfg)
        with MemoDB(ws) as db:
            Writer(ws, db, today="2026-12-25").decide(
                "solubility-qsar", "Use ECFP4", "ECFP4", title="Fingerprint", depends=["solubility-qsar:D9"]
            )
        for event, extra in (("SessionStart", {"source": "startup"}), ("UserPromptSubmit", {"prompt": "go on"})):
            with self.subTest(event=event):
                out = self.event("claude", self.proj, event, session_id=event, **extra)
                self.assertEqual(re.findall(r"- (S\d+):", out), [f"S{i}" for i in range(1, 6)])
                self.assertIn("Check premise", out)
                self.assertLess(out.index("Check premise"), out.index("state-0"))
                self.assertRegex(out, r"… \d+ more lines: labmemo show solubility-qsar$")
                self.assertLessEqual(len(out), 2400)
        self.assertIn("state-5", self.cli("show", "solubility-qsar")[1])

    def test_left_out_and_shortened_constraints_are_marked(self) -> None:
        long = "Keep the raw data read-only; " * 9
        for count, note in ((3, "… full text: labmemo show solubility-qsar"), (12, "… 4 more: labmemo show solubility-qsar")):
            with self.subTest(count=count):
                self.write_track(state=["- ok"], constraints=[f"S{i} {long}END{i}." for i in range(1, count + 1)])
                out = self.event("claude", self.proj, "SessionStart", source="startup")
                self.assertIn(note, out.splitlines())
                self.assertNotIn("END1.", out)
                self.assertLessEqual(len(out), 2400)
                for args in (("show", "solubility-qsar"), ("show", "solubility-qsar", "--brief")):
                    full = self.cli(*args)[1]
                    self.assertEqual(re.findall(r"END(\d+)\.", full), [str(i) for i in range(1, count + 1)])
                    self.assertNotIn("…", full)

    def test_left_out_rules_name_the_path_to_show(self) -> None:
        for i in range(8):
            self.add_rule("scripts/a b.py", f"Rule number {i}.", title=f"Case {i}")
        target = os.path.join(self.proj, "scripts", "a b.py")
        first, second, third = (self.edit(target) for _ in range(3))
        self.assertEqual(len(re.findall(r"Rule number \d", first)), 5)
        self.assertEqual(first.splitlines()[-1], f"… 3 more: labmemo show '{target}'")
        self.assertEqual(len(re.findall(r"Rule number \d", second)), 3)
        self.assertNotIn("more:", second)
        self.assertEqual(third, "")
        self.assertEqual(len(re.findall(r"Rule number \d", self.cli("show", target)[1])), 8)

    def test_left_out_references_are_counted(self) -> None:
        for i in range(7):
            pdir = os.path.join(self.base, "work", f"screen-{i}")
            register_project_in_config(load_workspace(self.cfg).personal, f"screen-{i}", pdir)
        self.event("claude", self.proj, "SessionStart", source="startup")
        prompt = "compare " + " ".join(f"screen-{i}" for i in range(7))
        out = self.event("claude", self.proj, "UserPromptSubmit", prompt=prompt)
        self.assertEqual(len(re.findall(r"^- \[project\]", out, re.M)), 5)
        self.assertEqual(out.splitlines()[-1], "… 2 more: labmemo search WORDS")

    def test_long_task_rule_sections(self) -> None:
        config_dir = os.path.dirname(self.cfg)
        rules = os.path.join(config_dir, "RULES.md")
        atomic_write(
            os.path.join(config_dir, "scenes.tsv"),
            "scene\tprompt_re\tcmd_re\tpath_globs\tscope\tsource\nsplit\tscaffold\t\t\t*\tRULES.md#Splitting\n",
        )
        self.edit_config(scenes=["scenes.tsv"])
        for count, complete in ((10, True), (40, False)):
            with self.subTest(count=count):
                lines = [f"- Rule {i}: " + "fit the scaler on the training fold " * 4 + f"end{i}." for i in range(count)]
                atomic_write(rules, "# Rules\n\n## Splitting\n" + "\n".join(lines) + "\n")
                sid = f"n{count}"
                self.event("claude", self.proj, "SessionStart", source="startup", session_id=sid)
                out = self.event("claude", self.proj, "UserPromptSubmit", prompt="scaffold split", session_id=sid)
                shown = re.findall(r"end(\d+)\.", out)
                self.assertEqual(shown, [str(i) for i in range(len(shown))])
                self.assertLessEqual(len(out), 2400)
                if complete:
                    self.assertEqual(len(shown), count)
                    self.assertNotIn("…", out)
                else:
                    self.assertIn(f"… {count - len(shown)} more lines: section 'Splitting' of {rules}", out)
                again = self.event("claude", self.proj, "UserPromptSubmit", prompt="scaffold again", session_id=sid)
                self.assertNotIn("Task rules", again)

    def test_replay_keeps_the_newest_prompts(self) -> None:
        for i in range(8):
            self.event("claude", self.proj, "UserPromptSubmit", prompt=f"prompt-{i} " + "x" * 385)
        out = self.event("claude", self.proj, "SessionStart", source="compact")
        kept = [int(n) for n in re.findall(r"prompt-(\d)", out)]
        self.assertEqual(kept, list(range(8 - len(kept), 8)))
        self.assertTrue(kept)
        self.assertIn(f"… {8 - len(kept)} earlier left out", out)
        self.assertLessEqual(len(out), 2400)


class HookRobustnessTests(AuditCase):
    def test_context_without_a_usable_state_directory(self) -> None:
        self.add_rule("scripts/f.py", "Never pass --fit.")
        os.makedirs(os.path.dirname(self.state), exist_ok=True)
        atomic_write(self.state, "a file where the state directory should be\n")
        payload = {"session_id": "s1", "cwd": self.proj, "tool_name": "Edit", "tool_input": {"file_path": "scripts/f.py"}}
        for _ in range(2):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = run_hook_cli(
                    "claude", config_path=self.cfg, stdin_text=json.dumps({"hook_event_name": "PreToolUse", **payload})
                )
            self.assertEqual(rc, 0)
            self.assertIn("Never pass --fit.", out.getvalue())

    def test_context_when_the_state_cannot_be_saved(self) -> None:
        with mock.patch("labmemo.hook.atomic_write", side_effect=OSError(28, "No space left on device")):
            self.assertIn("solubility-qsar", self.event("claude", self.proj, "SessionStart", source="startup"))

    def test_utf8_whatever_the_locale_is(self) -> None:
        atomic_write(os.path.join(self.proj, "AGENTS.md"), "# p\n\n## 現状\n- 塩を除いた後に標準化\n")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for n, extra in enumerate(({"PYTHONIOENCODING": "latin-1"}, {"PYTHONIOENCODING": "ascii"}, {"PYTHONIOENCODING": "euc_jp"})):
            env = {**os.environ, "PYTHONPATH": os.path.join(root, "src"), **extra}
            for event, extra_fields in (("UserPromptSubmit", {"prompt": "骨格で分割"}), ("SessionStart", {"source": "compact"})):
                payload = {"hook_event_name": event, "session_id": f"s{n}", "cwd": self.proj, **extra_fields}
                proc = subprocess.run(
                    [sys.executable, "-B", "-m", "labmemo", "hook", "claude"],
                    input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    capture_output=True,
                    cwd=self.proj,
                    env=env,
                )
                with self.subTest(env=extra, event=event):
                    self.assertIn("塩を除いた後に標準化", proc.stdout.decode("utf-8"))
            self.assertIn("骨格で分割", proc.stdout.decode("utf-8"))

    def test_keep_prompts_off_drops_saved_excerpts(self) -> None:
        nda = self.add_vault("nda", isolated=True, project="virtual-screen")
        for cwd in (self.proj, nda):
            self.event("claude", cwd, "UserPromptSubmit", prompt="saved-marker")
        self.assertIn("saved-marker", self.stored_state())
        self.edit_config(keep_prompts=False)
        self.edit(os.path.join(self.proj, "scripts", "none.py"))
        self.assertNotIn("saved-marker", self.stored_state())

    def test_session_start_reads_a_hand_edit_at_once(self) -> None:
        track = os.path.join(self.proj, "AGENTS.md")
        for marker in ("first-marker", "second-marker"):
            atomic_write(track, f"# p\n\n## State\n- s\n\n## Constraints\n- S1: {marker}\n")
            payload = {"hook_event_name": "SessionStart", "session_id": marker, "cwd": self.proj, "source": "startup"}
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                run_hook_cli("claude", config_path=self.cfg, stdin_text=json.dumps(payload))
            self.assertIn(marker, out.getvalue())


class AgyQueueTests(AuditCase):
    def test_queued_notice_reaches_the_agent_it_was_queued_for(self) -> None:
        ws = load_workspace(self.cfg, cwd=self.proj)
        queue_for_agy(ws, "s1", "root-notice")
        queue_for_agy(ws, "s1", "subagent-notice", agent_id="sub-1")
        for conversation, own, other in (("sub-1", "subagent-notice", "root-notice"), ("s1", "root-notice", "subagent-notice")):
            out = self.event(
                "agy", self.proj, "PreInvocation", conversationId=conversation, rootConversationId="s1", invocationNum=1
            )
            self.assertIn(own, out)
            self.assertNotIn(other, out)


class ClearanceTests(AuditCase):
    def setUp(self) -> None:
        super().setUp()
        self.hidden = os.path.join(self.base, "work", "virtual-screen")
        register_project_in_config(load_workspace(self.cfg).personal, "virtual-screen", self.hidden)
        for root, marker in ((self.hidden, "hidden-marker"), (self.proj, "open-marker")):
            atomic_write(os.path.join(root, "AGENTS.md"), f"# p\n\n## State\n- s\n\n## Constraints\n- S1: {marker}\n")
        self.restricted = os.path.join(self.base, "config", "restricted.txt")
        atomic_write(self.restricted, self.hidden + "\n")
        self.edit_config(restricted_lists=["restricted.txt"])
        self.nda = self.add_vault("nda", isolated=True)
        with MemoDB(load_workspace(self.cfg)) as db:
            db.refresh()

    def test_worker_sees_nothing_of_a_restricted_project(self) -> None:
        for args in (("show", "virtual-screen", "--brief"), ("show", self.hidden), ("show",)):
            self.assertIn("hidden-marker", self.cli(*args, cwd=self.hidden)[1])
        with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
            for args in (
                ("show", "virtual-screen", "--brief"),
                ("show", self.hidden),
                ("show",),
                ("hook", "claude", "--dry-run", "--cwd", self.hidden),
                ("project", "list"),
                ("project", "list", "--json"),
            ):
                with self.subTest(args=args):
                    _, out, _ = self.cli(*args, cwd=self.hidden)
                    self.assertNotIn("hidden-marker", out)
                    self.assertNotIn("virtual-screen", out)
            self.assertIn("projects=1", self.cli("project", "space", "list")[1])
            self.assertIn("open-marker", self.cli("show", "solubility-qsar", "--brief")[1])

    def test_worker_brief_omits_restricted_files_of_a_visible_project(self) -> None:
        ws = load_workspace(self.cfg)
        with MemoDB(ws) as db:
            w = Writer(ws, db, today="2026-12-25")
            w.decide("solubility-qsar", "Use ECFP4", "use ECFP4", title="ECFP4")
            w.decide("solubility-qsar", "Use D-MPNN", "use D-MPNN", title="D-MPNN", depends=["solubility-qsar:D9"])
        atomic_write(self.restricted, os.path.join(self.proj, "DECISIONS.md") + "\n")
        self.assertIn("Active decisions: 2", self.cli("show", "solubility-qsar")[1])
        with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"}):
            out = self.cli("show", "solubility-qsar")[1]
        self.assertIn("Active decisions: 0", out)
        self.assertNotIn("Check premise", out)

    def test_worker_gets_no_task_rules_from_a_restricted_file(self) -> None:
        rules = os.path.join(self.hidden, "RULES.md")
        atomic_write(rules, "# Rules\n\n## Docking\n- docking-marker\n")
        atomic_write(
            os.path.join(self.base, "config", "scenes.tsv"),
            f"scene\tprompt_re\tcmd_re\tpath_globs\tscope\tsource\ndocking\tdock\tdock\t\t*\t{rules}#Docking\n",
        )
        self.edit_config(scenes=["scenes.tsv"])
        for worker in (False, True):
            with mock.patch.dict(os.environ, {"LABMEMO_WORKER": "1"} if worker else {}):
                hook = self.event("claude", self.proj, "UserPromptSubmit", prompt="dock the ligands", session_id=f"w{worker}")
                show = self.cli("show", "solubility-qsar", "--task", "dock")[1]
                dry = self.cli("hook", "claude", "--dry-run", "--cwd", self.proj, "--command", "dock run")[1]
            self.assertEqual("docking-marker" in hook, not worker)
            self.assertEqual("docking: " in show, not worker)
            self.assertEqual("scene:docking" in dry, not worker)

    def test_brief_follows_the_visibility_predicate_for_any_caller(self) -> None:
        track = os.path.join(self.proj, "AGENTS.md")
        atomic_write(track, "# p\n\n## State\n- state-marker\n\n## Constraints\n- S1: open-marker\n")
        ws = load_workspace(self.cfg)
        with MemoDB(ws) as db:
            Writer(ws, db, today="2026-12-25").decide(
                "solubility-qsar", "Use ECFP4", "use ECFP4", title="title-marker", depends=["solubility-qsar:D9"]
            )
        markers = {track: ("state-marker", "open-marker"), os.path.join(self.proj, "DECISIONS.md"): ("title-marker", "decisions: 1")}
        for hidden in (None, *markers):
            with mock.patch.object(Workspace, "is_hidden_for_caller", lambda _, path, hidden=hidden: path == hidden):
                outputs = (
                    self.cli("show", "solubility-qsar")[1],
                    self.cli("hook", "claude", "--dry-run", "--cwd", self.proj)[1],
                    self.event("claude", self.proj, "SessionStart", source="startup"),
                )
            for out in outputs:
                for path, texts in markers.items():
                    for text in texts:
                        self.assertEqual(text in out, path != hidden, (hidden, text))

    def test_listings_cover_visible_vaults_only(self) -> None:
        for args in (("project", "list"), ("project", "list", "--json"), ("project", "space", "list")):
            with self.subTest(args=args):
                _, out, err = self.cli(*args)
                self.assertIn("personal", out)
                self.assertNotIn("nda", out)
                self.assertIn("1 more mounted vault", err)
                _, out, _ = self.cli(*args, cwd=self.nda)
                self.assertIn("nda", out)
                self.assertNotIn(os.path.dirname(self.cfg), out)

    def test_vault_nested_in_a_personal_project_shows_no_personal_brief(self) -> None:
        outer = os.path.join(self.base, "work")
        register_project_in_config(load_workspace(self.cfg).personal, "monorepo", outer)
        atomic_write(os.path.join(outer, "AGENTS.md"), "# m\n\n## Constraints\n- S1: outer-marker\n")
        for name, isolated in (("client-x", True), ("team-y", False)):
            # The personal index is filled first, so that a leak would have something to show
            self.assertIn("outer-marker", self.event("claude", outer, "SessionStart", source="startup"))
            root = os.path.join(outer, name)
            init_workspace(shared_dir=root, isolated=isolated)
            mount_shared_space(load_workspace(self.cfg), name, root, isolated=isolated, apply=True)
            with self.subTest(vault=name):
                for event, extra in (("SessionStart", {"source": "startup"}), ("UserPromptSubmit", {"prompt": "go"})):
                    self.assertNotIn("outer-marker", self.event("claude", root, event, **extra))
                self.assertNotIn("outer-marker", self.cli("hook", "claude", "--dry-run", "--cwd", root)[1])
                self.assertNotIn("outer-marker", self.cli("show", cwd=root)[1])
                ws = load_workspace(self.cfg, cwd=root)
                with MemoDB(ws) as db, self.assertRaises(ConfigError):
                    build_project_brief(ws, db, ws.personal.projects["monorepo"])

    def test_hook_brief_requires_a_visible_vault(self) -> None:
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "s1", "cwd": self.proj, "source": "startup"})
        for space, shown in (("personal", True), ("nda", False)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                run_hook_cli("claude", config_path=self.cfg, space=space, stdin_text=payload)
            self.assertEqual("open-marker" in out.getvalue(), shown)


class HookFailureTests(AuditCase):
    def test_failure_leaves_one_line_and_exit_0(self) -> None:
        atomic_write(self.cfg, "<<<<<<< HEAD\n{}\n")
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "s1", "cwd": self.proj})
        for _ in range(2):
            self.assertEqual(run_hook_cli("claude", config_path=self.cfg, stdin_text=payload), 0)
        with open(os.path.join(self.state, "hook-error.log"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("claude", lines[0])
        self.assertIn("invalid JSON", lines[0])

    def test_dry_run_reports_the_failure(self) -> None:
        atomic_write(self.cfg, "{broken")
        rc, _, err = self.cli("hook", "claude", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertIn("invalid JSON", err)


    def test_launcher_reports_dry_run_failures_only(self) -> None:
        launcher = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "labmemo")
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "s1", "cwd": self.proj})

        def launch(*args: str, **env: str) -> tuple[int, str, str]:
            proc = subprocess.run(
                ["/bin/sh", launcher, *args],
                input=payload,
                capture_output=True,
                text=True,
                cwd=self.proj,
                env={**os.environ, "LABMEMO_PYTHON": sys.executable, **env},
            )
            return proc.returncode, proc.stdout, proc.stderr

        self.assertIn("solubility-qsar", launch("hook", "claude", "--dry-run")[1])
        for prefix in ((), ("--config", self.cfg), (f"--config={self.cfg}",)):
            rc, _, err = launch(*prefix, "--space", "nowhere", "hook", "claude", "--dry-run")
            self.assertEqual(rc, 2)
            self.assertIn("nowhere", err)
            self.assertEqual(launch(*prefix, "--space", "nowhere", "hook", "claude"), (0, "", ""))
        no_python = {"LABMEMO_PYTHON": "", "PATH": os.path.join(self.base, "empty")}
        self.assertEqual(launch("hook", "claude", **no_python), (0, "", ""))
        rc, _, err = launch("hook", "claude", "--dry-run", **no_python)
        self.assertEqual(rc, 1)
        self.assertIn("LABMEMO_PYTHON", err)


class AgyWorkspaceTests(AuditCase):
    def test_workspace_path_stands_in_for_a_missing_cwd(self) -> None:
        payload = {"hookEventName": "SessionStart", "conversationId": "c1"}
        for extra, expected in (
            ({"workspacePaths": [self.proj, self.base]}, self.proj),
            ({"cwd": "", "workspacePaths": [self.proj]}, self.proj),
            ({"cwd": self.base, "workspacePaths": [self.proj]}, self.base),
            ({"workspacePaths": []}, os.getcwd()),
            ({"workspacePaths": "x"}, os.getcwd()),
            ({"workspacePaths": [None]}, os.getcwd()),
        ):
            with self.subTest(extra=extra):
                self.assertEqual(normalize_client_event("agy", {**payload, **extra})["cwd"], expected)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_hook_cli("agy", config_path=self.cfg, stdin_text=json.dumps({**payload, "workspacePaths": [self.proj]}))
        self.assertIn("solubility-qsar", out.getvalue())


class HookPreviewTests(AuditCase):
    def test_command_preview_shows_the_file_rules_of_the_real_event(self) -> None:
        for name in ("rebuild.sh", "clean.sh"):
            atomic_write(os.path.join(self.proj, name), "#!/bin/sh\n")
            self.add_rule(name, f"Rule of {name}.", title=f"Case {name}")
        for n, (command, names) in enumerate(
            (("./rebuild.sh", ["rebuild.sh"]), ("cat clean.sh && sh rebuild.sh", ["rebuild.sh"]), ("cat rebuild.sh", []))
        ):
            real = self.event(
                "claude", self.proj, "PreToolUse", session_id=f"s{n}", tool_name="Bash", tool_input={"command": command}
            )
            _, preview, _ = self.cli("hook", "claude", "--dry-run", "--cwd", self.proj, "--command", command)
            for name in ("rebuild.sh", "clean.sh"):
                with self.subTest(command=command, rule=name):
                    self.assertEqual(f"Rule of {name}." in real, name in names)
                    self.assertEqual(f"Rule of {name}." in preview, name in names)
        _, preview, _ = self.cli(
            "hook", "claude", "--dry-run", "--cwd", self.proj, "--path", "clean.sh", "--command", "./rebuild.sh"
        )
        self.assertIn("Rule of clean.sh.", preview)
        self.assertIn("Rule of rebuild.sh.", preview)

    def test_prompt_only_preview_names_the_task_rule(self) -> None:
        config_dir = os.path.dirname(self.cfg)
        atomic_write(os.path.join(config_dir, "RULES.md"), "# Rules\n\n## Splitting\n- split-marker\n")
        atomic_write(
            os.path.join(config_dir, "scenes.tsv"),
            "scene\tprompt_re\tcmd_re\tpath_globs\tscope\tsource\nsplit\tscaffold\ttrain\\.py\t\t*\tRULES.md#Splitting\n",
        )
        self.edit_config(scenes=["scenes.tsv"])
        self.assertIn("split-marker", self.event("claude", self.proj, "UserPromptSubmit", prompt="scaffold split"))
        for prompt, shown in (("scaffold split", True), ("salt stripping", False)):
            _, out, _ = self.cli("hook", "claude", "--dry-run", "--cwd", self.proj, "--prompt", prompt)
            self.assertEqual("scene:split" in out, shown, prompt)


class ClaudeInstructionLoadingTests(AuditCase):
    def test_status_is_not_repeated_when_claude_loads_agents_md(self) -> None:
        atomic_write(os.path.join(self.proj, "AGENTS.md"), "# p\n\n## State\n- state-marker\n\n## Constraints\n- S1: rule-marker\n")
        first = self.event("claude", self.proj, "SessionStart", source="startup")
        self.assertIn("state-marker", first)
        for plugin in ("agents-md@builtin", "cc-plugin-agents-md@builtin"):
            for mode, repeated in (("claude-md-and-agents-md", False), ("claude-md", True)):
                settings = {"pluginConfigs": {plugin: {"options": {"instructionFiles": mode}}}}
                atomic_write(os.path.join(self.base, "claude", "settings.json"), json.dumps(settings))
                out = self.event("claude", self.proj, "SessionStart", source="startup")
                self.assertEqual("state-marker" in out, repeated, (plugin, mode))
                self.assertIn("rule-marker", out)


class CommandLineTests(AuditCase):
    def log_text(self) -> str:
        with open(os.path.join(self.proj, "LOG.md"), encoding="utf-8") as fh:
            return fh.read()

    def test_bare_project_lists(self) -> None:
        rc, out, _ = self.cli("project")
        self.assertEqual(rc, 0)
        self.assertIn("solubility-qsar", out)

    def test_incident_body_after_the_options(self) -> None:
        rc, _, err = self.cli(
            "record", "incident", "solubility-qsar", "Scaler overwrite", "Problem: --fit ran on test",
            "--rule", "Never pass --fit.", "--on", "scripts/f.py", "Impact: RMSE changed", "Fix: reran", "--json",
        )  # fmt: skip
        self.assertEqual(rc, 0, err)
        rc, _, err = self.cli(
            f"--config={self.cfg}", "--space", "personal", "record", "incident", "--minor", "solubility-qsar", "Seed typo"
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("Seed typo", self.log_text())
        text = self.log_text()
        for part in ("Problem: --fit ran on test", "Impact: RMSE changed", "Fix: reran", "On: scripts/f.py"):
            self.assertIn(part, text)

    def test_incident_reason_after_affects_none_is_kept(self) -> None:
        rc, _, err = self.cli(
            "record", "incident", "solubility-qsar", "Seed mix-up", "--rule", "Fix the seed.", "--on", "none",
            "--affects", "none", "No file names the seed",
        )  # fmt: skip
        self.assertEqual(rc, 0, err)
        self.assertIn("No file names the seed", self.log_text())
        self.assertIn("Affects: none", self.log_text())

    def test_second_path_after_one_on_is_refused_with_guidance(self) -> None:
        before = self.log_text()
        rc, _, err = self.cli(
            "record", "incident", "solubility-qsar", "Overwrite", "Problem: x", "--rule", "R.", "--on", "scripts/f.py", "scripts/g.py"
        )
        self.assertEqual(rc, 2)
        self.assertIn("--on", err)
        self.assertIn("scripts/g.py", err)
        self.assertEqual(self.log_text(), before)

    def test_incident_usage_errors_and_help(self) -> None:
        self.assertEqual(self.cli("record", "incident", "solubility-qsar")[0], 2)
        self.assertEqual(self.cli("record", "incident", "solubility-qsar", "T", "--nope")[0], 2)
        rc, out, _ = self.cli("record", "incident", "--help")
        self.assertEqual(rc, 0)
        self.assertIn("project title", out)

    def test_conflicting_options_are_refused(self) -> None:
        for args in (
            ("record", "decide", "solubility-qsar", "Use ECFP4", "use ECFP4", "--git-id", "--sequential-id"),
            ("promote", "--to", "chem-lab", "--list", "--accept", "p1"),
            ("init", "--isolated"),
        ):
            with self.subTest(args=args):
                rc, out, err = self.cli(*args)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn("--", err)

    def test_unknown_ids_are_errors(self) -> None:
        lab = self.add_vault("chem-lab")
        self.add_rule(".", "Keep raw data read-only.")
        for cwd in (self.proj, lab):
            for target in ("solubility-qsar:D99", "chem-lab/mol-prep:D99", "D99", "D-20261225-alice-1a2b", "doc:no-such-note"):
                with self.subTest(cwd=cwd, target=target):
                    rc, out, err = self.cli("show", target, cwd=cwd)
                    self.assertEqual((rc, out), (2, ""))
                    self.assertIn(target, err)
        self.assertIn("Keep raw data", self.cli("show", "scripts/new.py", cwd=self.proj)[1])

    def test_show_of_a_subdirectory_prints_its_rules(self) -> None:
        scripts = os.path.join(self.proj, "scripts")
        os.makedirs(scripts)
        self.add_rule("scripts/", "Run batch scripts with --dry first.")
        for target, cwd in (("scripts/", self.proj), ("scripts", self.proj), (scripts, self.base), (".", scripts)):
            with self.subTest(target=target):
                rc, out, err = self.cli("show", target, "--json", cwd=cwd)
                self.assertEqual(rc, 0, err)
                item = json.loads(out)[0]
                self.assertEqual(item["type"], "path")
                self.assertEqual([r["rule_text"] for r in item["rules"]], ["Run batch scripts with --dry first."])
        for target, cwd in ((".", self.proj), (self.proj + "/", self.base), ("solubility-qsar", scripts), ("..", scripts)):
            with self.subTest(target=target):
                self.assertEqual(json.loads(self.cli("show", target, "--json", cwd=cwd)[1])[0]["type"], "project")

    def test_global_options_with_an_equals_sign(self) -> None:
        os.environ["LABMEMO_CONFIG"] = os.path.join(self.base, "no-such", "config.json")
        self.addCleanup(os.environ.__setitem__, "LABMEMO_CONFIG", self.cfg)
        self.assertEqual(self.cli(f"--config={self.cfg}", "record", "decide", "solubility-qsar", "Use ECFP4", "ECFP4")[0], 0)
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "s1", "cwd": self.proj, "source": "startup"})
        for prefix in (
            ("--config", self.cfg, "--space", "personal"),
            (f"--config={self.cfg}", "--space=personal"),
            ("--space=personal", "--config", self.cfg),
        ):
            for command in (("decisions", "solubility-qsar"), ("history", "solubility-qsar", "D1")):
                with self.subTest(prefix=prefix, command=command):
                    rc, out, err = self.cli(*prefix, *command)
                    self.assertEqual(rc, 0, err)
                    self.assertIn("solubility-qsar:D1", out)
            for entry in (main, lambda argv: _fast_main()):
                with self.subTest(prefix=prefix, entry=entry), mock.patch("labmemo.cli.build_parser") as slow_path:
                    argv, out = [*prefix, "hook", "claude"], io.StringIO()
                    with mock.patch.object(sys, "argv", ["labmemo", *argv]), mock.patch.object(sys, "stdin", io.StringIO(payload)):
                        with contextlib.redirect_stdout(out):
                            self.assertEqual(entry(argv), 0)
                    slow_path.assert_not_called()
                    self.assertIn("solubility-qsar", out.getvalue())

    def test_index_errors_are_one_line(self) -> None:
        with mock.patch.object(MemoDB, "refresh", side_effect=sqlite3.OperationalError("database is locked")):
            rc, out, err = self.cli("search", "scaffold")
        self.assertEqual((rc, out), (1, ""))
        self.assertEqual(err, "labmemo: index error: database is locked\n")

    def test_search_in_an_unknown_project_is_an_error(self) -> None:
        ws = load_workspace(self.cfg)
        with MemoDB(ws) as db:
            Writer(ws, db, today="2026-12-25").note("knowhow", "Salt stripping", "Strip salts first.", project="old-project")
        for args in (("search", "x", "-p", "solubility-qsra"), ("search", "-p", "solubility-qsra"), ("decisions", "typo")):
            with self.subTest(args=args):
                rc, out, err = self.cli(*args)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn("Unknown project", err)
        self.assertEqual(self.cli("search", "no-such-word", "-p", "solubility-qsar")[0], 0)
        rc, out, _ = self.cli("search", "salts", "-p", "old-project")
        self.assertEqual(rc, 0)
        self.assertIn("Salt stripping", out)

    def test_repeated_search_filters_are_refused(self) -> None:
        for args, option in (
            (("search", "x", "-p", "solubility-qsar", "-p", "mol-prep"), "--project"),
            (("search", "x", "--project=solubility-qsar", "-p", "solubility-qsar"), "--project"),
            (("search", "x", "-k", "decision", "--kind", "log"), "--kind"),
            (("search", "x", "-s", "active", "-s", "all"), "--status"),
            (("decisions", "solubility-qsar", "-p", "mol-prep"), "--project"),
        ):
            with self.subTest(args=args):
                rc, out, err = self.cli(*args)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn(option, err)
                self.assertIn("more than once", err)
        for args in (("search", "x", "-p", "solubility-qsar", "-k", "log", "-s", "all"), ("papers", "-k", "slides")):
            self.assertEqual(self.cli(*args)[0], 0, args)

    def test_unknown_search_kinds_are_refused(self) -> None:
        lab, nda = self.add_vault("chem-lab"), self.add_vault("nda", isolated=True, project="virtual-screen")
        for pdir, kind in ((lab, "protocol"), (nda, "contract")):
            item = os.path.join(os.path.dirname(pdir), "bookshelf", kind, "doc-1")
            os.makedirs(item)
            atomic_write(os.path.join(item, "SUMMARY.md"), f"---\ntype: {kind}\n---\n# Salt stripping\n", shared=True)
        for kind in ("knowledge", "skill", "state", "archive", "contract"):
            with self.subTest(kind=kind):
                rc, out, err = self.cli("search", "salt", "-k", kind)
                self.assertEqual((rc, out), (2, ""))
                for listed in (repr(kind), "decision", "constraint", "slides", "shelf", "protocol"):
                    self.assertIn(listed, err)
                self.assertEqual("contract" in err, kind == "contract")
        for kind in ("Decision", "todo", "shelf", "poster", "protocol"):
            self.assertEqual(self.cli("search", "no-such-word", "-k", kind)[0], 0, kind)
        self.assertEqual(self.cli("search", "salt", "-k", "contract", cwd=nda)[0], 0)

    def test_abbreviated_options_are_refused(self) -> None:
        for args, named in (
            (("--conf", self.cfg, "decisions", "solubility-qsar"), "--conf"),
            ((f"--conf={self.cfg}", "hook", "claude"), "--conf"),
            (("--spa", "personal", "check"), "--spa"),
            (("search", "x", "--proj", "solubility-qsar"), "--proj"),
            (("record", "decide", "solubility-qsar", "S", "q", "--titl", "T"), "--titl"),
            (("record", "incident", "solubility-qsar", "T", "--minor", "--jso"), "--jso"),
            (("project", "space", "list", "--jso"), "--jso"),
        ):
            with self.subTest(args=args):
                rc, out, err = self.cli(*args)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn(named, err)
        for args in (("--version",), ("--help",), ("search", "-psolubility-qsar", "-klog", "x")):
            self.assertEqual(self.cli(*args)[0], 0, args)

    def test_tidy_reports_what_it_changed(self) -> None:
        with open(os.path.join(self.proj, "LOG.md"), "a", encoding="utf-8") as fh:
            fh.write("\n## 2020-01-15 Baseline\n- RMSE 0.61\n")
        bullets = "\n".join(f"- 2026-01-{i:02d}: " + "x" * 600 for i in range(1, 20))
        track = os.path.join(self.proj, "AGENTS.md")
        atomic_write(track, f"# p\n\n## State\n{bullets}\n")
        self.event("claude", self.proj, "SessionStart", source="startup")
        sessions = os.path.join(self.state, "sessions")
        old = [fn for fn in os.listdir(sessions) if fn.endswith(".json")]
        for fn in old:
            os.utime(os.path.join(sessions, fn), (1, 1))
        rc, out, _ = self.cli("check", "--tidy")
        self.assertEqual(rc, 0)
        lines = out.splitlines()
        self.assertIn(f"Rotated logs (1): {os.path.join(self.proj, 'log', '2020-01.md')}", lines)
        self.assertIn(f"Trimmed state (1): {track}", lines)
        self.assertIn(f"Deleted session files (1): {os.path.join(sessions, old[0])}", lines)
        self.assertFalse(any(ln.startswith(("Extracted", "Deleted index")) for ln in lines))
        self.assertIn("Tidy: no changes", self.cli("check", "--tidy")[1].splitlines())
        self.assertNotIn("tidy", self.cli("check")[1])

    def test_papers_update_hint_names_the_scope_of_tidy(self) -> None:
        self.assertIn("--space NAME", self.cli("papers", "--update")[2])

    def test_legacy_history_and_dependents_accept_both_id_forms(self) -> None:
        self.assertEqual(self.cli("record", "decide", "solubility-qsar", "Use ECFP4", "use ECFP4")[0], 0)
        for command, key in (("history", "history"), ("dependents", "refs")):
            for target in (("solubility-qsar", "D1"), ("solubility-qsar:D1",), ("solubility-qsar:D1", "solubility-qsar:D1")):
                with self.subTest(command=command, target=target):
                    rc, out, err = self.cli(command, *target, "--json")
                    self.assertEqual(rc, 0, err)
                    self.assertIn(key, json.loads(out)[0])

    def test_legacy_forms_without_an_equivalent_are_refused(self) -> None:
        with mock.patch("labmemo.cli.check_workspace") as check:
            for args in (
                ("papers", "--update"),
                ("decisions", "solubility-qsar", "--offset", "5"),
                ("decisions", "solubility-qsar", "--offset=5"),
                ("refs", "solubility-qsar:D1", "--cites"),
                ("refs", "solubility-qsar:D1", "--used-in"),
                ("refs", "--check", "--edges"),
            ):
                with self.subTest(args=args):
                    rc, out, err = self.cli(*args)
                    self.assertEqual((rc, out), (2, ""))
                    self.assertTrue(err)
            check.assert_not_called()
        self.assertEqual(self.cli("decisions", "solubility-qsar")[0], 0)


class ShowOutputTests(AuditCase):
    def test_refs_text_shows_indirect_dependents_and_remainders(self) -> None:
        ws = load_workspace(self.cfg)
        with MemoDB(ws) as db:
            w = Writer(ws, db, today="2026-12-25")
            w.decide("solubility-qsar", "Use scaffold split", "scaffold split", title="Split")
            w.decide("solubility-qsar", "Use ECFP4", "ECFP4", title="Fingerprint", depends=["solubility-qsar:D1"])
            w.decide("solubility-qsar", "Use D-MPNN", "D-MPNN", title="Model", depends=["solubility-qsar:D2"])
        rc, out, _ = self.cli("show", "solubility-qsar:D1", "--refs")
        self.assertEqual(rc, 0)
        self.assertIn("solubility-qsar:D3 (2 hops", out)
        with MemoDB(ws) as db:
            w = Writer(ws, db, today="2026-12-25")
            for i in range(24):
                w.decide("solubility-qsar", f"Variant {i}", "yes", title=f"Variant {i}", depends=["solubility-qsar:D1"])
        out = self.cli("show", "solubility-qsar:D1", "--refs")[1]
        self.assertIn("5 more", out)

    def test_task_rules_are_printed_with_their_text(self) -> None:
        config_dir = os.path.dirname(self.cfg)
        rules = os.path.join(config_dir, "RULES.md")
        atomic_write(
            os.path.join(config_dir, "scenes.tsv"),
            "scene\tprompt_re\tcmd_re\tpath_globs\tscope\tsource\n"
            "split\tscaffold\t\t\t*\tRULES.md#Splitting\nseeds\tscaffold\t\t\t*\tRULES.md#Seeds\n",
        )
        self.edit_config(scenes=["scenes.tsv"])
        for count, cut in ((3, False), (60, True)):
            split = [f"- Rule {i}: " + "fit the scaler on the training fold " * 2 + f"end{i}." for i in range(count)]
            atomic_write(rules, "# Rules\n\n## Splitting\n" + "\n".join(split) + "\n\n## Seeds\n- Report five seeds.\n")
            for command in ("show", "recall"):
                with self.subTest(count=count, command=command):
                    out = self.cli(command, "solubility-qsar", "--task", "scaffold split")[1]
                    out = out[out.index("Matching task rules:"):]
                    self.assertIn(f"- split: {rules}", out.splitlines())
                    self.assertIn("- Report five seeds.", out.splitlines())
                    shown = out.count("end")
                    self.assertEqual(shown < count, cut)
                    self.assertEqual(f"… {count - shown} more lines: section 'Splitting' of {rules}" in out, cut)
                    self.assertLess(len(out), 2700)
            item = json.loads(self.cli("show", "solubility-qsar", "--task", "scaffold split", "--json")[1])[0]
            self.assertEqual([r["text"].count("end") for r in item["task_rules"]], [count, 0])

    def test_task_rules_are_in_json(self) -> None:
        atomic_write(os.path.join(self.base, "config", "RULES.md"), "# Rules\n\n## Splitting\n- Use scaffold split.\n")
        atomic_write(
            os.path.join(self.base, "config", "scenes.tsv"),
            "scene\tprompt_re\tcmd_re\tpath_globs\tscope\tsource\nsplit\tscaffold\ttrain\\.py\t\t*\tRULES.md#Splitting\n",
        )
        self.edit_config(scenes=["scenes.tsv"])
        for option, value in (("--task", "scaffold split"), ("--command", "python train.py")):
            with self.subTest(option=option):
                self.assertIn("split: ", self.cli("show", "solubility-qsar", option, value)[1])
                item = json.loads(self.cli("show", "solubility-qsar", option, value, "--json")[1])[0]
                self.assertEqual([r["name"] for r in item["task_rules"]], ["split"])


if __name__ == "__main__":
    unittest.main()
