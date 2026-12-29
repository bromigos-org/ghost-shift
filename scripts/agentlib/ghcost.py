"""What GitHub costs us each week (ticket 756; docs/shift-doctor.md, "What
GitHub costs us").

On 2026-12-02 the owner decided not to move to a forge of our own for now:
first the ledgers move into the session store and the event bus
is built, then the Forgejo pilot is decided from the
numbers. These are the numbers. Each company's shift doctor counts its own
week, four figures, each with its source:

* outage: hours GitHub's Actions, API or Issues were down or degraded, by
  githubstatus.com's incident history, while our work waited. An incident
  counts when a run of the control repository created during it waited
  WAITED_MINUTES or more to start or never started, or a tick during it
  left work waiting on checks (the Waits ledger, kind `checks`).
* lag: runs repeated or lost to GitHub's lagging lists: a once-a-day job's
  digest filed twice (the same title), a ledger issue made twice (the same
  title: runtime.titled_issue closes the newer one as a duplicate), and the
  items GitHub's REST list hid that the GraphQL fallbacks found
  (runtime.labelled_issues and state_issues; the Plan cost ledger's
  `lagged`).
* yielded: full Plans the tick did not run for the API allowance (the Plan
  cost ledger's `yielded`: too_soon, behind_pace, no_allowance;
  agentlib/pace.py).
* polling: starts delayed by polling. For each ticket started this week
  whose start label came this week (the Runs ledger's first `start` line of
  its count, and the count's `epoch`), the time from the label to the first
  full Plan after it (the Plan cost ledger): the event time to the tick.
  Delayed when longer than DELAYED_MINUTES. A delay during which a tick's
  Plan yielded for the API allowance (behind_pace, no_allowance) is held for
  the allowance, not for a tick: counted apart (`held`), so the week names
  the cause that dominated (control#5367: the week of 2026-12-21 counted
  6.7 h of "polling" while 99 of 117 Plans yielded with no allowance).
  Only the part of such a wait from the first tick that yielded for the
  allowance to the full Plan is held; the time before that tick is polling.

The week is the ISO week in UTC, Monday 00:00 to the collection's time. Its
total in hours (the outage while work waited, plus the polling delays) past
NOTICE_HOURS is a ticket for the coordinator, once a week. Pure functions of
what the doctor's collection gathered (scripts/doctor.py
`Collector.github_cost`): no network, no clock of their own. Standard
library only.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone

__all__ = ["WATCHED", "FILE", "WAITED_MINUTES", "DELAYED_MINUTES", "NOTICE_HOURS", "week_of", "watched_parts", "outage_spans", "waited",
           "figures", "line", "evidence", "dominant", "page_text", "SOURCES"]

# The parts of GitHub the figure counts, by the status page's own names; an
# incident that names no part is matched by its title's words.
WATCHED = ("Actions", "API Requests", "Issues")
_TITLE_WORDS = {"Actions": "Actions", "API": "API Requests", "Issues": "Issues"}
_TITLE = re.compile(r"\b(Actions|API|Issues)\b")
# The figures as the doctor last computed them, for a job's own page
# (agentlib/pagefile.py, a note filled by code) beside the snapshot.
FILE = "_github_cost.json"
WAITED_MINUTES = 5
DELAYED_MINUTES = 2
NOTICE_HOURS = 4.0
MAX_LISTED = 8
YIELDS = ("too_soon", "behind_pace", "no_allowance")
# The yields that are the allowance's, not our own gap between Plans (too_soon).
ALLOWANCE_YIELDS = ("behind_pace", "no_allowance")
# The engine change that answers each cause, for the coordinator's ticket.
ANSWERS = {
    "the outage": "an outage is GitHub's own: only the forge decision answers it",
    "the API allowance": "the allowance is the Plans' and runs' own reads: the ledgers in the store and fewer calls a Plan "
                         "answer it, and a forge of our own would remove the limit",
    "polling": "the event bus answers it: a start label wakes the Plan, not the next tick",
}
WAITING = ("queued", "waiting", "pending", "requested")
IMPACTS = {"none": 0, "minor": 1, "major": 2, "critical": 3}

SOURCES = {
    "outage": "githubstatus.com's incident history (Actions, API Requests, Issues), crossed with the control repository's runs that "
              f"waited {WAITED_MINUTES} min or more to start or never started, and the Waits ledger's ticks with work waiting on checks",
    "lag": "digests of a once-a-day job filed twice (the same title), ledger issues made twice (the same title), and items GitHub's REST "
           "list hid that the GraphQL fallbacks found (the Plan cost ledger's `lagged`)",
    "yielded": "the Plan cost ledger's `yielded` lines (agentlib/pace.py)",
    "polling": "the Runs ledger's first start of each ticket labelled this week: its start label's time to the first full Plan after it "
               f"(the Plan cost ledger), delayed when over {DELAYED_MINUTES} min; held for the API allowance when a tick between the two "
               "yielded for it (behind_pace, no_allowance): from the first such tick to the full Plan",
}


def _time(value) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    try:
        if re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", text):
            return datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%m-%d %H:%M")


def week_of(now: datetime) -> tuple[str, datetime]:
    """(the ISO week's key, `2026w49`; its Monday 00:00 UTC)."""
    now = now.astimezone(timezone.utc)
    year, week, _ = now.isocalendar()
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return f"{year}w{week:02d}", monday


def watched_parts(incident: dict) -> list:
    """The watched parts an incident names; one that names no part at all,
    by its title ("Incident with Actions")."""
    parts = [str(c) for c in incident.get("components") or []]
    if parts:
        return sorted({p for p in parts if p in WATCHED})
    return sorted({_TITLE_WORDS[word] for word in _TITLE.findall(str(incident.get("name") or ""))})


def outage_spans(incidents, since: datetime, until: datetime) -> list:
    """The watched incidents that overlap [since, until], clipped to it and
    merged where they overlap: [{start, end, incidents: [{name, impact,
    parts, link, ongoing}]}], oldest first. An incident not yet resolved
    lasts until `until`."""
    items = []
    for incident in incidents or []:
        if not isinstance(incident, dict):
            continue
        parts = watched_parts(incident)
        start, resolved = _time(incident.get("started_at")), _time(incident.get("resolved_at"))
        end = resolved or until
        if not parts or start is None or end <= since or start >= until or end <= start:
            continue
        items.append({"start": max(start, since), "end": min(end, until), "name": str(incident.get("name") or "")[:160],
                      "impact": str(incident.get("impact") or ""), "parts": parts, "link": str(incident.get("link") or ""),
                      "ongoing": resolved is None})
    items.sort(key=lambda item: item["start"])
    spans: list = []
    for item in items:
        if spans and item["start"] <= spans[-1]["end"]:
            spans[-1]["end"] = max(spans[-1]["end"], item["end"])
            spans[-1]["incidents"].append(item)
        else:
            spans.append({"start": item["start"], "end": item["end"], "incidents": [item]})
    return spans


def waited(run: dict, now: datetime) -> bool:
    """A run that waited: WAITED_MINUTES or more from its creation to its
    start, never started (`startup_failure`), or still waiting that long
    after it was made."""
    created, started = _time(run.get("created_at")), _time(run.get("run_started_at"))
    if run.get("conclusion") == "startup_failure":
        return True
    if created is None:
        return False
    limit = timedelta(minutes=WAITED_MINUTES)
    if run.get("status") in WAITING:
        return now - created >= limit
    return started is not None and started - created >= limit


def figures(cost: dict, now: datetime) -> dict:
    """The week's four figures, each with its source, from the doctor's
    collection (`github_cost`), and their total in hours."""
    now = now.astimezone(timezone.utc)
    week, since = week_of(now)
    cost = cost if isinstance(cost, dict) else {}
    incidents = cost.get("incidents")
    runs = [r for r in cost.get("our_runs") or [] if isinstance(r, dict)]
    ticks = [t for t in cost.get("check_waits") or [] if isinstance(t, dict)]

    spans, status_hours, waited_hours = [], 0.0, 0.0
    for span in outage_spans(incidents if isinstance(incidents, list) else [], since, now):
        start, end = span["start"], span["end"]
        hours = (end - start).total_seconds() / 3600

        def inside(value) -> bool:
            moment = _time(value)
            return moment is not None and start <= moment <= end
        late = [r for r in runs if inside(r.get("created_at")) and waited(r, now)]
        held = [t for t in ticks if inside(t.get("at")) and int(t.get("count") or 0) > 0]
        status_hours += hours
        if late or held:
            waited_hours += hours
        spans.append({"start": _iso(start), "end": _iso(end), "hours": round(hours, 2),
                      "names": [i["name"] for i in span["incidents"]][:4],
                      "parts": sorted({p for i in span["incidents"] for p in i["parts"]}),
                      "impact": max((i["impact"] for i in span["incidents"]), key=lambda impact: IMPACTS.get(impact, 0)),
                      "links": [i["link"] for i in span["incidents"] if i["link"]][:4],
                      "ongoing": any(i["ongoing"] for i in span["incidents"]),
                      "waited_runs": len(late), "waited_ticks": len(held)})
    outage = {"hours": round(waited_hours, 1), "status_hours": round(status_hours, 1), "spans": spans[:MAX_LISTED],
              "read": isinstance(incidents, list), "source": SOURCES["outage"]}

    def this_week(value) -> bool:
        moment = _time(value)
        return moment is not None and since <= moment <= now
    plans = [p for p in cost.get("plans") or [] if isinstance(p, dict) and this_week(p.get("at"))]
    digests = [d for d in cost.get("duplicate_digests") or [] if isinstance(d, dict)]
    ledgers = [d for d in cost.get("duplicate_ledgers") or [] if isinstance(d, dict)]
    hidden = sum(int(p.get("lagged") or 0) for p in plans if isinstance(p.get("lagged"), int) and not isinstance(p.get("lagged"), bool))
    lag = {"count": len(digests) + len(ledgers) + hidden, "digests": len(digests), "ledgers": len(ledgers), "hidden": hidden,
           "titles": sorted({str(d.get("title") or "")[:120] for d in digests + ledgers})[:MAX_LISTED], "source": SOURCES["lag"]}

    why = Counter(p.get("yielded") for p in plans if p.get("yielded") in YIELDS)
    yielded = {"count": sum(why.values()), **{reason: why.get(reason, 0) for reason in YIELDS}, "plans": len(plans), "source": SOURCES["yielded"]}

    full = sorted(t for t in (_time(p.get("at")) for p in plans if p.get("outcome") == "ok") if t is not None)
    short = sorted(t for t in (_time(p.get("at")) for p in plans
                               if p.get("yielded") in ALLOWANCE_YIELDS or p.get("outcome") == "no_allowance") if t is not None)
    delays, held = [], []
    for start in cost.get("starts") or []:
        if not isinstance(start, dict):
            continue
        event, began = _time(start.get("epoch")), _time(start.get("at"))
        if event is None or began is None or event < since or began < event:
            continue
        first = next((t for t in full if t >= event), None)
        until = min(first, began) if first else began
        minutes = (until - event).total_seconds() / 60
        delays.append(minutes)
        # Had the first tick that yielded for the allowance planned, the start came then: the rest is the allowance's.
        stalled = next((t for t in short if event <= t < until), None)
        if minutes > DELAYED_MINUTES and stalled is not None:
            held.append((until - stalled).total_seconds() / 60)
    late = sorted(d for d in delays if d > DELAYED_MINUTES)
    ordered = sorted(delays)
    polling = {"count": len(late), "starts": len(delays), "hours": round(sum(late) / 60, 1),
               "held": len(held), "held_hours": round(sum(held) / 60, 1), "polled_hours": round((sum(late) - sum(held)) / 60, 1),
               "median_minutes": round(ordered[len(ordered) // 2], 1) if ordered else None,
               "most_minutes": round(ordered[-1], 1) if ordered else None, "source": SOURCES["polling"]}

    total = round(outage["hours"] + polling["hours"], 1)
    # Each cause's hours before rounding, so the dominant cause is ranked on what was measured.
    causes = {"the outage": waited_hours, "the API allowance": sum(held) / 60, "polling": (sum(late) - sum(held)) / 60}
    return {"causes": causes, "schema": 1, "week": week, "since": _iso(since), "until": _iso(now), "outage": outage, "lag": lag, "yielded": yielded,
            "polling": polling, "total_hours": total, "over": total > NOTICE_HOURS,
            "unread": [str(u)[:200] for u in cost.get("unread") or []][:8]}


def _hours(value) -> str:
    return f"{value:g} h"


def line(fig: dict) -> str:
    """The week in one line: the retro's row, the page's note."""
    o, l, y, p = fig["outage"], fig["lag"], fig["yielded"], fig["polling"]
    parts = sorted({part for span in o["spans"] for part in span["parts"]})
    outage = (f"{_hours(o['hours'])} GitHub was down or degraded while work waited"
              + (f" ({', '.join(parts)}; {_hours(o['status_hours'])} on githubstatus.com)" if o["spans"] else "")
              if o["read"] else "the status page could not be read")
    return (f"GitHub cost us {_hours(fig['total_hours'])} in the week of {fig['since'][:10]} (to {_clock(_time(fig['until']))} UTC): {outage}; "
            f"{l['count']} runs repeated or lost to list lag; {y['count']} of {y['plans']} Plans yielded for the API allowance; "
            + (f"{p['count']} of {p['starts']} starts delayed ({_hours(p['hours'])}: {_hours(p['held_hours'])} of it past a tick that yielded "
               f"for the API allowance, {_hours(p['polled_hours'])} by polling)." if p.get("held")
               else f"{p['count']} of {p['starts']} starts delayed by polling ({_hours(p['hours'])})."))


def evidence(fig: dict) -> list:
    """Each figure with its source, then each outage span."""
    o, l, y, p = fig["outage"], fig["lag"], fig["yielded"], fig["polling"]
    out = [
        (f"Outage: {_hours(o['hours'])} while our work waited, of {_hours(o['status_hours'])} GitHub reported down or degraded"
         if o["read"] else "Outage: not counted, the status page could not be read") + f". Source: {o['source']}.",
        f"List lag: {l['count']} ({l['digests']} digests filed twice, {l['ledgers']} ledger issues made twice, {l['hidden']} items found only by "
        f"the GraphQL fallbacks)" + (f": {'; '.join(l['titles'][:3])}" if l["titles"] else "") + f". Source: {l['source']}.",
        f"API allowance: {y['count']} of {y['plans']} Plans yielded ({y['too_soon']} too soon, {y['behind_pace']} behind pace, "
        f"{y['no_allowance']} no allowance). Source: {y['source']}.",
        f"Polling: {p['count']} of {p['starts']} starts waited for a {'full Plan' if p.get('held') else 'tick'}, {_hours(p['hours'])} in all"
        + (f" (median {p['median_minutes']:g} min, longest {p['most_minutes']:g} min)" if p["starts"] else "")
        + (f"; {p['held']} of them waited past a tick that yielded for the API allowance, {_hours(p['held_hours'])} from that tick "
           "to the full Plan" if p.get("held") else "") + f". Source: {p['source']}.",
    ]
    for span in o["spans"]:
        start, end = _time(span["start"]), _time(span["end"])
        out.append(f"{_clock(start)} to {_clock(end)} UTC{' (still open)' if span['ongoing'] else ''}, {span['hours']:g} h, {span['impact']}: "
                   f"{'; '.join(span['names'])} ({', '.join(span['parts'])}); {span['waited_runs']} of our runs waited, "
                   f"{span['waited_ticks']} ticks waited on checks" + (f". {span['links'][0]}" if span["links"] else ""))
    out.append(dominant(fig))
    for problem in fig.get("unread") or []:
        out.append(f"Could not read: {problem}")
    return out


def dominant(fig: dict) -> str:
    """The cause that cost the most measured hours of the week, and the
    engine change that answers it: the outage while work waited, the part
    of start delays past a tick that yielded for the API allowance, or the
    rest of the start delays (polling). Ranked on the hours before rounding;
    ties go to the first named. A source that could not be read is said:
    then no measured cost is not "nothing cost us time"."""
    o, p = fig["outage"], fig["polling"]
    held = p.get("held_hours", 0.0)
    causes = fig.get("causes") or {"the outage": o["hours"], "the API allowance": held,
                                   "polling": p.get("polled_hours", p["hours"] - held)}
    name, hours = max(causes.items(), key=lambda cause: cause[1])
    unread = list(fig.get("unread") or []) + ([] if o["read"] else ["githubstatus.com's incident history"])
    if hours <= 0:
        if unread:
            return (f"Dominant cause: not known. Nothing measured cost us time, but {len(unread)} source(s) could not be read "
                    f"({'; '.join(unread[:3])}).")
        return "Dominant cause: none, nothing cost us time this week."
    answer = ANSWERS[name]
    return (f"Dominant cause: {name}, {round(hours, 1):g} of {_hours(fig['total_hours'])} measured. {answer[0].upper()}{answer[1:]}."
            + (f" Not counted, as unread: {'; '.join(unread[:3])}." if unread else ""))


def page_text(cost) -> str:
    """A page's note filled by code (agentlib/pagefile.py, `fill:
    github_cost`): last week's line and this week's so far, as the shift
    doctor last counted them ({current, previous}), then each figure's
    source; or why there is nothing yet."""
    cost = cost if isinstance(cost, dict) else {}
    rows = []
    for label, fig in (("Last week", cost.get("previous")), ("This week so far", cost.get("current"))):
        try:
            rows.append(f"**{label}:** {line(fig)}")
        except (KeyError, TypeError, AttributeError):
            continue
    if not rows:
        return "Not counted yet: the shift doctor has not counted a week of what GitHub costs us."
    return ("\n\n".join(rows) + "\n\nCounted by the shift doctor every hour, each figure from its source. Outage: " + SOURCES["outage"]
            + ". List lag: " + SOURCES["lag"] + ". API allowance: " + SOURCES["yielded"] + ". Polling: " + SOURCES["polling"] + ".")
