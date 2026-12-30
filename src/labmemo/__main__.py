"""Fast CLI entrypoint: dispatches valid ``labmemo hook`` calls without loading full CLI modules."""

from __future__ import annotations

import errno
import os
import sys

_VALID_HOOK_EVENTS = frozenset({"start", "prompt", "pretool", "posttool", "claude", "codex", "agy"})
_VALID_FORMATS = frozenset({"plain", "claude", "codex", "agy"})


def _is_valid_fast_hook(rest: list[str]) -> bool:
    if not rest or rest[0] not in _VALID_HOOK_EVENTS:
        return False
    i = 1
    while i < len(rest):
        tok = rest[i]
        if tok == "--format" and i + 1 < len(rest) and rest[i + 1] in _VALID_FORMATS:
            i += 2
        elif tok == "--cwd" and i + 1 < len(rest):
            i += 2
        else:
            return False
    return True


def _silence_broken_pipe() -> None:
    if sys.stdout is not sys.__stdout__:
        return
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
        sys.stdout.flush()
    except Exception:
        pass


def _fast_main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args and args[0] == "hook" and _is_valid_fast_hook(args[1:]):
            from .hook import fast_hook_main

            rc = fast_hook_main(args[1:])
            if argv is None:
                raise SystemExit(rc)
            return rc

        from .cli import main

        rc = main(args)
    except OSError as exc:
        if isinstance(exc, BrokenPipeError) or (os.name == "nt" and exc.errno in (errno.EINVAL, errno.EPIPE)):
            _silence_broken_pipe()
            rc = 0
        else:
            raise
    if argv is None:
        raise SystemExit(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(_fast_main())
