#!/usr/bin/env python3
"""Where VECTOR's seat stood when a desk run ended, for the shift doctor's
`desk_seat` check (docs/desk.md, "Signing the seat in"; docs/shift-doctor.md).
A step of the desk workflow's finish job, in both modes; it runs no model.

desk.json from the desk job's archive is hostile data: only its `mode`,
`seat` and `result`, each one of a few words, are read. One line on the Runs
ledger (agentlib/markers.py `desk_seat_line`):

  * a sign-in desk: `signed_in` when the seat was signed in, else
    `not_signed_in` (it closed first);
  * a call: `signed_in` once the seat got past Meet's green room,
    `signed_out` when Meet asked it to sign in; nothing when it never
    tried to join.

Reads: GH_TOKEN (issues write), DESK_RESULT_TAR, GITHUB_RUN_ID.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, deskplace, ledgerwrite, markers, runtime  # noqa: E402
from desk_finish import unpack  # noqa: E402

RUNS_TITLE = "Runs"


def seat_state(raw: str) -> tuple[str, str] | None:
    """(state, mode) for the ledger, or None when there is nothing to say."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    mode = "sign_in" if data.get("mode") == "sign_in" else "call"
    seat = data.get("seat")
    if mode == "sign_in":
        return ("signed_in" if seat == "signed_in" else "not_signed_in"), mode
    if seat in ("signed_in", "signed_out"):
        return seat, mode
    return None


def main() -> int:
    found = seat_state(unpack(runtime.env("DESK_RESULT_TAR")).get("desk.json", ""))
    if found is None:
        print("VECTOR's desk said nothing of its seat (no Meet was tried): no line.")
        return 0
    cfg = config.load()
    runtime.require_control_repo(cfg)
    gh = deskplace.client(cfg)
    ledgerwrite.append(gh, cfg, RUNS_TITLE, markers.desk_seat_line(found[0], found[1], runtime.run_id()))
    print(f"VECTOR's seat: {markers.DESK_SEAT_WORDS[found[0]]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
