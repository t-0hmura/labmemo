---
name: verify
description: Verify changes to the labmemo repository before committing or opening a pull request. Runs the isolated parallel test suite, checks CLI/documentation coverage and relative Markdown links, scans for accidental credentials or machine-specific paths, and measures warm hook latency.
---

# verify

Run `scripts/verify.py` in an external temporary copy of the working tree (without `.git` or hard links) so tests never mutate a live workspace or share environment variables with the running session.

## Procedure

1. Copy the repository tree (excluding `.git` and `__pycache__`) to a fresh temporary directory and run `scripts/verify.py`:

```bash
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
tar -C /path/to/labmemo --exclude='.git' --exclude='__pycache__' -cf - . | tar -C "$tmp" -xf -
python3 "$tmp/scripts/verify.py" --hook-budget-ms 100
```

2. Confirm that every step prints `[OK]`:
   - `unit tests`: all `tests/test_*.py` modules pass with isolated environment variables and temporary directories.
   - `CLI, cache keys & hygiene`: every public subcommand appears in `docs/reference.md` and `docs/reference.ja.md`, `Words.CACHE_KEYS` preserves cache stability across message edits, and no credentials or private paths appear in tracked files.
   - `Markdown relative links`: every relative link and image path in `README*.md`, `docs/*.md`, and `skills/labmemo/SKILL.md` resolves.
   - `hook warm latency`: median warm `labmemo hook claude` net overhead above Python interpreter startup stays within the 100 ms budget.

3. If `pypdf` is available in the Python environment, also verify the PDF extraction path:

```bash
PYTHONPATH="$tmp/src:$tmp/tests" python3 -B -m unittest tests.test_fulltext
```

Do not report a change as complete while any step prints `[FAIL]`.
