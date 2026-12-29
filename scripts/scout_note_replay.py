#!/usr/bin/env python3
"""Replay real scout proposals with and without the reviewed decision notes
(ticket 2354, ticket 4250; agentlib/scoutnotes.py; docs/schedules.md,
"Decision notes for rejected scout proposals").

    python3 scripts/scout_note_replay.py [--notes FILE] [--cases FILE] [--json]

Prints one line a run ("without note": today's decline filter alone; "with
note": the same, then the notes), counting repeat proposals and valid
reopenings held and let through, then each case's decision. --json prints
the whole result. Offline: reads the two files, nothing else. Exit 0 when it
ran, 2 when a file is not in its documented shape.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from agentlib import scoutnotes  # noqa: E402

ROOT = os.path.dirname(HERE)
NOTES = os.path.join(ROOT, "tests", "fixtures", "scout_notes", "scout-decision-notes.json")
CASES = os.path.join(ROOT, "tests", "fixtures", "scout_notes", "scout-note-replay.json")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--notes", default=NOTES)
    parser.add_argument("--cases", default=CASES)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        notes = scoutnotes.load(args.notes)
        with open(args.cases, encoding="utf-8") as handle:
            cases = scoutnotes.check_cases(json.load(handle))
    except (OSError, ValueError, scoutnotes.NoteError) as err:
        print(f"scout_note_replay: {err}", file=sys.stderr)
        return 2
    result = scoutnotes.replay(notes, cases)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    for line in scoutnotes.summary(result):
        print(line)
    for name, run in result.items():
        print(f"\n{name}:")
        for case in run["cases"]:
            verdict = f"held by {case['by']}" if case["held"] else "let through" + (f" (reopens {', '.join(case['reopens'])})" if case.get("reopens") else "")
            print(f"  {case['id']} [{case['truth']}]: {verdict}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
