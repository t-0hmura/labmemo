#!/usr/bin/env python3
"""Automated self-verification for labmemo v0.2 (`python scripts/verify.py`).

Checks performed:
1. Copies the repository into a clean temporary directory outside `.git` and runs the full unit + concurrency +
   fuzz test suite twice with the same HOME and state directory, which must stay empty.
2. Cross-checks CLI commands and flags mentioned in all 7 Markdown docs (`README*.md`, `docs/*.md`,
   `skills/labmemo/SKILL.md`) against `labmemo.cli.build_parser()`.
3. Runs the solo and team quick starts of `docs/guide*.md` in temporary homes that hold private
   (`0700` / `0600`) client profiles, and compares the file modes before and after every command.
4. Runs `examples/config.example.json` and `examples/RULES.md` through `labmemo hook claude` and expects the rule text.
5. Cross-checks `KNOWN_CONFIG_KEYS` & `SHARED_ALLOWED_KEYS` against `docs/reference*.md`, and the package version
   against the plugin manifests and the titles of `README*.md`.
6. Verifies every relative Markdown link and SVG image across all 7 docs and validates XML well-formedness.
7. Scans every file for home-directory paths and credentials, plus the regular expressions (one per line) in the
   environment variable `LABMEMO_LEAK_PATTERNS`.
8. Benchmarks the warm hook: <= 15 ms in process, <= 120 ms per `labmemo hook claude` process above interpreter start-up.

`--dist DIR [--tag TAG]` instead checks built artifacts: the tag, the metadata and `labmemo --version` agree, the source
distribution is complete, and the wheel and a wheel built from the source distribution install, set up and uninstall.
`--pin-readme-links` rewrites the relative links of `README.md` to the release tag for the package description.
"""

from __future__ import annotations

import argparse
import email
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import venv
import xml.etree.ElementTree as ET
import zipfile
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(REPO_ROOT, "tests"))

from isolation import clean_env, private_env  # noqa: E402

EXPECTED_DOCS = (
    "README.md",
    "README.ja.md",
    "docs/guide.md",
    "docs/guide.ja.md",
    "docs/reference.md",
    "docs/reference.ja.md",
    "skills/labmemo/SKILL.md",
)
QUICK_START_DOCS = EXPECTED_DOCS[2:4]  # the README names the guide; the commands are in the guide
RETIRED_V01_DOCS = (
    "docs/quickstart.md",
    "docs/quickstart.ja.md",
    "docs/setup.md",
    "docs/setup.ja.md",
    "docs/records.md",
    "docs/records.ja.md",
    "docs/migrate.md",
    "docs/migrate.ja.md",
)
NOT_SHIPPED = (".git", "__pycache__", "*.pyc", "*.egg-info", "build", "dist", ".venv", "state", ".DS_Store")
FENCE_RE = re.compile(r"```bash\n(.*?)```", re.S)
# The label is left out so that the outer target of a badge (`[![...](image)](target)`) also matches
LINK_RE = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)|<img\s+[^>]*src=\"([^\"]+)\"")
# An absolute path only (not `{base}/home/docs`); `alice`, `bob` and `carol` are the names used in the documentation
HOME_PATH_RE = re.compile(r"(?<![\w}.~-])/(?:home|Users|localhome|data\d+)/(?!(?:alice|bob|carol)\b)[A-Za-z0-9_][\w.-]*")
# One prompt per scene of `examples/RULES.md`
SCENE_PROMPTS = {
    "dataset-split": "Compare the scaffold split with the random split",
    "virtual-screen": "Dock the fragment library and rank the hits",
}
# Files of an existing client profile, all created with mode 0600 in 0700 directories
CLIENT_PROFILE = {
    ".claude/settings.json": '{"permissions": {"allow": ["Bash(ls:*)"]}}\n',
    ".claude/skills/own-skill/SKILL.md": "# own-skill\n",
    ".codex/config.toml": 'model = "default"\n',
    ".codex/hooks.json": "{}\n",
    ".agents/skills/own-skill/SKILL.md": "# own-skill\n",
    ".gemini/config/hooks.json": "{}\n",
    ".gemini/config/skills.json": "{}\n",
}


def _copy_clean_tree(dst: str) -> None:
    shutil.copytree(REPO_ROOT, dst, ignore=shutil.ignore_patterns(*NOT_SHIPPED))


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def _tree_files(root: str) -> list[str]:
    return sorted(
        os.path.relpath(os.path.join(d, fn), root).replace(os.sep, "/") for d, _, fns in os.walk(root) for fn in fns
    )


def _link_targets(text: str) -> list[str]:
    """Return the relative link and image targets of a Markdown text."""
    targets = [m.group(1) or m.group(2) or "" for m in LINK_RE.finditer(text)]
    return [t for t in targets if t and "://" not in t and not t.startswith("mailto:")]


def check_doc_inventory(errors: list[str]) -> None:
    for rel in EXPECTED_DOCS:
        if not os.path.isfile(os.path.join(REPO_ROOT, rel)):
            errors.append(f"Missing expected documentation file: {rel}")
    for rel in RETIRED_V01_DOCS:
        if os.path.exists(os.path.join(REPO_ROOT, rel)):
            errors.append(f"Retired v0.1 documentation file still exists: {rel}")

    with open(os.path.join(REPO_ROOT, "skills/labmemo/SKILL.md"), encoding="utf-8") as fh:
        skill_lines = fh.read().splitlines()
    if len(skill_lines) > 55:
        errors.append(f"skills/labmemo/SKILL.md exceeds compact 55-line budget ({len(skill_lines)} lines)")


def check_cli_and_config_agreement(clean_dir: str, errors: list[str]) -> None:
    sys.path.insert(0, os.path.join(clean_dir, "src"))
    from labmemo.cli import PRIMARY_COMMANDS, build_parser
    from labmemo.config import KNOWN_CONFIG_KEYS, SHARED_ALLOWED_KEYS, _read_json_dict

    parser = build_parser()

    # 1. Every primary command & config key must appear in docs/reference.md and docs/reference.ja.md
    for ref_rel in ("docs/reference.md", "docs/reference.ja.md"):
        ref_txt = open(os.path.join(clean_dir, ref_rel), encoding="utf-8").read()
        for cmd in PRIMARY_COMMANDS:
            if f"`labmemo {cmd}`" not in ref_txt:
                errors.append(f"{ref_rel}: missing section for primary command `labmemo {cmd}`")
        for key in KNOWN_CONFIG_KEYS:
            if f"`{key}`" not in ref_txt:
                errors.append(f"{ref_rel}: missing personal config key `{key}`")
        for skey in SHARED_ALLOWED_KEYS - {"sources"}:
            if f"`{skey}`" not in ref_txt:
                errors.append(f"{ref_rel}: missing shared config key `{skey}`")

    # 2. Validate `examples/config.example.json` keys
    ex_cfg = _read_json_dict(os.path.join(clean_dir, "examples/config.example.json"))
    for k in ex_cfg:
        if k not in KNOWN_CONFIG_KEYS and k != "scenes":
            errors.append(f"examples/config.example.json contains undocumented key: {k!r}")

    # 3. Parse concrete `labmemo ...` invocations inside fenced bash blocks across all 7 docs!
    for rel in EXPECTED_DOCS:
        for block in FENCE_RE.findall(_read(clean_dir, rel)):
            for line in _labmemo_commands(block):
                # Skip grammar synopsis lines containing placeholders like <COMMAND>, {claude,...}, [QUERY ...]
                if any(tok in line for tok in ("<", "{", "[", "|", "...")):
                    continue
                argv = shlex.split(line, comments=True)[1:]
                try:
                    parser.parse_args(argv)
                except SystemExit as exc:
                    errors.append(f"{rel}: CLI example failed argparse validation ({exc.code}): {line!r}")


def _labmemo_commands(block: str) -> list[str]:
    """Return the `labmemo` command lines of a fenced block with line continuations joined."""
    lines = (ln.strip() for ln in block.replace("\\\n", " ").splitlines())
    return [ln for ln in lines if ln.startswith("labmemo ")]


def check_links(clean_dir: str, errors: list[str]) -> None:
    for rel in (*EXPECTED_DOCS, "examples/RULES.md"):
        for target in _link_targets(_read(clean_dir, rel)):
            resolved = os.path.normpath(os.path.join(clean_dir, os.path.dirname(rel), target))
            if not os.path.isfile(resolved):
                errors.append(f"{rel}: broken relative link/asset {target!r}")
            elif resolved.endswith(".svg"):
                try:
                    ET.parse(resolved)
                except ET.ParseError as exc:
                    errors.append(f"{rel}: invalid SVG XML in {target!r}: {exc}")


def check_versions(clean_dir: str, errors: list[str]) -> str:
    """Return the `pyproject.toml` version after comparing it with the package and the plugin manifests."""
    version = tomllib.loads(_read(clean_dir, "pyproject.toml"))["project"]["version"]
    found = {"src/labmemo/__init__.py": re.search(r'__version__ = "([^"]+)"', _read(clean_dir, "src/labmemo/__init__.py"))[1]}
    for rel in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
        found[rel] = json.loads(_read(clean_dir, rel))["version"]
    for rel in EXPECTED_DOCS[:2]:
        title = _read(clean_dir, rel).split("\n", 1)[0]
        found[f"{rel} (title)"] = (re.fullmatch(r"# `labmemo` skill v(\S+)", title) or [None, title])[1]
    errors.extend(f"{rel}: version {v} differs from pyproject.toml {version}" for rel, v in found.items() if v != version)
    return version


def check_leaks(root: str, errors: list[str]) -> int:
    """Scan every text file below ``root``; return the number of patterns read from ``LABMEMO_LEAK_PATTERNS``."""
    from labmemo.text import detect_secret

    private = [re.compile(ln.strip(), re.I) for ln in os.environ.get("LABMEMO_LEAK_PATTERNS", "").splitlines() if ln.strip()]
    for rel in _tree_files(root):
        try:
            content = _read(root, rel)
        except UnicodeDecodeError:
            continue
        m = HOME_PATH_RE.search(content)
        if m:
            errors.append(f"{rel}: home-directory path {m.group(0)!r}")
        # The tests hold key-shaped strings that the secret detector must catch
        sec = None if rel.startswith("tests/") else detect_secret(content)
        if sec:
            errors.append(f"{rel}: detected credential pattern ({sec})")
        for pat in private:
            m = pat.search(content) or pat.search(rel)
            if m:
                # The matched text stays out of the message because CI logs are public
                line = content.count("\n", 0, m.start()) + 1 if m.string is content else 0
                errors.append(f"{rel}:{line}: matches a private pattern of LABMEMO_LEAK_PATTERNS")
    return len(private)


# --- Documented commands and examples, executed in temporary homes ------------------------------------
def _new_home(path: str, *, profile: bool = True) -> str:
    os.makedirs(os.path.join(path, "tmp"), mode=0o700)
    os.chmod(path, 0o700)
    for rel, content in CLIENT_PROFILE.items() if profile else ():
        fpath = os.path.join(path, rel)
        cur = path
        for part in os.path.dirname(rel).split("/"):
            cur = os.path.join(cur, part)
            if not os.path.isdir(cur):
                os.mkdir(cur, 0o700)
        with open(fpath, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(fpath, 0o600)
    return path


def write_launcher(bin_dir: str) -> str:
    """Create a `labmemo` command in ``bin_dir`` that runs the package found on ``PYTHONPATH``."""
    os.makedirs(bin_dir)
    launcher = os.path.join(bin_dir, "labmemo")
    with open(launcher, "w", encoding="utf-8") as fh:
        fh.write(f'#!/bin/sh\nexec "{sys.executable}" -B -m labmemo "$@"\n')
    os.chmod(launcher, 0o755)
    return bin_dir


def _user_env(home: str, bin_dir: str, **extra: str) -> dict[str, str]:
    """Environment of a user who set nothing but HOME: labmemo and the clients use their default locations."""
    return dict(
        clean_env(),
        HOME=home,
        TMPDIR=os.path.join(home, "tmp"),
        PATH=bin_dir + os.pathsep + os.environ.get("PATH", os.defpath),
        PYTHONDONTWRITEBYTECODE="1",
        **extra,
    )


def _modes(roots: list[str]) -> dict[str, int]:
    paths = [p for r in roots for d, dns, fns in os.walk(r) for p in (d, *(os.path.join(d, n) for n in dns + fns))]
    return {p: stat.S_IMODE(os.lstat(p).st_mode) for p in paths if not os.path.islink(p)}


def _run_command(cmd: str, label: str, env: dict[str, str], roots: list[str], errors: list[str]) -> str | None:
    """Run ``cmd`` in a shell and compare the modes below ``roots``; return stdout, or None after a failure."""
    before = _modes(roots)
    proc = subprocess.run(
        ["/bin/sh", "-c", cmd], cwd=env["HOME"], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True
    )
    if proc.returncode != 0:
        errors.append(f"{label}: exit {proc.returncode}: {(proc.stderr or proc.stdout).strip()[-400:]}")
        return None
    after = _modes(roots)
    for path, mode in before.items():
        if path in after and after[path] != mode:
            errors.append(f"{label}: changed the mode of {path} from {mode:04o} to {after[path]:04o}")
    return proc.stdout


def _quick_starts(text: str) -> dict[str, list[str]]:
    """Return the documented `labmemo` commands of the solo user, the vault maintainer and a joining member."""
    found: dict[str, list[str]] = {"solo": [], "maintainer": [], "member": []}
    for block in FENCE_RE.findall(text):
        cmds = _labmemo_commands(block)
        if not cmds:
            continue
        if cmds[0].startswith("labmemo init"):
            found["maintainer" if "--shared" in cmds[0] else "solo"].extend(cmds)
        elif cmds[0].startswith("labmemo join"):
            found["member"].extend(cmds)
    return found


def check_quick_starts(clean_dir: str, tmp_root: str, bin_dir: str, errors: list[str]) -> None:
    for rel in QUICK_START_DOCS:
        base = os.path.join(tmp_root, "quick-start", rel.replace("/", "_"))
        shared = os.path.join(base, "shared")
        os.makedirs(shared)
        for role, cmds in _quick_starts(_read(clean_dir, rel)).items():
            if not cmds:
                errors.append(f"{rel}: no {role} quick start found")
                continue
            home = _new_home(os.path.join(base, role))
            env = _user_env(home, bin_dir, PYTHONPATH=os.path.join(clean_dir, "src"))
            for cmd in cmds:
                mapped = re.sub(r"(?<!\S)/shared(?=/)", shared, cmd)
                if any(re.search(r"(?:^|=)/(?!shared/)", arg) for arg in shlex.split(cmd, comments=True)):
                    errors.append(f"{rel}: `{cmd}` uses an absolute path that has no temporary counterpart")
                    break
                if _run_command(mapped, f"{rel}: {role} quick start: `{cmd.partition('  #')[0]}`", env, [home, shared], errors) is None:
                    break
            else:
                listing = _run_command("labmemo check && labmemo project list", f"{rel}: {role} check", env, [home, shared], errors)
                want = "solubility-qsar" if role == "solo" else "chem-lab/mol-prep"
                if listing is not None and want not in listing:
                    errors.append(f"{rel}: {role} quick start does not register {want}")


def check_shipped_example(clean_dir: str, tmp_root: str, bin_dir: str, errors: list[str]) -> None:
    home = _new_home(os.path.join(tmp_root, "example-home"))
    env = _user_env(home, bin_dir, PYTHONPATH=os.path.join(clean_dir, "src"))
    rules = _read(clean_dir, "examples/RULES.md")
    tsv = re.search(r"```tsv\n(.*?)```", rules, re.S)[1]
    project = os.path.join(home, "work", "solubility-qsar")
    os.makedirs(project)
    os.makedirs(os.path.join(home, ".config", "labmemo"))
    shutil.copy(os.path.join(clean_dir, "examples", "RULES.md"), os.path.join(home, "work", "RULES.md"))
    with open(os.path.join(home, "work", "scenes.tsv"), "w", encoding="utf-8") as fh:
        fh.write(tsv)
    shutil.copy(
        os.path.join(clean_dir, "examples", "config.example.json"), os.path.join(home, ".config", "labmemo", "config.json")
    )
    for row in tsv.splitlines()[1:]:
        name, *_, source = row.split("\t")
        section = source.partition("#")[2]
        body = re.search(rf"^## {re.escape(section)}\n(.*?)(?=^## |\Z)", rules, re.S | re.M)
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "session_id": f"example-{name}",
            "cwd": project,
            "prompt": SCENE_PROMPTS.get(name, name),
        }
        proc = subprocess.run(
            ["labmemo", "hook", "claude"], cwd=project, env=env, input=json.dumps(payload), capture_output=True, text=True
        )
        if body is None or not body[1].strip() or body[1].strip() not in proc.stdout:
            errors.append(f"examples/RULES.md: scene {name!r} does not deliver the rules of {source!r} through the hook")


def run_isolated_tests_and_bench(clean_dir: str, tmp_root: str, errors: list[str]) -> dict[str, object]:
    # Both runs inherit this HOME and state directory; every test uses its own, so nothing may appear here
    real_dot_labmemo = os.path.join(os.path.expanduser("~"), ".labmemo")
    had_real_dot_labmemo = os.path.exists(real_dot_labmemo)
    parent_home = os.path.join(tmp_root, "suite-home")
    os.makedirs(parent_home, mode=0o700)
    env = dict(private_env(parent_home), PYTHONPATH=os.path.join(clean_dir, "src"), PYTHONDONTWRITEBYTECODE="1")
    t0 = time.perf_counter()
    for run in (1, 2):
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
            cwd=clean_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            errors.append(f"Unit tests failed (run {run} of 2 with the same environment):\n{proc.stdout}\n{proc.stderr}")
            break
    unit_sec = time.perf_counter() - t0
    leaked = _tree_files(parent_home)
    if leaked:
        errors.append(
            f"Unit tests wrote into the inherited HOME or state directory: {', '.join(leaked[:8])} "
            "(derive the test class from `isolation.IsolatedTestCase`)"
        )
    if not had_real_dot_labmemo and os.path.exists(real_dot_labmemo):
        errors.append("Unit tests leaked files into real ~/.labmemo")

    # Benchmark warm `labmemo hook claude` subprocess latency
    with tempfile.TemporaryDirectory() as bench_td:
        cfg_p = os.path.join(bench_td, "config.json")
        proj_p = os.path.join(bench_td, "solubility-qsar")
        os.makedirs(proj_p)
        env_b = dict(
            private_env(bench_td),
            LABMEMO_CONFIG=cfg_p,
            PYTHONPATH=env["PYTHONPATH"],
            PYTHONDONTWRITEBYTECODE="1",
        )
        subprocess.run([sys.executable, "-B", "-m", "labmemo", "init"], cwd=clean_dir, env=env_b, check=True, capture_output=True)
        subprocess.run([sys.executable, "-B", "-m", "labmemo", "project", "add", proj_p], cwd=clean_dir, env=env_b, check=True, capture_output=True)
        subprocess.run([sys.executable, "-B", "-m", "labmemo", "check"], cwd=clean_dir, env=env_b, check=True, capture_output=True)

        payload = json.dumps(
            {"hook_event_name": "UserPromptSubmit", "session_id": "bench", "cwd": proj_p, "prompt": "check scaffold split"}
        )
        # 1. Measure in-process warm `handle_hook_event` latency (< 15 ms budget)
        from labmemo.config import load_workspace
        from labmemo.db import MemoDB
        from labmemo.hook import handle_hook_event, normalize_client_event

        with mock.patch.dict(os.environ, env_b, clear=True):
            ws_b = load_workspace(cfg_p, cwd=proj_p)
            ev_b = normalize_client_event("claude", json.loads(payload))
            inproc_ms_list: list[float] = []
            with MemoDB(ws_b) as db_b:
                handle_hook_event(ws_b, db_b, ev_b)
                for _ in range(7):
                    t_i0 = time.perf_counter()
                    handle_hook_event(ws_b, db_b, ev_b)
                    inproc_ms_list.append((time.perf_counter() - t_i0) * 1000.0)
            inproc_ms_list.sort()
            inproc_median_ms = inproc_ms_list[len(inproc_ms_list) // 2]

        if inproc_median_ms > 15.0:
            errors.append(f"In-process warm hook median {inproc_median_ms:.2f} ms exceeded 15 ms budget")

        # 2. Measure warm subprocess hook overhead above host Python stdlib (`json, re, sqlite3, runpy`) startup
        base_times: list[float] = []
        for _ in range(5):
            b0 = time.perf_counter()
            subprocess.run(
                [sys.executable, "-S", "-B", "-c", "import json, re, sqlite3, runpy"],
                cwd=clean_dir,
                env=env_b,
                capture_output=True,
                check=True,
            )
            base_times.append((time.perf_counter() - b0) * 1000.0)
        base_times.sort()
        py_base_ms = base_times[len(base_times) // 2]

        hook_cmd = [
            sys.executable,
            "-S",
            "-B",
            "-c",
            "from labmemo.__main__ import _fast_main; raise SystemExit(_fast_main())",
            "hook",
            "claude",
        ]
        for _ in range(2):
            subprocess.run(hook_cmd, cwd=clean_dir, env=env_b, input=payload, text=True, capture_output=True, check=True)
        times_ms: list[float] = []
        for _ in range(5):
            s0 = time.perf_counter()
            subprocess.run(hook_cmd, cwd=clean_dir, env=env_b, input=payload, text=True, capture_output=True, check=True)
            times_ms.append((time.perf_counter() - s0) * 1000.0)
        times_ms.sort()
        median_ms = times_ms[len(times_ms) // 2]
        overhead_ms = max(0.0, median_ms - py_base_ms)
        if overhead_ms > 120.0:
            errors.append(
                f"Warm hook subprocess overhead {overhead_ms:.1f} ms (total {median_ms:.1f} ms - stdlib {py_base_ms:.1f} ms) exceeded 120 ms budget"
            )

    return {
        "unit_test_seconds": round(unit_sec, 2),
        "inproc_hook_ms": round(inproc_median_ms, 2),
        "warm_hook_median_ms": round(median_ms, 1),
        "warm_hook_overhead_ms": round(overhead_ms, 1),
        "test_stderr_tail": proc.stderr.strip().splitlines()[-3:],
    }


# --- Built artifacts -----------------------------------------------------------------------------------
def pin_readme_links(text: str, repository: str, ref: str) -> str:
    """Return ``text`` with every relative link and image replaced by its absolute URL at ``ref``."""
    raw = repository.replace("https://github.com/", "https://raw.githubusercontent.com/")

    def absolute(m: re.Match[str]) -> str:
        if not _link_targets(m.group(0)):
            return m.group(0)
        num, base = (2, raw) if m.group(2) else (1, f"{repository}/blob")
        start, end = m.start(num) - m.start(), m.end(num) - m.start()
        return f"{m.group(0)[:start]}{base}/{ref}/{m.group(num)}{m.group(0)[end:]}"

    return LINK_RE.sub(absolute, text)


def _client_files(home: str) -> dict[str, str]:
    dirs = (".claude", ".codex", ".agents", ".gemini")
    rels = [f"{d}/{rel}" for d in dirs for rel in _tree_files(os.path.join(home, d))]
    return {rel: _read(home, rel) for rel in rels if not rel.endswith((".bak", ".lock"))}


def _check_installed(artifact: str, version: str, tmp_root: str, errors: list[str]) -> None:
    """Install ``artifact`` into a new virtual environment and run init, setup twice and uninstall in a new HOME."""
    name = os.path.basename(artifact)
    work = os.path.join(tmp_root, name)
    home = _new_home(os.path.join(work, "home"), profile=False)
    venv.create(os.path.join(work, "venv"), with_pip=True)
    bin_dir = os.path.join(work, "venv", "bin")
    env = _user_env(home, bin_dir)

    def run(cmd: str) -> str | None:
        return _run_command(cmd, f"{name}: `{cmd}`", env, [home], errors)

    if run(f"python -m pip install --quiet --disable-pip-version-check {shlex.quote(os.path.abspath(artifact))}") is None:
        return
    shown = run("labmemo --version")
    if shown is not None and shown.strip() != f"labmemo {version}":
        errors.append(f"{name}: `labmemo --version` prints {shown.strip()!r}, expected {version}")
    for cmd in ("labmemo init", "labmemo project add ~/work/solubility-qsar", "labmemo setup all"):
        if run(cmd) is None:
            return
    if _client_files(home):
        errors.append(f"{name}: the setup preview wrote client files: {sorted(_client_files(home))}")
    if run("labmemo setup all --apply") is None:
        return
    first = _client_files(home)
    skill = _read(REPO_ROOT, "skills/labmemo/SKILL.md")
    for rel in (".claude/skills", ".agents/skills", ".gemini/config/skills"):
        if first.get(f"{rel}/labmemo/SKILL.md") != skill:
            errors.append(f"{name}: `labmemo setup all --apply` did not install ~/{rel}/labmemo/SKILL.md")
    if run("labmemo setup all --apply") is None or run("labmemo check") is None:
        return
    second = _client_files(home)
    changed = sorted(rel for rel in first.keys() | second.keys() if first.get(rel) != second.get(rel))
    if changed:
        errors.append(f"{name}: a second `labmemo setup all --apply` changed {changed}")
    if run("labmemo setup all --uninstall --apply") is None:
        return
    left = sorted(rel for rel, txt in _client_files(home).items() if "labmemo hook" in txt or "/labmemo/" in rel)
    if left:
        errors.append(f"{name}: `labmemo setup all --uninstall --apply` left {left}")
    if not os.path.isfile(os.path.join(home, "work", "solubility-qsar", "DECISIONS.md")):
        errors.append(f"{name}: uninstall removed the project records")


def check_dist(dist_dir: str, tag: str | None, errors: list[str]) -> None:
    version = check_versions(REPO_ROOT, errors)
    if tag is not None and tag != f"v{version}":
        errors.append(f"Release tag {tag!r} does not match the package version {version} (expected 'v{version}')")
    wheel, sdist = f"labmemo-{version}-py3-none-any.whl", f"labmemo-{version}.tar.gz"
    if sorted(os.listdir(dist_dir)) != sorted((wheel, sdist)):
        errors.append(f"{dist_dir} holds {sorted(os.listdir(dist_dir))}, expected {sorted((wheel, sdist))}")
        return

    with zipfile.ZipFile(os.path.join(dist_dir, wheel)) as zf:
        metadata = email.message_from_bytes(zf.read(f"labmemo-{version}.dist-info/METADATA"))
        licenses = {os.path.basename(n) for n in zf.namelist() if ".dist-info/" in n}
    if metadata["Version"] != version:
        errors.append(f"{wheel}: metadata version {metadata['Version']} differs from pyproject.toml {version}")
    if not {"LICENSE", "NOTICE"} <= licenses:
        errors.append(f"{wheel}: LICENSE or NOTICE is missing")
    relative = _link_targets(str(metadata.get_payload()))
    if relative:
        errors.append(f"{wheel}: relative links in the package description: {relative} (run --pin-readme-links first)")

    with tarfile.open(os.path.join(dist_dir, sdist)) as tf:
        packed = {n.partition("/")[2] for n in tf.getnames()}
    with tempfile.TemporaryDirectory(prefix="labmemo-dist-") as tmp_root:
        clean_dir = os.path.join(tmp_root, "pkg")
        _copy_clean_tree(clean_dir)
        # Git and GitHub settings are the only repository files without a use in the source distribution
        missing = [f for f in _tree_files(clean_dir) if f not in packed and not f.startswith((".git", ".github/"))]
        if missing:
            errors.append(f"{sdist}: missing {missing}")
        for artifact in (wheel, sdist):
            _check_installed(os.path.join(dist_dir, artifact), version, tmp_root, errors)


def check_repository(errors: list[str]) -> str:
    check_doc_inventory(errors)
    with tempfile.TemporaryDirectory(prefix="labmemo-verify-") as tmp_root:
        tmp_root = os.path.realpath(tmp_root)
        clean_dir = os.path.join(tmp_root, "pkg")
        _copy_clean_tree(clean_dir)
        bin_dir = write_launcher(os.path.join(tmp_root, "bin"))

        check_cli_and_config_agreement(clean_dir, errors)
        check_links(clean_dir, errors)
        check_versions(clean_dir, errors)
        private_patterns = check_leaks(clean_dir, errors)
        check_quick_starts(clean_dir, tmp_root, bin_dir, errors)
        check_shipped_example(clean_dir, tmp_root, bin_dir, errors)
        stats = run_isolated_tests_and_bench(clean_dir, tmp_root, errors)
    return (
        f"docs={len(EXPECTED_DOCS)}, unit_tests={stats['test_stderr_tail'][-1] if stats['test_stderr_tail'] else 'ok'} "
        f"(2 runs, {stats['unit_test_seconds']}s), private_patterns={private_patterns}, "
        f"inproc_hook={stats['inproc_hook_ms']}ms, "
        f"subproc_hook={stats['warm_hook_median_ms']}ms (overhead={stats['warm_hook_overhead_ms']}ms)"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify the labmemo repository or its built artifacts.")
    ap.add_argument("--dist", metavar="DIR", help="check the wheel and the source distribution in DIR")
    ap.add_argument("--tag", help="with --dist: release tag that must match the package version")
    ap.add_argument("--pin-readme-links", action="store_true", help="rewrite README.md for the package description")
    args = ap.parse_args()
    if args.tag is not None and not args.dist:
        ap.error("--tag needs --dist")

    if args.pin_readme_links:
        project = tomllib.loads(_read(REPO_ROOT, "pyproject.toml"))["project"]
        pinned = pin_readme_links(_read(REPO_ROOT, "README.md"), project["urls"]["Repository"], f"v{project['version']}")
        with open(os.path.join(REPO_ROOT, "README.md"), "w", encoding="utf-8") as fh:
            fh.write(pinned)
        return 0

    errors: list[str] = []
    if args.dist:
        check_dist(args.dist, args.tag, errors)
        summary = f"artifacts in {args.dist}, tag={args.tag or 'not given'}"
    else:
        summary = check_repository(errors)
    if errors:
        sys.stderr.write("verify.py FAILED:\n" + "\n".join(f"  - {e}" for e in errors) + "\n")
        return 1
    print(f"verify.py OK: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
