"""The lead as each line of work's steward (docs/lead.md, "Stewarding the
lines"; the store's side is docs/sessions.md, "Lines of work").

The owner asked that whichever agent is in charge of the faction keep its
lines current by itself. Routine decisions are plain code here, never a
model call; each change says why and which rule made it, and a person can
Undo it from the line's history:

  given-work   someone (a person or a ghost) given or taking open work on a
               line who is not on it joins it;
  work-again   someone flagged for no work who has work there again is
               unflagged;
  no-work      a member (never the lead) on the line for over 60 days with no
               open work there and nothing touched there in 60 days is
               flagged: the store tells them and the line's lead;
               after 7 more days with still no work, they come off it.

Nothing on a line for owners, ever. The lead's model is asked only when no
rule can decide: an assignee whose tracker name matches no one, or several,
of the company's people. It answers with one of the candidates (or none)
and its why; the change is made with rule `model-judged`.

The lead writes through its own writer route (`POST /v1/lines/change`,
profile `lead`); the store checks every change again (never a lead, never
an owners' line, never a removal before the notice) and records it.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

POLL_SECONDS = 1800.0
NO_WORK_DAYS = 60
FLAG_NOTICE_DAYS = 7
MAX_CHANGES = 20               # changes a pass, at most
MAX_ASKS = 3                   # model calls a pass, at most
KEYS = {"who", "why"}


def _when(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def decide(view: dict, now: datetime) -> list:
    """The rule-made changes for one view, deterministically: a list of
    {line, person, action, why, rule}. No model, no I/O."""
    out = []
    for line in view.get("lines") or []:
        if line.get("audience") == "owners":
            continue
        key = line["line"]                  # the module's id: the one key of a line
        name = line.get("name") or key      # what people call it, for the why
        members = {p["who"]: p for p in line.get("people") or []}
        work = {w["who"]: w for w in line.get("work") or []}
        # given-work: open work there, not on the line.
        for who, w in sorted(work.items()):
            if w.get("open") and who not in members:
                refs = ", ".join(w.get("refs") or [])
                out.append({"line": key, "person": who, "action": "add", "rule": "given-work",
                            "why": f"has open work on {name}" + (f" ({refs})" if refs else "")})
        for who, p in sorted(members.items()):
            if p.get("role") == "lead":
                continue
            w = work.get(who) or {}
            last = _when(w.get("last"))
            idle = not w.get("open") and (last is None or now - last >= timedelta(days=NO_WORK_DAYS))
            flagged = _when(p.get("flagged_at"))
            if flagged and p.get("flag_rule") == "no-work":
                if not idle:
                    out.append({"line": key, "person": who, "action": "unflag", "rule": "work-again", "why": f"has work on {name} again"})
                elif now - flagged >= timedelta(days=FLAG_NOTICE_DAYS):
                    out.append({"line": key, "person": who, "action": "remove", "rule": "no-work",
                                "why": f"no work on {name} in {NO_WORK_DAYS} days, and {FLAG_NOTICE_DAYS} days since they and the lead were told"})
                continue
            since = _when(p.get("since"))
            if idle and since is not None and now - since >= timedelta(days=NO_WORK_DAYS):
                out.append({"line": key, "person": who, "action": "flag", "rule": "no-work", "why": f"no work on {name} in {NO_WORK_DAYS} days"})
    return out[:MAX_CHANGES]


def parse_judgement(answer, strict_object, candidates: list) -> dict | None:
    """The model's pick for an assignee no rule could match: {who, why},
    `who` one of the candidates' handles or null. None for anything else."""
    data = strict_object(answer, KEYS)
    if not isinstance(data, dict):
        return None
    who, why = data.get("who"), data.get("why")
    if not isinstance(why, str) or not 8 <= len(why.strip()) <= 300:
        return None
    if who is not None and who not in {c["who"] for c in candidates}:
        return None
    return {"who": who, "why": " ".join(why.split())}


class Stewarding:
    """The lead's pass over the company's lines of work."""

    def __init__(self, lead, helpers: dict, opener, read_token, clock=time.time):
        self.lead, self.h, self.opener, self.read_token, self.clock = lead, helpers, opener, read_token, clock
        self.prompt = re.sub(r"\A<!--.*?-->\s*", "", helpers["load_prompt"]("steward.md"), flags=re.S)
        self._asked: set = set()

    @property
    def enabled(self) -> bool:
        settings = self.lead.settings
        return bool(settings.sessions_url) and getattr(settings, "stewarding", True)

    def _store(self, method: str, path: str, body: dict | None = None) -> tuple:
        token = self.read_token()
        if not token:
            return 0, None
        data = json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii") if body is not None else None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-lead"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{self.lead.settings.sessions_url}{path}", data=data, method=method, headers=headers)
        try:
            with self.opener(request, 20) as response:
                status, raw = response.status, response.read(4 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, None
        except (urllib.error.URLError, OSError, ValueError):
            return 0, None
        try:
            answer = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return status, None
        return status, answer if isinstance(answer, dict) else None

    def judge(self, case: dict) -> dict | None:
        """The model, for one assignee no rule could match: which of the
        candidates (or none), and why."""
        tag = secrets.token_hex(8)
        data = json.dumps({k: case.get(k) for k in ("line", "line_name", "name", "ref", "title", "candidates")}, ensure_ascii=True)
        user = self.h["block"]("CASE", self.h["redact"](data), tag) + "\nNow answer with the one JSON object.\n"
        answer = self.lead.gateway.respond(self.prompt, user)
        return parse_judgement(answer, self.h["strict_object"], case.get("candidates") or []) if answer is not None else None

    def pass_once(self) -> dict:
        """One pass, said in one line of counts whatever it found, so "ran,
        nothing to change" is never mistaken for "never ran"."""
        done = {"lines": 0, "changed": 0, "refused": 0, "asked": 0, "errors": 0}
        status, view = self._store("GET", "/v1/lines")
        if status != 200 or not isinstance(view, dict):
            done["errors"] += 1
            self._said(done)
            return done
        done["lines"] = len(view.get("lines") or [])
        now = datetime.fromtimestamp(self.clock(), tz=timezone.utc)
        changes = decide(view, now)
        audience = {line["line"]: line.get("audience") for line in view.get("lines") or []}
        # What no rule could decide: the lead's model, a few a pass, each case once.
        for case in view.get("unmatched") or []:
            key = (case.get("line"), case.get("name"), case.get("ref"))
            if done["asked"] >= MAX_ASKS or key in self._asked or audience.get(case.get("line")) == "owners" or not case.get("candidates"):
                continue
            self._asked.add(key)
            done["asked"] += 1
            judged = self.judge(case)
            if judged and judged["who"]:
                changes.append({"line": case["line"], "person": judged["who"], "action": "add", "rule": "model-judged", "why": judged["why"][:300]})
        for item in changes[:MAX_CHANGES]:
            status, _answer = self._store("POST", "/v1/lines/change", item)
            if status == 200:
                done["changed"] += 1
            else:
                done["refused"] += 1
            self.lead.log.say(event="steward", result="changed" if status == 200 else f"refused_{status}", line=item["line"], action=item["action"],
                              rule=item["rule"], who_kind="person" if str(item.get("person") or "").startswith("prs_") else "ghost")
        done["errors"] = done["refused"]
        self._said(done)
        return done

    def _said(self, done: dict) -> None:
        # Counts only: no line's name, no person.
        self.lead.log.say(event="steward", result="pass", lines=done["lines"], changed=done["changed"], asked=done["asked"], errors=done["errors"])

    def run(self, stop: threading.Event) -> None:
        delay = 60.0
        while not stop.wait(delay):
            try:
                if self.enabled:
                    self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="steward", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 7200.0)
