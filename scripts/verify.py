#!/usr/bin/env python3
"""Self-verification for labmemo (`python scripts/verify.py`).

Checks performed:
1. Copies the repository outside `.git` and runs the full isolated unit test suite twice.
2. Verifies version consistency across `pyproject.toml`, `labmemo.__version__`, plugin manifests, and `README*.md`.
3. Verifies core description strings across `pyproject.toml` and `labmemo.cli.CLI_DESCRIPTION`.
4. Verifies every relative Markdown link across all 7 docs (`README*.md`, `docs/*.md`, `skills/labmemo/SKILL.md`).
5. Scans every shipped file for personal home paths, credentials, or custom `LABMEMO_LEAK_PATTERNS`.
6. Benchmarks warm `labmemo hook start` latency (<= 500 ms in isolated subprocess).
7. With `--dist DIR [--tag TAG]`, installs built wheel & sdist outside the tree and runs smoke CLI/hook checks.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import venv
import zipfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(REPO_ROOT, "tests"))
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

from isolation import clean_env, private_env  # noqa: E402
from labmemo.text import detect_secret  # noqa: E402

EXPECTED_DOCS = (
    "README.md",
    "README.ja.md",
    "docs/guide.md",
    "docs/guide.ja.md",
    "docs/reference.md",
    "docs/reference.ja.md",
    "skills/labmemo/SKILL.md",
)
NOT_SHIPPED = (".git", "__pycache__", "*.pyc", "*.egg-info", "build", "dist", ".venv", "state", ".DS_Store")
LINK_RE = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)|<img\s+[^>]*src=\"([^\"]+)\"")
HOME_PATH_RE = re.compile(r"(?<![\w}.~-])/(?:home|Users|localhome|data\d+)/(?!(?:alice|bob|carol|user)\b)[A-Za-z0-9_][\w.-]*")


def _copy_clean_tree(dst: str) -> None:
    shutil.copytree(REPO_ROOT, dst, ignore=shutil.ignore_patterns(*NOT_SHIPPED))


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def check_versions_and_docs(errors: list[str]) -> str:
    pyproj = tomllib.loads(_read(REPO_ROOT, "pyproject.toml"))
    ver = pyproj["project"]["version"]
    desc = pyproj["project"]["description"]
    if desc != "Shared cross-project memory for AI agents across research, development, business, administrative, and operational workflows":
        errors.append(f"pyproject.toml description changed unexpectedly: {desc!r}")

    import labmemo
    from labmemo.cli import CLI_DESCRIPTION

    expected_plugin_desc = (
        "Lets the AI agents of an individual or team record and recall a shared memory of "
        "decisions, rules, know-how, and documents across research, development, business, administrative, and operational projects."
    )
    if labmemo.__version__ != ver:
        errors.append(f"__version__ ({labmemo.__version__}) != pyproject.toml ({ver})")
    if CLI_DESCRIPTION != expected_plugin_desc:
        errors.append(f"CLI_DESCRIPTION changed unexpectedly: {CLI_DESCRIPTION!r}")

    for manifest in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
        data = json.loads(_read(REPO_ROOT, manifest))
        if data.get("version") != ver:
            errors.append(f"{manifest} version {data.get('version')!r} != {ver!r}")
        if data.get("description") != expected_plugin_desc:
            errors.append(f"{manifest} description changed unexpectedly: {data.get('description')!r}")
    mp_path = ".claude-plugin/marketplace.json"
    mp_data = json.loads(_read(REPO_ROOT, mp_path))
    if mp_data.get("name") != "t-0hmura":
        errors.append(f"{mp_path} name {mp_data.get('name')!r} != 't-0hmura'")
    if mp_data.get("description") != expected_plugin_desc:
        errors.append(f"{mp_path} description changed unexpectedly: {mp_data.get('description')!r}")
    for entry in mp_data.get("plugins") or []:
        if isinstance(entry, dict) and entry.get("description") != expected_plugin_desc:
            errors.append(f"{mp_path} plugin description changed unexpectedly: {entry.get('description')!r}")
    agents_mp_path = ".agents/plugins/marketplace.json"
    agents_mp_data = json.loads(_read(REPO_ROOT, agents_mp_path))
    if agents_mp_data.get("name") != "t-0hmura":
        errors.append(f"{agents_mp_path} name {agents_mp_data.get('name')!r} != 't-0hmura'")

    for rel in ("README.md", "README.ja.md"):
        h1_line = next((ln.strip() for ln in _read(REPO_ROOT, rel).splitlines() if ln.startswith("# ")), "")
        expected = "# `labmemo` skill"
        if h1_line != expected:
            errors.append(f"{rel} title {h1_line!r} != {expected!r}")

    for rel in EXPECTED_DOCS:
        full = os.path.join(REPO_ROOT, rel)
        if not os.path.isfile(full):
            errors.append(f"Missing doc: {rel}")
            continue
        text = _read(full)
        for m in LINK_RE.finditer(text):
            target = m.group(1) or m.group(2) or ""
            if not target or "://" in target or target.startswith("mailto:"):
                continue
            resolved = os.path.normpath(os.path.join(os.path.dirname(full), target))
            if not os.path.exists(resolved):
                errors.append(f"{rel}: broken relative link {target!r}")
    return ver


def check_leaks(errors: list[str]) -> None:
    extra_raw = os.environ.get("LABMEMO_LEAK_PATTERNS", "").strip()
    extra_pats = [re.compile(ln) for ln in extra_raw.splitlines() if ln.strip()]
    for root, dirs, files in os.walk(REPO_ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "build", "dist", ".venv")]
        for fn in files:
            if fn == ".git" or fn.endswith((".pyc", ".png", ".pdf", ".sqlite")):
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, REPO_ROOT).replace("\\", "/")
            if rel in ("scripts/verify.py", "tests/test_okf_and_config.py", "tests/test_hook_and_cli.py"):
                continue
            try:
                text = _read(full)
            except UnicodeDecodeError:
                continue
            if m := HOME_PATH_RE.search(text):
                errors.append(f"{rel}: personal home path leak {m.group(0)!r}")
            if sec := detect_secret(text):
                errors.append(f"{rel}: credential-like token ({sec})")
            for pat in extra_pats:
                if m := pat.search(text):
                    errors.append(f"{rel}: matched LABMEMO_LEAK_PATTERNS {m.group(0)!r}")


def run_isolated_tests_and_bench(errors: list[str]) -> None:
    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = os.path.realpath(raw_tmp)
        copy = os.path.join(tmp, "repo")
        home = os.path.join(tmp, "home")
        os.makedirs(home, mode=0o700)
        _copy_clean_tree(copy)
        env = dict(private_env(home), PYTHONPATH=os.pathsep.join([os.path.join(copy, "src"), copy]))
        for run_no in (1, 2):
            res = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", os.path.join(copy, "tests")],
                cwd=copy,
                env=env,
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                errors.append(f"Isolated unittest run {run_no} failed:\n{res.stdout}\n{res.stderr}")
                return
        # Warm hook benchmark (in isolated home)
        work = os.path.join(tmp, "proj")
        os.makedirs(work)
        subprocess.run([sys.executable, "-m", "labmemo", "init"], env=env, check=True, capture_output=True)
        subprocess.run([sys.executable, "-m", "labmemo", "project", "add", "bench", "--dir", work], env=env, check=True, capture_output=True)
        payload = json.dumps({"source": "startup", "cwd": work})
        # Warm-up
        subprocess.run([sys.executable, "-m", "labmemo", "hook", "start"], input=payload, env=env, check=True, capture_output=True, text=True)
        t0 = time.perf_counter()
        res = subprocess.run([sys.executable, "-m", "labmemo", "hook", "start"], input=payload, env=env, check=True, capture_output=True, text=True)
        dt_ms = (time.perf_counter() - t0) * 1000
        if "bench" not in res.stdout:
            errors.append("Benchmark hook start did not emit project header")
        limit_ms = 2000 if os.name == "nt" else 500
        if dt_ms > limit_ms:
            errors.append(f"Warm hook start took {dt_ms:.1f} ms (> {limit_ms} ms limit)")
        else:
            print(f"OK: isolated tests (2x) + warm hook start ({dt_ms:.1f} ms)")


def pin_readme_links() -> None:
    ver = tomllib.loads(_read(REPO_ROOT, "pyproject.toml"))["project"]["version"]
    tag = f"v{ver}"
    blob_base = f"https://github.com/t-0hmura/labmemo/blob/{tag}/"
    raw_base = f"https://raw.githubusercontent.com/t-0hmura/labmemo/{tag}/"
    p = os.path.join(REPO_ROOT, "README.md")
    text = _read(p)

    def _sub(m: re.Match[str]) -> str:
        target = m.group(1) or m.group(2) or ""
        if not target or "://" in target or target.startswith(("#", "mailto:")):
            return m.group(0)
        if m.group(2):
            return m.group(0).replace(f'src="{target}"', f'src="{raw_base}{target}"')
        return m.group(0).replace(f"({target})", f"({blob_base}{target})")

    updated = LINK_RE.sub(_sub, text)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(updated)


def verify_dist(dist_dir: str, tag: str | None) -> int:
    ver = tomllib.loads(_read(REPO_ROOT, "pyproject.toml"))["project"]["version"]
    if tag and tag.lstrip("v") != ver:
        print(f"ERROR: tag {tag!r} != version {ver!r}", file=sys.stderr)
        return 1
    wheels = [os.path.join(dist_dir, f) for f in os.listdir(dist_dir) if f.endswith(".whl")]
    sdists = [os.path.join(dist_dir, f) for f in os.listdir(dist_dir) if f.endswith(".tar.gz")]
    if not wheels or not sdists:
        print(f"ERROR: expected wheel and sdist in {dist_dir}", file=sys.stderr)
        return 1
    with zipfile.ZipFile(wheels[0]) as zf:
        if not any(n.endswith("labmemo/okf.py") for n in zf.namelist()):
            print("ERROR: wheel missing labmemo/okf.py", file=sys.stderr)
            return 1
    with tarfile.open(sdists[0]) as tf:
        if not any(n.endswith("src/labmemo/okf.py") for n in tf.getnames()):
            print("ERROR: sdist missing src/labmemo/okf.py", file=sys.stderr)
            return 1
    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = os.path.realpath(raw_tmp)
        for kind, artifact in (("wheel", wheels[0]), ("sdist", sdists[0])):
            vdir = os.path.join(tmp, f"venv-{kind}")
            home = os.path.join(tmp, f"home-{kind}")
            work = os.path.join(tmp, f"work-{kind}")
            os.makedirs(home, mode=0o700)
            os.makedirs(work, mode=0o700)
            venv.create(vdir, with_pip=True)
            bin_dir = "Scripts" if os.name == "nt" else "bin"
            py = os.path.join(vdir, bin_dir, "python.exe" if os.name == "nt" else "python")
            cli = os.path.join(vdir, bin_dir, "labmemo.exe" if os.name == "nt" else "labmemo")
            env = private_env(home)
            subprocess.run([py, "-m", "pip", "install", "--quiet", artifact], env=env, check=True)
            out = subprocess.run([cli, "--version"], env=env, check=True, capture_output=True, text=True).stdout.strip()
            if out != f"labmemo {ver}":
                print(f"ERROR: {kind} installed version {out!r} != 'labmemo {ver}'", file=sys.stderr)
                return 1
            subprocess.run([cli, "setup", "--client", "all"], env=env, check=True, capture_output=True)
            subprocess.run([cli, "project", "add", "smoke", "--dir", work], env=env, check=True, capture_output=True)
            subprocess.run([cli, "check"], env=env, check=True, capture_output=True)
            skill_out = subprocess.run([cli, "skill-path"], env=env, check=True, capture_output=True, text=True).stdout.strip()
            if not os.path.isfile(skill_out) or not skill_out.endswith("SKILL.md"):
                print(f"ERROR: {kind} installed skill-path invalid: {skill_out!r}", file=sys.stderr)
                return 1
            hook_res = subprocess.run(
                [cli, "hook", "start"],
                input=json.dumps({"source": "startup", "cwd": work}),
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            if "smoke" not in hook_res.stdout:
                print(f"ERROR: {kind} hook start did not emit project header", file=sys.stderr)
                return 1
    print(f"OK: dist verification (wheel + sdist + hook) passed for labmemo {ver}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pin-readme-links", action="store_true")
    ap.add_argument("--dist", default="")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    if args.pin_readme_links:
        pin_readme_links()
        return 0
    if args.dist:
        return verify_dist(args.dist, args.tag or None)
    errors: list[str] = []
    ver = check_versions_and_docs(errors)
    check_leaks(errors)
    run_isolated_tests_and_bench(errors)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"ALL CHECKS PASSED for labmemo v{ver}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
