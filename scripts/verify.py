#!/usr/bin/env python3
"""Self-verification runner for labmemo: parallel unit tests, CLI/docs/link checks, secret scan and hook latency."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import glob
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LINK_RE = re.compile(r'!?\[[^\]]*\]\(([^)]+)\)|src="([^"]+)"')
TEST_COUNT_RE = re.compile(r"Ran (\d+) tests? in ([0-9.]+)s")
PRIVATE_PATH_RE = re.compile(r"/(?:home|Users)/(?!alice\b|bob\b|user\b)[a-z0-9_.-]+/|/data[0-9]+/[a-z0-9_.-]+/")


def clean_env(tmpdir):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("LABMEMO_", "RESEARCH_MEM_", "HARNESS_", "CLAUDE_", "CODEX_", "ANTIGRAVITY_"))}
    src = os.path.join(ROOT, "src")
    tests = os.path.join(ROOT, "tests")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join([p for p in (src, tests, existing) if p])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["TMPDIR"] = tmpdir
    return env


def run_one_test_module(mod, base_tmp):
    tdir = tempfile.mkdtemp(prefix=mod + "-", dir=base_tmp)
    try:
        t0 = time.monotonic()
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", f"tests.{mod}"],
            cwd=ROOT,
            env=clean_env(tdir),
            capture_output=True,
            text=True,
        )
        dt = time.monotonic() - t0
        m = TEST_COUNT_RE.search(proc.stderr or "")
        count = int(m.group(1)) if m else 0
        return mod, proc.returncode, count, dt, (proc.stdout + "\n" + proc.stderr).strip()
    finally:
        shutil.rmtree(tdir, ignore_errors=True)


def check_tests(workers):
    files = sorted(glob.glob(os.path.join(ROOT, "tests", "test_*.py")))
    mods = [os.path.splitext(os.path.basename(p))[0] for p in files]
    base_tmp = tempfile.mkdtemp(prefix="labmemo-verify-")
    t0 = time.monotonic()
    failures = []
    total_tests = 0
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(run_one_test_module, m, base_tmp): m for m in mods}
            for fut in as_completed(futs):
                mod, rc, count, _, out = fut.result()
                total_tests += count
                if rc != 0:
                    failures.append(f"tests.{mod} failed (exit {rc}):\n{out}")
    finally:
        shutil.rmtree(base_tmp, ignore_errors=True)
    elapsed = time.monotonic() - t0
    return failures, f"{total_tests} tests across {len(mods)} modules in {elapsed:.2f}s (workers={workers})"


def check_words_and_cli():
    sys.path.insert(0, os.path.join(ROOT, "src"))
    from labmemo import verify as lverify, words

    issues = []
    unknown = [k for k in words.CACHE_KEYS if k not in words._VALUES]
    if unknown:
        issues.append(f"CACHE_KEYS lists unknown words keys: {unknown}")

    base_en = words.load_words({"language": "en"})
    tweaked = words.load_words({"language": "en", "words": {"related_head": "Other decisions:"}})
    if base_en.cache_key != tweaked.cache_key:
        issues.append("Display-only word override unexpectedly changed Words.cache_key")

    structural = words.load_words({"language": "en", "words": {"must_heading": "Mandatory"}})
    if base_en.cache_key == structural.cache_key:
        issues.append("Structural word override did not change Words.cache_key")

    tdir = tempfile.mkdtemp(prefix="labmemo-cli-help-")
    try:
        help_proc = subprocess.run(
            [sys.executable, "-B", "-m", "labmemo", "--help"],
            cwd=ROOT, env=clean_env(tdir), capture_output=True, text=True,
        )
    finally:
        shutil.rmtree(tdir, ignore_errors=True)
    m_cmds = re.search(r"\{([a-z0-9_,-]+)\}", help_proc.stdout or "")
    if not m_cmds:
        issues.append("Could not extract CLI subcommands from `labmemo --help`")
        public_cmds = []
    else:
        internal = {"kg"}
        public_cmds = sorted(set(m_cmds.group(1).split(",")) - internal)
    for doc_rel in ("docs/reference.md", "docs/reference.ja.md"):
        doc_path = os.path.join(ROOT, doc_rel)
        text = open(doc_path, encoding="utf-8").read()
        for cmd in public_cmds:
            if not re.search(rf"`(?:labmemo\s+)?{re.escape(cmd)}\b", text):
                issues.append(f"{doc_rel}: missing CLI subcommand `{cmd}`")

    # Scan tracked/distributable Markdown and Python files for accidental credentials or private host paths.
    scan_paths = (
        glob.glob(os.path.join(ROOT, "*.md"))
        + glob.glob(os.path.join(ROOT, "docs", "*.md"))
        + glob.glob(os.path.join(ROOT, "docs", "figures", "*.svg"))
        + glob.glob(os.path.join(ROOT, "skills", "**", "*.md"), recursive=True)
        + glob.glob(os.path.join(ROOT, "examples", "*"))
        + glob.glob(os.path.join(ROOT, "src", "labmemo", "*.py"))
    )
    for path in sorted(scan_paths):
        if not os.path.isfile(path):
            continue
        rel = os.path.relpath(path, ROOT)
        content = open(path, encoding="utf-8").read()
        cred = lverify.credential(content)
        if cred:
            issues.append(f"{rel}: detected credential-like token ({cred[0]}: {cred[1]})")
        m = PRIVATE_PATH_RE.search(content)
        if m:
            issues.append(f"{rel}: contains machine-specific path `{m.group(0)}`")

    return issues, f"checked {len(public_cmds)} CLI commands, {len(words.CACHE_KEYS)} cache keys and {len(scan_paths)} files"


def check_markdown_links():
    md_files = (
        glob.glob(os.path.join(ROOT, "*.md"))
        + glob.glob(os.path.join(ROOT, "docs", "*.md"))
        + glob.glob(os.path.join(ROOT, "skills", "**", "*.md"), recursive=True)
    )
    issues = []
    checked = 0
    for md in sorted(md_files):
        base = os.path.dirname(md)
        rel_md = os.path.relpath(md, ROOT)
        in_fence = False
        for lineno, line in enumerate(open(md, encoding="utf-8"), 1):
            if line.lstrip().startswith(("```", "~~~")):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for m in LINK_RE.finditer(line):
                target = (m.group(1) or m.group(2) or "").strip()
                if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                target_path = target.split("#", 1)[0].split("?", 1)[0]
                if not target_path:
                    continue
                checked += 1
                resolved = os.path.normpath(os.path.join(base, target_path))
                if not os.path.exists(resolved):
                    issues.append(f"{rel_md}:{lineno}: broken relative link `{target}`")
    return issues, f"verified {checked} relative links across {len(md_files)} Markdown files"


def check_hook_latency(budget_ms):
    tdir = tempfile.mkdtemp(prefix="labmemo-hook-bench-")
    try:
        # Copy src into local tmpdir and precompile bytecode as in a real wheel/pipx installation,
        # and isolate HOME so no NFS user directory is scanned during latency measurement.
        local_src = os.path.join(tdir, "pkg", "src")
        shutil.copytree(os.path.join(ROOT, "src"), local_src)
        subprocess.run([sys.executable, "-m", "compileall", "-q", local_src], check=False)
        env = clean_env(tdir)
        env.pop("PYTHONDONTWRITEBYTECODE", None)
        env["HOME"] = os.path.join(tdir, "home")
        os.makedirs(env["HOME"], exist_ok=True)
        env["PYTHONPATH"] = local_src
        cfg = os.path.join(tdir, "config.json")
        proj = os.path.join(tdir, "demo")
        os.makedirs(proj, exist_ok=True)
        for args in (["init", "--store", os.path.join(tdir, "store")], ["add", proj, "--name", "demo"]):
            proc = subprocess.run(
                [sys.executable, "-m", "labmemo", "--config", cfg, *args],
                cwd=proj, env=env, capture_output=True, text=True,
            )
            if proc.returncode != 0:
                return [f"hook benchmark setup failed: {proc.stderr}"], ""
        payload = json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "session_id": "bench-session",
            "cwd": proj,
            "prompt": "Check the demo evaluation setup.",
        })
        # Measure interpreter startup on this filesystem so shared/NFS Python binaries do not make the check flaky.
        py_samples = []
        for i in range(6):
            t0 = time.monotonic()
            subprocess.run([sys.executable, "-c", "pass"], cwd=proj, env=env, capture_output=True)
            if i > 0:
                py_samples.append((time.monotonic() - t0) * 1000.0)
        py_med = statistics.median(py_samples)

        # Warm the reference index once, then measure 5 warm hook invocations.
        samples = []
        for i in range(6):
            t0 = time.monotonic()
            proc = subprocess.run(
                [sys.executable, "-m", "labmemo", "--config", cfg, "hook", "claude"],
                cwd=proj, env=env, input=payload, capture_output=True, text=True,
            )
            dt_ms = (time.monotonic() - t0) * 1000.0
            if proc.returncode != 0:
                return [f"hook invocation failed: {proc.stderr}"], ""
            if i > 0:
                samples.append(dt_ms)
        med = statistics.median(samples)
        net = max(0.0, med - py_med)
        issues = []
        if net > budget_ms:
            issues.append(f"warm hook net latency {net:.1f} ms (total {med:.1f} ms) exceeded budget {budget_ms:.1f} ms")
        return issues, f"net {net:.1f} ms (total {med:.1f} ms, python {py_med:.1f} ms, budget {budget_ms:.0f} ms)"
    finally:
        shutil.rmtree(tdir, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-j", "--workers", type=int, default=min(8, os.cpu_count() or 4),
                    help="parallel test worker processes (default: up to 8)")
    ap.add_argument("--skip-tests", action="store_true", help="run static and latency checks without unit tests")
    ap.add_argument("--hook-budget-ms", type=float, default=200.0,
                    help="maximum warm hook net latency above Python startup in milliseconds (default: 200; use 100 on local SSD)")
    args = ap.parse_args(argv)

    steps = []
    if not args.skip_tests:
        steps.append(("unit tests", lambda: check_tests(max(1, args.workers))))
    steps.extend([
        ("CLI, cache keys & hygiene", check_words_and_cli),
        ("Markdown relative links", check_markdown_links),
        ("hook warm latency", lambda: check_hook_latency(args.hook_budget_ms)),
    ])

    all_issues = []
    for label, fn in steps:
        issues, summary = fn()
        status = "OK" if not issues else "FAIL"
        print(f"[{status}] {label}" + (f" — {summary}" if summary else ""))
        for item in issues:
            print(f"  - {item}")
        all_issues.extend(issues)
    return 1 if all_issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
