"""Scheduled jobs through VECTOR, the owner's direction bar and his feedback
(docs/lead.md, "Jobs, direction and feedback").

Four things the lead now does besides reading the owner's chat:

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

4. **The morning brief.** Once a local day the lead posts its company's
   founder brief to the session store, its counts the status feed's for
   the day (`MorningBrief`, at the end of this file).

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
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
# How often a rest looks whether the stream or the held results question went away.
REST_STEP_SECONDS = 0.5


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


# Settings of a job that a draft from chat cannot set (what it reads beyond
# TOOLS, the events it starts on): named in the message, said back by name.
_UNDRAFTABLE = re.compile(r"`?\bon:[ \t]*[a-z][a-z-]{0,30}`?|\b[a-z]+-read\b")


def change_question(reading: dict, jobs: dict, text: str, timezone_name: str) -> str | None:
    """A change that names nothing a draft sets, as the question that
    settles it: the job as it is, what VECTOR can draft for it, and the
    settings the message names that only a pull request changes. None for
    any other reading (refusal() says why, if anything)."""
    job = jobs.get(reading["id"])
    if reading["action"] != "change" or job is None or reading["prompt"] or any(reading[k] is not None for k in ("name", "when", "tools", "may_file", "ghost_role")):
        return None
    named = list(dict.fromkeys(m.group(0).strip("`") for m in _UNDRAFTABLE.finditer(text) if m.group(0).strip("`") not in TOOLS))[:4]
    now = f", now {when_words(job['when'], timezone_name)}" if _WHEN.fullmatch(job["when"] or "") else ""
    line = (f"Noted, nothing drafted yet: what should change in {job['name']} ({reading['id']}{now})? "
            f"I can draft (1) when it runs, (2) what it reads ({', '.join(TOOLS)}), (3) how many tickets it may file (at most {MAX_MAY_FILE}), "
            f"or (4) its ghost role.")
    if named:
        line += (f" {', '.join(named)} {'is' if len(named) == 1 else 'are'} not something I draft: that is a pull request to "
                 f"schedules/{reading['id']}.md, so send it as a proposal (Title:, Why:, Done when:, Size: lines) and I file it as one.")
    return line


# -- a job asked for from the command line ------------------------------------
#
# `bromigos ghosts schedule add` (bromigOS docs/ghosts.md, "Jobs and making
# things") sends one JSON object, and nothing else, as the text of the
# owner-only direction write (POST /v1/t/{company}/direction):
#
#     {"kind": "bromigos.schedule_action", "schema": 1, "action": "add",
#      "company": "example-co", "job": null, "title": "Weekly digest",
#      "does": "Sum up the week's merged work", "when": "every Monday at 9:00",
#      "model_tier": "local"}
#
# It is the owner's own answers, typed and shown to them before it was sent,
# so code reads it, never a model: the edit below, drafted like any job
# VECTOR drafts (a pull request the tick opens, merged only on the owner's yes
# to its card). Only an add is sent today; the CLI offers nothing else.

ACTION_KIND = "bromigos.schedule_action"
ACTION_KEYS = {"kind", "schema", "action", "company", "job", "title", "does", "when", "model_tier"}
# The store's tier (sessions/overview.py TIERS) as the job file's `model`
# (docs/schedules.md, "Which model"; sessions/schedboard.py `model_of`):
# `frontier` is the gateway's stronger model, `subscription` is Claude.
TIER_MODEL = {"local": "local", "frontier": "gateway", "subscription": "frontier"}
MODEL_TIER = {model: tier for tier, model in TIER_MODEL.items()}
# What a job asked for from the command line reads, and may file: the CLI asks
# neither, so the narrowest digest (the owner sees both on the card).
ACTION_TOOLS = ["github-read"]
# What the tick holds a drafted job's name, time and brief to (scripts/agentlib/scheduledraft.py `parse_edit`).
_ACTION_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}")
MAX_ACTION_WHEN, MIN_ACTION_DOES = 40, 20
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def action_of(text) -> dict | None:
    """The command line's job request, when the text is exactly one JSON
    object of that kind (whatever else is in it, checked by `action_edit`);
    None for anything else, which is read as words."""
    if not isinstance(text, str) or not text.strip().startswith("{"):
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("kind") == ACTION_KIND else None


def slug_of(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:49].strip("-")


def action_edit(action: dict, business: str, jobs: dict) -> tuple:
    """(the schedule edit, None) for the command line's job request, or (None,
    why it cannot be drafted, in words for the owner). The tick holds the
    edit to the same rules again, and more, on the file itself."""
    if set(action) != ACTION_KEYS or action["schema"] != 1 or not _whole(action["schema"], 1, 1):
        return None, "the job request from the command line is not one this lead reads (schema 1, its fields exactly)"
    if action["company"] != business:
        return None, "the job request names another company"
    if action["action"] != "add" or action["job"] is not None:
        return None, "only adding a job is taken from the command line"
    title, does, when, tier = action["title"], action["does"], action["when"], action["model_tier"]
    if not isinstance(title, str) or not _ACTION_NAME.fullmatch(title.strip()):
        return None, "a job's title is up to 61 letters, digits, spaces, dots, dashes and underscores"
    title = title.strip()
    if (not isinstance(does, str) or not MIN_ACTION_DOES <= len(does.strip()) <= MAX_PROMPT or _CONTROL.search(does.replace("\r\n", "\n"))
            or any(line.strip() == "---" for line in does.splitlines())):
        return None, f"what the job does each run is {MIN_ACTION_DOES} to {MAX_PROMPT} characters of plain text"
    if not isinstance(when, str) or not when.strip() or len(" ".join(when.split())) > MAX_ACTION_WHEN or "\n" in when.strip():
        return None, f"when it runs is one line of at most {MAX_ACTION_WHEN} characters, for example \"every Monday at 9:05\""
    if not isinstance(tier, str) or tier not in TIER_MODEL:
        return None, "the model is local, subscription (Claude) or frontier (the gateway's model)"
    slug = slug_of(title)
    if not slug or not ID_RE.fullmatch(slug):
        return None, "a job's title needs a letter or a digit"
    job_id = slug if slug not in jobs else next((f"{slug[:44]}-{n}" for n in range(2, 99) if f"{slug[:44]}-{n}" not in jobs), "")
    if not job_id:
        return None, f"there are too many jobs called {slug} already"
    edit = {"schedule_edit": 1, "action": "add", "id": job_id,
            "set": {"name": title, "when": " ".join(when.split()), "tools": list(ACTION_TOOLS), "may_file": 0, "model": TIER_MODEL[tier]},
            "prompt": does.replace("\r\n", "\n").strip()}
    return edit, None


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
    if not _WHEN.fullmatch(when):
        return when         # the owner's own words (a job from the command line): the tick reads them into the file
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
           # The edit's model, as the store's tier; without one the job runs
           # Claude on the company's accounts.
           "model_tier": MODEL_TIER.get(settings.get("model"), "subscription"), "ghost_role": settings.get("ghost_role"), "because": because}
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
        # When the desk last looked at once for a dropped follower (`rest`).
        self._drop_looked = -1e18

    @property
    def enabled(self) -> bool:
        return bool(self.lead.settings.sessions_url)

    def order(self, direction_id: str, ref: str) -> str:
        """An owner's "take these first" for one ticket, by the store (sessions.py `direction_order`): `done`, `present`, `unknown`,
        or why not, in words."""
        status, answer = self._store("POST", f"/v1/directions/{direction_id}/order", {"ref": ref}, seconds=60, errors=True)
        if status == 200:
            data = (answer or {}).get("data")
            return "present" if isinstance(data, dict) and data.get("result") == "present" else "done"
        if status == 404:
            return "unknown"
        why = ((answer or {}).get("error") or {}).get("message") if isinstance((answer or {}).get("error"), dict) else None
        return one_line(why, 160) if isinstance(why, str) and why.strip() and status in (403, 409, 422) else "the tracker did not take it now: say it again in a minute"

    def _store(self, method: str, path: str, body: dict | None = None, seconds: float = 10, errors: bool = False):
        token = self.read_token()
        if not token:
            return 0, None
        data = json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii") if body is not None else None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-lead"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{self.lead.settings.sessions_url}{path}", data=data, method=method, headers=headers)
        try:
            with self.opener(request, seconds) as response:
                status, raw = response.status, response.read(MAX_PAGE_BYTES + 1)
        except urllib.error.HTTPError as error:
            with error:
                if not errors:
                    return error.code, None
                status, raw = error.code, error.read(MAX_PAGE_BYTES + 1)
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
        who = proposer(item, receipt)
        if who == "owner" and (receipt.get("by_ghost") or item.get("from_seat") is True) and action_of(text) is not None:
            # A job from the command line is the owner's own hand alone: one their ghost brought, or VECTOR's account sent, drafts nothing.
            who = ""
        answer = self.lead.intake({"text": words, "provenance": provenance, "channel": "direction", "ref": f"direction:{direction_id}",
                                   "received_at": given, "in_channel": target is not None, "proposer": who, "order": item.get("order")})
        if answer.get("outcome") == "working":
            job = self.lead.job_for(f"direction:{direction_id}")
            if job is not None and job.done.wait(self.lead.settings.model_seconds + 30) and job.answer is not None:
                answer = job.answer
        job = self.lead.job_for(f"direction:{direction_id}")
        # A question about another company that its own facts may answer (factasking.py): the owner's own, not his VECTOR's for him;
        # asked beside the desk, and said to this owner alone.
        asking = target is None and proposer(item, receipt) == "owner" and job is not None and job.no_work and self.lead.fact_asking.asks(words)
        state = "read" if asking or answer.get("outcome") in ("working", "busy") else "answered"
        # Today's reply first, as `read`: he has it whatever becomes of the question, a restart in the middle too.
        status = self._outcome(direction_id, state, answer)
        if asking:
            # The store did not take it: nothing is asked, and that reply is told again beside the desk.
            self.lead.fact_asking.later(direction_id, words if status == 200 else "", lambda said: self._outcome(
                direction_id, "answered", answer if said is None else {**answer, "outcome": "answered", "line": said}))
        if target is not None and state == "answered" and isinstance(answer.get("line"), str) and answer["line"].strip():
            job = self.lead.job_for(f"direction:{direction_id}")
            self.answer(direction_id, f"lead-{direction_id[4:]}", answer["line"], did_of(answer, job.filed if job is not None else {}))
        self.lead.log.say(event="direction", result=state, outcome=answer.get("outcome"), target=(target or {}).get("kind"))

    def _outcome(self, direction_id: str, state: str, answer: dict) -> int:
        return self._store("POST", f"/v1/directions/{direction_id}/outcome", {"state": state, "outcome": answer.get("outcome"), "line": answer.get("line"),
                                                                              "request_id": answer.get("request_id")})[0]

    def answer(self, direction_id: str, key: str, text: str, did: dict) -> int:
        """One answer to a message in a channel; the store's status."""
        return self._store("POST", f"/v1/directions/{direction_id}/answer", {"key": key, "text": text[:4000], "did": did})[0]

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

    def followers(self) -> tuple:
        """(stream, results): whether the store's stream follows (it wakes
        the desk for direction and feedback, storewake.py) and whether the
        broker holds the results question (lead.py `follow_results`), each
        on its own."""
        wake = getattr(self.lead, "wake", None)
        return (wake is not None and bool(wake.following), bool(getattr(self.lead, "results_following", False)))

    def streamed(self) -> bool:
        """Both follow: only then the desk has nothing to ask on a clock."""
        return all(self.followers())

    def rest(self, stop: threading.Event, seconds: float, was: tuple = (False, False)) -> str:
        """Wait for the next pass: `stop`, `event` (the store said a
        direction or feedback came; the wake is taken here, so it ends one
        wait only), `dropped` (either follower that followed when the last
        pass began went away, during that pass or since, whatever the other
        does: look now, then keep the clock) or `clock`. `was`: the
        followers when the last pass began. While both follow, the clock is
        the net (NET_SECONDS, ten minutes); while not, the desk's own
        `seconds`, as before. A drop looks at once at most once per
        `seconds`: a second drop within that (the other follower going
        while the desk reads for the first, or a stream that keeps
        dropping) is taken by the clock `seconds` after the last drop's
        look, so drops never make the desk look faster than its clock."""
        wake = getattr(self.lead, "wake", None)
        event = wake.events.get("desk") if wake is not None else None
        interval = seconds

        def dropped() -> bool:
            now = self.followers()
            return any(before and not after for before, after in zip(was, now))

        def on_drop():
            """'dropped' when a look is owed now; else the clock's deadline
            the drop brings forward to."""
            if time.monotonic() - self._drop_looked >= interval:
                self._drop_looked = time.monotonic()
                return "stop" if stop.is_set() else "dropped"
            return self._drop_looked + interval

        deadline = None
        if dropped():
            owed = on_drop()
            if isinstance(owed, str):
                return owed
            deadline = owed
        was = tuple(a or b for a, b in zip(was, self.followers()))
        if all(was):
            seconds = max(seconds, wake_net())
        deadline = min(deadline if deadline is not None else float("inf"), time.monotonic() + seconds)
        while not stop.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                return "clock"
            if event is not None:
                if event.wait(min(left, REST_STEP_SECONDS)):
                    event.clear()
                    return "stop" if stop.is_set() else "event"
            elif stop.wait(min(left, REST_STEP_SECONDS)):
                break
            if dropped():
                owed = on_drop()
                if isinstance(owed, str):
                    return owed
                deadline = min(deadline, owed)
                was = tuple(a and b for a, b in zip(was, self.followers()))
        return "stop"

    def run(self, stop: threading.Event) -> None:
        """The desk's passes: once on start (what came while it was down),
        then on the store's word, a dropped stream or the clock. While the
        stream and the broker's held results question both follow, nothing
        here asks on a clock but the ten-minute net."""
        delay = POLL_SECONDS
        looked = -1e18
        why = "start"
        while why != "stop" and not stop.is_set():
            was = self.followers()
            try:
                if why == "event":
                    self.lead.log.say(event="desk", result="woken", reason="stream")
                if not getattr(self.lead, "results_following", False):
                    # The results follower holds the broker's waiting question
                    # (lead.py `follow_results`); against an older broker, asked here.
                    self.lead.poll_results()
                wake = getattr(self.lead, "wake", None)
                # The owner's direction and feedback: on the store's word that
                # some came (storewake.py), and at least every NET_SECONDS while
                # it follows; every pass while it does not, as before.
                due = (wake is None or not wake.following or why in ("event", "start", "dropped") or time.monotonic() - looked >= wake_net())
                if self.enabled and due:
                    looked = time.monotonic()
                    moved = self.poll_directions() + self.poll_feedback()
                    delay = POLL_SECONDS if moved or delay <= POLL_SECONDS else delay
            except Exception as error:  # noqa: BLE001  (the desk must not die)
                self.lead.log.say(event="desk", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 300.0)
            why = self.rest(stop, delay, was)


def proposer(item: dict, receipt: dict) -> str:
    """Who sent it, as the store signed and told it (docs/lead.md, "Who
    proposed it"): "owner", "seat" (VECTOR's account), or '' for anyone else
    and for what a person's VECTOR carried, which that person may not have
    written. "carried" where the store checked that it comes from a message
    the owner sent (`owners_message`): known to be asked for, and still read
    in full, since VECTOR reads other people's text too. Never from the text."""
    if receipt.get("through"):
        return "carried" if receipt.get("owners_message") is True and receipt.get("role") == "owner" else ""
    return "owner" if receipt.get("role") == "owner" else "seat" if item.get("from_seat") is True else ""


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


# -- the founder's morning brief -----------------------------------------------
#
# Posted by the lead each day (docs/lead.md, "The morning brief"; ticket 2934,
# after ticket 1381's storage).
#
# The session store keeps one brief a day for the founder the company names
# (`brief_to`; docs/sessions.md, "The founder's brief"), but until now nothing
# posted one: a brief was kept only when the lead was told to. This pass posts
# it by itself, once a local day, at or after BRIEF_AT in the business's time
# zone, from the business's status feed (the broker's mirror the lead already
# reads):
#
# - **counts**: the feed's `counts.today` (since midnight in the feed's
#   `timezone`: runs started, from the Runs ledger; pull requests merged; items
#   still stuck or blocked that got the label today; the reviewer's
#   rejections, from the Reviews ledger), each as the feed gives it, and the
#   Needs-you lane's count. A count the tick could not read (null) is left out
#   and named in a line, never posted as 0.
# - **links**: the tick run that wrote the feed (`tick_url`).
# - **lines**: the feed's `headline`, which code makes from the same counts.
#
# Code writes every word; no model is asked. The feed must be today's (its
# `generated_at` on the brief's local day) and not stale, else the pass waits
# for the next tick's. The key is the business's and the day's own, and a
# retry resends the same body, so a brief the store kept before a lost answer
# comes back `duplicate`, never a second brief.

# The local time from which the day's brief is posted (before the 07:35
# Founders brief digest, schedules/founders-brief.md).
BRIEF_AT = (7, 30)
BRIEF_POLL_SECONDS = 300.0
BRIEF_TITLE = "Good morning"
# The feed's `counts.today` fields, in order, and how the brief labels each.
BRIEF_COUNTS = (("started", "runs started today"), ("merged", "merged today"), ("stuck", "stuck today"),
                ("blocked", "blocked today"), ("rejected", "turned down in review today"))
BRIEF_NEEDS_YOU = "need you now"
# The store's own limits (sessions.py MAX_BRIEF_LINE): a longer headline is cut.
MAX_BRIEF_LINE = 400
# What the store answers that no retry today can change: the day is settled.
BRIEF_SETTLED = ("already_posted", "conflict", "no_recipient", "recipient_changed", "brief_expired", "unknown_page")


def _brief_zone(name):
    """The business's time zone (the feed's required `timezone`, an IANA
    name), or None when it is missing or cannot be resolved: never UTC in
    its place, which would post before 07:30 or for the wrong local day."""
    if not isinstance(name, str) or not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _brief_time(text):
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def brief_key(business: str, day: str) -> str:
    """The store's key for this business's brief of this day: the same on
    every retry and after a restart."""
    return hashlib.sha256(f"founder-brief|{business}|{day}".encode("utf-8")).hexdigest()[:32]


def build_brief(feed: dict, now: float, business: str = "") -> tuple:
    """(day, body) of today's brief from the status feed, or (day, None)
    and why not: ("early" before BRIEF_AT, "no_feed", "bad_zone" when its
    `timezone` is missing or unknown, "stale_feed" when the feed is not
    today's, past its `stale_after` or has no readable `stale_after`,
    "no_counts")."""
    if not isinstance(feed, dict):
        return None, "no_feed"
    zone = _brief_zone(feed.get("timezone"))
    if zone is None:
        return None, "bad_zone"
    local = datetime.fromtimestamp(now, timezone.utc).astimezone(zone)
    day = local.date().isoformat()
    if (local.hour, local.minute) < BRIEF_AT:
        return day, "early"
    made, stale = _brief_time(feed.get("generated_at")), _brief_time(feed.get("stale_after"))
    if made is None or made.astimezone(zone).date().isoformat() != day or stale is None or now > stale.timestamp():
        return day, "stale_feed"
    today = (feed.get("counts") or {}).get("today") if isinstance(feed.get("counts"), dict) else None
    today = today if isinstance(today, dict) else {}
    counts, unread = [], []
    for field, label in BRIEF_COUNTS:
        value = today.get(field)
        if _whole(value, 0, 2 ** 31 - 1):
            counts.append({"label": label, "value": value})
        else:
            unread.append(field)
    lanes = feed.get("lanes") if isinstance(feed.get("lanes"), list) else []
    needs_you = next((lane.get("count") for lane in lanes if isinstance(lane, dict) and lane.get("id") == "needs_you"), None)
    if _whole(needs_you, 0, 2 ** 31 - 1):
        counts.append({"label": BRIEF_NEEDS_YOU, "value": needs_you})
    if not counts:
        return day, "no_counts"
    links = []
    tick = feed.get("tick_url")
    if isinstance(tick, str) and tick.startswith("https://github.com/") and "/actions/runs/" in tick:
        links.append({"kind": "run", "label": "The tick these counts are from", "url": tick})
    lines = []
    headline = feed.get("headline")
    if isinstance(headline, str) and headline.strip():
        lines.append(" ".join(headline.split())[:MAX_BRIEF_LINE])
    if unread:
        lines.append(f"Not read by the tick, so not counted: {', '.join(unread)}.")
    name = business or str(feed.get("business") or "")
    return day, {"schema": 1, "key": brief_key(name, day), "day": day, "title": BRIEF_TITLE, "counts": counts, "links": links, "lines": lines}


class MorningBrief:
    """The lead's daily pass that posts the founder's morning brief."""

    def __init__(self, lead, opener, read_token, clock=time.time):
        self.lead, self.opener, self.read_token, self.clock = lead, opener, read_token, clock
        self.done_day = ""               # the local day whose brief is settled
        self._pending: tuple = ("", None, 0.0)  # (day, body, its feed's stale_after): resent unchanged while fresh
        self.zone_name = ""              # the feed's time zone, as last read
        self._last = ""                  # the last result logged

    @property
    def enabled(self) -> bool:
        return bool(self.lead.settings.sessions_url)

    def _post(self, body: dict) -> tuple:
        """(status, the store's answer or its error code)."""
        token = self.read_token()
        if not token:
            return 0, None
        data = json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        request = urllib.request.Request(f"{self.lead.settings.sessions_url}/v1/briefs", data=data, method="POST",
                                         headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                                  "Content-Type": "application/json", "User-Agent": "agent-lead"})
        try:
            with self.opener(request, 10) as response:
                status, raw = response.status, response.read(64 * 1024 + 1)
        except urllib.error.HTTPError as error:
            with error:
                try:
                    said = json.loads(error.read(4097)[:4096].decode("utf-8"))
                except (ValueError, OSError, UnicodeDecodeError):
                    said = None
            code = ((said or {}).get("error") or {}).get("code") if isinstance(said, dict) and isinstance(said.get("error"), dict) else None
            return error.code, code if isinstance(code, str) else None
        except (urllib.error.URLError, OSError, ValueError):
            return 0, None
        try:
            answer = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return status, None
        return status, answer if isinstance(answer, dict) else None

    def pass_once(self) -> str:
        """Post today's brief if it is due: what became of it (`posted`,
        `duplicate`, a settled refusal's code, `refused`, `forbidden`), or
        why nothing was sent (`done`, `early`, `no_feed`, `bad_zone`, `stale_feed`,
        `no_counts`), or `unreachable` / `failed_<status>` to try again
        (no answer, 5xx). Every other refusal settles the day
        (`refused_<status>` when it has no name of its own)."""
        if self.zone_name:
            # Settled or not due yet by the zone last read: no feed read.
            local = datetime.fromtimestamp(self.clock(), timezone.utc).astimezone(_brief_zone(self.zone_name))
            if self.done_day == local.date().isoformat():
                return "done"
            if (local.hour, local.minute) < BRIEF_AT:
                return "early"
        feed = self.lead.broker.feed()
        # The feed can expire while the broker read is in flight.
        now = self.clock()
        if isinstance(feed, dict) and _brief_zone(feed.get("timezone")) is not None:
            self.zone_name = feed["timezone"]
        day, built = build_brief(feed, now, self.lead.settings.business)
        if day == self.done_day:
            return "done"
        if not isinstance(built, dict):
            return built
        pending_day, body, fresh_until = self._pending
        if pending_day != day or body is None or now > fresh_until:
            # A fresh read gates every retry. Reuse the previous body while
            # its own feed is fresh so a lost store reply can be deduplicated.
            body = built
            stale = _brief_time(feed.get("stale_after"))
            self._pending = (day, body, stale.timestamp())  # build_brief refused a feed without one
        status, answer = self._post(body)
        # No answer, or 5xx (the store's own is 503 when busy, sessions.py UNAVAILABLE): tried again on the next pass.
        if status == 0 or status >= 500:
            return "unreachable" if status == 0 else f"failed_{status}"
        if status == 200 and isinstance(answer, dict) and answer.get("status") in ("posted", "duplicate"):
            result = answer["status"]
        elif status == 409 and answer in BRIEF_SETTLED:
            result = answer
        elif status == 400:
            result = "refused"
        elif status == 403:
            result = "forbidden"
        else:
            # Any other answer (405, 413, 404 from a store without the route, ...): no retry today changes it.
            result = f"refused_{status}"
        self.done_day, self._pending = day, ("", None, 0.0)
        return result

    def run(self, stop: threading.Event) -> None:
        delay = 30.0
        while not stop.wait(delay):
            try:
                result = self.pass_once()
                if result not in ("done", "early") and result != self._last:
                    self.lead.log.say(event="morning_brief", result=result)
                self._last = result
                delay = BRIEF_POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="morning_brief", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
