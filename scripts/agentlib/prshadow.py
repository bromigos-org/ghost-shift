"""The pull requests' shadow (P5d; the architecture note's section 10.7,
"Pull request state from the event bus").

After the incremental Plan's per-issue reads (agentlib/incremental.py), the
largest part of a Plan's calls left on 2026-12-14 was its reads of the
engine's own pull requests: a branch's pull requests (`pulls_for_branch`),
one pull request (`pull`), its files and its commits. None of those can
change without GitHub sending a `pull_request` event (opened, closed,
reopened, synchronize, edited, labeled, ...), and the lab's event bus keeps
those of the `agent/issue-N` branches (the lab repository's event relay; the store's
`POST /v1/bus/pull-requests`, docs/sessions.md "Pull requests from the
bus"), which the tick's fetch step leaves beside the plan
(scripts/plan_answers.py `fetch`, `plan-bus-in.json`).

So a read the tick before made, of an engine branch, with no event of that
branch or pull request on the bus since, could be answered from memory.
This module checks that idea before anything relies on it: for each such
read in `shadow` and `on` it compares the digest of GitHub's fresh answer
with the tick before's, and counts

* `same`: memory would have answered as GitHub did, `saved` the calls that
  read cost;
* `differ`: memory would have answered differently, with no event to say so
  (the number that must stay 0);
* `moved`: the bus had an event of it since, so it is read anyway;
* `late`: it changed, but GitHub dates the change after the bus was read
  (the next tick's bus has its event);
* `unknown`: nothing to judge it by (not an engine branch, a fork, no bus).

A read that differs names on the line which fields changed (`changed`:
field names only, never their values), from the answer the tick before kept
in the lab, as the checks' shadow does (control#5037: a `pulls_for_branch`
read differed on 2026-12-22 and nothing said what in it had moved).

What changes on GitHub without a pull request event is left out of the
digest (VOLATILE: `updated_at`, the comment counts, `mergeable` and its
state, an open pull request's test merge commit `merge_commit_sha`, a
repository's own counters). Of these the Plan reads two: a merged pull
request's `merge_commit_sha`, which no longer moves and comes with the
`closed` event, and `mergeable`, on which it decides a merge. A move of the
base branch changes that with no event, so a read that counts as `same` here
may still have another `mergeable`: `plan.incremental_pulls` must stay
`shadow`, whatever these counts say. GitHub builds the test merge commit afresh
when a pull request is read after its base branch moved (REST "Get a pull
request"), and a push to the base branch is no `pull_request` event
(ticket 3441: the two `pull` reads that differed on 2026-12-17). Every read still goes to GitHub and every decision is made from
GitHub's answer. The memory carried in the plan-kept file is digests,
numbers, times and `agent/issue-N` branch names only: no
title, body, comment or file name.

In `on` (business.yml's `plan.incremental_pulls`, P5e) such a read is
answered from memory instead: the tick before's answer itself, which the
tick keeps in the lab beside the per-issue answers (scripts/plan_answers.py;
never an artifact), when its digest is the one the plan-kept file carried,
the bus has no event of it since 15 minutes before that answer was read,
and it is not the pull request's tick to be read afresh (about once an hour,
incremental.resync_due). An answer from memory keeps the time GitHub gave
it, so the bus is asked about everything since. A change in the minutes
between the bus's read and the Plan's is seen on the next tick, as a tick
ten minutes later would have seen it.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone

__all__ = ["Pulls", "PR_KINDS", "BUS_FILE", "KEPT_NOT_REMEMBERED", "NO_FIELD_NAMED", "NO_KEPT_ANSWER", "changed", "digest", "project", "store_number"]

# The pull request reads, as the planner's client names them.
PR_KINDS = ("pulls_for_branch", "pull", "pull_files", "pull_commits")
# The file the tick's fetch step leaves beside the plan.
BUS_FILE = "plan-bus-in.json"
# The engine's branches: the bus keeps the events of these alone.
BRANCH = re.compile(r"agent/issue-[1-9][0-9]{0,8}\Z")
# A read is judged only when the bus is known from this long before the
# tick before read it (a webhook's delivery, the relay's queue).
MARGIN = 15 * 60
# A change GitHub dates this close to the bus's read, or after it, is `late`.
LATE = 5 * 60
# A bus file older than this when the Plan reads it is not used.
BUS_FRESH = 30 * 60
# What is carried: the reads made most recently, at most this many.
MOST = 2000
MOST_EVENTS = 20000
# Answers kept for the lab a tick, both kinds of read together.
MOST_ANSWERS = 20000
MOST_NAMED = 5
# What changes without a pull request event, left out of a digest.
VOLATILE = frozenset({"updated_at", "pushed_at", "comments", "review_comments", "comment_count", "mergeable", "mergeable_state", "rebaseable",
                      "merge_commit_sha",
                      "open_issues", "closed_issues", "open_issues_count", "stargazers_count", "watchers_count", "watchers", "forks_count",
                      "forks", "size", "network_count", "subscribers_count"})
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}\Z")
# The bus names a repository by its full name, as GitHub's webhooks do.
_FULL = re.compile(r"[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}\Z")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z|[+-]00:00)\Z")
_KEY = re.compile(r"(pulls_for_branch\|agent/issue-[1-9][0-9]{0,8}\|(all|open|closed)|pull\|[1-9][0-9]{0,9}\||"
                  r"pull_(files|commits)\|[1-9][0-9]{0,9}\|[0-9]{1,3})\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")


def _when(value) -> float | None:
    if not isinstance(value, str) or not _STAMP.match(value):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def project(answer):
    """GitHub's answer less what changes without a pull request event; a
    repository object becomes its full name."""
    if isinstance(answer, dict):
        out = {}
        for key, value in answer.items():
            if key in VOLATILE:
                continue
            out[key] = value.get("full_name") if key == "repo" and isinstance(value, dict) else project(value)
        return out
    if isinstance(answer, list):
        return [project(value) for value in answer]
    return answer


def digest(answer) -> str:
    text = json.dumps(project(answer), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# What a differing read's `changes` entry says when it cannot name fields.
NO_KEPT_ANSWER = "(no answer kept in the lab)"
KEPT_NOT_REMEMBERED = "(the lab's answer is not the one remembered)"
NO_FIELD_NAMED = "(no field to name)"


def changed(before, after) -> list:
    """What differs between two answers of one pull request read, less
    VOLATILE, as field names only (never a value): for a list (a branch's
    pull requests, files, commits) as checkshadow.changed says it (`+1 item`,
    `item 1 base.sha`); for one pull request the names of its fields that
    differ, one level into an object (`head.sha`)."""
    from . import checkshadow  # it imports this module's digest
    a, b = project(before), project(after)
    if isinstance(a, dict) and isinstance(b, dict):
        return checkshadow._fields(a, b)
    return checkshadow.changed(a, b)


def read_key(kind: str, ident, extra) -> str:
    return f"{kind}|{ident}|{extra if extra is not None else ''}"


def store_number(kind: str, number: int, branch: str) -> int:
    """The number an answer is kept under in the lab: the pull request's, or
    for a branch's list the issue the branch is for."""
    if kind == "pulls_for_branch":
        return int(branch.rsplit("-", 1)[1]) if BRANCH.match(branch or "") else 0
    return int(number or 0)


def _iso(when: float) -> str:
    return datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Pulls:
    def __init__(self, old: dict | None = None):
        # (repo, key) -> {"sha256", "at": unix seconds read, "number", "head"}
        self.old: dict = dict(old or {})
        self.new: dict = {}
        self.org = ""
        # Judged only in `shadow` and `on` (incremental.Incremental sets it),
        # and answered from memory in `on` alone.
        self.compare = False
        self.mode = "off"
        # The bus as the fetch step left it: {"from", "fetched_at"} (unix
        # seconds) and the newest event of each pull request and branch.
        self.bus: dict | None = None
        self.bus_why = "no bus read this tick"
        # Learned from the pull requests read this tick: (repo, number) ->
        # its engine branch ('' when it is none or a fork's), its updated_at.
        self.heads: dict = {}
        self.updated: dict = {}
        self.counts = {"same": 0, "differ": 0, "moved": 0, "late": 0, "unknown": 0, "saved": 0, "answered": 0}
        # The incremental Objects whose answers (kept in the lab) these
        # reads' answers go with; set by incremental.Incremental.
        self.objects = None
        self.kinds: dict = {}
        self.answered: dict = {}
        self.differing: list = []
        # What changed in each differing read, field names only (`changed`).
        self.changes: list = []
        self._seen: set = set()

    # ------------------------------------------------------------ the bus

    def load_bus(self, document, now: float | None = None) -> str:
        """The fetch step's file: {"from", "fetched_at", "complete",
        "events": [{repo, number, head, at, ...}]}. Nothing of it is used
        when any part is out of place, cut short or stale. Why not, or ''."""
        now = time.time() if now is None else now
        self.bus = None
        if not isinstance(document, dict) or not isinstance(document.get("events"), list) or len(document["events"]) > MOST_EVENTS:
            self.bus_why = "the bus file is out of shape"
            return self.bus_why
        start, fetched = _when(document.get("from")), _when(document.get("fetched_at"))
        if start is None or fetched is None or start > fetched:
            self.bus_why = "the bus file is out of shape"
            return self.bus_why
        if document.get("complete") is not True:
            self.bus_why = "the bus read was cut short"
            return self.bus_why
        if now - fetched > BUS_FRESH:
            self.bus_why = "the bus file is stale"
            return self.bus_why
        numbers, branches = {}, {}
        for event in document["events"]:
            if not (isinstance(event, dict) and isinstance(event.get("repo"), str) and _FULL.match(event["repo"]) and isinstance(event.get("number"), int)
                    and not isinstance(event["number"], bool) and isinstance(event.get("head"), str) and BRANCH.match(event["head"])):
                self.bus_why = "an event on the bus file is out of shape"
                return self.bus_why
            # An event GitHub did not date is taken as the newest of all.
            at = _when(event.get("at"))
            at = float("inf") if at is None else at
            # By full name, lower case: the organisation's repository is looked up as `org/repo`.
            full = event["repo"].lower()
            for index, key in ((numbers, (full, event["number"])), (branches, (full, event["head"]))):
                index[key] = max(index.get(key, at), at)
        self.bus = {"from": start, "fetched_at": fetched, "numbers": numbers, "branches": branches, "events": len(document["events"])}
        self.bus_why = ""
        return ""

    # ------------------------------------------------------------ this tick

    def _learn(self, repo: str, pull) -> None:
        if not isinstance(pull, dict) or not isinstance(pull.get("number"), int) or isinstance(pull["number"], bool):
            return
        head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
        where = head.get("repo") if isinstance(head.get("repo"), dict) else {}
        ref = head.get("ref") if isinstance(head.get("ref"), str) else ""
        own = str(where.get("full_name") or "").lower() == f"{self.org}/{repo}".lower()
        self.heads[(repo, pull["number"])] = ref if own and BRANCH.match(ref) else ""
        # The Plan's GraphQL batch (agentlib/batchreads.py, github.py
        # `parse_issue_reads`) answers a branch's pull requests with no
        # `updated_at`: then the newest of the dates it does carry, each a
        # moment the pull request changed. A push moves none of them, so it
        # is never dated late by them (control#6375: a pull request opened
        # seconds after the bus was read, counted a difference).
        updated = _when(pull.get("updated_at"))
        if updated is None:
            updated = max((t for t in (_when(pull.get(k)) for k in ("created_at", "closed_at", "merged_at")) if t is not None), default=None)
        if updated is not None:
            self.updated[(repo, pull["number"])] = max(self.updated.get((repo, pull["number"]), updated), updated)

    def observe(self, kind: str, repo: str, number: int, branch: str, extra, answer, calls: int, now: float) -> None:
        """A pull request read and GitHub's answer: kept as a digest, and in
        `shadow` and `on` judged against the tick before's."""
        if kind == "pull":
            self._learn(repo, answer)
        elif kind == "pulls_for_branch":
            for pull in answer if isinstance(answer, list) else []:
                self._learn(repo, pull)
        ident = branch if kind == "pulls_for_branch" else number
        key = read_key(kind, ident, extra)
        if not _KEY.match(key) or not _REPO.match(repo):
            return  # not an engine branch, or out of shape: not carried
        old = self.old.get((repo, key))
        head = branch if kind == "pulls_for_branch" else self.heads.get((repo, number), (old or {}).get("head", ""))
        found = digest(answer)
        self.new[(repo, key)] = {"sha256": found, "at": int(now), "number": int(number or 0), "head": head if BRANCH.match(head or "") else ""}
        self._keep(kind, repo, number, branch, key, answer, now)
        if not self.compare or (repo, key) in self._seen or old is None:
            return
        self._seen.add((repo, key))
        if kind == "pulls_for_branch":
            fresh = [self.updated.get((repo, p.get("number"))) for p in answer if isinstance(p, dict)] if isinstance(answer, list) else []
            latest = max((t for t in fresh if t is not None), default=None)
        else:
            latest = self.updated.get((repo, number))
        outcome = self._judge(kind, repo, number, head, old, found, latest)
        self.counts[outcome] += 1
        if outcome in ("same", "differ"):
            pair = self.kinds.setdefault(kind, [0, 0])
            pair[0 if outcome == "same" else 1] += 1
        if outcome == "same":
            self.counts["saved"] += max(0, int(calls))
        if outcome == "differ" and len(self.differing) < MOST_NAMED:
            self.differing.append(f"{repo} {kind} {ident}")
            fields = self._what_changed(kind, repo, number, branch, key, old, answer)
            self.changes.append(f"{repo} {kind} {ident}: " + ", ".join(fields))

    def _what_changed(self, kind, repo, number, branch, key, old, answer) -> list:
        """The fields a differing read changed, from the tick before's answer
        kept in the lab, when that answer is the one the plan-kept digest
        names. Field names only, never a value (`changed`). With nothing to
        name them by it says why, so a missing answer is told from one that
        is not the remembered one: NO_KEPT_ANSWER (the lab kept none for
        this read) or KEPT_NOT_REMEMBERED (the lab's answer is not the one
        whose digest plan-kept carried)."""
        from . import incremental  # a kept answer is held as its text (kept_answer)
        kept = self.objects.answers_old.get((repo, store_number(kind, number, branch), key)) if self.objects is not None else None
        if not isinstance(kept, dict):
            return [NO_KEPT_ANSWER]
        before = incremental.kept_answer(kept)
        if before is None:
            return [NO_KEPT_ANSWER]
        text = json.dumps(before, sort_keys=True, separators=(",", ":"), default=str)
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != kept.get("sha256") or digest(before) != old["sha256"]:
            return [KEPT_NOT_REMEMBERED]
        return changed(before, answer) or [NO_FIELD_NAMED]

    def _keep(self, kind, repo, number, branch, key, answer, at) -> None:
        """The answer itself, for the lab (never the plan-kept file), when
        the tick keeps answers (shadow and on)."""
        objects = self.objects
        if objects is None or not getattr(objects, "keep_answers", False) or len(objects.answers_new) >= MOST_ANSWERS:
            return
        where = store_number(kind, number, branch)
        if where > 0:
            text = json.dumps(answer, sort_keys=True, separators=(",", ":"), default=str)
            objects.answers_new[(repo, where, key)] = {"updated_at": _iso(at), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                                                       "answer": answer}

    def from_memory(self, kind: str, repo: str, number: int, branch: str, extra, now: float):
        """In `on`: the tick before's answer to this read, when it is the
        one the plan-kept file carried a digest of, the bus has no event of
        it since 15 minutes before it was read, and it is not the pull
        request's tick to be read afresh; else None (ask GitHub)."""
        from . import incremental  # the resync ticks, as for the per-issue reads
        ident = branch if kind == "pulls_for_branch" else number
        key = read_key(kind, ident, extra)
        if not _KEY.match(key) or not _REPO.match(repo) or self.objects is None:
            return None
        old = self.old.get((repo, key))
        kept = self.objects.answers_old.get((repo, store_number(kind, number, branch), key))
        if old is None or kept is None:
            return None
        head = branch if kind == "pulls_for_branch" else old.get("head", "")
        bus, since = self.bus, old["at"] - MARGIN
        if not BRANCH.match(head or "") or bus is None or bus["from"] > since:
            return None
        full = f"{self.org}/{repo}".lower()
        index, at = (bus["branches"], (full, head)) if kind == "pulls_for_branch" else (bus["numbers"], (full, number))
        if index.get(at, float("-inf")) >= since or incremental.resync_due(repo, store_number(kind, number, branch), now):
            return None
        answer = incremental.kept_answer(kept)
        if answer is None:
            return None
        text = json.dumps(answer, sort_keys=True, separators=(",", ":"), default=str)
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != kept["sha256"] or digest(answer) != old["sha256"]:
            return None
        answer = json.loads(text)
        if kind == "pull":
            self._learn(repo, answer)
        elif kind == "pulls_for_branch":
            for pull in answer if isinstance(answer, list) else []:
                self._learn(repo, pull)
        # Carried with the time GitHub gave it, so the next tick asks the bus about everything since.
        self.new[(repo, key)] = dict(old)
        self._seen.add((repo, key))
        self._keep(kind, repo, number, branch, key, answer, old["at"])
        self.counts["answered"] += 1
        self.answered[kind] = self.answered.get(kind, 0) + 1
        return json.loads(text)

    def _judge(self, kind, repo, number, head, old, found, latest) -> str:
        if not BRANCH.match(head or ""):
            return "unknown"
        bus = self.bus
        since = old["at"] - MARGIN
        if bus is None or bus["from"] > since:
            return "unknown"
        full = f"{self.org}/{repo}".lower()
        index, key = (bus["branches"], (full, head)) if kind == "pulls_for_branch" else (bus["numbers"], (full, number))
        if index.get(key, float("-inf")) >= since:
            return "moved"
        if found == old["sha256"]:
            return "same"
        if latest is not None and latest >= bus["fetched_at"] - LATE:
            return "late"
        return "differ"

    # ------------------------------------------------------------ the counts

    def fields(self) -> dict:
        return {**self.counts, "kinds": {kind: list(pair) for kind, pair in sorted(self.kinds.items())}, "bus": "ok" if self.bus else "none",
                "mode": self.mode, **({"named": list(self.differing[:MOST_NAMED])} if self.differing else {}),
                **({"changes": list(self.changes[:MOST_NAMED])} if self.changes else {})}

    def words(self) -> str:
        c = self.counts
        if not self.compare:
            return ""
        if not any(c[k] for k in ("same", "differ", "moved", "late", "unknown", "answered")):
            return f" Pull requests: none to compare this tick ({self.bus_why or 'the bus was read'}; {len(self.new)} read(s) remembered)."
        out = (f" Pull requests, by the bus: {c['same']} read(s) memory would have answered as GitHub did ({c['saved']} call(s)), {c['differ']} "
               f"differently, {c['moved']} moved on the bus, {c['late']} changed after the bus was read, {c['unknown']} not judged"
               + (f" ({self.bus_why})" if self.bus_why else "") + ".")
        if c["answered"]:
            out += f" {c['answered']} answered from memory (" + ", ".join(f"{k} {n}" for k, n in sorted(self.answered.items())) + ")."
        if self.differing:
            out += " Differing: " + ", ".join(self.differing) + "."
        if self.changes:
            out += " What changed: " + "; ".join(self.changes) + "."
        return out

    # ------------------------------------------------------------ between ticks

    def dump(self) -> dict:
        rows = [{"repo": repo, "key": key, **entry} for (repo, key), entry in sorted(self.new.items(), key=lambda kv: (kv[1]["at"], kv[0]), reverse=True)[:MOST]]
        rows.sort(key=lambda r: (r["repo"], r["key"]))
        text = json.dumps(rows, sort_keys=True, separators=(",", ":"))
        return {"rows": rows, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}

    @classmethod
    def load(cls, part) -> "Pulls":
        """The tick before's reads, or none when anything of them is out of place."""
        if not isinstance(part, dict) or not isinstance(part.get("rows"), list) or len(part["rows"]) > MOST:
            return cls()
        text = json.dumps(part["rows"], sort_keys=True, separators=(",", ":"))
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != part.get("sha256"):
            return cls()
        old = {}
        for row in part["rows"]:
            if not (isinstance(row, dict) and set(row) == {"repo", "key", "sha256", "at", "number", "head"} and isinstance(row["repo"], str)
                    and _REPO.match(row["repo"]) and isinstance(row["key"], str) and _KEY.match(row["key"]) and isinstance(row["sha256"], str)
                    and _HEX.match(row["sha256"]) and isinstance(row["at"], int) and not isinstance(row["at"], bool) and row["at"] > 0
                    and isinstance(row["number"], int) and not isinstance(row["number"], bool) and row["number"] >= 0
                    and isinstance(row["head"], str) and (row["head"] == "" or BRANCH.match(row["head"]))):
                return cls()
            old[(row["repo"], row["key"])] = {"sha256": row["sha256"], "at": row["at"], "number": row["number"], "head": row["head"]}
        return cls(old)
