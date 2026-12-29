#!/usr/bin/env python3
"""Did this job lose a line of the Runs or Accounts ledger?
(docs/sessions.md, "The store as the ledgers' record")

    python3 scripts/ledger_lost.py out      # the writer job's last word: step output `lost`
    python3 scripts/ledger_lost.py fail     # the job after it: fails, naming them (LOST)

A line of theirs that is written nowhere is work the planner counts wrong
(a start not taken back) or an account's use nobody sees, so the run fails.
In a job of its own, after everything the writer job still had to do: a push,
kept work or a lab pull request is never lost with the line.

Standard library only.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import ledgerstore, ledgerwrite, runtime  # noqa: E402


def main(argv: list[str]) -> int:
    if argv == ["out"]:
        names = ledgerwrite.lost()
        runtime.set_output("lost", " ".join(names))
        print(f"Lines lost: {', '.join(names) or 'none'}.")
        return 0
    if argv == ["fail"]:
        names = [ledgerstore.LEDGERS[name] for name in os.environ.get("LOST", "").split() if name in ledgerwrite.MUST_BE_KEPT]
        print(f"::error::this run's lines of the {' and '.join(names) or '(unnamed)'} ledger were not all written (the last job says which, and why); "
              "everything else it did stands. Nothing here to run again.")
        return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
