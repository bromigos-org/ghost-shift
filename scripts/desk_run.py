#!/usr/bin/env python3
"""Starts VECTOR's desk in the desk job (docs/desk.md): the desk kit's
commands first on PATH (DESK_KIT, where desk/ensure-desk.sh installed them),
then desk/deskd.py `run` from the same checkout, in this process."""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    kit = os.environ.get("DESK_KIT", "")
    if kit:
        os.environ["PATH"] = os.path.join(kit, "bin") + os.pathsep + os.environ.get("PATH", "")
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "desk"))
    import deskd  # noqa: E402
    return deskd.main(["run"] + sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
