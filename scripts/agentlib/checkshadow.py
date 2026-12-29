"""The check reads' shadow (P5f; the architecture note's section 10.7).

After the pull request reads (agentlib/prshadow.py), the Plan's check reads
are the next largest part of its calls: a commit's check runs, statuses and
workflow runs (`commit_state`), and the default branch's check runs and
statuses (`base_red_hold`), about 25 calls a Plan on 2026-12-14. The lab's
event bus keeps each `check_suite`, `check_run` and `workflow_run` event's
commit (the lab repository's event relay, `sha`; the store's `POST /v1/bus/checks`,
docs/sessions.md "Checks from the bus"), which the tick's fetch step leaves
beside the plan with the pull request events (`plan-bus-in.json`,
`checks`).

So a check read the tick before made, whose answer was settled (every run
finished, no status pending), with no check event of its commit since,
could be answered from memory. This module checks that idea first, in
`shadow` and `on`, as prshadow does for pull requests:

* `same` / `differ`: a settled answer, no event since: memory would have
  answered as GitHub did, or not (the number that must stay 0); `saved` is
  the calls the same ones cost;
* `moved`: an event of its commit since (for a branch's reads, any check
  event of the repository), so it is read anyway;
* `pending`: the tick before's answer was not settled: a run starting or a
  status posted sends no event the bus keeps, so it is never judged;
* `started`: the tick before's answer was settled, no event since, and
  GitHub's answer now is not: a run started (a schedule, a dispatch on the
  branch, another run's `workflow_run`, a re-run) or a status went pending
  since. GitHub sends an App with Checks: read only `check_suite.completed`,
  never `requested` or `rerequested` (its webhook reference, "check_suite"),
  so nothing on the bus says so until the run ends (control#6952). Memory
  would have missed that run, so it is never `same`; it is told apart from
  `differ`, which is left for what nothing explains. Only when the tick
  before's answer kept in the lab shows that every change is such a run
  (added and unfinished, or unfinished again); a mixed change, an item
  gone, or no kept answer to tell it by stays `differ`;
* `unknown`: nothing to judge it by (no usable bus).

A read of a commit is keyed by its sha; a branch's (the default branch, for
`base_red_hold`) by its name, when it is `main` or `master`. The plan-kept
file carries digests, shas, those two names, numbers and times only
. In `shadow` every read still goes to GitHub, and every
decision is made from GitHub's answer.

In `on` (business.yml's `plan.incremental_checks`) a settled read is
answered from memory instead, as prshadow does for pull requests: the tick
before's answer itself, kept in the lab beside the per-issue answers
(scripts/plan_answers.py; never an artifact), when its digest is the one
the plan-kept file carried, it is still settled, the bus has no check event
of its commit (for a branch's read, of its repository) since 15 minutes
before it was read, and it is not its tick to be read afresh (about once an
hour, incremental.resync_due). A pending, moved or unknown read goes to
GitHub, as in the shadow. An answer from memory keeps the time GitHub gave
it, so the bus is asked about everything since.

What is judged is the answer less `pull_requests` (`VOLATILE`): on a check
run and on a workflow run GitHub lists there "the open pull requests whose
head matches", so it changes when a pull request opens, closes or merges,
which sends no check event. Nothing the Plan decides reads it.
The plan-kept part says which digest it carries (`DIGEST`); one of another
digest is not compared, so a change of what is judged makes no difference.
When a settled read still differs with no event, the line names the fields
that changed, from the answer the tick before kept in the lab (`changed`):
field names only, never their values.
"""

from __future__ import annotations

import hashlib
import json
import re
import time

from .prshadow import BUS_FRESH, MARGIN, MOST_ANSWERS, MOST_EVENTS, MOST_NAMED, _FULL, _REPO, _iso, _when
from .prshadow import digest as _full_digest

__all__ = ["Checks", "CHECK_KINDS", "DIGEST", "VOLATILE", "changed", "digest", "store_number"]

# The check reads, as the planner's client names them.
CHECK_KINDS = ("check_runs", "statuses", "runs_for_sha")
MOST = 2000
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_KEY = re.compile(r"(check_runs|statuses|runs_for_sha)\|([0-9a-f]{40}|main|master)\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")
# What changes on a run with no check event, left out of what is judged:
# the open pull requests whose head matches the run (GitHub's REST reference,
# "Get a check run" and "Get a workflow run", field `pull_requests`).
VOLATILE = frozenset({"pull_requests"})
# Which digest the plan-kept part carries: 2 leaves VOLATILE out.
DIGEST = 2
# A field name the line may show, and how many changes it names a read.
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}\Z")
MOST_CHANGES = 6


def _less_volatile(answer):
    if isinstance(answer, list):
        return [{k: v for k, v in item.items() if k not in VOLATILE} if isinstance(item, dict) else item for item in answer]
    return answer


def digest(answer) -> str:
    """The digest a check read is judged by: GitHub's answer less what
    changes with no check event (VOLATILE), as prshadow projects it."""
    return _full_digest(_less_volatile(answer))


def _ident(item, at: int):
    if isinstance(item, dict):
        for key in ("id", "context", "name"):
            if isinstance(item.get(key), (int, str)) and not isinstance(item.get(key), bool):
                return (key, item[key])
    return ("at", at)


def _name(key) -> str:
    return key if isinstance(key, str) and _FIELD.match(key) else "?"


def _differs(a: dict, b: dict, key) -> bool:
    """A field added, gone (a null one too) or changed."""
    return (key in a) != (key in b) or _full_digest(a.get(key)) != _full_digest(b.get(key))


def _fields(a: dict, b: dict) -> list:
    out = set()
    for key in set(a) | set(b):
        if not _differs(a, b, key):
            continue
        inner_a, inner_b = a.get(key), b.get(key)
        if isinstance(inner_a, dict) and isinstance(inner_b, dict):
            out.update(f"{_name(key)}.{_name(inner)}" for inner in set(inner_a) | set(inner_b) if _differs(inner_a, inner_b, inner))
        else:
            out.add(_name(key))
    names = sorted(out)
    return names[:MOST_CHANGES] + (["..."] if len(names) > MOST_CHANGES else [])


def changed(before, after) -> list:
    """What differs between two answers of one read, as field names only
    (never a value): `+1 item` and `-1 item` for items added or gone, and
    for each item in both whose fields differ, `item <n>` (its place in
    GitHub's new answer, from 1) and the names of those fields, one level
    into an object (`output.title`); a field added or gone counts, a null
    one too. Items are matched by their id, else their context or name,
    else their place."""
    if not isinstance(before, list) or not isinstance(after, list):
        return ["answer"]
    old = {_ident(item, i): item for i, item in enumerate(_less_volatile(before))}
    new = {_ident(item, i): (i, item) for i, item in enumerate(_less_volatile(after))}
    out = []
    if len(new.keys() - old.keys()):
        out.append(f"+{len(new.keys() - old.keys())} item")
    if len(old.keys() - new.keys()):
        out.append(f"-{len(old.keys() - new.keys())} item")
    for ident, (place, b) in sorted(new.items(), key=lambda kv: kv[1][0]):
        if ident not in old:
            continue
        a = old[ident]
        if not (isinstance(a, dict) and isinstance(b, dict)):
            if _full_digest(a) != _full_digest(b):
                out.append(f"item {place + 1}")
            continue
        fields = _fields(a, b)
        if fields:
            out.append(f"item {place + 1} " + " ".join(fields))
    return out[:MOST_CHANGES] + (["..."] if len(out) > MOST_CHANGES else [])


def store_number(ref: str) -> int:
    """The number a check read's answer is kept under in the lab, which
    keys answers by a positive number: one from its sha or branch name, so
    that the hourly resync falls on different ticks for different commits."""
    return int(hashlib.sha256(ref.encode("utf-8")).hexdigest()[:7], 16) + 1


def settled(kind: str, answer) -> bool:
    """Every run of the answer finished and no status pending."""
    if not isinstance(answer, list):
        return False
    for item in answer:
        if not isinstance(item, dict):
            return False
        if kind == "statuses" and item.get("state") == "pending":
            return False
        if kind != "statuses" and item.get("status") != "completed":
            return False
    return True


class Checks:
    def __init__(self, old: dict | None = None):
        # (repo, key) -> {"sha256", "at": unix seconds read, "settled": bool}
        self.old: dict = dict(old or {})
        self.new: dict = {}
        self.org = ""
        # Judged in `shadow` and `on` (incremental.Incremental sets it), and
        # answered from memory in `on` alone.
        self.compare = False
        self.mode = "off"
        self.bus: dict | None = None
        self.bus_why = "no check events read this tick"
        self.counts = {"same": 0, "differ": 0, "started": 0, "moved": 0, "pending": 0, "unknown": 0, "saved": 0, "answered": 0}
        # The incremental Objects whose answers (kept in the lab) these
        # reads' answers go with; set by incremental.Incremental.
        self.objects = None
        self.kinds: dict = {}
        self.answered: dict = {}
        self.differing: list = []
        # The reads judged `started`, named as the differing ones are.
        self.started: list = []
        # For each differing read, the fields that changed (`changed`), when
        # the tick before's answer was kept in the lab.
        self.changes: list = []
        self._seen: set = set()

    def load_bus(self, document, now: float | None = None) -> str:
        """The `checks` part of the fetch step's file: {"from", "fetched_at",
        "complete", "events": [{repo, sha, at, ...}]}. Nothing of it is used
        when any part is out of place, cut short or stale. Why not, or ''."""
        now = time.time() if now is None else now
        self.bus = None
        part = document.get("checks") if isinstance(document, dict) else None
        if part is None:
            self.bus_why = "no check events in the bus file (an older broker or store)"
            return self.bus_why
        if not isinstance(part, dict) or not isinstance(part.get("events"), list) or len(part["events"]) > MOST_EVENTS:
            self.bus_why = "the check events are out of shape"
            return self.bus_why
        start, fetched = _when(part.get("from")), _when(part.get("fetched_at"))
        if start is None or fetched is None or start > fetched:
            self.bus_why = "the check events are out of shape"
            return self.bus_why
        if part.get("complete") is not True:
            self.bus_why = "the check events' read was cut short"
            return self.bus_why
        if now - fetched > BUS_FRESH:
            self.bus_why = "the check events are stale"
            return self.bus_why
        commits, repos = {}, {}
        for event in part["events"]:
            if not (isinstance(event, dict) and isinstance(event.get("repo"), str) and _FULL.match(event["repo"])
                    and isinstance(event.get("sha"), str) and re.fullmatch(r"[0-9a-f]{7}", event["sha"])):
                self.bus_why = "a check event is out of shape"
                return self.bus_why
            at = _when(event.get("at"))
            at = float("inf") if at is None else at
            full = event["repo"].lower()
            commits[(full, event["sha"])] = max(commits.get((full, event["sha"]), at), at)
            repos[full] = max(repos.get(full, at), at)
        self.bus = {"from": start, "fetched_at": fetched, "commits": commits, "repos": repos, "events": len(part["events"])}
        self.bus_why = ""
        return ""

    def observe(self, kind: str, repo: str, ref: str, answer, calls: int, now: float) -> None:
        """A check read and GitHub's answer: kept as a digest, and in
        `shadow` and `on` judged against the tick before's."""
        key = f"{kind}|{ref}"
        if not _KEY.match(key) or not _REPO.match(repo or ""):
            return  # another branch, or out of shape: not carried
        found = digest(answer)
        old = self.old.get((repo, key))
        self.new[(repo, key)] = {"sha256": found, "at": int(now), "settled": settled(kind, answer)}
        if self.new[(repo, key)]["settled"]:
            self._keep(repo, ref, key, answer, now)
        if not self.compare or (repo, key) in self._seen or old is None:
            return
        self._seen.add((repo, key))
        outcome = self._judge(repo, ref, old, found, self.new[(repo, key)]["settled"])
        if outcome == "started" and not self._only_started(kind, repo, ref, key, old, answer):
            outcome = "differ"  # something else changed too, or nothing to tell it by: not explained
        self.counts[outcome] += 1
        if outcome in ("same", "differ"):
            pair = self.kinds.setdefault(kind, [0, 0])
            pair[0 if outcome == "same" else 1] += 1
        if outcome == "same":
            self.counts["saved"] += max(0, int(calls))
        if outcome == "started" and len(self.started) < MOST_NAMED:
            self.started.append(f"{repo} {kind} {ref[:7]}")
        if outcome == "differ" and len(self.differing) < MOST_NAMED:
            self.differing.append(f"{repo} {kind} {ref[:7]}")
            fields = self._what_changed(repo, ref, key, old, answer)
            if fields:
                self.changes.append(f"{repo} {kind} {ref[:7]}: " + ", ".join(fields))

    def _before(self, repo, ref, key, old):
        """The tick before's answer kept in the lab, when it is the one the
        plan-kept digest names; else None."""
        from .incremental import kept_answer
        kept = self.objects.answers_old.get((repo, store_number(ref), key)) if self.objects is not None else None
        before = kept_answer(kept)
        if before is None:
            return None
        text = json.dumps(before, sort_keys=True, separators=(",", ":"), default=str)
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != kept.get("sha256") or digest(before) != old["sha256"]:
            return None
        return before

    def _what_changed(self, repo, ref, key, old, answer) -> list:
        """The fields a differing read changed, from the tick before's answer
        kept in the lab, when that answer is the one the plan-kept digest
        names; else [] (nothing to name them by)."""
        before = self._before(repo, ref, key, old)
        return [] if before is None else changed(before, answer)

    def _only_started(self, kind, repo, ref, key, old, answer) -> bool:
        """Whether every change from the tick before's kept answer is a run
        (or a status) that has not finished: added and unfinished, or one of
        the tick before's that is unfinished again (a re-run). Nothing gone,
        nothing finished that changed. Without the kept answer, False: a
        start can't be told from any other change."""
        before = self._before(repo, ref, key, old)
        if not isinstance(before, list) or not isinstance(answer, list):
            return False
        unfinished = (lambda item: item.get("state") == "pending") if kind == "statuses" else (lambda item: item.get("status") != "completed")
        was = {_ident(item, i): item for i, item in enumerate(_less_volatile(before))}
        now = {_ident(item, i): item for i, item in enumerate(_less_volatile(answer))}
        if was.keys() - now.keys():
            return False
        moved = [item for ident, item in now.items() if ident not in was or _full_digest(item) != _full_digest(was[ident])]
        return bool(moved) and all(isinstance(item, dict) and unfinished(item) for item in moved)

    def _keep(self, repo, ref, key, answer, at) -> None:
        """A settled answer itself, for the lab (never the plan-kept file),
        when the tick keeps answers (shadow and on): only a settled one is
        ever answered from memory."""
        objects = self.objects
        if objects is None or not getattr(objects, "keep_answers", False) or len(objects.answers_new) >= MOST_ANSWERS:
            return
        text = json.dumps(answer, sort_keys=True, separators=(",", ":"), default=str)
        objects.answers_new[(repo, store_number(ref), key)] = {"updated_at": _iso(at), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                                                               "answer": answer}

    def from_memory(self, kind: str, repo: str, ref: str, now: float):
        """In `on`: the tick before's answer to this read, when it was
        settled, is the one the plan-kept file carried a digest of, the bus
        has no check event of it since 15 minutes before it was read, and it
        is not its tick to be read afresh; else None (ask GitHub)."""
        from . import incremental  # the resync ticks, as for the per-issue reads
        key = f"{kind}|{ref}"
        if not _KEY.match(key) or not _REPO.match(repo or "") or self.objects is None:
            return None
        old = self.old.get((repo, key))
        kept = self.objects.answers_old.get((repo, store_number(ref), key))
        if old is None or kept is None or self._judge(repo, ref, old, old["sha256"]) != "same" or incremental.resync_due(repo, store_number(ref), now):
            return None
        answer = incremental.kept_answer(kept)
        if answer is None:
            return None
        text = json.dumps(answer, sort_keys=True, separators=(",", ":"), default=str)
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != kept["sha256"] or digest(answer) != old["sha256"] or not settled(kind, answer):
            return None
        # Carried with the time GitHub gave it, so the next tick asks the bus about everything since.
        self.new[(repo, key)] = dict(old)
        self._seen.add((repo, key))
        self._keep(repo, ref, key, json.loads(text), old["at"])
        self.counts["answered"] += 1
        self.answered[kind] = self.answered.get(kind, 0) + 1
        return json.loads(text)

    def _judge(self, repo, ref, old, found, now_settled: bool = True) -> str:
        """`unknown` with no usable bus, `pending` when the tick before's
        answer was not settled, `moved` with a check event since, `started`
        when GitHub's answer is no longer settled (a run started since, which
        the bus cannot say; observe keeps it only when `_only_started`), else
        `same` or `differ`. from_memory answers
        only what this calls `same` of the tick before's own digest."""
        bus, since = self.bus, old["at"] - MARGIN
        if bus is None or bus["from"] > since:
            return "unknown"
        if not old["settled"]:
            return "pending"
        full = f"{self.org}/{repo}".lower()
        moved = bus["commits"].get((full, ref[:7]), float("-inf")) if _SHA.match(ref) else bus["repos"].get(full, float("-inf"))
        if moved >= since:
            return "moved"
        if found == old["sha256"]:
            return "same"
        return "differ" if now_settled else "started"

    def fields(self) -> dict:
        return {**self.counts, "kinds": {kind: list(pair) for kind, pair in sorted(self.kinds.items())}, "bus": "ok" if self.bus else "none",
                "mode": self.mode, **({"named": list(self.differing[:MOST_NAMED])} if self.differing else {}),
                **({"started_named": list(self.started[:MOST_NAMED])} if self.started else {}),
                **({"changes": list(self.changes[:MOST_NAMED])} if self.changes else {})}

    def words(self) -> str:
        if not self.compare:
            return ""
        c = self.counts
        if not any(c[k] for k in ("same", "differ", "started", "moved", "pending", "unknown", "answered")):
            return f" Checks: none to compare this tick ({self.bus_why or 'the bus was read'}; {len(self.new)} read(s) remembered)."
        out = (f" Checks, by the bus: {c['same']} settled read(s) memory would have answered as GitHub did ({c['saved']} call(s)), {c['differ']} "
               f"differently, {c['started']} started since with no event, {c['moved']} moved on the bus, {c['pending']} not settled, {c['unknown']} not judged"
               + (f" ({self.bus_why})" if self.bus_why else "") + ".")
        if c["answered"]:
            out += f" {c['answered']} answered from memory (" + ", ".join(f"{k} {n}" for k, n in sorted(self.answered.items())) + ")."
        if self.differing:
            out += " Differing: " + ", ".join(self.differing) + "."
        if self.started:
            out += " Started: " + ", ".join(self.started) + "."
        if self.changes:
            out += " What changed: " + "; ".join(self.changes) + "."
        return out

    def dump(self) -> dict:
        rows = [{"repo": repo, "key": key, **entry} for (repo, key), entry in sorted(self.new.items(), key=lambda kv: (kv[1]["at"], kv[0]), reverse=True)[:MOST]]
        rows.sort(key=lambda r: (r["repo"], r["key"]))
        text = json.dumps(rows, sort_keys=True, separators=(",", ":"))
        return {"rows": rows, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "digest": DIGEST}

    @classmethod
    def load(cls, part) -> "Checks":
        if not isinstance(part, dict) or not isinstance(part.get("rows"), list) or len(part["rows"]) > MOST:
            return cls()
        if part.get("digest") != DIGEST:
            return cls()  # judged by another digest: nothing to compare this tick
        text = json.dumps(part["rows"], sort_keys=True, separators=(",", ":"))
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != part.get("sha256"):
            return cls()
        old = {}
        for row in part["rows"]:
            if not (isinstance(row, dict) and set(row) == {"repo", "key", "sha256", "at", "settled"} and isinstance(row["repo"], str)
                    and _REPO.match(row["repo"]) and isinstance(row["key"], str) and _KEY.match(row["key"]) and isinstance(row["sha256"], str)
                    and _HEX.match(row["sha256"]) and isinstance(row["at"], int) and not isinstance(row["at"], bool) and row["at"] > 0
                    and isinstance(row["settled"], bool)):
                return cls()
            old[(row["repo"], row["key"])] = {"sha256": row["sha256"], "at": row["at"], "settled": row["settled"]}
        return cls(old)
