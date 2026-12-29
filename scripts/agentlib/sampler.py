"""Where Plan's own time goes, from inside the tick.

A daemon thread looks at the planning thread's stack every `interval`
seconds and counts the innermost frame of our own code (scripts/), so the
Plan cost line can say which functions the compute went to, on the lab's
own runner, tick after tick (`hot=`). It reads nothing and asks nothing:
no GitHub call, no file, no network. A sample taken while the thread waits
on GitHub (any frame of agentlib/github.py on the stack) is counted apart
and never named, so the list is the compute alone.

What its looks spend is at most BUDGET (0.5%) of the time it runs and one look
(a look is a walk of one stack, tens of microseconds): it measures what each
look costs in its own thread's CPU time and, past BUDGET, skips its next look
and doubles its interval; back within BUDGET, each look halves it again, down
to the one it was given (until 2026-12-22 it stayed up to 5 s for the rest of
the Plan after one slow moment). Not in wall time: on a busy machine a look also waits
for a core, and counted as its cost that wait stopped the looking just when
the machine was busy (agents' merge line, 2026-12-22). Waking up for a look is
not in that count and is small: tests/test_plan_sampler.py holds everything the
thread spends, both together, under 1%.

Why it is here (2026-12-19): a profiled Plan spent more than half its compute
in one loop that no phase timing could name."""

from __future__ import annotations

import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # scripts/
GITHUB = os.path.join(ROOT, "agentlib", "github.py")
INTERVAL = 0.05
BUDGET = 0.005          # half of the 1% allowed
MOST = 10


class Sampler:
    def __init__(self, interval: float = INTERVAL, thread_id: int | None = None, root: str = ROOT, clock=time.perf_counter,
                 cost=time.thread_time):
        self.interval = self.given = interval
        self.thread_id = threading.main_thread().ident if thread_id is None else thread_id
        self.root = root.rstrip(os.sep) + os.sep
        self._clock = clock
        self._cost = cost        # read by the sampler's own thread only
        self.counts: dict[str, int] = {}
        self.samples = self.github = self.outside = self.skipped = 0
        self.spent = 0.0
        self.started = self.ended = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "Sampler":
        """Start looking; a sampler that cannot start (no thread to be had) says nothing and never stops the Plan."""
        try:
            self.started = self._clock()
            self._thread = threading.Thread(target=self._loop, name="plan-sampler", daemon=True)
            self._thread.start()
        except Exception:  # noqa: BLE001 - a measurement never stops the Plan
            self._thread = None
        return self

    def stop(self) -> "Sampler":
        """Stop looking; never raises. The loop wakes at once on the event, so the join is short."""
        try:
            self._stop.set()
            if self._thread is not None and self._thread.is_alive():
                self._thread.join(timeout=0.5)
            self.ended = self._clock()
        except Exception:  # noqa: BLE001 - a measurement never stops the Plan
            pass
        return self

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            elapsed = self._clock() - self.started
            with self._lock:
                if self.spent > BUDGET * elapsed:
                    # Over its budget: no look this time, and a longer wait. What its looks spend is
                    # at most BUDGET of the elapsed time and one look.
                    self.skipped += 1
                    self.interval = min(self.interval * 2, 5.0)
                    continue
                # Within its budget again: as often as it was given, step by step.
                self.interval = max(self.interval / 2, self.given)
            began = self._cost()
            frame = None
            try:
                frame = sys._current_frames().get(self.thread_id)
                with self._lock:
                    if not self._stop.is_set():
                        self.look(frame)
            except Exception:  # noqa: BLE001 - a measurement never stops the Plan
                pass
            finally:
                frame = None
                # Every look counts against the budget, one that failed too.
                with self._lock:
                    self.spent += self._cost() - began

    def look(self, frame) -> None:
        """Count one sample of this stack (innermost frame first)."""
        if frame is None:
            return
        self.samples += 1
        own = ""
        while frame is not None:
            path = frame.f_code.co_filename
            if path == GITHUB:
                self.github += 1
                return
            if not own and path.startswith(self.root):
                own = f"{os.path.relpath(path, self.root)}:{frame.f_code.co_name}"
            frame = frame.f_back
        if not own:
            self.outside += 1
            return
        self.counts[own] = self.counts.get(own, 0) + 1

    def result(self) -> dict:
        """{samples, github, outside, interval, overhead_pct, top: [(frame, percent of the compute samples)]}, a
        copy taken under the sampler's lock, so a sampler that did not stop in time changes nothing said."""
        if not self._lock.acquire(timeout=0.5):
            # A look that never ended: nothing is said rather than a half-counted list.
            return {"samples": 0, "github": 0, "outside": 0, "interval": 0.0, "overhead_pct": 0.0, "top": []}
        try:
            counts, samples, github, outside, spent, interval = (dict(self.counts), self.samples, self.github, self.outside,
                                                                 self.spent, self.interval)
        finally:
            self._lock.release()
        compute = sum(counts.values()) + outside
        top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:MOST]
        elapsed = max((self.ended or self._clock()) - self.started, 1e-9)
        return {"samples": samples, "github": github, "outside": outside, "interval": round(interval, 3),
                "overhead_pct": round(100 * spent / elapsed, 3),
                "top": [(name, round(100 * n / compute, 1)) for name, n in top] if compute else []}
