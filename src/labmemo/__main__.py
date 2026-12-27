"""Fast CLI entrypoint: dispatches ``labmemo hook`` without loading full CLI modules."""

from __future__ import annotations

import sys


def _fast_main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "hook" and not any(a in ("-h", "--help") for a in args[1:]):
        from .hook import fast_hook_main

        rc = fast_hook_main(args[1:])
        if argv is None:
            raise SystemExit(rc)
        return rc

    from .cli import main

    rc = main(args)
    if argv is None:
        raise SystemExit(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(_fast_main())
