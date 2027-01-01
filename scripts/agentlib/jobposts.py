"""What each scheduled run did, in the company's jobs channel (docs/sessions.md,
"The jobs channel").

After the tick sends the job catalog, it posts one line per run it has not
posted, as the job: its name, what it found in one plain sentence (the
digest's TL;DR, else "nothing new"), what it filed or made (tickets; its own
page is attached by the store; a design pick's post carries the pictures of
the set it picked), what its acts made with the business's own
tools and what they cost ("made 2 images, 42 credits": the broker's results
the Status step left on its digest), and for a failed or missed run its plain
reason, with the run's place in the app linked (`/c/<company>/s/<its
session>`), never an address outside it. A doctor posts only when it found
something. Each post's key is the job and the run's time, so a run is
posted once, and the store's `unless_same` keeps an unchanged result from
repeating. Standard library only.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from . import actrequests, optionsets, pagefile, sessions

# Runs this recent are posted (a tick covers the minutes since the last; a
# slow tick or a restart catches up within these hours, never further back).
WINDOW_HOURS = 6
_TLDR = re.compile(r"^\*\*TL;DR:\*\*\s*(.+)$", re.MULTILINE)
_ISSUE = re.compile(r"/issues/([1-9][0-9]{0,9})$")
# A filed run whose digest asked for acts waits this long for what they came
# to (the tick sends them, then says on the digest what each made and cost),
# so its one post can say it; after it, the run is posted without.
ACTS_WAIT_MINUTES = 60
_VERB = re.compile(r"^(?:make|create|generate|new)_")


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


def _amount(hundredths: int) -> str:
    return f"{hundredths // 100}" if hundredths % 100 == 0 else f"{hundredths / 100:.2f}".rstrip("0")


def _things(act: str, count: int) -> str:
    """'2 images' for `make_image`; '1 boost post act' for a name that is
    not 'make_<thing>'."""
    if _VERB.match(act):
        noun = _VERB.sub("", act).replace("_", " ")
    else:
        noun = act.replace("_", " ") + " act"
    if count != 1:
        noun += "es" if noun.endswith(("s", "x", "ch", "sh")) else "s"
    return f"{count} {noun}"


def acts_made(results: list) -> str:
    """What a run's acts made and what they cost, in one clause: "made 2
    images, 42 credits". Only acts that made something (or had made it
    before by the same key); each unit's total, a total of 0 left out. ''
    when nothing was made."""
    counts: dict = {}
    costs: dict = {}
    for result in results or []:
        if not isinstance(result, dict) or result.get("result") not in actrequests.MADE_RESULTS or not isinstance(result.get("act"), str):
            continue
        counts[result["act"]] = counts.get(result["act"], 0) + 1
        cost, unit = result.get("cost"), result.get("unit")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost > 0 and isinstance(unit, str) and unit:
            costs[unit] = costs.get(unit, 0) + round(cost * 100)
    if not counts:
        return ""
    things = [_things(act, count) for act, count in counts.items()]
    made = "made " + (things[0] if len(things) == 1 else ", ".join(things[:-1]) + " and " + things[-1])
    spent = " and ".join(f"{_amount(total)} {unit}" for unit, total in costs.items() if total > 0)
    return made + (f", {spent}" if spent else "")


_RUN_URL = re.compile(r"/actions/runs/([1-9][0-9]{0,14})$")


def run_id(run: dict) -> int | None:
    """The catalog run's own id, from its link (schedcatalog `url`, the feed's
    `run_link`): the run a request block and the Acts ledger's keys name."""
    found = _RUN_URL.search(str(run.get("url") or ""))
    return int(found.group(1)) if found else None


def _asked(body: str | None, job: str, run: int) -> bool:
    """The digest's request block asks for acts for exactly this job's run
    (agentlib/actrequests.py `requests`)."""
    return any(schedule_id == job and number == run and wanted for schedule_id, number, wanted in actrequests.requests(body or ""))


def run_acts(job: str, run: int, ledger: list, came: list | None) -> tuple[dict, list]:
    """This run's acts: ({key: act} of its lines in the Acts ledger (the keys
    `schedule/<job>/<run>/<n>` the tick wrote down and sent), the broker's
    result for each of those keys that the digest's note has). A result for
    any other key (another run, another job, a key never written down) is
    left out; the act's name is the ledger's."""
    prefix = f"schedule/{job}/{int(run)}/"
    wanted = {line["key"]: line["act"]["act"] for line in ledger or [] if str(line.get("key") or "").startswith(prefix)
              and line.get("run") is not None and isinstance(line.get("act"), dict)}
    answered = [dict(result, act=wanted[result["key"]]) for result in came or [] if result.get("key") in wanted]
    return wanted, answered


def posts_of(slug: str, catalog_events: list, pages_of: set, read_digest, now: datetime, read_acts=None, read_ledger=None,
             refresh_ledger=None, read_pictures=None) -> list:
    """The jobs channel's posts for the catalog's runs of the last
    WINDOW_HOURS. `pages_of`: the ids of jobs with their own page (attached
    by the store). `read_digest(number)`: a digest issue's body, or None.
    `read_ledger()`: the Acts ledger's lines (actrequests.lines), read only
    when a digest asked for acts. `read_acts(number)`: what that digest's
    acts came to (actrequests.made_results), None while it says nothing yet.
    A run that asked for acts waits, up to ACTS_WAIT_MINUTES, until its
    lines are in the ledger and each has its result. `refresh_ledger()`
    rereads the ledger when the digest knows a same-run key it lacks.
    `read_pictures(job, set id)`: the pictures of the option set a design
    pick's digest says it picked (optionsets.set_pictures), carried as the
    post's attachments; [] or None for none."""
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
        shown = []
        if result == "failed":
            line = f"{name}: the run failed: {first_sentence(run.get('words') or 'no reason was given')}"
        elif result == "missed":
            line = f"{name}: the run was missed: {first_sentence(run.get('words') or 'it did not start in its window')}"
        else:
            found, acts = None, ""
            if result == "filed":
                number = digest_number(run.get("digest_url"))
                body = read_digest(number) if number else None
                found = tldr(body)
                # A design pick's card shows the pictures of the set it picked (control#6185): its marker names the set.
                chosen = optionsets.picked_in(body)
                if chosen and read_pictures is not None:
                    shown = optionsets.pictures(p.get("path") for p in read_pictures(job, chosen) or [] if isinstance(p, dict))
                own = run_id(run)
                if own and _asked(body, job, own) and read_acts is not None and read_ledger is not None:
                    results = read_acts(number)
                    wanted, answered = run_acts(job, own, read_ledger(), results)
                    # Act records each key before Status publishes its result.
                    prefix = f"schedule/{job}/{own}/"
                    if refresh_ledger is not None and any(
                        entry["key"].startswith(prefix) and entry["key"] not in wanted for entry in results or []
                    ):
                        wanted, answered = run_acts(job, own, refresh_ledger(), results)
                    if (not wanted or len(answered) < len(wanted)) and now - at < timedelta(minutes=ACTS_WAIT_MINUTES):
                        continue                       # an act not written down or not answered yet: posted once all are, or after the wait
                    acts = acts_made(answered)
            said = [part for part in (_made(run.get("tickets")), acts) if part]
            line = f"{name}: {found or 'nothing new'}" + (f" It {' and '.join(said)}." if said else "")
        links = []
        if session.get("id") and re.fullmatch(r"ses_[0-9a-hjkmnp-tv-z]{26}", session["id"]):
            links.append({"href": f"/c/{slug}/s/{session['id']}", "title": "The digest and the run" if result == "filed" else "The run"})
        stamp = at.astimezone(timezone.utc).strftime("%Y%m%d-%H%M")
        post = {"key": f"{job}-{stamp}"[:64], "schedule": job, "text": sessions.line(line, 2000) or name, "page": job in pages_of, "links": links}
        if shown:
            post["attachments"] = shown
        out.append(post)
    return out
