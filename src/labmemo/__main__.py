"""Entry point for ``python -m labmemo`` with zero-overhead fast hook dispatch."""

from __future__ import annotations

import sys


def _fast_main() -> int:
    argv = sys.argv[1:]
    cfg: str | None = None
    sp: str | None = None
    i = 0
    while i < len(argv):
        if argv[i] == "--config" and i + 1 < len(argv):
            cfg = argv[i + 1]
            i += 2
        elif argv[i] == "--space" and i + 1 < len(argv):
            sp = argv[i + 1]
            i += 2
        else:
            break
    rest = argv[i:]
    if len(rest) == 2 and rest[0] == "hook" and rest[1] in ("claude", "codex", "agy"):
        from .hook import run_hook_cli

        return run_hook_cli(rest[1], config_path=cfg, space=sp)
    from .cli import main

    return main(argv)


if __name__ == "__main__":
    raise SystemExit(_fast_main())
