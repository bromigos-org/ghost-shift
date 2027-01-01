"""The shift doctor's friction pass (docs/shift-doctor.md, "The
friction pass").

Factory's Signals reads each day's sessions for friction and files a ticket
when a pattern passes a threshold; Cursor's review bot learned from its own
repeated findings. Ours, by code over the engine's own ledgers since the last
FRICTION_HOURS:

- `finding`: the reviewer gave the same finding (its heading, agentlib/
  repeats.py) on FRICTION_TICKETS different tickets or more: one fix in the
  brief, the engine or a check would answer them all;
- `stop`: the system stopped FRICTION_TICKETS different tickets or more for
  the same reason (an Unstick ledger class: their starts, their reviews,
  checks that never ran ...): ghosts stuck on the same step. A hold before a
  start (`HELD_KINDS`) is counted under the planner's step that held it, the
  Waits ledger's `rule=` (control#6062: on 2026-12-15 "17 tickets could not
  pass as written" were held by several steps, and the ticket could name
  none of them, so no one fix answered it). Never the tick's own route
  (NOT_FRICTION): a change both Claude and GPT wrote for is written again
  by one family on purpose (`one_writer`), not a stuck step. A stop on a
  question (`blocked`) is counted under the engine step that wrote it and
  the reason its run gave (`stop_evidence`: the heading work.py puts over
  the run's own words, and what those words name), and one with no
  readable evidence under `unknown` (control#6204: on 2026-12-18 "133
  tickets stopped on a question" were counted as one, though they came
  from different steps for different reasons). A stop whose question was
  declined (`declined`, BY_CAUSE) stays one pattern for every such ticket,
  never split below the threshold, but each carries the step its run
  stopped at (as `blocked`), the reason its run gave, and the decline as
  VECTOR recorded it (its Unstick line's move and why); what is not
  recorded is marked so, and the pattern lists its causes (control#7024: on
  2026-12-27 "4 tickets had its question declined" asked for one fix where
  the evidence showed no common cause). A stop that used up its reviews
  (`review_cap`, BY_FINDING) keeps every ticket with the reviewer's
  findings on it, grouped by those repeated across them, and the tickets
  with unrelated or no recorded findings apart (`findings_of`; control#7158).
- `correction`: FRICTION_TICKETS owner-authored revert pull requests
  merged into default branches, a narrow signal of repeated corrections.

Each pattern is one decision-ready engine ticket on VECTOR's lane (the
doctor files it, once a day per pattern), with the tickets and counts as
evidence, never a finding's body. Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from . import markers, repeats
from .timestamps import parse_time

__all__ = ["FRICTION_HOURS", "FRICTION_TICKETS", "KINDS", "reviews_of", "stops_of", "owner_reverts", "evaluate", "STOP_WORDS",
           "HELD_KINDS", "RULE_WORDS", "HOLD_RECORDS", "held_classes", "held_rules", "NOT_FRICTION",
           "BY_STEP", "UNKNOWN", "NOT_READ", "UNREADABLE", "NO_HEADING", "READ_UNSAID", "READ_WORDS", "STEPS", "STEP_WORDS", "REASON_WORDS", "stop_evidence", "blocked_cards", "with_evidence",
           "BY_CAUSE", "EVIDENCE_CLASSES", "CLOSE_WHY", "DECLINE_WORDS", "decline_cause", "causes_of",
           "BY_FINDING", "findings_of"]

FRICTION_HOURS = 48
FRICTION_TICKETS = 3
KINDS = ("finding", "stop", "correction")
MAX_LISTED = 8
# The Unstick ledger's classes, in words (agentlib/unstick.py CLASSES).
STOP_WORDS = {
    "unreviewed": "got no verdict from any reviewer",
    "review_cap": "used up its reviews", "turned_down": "was turned down by the reviewer until its rounds ran out",
    "starts": "used up its starts", "checks": "used its fix rounds and a clean restart with its checks still red",
    "blocked": "stopped on a question", "declined": "had its question declined", "too_large": "was too large for one change",
    "aged": "waited with no mover", "free_wait": "waited on words no one in the system owns", "needs_file": "needed a protected file",
    "cannot_pass": "could not pass as written",
    "no_checks": "got no checks run on its pull request",
    "no_progress": "was sent back again and again with no new commit or no new finding",
    "same_commit": "was sent back, and the run after it changed nothing",
    # A run that published no pull request and labelled its ticket stuck (agentlib/unstickplan.py `run_stop`):
    # until 2026-12-26 such a ticket waited `age_hours` and was counted under `aged`.
    "no_pr": "stopped with no pull request from their run",
}
# The classes the planner holds before a start, and the Waits ledger's kinds such a hold waits as
# (planner `preflight_cannot`, `backoff_hold`, `closed_elsewhere`, `hold_scope`, sizeplan `readiness_hold`;
# planner `preflight_hold`, `hold_for_file`): its row's `rule=` is the step that held it.
HELD_KINDS = {"cannot_pass": ("cannot-pass", "scope"), "needs_file": ("needs-file",)}
# The planner's steps, in words, for a ticket's title; another step is named by its method alone.
RULE_WORDS = {
    "backoff_hold": "the start limit",
    "preflight_cannot": "the pre-flight's file and repository checks",
    "readiness_hold": "the readiness check's question",
    "hold_scope": "a held acceptance scope",
    "closed_elsewhere": "another merged pull request",
    "preflight_hold": "the pre-flight's protected files",
    "hold_for_file": "a protected file its last run stopped on",
}
# Where a step records why it held each ticket, for a ticket that asks for those reasons to be read (control#6943); a step
# not here is read from the words the tick held it with (planner `wait`; the lead's card, "Held before a start: ...").
HOLD_RECORDS = {
    # agentlib/sizecheck.py `judge` and `comment`: one Split ledger line per ticket checked, its outcome, rule and reason.
    "readiness_hold": ("the readiness check's line for it on the Split ledger (`outcome=question` or `outcome=not_needed`, its "
                       "`rule=ready.question`, `rule=ready.not-needed` or a second reading's `rule=again.*`, and the check's `reason`) "
                       "and the question it left on the ticket"),
}
_RULE = re.compile(r"[a-z][a-z0-9_]{0,39}")

# The classes whose stops are the run's own, in its own words: each is counted under the engine step that wrote the stop
# and the reason the run gave (control#6204), never all together.
BY_STEP = ("blocked",)
# The classes whose stops are counted together, whatever their cause, and each read for its cause like BY_STEP's: a stop whose
# question was declined. Split by cause, two declines of one cause and one of another fell below the threshold and were never
# reported; together they were reported as one fix (control#7024). Now one pattern, its causes listed, every ticket kept.
BY_CAUSE = ("declined",)
# The classes whose stops are grouped by the reviewer's findings on their tickets (the Reviews ledger's headings): a ticket
# that used up its reviews. The shared outcome is no shared cause (control#7158: on 2026-12-27 "5 tickets used up its
# reviews" said "One fix answers them all" with nothing to show it); now one pattern, every ticket kept, grouped by the
# findings repeated across them, and a ticket whose findings no other shares or with none recorded listed apart.
BY_FINDING = ("review_cap",)
# The classes whose stops the doctor reads the engine's comments for.
EVIDENCE_CLASSES = BY_STEP + BY_CAUSE
# The words agentlib/unstickplan.py `close_answered` writes as the why of its drop: VECTOR's answer to the question was "close".
CLOSE_WHY = "VECTOR chose to close this ticket"
# A decline's cause, from its Unstick line: `close` (VECTOR's answer closed it), else the move VECTOR made (unstick.MOVES).
DECLINE_WORDS = {
    "close": "VECTOR answered the question with \"close this ticket\"",
    "narrow": "VECTOR narrowed the ticket", "drop": "VECTOR dropped the ticket", "rule": "VECTOR ruled on it",
    "writer": "VECTOR handed it to the other writer", "open": "VECTOR opened a file for it", "again": "VECTOR gave it one more try",
    "builder": "VECTOR handed it to a builder",
}
_WHY_SHOWN = 300
# What is said for a stop whose step or reason no evidence shows: its own group, never merged into a known one.
UNKNOWN = "unknown"
# Why a stop on a question shows no step (`with_evidence`'s `read`, control#7147), and a line that says none (older data).
NOT_READ, UNREADABLE, NO_HEADING, READ_UNSAID = "not_read", "unreadable", "no_heading", "unsaid"
READ_WORDS = {
    NO_HEADING: "its comments were read and none starts with a heading the engine writes over a run's own words",
    UNREADABLE: "the doctor's read of its comments failed",
    NOT_READ: "its comments were not read this run",
    READ_UNSAID: "its line does not say why no step shows",
}
# The headings scripts/work.py puts over a run's own words when it stops (agentlib/unstickplan.py RUN_SAID, which
# tests/test_friction_blocked_step.py holds this to), by the step that wrote them; the newest such comment is the stop.
STEPS = (
    ("The agent says this cannot be done honestly as asked", "cannot_as_asked"),
    ("The agent stopped without a pull request. Its reason:", "ended_without_pr"),
    ("The agent found where this work belongs, and hands it over:", "other_repo"),
    ("A fix run found nothing to change here, the commit is approved, and its checks are red again:", "approved_red"),
    ("The agent met a decision this run could not settle", "escalated"),
    ("The agent asked for another trial", "trial_again"),
    ("The agent asked for a trial that can't be run as written", "trial_unrunnable"),
    ("The system tried this round's contract on the commit it starts from", "contract_tried"),
)
STEP_WORDS = {
    "cannot_as_asked": "the run's \"cannot be done honestly as asked\"",
    "ended_without_pr": "a run that ended without a pull request",
    "other_repo": "a hand-over to another repository",
    "approved_red": "an approved commit whose checks are red again",
    "escalated": "an escalated decision",
    "trial_again": "a request for another trial",
    "trial_unrunnable": "a trial that cannot run as written",
    "contract_tried": "the contract tried on the starting commit",
    UNKNOWN: "no step the engine's comments show",
}
# The reasons a run's words name, by code: the first that matches. A machine's need (envfit.stop_need) is `machine_<need>`.
_REASONS = (
    ("needs_split", re.compile(r"\A\W*needs a split\b", re.I)),
    ("needs_file", re.compile(r"agent-may-edit:", re.I)),
    ("waits_on_question", re.compile(r"\bQ-[0-9]{1,6}\b")),
)
REASON_WORDS = {
    "needs_split": "a ticket that needs a split",
    "needs_file": "a file the run may not change",
    "waits_on_question": "a question still unanswered",
    UNKNOWN: "no reason the run's words show",
}
_SAID = 4000
_STEP = re.compile(r"[a-z][a-z0-9_]{0,39}")

# Unstick classes that are the system's intended route, never friction: `one_writer` is the tick's own
# "one family writes it again" move (agentlib/unstickplan.py `close_again`; ticket 5421, control#6055).
NOT_FRICTION = frozenset({"one_writer"})


def reviews_of(entries: list) -> list[dict]:
    """The Reviews ledger's verdicts that found something (markers.ReviewEntry),
    as the doctor collects them: {repo, issue, at, headings}. A request for
    changes or an approval at a risk above low; never a check's refusal."""
    out = []
    for entry in entries:
        if entry.at is None or entry.error in markers.PRE_GATE_ERRORS:
            continue
        if not (entry.verdict == "request_changes" or (entry.verdict == "approve" and entry.risk != "low")):
            continue
        headings = sorted({repeats.heading(r) for r in entry.reasons} - {""})
        if headings:
            out.append({"repo": entry.repo, "issue": entry.issue, "at": entry.at, "headings": headings})
    return out


def stops_of(lines: list) -> list[dict]:
    """The Unstick ledger's lines (agentlib/unstick.py `lines`): {card, class, at}, and `pr` when the stop was on
    the ticket's pull request (the line's `where=pr`), which is where its stop's words are. A decline (BY_CAUSE) also
    keeps what VECTOR recorded of it: the line's `move` and `why` (cut to _WHY_SHOWN), '' when the line has none."""
    return [{"card": line["card"], "class": line["class"], "at": line["at"],
             **({"pr": line["pr"]} if line.get("where") == "pr" and type(line.get("pr")) is int and line["pr"] > 0 else {}),
             **({"move": line["move"] if isinstance(line.get("move"), str) else "",
                 "why": " ".join(line["why"].split())[:_WHY_SHOWN] if isinstance(line.get("why"), str) else ""}
                if line.get("class") in BY_CAUSE else {})}
            for line in lines if line.get("at") is not None]


def decline_cause(stop: dict) -> str:
    """The cause a decline's Unstick line records: `close` when its why is `close_answered`'s, else the move VECTOR
    made for it (a key of DECLINE_WORDS); UNKNOWN when the line recorded no why or no move this pass knows."""
    why = stop.get("why") if isinstance(stop.get("why"), str) else ""
    if not why.strip():
        return UNKNOWN
    if CLOSE_WHY in why:
        return "close"
    return stop["move"] if stop.get("move") in DECLINE_WORDS else UNKNOWN


def _evidence_key(stop: dict) -> tuple:
    step, reason = (stop.get(k) if isinstance(stop.get(k), str) and _STEP.fullmatch(stop[k]) else UNKNOWN for k in ("step", "reason"))
    return (step if step in STEP_WORDS else UNKNOWN, reason)


def _said_key(decline: str, why: str) -> str:
    """The recorded reason as a cause tells it apart: VECTOR's why with case, spacing and question numbers evened out, so
    two declines with the same move and different reasons are two causes. A `close` is the words `close_answered` writes
    itself, the same for every ticket but its Q-n: '' then, as for a line with no why."""
    if decline == "close" or not why:
        return ""
    return re.sub(r"\bq-[0-9]{1,6}\b", "q-n", " ".join(why.casefold().split()))


def causes_of(stops: list[dict]) -> tuple[list[dict], list[dict]]:
    """For a pattern of declines (BY_CAUSE), what each ticket's evidence says and the causes they share:
    (each: [{card, at, step, reason, decline, why, missing, read, move}], one per stop, oldest first, none left out;
    causes: [{step, reason, decline, said, tickets, count, resolved}], the most tickets first). `missing` names what is
    not recorded for that stop: `step`, `reason`, `decline` (no why or move on its line); `read`, when no step shows, why
    (READ_WORDS: comments read with no heading, a failed read, none made, or a line that does not say), else ""; `move`,
    for a decline unknown although its line has a why, the move that line records (one DECLINE_WORDS lacks), else "". A cause is the step, the
    run's reason, the decline's cause and VECTOR's recorded reason together (`_said_key`): two declines differ in cause
    when any of them differs. A cause with any part not recorded is `resolved` False: unresolved evidence, never a
    cause the declines are shown to share."""
    each, found = [], {}
    for stop in sorted(stops, key=lambda s: (s["at"], s["card"])):
        step, reason = _evidence_key(stop)
        decline = decline_cause(stop)
        why = (stop.get("why") if isinstance(stop.get("why"), str) else "").strip()
        missing = [name for name, value in (("step", step), ("reason", reason), ("decline", decline)) if value == UNKNOWN]
        # Why no step shows, as with_evidence recorded it (control#7147): a failed or missing read is not a missing heading.
        read = (stop.get("read") if stop.get("read") in READ_WORDS else READ_UNSAID) if step == UNKNOWN else ""
        each.append({"card": stop["card"], "at": stop["at"], "step": step, "reason": reason, "decline": decline, "why": why,
                     "missing": missing, "read": read,
                     # The move its line records, when the decline is unknown although a why is: one this pass does not name.
                     "move": (stop.get("move") if isinstance(stop.get("move"), str) else "") if decline == UNKNOWN and why else ""})
        entry = found.setdefault((step, reason, decline, _said_key(decline, why)), {"tickets": set(), "count": 0, "said": why, "missing": missing})
        entry["tickets"].add(stop["card"])
        entry["count"] += 1
    causes = [{"step": k[0], "reason": k[1], "decline": k[2], "said": "" if k[2] == "close" else v["said"], "tickets": sorted(v["tickets"]),
               "count": v["count"], "resolved": not v["missing"]} for k, v in found.items()]
    causes.sort(key=lambda c: (-len(c["tickets"]), -c["count"], c["step"], c["reason"], c["decline"], c["said"]))
    return each, causes


def findings_of(stops: list[dict], reviews: list[dict], label_of: dict | None = None) -> dict:
    """For a pattern of stops that used up their reviews (BY_FINDING), what the reviewer found on each ticket and the
    findings repeated across them: {each, repeated, unrelated, missing}. `reviews` as `reviews_of` gives them; a ticket's
    findings are the headings (`label_of`: the lab's model's groups, as `evaluate` counts them) of its verdicts at or
    before its stop. each: [{card, at, findings, alone}], one per stop, oldest first, none left out (`alone`: its findings
    no other of these tickets has). repeated: [{finding, tickets, count}], a finding on two of these tickets or more, the
    most tickets first (`count`: the verdicts that gave it on these tickets). unrelated: the tickets with findings, none
    of them repeated; missing: the tickets with no finding recorded. Neither is in a repeated group."""
    label_of = label_of or {}
    ordered = sorted(stops, key=lambda s: (s["at"], s["card"]))
    each, of_ticket, verdicts = [], {}, {}
    for stop in ordered:
        seen: dict = {}
        for review in reviews:
            if f"{review['repo']}#{review['issue']}" == stop["card"] and review["at"] <= stop["at"]:
                seen.update(dict.fromkeys(label_of.get(h, h) for h in review["headings"]))
        each.append({"card": stop["card"], "at": stop["at"], "findings": list(seen)})
        of_ticket.setdefault(stop["card"], {}).update(seen)
    # How often the reviewer gave each finding on these tickets: every verdict up to the ticket's last stop, once each.
    last = {stop["card"]: stop["at"] for stop in ordered}
    for review in reviews:
        card = f"{review['repo']}#{review['issue']}"
        if card in last and review["at"] <= last[card]:
            for heading in dict.fromkeys(label_of.get(h, h) for h in review["headings"]):
                verdicts[heading] = verdicts.get(heading, 0) + 1
    tickets_of: dict = {}
    for card, found in of_ticket.items():
        for heading in found:
            tickets_of.setdefault(heading, set()).add(card)
    shared = {h for h, cards in tickets_of.items() if len(cards) > 1}
    repeated = [{"finding": h, "tickets": sorted(tickets_of[h]), "count": verdicts.get(h, 0)} for h in shared]
    repeated.sort(key=lambda g: (-len(g["tickets"]), -g["count"], g["finding"]))
    for row in each:
        row["alone"] = [h for h in row["findings"] if h not in shared]
    unrelated = sorted(c for c, found in of_ticket.items() if found and not shared & set(found))
    missing = sorted(c for c, found in of_ticket.items() if not found)
    return {"each": each, "repeated": repeated, "unrelated": unrelated, "missing": missing}


def stop_evidence(comments: list | None, authors, at: datetime | None, after: datetime | None = None) -> dict:
    """{step, reason} of one stop on a question: the newest comment one of
    `authors` (the engine's logins) wrote at or before `at` (the lead's move)
    and after `after` (the move before it on the same ticket, when there was
    one) that starts with one of STEPS's headings is the stop: a comment from
    before that move belongs to the stop that move answered, never to this one. Its step is the heading's; its reason
    what the run's words after it name (`_REASONS`, a machine's need by
    agentlib/envfit.py `stop_need`). What shows neither is UNKNOWN: comments
    that could not be read (None), none such, or words that name no reason."""
    from . import envfit
    from .timestamps import parse_time
    authors = {authors} if isinstance(authors, str) else set(authors or ())
    found = None
    for entry in comments or []:
        if (entry.get("user") or {}).get("login") not in authors:
            continue
        when = parse_time(entry.get("created_at"))
        body = str(entry.get("body") or "").replace("\r\n", "\n").lstrip()
        if when is None or (at is not None and when > at) or (after is not None and when <= after):
            continue
        step = next(((name, heading) for heading, name in STEPS if body.startswith(heading)), None)
        if step and (found is None or when >= found[0]):
            found = (when, step[0], body[len(step[1]):])
    if found is None:
        return {"step": UNKNOWN, "reason": UNKNOWN}
    # The rest of the heading's line, then the run's words as work.py quotes them ("> " on each line).
    said = re.sub(r"(?m)^[ \t]*(?:>[ \t]?)+", "", found[2].partition("\n")[2][:_SAID]).strip()
    reason = next((name for name, rule in _REASONS if rule.search(said)), "")
    if not reason:
        need = envfit.stop_need(said)
        reason = f"machine_{need[0]}" if need and _STEP.fullmatch(f"machine_{need[0]}") else UNKNOWN
    return {"step": found[1], "reason": reason}


def blocked_cards(stops: list[dict]) -> list[tuple]:
    """The places whose comments say why each stop on a question stopped, once each, newest stop first:
    (card, pr or 0). Only for a class of EVIDENCE_CLASSES whose stops reach FRICTION_TICKETS tickets: else no
    pattern needs them."""
    mine = []
    for klass in EVIDENCE_CLASSES:
        of = [s for s in stops if s.get("class") == klass]
        if len({s.get("card") for s in of}) >= FRICTION_TICKETS:
            mine.extend(of)
    out = {}
    for s in sorted(mine, key=lambda s: s["at"], reverse=True):
        out.setdefault((s["card"], int(s.get("pr") or 0)), None)
    return list(out)


def with_evidence(stops: list[dict], comments: dict, authors, moves: list | None = None,
                  since: datetime | None = None) -> list[dict]:
    """`stops`, each on a question (EVIDENCE_CLASSES) with `step` and `reason` (`stop_evidence`) from `comments`: {(card, pr or 0):
    the engine's comments there, or None when they could not be read}. A place not in `comments` (not read) is
    UNKNOWN. Each stop's evidence is bounded by the move before it on the same ticket: the newest of `stops` and
    `moves` ({card, at}: every ledger line read) before its own, or the ledger
    read cutoff when there is no earlier move. Every stop is kept, in order."""
    times: dict = {}
    for line in [*stops, *(moves or [])]:
        if isinstance(line, dict) and line.get("at") is not None:
            times.setdefault(line.get("card"), set()).add(line["at"])

    def before(stop):
        earlier = [t for t in times.get(stop["card"], ()) if stop.get("at") is not None and t < stop["at"]]
        return max(earlier, default=since)
    def evidence(stop):
        place = (stop["card"], int(stop.get("pr") or 0))
        found = stop_evidence(comments.get(place), authors, stop.get("at"), before(stop))
        if found["step"] == UNKNOWN:
            # Why no step shows (control#7147): a place not read this run, a read that failed, or comments read that carry
            # no heading the engine writes. Only the last is the engine's own gap; the first two are the doctor's reads.
            found["read"] = NOT_READ if place not in comments else UNREADABLE if comments[place] is None else NO_HEADING
        return dict(stop, **found)
    return [evidence(s) if s.get("class") in EVIDENCE_CLASSES else s for s in stops]


def held_classes(stops: list[dict], tickets: int = FRICTION_TICKETS) -> set:
    """The held classes (`HELD_KINDS`) that `tickets` different tickets or
    more stopped on: only then is the Waits ledger worth reading."""
    cards: dict = {}
    for stop in stops:
        if stop.get("class") in HELD_KINDS:
            cards.setdefault(stop["class"], set()).add(stop.get("card"))
    return {klass for klass, found in cards.items() if len(found) >= tickets}


def held_rules(stops: list[dict], waits: list[dict]) -> list[dict]:
    """`stops` (as `stops_of`), each held one with `rule`: the planner's step
    in the newest Waits line (markers.waits_entries) at or before the lead's
    move that lists its card as waiting with its class's kind. A stop with no
    such row, or of another class, is as it was. Every stop is kept, in
    order."""
    lines = sorted((w for w in waits or [] if w.get("at") is not None), key=lambda w: w["at"], reverse=True)
    out = []
    for stop in stops:
        kinds = HELD_KINDS.get(stop.get("class"))
        rule = None
        if kinds and stop.get("at") is not None:
            for line in lines:
                if line["at"] > stop["at"]:
                    continue
                row = next((r for r in line.get("rows") or [] if r.get("item") == stop["card"] and r.get("kind") in kinds), None)
                if row is not None:
                    rule = row.get("rule") or ""
                    break
        out.append(dict(stop, rule=rule) if rule else stop)
    return out


def owner_reverts(repo: str, default: str, pulls: list[dict], now: datetime) -> list[dict]:
    """Identify revert PRs by title and GitHub's OWNER author association."""
    since = now - timedelta(hours=FRICTION_HOURS)
    reverts = {}
    for pull in pulls:
        at = parse_time(pull.get("merged_at"))
        number = pull.get("number")
        if (at is not None and since <= at <= now and type(number) is int and number > 0
                and (pull.get("base") or {}).get("ref") == default
                and pull.get("author_association") == "OWNER" and (pull.get("user") or {}).get("type") == "User"
                and (pull.get("title") or "").startswith("Revert ")):
            ref = f"{repo}#{number}"
            reverts[ref] = {"ref": ref, "at": at}
    return list(reverts.values())


def evaluate(reviews: list[dict], stops: list[dict], now: datetime, hours: int = FRICTION_HOURS, tickets: int = FRICTION_TICKETS,
             clusters: list[dict] | None = None, *, corrections: list[dict] | None = None) -> list[dict]:
    """The patterns over the window: [{kind, key, words, tickets, count}],
    the most tickets first. `reviews`/`stops` as `reviews_of`/`stops_of`
    give them (their `at` a datetime). `clusters` (agentlib/labreads.py):
    groups of headings the lab's model found to name one problem, each then
    counted as one finding under its label (`wordings` says how many)."""
    since = now - timedelta(hours=hours)
    label_of = {h: c["label"] for c in clusters or [] for h in c["headings"]}
    wordings = {c["label"]: len(c["headings"]) for c in clusters or []}
    found: dict = {}
    declined: dict = {}
    capped: dict = {}
    unread: dict = {}
    for review in reviews:
        if review["at"] < since:
            continue
        for heading in dict.fromkeys(label_of.get(h, h) for h in review["headings"]):
            entry = found.setdefault(("finding", heading), {"tickets": set(), "count": 0})
            entry["tickets"].add(f"{review['repo']}#{review['issue']}")
            entry["count"] += 1
    for stop in stops:
        if stop["at"] < since or stop["class"] not in STOP_WORDS or stop["class"] in NOT_FRICTION:
            continue
        rule = stop.get("rule") if stop["class"] in HELD_KINDS and isinstance(stop.get("rule"), str) and _RULE.fullmatch(stop["rule"]) else ""
        if stop["class"] in BY_STEP:
            # By the step that wrote it and the reason its run gave; what shows neither, UNKNOWN, a group of its own.
            step, reason = (stop.get(k) if isinstance(stop.get(k), str) and _STEP.fullmatch(stop[k]) else UNKNOWN for k in ("step", "reason"))
            step = step if step in STEP_WORDS else UNKNOWN
            rule = f"{step}:{reason}"
        entry = found.setdefault(("stop", f"{stop['class']}:{rule}" if rule else stop["class"]), {"tickets": set(), "count": 0})
        entry["tickets"].add(stop["card"])
        entry["count"] += 1
        if stop["class"] in BY_CAUSE:
            declined.setdefault(stop["class"], []).append(stop)
        if stop["class"] in BY_FINDING:
            capped.setdefault(stop["class"], []).append(stop)
        if rule == f"{UNKNOWN}:{UNKNOWN}":
            # Why no step shows, by each ticket's newest stop (control#7147).
            why = stop.get("read") if stop.get("read") in READ_WORDS else READ_UNSAID
            if stop["card"] not in unread or stop["at"] >= unread[stop["card"]][0]:
                unread[stop["card"]] = (stop["at"], why)
    reverts = {row["ref"] for row in corrections or [] if since <= row["at"] <= now}
    if reverts:
        found[("correction", "owner_revert")] = {"tickets": reverts, "count": len(reverts)}
    out = []
    for (kind, key), entry in found.items():
        if len(entry["tickets"]) < tickets:
            continue
        said = f" (in {wordings[key]} wordings)" if kind == "finding" and key in wordings else ""
        if kind == "correction":
            words = f"{len(entry['tickets'])} owner-authored revert pull requests merged"
        elif kind == "finding":
            words = f"The reviewer found \"{key}\"{said} on {len(entry['tickets'])} tickets"
        else:
            klass, _, rule = key.partition(":")
            if klass in BY_STEP:
                step, _, reason = rule.partition(":")
                held = (", with no step or reason the engine's comments show" if step == UNKNOWN and reason == UNKNOWN else
                        f", at {STEP_WORDS[step]}, for {REASON_WORDS.get(reason) or _need_words(reason)}")
            elif klass in BY_CAUSE:
                causes = causes_of(declined.get(klass) or [])[1]
                n = sum(1 for c in causes if c["resolved"])
                # Its own name: `unread` is the per-ticket read map a later pattern reads.
                unrecorded = len({t for c in causes if not c["resolved"] for t in c["tickets"]})
                held = (f", for {n} different causes" if n > 1 else "") + (f", {unrecorded} not fully recorded" if unrecorded else "")
            else:
                held = f", held by {RULE_WORDS.get(rule) or 'the planner step ' + rule}" if rule else ""
            words = f"{len(entry['tickets'])} tickets {STOP_WORDS[klass]}{held}"
        stopped = {}
        if kind == "stop":
            klass, _, rule = key.partition(":")
            stopped = {"class": klass, "rule": rule}
            if klass in BY_STEP:
                step, _, reason = rule.partition(":")
                stopped = {"class": klass, "rule": "", "step": step, "reason": reason, "unknown": step == UNKNOWN or reason == UNKNOWN}
                if step == UNKNOWN and reason == UNKNOWN:
                    # The groups of why no step shows, most tickets first (control#7147): [(why, [cards])].
                    groups: dict = {}
                    for card in sorted(entry["tickets"]):
                        groups.setdefault(unread.get(card, (None, READ_UNSAID))[1], []).append(card)
                    stopped["unread"] = sorted(groups.items(), key=lambda g: (-len(g[1]), list(READ_WORDS).index(g[0])))
            if klass in BY_CAUSE:
                # Every decline with its own evidence, and the causes they share (control#7024): one pattern, none left out.
                each, causes = causes_of(declined.get(klass) or [])
                stopped = {"class": klass, "rule": "", "each": each, "causes": causes,
                           "unknown": any(e["missing"] for e in each)}
            if klass in BY_FINDING:
                # Every capped ticket with the reviewer's findings on it, grouped by those repeated across them (control#7158).
                grouped = findings_of(capped.get(klass) or [], [r for r in reviews if r["at"] >= since], label_of)
                stopped = {"class": klass, "rule": "", **grouped, "unknown": bool(grouped["missing"])}
        # Every ticket of every pattern, for the ranked breakdown by cause its ticket asks for (control#6943, control#7147).
        every = {"every": sorted(entry["tickets"])}
        out.append({"kind": kind, "key": key, "words": words, "tickets": sorted(entry["tickets"])[:MAX_LISTED], "count": entry["count"],
                    "how_many": len(entry["tickets"]), **stopped, **every, **({"wordings": wordings[key]} if said else {})})
    out.sort(key=lambda p: (-p["how_many"], p["kind"], p["key"]))
    return out


def _need_words(reason: str) -> str:
    """A machine's need (`machine_<need>`, agentlib/envfit.py NEEDS) in words; another reason by its name."""
    return f"what its machine lacked ({reason[len('machine_'):]})" if reason.startswith("machine_") else reason
