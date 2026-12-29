"""The lead works the control repository's pile of the system's own issues
(docs/lead.md, "The pile"; 2026-12-09: 971 open issues in one control repository,
665 of them digests, 216 on the lead's lane, the shift doctor's findings and
the scheduled jobs' output piling up unworked).

Every tick, by code, never a model, the lead takes each open issue the
system opened in the control repository through one of these moves:

  * `supersede`: a digest (`digest`) a newer digest of the same job (its
    `schedule:<id>` label, else its title before the colon) supersedes is
    closed, pointing at the newer one;
  * `merge`: a finding or proposal on the lead's lane (`for:lead`) or a
    scheduled job's ticket that says the same as a newer open one (the same
    title once its date and counts are taken out) is closed into it;
  * `file`: one that waited a day with nobody on it becomes a tracker item
    (Plane, with the issue's link), which grooming promotes like any of the
    system's proposals (best for the goals first, while writers stand free),
    and the issue is closed, pointing at it;
  * `back`: one that is itself the GitHub copy of a tracker item is closed,
    pointing at that item, which goes back to the lead: the item is the
    ticket, and filing its copy again made a second one (35 from 9 to
    17 December 2026, 32 of their originals still open).

Never moved: a person's issue, one in progress (ready, working, stuck,
blocked), a builder's (`agent-builder`), one on the coordinator's or the
owner's lane, a ledger (`agent-state`), the newest digest of each job, and
one about a founder's matter (money, a secret, legal terms, an outward send,
a purchase: `triage.reserved`), which is the owner's list.

The first ticks are the catch-up over the backlog: at most PER_TICK moves a
tick, oldest first, so the GitHub budget holds (each move is two writes).
Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from . import triage

__all__ = ["PER_TICK", "WAIT_HOURS", "decide", "same_title", "job_of", "filed_by", "MOVES"]

PER_TICK = 25                  # moves a tick (each a comment and a close): the catch-up runs in batches
WAIT_HOURS = 24                # nothing actionable waits untriaged longer
MOVES = ("supersede", "merge", "file", "page", "fixed", "outdated", "back")
_HELD = {"agent-ready", "agent-working", "agent-stuck", "agent-blocked", "agent-builder", "agent-state", "for:coordinator", "needs-owner",
         "agent-parked", "desk-call"}
_DATE = re.compile(r"\s*\((?:20[0-9]{2}-[0-9]{2}-[0-9]{2}|[^()]*wordings?)\)\s*")
_COUNTS = re.compile(r"\bon [0-9]+ tickets?\b|\b[0-9]{4}-[0-9]{2}-[0-9]{2}(?: [0-9]{2}:[0-9]{2})?\b")


def _labels(issue: dict) -> set:
    return {(label.get("name") if isinstance(label, dict) else str(label)) for label in issue.get("labels") or []}


def _login(issue: dict) -> str:
    return str(((issue.get("user") or {}).get("login")) or "")


def _at(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def same_title(title: str) -> str:
    """A title with its date, its counts and its wordings taken out, for
    telling one finding from the same finding again."""
    text = _COUNTS.sub("", _DATE.sub(" ", str(title or "")))
    return " ".join(text.lower().split()).strip(" :-")


def job_of(issue: dict) -> str:
    """The scheduled job a digest is of: its `schedule:<id>` label, else
    its title before the colon."""
    for label in sorted(_labels(issue)):
        if label.startswith("schedule:"):
            return label
    return "title:" + str(issue.get("title") or "").split(":", 1)[0].strip().lower()


_FILED_BY = re.compile(r'Filed by the scheduled job "([^"\n]{1,120})"')


def filed_by(issue: dict) -> str:
    """The scheduled job that filed this issue, by its footer, or ''."""
    found = _FILED_BY.search(str(issue.get("body") or ""))
    return found.group(1) if found else ""


def decide(issues: dict, now: datetime, bots, per_tick: int | None = PER_TICK, context: dict | None = None) -> list[dict]:
    """[{number, move, into, why}] for the open issues ({number: issue}) of
    the control repository, oldest first, at most `per_tick` (None: all, for
    the dry run). `bots`: the logins the system opens issues as. `into` is
    the issue a supersede, a merge or a page points at (0 for the rest),
    never one this plan closes: a merge whose finding has nothing left open
    carries `then: "file"`, and points at the tracker item its `into` is
    filed as (it comes right after that one, in the same batch).

    `context`, for a business whose tracker is not GitHub (agentlib/
    schedroute.py; the owner, 2026-12-09), the migration of the scheduled
    jobs' issues, by the tick, in the same batches:
      * `tracker`: True; `pages`: {job label (`schedule:<id>`): the number of
        the job's own issue, the anchor of its rolling page}; `doctors`: the
        names of the doctor jobs; `held`: the issue numbers the doctors'
        states still hold as a finding's ticket; `outdated_days`.
      * every digest closes, the newest too (`page`: into its job's rolling
        page; else `supersede`, or `outdated` for a job's newest: run records
        are filed closed now);
      * a doctor's ticket whose finding its doctor no longer holds closes as
        `fixed`; a job's ticket older than `outdated_days` closes as
        `outdated` (its job files it again in the tracker if it still finds
        it); the rest merge or are filed as before, as tracker tickets.

    `context["copies"]`: {issue number: the tracker item's ref} of the issues
    that are GitHub copies (the tracker's own ledger says so): `back`."""
    ctx = context or {}
    tracker = bool(ctx.get("tracker"))
    pages, doctors, held = dict(ctx.get("pages") or {}), set(ctx.get("doctors") or ()), set(ctx.get("held") or ())
    outdated = timedelta(days=int(ctx.get("outdated_days") or 14))
    # With a tracker, a scheduled job's own ticket on the coordinator's lane
    # moves too (to the tracker's builder lane), unless a doctor still holds it.
    held_labels = (lambda i: _HELD - {"for:coordinator"} if tracker and filed_by(i) and int(i.get("number") or 0) not in held else _HELD)
    mine = {n: i for n, i in issues.items() if _login(i) in set(bots) and not (_labels(i) & held_labels(i))}
    out: list[dict] = []
    copies = {int(n): str(ref) for n, ref in (ctx.get("copies") or {}).items()}
    for number in sorted(set(mine) & set(copies)):
        # The copy of a tracker item is never a finding of its own.
        issue = mine.pop(number)
        at = _at(issue.get("updated_at") or issue.get("created_at"))
        if at is not None and now - at >= timedelta(hours=WAIT_HOURS):
            out.append({"number": number, "move": "back", "into": 0, "ref": copies[number],
                        "why": f"it is the copy of {copies[number]}, and no one has worked on it for {int((now - at).total_seconds() // 3600)} h"})
    digests: dict = {}
    findings: dict = {}
    for number, issue in mine.items():
        labels = _labels(issue)
        if "digest" in labels:
            digests.setdefault(job_of(issue), []).append(number)
        elif ("for:lead" in labels or "for:coordinator" in labels or any(label.startswith("schedule:") for label in labels)
              or "agent-filed" in labels):
            findings.setdefault(same_title(issue.get("title")), []).append(number)
    # The whole pile is planned before a move points anywhere: a supersede or
    # a merge points only at what survives it (2026-12-10: #33 and #65 were
    # closed as superseded by #95, which the same pass then closed as
    # outdated). Each issue's own move first (None: it stays open), then
    # every pointer goes to the newest of its kind that stays, else to where
    # that one goes.
    for job, numbers in digests.items():
        newest = max(numbers)
        for number in numbers:
            if tracker and pages.get(job):
                out.append({"number": number, "move": "page", "into": pages[job],
                            "why": f"its job's report lives on one rolling page now, anchored on #{pages[job]}"})
            elif tracker:
                # Every digest of the job closes, its newest too: none is left
                # to supersede into, so each is what the newest is.
                out.append({"number": number, "move": "outdated", "into": 0,
                            "why": "a run's record is filed closed now: its tickets are the tracker's"})
            elif number != newest:
                out.append({"number": number, "move": "supersede", "into": newest,
                            "why": f"a newer digest of the same job (#{newest}) supersedes it"})
    for _title, numbers in findings.items():
        own: dict = {}
        for number in sorted(numbers):
            issue = mine[number]
            if triage.reserved(str(issue.get("title") or ""), str(issue.get("body") or "")):
                own[number] = None           # a founder's matter: the owner's list, open
                continue
            job = filed_by(issue)
            created = _at(issue.get("created_at"))
            at = _at(issue.get("updated_at") or issue.get("created_at"))
            if tracker and job in doctors and number not in held:
                own[number] = {"number": number, "move": "fixed", "into": 0,
                               "why": f"the {job} no longer holds this finding: its check passes"}
            elif tracker and job and job not in doctors and created is not None and now - created >= outdated:
                own[number] = {"number": number, "move": "outdated", "into": 0,
                               "why": f"filed {(now - created).days} days ago by \"{job}\": not needed as it stands; the job files it again "
                                      "in the tracker if it still finds it"}
            elif at is not None and now - at >= timedelta(hours=WAIT_HOURS):
                own[number] = {"number": number, "move": "file", "into": 0,
                               "why": f"untriaged for {int((now - at).total_seconds() // 3600)} h: the lead files it in the tracker"}
            else:
                own[number] = None           # stays open: not a day old
        staying = [n for n, move in own.items() if move is None]
        filing = [n for n, move in own.items() if move is not None and move["move"] == "file"]
        if staying:
            # The newest that stays open takes the rest of the same finding,
            # except what closes on its own (fixed, outdated).
            into = max(staying)
            for number, move in own.items():
                if number == into or (move is None and triage.reserved(str(mine[number].get("title") or ""), str(mine[number].get("body") or ""))):
                    continue
                if move is not None and move["move"] != "file":
                    out.append(move)
                else:
                    out.append({"number": number, "move": "merge", "into": into, "why": f"the same as #{into}, which stays open"})
            continue
        # Nothing of it stays open: the newest to be filed is filed, and the
        # rest of the same finding go with it into its tracker item (`then`).
        into = max(filing) if filing else 0
        for number, move in own.items():
            if move is None:
                continue
            if move["move"] != "file" or number == into:
                out.append(move)
            else:
                out.append({"number": number, "move": "merge", "into": into, "then": "file",
                            "why": f"the same as #{into}, which the lead files in the tracker"})
    # Oldest first, except that a move which follows another's tracker item
    # comes right after it, and a batch never splits them.
    out.sort(key=lambda d: (d["into"], 1, d["number"]) if d.get("then") else (d["number"], 0, d["number"]))
    if per_tick is None or len(out) <= per_tick:
        return out
    cut = per_tick
    while cut < len(out) and out[cut].get("then") and any(d["number"] == out[cut]["into"] for d in out[:cut]):
        cut += 1
    return out[:cut]
