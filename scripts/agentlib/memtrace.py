"""Plan's own memory (2026-12-23: Plan was killed at the tick runner's 2 GiB,
and what held it could not be told from outside: the runner's VM counts all
its memory as cache).

`resident()`: the process's resident set and its high water, in MiB, from
/proc/self/status; None where there is none. agentlib/plancost.py takes it
at the end of each phase, for the cost's "Plan memory by phase" line.

`Tracer`: with business.yml's `plan.memory_trace` on, Python's tracemalloc
from Plan's start; after each phase, one line with what it holds, the most it
held so far, and the files and lines it grew most at since the line before.
Only file names, line numbers and sizes: never a value (the log is read by
others in the organisation). It slows Plan's own compute; off by default.

Standard library only.
"""

from __future__ import annotations

import os
import tracemalloc

MiB = 1024 * 1024
# The places each line names, the most grown first.
MOST_PLACES = 10
# A place that grew less than this is not named.
LEAST_BYTES = 1 * MiB


def resident(path: str = "/proc/self/status") -> tuple[int, int] | None:
    """(resident MiB, high water MiB), or None."""
    found = {}
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            for line in handle:
                name, _, rest = line.partition(":")
                if name in ("VmRSS", "VmHWM"):
                    found[name] = int(rest.split()[0]) // 1024   # kB
    except (OSError, ValueError, IndexError):
        return None
    if "VmRSS" not in found or "VmHWM" not in found:
        return None
    return found["VmRSS"], found["VmHWM"]


def place(filename: str, lineno: int, root: str) -> str:
    """A frame as a file and line: under `root` relative to it, else its last
    two parts (`json/decoder.py:353`)."""
    path = os.path.abspath(filename) if filename and not filename.startswith("<") else (filename or "?")
    if root and path.startswith(root + os.sep):
        path = os.path.relpath(path, root)
    else:
        path = "/".join(path.replace(os.sep, "/").split("/")[-2:])
    return f"{path}:{lineno}"


class Tracer:
    """tracemalloc from now on, and one line after each phase (`done`)."""

    def __init__(self, root: str, out=print):
        self.root, self.out = os.path.abspath(root), out
        self.last: dict = {}
        if not tracemalloc.is_tracing():
            tracemalloc.start(1)

    def done(self, name: str) -> None:
        """The line after phase `name`: held, the most so far, and where it grew."""
        try:
            snapshot = tracemalloc.take_snapshot()
            now: dict = {}
            for stat in snapshot.statistics("lineno"):
                frame = stat.traceback[0]
                key = place(frame.filename, frame.lineno, self.root)
                now[key] = now.get(key, 0) + stat.size
            del snapshot
            held, peak = tracemalloc.get_traced_memory()
            grew = sorted(((size - self.last.get(key, 0), key) for key, size in now.items()), key=lambda pair: (-pair[0], pair[1]))
            named = [f"{key} +{size / MiB:.1f}" for size, key in grew[:MOST_PLACES] if size >= LEAST_BYTES]
            self.last = now
            self.out(f"Plan memory, traced, after {name}: {held / MiB:.0f} MiB held, at most {peak / MiB:.0f} so far; grew most at (MiB): "
                     + (", ".join(named) or "nowhere by 1 MiB or more"))
        except Exception as error:  # noqa: BLE001 - a measurement never stops the Plan
            self.out(f"::warning::Plan's memory trace after {name} failed ({type(error).__name__})")

    def stop(self) -> None:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
