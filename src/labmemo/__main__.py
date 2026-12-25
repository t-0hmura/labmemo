"""Entry point for ``python -m labmemo`` with zero-overhead fast hook dispatch."""

from __future__ import annotations

import sys


def _fast_main() -> int:
    from .hook import run_hook_cli, split_global_options

    argv = sys.argv[1:]
    i, cfg, sp = split_global_options(argv)
    rest = argv[i:]
    if len(rest) == 2 and rest[0] == "hook" and rest[1] in ("claude", "codex", "agy"):
        return run_hook_cli(rest[1], config_path=cfg, space=sp)
    from .cli import main

    return main(argv)


if __name__ == "__main__":
    raise SystemExit(_fast_main())
