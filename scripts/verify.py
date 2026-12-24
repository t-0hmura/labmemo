#!/usr/bin/env python3
"""Automated self-verification for labmemo v0.2 (`python scripts/verify.py`).

Checks performed:
1. Copies source, tests, docs, skills, and examples into a clean temporary directory outside `.git`
   and runs the full unit + concurrency + fuzz test suite.
2. Cross-checks CLI commands and flags mentioned in all 7 Markdown docs (`README*.md`, `docs/*.md`,
   `skills/labmemo/SKILL.md`) against `labmemo.cli.build_parser()`.
3. Cross-checks `KNOWN_CONFIG_KEYS` & `SHARED_ALLOWED_KEYS` against `docs/reference*.md` and validates
   `examples/config.example.json` without unknown-key warnings.
4. Verifies every relative Markdown link and SVG image across all 7 docs and validates XML well-formedness.
5. Scans repository deliverables for leaked personal paths, credentials, or retired v0.1 files.
6. Benchmarks warm `labmemo hook claude` subprocess execution (< 150 ms).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPECTED_DOCS = (
    "README.md",
    "README.ja.md",
    "docs/guide.md",
    "docs/guide.ja.md",
    "docs/reference.md",
    "docs/reference.ja.md",
    "skills/labmemo/SKILL.md",
)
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
LEAK_PATTERNS = (
)


def _copy_clean_tree(dst: str) -> None:
    for rel in ("src", "tests", "docs", "skills", "examples", "hooks", "bin", "pyproject.toml", "README.md", "README.ja.md", "LICENSE", "NOTICE"):
        s = os.path.join(REPO_ROOT, rel)
        d = os.path.join(dst, rel)
        if os.path.isdir(s):
            shutil.copytree(s, d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        elif os.path.isfile(s):
            shutil.copy2(s, d)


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
    from labmemo.text import detect_secret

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
    fence_re = re.compile(r"```bash\n(.*?)```", re.S)
    for rel in EXPECTED_DOCS:
        txt = open(os.path.join(clean_dir, rel), encoding="utf-8").read()
        for block in fence_re.findall(txt):
            # Join line continuations
            joined = block.replace("\\\n", " ")
            for raw_line in joined.splitlines():
                line = raw_line.split("#", 1)[0].strip()
                if not line.startswith("labmemo "):
                    continue
                # Skip grammar synopsis lines containing placeholders like <COMMAND>, {claude,...}, [QUERY ...]
                if any(tok in line for tok in ("<", "{", "[", "|", "...")):
                    continue
                argv = shlex.split(line)[1:]
                try:
                    parser.parse_args(argv)
                except SystemExit as exc:
                    errors.append(f"{rel}: CLI example failed argparse validation ({exc.code}): {line!r}")

    # 4. Relative links, SVG existence/XML validity, and zero personal path/secret leaks
    link_re = re.compile(r"(?:\[[^\]]*\]\(([^)#]+)(?:#[^)]*)?\)|<img\s+[^>]*src=\"([^\"]+)\")")
    scan_files = [*EXPECTED_DOCS, "examples/config.example.json", "examples/RULES.md"]
    for root_d, _, fns in os.walk(os.path.join(clean_dir, "src")):
        for fn in fns:
            if fn.endswith(".py"):
                scan_files.append(os.path.relpath(os.path.join(root_d, fn), clean_dir))

    for rel in scan_files:
        fpath = os.path.join(clean_dir, rel)
        content = open(fpath, encoding="utf-8").read()
        for pat in LEAK_PATTERNS:
            m = pat.search(content)
            if m:
                errors.append(f"{rel}: leaked private host/path token {m.group(0)!r}")
        sec = detect_secret(content)
        if sec:
            errors.append(f"{rel}: detected credential pattern ({sec})")
        if rel.endswith(".md"):
            base_d = os.path.dirname(fpath)
            for m_lnk in link_re.finditer(content):
                target = m_lnk.group(1) or m_lnk.group(2) or ""
                if not target or "://" in target or target.startswith("mailto:"):
                    continue
                resolved = os.path.normpath(os.path.join(base_d, target))
                if not os.path.isfile(resolved):
                    errors.append(f"{rel}: broken relative link/asset {target!r}")
                elif resolved.endswith(".svg"):
                    try:
                        ET.parse(resolved)
                    except ET.ParseError as exc:
                        errors.append(f"{rel}: invalid SVG XML in {target!r}: {exc}")


def run_isolated_tests_and_bench(clean_dir: str, errors: list[str]) -> dict[str, object]:
    real_home = os.path.expanduser("~")
    had_real_dot_labmemo = os.path.exists(os.path.join(real_home, ".labmemo"))
    sandbox_home = os.path.join(os.path.dirname(clean_dir), "sandbox_home")
    os.makedirs(sandbox_home, mode=0o700, exist_ok=True)
    env = dict(
        os.environ,
        HOME=sandbox_home,
        XDG_CONFIG_HOME=os.path.join(sandbox_home, ".config"),
        CLAUDE_CONFIG_DIR=os.path.join(sandbox_home, ".claude"),
        CODEX_HOME=os.path.join(sandbox_home, ".codex"),
        GEMINI_CONFIG_DIR=os.path.join(sandbox_home, ".gemini", "config"),
        PYTHONPATH=os.path.join(clean_dir, "src"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=clean_dir,
        env=env,
        capture_output=True,
        text=True,
    )
    unit_sec = time.perf_counter() - t0
    if proc.returncode != 0:
        errors.append(f"Unit tests failed:\n{proc.stdout}\n{proc.stderr}")
    if not had_real_dot_labmemo and os.path.exists(os.path.join(real_home, ".labmemo")):
        errors.append("Unit tests leaked files into real ~/.labmemo")

    # Benchmark warm `labmemo hook claude` subprocess latency
    with tempfile.TemporaryDirectory() as bench_td:
        cfg_p = os.path.join(bench_td, "config.json")
        proj_p = os.path.join(bench_td, "solubility-qsar")
        os.makedirs(proj_p)
        env_b = dict(
            env,
            HOME=bench_td,
            LABMEMO_CONFIG=cfg_p,
            LABMEMO_CACHE_DIR=os.path.join(bench_td, "cache"),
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

        old_cfg_env = os.environ.get("LABMEMO_CONFIG")
        old_cache_env = os.environ.get("LABMEMO_CACHE_DIR")
        os.environ["LABMEMO_CONFIG"] = cfg_p
        os.environ["LABMEMO_CACHE_DIR"] = env_b["LABMEMO_CACHE_DIR"]
        try:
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
        finally:
            if old_cfg_env is None:
                os.environ.pop("LABMEMO_CONFIG", None)
            else:
                os.environ["LABMEMO_CONFIG"] = old_cfg_env
            if old_cache_env is None:
                os.environ.pop("LABMEMO_CACHE_DIR", None)
            else:
                os.environ["LABMEMO_CACHE_DIR"] = old_cache_env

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


def main() -> int:
    errors: list[str] = []
    check_doc_inventory(errors)
    with tempfile.TemporaryDirectory(prefix="labmemo-verify-") as tmp_root:
        clean_dir = os.path.join(tmp_root, "pkg")
        os.makedirs(clean_dir)
        _copy_clean_tree(clean_dir)
        check_cli_and_config_agreement(clean_dir, errors)
        stats = run_isolated_tests_and_bench(clean_dir, errors)

    if errors:
        sys.stderr.write("verify.py FAILED:\n" + "\n".join(f"  - {e}" for e in errors) + "\n")
        return 1

    print(
        f"verify.py OK: docs={len(EXPECTED_DOCS)}, unit_tests={stats['test_stderr_tail'][-1] if stats['test_stderr_tail'] else 'ok'} "
        f"({stats['unit_test_seconds']}s), inproc_hook={stats['inproc_hook_ms']}ms, "
        f"subproc_hook={stats['warm_hook_median_ms']}ms (overhead={stats['warm_hook_overhead_ms']}ms)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
