"""Who decides what doesn't start by itself (docs/lead.md, "Triage";
policy.yml `triage:`).

Every proposal the tick files, and every ticket that stopped and needs a
person, gets exactly one lane. Code decides it, from policy.yml and the
ticket's own fields; nothing a model wrote can choose or change a lane:

    queued       it would start by itself, but the switch or a rate cap holds
                 it (`ghosttickets.HELD_RULES`), and with them lifted it would
                 start. Nobody decides: it waits for a free slot.
    owner        a decision only the owner makes: a kind in `never` or
                 `triage.owner.kinds`, a kind in `always_ask` that
                 `triage.roles.coordinator.kinds` does not name, a path in
                 `triage.owner.paths`, text that names money, a secret, legal
                 terms, something sent outside in the company's name or a
                 purchase, or a change whose public text would carry a
                 private term.
    coordinator  engineering judgement: a kind, path or repository in
                 `triage.roles.coordinator` (an `always_ask` kind it names,
                 such as a release, needs a yes first), a path the system
                 always asks about
                 (`policy.ask_glob`: high-risk, CI, SQL), or a repository
                 without checks. No list of anyone's since 2026-12-21: its
                 label passes through grooming at the next tick, which sends
                 it to the lead, the owner or the ghosts (docs/lead.md,
                 "Nothing waits on a session").
    lead         everything else, when `triage.lead.enabled`; otherwise the
                 owner (today's behaviour).

Ordered so that the owner's lane can't be undercut: what is the owner's is
decided before any other lane is looked at. Without a `triage:` block (a
business that has not opted in) nothing here is used.

Standard library only.
"""

from __future__ import annotations

import re

from . import globs

__all__ = ["LANES", "LABELS", "LANE_OF_LABEL", "OWNER", "COORDINATOR", "LEAD", "QUEUED", "reserved", "proposal_lane", "stuck_lane", "label",
           "lane_of_labels", "owner_level", "waiting_line", "lane_section", "decision_fields"]

QUEUED, LEAD, COORDINATOR, OWNER = "queued", "lead", "coordinator", "owner"
LANES = (QUEUED, LEAD, COORDINATOR, OWNER)
# The tracker's label for each lane: the system's own (the broker makes them
# when missing), read back by the session store to keep what isn't the
# owner's out of his "Needs you".
LABELS = {QUEUED: "queued", LEAD: "for:lead", COORDINATOR: "for:coordinator", OWNER: "needs-owner"}
LANE_OF_LABEL = {name: lane for lane, name in LABELS.items()}
# An intake copy kept after its proposal moved out of the intake (docs/lead.md,
# "A lane checked again"): in no lane; the item it became has one.
MOVED_LABEL = "moved"

# What only the owner decides, whatever a proposal calls itself: words in
# its person-facing text that name money, a secret, legal terms, something
# sent outside in the company's name, or a purchase. Code, and
# only ever toward the owner: a false match costs him one card, a missed one
# could cost far more.
_RESERVED = (
    ("money", re.compile(r"\b(?:payments?|invoices?|billing|refunds?|pricing|prices?|payouts?|charg(?:e|ing) (?:a |the )?cards?|spend(?:ing)? money)\b"
                         r"|\$\s?[0-9]", re.I)),
    ("a purchase", re.compile(r"\b(?:purchas(?:e|es|ing)|buy(?:ing)? (?:a|an|the|new|more|another)\b)", re.I)),
    ("a secret", re.compile(r"\b(?:secrets?|passwords?|credentials?|api keys?|private keys?|access tokens?|signing keys?)\b", re.I)),
    ("legal terms", re.compile(r"\b(?:legal|lawyers?|contracts?|trademarks?|terms of (?:service|use)|privacy polic(?:y|ies)|licen[cs]e terms"
                               r"|licen[cs]ing)\b", re.I)),
    ("something sent outside in the company's name", re.compile(
        r"\b(?:newsletters?|press releases?|announce(?:s|d|ments?)?|social media|tweets?|on behalf of|in the company's name"
        r"|e-?mails? (?:to )?(?:our |the |all )?(?:customers|users|subscribers|clients))\b", re.I)),
)
_PERSON_TEXT = ("title", "what", "why", "if_accepted", "question")

# Rules of policy.py's `check` (and the planner's) that make a proposal the
# coordinator's: a path the system always asks about, a repository whose
# checks can't hold a change.
_COORDINATOR_RULES = {"path-always-ask": "it changes files the system always asks about (payments, secrets, access rights, the CI set-up or the database)",
                      "repo-has-no-checks": "its repository runs no checks yet, so nothing would catch a mistake"}
# Rules that make it the owner's.
_OWNER_RULES = {"public.private-term": "its public text would carry a name the company keeps private"}


def reserved(*texts) -> str:
    """What a text names that only the owner decides ('' for nothing): the
    first of money, a purchase, a secret, legal terms or an outward send."""
    whole = "\n".join(str(text or "") for text in texts)
    for what, pattern in _RESERVED:
        if pattern.search(whole):
            return what
    return ""


def _path_in(patterns, path: str) -> bool:
    """Does a declared path (maybe a glob) fall under one of `patterns`?
    Asked of the path and of it with every wildcard read as a plain name,
    as `policy.ask_glob` does."""
    probe = "/".join(re.sub(r"\*+|\?", "x", part) if part not in ("**", "*") else "x" for part in path.split("/"))
    return any(globs.match_any_segment(pattern, candidate, ignore_case=True) for pattern in patterns for candidate in (path, probe))


def _repo_in(patterns, repo: str) -> bool:
    import fnmatch
    return any(fnmatch.fnmatchcase(repo.lower(), pattern.lower()) for pattern in patterns)


def _owner_kinds(policy) -> set:
    """The kinds only the owner decides: `never`, `triage.owner.kinds`, and
    every `always_ask` kind the coordinator's list does not name, so a kind
    that needs a person and is named nowhere is the owner's."""
    theirs = set(policy.triage.coordinator.kinds) if policy.triage.coordinator is not None else set()
    return set(policy.never_kinds) | set(policy.triage.owner_kinds) | (set(policy.ask_kinds) - theirs)


def _owner_why(policy, item: dict, rule: str = "", words: bool = True) -> str:
    """Why this is the owner's to decide, in words, or ''. `words`: also
    what its person-facing text names (`reserved`)."""
    kind = str(item.get("kind") or "")
    if kind in _owner_kinds(policy):
        return f"it is a kind of change only you decide ({kind})"
    for path in item.get("paths") or ():
        if _path_in(policy.triage.owner_paths, path):
            return "it changes a file only you decide on"
    if rule in _OWNER_RULES:
        return _OWNER_RULES[rule]
    from . import ownerlane
    if ownerlane.private_space("\n".join(str(item.get(key) or "") for key in _PERSON_TEXT)):
        return "it would open something of your own private space"
    what = reserved(*(item.get(key) for key in _PERSON_TEXT)) if words else ""
    if what:
        return f"it is about {what}"
    return ""


def _reserved_only(policy, item: dict, why: str) -> str:
    """With policy.yml `owner_lane` on (docs/lead.md, "The owner's lane"),
    the owner's reason only when it is a reserved one: a reserved kind,
    words that name money, a purchase, a secret, legal terms or an outward
    send, a path only he decides on (legal terms). Any other reason ('' then)
    makes it someone else's. Without `owner_lane`, `why` as it was."""
    if not why or getattr(policy, "owner_lane", None) is None:
        return why
    from . import ownerlane
    kind = str(item.get("kind") or "")
    if kind in ownerlane.RESERVED_KINDS or kind in policy.never_kinds or why.startswith("it changes a file only you decide on"):
        return why
    # Words alone are not a reserved reason: a "why you" line must name one
    # (ownerlane.owners_by_words, 1 Dec 2026).
    if ownerlane.owners_by_words("\n".join(str(item.get(key) or "") for key in _PERSON_TEXT), policy.owner_lane.logins):
        return why
    return ""


def _coordinator_why(policy, item: dict, rule: str = "") -> str:
    role = policy.triage.coordinator
    if role is None:
        return ""
    kind, repo = str(item.get("kind") or ""), str(item.get("repo") or "")
    if kind in role.kinds:
        return f"it is a kind of change that needs a yes first ({kind})"
    if repo and _repo_in(role.repos, repo):
        return "it is in one of the lab's infrastructure repositories"
    for path in item.get("paths") or ():
        if _path_in(role.paths, path):
            return "it changes the CI set-up or another file ghosts may not edit"
    if rule in _COORDINATOR_RULES:
        return _COORDINATOR_RULES[rule]
    return ""


def proposal_lane(policy, item: dict, rule: str, would_start: bool) -> tuple[str, str]:
    """(lane, why in words) for a ghost's or a job's ticket that doesn't
    start now. `rule` is the rule that kept it from starting; `would_start`
    whether it would start with the switch on and every rate cap free (the
    planner asks policy again with them lifted). Only with `policy.triage`."""
    from . import ghosttickets
    why = _reserved_only(policy, item, _owner_why(policy, item, rule, words=False))
    if why:
        return OWNER, why
    if rule in ghosttickets.HELD_RULES and would_start:
        # It starts by itself once the window is free, as it always has: no
        # one's decision holds it, so it is on no one's desk.
        return QUEUED, waiting_line(rule)
    why = _reserved_only(policy, item, _owner_why(policy, item, rule))
    if why:
        return OWNER, why
    why = _coordinator_why(policy, item, rule)
    if why:
        return COORDINATOR, why
    if policy.triage.lead_enabled:
        return LEAD, "a routine proposal within the company's rules"
    return OWNER, "no one else is set up to decide proposals yet"


def stuck_lane(policy, kind: str, title: str, repo: str) -> tuple[str, str]:
    """(lane, why) for a ticket that stopped and needs a person (stuck,
    blocked, or left for a person): the owner's when it is his kind of
    decision (as for a proposal), else the coordinator's, who can retry it
    narrower or drop it. Without a coordinator in policy.yml, the owner's."""
    item = {"kind": kind or "", "title": title or "", "repo": repo or ""}
    why = _reserved_only(policy, item, _owner_why(policy, item))
    if why:
        return OWNER, why
    if policy.triage.coordinator is None:
        return OWNER, "no coordinator is set up"
    return COORDINATOR, "what went wrong is an engineering call"


def label(lane: str) -> str:
    return LABELS[lane]


def lane_of_labels(labels) -> str:
    """The lane a tracker item or an issue carries, '' for none (an item
    filed before triage, or by a business without it)."""
    found = [LANE_OF_LABEL[name] for name in labels or () if isinstance(name, str) and name in LANE_OF_LABEL]
    return found[0] if len(found) == 1 else (OWNER if OWNER in found else "")


def owner_level(labels) -> bool:
    """Does an item belong in the owner's "Needs you"? Yes unless it carries
    another lane's label: an item from before triage stays where it was."""
    return lane_of_labels(labels) in ("", OWNER)


# The waiting line of a queued ticket, from the rule that holds it: what it
# waits for, never a rule's name.
_WAITING = {
    "autostart-off": "It starts by itself once self-starts are switched back on.",
    "ghost.starts_per_day": "It starts by itself when the day's limit on ghost tickets frees up.",
    "schedule.starts_per_day": "It starts by itself when the day's limit on scheduled jobs' tickets frees up.",
    "split.starts_per_day": "It starts by itself when the day's limit on the parts of split tickets frees up.",
    "limit.starts_per_day": "It starts by itself when the day's limit on starts frees up.",
    "limit.open_at_once": "It starts by itself when one of the tickets already being worked on finishes.",
    "limit.per_repo_at_once": "It starts by itself when the ticket already being worked on in this repository finishes.",
}


def waiting_line(rule: str) -> str:
    return _WAITING.get(rule, "It starts by itself when a slot frees.")


def lane_section(lane: str, why: str) -> dict | None:
    """The ticket's first section, saying whose it is and what happens next
    (docs/ticket-style.md: the reader sees first who decides). None for the
    owner's: his question comes first instead."""
    if lane == QUEUED:
        return {"heading": "Queued", "text": f"Nobody needs to decide anything. {why}"}
    if lane == COORDINATOR:
        return {"heading": "For the lead", "text": f"Not the owner's to decide: {why}. The lead reads it, and says yes or no."}
    if lane == LEAD:
        return {"heading": "For the lead", "text": "The lead accepts or declines routine proposals like this one, and writes why here."}
    return None


def decision_fields(item: dict, why: str) -> dict:
    """The owner's question, options and recommendation for a ticket that
    came without them (docs/ticket-style.md, "A decision for the owner"),
    from fixed words and its own title: code, no model. A ticket that has
    them keeps its own."""
    if all(item.get(key) for key in ("question", "options", "recommendation")):
        return {}
    title = " ".join(str(item.get("title") or "this").split()).rstrip(".?!")
    verb = title[:1].lower() + title[1:] if title[1:2].islower() else title
    question = f"Should we {verb}?"
    if len(question) > 200:
        question = "Should this go ahead?"
    return {"question": question,
            "options": [{"choice": "Accept", "leads_to": "It goes ahead as the sections below say, through the usual review and checks."},
                        {"choice": "Decline", "leads_to": "Nothing is done, and it is closed with your reason."}],
            "recommendation": f"None: this is yours to decide because {why}, so the system makes no recommendation."}


# ------------------------------------------------------------ the lead's lane
#
# A routine proposal (lane `lead`) is decided by the lead, under its own
# limits (docs/lead.md, "Triage"): its two readings agree to accept or to
# decline, with a plain reason, or it goes to the owner. The lead hands the
# decision to the broker as a request of kind `triage`; the tick checks it
# by code (the proposal's lane is still the lead's, the day's cap), writes
# one line in the `Triage <yyyy-mm>` ledger first, and then tells the
# tracker, as the lead's own account. An accept puts the item in the
# backlog and nothing more: it never starts anything.

TITLE = "Triage"
BODY = ("The lead's decisions on routine proposals (docs/lead.md, \"Triage\"), one comment per proposal, written by the tick before the "
        "tracker is told. Written by the tick only. Do not edit.")
MONTHS = 2
# What the ledger records; the lead's `ask` is recorded as `owner`, or, for a
# tracker item on its lane that is not a ghost's proposal (`plane/<id>`), as
# `coordinator` (planner `lead_triage_item`: nothing on the lead's lane is the owner's).
DECISIONS = ("accept", "decline", "owner", "coordinator")
LEAD_DECISIONS = ("accept", "decline", "ask")    # what the lead may send
MAX_REASON = 300
_KEY = re.compile(r"(?:ghost|schedule)/[A-Za-z0-9._/-]{1,200}|plane/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_LINE = re.compile(r"\A<!-- agent-triage key=(\S{1,220}) decision=(accept|decline|owner|coordinator) request=([0-9a-f]{32}) run=([0-9]{1,15}) -->\n([^\n]{0,400})")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_EDIT_SLACK_SECONDS = 2


def reason_line(text) -> str:
    """A reason as it may be written down and shown: one line of plain
    text, no markup characters, at most MAX_REASON."""
    text = _CONTROL.sub(" ", str(text or ""))
    text = re.sub(r"[`<>@]", "", text)
    return " ".join(text.split())[:MAX_REASON]


def comment(key: str, decision: str, request_id: str, run: int, reason: str) -> str:
    """One line of the Triage ledger."""
    if not _KEY.fullmatch(key or "") or decision not in DECISIONS or not re.fullmatch(r"[0-9a-f]{32}", request_id or ""):
        raise ValueError("bad Triage ledger line")
    return f"<!-- agent-triage key={key} decision={decision} request={request_id} run={int(run)} -->\n{reason_line(reason)}"


# How the lead's answer began when it had no two readings to decide from (lead/triaging.py UNREAD, the same words). It decided nothing.
UNREAD = "The lead could not read this proposal twice"


def lines(comments: list, author: str, unread: bool = False) -> list:
    """Every well-formed line written by `author` and never edited, oldest
    first, each key once (the first; a tracker item on the lead's list, `plane/<id>`,
    may be decided again after another failed try: planner `triage_standing`): {key, decision, request, run, at,
    reason}. One that only says no model answered (UNREAD) decided nothing and is
    left out; `unread` gives those alone, each key's newest. Whether the run that wrote a line checks out is the caller's to
    ask."""
    from . import markers
    out, seen = [], set()
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author:
            continue
        created, updated = entry.get("created_at"), entry.get("updated_at")
        try:
            if updated and updated != created and (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS:
                continue
            at = markers.parse_time(created)
        except (TypeError, ValueError):
            continue
        match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match or not _KEY.fullmatch(match.group(1)):
            continue
        out.append({"key": match.group(1), "decision": match.group(2), "request": match.group(3), "run": int(match.group(4)), "at": at,
                    "reason": reason_line(match.group(5))})
    out.sort(key=lambda line: line["at"])
    if unread:
        return list({line["key"]: line for line in out if line["reason"].startswith(UNREAD)}.values())
    kept = []
    for line in out:
        if line["reason"].startswith(UNREAD):
            continue
        if line["key"] not in seen or line["key"].startswith("plane/"):
            seen.add(line["key"])
            kept.append(line)
    return kept


def combine(local: dict | None, frontier: dict | None, third: dict | None = None) -> tuple[str, str]:
    """The lead's decision from its readings (each {decision, reason,
    question} or None): what both of the two say; when they differ, what the
    `third`, which saw both, says with one of them; else `ask`, with why.
    (decision, reason). The lead's image has the same rule (lead/triaging.py)."""
    if local is None or frontier is None:
        return "ask", "The lead could not read this proposal twice, so it is yours to decide."
    if local["decision"] == frontier["decision"]:
        return frontier["decision"], (f"The lead isn't sure: {frontier['question'] or frontier['reason']}" if frontier["decision"] == "ask" else frontier["reason"])
    if third is not None and third["decision"] in ("accept", "decline") and third["decision"] in (local["decision"], frontier["decision"]):
        return third["decision"], third["reason"]
    asked = next((r for r in (third, frontier, local) if r is not None and r["decision"] == "ask"), None)
    if asked is not None:
        return "ask", f"The lead isn't sure: {asked['question'] or asked['reason']}"
    return "ask", "The lead isn't sure: its readings disagree on this one."


# In front of the lead's reason on a Triage line `owner`: a person asked for this, the lead would not do it, and
# VECTOR asks them (planner `asked_back`; docs/lead.md, "A no to what a person asked for").
ASKED_BACK = "A person asked for this and the lead would not do it: "


# The owner gets this many questions about tickets a day in all; one not answered in ASKED_DAYS isn't asked again.
# Every question about a ticket the lead would not do counts here, a daily message's too: its questions come from these lines.
ASKED_A_DAY = 4
ASKED_DAYS = 7


def asked_times(lines: list) -> dict:
    """{key: when the question about it goes out}, from the lines that go
    back to who asked: at once, or a day after the fourth before it."""
    from datetime import timedelta
    times: list = []
    out: dict = {}
    for line in sorted((line for line in lines if asked_back(line)), key=lambda line: line["at"]):
        if line["key"] not in out:
            times.append(max(line["at"], times[-ASKED_A_DAY] + timedelta(days=1)) if len(times) >= ASKED_A_DAY else line["at"])
            out[line["key"]] = times[-1]
    return out


def asked_back(line: dict | None) -> str:
    """The lead's reason on a Triage line that goes back to who asked, or ''."""
    reason = str((line or {}).get("reason") or "")
    return reason[len(ASKED_BACK):] if (line or {}).get("decision") == OWNER and reason.startswith(ASKED_BACK) else ""


LIVES_ON = "The lead would decline it, and what a person asked for is still open in "


def lives_on(ref: str, reason: str) -> str:
    """The lead's no to a leftover whose request is still open in `ref`: nobody is asked, since nothing they asked for goes."""
    return reason_line(f"{LIVES_ON}{ref}, so nobody is asked. Its reason: {reason}")


def kept_reason(kept: str, reason: str) -> str:
    """The lead's decline of an item it may never cancel (planner
    `lead_never_cancels`), as the coordinator's lane hears it."""
    return reason_line(f"The lead would decline it, and it is never the lead's to cancel ({kept}). Its reason: {reason}")


def update_words(decision: str, reason: str, lead_name: str = "the lead", ready_label: str = "") -> str:
    """The comment the tracker item gets, in the ticket standard's words
    (docs/ticket-style.md, "Comments on tickets": what happened and what's
    next)."""
    reason = reason_line(reason).rstrip(".")
    if decision == "accept":
        return f"Accepted by {lead_name}: {reason}. It waits in the backlog; nothing starts until someone hands it to a ghost."
    if decision == "decline":
        return (f"Declined by {lead_name}: {reason}. Nothing more happens. "
                + (f"To bring it back, move it out of Cancelled and put the label `{ready_label}` on it." if ready_label else "Reopen it to ask again."))
    if decision == "coordinator":
        why = "" if reason.startswith("The lead would decline it") else f"{lead_name} is not sure: "
        if reason.startswith(LIVES_ON):
            return f"{reason}. It waits behind that ticket. No ghost starts it while that one is open."
        return (f"{why}{reason}. So the checks every item passes decide it at the next tick: the owner's when only he can decide it, the lead's "
                "when it names no repository, and otherwise the ghosts'.")
    if reason.startswith(ASKED_BACK):
        return f"{lead_name} would not do this: {reason[len(ASKED_BACK):]}. VECTOR asks the owner whether to do it anyway, and it stays open until they answer."
    return f"For the owner: {reason}."


# ------------------------------------------------------- a lane checked again
#
# A proposal's lane is decided when it is filed. It is checked again by the
# same code every tick while it may still be waiting (docs/lead.md, "A lane
# checked again"): a proposal filed before triage (no lane on its Ghost
# tickets line) that still waits in the owner's intake, and one whose lane
# policy.yml now decides differently. A change is one line in the `Lanes
# <yyyy-mm>` ledger, written first; the tracker hears of it from the line,
# for two days, keyed: a proposal moved out of the owner's intake becomes an
# ordinary item in its lane, with one plain comment saying why. The newest
# line for a key is its lane.

LANES_TITLE = "Lanes"
LANES_BODY = ("Proposals whose lane was decided again (docs/lead.md, \"A lane checked again\"): one comment per change, written by the tick "
              "before the tracker is told. Written by the tick only. Do not edit.")
_LANE_LINE = re.compile(r"\A<!-- agent-lane key=(\S{1,220}) lane=(queued|lead|coordinator|owner) was=(queued|lead|coordinator|owner|none) "
                        r"(?:from=([A-Z0-9]{1,12}-[0-9]{1,9}|-) )?run=([0-9]{1,15}) -->\n([^\n]{0,400})")
_MOVED_LINE = re.compile(r"\A<!-- agent-lane-moved key=(\S{1,220}) from=([A-Z0-9]{1,12}-[0-9]{1,9}) to=([A-Z0-9]{1,12}-[0-9]{1,9}) run=([0-9]{1,15}) -->")
_REF = re.compile(r"[A-Z0-9]{1,12}-[0-9]{1,9}")


def lane_comment(key: str, lane: str, was: str, run: int, why: str, number: str = "") -> str:
    """One line of the Lanes ledger: the key's lane now, the one before
    (`none`: filed before triage), the number it had in the tracker when it
    was moved out of the intake (`from`; `-` for none), and why in words.
    The number it gets is written down once the move is done
    (`moved_comment`): it exists only then."""
    if (not _KEY.fullmatch(key or "") or lane not in LANES or (was or "none") not in (*LANES, "none") or lane == (was or "none")
            or (number and not _REF.fullmatch(number))):
        raise ValueError("bad Lanes ledger line")
    return f"<!-- agent-lane key={key} lane={lane} was={was or 'none'} from={number or '-'} run={int(run)} -->\n{reason_line(why)}"


def moved_comment(key: str, number: str, new_number: str, run: int) -> str:
    """The Lanes ledger's second line for a proposal moved out of the
    intake: the number it had and the one it has now."""
    if not _KEY.fullmatch(key or "") or not _REF.fullmatch(number or "") or not _REF.fullmatch(new_number or "") or number == new_number:
        raise ValueError("bad Lanes ledger line")
    return f"<!-- agent-lane-moved key={key} from={number} to={new_number} run={int(run)} -->\nMoved out of the intake: {number} is now {new_number}."


def lane_lines(comments: list, author: str) -> list:
    """Every well-formed line written by `author` and never edited, oldest
    first: {key, lane, was, from, run, at, why}, and the moves' lines as
    {key, moved: True, from, to, run, at}. Unlike the other ledgers a key may
    have several (each change of lane); the newest lane line is its lane."""
    from . import markers
    out = []
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author:
            continue
        created, updated = entry.get("created_at"), entry.get("updated_at")
        try:
            if updated and updated != created and (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS:
                continue
            at = markers.parse_time(created)
        except (TypeError, ValueError):
            continue
        body = str(entry.get("body") or "").replace("\r\n", "\n")
        moved = _MOVED_LINE.match(body)
        if moved and _KEY.fullmatch(moved.group(1)):
            out.append({"key": moved.group(1), "moved": True, "from": moved.group(2), "to": moved.group(3), "run": int(moved.group(4)), "at": at})
            continue
        match = _LANE_LINE.match(body)
        if not match or not _KEY.fullmatch(match.group(1)) or match.group(2) == match.group(3):
            continue
        out.append({"key": match.group(1), "lane": match.group(2), "was": "" if match.group(3) == "none" else match.group(3),
                    "from": "" if match.group(4) in (None, "-") else match.group(4), "run": int(match.group(5)), "at": at, "why": reason_line(match.group(6))})
    out.sort(key=lambda line: line["at"])
    return out


_WHOM = {QUEUED: "the queue (it starts by itself when a slot frees)", LEAD: "the lead", COORDINATOR: "the coordinator", OWNER: "the owner"}


def move_words(lane: str, was: str, why: str) -> str:
    """The one plain comment a moved proposal gets (docs/ticket-style.md,
    "Comments on tickets": what happened and why)."""
    why = reason_line(why).rstrip(".")
    if not was:
        return f"Moved out of the owner's intake to {_WHOM[lane]}: {why}."
    return f"Moved to {_WHOM[lane]}: {why}."
