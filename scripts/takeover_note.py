#!/usr/bin/env python3
"""The take-over hand-over file and its "while you drove" note
(agentlib/takeovernote.py; docs/sessions.md, "Taking work over: the state
record").

    python3 scripts/takeover_note.py pack --checkout DIR --base REV --events LOG \\
        --task TASK [--handover handover.md] --out HANDOVER_FILE
    python3 scripts/takeover_note.py drove --checkout DIR --base REV --events LOG \\
        --task TASK --file HANDOVER_FILE

`pack` writes the hand-over file for a take-over: the engine's record of the
work (files changed since REV, and the commands, checks, reviewer findings
and steers of the event log), then the agent's handover.md as its words.
`drove`, at the hand-back, attaches the matching note (files changed since
REV, the commit the take started from, and the event log of that time) to
the same file. Exit 0 when written; 2, with the reason, when an input cannot
be read.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import takeovernote  # noqa: E402
from agentlib.takeovernote import Invalid  # noqa: E402


def _read(path: str, what: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError as error:
        raise Invalid(f"{what} {path}: {error.strerror}") from None


def _record(args) -> dict:
    events = takeovernote.read_events(_read(args.events, "event log")) if args.events else []
    return takeovernote.record(args.task, takeovernote.files_changed(args.checkout, args.base), events)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("pack", "drove"):
        p = sub.add_parser(name)
        p.add_argument("--checkout", required=True, help="the work's git checkout")
        p.add_argument("--base", required=True, help="the commit the work (pack) or the take (drove) started from")
        p.add_argument("--events", help="the event log: JSON, one event a line")
        p.add_argument("--task", required=True, help="the task, such as control#12 or ticket 5691")
    sub.choices["pack"].add_argument("--handover", help="the agent's own handover.md, attached as its words")
    sub.choices["pack"].add_argument("--out", required=True, help="the hand-over file to write")
    sub.choices["drove"].add_argument("--file", required=True, help="the hand-over file the pack wrote")
    args = parser.parse_args(argv)
    try:
        rec = _record(args)
        if args.cmd == "pack":
            agents = _read(args.handover, "handover") if args.handover else None
            text = takeovernote.pack(rec, agents)
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(text)
            print(f"wrote {args.out}: {len(rec['files'])} files changed, {len(rec['commands'])} commands, "
                  f"{len(rec['checks']['passed'])} checks passed, {len(rec['findings'])} findings")
        else:
            takeovernote.attach(args.file, takeovernote.drove(rec))
            print(f"attached the while-you-drove note to {args.file}: {len(rec['files'])} files changed, "
                  f"{len(rec['commands'])} commands")
    except (Invalid, OSError) as error:
        print(f"takeover_note: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
