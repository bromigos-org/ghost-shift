"""Scheduled jobs through VECTOR, the owner's direction bar and his feedback
(docs/lead.md, "Jobs, direction and feedback").

Three things the lead now does besides reading the owner's chat:

1. **A job, drafted.** The owner asks VECTOR to add, change, pause or resume
   a scheduled job ("sum up stale tickets every Monday at 9"). Both readings
   must say it is about a job (kind `schedule`); then both are asked for
   the job's details, and they must agree on the action, the job, when it
   runs, what it reads and how many tickets it may file, or nothing is
   drafted. The lead leaves a start request of kind `schedule` whose body is
   a schedule edit (one JSON object, below); the tick turns it into a pull
   request in the control repository and never merges it without the
   owner's yes. When the tick reports the draft, the lead asks that yes as
   a request in the session store: a card on every screen with the job's
   preview (when, what it reads, what it may write, its model tier, the
   pull request). The answer comes back like any other (resolutions.py):
   an owner's yes is a start request the tick decides by policy.yml, and
   for this kind that merges exactly the drafted file.

2. **Direction.** The owner's words from the direction bar (the store's
   owner-only route, docs/sessions.md "Direction") are read like a message
   in his private chat, with provenance `owner_direction`: two readings,
   the same refusals, the same policy. What came of it goes back to the
   store, for his screen.

3. **Feedback.** When the owner's thumbs down or comments repeat on one job
   (three down, or two comments, in 14 days), the lead drafts a `tune` of
   that job: his comments, added to its prompt, as a pull request that
   waits for his yes like any other draft.

The lead executes nothing: it leaves requests, asks questions and says what
happened. The tick decides. Standard library only.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

SCHEDULE_KIND = "schedule"
ACTIONS = ("add", "change", "pause", "resume")
TOOLS = ("github-read", "web", "tracker-read")
SCHEDULE_KEYS = {"action", "id", "name", "when", "tools", "may_file", "ghost_role", "prompt"}
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,48}")
ROLE_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
# One time a day, or several (`daily 06:35,10:35`, agentlib/schedules.py).
_WHEN = re.compile(r"(daily|weekdays|weekends|(?:mon|tue|wed|thu|fri|sat|sun)(?:,(?:mon|tue|wed|thu|fri|sat|sun)){0,6}) "
                   r"((?:[01][0-9]|2[0-3]):[0-5][0-9](?:,(?:[01][0-9]|2[0-3]):[0-5][0-9]){0,7})")
MAX_MAY_FILE = 3
MIN_PROMPT, MAX_PROMPT = 40, 4000
CARD_DAYS = 7
# Feedback that makes the lead draft a tune of a job, within this window.
TUNE_WINDOW = timedelta(days=14)
TUNE_DOWNS, TUNE_COMMENTS, MAX_NOTES = 3, 2, 5
POLL_SECONDS = 5.0


def wake_net() -> float:
    import storewake  # beside this file, here and in the image
    return storewake.NET_SECONDS
MAX_PAGE_BYTES = 2 * 1024 * 1024
VERBS = {"add": "Add", "change": "Change", "pause": "Pause", "resume": "Resume", "tune": "Tune"}
READS = {"github-read": "GitHub", "web": "the web", "tracker-read": "the tracker"}


def _whole(value, low: int = 0, high: int = 2 ** 62) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def one_line(text, limit: int) -> str:
    return " ".join(str(text).split())[:limit]


def utc(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------- a job, read

def jobs_of(feed: dict | None) -> dict:
    """{id: {name, when}} from the status feed's `schedules[]`."""
    out = {}
    for entry in (feed or {}).get("schedules") or []:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and ID_RE.fullmatch(entry["id"]):
            out[entry["id"]] = {"name": one_line(entry.get("name") or entry["id"], 120), "when": one_line(entry.get("when") or "", 60)}
    return out


def parse_schedule_reading(data: dict | None) -> dict | None:
    """One reading of a job's details (the strict object, already parsed
    with exactly SCHEDULE_KEYS), checked field by field; None if not one.
    Fields an action does not use must be null."""
    if not isinstance(data, dict) or set(data) != SCHEDULE_KEYS or data["action"] not in ACTIONS:
        return None
    action, job = data["action"], data["id"]
    if not isinstance(job, str) or not ID_RE.fullmatch(job):
        return None
    out = {"action": action, "id": job, "name": None, "when": None, "tools": None, "may_file": None, "ghost_role": None, "prompt": None}
    if data["name"] is not None:
        if not isinstance(data["name"], str) or not 1 <= len(data["name"].strip()) <= 80 or "\n" in data["name"]:
            return None
        out["name"] = one_line(data["name"], 80)
    if data["when"] is not None:
        when = " ".join(str(data["when"]).lower().split())
        if not isinstance(data["when"], str) or not _WHEN.fullmatch(when):
            return None
        out["when"] = when
    if data["tools"] is not None:
        if not isinstance(data["tools"], list) or not data["tools"] or not all(t in TOOLS for t in data["tools"]) or len(set(data["tools"])) != len(data["tools"]):
            return None
        out["tools"] = sorted(data["tools"])
    if data["may_file"] is not None:
        if not _whole(data["may_file"], 0, 50):
            return None
        out["may_file"] = data["may_file"]
    if data["ghost_role"] is not None:
        if not isinstance(data["ghost_role"], str) or not ROLE_RE.fullmatch(data["ghost_role"]):
            return None
        out["ghost_role"] = data["ghost_role"]
    if data["prompt"] is not None:
        if not isinstance(data["prompt"], str) or not 1 <= len(data["prompt"]) <= MAX_PROMPT or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", data["prompt"]):
            return None
        out["prompt"] = data["prompt"].strip()
    return out


# What both readings must say the same, per action: the job, and everything
# that decides what it may read and write and when.
AGREE = {"add": ("id", "when", "tools", "may_file"), "change": ("id", "when", "tools", "may_file"), "pause": ("id",), "resume": ("id",)}


def agree(local: dict | None, frontier: dict | None) -> bool:
    if local is None or frontier is None or local["action"] != frontier["action"]:
        return False
    return all(local[key] == frontier[key] for key in AGREE[frontier["action"]])


def refusal(reading: dict, jobs: dict) -> str | None:
    """Why a job VECTOR read cannot be drafted, in words for the owner, or
    None. The tick checks the same again, and more, on the file itself."""
    action, job = reading["action"], reading["id"]
    if action == "add":
        if job in jobs:
            return f"there is already a job called {job}"
        if not (reading["name"] and reading["when"] and reading["tools"] and reading["may_file"] is not None and reading["prompt"]):
            return "a new job needs a name, a time, what it reads, how many tickets it may file and what it should do"
        if len(reading["prompt"]) < MIN_PROMPT:
            return "what the job should do is too short to brief it"
    elif job not in jobs:
        return f"there is no job called {job}"
    if action == "change" and not any(reading[k] is not None for k in ("name", "when", "tools", "may_file", "ghost_role")):
        return "it does not say what to change"
    if action in ("change", "pause", "resume") and reading["prompt"]:
        return "a job's brief is changed by a pull request of its own, not by a change of its settings"
    tools = reading["tools"] or []
    if "github-read" in tools and "web" in tools:
        return "one job may not read both GitHub and the web (private data and a way out)"
    if reading["may_file"] is not None and reading["may_file"] > MAX_MAY_FILE:
        return f"a job VECTOR drafts may file at most {MAX_MAY_FILE} tickets a run"
    return None


def edit_of(reading: dict) -> dict:
    """The schedule edit the tick applies (docs/lead.md): one JSON object."""
    action = reading["action"]
    edit = {"schedule_edit": 1, "action": action, "id": reading["id"]}
    if action in ("add", "change"):
        edit["set"] = {k: reading[k] for k in ("name", "when", "tools", "may_file", "ghost_role") if reading[k] is not None}
    if action == "add":
        edit["prompt"] = reading["prompt"]
    return edit


def tune_edit(job: str, notes: list) -> dict:
    return {"schedule_edit": 1, "action": "tune", "id": job, "notes": notes}


def when_words(when: str | None, timezone_name: str) -> str:
    if not when:
        return "as now"
    days, at = when.split(" ")
    days = {"daily": "every day", "weekdays": "weekdays", "weekends": "weekends"}.get(days, days.replace(",", ", ").title())
    zone = {"America/Los_Angeles": "PT", "America/New_York": "ET", "UTC": "UTC"}.get(timezone_name, timezone_name)
    return f"{days} {at} {zone}"


def preview_of(edit: dict, jobs: dict, company: str, timezone_name: str, because: str = "asked") -> dict:
    """What the owner's card shows (the store's request `schedule`)."""
    job = jobs.get(edit["id"]) or {}
    settings = edit.get("set") or {}
    title = settings.get("name") or job.get("name") or edit["id"]
    when = settings.get("when") or job.get("when") or None
    out = {"action": edit["action"], "company": company, "id": edit["id"], "title": one_line(title, 120), "when": when, "timezone": timezone_name,
           "tools": settings.get("tools"), "may_file": settings.get("may_file"), "auto_start": False,
           # No per-job model setting yet: every job runs Claude on the
           # company's accounts.
           "model_tier": "subscription", "ghost_role": settings.get("ghost_role"), "because": because}
    return {k: v for k, v in out.items() if v is not None}


def line_of(preview: dict, timezone_name: str) -> str:
    """The one line VECTOR says: when, what it reads, what it may write, the
    model tier and the company."""
    verb = VERBS[preview["action"]]
    parts = [f"{preview['title']} ({preview['company']})"]
    if preview["action"] in ("add", "change"):
        parts.append(when_words(preview.get("when"), timezone_name))
        if preview.get("tools"):
            parts.append("reads " + " and ".join(READS[t] for t in preview["tools"]))
        if preview.get("may_file") is not None:
            parts.append("digest only" if preview["may_file"] == 0 else f"may file up to {preview['may_file']} tickets for your label")
        parts.append(f"model: {preview['model_tier']}")
    return one_line(f"Drafting for your yes: {verb.lower()} the job " + " · ".join(parts) + ". A card asks you once the pull request is up; "
                    "nothing changes until you say yes.", 600)


def card_event(business: str, request_id: str, preview: dict, pr: dict, now: float) -> dict:
    """The request that asks the owner's yes, in the draft's session
    (`lead:<request id>`), with the job's preview. Owners only answer it."""
    verb = VERBS[preview["action"]]
    key = hashlib.sha256(f"schedule.card.v1|{business}|{request_id}".encode()).hexdigest()[:32]
    schedule = {**preview, "pr": {k: v for k, v in pr.items() if v is not None}}
    payload = {
        "category": "direction", "question": one_line(f"{verb} the job {preview['title']}?", 200),
        "scope": one_line(f"Merge the pull request #{pr.get('number')} in {pr.get('repo')}: schedules/{preview['id']}.md", 200),
        "why": "You asked for this job; nothing changes until you say yes." if preview.get("because") == "asked"
               else "Your feedback on this job repeated; this adds your comments to its brief.",
        "options": [{"id": "yes", "label": f"{verb} it", "effect": "the tick merges exactly this file", "kind": "choose"},
                    {"id": "not_now", "label": "Not now", "effect": "nothing changes; the pull request stays for a person", "kind": "decline"}],
        "recommendation": None, "eligible": {"roles": ["owner"], "subs": []}, "continue": True,
        "expires_at": utc(now + CARD_DAYS * 86400), "schedule": schedule,
    }
    return {"type": "request.opened", "session": {"anchor": f"lead:{request_id}", "kind": "fleet_task", "origin": "owner"}, "occurred_at": utc(now),
            "actor": {"kind": "lead", "id": f"lead-{business}"}, "source": {"adapter": "lead", "key": f"ask/{key}"}, "class": "work", "payload": payload}


# ------------------------------------------------------------- the desk

class Cursor:
    """A small file holding how far a poll has read (`after`)."""

    def __init__(self, path: str):
        self.path = path
        try:
            with open(path, encoding="ascii") as handle:
                value = json.load(handle).get("after")
            self.after = value if _whole(value) else 0
        except (OSError, ValueError, AttributeError):
            self.after = 0

    def save(self, after: int) -> None:
        self.after = after
        temp = self.path + ".tmp"
        try:
            handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(handle, "w", encoding="ascii") as out:
                json.dump({"after": after}, out)
            os.replace(temp, self.path)
        except OSError:
            pass


class Desk:
    """The lead's background work for jobs, direction and feedback: reads the
    store's writers' port (the lead's own token, its own tenant) and the
    broker's results, and hands everything to the lead to decide or to say."""

    def __init__(self, lead, opener, read_token, clock=time.time):
        self.lead, self.opener, self.read_token, self.clock = lead, opener, read_token, clock
        settings = lead.settings
        base = os.path.dirname(settings.log_path)
        self.directions = Cursor(os.path.join(base, "directions-cursor.json"))
        self.feedback = Cursor(os.path.join(base, "feedback-cursor.json"))
        self.seen_feedback: list = []
        self.tuned: dict = {}
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.lead.settings.sessions_url)

    def _store(self, method: str, path: str, body: dict | None = None):
        token = self.read_token()
        if not token:
            return 0, None
        data = json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii") if body is not None else None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-lead"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{self.lead.settings.sessions_url}{path}", data=data, method=method, headers=headers)
        try:
            with self.opener(request, 10) as response:
                status, raw = response.status, response.read(MAX_PAGE_BYTES + 1)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, None
        except (urllib.error.URLError, http.client.HTTPException, OSError):
            return 0, None
        if len(raw) > MAX_PAGE_BYTES:
            return status, None
        try:
            answer = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return status, None
        return status, answer if isinstance(answer, dict) else None

    # -- direction -----------------------------------------------------------
    def poll_directions(self) -> int:
        status, page = self._store("GET", f"/v1/directions?after={self.directions.after}&limit=20")
        items = (page or {}).get("directions") if status == 200 else None
        if not isinstance(items, list):
            return 0
        done = 0
        for item in items:
            if not isinstance(item, dict) or not _whole(item.get("tenant_seq"), 1):
                continue
            if item.get("state") == "queued":
                self.direct(item)
            self.directions.save(item["tenant_seq"])
            done += 1
        return done

    def direct(self, item: dict) -> None:
        """One direction, read as the owner's words. Its receipt must say an
        owner of this business gave exactly this text; the signature itself
        is not checked here (the image is the standard library only).

        A message to a channel (docs/sessions.md, "Messages in a channel":
        `target`, a line, General or a goal) may also be a member's: it is
        read as about that channel, a member's words with their own
        provenance (`member_message`, which only ever proposes, never starts
        work alone), and the answer goes back into the channel with what came
        of it (`did`)."""
        direction_id, text, receipt = item.get("direction_id"), item.get("text"), item.get("receipt") or {}
        target = item.get("target") if isinstance(item.get("target"), dict) else None
        roles = ("owner", "member") if target else ("owner",)
        if (not isinstance(direction_id, str) or not re.fullmatch(r"dir_[0-9a-hjkmnp-tv-z]{26}", direction_id) or not isinstance(text, str)
                or not text.strip() or receipt.get("role") not in roles or receipt.get("tenant") != self.lead.settings.business
                or receipt.get("direction_id") != direction_id or receipt.get("text_sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest()
                or not isinstance(item.get("sig"), str) or (target is not None and receipt.get("target") != target)):
            self.lead.log.say(event="direction", result="not_ours")
            return
        given = receipt.get("given_at") if isinstance(receipt.get("given_at"), str) else utc(self.clock())
        words = text[:8000]
        if target is not None:
            words = channel_context(item, receipt.get("role")) + words
            # Seen, as a signal before the answer comes (docs/lead.md, "Messages in a channel"): one reaction, never a reply.
            self._store("POST", "/v1/reactions", {"item": {"kind": "message", "id": direction_id}, "emoji": "1f440"})
        provenance = "owner_direction" if receipt.get("role") == "owner" else "member_message"
        answer = self.lead.intake({"text": words, "provenance": provenance, "channel": "direction", "ref": f"direction:{direction_id}",
                                   "received_at": given})
        if answer.get("outcome") == "working":
            job = self.lead.job_for(f"direction:{direction_id}")
            if job is not None and job.done.wait(self.lead.settings.model_seconds + 30) and job.answer is not None:
                answer = job.answer
        state = "read" if answer.get("outcome") in ("working", "busy") else "answered"
        self._store("POST", f"/v1/directions/{direction_id}/outcome", {"state": state, "outcome": answer.get("outcome"), "line": answer.get("line"),
                                                                       "request_id": answer.get("request_id")})
        if target is not None and state == "answered" and isinstance(answer.get("line"), str) and answer["line"].strip():
            job = self.lead.job_for(f"direction:{direction_id}")
            self._store("POST", f"/v1/directions/{direction_id}/answer", {"key": f"lead-{direction_id[4:]}", "text": answer["line"][:4000],
                                                                          "did": did_of(answer, job.filed if job is not None else {})})
        self.lead.log.say(event="direction", result=state, outcome=answer.get("outcome"), target=(target or {}).get("kind"))

    # -- feedback ------------------------------------------------------------
    def poll_feedback(self) -> int:
        status, page = self._store("GET", f"/v1/feedback?after={self.feedback.after}&limit=100")
        items = (page or {}).get("feedback") if status == 200 else None
        if not isinstance(items, list):
            return 0
        for item in items:
            if isinstance(item, dict) and _whole(item.get("tenant_seq"), 1):
                self.seen_feedback.append(item)
                self.feedback.save(item["tenant_seq"])
        if items:
            self.consider_tunes()
        return len(items)

    def consider_tunes(self) -> list:
        """Jobs whose feedback repeated in the window and that were not tuned
        in it: a `tune` draft each, with the owner's comments as its notes."""
        now = self.clock()
        horizon = now - TUNE_WINDOW.total_seconds()
        recent = []
        for item in self.seen_feedback:
            try:
                at = datetime.strptime(item.get("at") or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
            if at >= horizon:
                recent.append(item)
        self.seen_feedback = recent
        drafted = []
        by_job: dict = {}
        for item in recent:
            target = item.get("target") or {}
            if target.get("kind") == "schedule" and isinstance(target.get("ref"), str) and ID_RE.fullmatch(target["ref"]):
                by_job.setdefault(target["ref"], []).append(item)
        for job, items in sorted(by_job.items()):
            downs = sum(1 for i in items if i.get("rating") == "down")
            comments = [one_line(self.lead.redact(i["comment"]), 200) for i in items if isinstance(i.get("comment"), str) and i["comment"].strip()]
            if (downs < TUNE_DOWNS and len(comments) < TUNE_COMMENTS) or self.tuned.get(job, 0) >= horizon:
                continue
            notes = list(dict.fromkeys(comments))[:MAX_NOTES] or ["The owner rated this job's runs down several times this fortnight."]
            if self.lead.draft_tune(job, notes, [i["feedback_id"] for i in items if isinstance(i.get("feedback_id"), str)]):
                self.tuned[job] = now
                drafted.append(job)
        return drafted

    def run(self, stop: threading.Event) -> None:
        delay = POLL_SECONDS
        looked = -1e18
        while not stop.wait(delay):
            try:
                self.lead.poll_results()
                wake = getattr(self.lead, "wake", None)
                # The owner's direction and feedback: on the store's word that
                # some came (storewake.py), and at least every NET_SECONDS while
                # it follows; every pass while it does not, as before.
                due = (wake is None or not wake.following or wake.take("desk") or time.monotonic() - looked >= wake_net())
                if self.enabled and due:
                    looked = time.monotonic()
                    moved = self.poll_directions() + self.poll_feedback()
                    delay = POLL_SECONDS if moved or delay <= POLL_SECONDS else delay
            except Exception as error:  # noqa: BLE001  (the desk must not die)
                self.lead.log.say(event="desk", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 300.0)


def channel_context(item: dict, role: str | None) -> str:
    """The line the lead reads before a message sent in a channel: where it
    was sent, by whom, to whom, and its links, as information."""
    target = item.get("target") or {}
    where = {"line": f"the channel of the line of work \"{item.get('where') or target.get('ref')}\"", "company": "the company's General channel",
             "goal": f"a message about the goal {target.get('ref')}"}.get(target.get("kind"), "a channel")
    who = item.get("from") or ("an owner" if role == "owner" else "a member")
    parts = [f"(Sent in {where} by {who}, {'an owner' if role == 'owner' else 'a member'} of the company"]
    if item.get("to"):
        parts.append(f", to the ghost {item['to']}")
    links = [u for u in item.get("links") or [] if isinstance(u, str)][:10]
    if links:
        parts.append(f"; links: {' '.join(links)}")
    parts.append(". Answer it there; anything you file is about that line. "
                 + ("Only an owner's word may steer running work or change a page." if role != "owner" else "") + ")\n")
    return "".join(parts)


def did_of(answer: dict, filed: dict) -> dict:
    """What came of a message, for the channel's answer: a ticket the lead
    filed or proposed (its request and title), else words."""
    if filed.get("request_id") and answer.get("outcome") in ("starting", "proposing", "filed"):
        did = {"kind": "ticket", "ref": f"lead:{filed['request_id']}"}
        if isinstance(filed.get("title"), str) and filed["title"].strip():
            did["title"] = filed["title"][:200]
        return did
    return {"kind": "answer"}

