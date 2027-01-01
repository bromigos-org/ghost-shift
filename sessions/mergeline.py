"""The merge line (docs/sessions.md, "The merge line"; docs/merge-queue.md, "Watching the line").

`GET /v1/line` (and `/v1/svc/line`): each repository's line in the merge queue as it is now. What
is under test, in which order, on which queue commit, with each workflow run on it and how long it
waited for a runner and has run; what waits behind it; and what the line merged, took out (with
why) or lost lately. Read from the lab's merge queue (`GET /line` on its metrics port), kept
CACHE_SECONDS, so however many screens read it the queue answers at most once in that time. The
queue asks GitHub for nothing more for it: it is what its own steps already read.

The line is one company's (the `merge_line.company` of the store's configuration, the company
whose repositories the queue drives): a caller who may not read that company gets no line, as if
there were none. A pull request a session of that company opened carries the work: its title, the
ghost on it and the address that opens it.

Standard library only; the store hands in the clock and the rows it needs.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone

__all__ = ["Reader", "check_config", "answer", "candidate_ask", "candidate", "CACHE_SECONDS", "STALE_SECONDS"]

CACHE_SECONDS = 15           # one read of the queue for every screen in this time
TIMEOUT_SECONDS = 3
LANDED_SECONDS = 60          # one read of who landed what in this time
LANDED_TIMEOUT_SECONDS = 20  # the queue reads each repository's clone for it
MAX_LANDED = 5000            # of one repository
MAX_BYTES = 2 * 1024 * 1024
STALE_SECONDS = 5 * 60       # a repository the queue has not stepped for this long is marked stale
MAX_REPOS = 20
MAX_ENTRIES = 100
MAX_RUNS = 30
MAX_EVENTS = 40
_URL_RE = re.compile(r"https?://[a-z0-9.-]{1,200}(:[0-9]{1,5})?/line")
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_SHA_RE = re.compile(r"[0-9a-f]{7,40}")
_DOING = ("testing", "waiting", "deferred")
_VERDICTS = ("pending", "green", "red", "held", "nochecks")
_EVENTS = ("merged", "dequeued", "lost")
_RUN_STATUS = ("queued", "in_progress", "completed", "requested", "waiting", "pending")


def check_config(raw) -> dict:
    """`merge_line` in the store's configuration: {"url": "http://<queue>:9100/line", "company": "<slug>"}."""
    if (not isinstance(raw, dict) or set(raw) != {"url", "company"} or not isinstance(raw["url"], str) or not _URL_RE.fullmatch(raw["url"])
            or not isinstance(raw["company"], str) or not _NAME_RE.fullmatch(raw["company"])):
        raise ValueError("`merge_line` has exactly `url` (the merge queue's http://host:port/line) and `company` (the slug whose line it is)")
    return {"url": raw["url"], "company": raw["company"]}


def _text(value, most: int) -> str:
    text = "".join(c for c in str(value or "") if c.isprintable()).strip() if isinstance(value, (str, int, float)) else ""
    return text[:most]


def _whole(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _epoch(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def _time(value: str) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def _from_epoch(value) -> datetime | None:
    at = _epoch(value)
    return datetime.fromtimestamp(at, timezone.utc) if at else None


def _https(value) -> str | None:
    return value if isinstance(value, str) and value.startswith("https://github.com/") and len(value) <= 300 else None


class Reader:
    """The queue's line, read at most once every CACHE_SECONDS whoever asks."""

    def __init__(self, url: str, company: str, fetch=None, fetch_landed=None):
        self.url, self.company = url, company
        self.lock, self.landed_lock = threading.Lock(), threading.Lock()
        self.kept: tuple | None = None          # (read at, the answer or None, why not)
        self.kept_landed: tuple | None = None   # (read at, what landed or None)
        self.fetch = fetch or self._fetch
        self.fetch_landed = fetch_landed or (lambda: self._fetch(re.sub(r"/line$", "/landed", self.url), LANDED_TIMEOUT_SECONDS))

    def _fetch(self, url: str | None = None, seconds: float = TIMEOUT_SECONDS) -> dict:
        with urllib.request.urlopen(urllib.request.Request(url or self.url, headers={"Accept": "application/json"}), timeout=seconds) as answer:
            body = answer.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("the line is larger than the store keeps")
        return json.loads(body)

    def read(self, now: datetime) -> tuple:
        """(the line as the queue last answered, when it was read, why it could not be read or None)."""
        with self.lock:
            if self.kept and (now - self.kept[0]).total_seconds() < CACHE_SECONDS:
                return self.kept[1], self.kept[0], self.kept[2]
            try:
                raw, why = self.fetch(), None
                if not isinstance(raw, dict) or raw.get("schema") != 1 or not isinstance(raw.get("repos"), list):
                    raw, why = None, "the merge queue answered in a shape this store does not read"
            except (OSError, urllib.error.URLError, ValueError, TimeoutError) as err:
                raw, why = None, f"the merge queue could not be read ({type(err).__name__})"
            if raw is None and self.kept and self.kept[1] is not None:
                # Keep the last line seen, marked by its age, rather than a blank screen for one missed read.
                self.kept = (self.kept[0], self.kept[1], why)
                return self.kept[1], self.kept[0], why
            self.kept = (now, raw, why)
            return raw, now, why

    def landed(self, now: datetime) -> dict | None:
        """{repository: {"merges": [(landed at, who opened it, whether the engine did, pull request number or None)], "behind"}} of the last nine days
        (docs/merge-queue.md, `GET /landed`), or None: a queue that is away, or older than that answer, or one of its
        repositories it cannot tell of. A part would read as all of it."""
        with self.landed_lock:
            if self.kept_landed and (now - self.kept_landed[0]).total_seconds() < LANDED_SECONDS:
                return self.kept_landed[1]
            try:
                found = _landed(self.fetch_landed())
            except (OSError, urllib.error.URLError, ValueError, TimeoutError):
                found = None
            self.kept_landed = (now, found)
            return found


def _landed(raw) -> dict | None:
    if not isinstance(raw, dict) or raw.get("schema") != 1 or not isinstance(raw.get("repos"), list) or not raw["repos"]:
        return None
    out = {}
    for row in raw["repos"][:MAX_REPOS]:
        if not isinstance(row, dict) or not _REPO_RE.fullmatch(str(row.get("repo") or "")) or not isinstance(row.get("merges"), list):
            return None
        merges = [(_from_epoch(m.get("at")), _text(m.get("by"), 60), m.get("engine") is True, _whole(m.get("number"))) for m in row["merges"][:MAX_LANDED] if isinstance(m, dict)]
        out[row["repo"].rsplit("/", 1)[-1]] = {"merges": [m for m in merges if m[0] is not None], "behind": row.get("behind") is True}
    return out


def _run(run, now: datetime) -> dict | None:
    if not isinstance(run, dict):
        return None
    status = run.get("status") if run.get("status") in _RUN_STATUS else "queued"
    created, started, updated = _time(run.get("created_at")), _time(run.get("started_at")), _time(run.get("updated_at"))
    if created is None:
        return None
    running = status == "in_progress" or (started is not None and status != "completed")
    # Waited: from the run's creation to its start, or to now while it has not started.
    waited = (started - created).total_seconds() if started else ((now - created).total_seconds() if status != "completed" else None)
    ran = None
    if started:
        ran = ((updated if status == "completed" and updated else now) - started).total_seconds()
    return {"name": _text(run.get("name"), 120) or "a workflow", "status": status, "conclusion": _text(run.get("conclusion"), 30) or None,
            "running": running, "created_at": _iso(created), "started_at": _iso(started), "updated_at": _iso(updated),
            "waited_s": max(0, int(waited)) if waited is not None else None, "ran_s": max(0, int(ran)) if ran is not None else None,
            "url": _https(run.get("url"))}


def _work(found, company: str) -> dict | None:
    """The work a pull request belongs to: (repo, number, session_id, opened_at, short, kind, title, ghost) from the store's rows."""
    if found is None:
        return None
    _repo, _number, session_id, _at, _short, _kind, title, ghost = found
    return {"title": title or None, "open": f"/c/{company}/s/{session_id}",
            "ghost": {"id": ghost["id"]} if isinstance(ghost, dict) and ghost.get("id") else None}


def _entry(raw, repo: str, wanted: dict, company: str, now: datetime) -> dict | None:
    if not isinstance(raw, dict) or _whole(raw.get("number")) is None:
        return None
    number = raw["number"]
    doing = raw.get("doing") if raw.get("doing") in _DOING else "waiting"
    verdict = raw.get("verdict") if raw.get("verdict") in _VERDICTS else None
    enqueued, built = _from_epoch(raw.get("enqueued_at")), _from_epoch(raw.get("built_at"))
    sha = raw.get("queue_commit") if isinstance(raw.get("queue_commit"), str) and _SHA_RE.fullmatch(raw["queue_commit"]) else None
    runs = [r for r in (_run(r, now) for r in (raw.get("runs") or [])[:MAX_RUNS]) if r]
    return {"number": number, "title": _text(raw.get("title"), 200) or f"Pull request {number}", "author": _text(raw.get("author"), 60) or None,
            "position": _whole(raw.get("position")), "front": raw.get("front") is True, "doing": doing,
            "verdict": verdict if doing == "testing" else None,
            "failing": [_text(f, 120) for f in (raw.get("failing") or [])[:10] if _text(f, 120)] if doing == "testing" else [],
            "enqueued_at": _iso(enqueued), "waited_s": max(0, int((now - enqueued).total_seconds())) if enqueued else None,
            "built_at": _iso(built), "testing_s": max(0, int((now - built).total_seconds())) if built and doing == "testing" else None,
            "queue_commit": sha, "checks_url": f"https://github.com/{repo}/commit/{sha}/checks" if sha and len(sha) == 40 else None,
            "pr_url": f"https://github.com/{repo}/pull/{number}", "runs": runs,
            "work": _work(wanted.get((repo.lower(), number)), company)}


def _event(raw, repo: str, wanted: dict, company: str) -> dict | None:
    if not isinstance(raw, dict) or raw.get("what") not in _EVENTS or _whole(raw.get("number")) is None:
        return None
    at = _from_epoch(raw.get("at"))
    if at is None:
        return None
    number = raw["number"]
    return {"at": _iso(at), "what": raw["what"], "number": number, "title": _text(raw.get("title"), 200) or None,
            "why": _text(raw.get("why"), 400) or None, "shadow": raw.get("shadow") is True,
            "pr_url": f"https://github.com/{repo}/pull/{number}", "work": _work(wanted.get((repo.lower(), number)), company)}


def _repo(raw, wanted: dict, company: str, now: datetime) -> dict | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("repo"), str) or not _REPO_RE.fullmatch(raw["repo"]):
        return None
    if raw.get("candidates_only") is True:
        return None                        # the forge lane's candidates, for the broker's log route alone (`candidate`): it says nothing of a line
    repo = raw["repo"]
    stepped = _from_epoch(raw.get("stepped_at"))
    age = max(0, int((now - stepped).total_seconds())) if stepped else None
    entries = [e for e in (_entry(e, repo, wanted, company, now) for e in (raw.get("entries") or [])[:MAX_ENTRIES]) if e]
    events = [e for e in (_event(e, repo, wanted, company) for e in (raw.get("events") or [])[-MAX_EVENTS:]) if e]
    events.reverse()                       # newest first
    runs = [r for e in entries for r in e["runs"]]
    return {"repo": repo, "name": repo.split("/", 1)[1], "branch": _text(raw.get("branch"), 100) or None,
            "shadow": raw.get("shadow") is True, "build": _whole(raw.get("build")), "stepped_at": _iso(stepped), "age_s": age,
            "stale": age is None or age > STALE_SECONDS,
            "counts": {"testing": sum(1 for e in entries if e["doing"] == "testing"), "waiting": sum(1 for e in entries if e["doing"] != "testing"),
                       "runs_waiting": sum(1 for r in runs if not r["running"] and r["status"] != "completed"),
                       "runs_running": sum(1 for r in runs if r["running"])},
            "entries": entries, "events": events}


def answer(reader: Reader | None, tenants: list, wanted_rows, now: datetime) -> dict:
    """The line as the screens read it. `tenants`: [(Tenant, role)] the caller may read; `wanted_rows(tenant)`:
    that company's open pull requests with their work (sessions.live_wanted_rows)."""
    base = {"schema": 1, "generated_at": _iso(now), "repos": []}
    tenant = next((t for t, _role in tenants if reader is not None and t.slug == reader.company), None)
    if reader is None or tenant is None:
        return {**base, "state": "unavailable",
                "reason": "No merge line is served here: the store's configuration names no merge queue, or its line is not a company of yours."}
    raw, read_at, why = reader.read(now)
    if raw is None:
        return {**base, "state": "unavailable", "company": tenant.slug, "reason": why or "the merge queue has not answered yet"}
    wanted = {(r[0].lower(), r[1]): r for r in wanted_rows(tenant)}
    repos = [r for r in (_repo(r, wanted, tenant.slug, now) for r in raw["repos"][:MAX_REPOS]) if r]
    out = {**base, "state": "ok", "company": tenant.slug, "as_of": _iso(read_at), "age_s": max(0, int((now - read_at).total_seconds())),
           "identity": raw.get("identity") is not False, "repos": repos}
    if why:
        out["stale_reason"] = why
    return out


# -- the forge lane's candidates (the queue's `candidates` per repository, its own record: newest
# first, the last 200, kept across its restarts), for the broker's log route
MAX_CANDIDATES = 200
MAX_HOLDS = 10
_FULL_SHA_RE = re.compile(r"[0-9a-f]{40}")
_ENDED = ("landed", "red", "dropped")


def candidate_ask(data) -> dict | None:
    """`POST /v1/forge/candidates`: {"schema": 1, "repo": "<owner>/<name>", "sha": "<40 hex>"}, or None."""
    if (not isinstance(data, dict) or set(data) != {"schema", "repo", "sha"} or data["schema"] != 1
            or not isinstance(data["repo"], str) or not _REPO_RE.fullmatch(data["repo"])
            or not isinstance(data["sha"], str) or not _FULL_SHA_RE.fullmatch(data["sha"])):
        return None
    return {"repo": data["repo"], "sha": data["sha"]}


def candidate(raw: dict, repo: str, sha: str) -> dict:
    """{found, holds: [{number, head}], ended} for one commit of the lane in the repository
    named (`<owner>/<name>`, exactly); found False when it isn't one, or the queue keeps
    none for it. Held to its shape: anything else counts as not found."""
    for entry in (raw.get("repos") or [])[:MAX_REPOS] if isinstance(raw, dict) else []:
        name = str(entry.get("repo") or "") if isinstance(entry, dict) else ""
        if not _REPO_RE.fullmatch(name) or name.lower() != repo.lower():
            continue                        # the very repository, owner and name: never a same-named one
        if not isinstance(entry.get("candidates"), list):
            continue                        # only the forge lane keeps candidates; GitHub's line has none
        for found in (entry.get("candidates") or [])[:MAX_CANDIDATES] if isinstance(entry.get("candidates"), list) else []:
            if not isinstance(found, dict) or found.get("sha") != sha:
                continue
            holds = [{"number": h["number"], "head": h["head"]} for h in (found.get("holds") or [])[:MAX_HOLDS]
                     if isinstance(h, dict) and isinstance(h.get("number"), int) and not isinstance(h.get("number"), bool) and h["number"] > 0
                     and isinstance(h.get("head"), str) and _FULL_SHA_RE.fullmatch(h["head"])]
            ended = found.get("ended") if found.get("ended") in _ENDED else None
            return {"found": bool(holds), "holds": holds, "ended": ended}
    return {"found": False, "holds": [], "ended": None}
