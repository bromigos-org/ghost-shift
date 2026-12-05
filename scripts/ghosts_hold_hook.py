#!/usr/bin/env python3
"""The hold hook of an agent run (docs/sessions.md, "Orders" and "The
wheel"): a Claude Code `PreToolUse` hook that work.py installs when the
business turned orders on.

While an owner's pause holds the run (the run's order supervisor,
agentlib/orders.py, keeps a file `hold` beside the session grant), or a
person has the wheel (agentlib/wheel.py keeps `wheel-hold` there), it waits
before the ghost's next tool call: the safe point, between steps, never in
the middle of one. While it truly waits it keeps a file `holding` beside them
(its pid), so the wheel opens the terminal only once the ghost is still. It
returns when every hold is lifted, when the run is stopped, or at `until`
(the run's own time, written in each file).

After a wheel, the wheel leaves `wheel-note`: what the person changed. The
hook then blocks the tool call the ghost was about to make (exit 2) and gives
the ghost the note instead, so it looks again before it goes on. It never
types into anything.

    python3 ghosts_hold_hook.py <grant.json>

Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import time

POLL_SECONDS = 2.0


def held(path: str, now=time.time) -> bool:
    """Whether the hold file is there and its time has not run out."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    until = data.get("until") if isinstance(data, dict) else None
    return not (isinstance(until, (int, float)) and now() >= until)


def wait(path: str, now=time.time, sleep=time.sleep) -> float:
    """Hold while the file says so; how long it held."""
    started = now()
    while held(path, now):
        sleep(POLL_SECONDS)
    return now() - started


HOLDS = ("hold", "wheel-hold")


def held_any(directory: str, now=time.time) -> bool:
    return any(held(os.path.join(directory, name), now) for name in HOLDS)


def hold_all(directory: str, now=time.time, sleep=time.sleep) -> float:
    """Hold while any hold says so, with the `holding` marker kept meanwhile."""
    started = now()
    if not held_any(directory, now):
        return 0.0
    marker = os.path.join(directory, "holding")
    try:
        with open(marker, "w", encoding="utf-8") as handle:
            json.dump({"pid": os.getpid(), "at": int(started)}, handle)
    except OSError:
        pass
    try:
        while held_any(directory, now):
            sleep(POLL_SECONDS)
    finally:
        try:
            os.remove(marker)
        except OSError:
            pass
    return now() - started


def take_note(directory: str) -> str:
    """The wheel's note for the ghost, once."""
    path = os.path.join(directory, "wheel-note")
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read(8192)
    except OSError:
        return ""
    try:
        os.remove(path)
    except OSError:
        return ""      # another call of this hook took it
    return text.strip()


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        sys.stdin.read(1024 * 1024)
    except (OSError, ValueError):
        pass
    if len(argv) != 1:
        return 0
    directory = os.path.dirname(os.path.abspath(argv[0]))
    hold_all(directory)
    note = take_note(directory)
    if note:
        # Exit 2: the CLI does not run this tool call and gives the ghost
        # these words instead.
        sys.stderr.write(note + "\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
