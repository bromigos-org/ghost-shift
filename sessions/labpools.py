"""The lab's runner pools now (docs/sessions.md, "The fleet", `pools`): for each
of a company's pools, the jobs running on its machines and the jobs handed to
it that wait for one, read from the lab's Prometheus (ARC's listener metrics).

Why: a work slot is "started" as soon as its run is (the tick's `slots`), and a
run is "in progress" as soon as its first job is, while its model job may still
wait for a shell machine. The pools say what really runs and what waits for a
machine, by kind of machine.

The store's configuration names it: `"lab_pools": {"url": "http://<prometheus>:9090",
"namespaces": {"<company slug>": "<namespace of its pools>"}}`. Without it the
fleet row's `pools` say they are not read, never a zero.

Counted by jobs, not runs (a lane serves work, review and scheduled runs, and
one run can have two jobs waiting): `running` is `gha_running_jobs`, `waiting`
is `gha_assigned_jobs` less that (jobs GitHub handed the pool that no machine
has started yet), `max` is `gha_max_runners`. A pool with two listeners at once
is not read for that moment (nulls). A pool at its most is handed no
more jobs, so more may still wait at GitHub: `at_most` says so, and its
`waiting` is a floor. A listener's `name` is its pool's with a 5-character
suffix, or the pool's own (the lab's helm/business `jobsByPool`); a pool is
known by the controller's own series (`gha_controller_running_ephemeral_runners`).

Kept POOLS_CACHE_SECONDS whoever asks, so one store asks the lab at most that
often; a failed read is asked again after the same time. Standard library only.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

__all__ = ["Reader", "check_config", "pools_of", "POOLS_CACHE_SECONDS"]

POOLS_CACHE_SECONDS = 15
TIMEOUT_SECONDS = 3
READ_SECONDS = 5  # the most a statistics answer waits for one read of a company's pools, all its queries together
MAX_BYTES = 256 * 1024
_URL_RE = re.compile(r"https?://[a-z0-9.-]{1,200}(:[0-9]{1,5})?")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_SUFFIX_RE = re.compile(r"(.+)-[a-z0-9]{5}")

KNOWN = "gha_controller_running_ephemeral_runners"
SERIES = {"running": "gha_running_jobs", "assigned": "gha_assigned_jobs", "max": "gha_max_runners"}


def check_config(raw) -> dict:
    if (not isinstance(raw, dict) or set(raw) != {"url", "namespaces"} or not isinstance(raw["url"], str) or not _URL_RE.fullmatch(raw["url"])
            or not isinstance(raw["namespaces"], dict) or not 0 < len(raw["namespaces"]) <= 20
            or not all(isinstance(k, str) and _NAME_RE.fullmatch(k) and isinstance(v, str) and _NAME_RE.fullmatch(v)
                       for k, v in raw["namespaces"].items())):
        raise ValueError("`lab_pools` has exactly `url` (the lab's Prometheus, http://host:port) and `namespaces` "
                         "({company slug: the namespace of its runner pools})")
    return {"url": raw["url"], "namespaces": dict(raw["namespaces"])}


def _count(value) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return int(number) if number == number and 0 <= number < 1e6 and number == int(number) else None


def pools_of(known: set, found: dict, names: dict | None = None) -> list:
    """The pools from the series read: `known` the pool names, `found`
    {series key: {listener instance: number}}, `names` {instance: its
    listener's name} (an instance is its own name when not given). A listener whose name is neither a
    known pool nor one with a 5-character suffix is left out; a pool with no
    listener series has nulls, never zeros."""
    def pool(name: str) -> str | None:
        if name in known:
            return name
        match = _SUFFIX_RE.fullmatch(name)
        return match.group(1) if match and match.group(1) in known else None

    # Each pool's listeners, each with its own readings: a restart can leave an old listener's series beside the new
    # one's, and numbers from two listeners never mix.
    by_pool: dict = {name: {} for name in known}
    for key, values in found.items():
        for instance, number in values.items():
            owner = pool((names or {}).get(instance, instance))
            if owner is None:
                continue
            # Every listener instance counts as one, even when its reading is odd: two instances are never one.
            readings = by_pool[owner].setdefault(instance, {})
            if number is not None:
                readings[key] = number
    out = []
    for name in sorted(by_pool):
        # One listener: its readings, whole. Two at once (a restart, the old one's series not yet gone): which is the
        # live one can't be told from here, so the pool is not read now, never a mix or a guess.
        listeners = list(by_pool[name].values())
        got = listeners[0] if len(listeners) == 1 else {}
        running, assigned, most = got.get("running"), got.get("assigned"), got.get("max")
        waiting = max(0, assigned - running) if assigned is not None and running is not None else None
        out.append({"pool": name, "running": running, "waiting": waiting, "max": most,
                    "at_most": (running >= most) if running is not None and most is not None and most > 0 else None})
    return out


class Reader:
    """Each company's pools now, kept POOLS_CACHE_SECONDS."""

    def __init__(self, url: str, namespaces: dict, fetch=None):
        self.url, self.namespaces = url.rstrip("/"), namespaces
        self.fetch = fetch or self._fetch
        self.lock = threading.Lock()
        self.reading: dict = {}  # one lock a company: a second caller for it waits for the first's answer
        self.kept: dict = {}
        self.workers: dict = {}  # slug: (thread, its answer box, when it began)

    def _fetch(self, query: str, at: datetime) -> list:
        target = f"{self.url}/api/v1/query?" + urllib.parse.urlencode({"query": query, "time": f"{at.timestamp():.3f}"})
        with urllib.request.urlopen(urllib.request.Request(target, headers={"Accept": "application/json"}), timeout=TIMEOUT_SECONDS) as answer:
            body = answer.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("the answer is larger than the store keeps")
        data = json.loads(body)
        inner = data.get("data") if isinstance(data, dict) else None
        result = inner.get("result") if isinstance(inner, dict) else None
        if not isinstance(data, dict) or data.get("status") != "success" or not isinstance(result, list):
            raise ValueError("Prometheus did not answer success with a result list")
        return [r for r in result if isinstance(r, dict)]

    def read_all(self, slugs: list, now: datetime) -> dict:
        """{slug: read(slug)} for several companies, read at once: the
        statistics answer waits READ_SECONDS at most for all of them together."""
        out: dict = {}
        end = time.monotonic() + READ_SECONDS
        threads = [threading.Thread(target=lambda slug=slug: out.update({slug: self.read(slug, now)}), daemon=True) for slug in slugs]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(max(0.0, end - time.monotonic()))
        late = {"state": "unavailable", "reason": "The lab's Prometheus did not answer in time.", "pools": [], "basis": BASIS}
        return {slug: out.get(slug, late) for slug in slugs}

    def read(self, slug: str, now: datetime) -> dict:
        """{state, as_of, pools, basis} for one company: `state` ok, or
        unavailable with a `reason` (not configured for it, or the lab did
        not answer)."""
        namespace = self.namespaces.get(slug)
        if namespace is None:
            return {"state": "unavailable", "reason": "This store is not set to read this company's runner pools.", "pools": []}
        # One read at a time: a second caller waits for the first's answer and takes it from the cache, so the lab is
        # asked once and an older read never replaces a newer one.
        with self.lock:
            reading = self.reading.setdefault(slug, threading.Lock())
        with reading:
            with self.lock:
                found = self.kept.get(slug)
                if found and (now - found[1]).total_seconds() < POOLS_CACHE_SECONDS:
                    return found[0]
                worker = self.workers.get(slug)
            # The lab is read on a worker, waited for READ_SECONDS at most in all (headers and body together, however
            # slowly the lab answers): a statistics answer never waits longer. A worker still out from before is
            # waited for, not doubled.
            if worker is None or not worker[0].is_alive():
                box: dict = {}
                thread = threading.Thread(target=lambda: box.update(answer=self._read(namespace, now)), daemon=True)
                worker = (thread, box, now)
                with self.lock:
                    self.workers[slug] = worker
                thread.start()
            worker[0].join(READ_SECONDS)
            answer = worker[1].get("answer") or {"state": "unavailable", "reason": "The lab's Prometheus did not answer in time.", "pools": []}
            answer["basis"] = BASIS
            with self.lock:
                self.kept[slug] = (answer, now)
            return answer

    def _read(self, namespace: str, now: datetime) -> dict:
        # Every query at one instant, so running and handed-over jobs are one moment's (never a scrape between them).
        at = now
        try:
            pick = f'{{namespace="{namespace}"}}'
            known = {(row.get("metric") or {}).get("name") for row in self.fetch(f"group by (name) ({KNOWN}{pick})", at)}
            known = {name for name in known if isinstance(name, str) and _NAME_RE.fullmatch(name)}
            # Each listener instance's own series, never aggregated: two instances with one name (a restart) stay two,
            # and the pool is then not read (pools_of).
            series, names = {}, {}
            for key, metric in SERIES.items():
                series[key] = {}
                for row in self.fetch(f"{metric}{pick}", at):
                    labels = {k: v for k, v in (row.get("metric") or {}).items() if k != "__name__"}
                    name = labels.get("name")
                    if isinstance(name, str) and _NAME_RE.fullmatch(name):
                        instance = json.dumps(labels, sort_keys=True)
                        names[instance] = name
                        series[key][instance] = _count((row.get("value") or [None, None])[1])
            return {"state": "ok", "as_of": now.isoformat(), "pools": pools_of(known, series, names)}
        # An optional read: whatever the lab answers (cut, odd, nested past the parser's depth, a number past a float),
        # it is "not read", never a failed statistics answer.
        except Exception:  # noqa: BLE001
            return {"state": "unavailable", "reason": "The lab's Prometheus did not answer.", "pools": []}


BASIS = ("each runner pool now, from the lab's Prometheus (ARC's listener metrics): jobs, not runs. running: jobs on a machine "
         "(gha_running_jobs); waiting: jobs handed to the pool that no machine has started (gha_assigned_jobs less running); "
         "max: the pool's most machines (gha_max_runners); at_most: running at its most, so more may wait at GitHub and "
         "waiting is a floor; a pool with two listener instances at once is not read for that moment")
