"""What each scheduled run did, in the company's jobs channel (docs/sessions.md,
"The jobs channel").

After the tick sends the job catalog, it posts one line per run it has not
posted, as the job: its name, what it found in one plain sentence (the
digest's TL;DR, else "nothing new"), what it filed or made (tickets; its own
page is attached by the store), and for a failed or missed run its plain
reason, with the run's place in the app linked (`/c/<company>/s/<its
session>`), never an address outside it. A doctor posts only when it found
something. Each post's key is the job and the run's time, so a run is
posted once, and the store's `unless_same` keeps an unchanged result from
repeating. Standard library only.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from . import pagefile, sessions

# Runs this recent are posted (a tick covers the minutes since the last; a
# slow tick or a restart catches up within these hours, never further back).
WINDOW_HOURS = 6
_TLDR = re.compile(r"^\*\*TL;DR:\*\*\s*(.+)$", re.MULTILINE)
_ISSUE = re.compile(r"/issues/([1-9][0-9]{0,9})$")


def first_sentence(text: str) -> str:
    """The first sentence of a line, at most 240 characters, ids taken out."""
    text = pagefile.scrub(re.sub(r"\s*\[src:[^\]]*\]", "", text or "")).strip()
    found = re.match(r"(.+?[.!?])(\s|$)", text)
    sentence = found.group(1) if found else text
    return sentence if len(sentence) <= 240 else sentence[:239].rsplit(" ", 1)[0] + "…"


def tldr(body: str | None) -> str | None:
    """A digest's TL;DR in one sentence: its `**TL;DR:**` line, else the first
    bullet under a TL;DR heading; None when it has none."""
    if not body:
        return None
    found = _TLDR.search(body)
    if found:
        return first_sentence(found.group(1)) or None
    heading = re.search(r"^#{1,4}\s*TL;DR\s*$", body, re.MULTILINE | re.IGNORECASE)
    if heading:
        bullet = re.search(r"^\s*[-*]\s+(.+)$", body[heading.end():], re.MULTILINE)
        if bullet:
            return first_sentence(bullet.group(1)) or None
    return None


def digest_number(url: str | None) -> int | None:
    found = _ISSUE.search(url or "")
    return int(found.group(1)) if found else None


def _made(tickets) -> str:
    if isinstance(tickets, int) and tickets > 0:
        return f"filed {tickets} ticket{'s' if tickets != 1 else ''}"
    return ""


def posts_of(slug: str, catalog_events: list, pages_of: set, read_digest, now: datetime) -> list:
    """The jobs channel's posts for the catalog's runs of the last
    WINDOW_HOURS. `pages_of`: the ids of jobs with their own page (attached
    by the store). `read_digest(number)`: a digest issue's body, or None."""
    out = []
    since = now - timedelta(hours=WINDOW_HOURS)
    for event in catalog_events:
        payload, session = event.get("payload") or {}, event.get("session") or {}
        run = payload.get("last_run") or {}
        job, result = payload.get("id"), run.get("result")
        try:
            at = datetime.fromisoformat(str(run.get("at") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if not job or result not in ("filed", "failed", "missed", "nothing") or at.tzinfo is None or at < since:
            continue
        if payload.get("kind") == "doctor" and result != "filed":
            continue                                   # a doctor speaks only when it found something
        name = payload.get("title") or job
        if result == "failed":
            line = f"{name}: the run failed: {first_sentence(run.get('words') or 'no reason was given')}"
        elif result == "missed":
            line = f"{name}: the run was missed: {first_sentence(run.get('words') or 'it did not start in its window')}"
        else:
            found = None
            if result == "filed":
                number = digest_number(run.get("digest_url"))
                found = tldr(read_digest(number)) if number else None
            made = _made(run.get("tickets"))
            line = f"{name}: {found or 'nothing new'}" + (f" It {made}." if made else "")
        links = []
        if session.get("id") and re.fullmatch(r"ses_[0-9a-hjkmnp-tv-z]{26}", session["id"]):
            links.append({"href": f"/c/{slug}/s/{session['id']}", "title": "The digest and the run" if result == "filed" else "The run"})
        stamp = at.astimezone(timezone.utc).strftime("%Y%m%d-%H%M")
        out.append({"key": f"{job}-{stamp}"[:64], "schedule": job, "text": sessions.line(line, 2000) or name, "page": job in pages_of, "links": links})
    return out
