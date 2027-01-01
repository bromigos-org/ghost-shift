"""Tickets a ghost files: what a run noticed outside its own ticket (a bug,
a missing test, tech debt, a follow-up), written down so it is not lost
(docs/tickets.md, "Tickets from the ghosts").

Nothing here files anything by itself, and no model holds a credential.
Three steps, each in a different place:

  1. The run proposes. A work run's author may write `tickets.json` beside
     its other output files (at most MAX_AUTHOR items); the gate reviewer
     and the second reviewer may answer with findings that are out of
     scope for the change under review (at most MAX_REVIEWER each). The
     verify job checks the author's file's shape (`parse_file`) and shows
     the items to the reviewer, who may strike any of them.
  2. The run's trusted job writes them down: one request line in the
     control repository's `Reviews` ledger (`request_comment`), with the
     items left after the reviewer's strikes. It files nothing.
  3. The tick decides. For each item of a request line whose run checks
     out (work.yml or review.yml, for exactly that work): its line in the
     `Ghost tickets` ledger (`comment`), then the ticket, through the same
     routes the system already files by: the company's tracker when
     business.yml names one (agentlib/trackeritems.py), else a GitHub issue
     in the target repository, as the bot (`ticket_body`).

The request line (Reviews ledger):

    <!-- agent-ghost-tickets repo=app issue=12 pr=40 run=<work run> source=author -->
    {"items":[{"title":..., "why":..., "kind":..., "repo":..., "acceptance":..., "size":..., "evidence":..., "paths":[...]}]}

The ledger line (`Ghost tickets <yyyy-mm>`), one comment per item:

    <!-- agent-ghost-ticket key=ghost/<run>/author/1 repo=app issue=57 outcome=propose rule=ghost.proposed origin=app#12 depth=1 run=<tick run> -->
    ```json
    {"kind":"test","max_changed_lines":400,"paths":[...],"size":40,"title":...,"source":"author","ghost":"fandroid","role":"builder","session":...,"where":"github"}
    ```
    <one line for people>

A key is decided once: an item whose key is in this ledger (or, for one
sent to the tracker, in the Tracker ledger) is never decided again.

Standard library only.
"""

from __future__ import annotations

import json
import re

from . import controlpaths, ghosts, ledgerread, markers, policy as policies, prompts, protected, runtime, starts, task as tasks, ticketshape, ticketstyle

# The role a ticket's source seat stands for, when no ghost is named (ghosts/cast.json).
_SEAT_ROLES = {"gate": "review.gate", "second": "review.second", "writer": "coder"}

__all__ = ["FILE", "MAX_FILE_BYTES", "MAX_AUTHOR", "MAX_REVIEWER", "SOURCES", "TITLE", "BODY", "MONTHS", "parse_file", "parse_findings", "findings_for",
           "reviewer_block", "request_comment", "request_entries", "key", "comment", "lines", "titles_agree", "ticket_title", "ticket_body",
           "public_ticket_body", "tracker_text", "from_label", "KEY_LINE", "has_key", "trusted_start", "bot_started", "request_id", "intake_id", "as_request",
           "workflow_change", "receipt_title"]

FILE = "tickets.json"
MAX_FILE_BYTES = 16 * 1024
MAX_AUTHOR = 3           # items a work run's author may propose
MAX_REVIEWER = 2         # out-of-scope findings per reviewer, per review
# `schedule`: a scheduled job's tickets in the shared shape whose kind may
# start by itself (docs/schedules.md, "Starting a schedule's tickets"); its
# line is written by the schedule's file job, for the digest it filed.
# `split`: the parts the size check cut a ticket into (agentlib/sizecheck.py;
# docs/how-it-works.md, "The size check"); its line is written by the tick,
# right after the decision's line in the Split ledger, for the ticket it cut.
# `desk`: what the people asked VECTOR to file during a founders' call
# (docs/desk.md); its line is written by the desk workflow's finish job, for
# the call's page in this repository.
# `call`: what VECTOR's desk handed the tick while the call was still on
# (broker/desktickets.py); its line is written by the tick itself, for the
# call's page here (agentlib/planner.py `handle_desk_tickets`).
# `event`: an alert's ticket from the event bus (broker/eventtickets.py;
# docs/events.md), one per incident, built by the broker's code from the
# alert's allowlisted facts; its line is written by the tick itself, in the
# control repository (agentlib/planner.py `handle_event_tickets`).
SOURCES = ("author", "gate", "second", "schedule", "split", "desk", "call", "event")
MAX_SCHEDULE = 3         # a scheduled job's tickets per run on this path
MAX_SPLIT = 4            # the parts of one split (policy.yml `split.max_children` at most)
MIN_TITLE, MAX_TITLE = 8, 120
MAX_WHY = 1000
MAX_ACCEPTANCE = 500
MAX_SIZE = policies.MAX_SIZE
TITLE_AGREEMENT = 0.5    # the lead's title rule (lead/lead.py `titles_agree`)
ANY_REPO = "x"           # a placeholder repository for findings checked before the repository is known

_KIND = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_NAME = r"[A-Za-z0-9._-]{1,100}"
_REQUEST = re.compile(rf"\A<!-- agent-ghost-tickets repo=({_NAME}) issue=([0-9]{{1,9}}) pr=([0-9]{{1,9}}) run=([0-9]{{1,15}}) source=(author|gate|second|schedule|split|desk|call|event) -->\n")

TITLE = "Ghost tickets"
BODY = ("Tickets the ghosts filed, one comment per item, written by the tick when it decided the item (docs/tickets.md, \"Tickets from the "
        "ghosts\"): which run and work it came from, where it was filed, the outcome and the rule that decided. Written by the tick only. "
        "Do not edit.")
MONTHS = 6
_KEY = re.compile(r"ghost/[0-9]{1,15}/(?:author|gate|second|schedule|split|desk|call|event)/[1-9]")
_RULE = re.compile(r"^[a-z0-9._-]{1,60}$")
_LINE = re.compile(
    rf"\A<!-- agent-ghost-ticket key=(ghost/[0-9]{{1,15}}/(?:author|gate|second|schedule|split|desk|call|event)/[1-9]) repo=({_NAME}) issue=([0-9]{{1,9}}) "
    rf"outcome=(start|propose|never) rule=([a-z0-9._-]{{1,60}}) origin=({_NAME})#([0-9]{{1,9}}) depth=([0-9]{{1,2}}) run=([0-9]{{1,15}}) -->\n"
    r"```json\n(\{[^\n]{0,8000}\})\n```"
)
_BLOCK_KEYS = frozenset({"kind", "max_changed_lines", "paths", "size", "title", "source", "ghost", "role", "session", "where"})
# Who decides a proposal (agentlib/triage.py `LANES`), on its line since
# triage; a line from before has none.
# And what its run had read that no public page may hold (`READ`), when it
# had: its ticket then gets no public copy by itself, however late.
_BLOCK_OPTIONAL = frozenset({"lane", "read"})
READ = {"lab": "the run that filed it had read the lab (logs, state or numbers)",
        "company": "the run that filed it had read the company's records, documents, mail or another private repository",
        "unknown": "what the run that filed it had read isn't known"}
READ_RULE = "public.private-reading"
_LANES = ("queued", "lead", "coordinator", "owner")
_WHERE = ("github", "plane", "linear", "")
_GHOST = re.compile(r"^[a-z][a-z0-9_]{0,40}$|^$")
_SESSION = re.compile(r"^[A-Za-z0-9:._/#-]{0,200}$")
_EDIT_SLACK_SECONDS = 2
KEY_LINE = "Key: "                       # the footer's key line as it was written before docs/ticket-style.md
KEY_LINES = (ticketstyle.FOOTER, KEY_LINE)   # as it is written now, then as it was


# ---------------------------------------------------------- the proposals

def _item(entry, repo: str = "") -> tuple[dict | None, str]:
    """One ticket in the shared shape (agentlib/ticketshape.py), or (None,
    why). An optional field of another shape is left out of it."""
    made, why, _notes = ticketshape.check(entry, repo)
    return made, why


def _unique(items: list[dict]) -> list[dict]:
    out, seen = [], set()
    for entry in items:
        folded = " ".join(entry["title"].casefold().split())
        if folded not in seen:
            seen.add(folded)
            out.append(entry)
    return out


def parse_file(text: str, goal_ids=None) -> tuple[list[dict], list[str]]:
    """The author's `tickets.json`: a JSON list of at most MAX_AUTHOR
    tickets in the shared shape (agentlib/ticketshape.py). Returns (the
    items that pass, a note for each one that does not and for each
    optional field left out). Deterministic: nothing a model wrote is asked
    to judge another model's text here."""
    if not (text or "").strip():
        return [], []
    if len(text.encode("utf-8", "replace")) > MAX_FILE_BYTES:
        return [], [f"`{FILE}` is larger than {MAX_FILE_BYTES} bytes; no ticket is proposed"]
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return [], [f"`{FILE}` is not JSON; no ticket is proposed"]
    if not isinstance(data, list):
        return [], [f"`{FILE}` is not a list; no ticket is proposed"]
    items, problems = [], []
    for number, entry in enumerate(data, 1):
        if number > MAX_AUTHOR:
            problems.append(f"`{FILE}` lists {len(data)} items; only the first {MAX_AUTHOR} count")
            break
        made, why, notes = ticketshape.check(entry, "", goal_ids)
        if made is None:
            problems.append(f"item {number}: {why}")
        else:
            items.append(made)
            problems += [f"item {number}: {note}" for note in notes]
    kept = _unique(items)
    if len(kept) < len(items):
        problems.append("an item with the same title as an earlier one was left out")
    return kept, problems


def parse_findings(value, repo: str) -> list[dict] | None:
    """A reviewer's `out_of_scope` (agentlib/verdict.py): a list of at most
    MAX_REVIEWER findings in the shared shape without `repo` (they are for
    the repository under review). Findings of another shape are left out;
    None when the value is not a list at all."""
    if not isinstance(value, list):
        return None
    out = []
    for entry in value[:MAX_REVIEWER]:
        made, _why = _item(entry, repo)
        if made is not None:
            out.append(made)
    return _unique(out)


def findings_for(findings, repo: str) -> list[dict]:
    """A reviewer's findings (verdict.py's `out_of_scope`, which carry no
    repository) for the repository under review, held to their shape
    again; at most MAX_REVIEWER."""
    if not isinstance(findings, list):
        return []
    out = []
    for entry in findings[:MAX_REVIEWER]:
        made, _why = _item({k: v for k, v in entry.items() if k != "repo"}, repo) if isinstance(entry, dict) else (None, "")
        if made is not None:
            out.append(made)
    return _unique(out)


CONVENTIONS = "tracker.md"
MAX_CONVENTIONS_CHARS = 8000


def playbook(root: str | None = None) -> str:
    """What an author reads about filing tickets: the business-neutral
    playbook (prompts/tracker-playbook.md) and, when the control repository
    has one, the business's own conventions (tracker.md: its modules,
    labels, estimates, cycles; changed only by a pull request here). Both
    are this repository's own text, not a target's; '' when neither is
    there."""
    import os
    from .config import repo_root
    base = root or repo_root()
    parts = []
    for path in (os.path.join(base, "prompts", "tracker-playbook.md"), os.path.join(base, CONVENTIONS)):
        try:
            with open(path, encoding="utf-8") as handle:
                parts.append(handle.read()[:MAX_CONVENTIONS_CHARS].strip())
        except OSError:
            continue
    return ("\n\n" + "\n\n".join(parts) + "\n") if parts else ""


WORKFLOW_NOTE = " (a CI workflow change: agents may not edit workflows, so it is for a person)"


def workflow_change(entry: dict) -> bool:
    """Is this proposed ticket a CI workflow change: does it declare paths,
    every one of them a workflow? Agents may never make
    such a change (the checks refuse any commit that touches a workflow),
    so it is the one kind of ticket the finish job writes down even when
    the reviewer turned the change down, and the tick never starts it
    (any `.github/` path is always proposed: agentlib/policy.py)."""
    paths = entry.get("paths") or []
    return bool(paths) and all(controlpaths.workflow_file(path) for path in paths)


def receipt_title(entry: dict) -> str:
    """The line the receipt's "Proposed as tickets" shows for an item: its
    title, and for a CI workflow change a note that it is for a person."""
    return entry["title"] + (WORKFLOW_NOTE if workflow_change(entry) else "")


def reviewer_block(items: list[dict]) -> str:
    """The proposed tickets as the reviewer reads them (inside a tagged data
    block): numbered, every field on its own line."""
    out = []
    for number, entry in enumerate(items, 1):
        paths = ", ".join(entry["paths"]) or "none declared"
        out += [f"{number}. [{entry['kind']}] {entry['title']}",
                f"   repository: {entry['repo']}; expected size: {entry['size']} changed lines; evidence: {', '.join(entry['evidence'])}; may touch: {paths}",
                "   why: " + " ".join(entry["why"].split()),
                "   done when: " + " ".join(entry["acceptance"].split())]
        extra = [f"{key}: {', '.join(entry[key]) if isinstance(entry[key], list) else entry[key]}" for key in ticketshape.OPTIONAL
                 if key != "paths" and entry.get(key)]
        if extra:
            out.append("   " + "; ".join(extra))
    return "\n".join(out)


# ------------------------------------------------- the run's request line

def _escaped(data) -> str:
    # ASCII, with every character that could close the comment or make
    # markup written as an escape (as markers.decisions_comment).
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040").replace("--", "-\\u002d")


def request_comment(repo: str, issue: int, pr: int, run: int, source: str, items: list[dict]) -> str:
    if not re.fullmatch(_NAME, repo or "") or source not in SOURCES:
        raise ValueError("a ghost tickets line needs a repository name and a source")
    most = most_of(source)
    # Every required field, and the optional ones that are set.
    rows = [{k: entry[k] for k in ticketshape.FIELDS if k in ticketshape.REQUIRED or entry.get(k)} for entry in items[:most]]
    return f"<!-- agent-ghost-tickets repo={repo} issue={int(issue)} pr={int(pr)} run={int(run)} source={source} -->\n{_escaped({'items': rows})}"


def most_of(source: str) -> int:
    return {"author": MAX_AUTHOR, "schedule": MAX_SCHEDULE, "split": MAX_SPLIT, "desk": MAX_AUTHOR, "call": MAX_AUTHOR, "event": MAX_AUTHOR}.get(source, MAX_REVIEWER)


def request_entries(comments: list[dict], author: str) -> list[dict]:
    """Every request line written by `author`, oldest first: [{repo, issue,
    pr, run, source, at, items}]. Each item is held to its shape again;
    whether the run that wrote the line checks out is the caller's to ask.
    Missing acceptance is kept as blank for the planner's start decision."""
    out = []
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author or not entry.get("created_at"):
            continue
        body = str(entry.get("body") or "").replace("\r\n", "\n")
        match = _REQUEST.match(body)
        if not match:
            continue
        try:
            data = json.loads(body[match.end():].split("\n", 1)[0])
            at = markers.parse_time(entry["created_at"])
        except (ValueError, TypeError):
            continue
        rows = data.get("items") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            continue
        source = match.group(5)
        most = most_of(source)
        items = []
        for row in rows[:most]:
            made, _why, _notes = ticketshape.check(row, allow_empty_acceptance=True)
            items.append(made)
        out.append({"repo": match.group(1), "issue": int(match.group(2)), "pr": int(match.group(3)), "run": int(match.group(4)), "source": source,
                    "at": at, "items": items})
    out.sort(key=lambda e: e["at"])
    return out


# ------------------------------------------------------------- the ledger

def key(run: int, source: str, number: int) -> str:
    return f"ghost/{int(run)}/{source}/{int(number)}"


def request_id(made_key: str) -> str:
    """A 32-hex id for a key, where the lead's machinery wants a request's
    id (the work run's `lead_scope`)."""
    import hashlib
    return hashlib.sha256(f"ghost-ticket|{made_key}".encode()).hexdigest()[:32]


def intake_id(origin: tuple[str, int]) -> str:
    import hashlib
    return hashlib.sha256(f"ghost-origin|{origin[0]}#{int(origin[1])}".encode()).hexdigest()[:32]


def as_request(entry: dict, made_key: str, origin: tuple[str, int], business: str, decided_at: str) -> dict:
    """A ghost's ticket in the shape agentlib/policy.py decides a start
    request in, with provenance `ghost_filed`: so it is held to every line
    of policy.yml the lead's tickets are held to (kinds, paths, size,
    excluded repositories, checks, caps), and to nothing it may say."""
    return {"request_id": request_id(made_key), "business": business, "kind": entry["kind"], "repo": entry["repo"], "title": entry["title"],
            "body": entry["why"][:policies.MAX_BODY], "paths": list(entry["paths"]), "size": int(entry["size"]),
            "source": {"intake_id": intake_id(origin), "provenance": policies.SCHEDULE_FILED if "/schedule/" in made_key else policies.GHOST_FILED,
                       "quote": entry["why"][:policies.MAX_QUOTE]},
            "agreement": "agreed", "decided_at": decided_at}


def comment(made_key: str, repo: str, issue: int, outcome: str, rule: str, origin: tuple[str, int], depth: int, run: int, block: dict, note: str) -> str:
    """A whole ledger comment: the line, the block (nothing in it a model
    worded but the title, which is JSON-escaped), and words for people."""
    if (not _KEY.fullmatch(made_key or "") or not re.fullmatch(_NAME, repo or "") or outcome not in policies.OUTCOMES or not _RULE.match(rule or "")
            or not re.fullmatch(_NAME, origin[0] or "") or not 0 <= int(depth) <= 99 or not _BLOCK_KEYS <= set(block) <= _BLOCK_KEYS | _BLOCK_OPTIONAL
            or block.get("lane", "queued") not in _LANES or block.get("read", "lab") not in READ):
        raise ValueError("bad Ghost tickets ledger line")
    note = prompts.one_line(note, 300)
    return (f"<!-- agent-ghost-ticket key={made_key} repo={repo} issue={int(issue)} outcome={outcome} rule={rule} origin={origin[0]}#{int(origin[1])} "
            f"depth={int(depth)} run={int(run)} -->\n```json\n{_escaped(block)}\n```\n{note}")


def _block(text: str) -> dict | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or not _BLOCK_KEYS <= set(data) <= _BLOCK_KEYS | _BLOCK_OPTIONAL or data.get("lane", "queued") not in _LANES \
            or data.get("read", "lab") not in READ:
        return None
    paths, limit, size = data["paths"], data["max_changed_lines"], data["size"]
    if not isinstance(paths, list) or not all(policies.path_ok(path) for path in paths) or not isinstance(data["kind"], str) or not _KIND.match(data["kind"]):
        return None
    if any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in (limit, size)):
        return None
    if (not isinstance(data["title"], str) or len(data["title"]) > MAX_TITLE or data["source"] not in SOURCES or data["where"] not in _WHERE
            or not isinstance(data["ghost"], str) or not _GHOST.match(data["ghost"]) or not isinstance(data["role"], str) or not _GHOST.match(data["role"])
            or not isinstance(data["session"], str) or not _SESSION.match(data["session"])):
        return None
    return {**data, "paths": tuple(paths)}


def _edited(entry: dict) -> bool:
    created, updated = entry.get("created_at"), entry.get("updated_at")
    if not updated or updated == created:
        return False
    try:
        return (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS
    except (TypeError, ValueError):
        return True


# A proposal held back only by the switch or by a rate cap: decided again
# later (planner `redecide_held`), and replaced in the ledger, once, by that
# decision's line (a start: `switch-on.<rule>` or `queued.<rule>`; or
# `never, rule=stale`). A proposal for any other reason stays one.
HELD_RULES = ("autostart-off", "ghost.starts_per_day", "schedule.starts_per_day", "split.starts_per_day", "limit.starts_per_day", "limit.open_at_once",
              "limit.per_repo_at_once", "event.open_at_once")
HELD_PREFIXES = ("switch-on.", "queued.")
# Refused for a count alone, so nothing was filed (until 2026-12-21: 234 tickets in the seven days before). Each is
# decided once more, for the lead (planner `handle_ghost_tickets`), its rule then RECOVERED and that count, or the rule that keeps it from starting anyway.
DROPPED_RULES = tuple(f"{kin}.{cap}" for kin in ("ghost", "schedule", "split", "event") for cap in ("per_day", "per_origin"))
RECOVERED = "recovered."


def lines(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed line of the Ghost tickets ledger written by
    `author` and never edited, oldest first, each key once (the first):
    {key, repo, issue, outcome, rule, origin: (repo, issue), depth, run,
    at, block}. Whether the run that wrote a line checks out is the
    caller's to ask."""
    out, seen = [], set()
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author or _edited(entry):
            continue
        match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match:
            continue
        try:
            at = markers.parse_time(entry["created_at"])
        except (KeyError, TypeError, ValueError):
            continue
        block = _block(match.group(10))
        if block is None:
            continue
        out.append({"key": match.group(1), "repo": match.group(2), "issue": int(match.group(3)), "outcome": match.group(4), "rule": match.group(5),
                    "origin": (match.group(6), int(match.group(7))), "depth": int(match.group(8)), "run": int(match.group(9)), "at": at, "block": block})
    out.sort(key=lambda line: line["at"])
    kept, where = [], {}
    for line in out:
        if line["key"] not in seen:
            seen.add(line["key"])
            where[line["key"]] = len(kept)
            kept.append(line)
            continue
        # One exception to "the first line counts": a proposal held back only
        # by the switch or a rate cap (HELD_RULES) is replaced, once, by what
        # the tick decided for it later: a start or `never, rule=stale`.
        first = kept[where[line["key"]]]
        if first["outcome"] == "propose" and first["rule"] in HELD_RULES and "replaced" not in first and (
                (line["outcome"] == "start" and line["rule"].startswith(HELD_PREFIXES)) or (line["outcome"] == "never" and line["rule"] == "stale")):
            # `proposed`: what the proposal was from. The start is of the same one only when it is from there too.
            kept[where[line["key"]]] = dict(line, replaced=first["at"], proposed=first["origin"])
        # The other: one refused for a count alone is replaced, once, by what
        # the tick came to when it decided it again, whatever that was (GitHub
        # may refuse to file it, `cannot-file`): only recovery writes such a
        # line, and it never starts one.
        elif dropped(first) and line["outcome"] != "start":
            kept[where[line["key"]]] = dict(line, replaced=first["at"])
    return kept


def dropped(line: dict) -> bool:
    """Was this ticket refused for a count alone, and not yet decided again?"""
    return line["outcome"] == "never" and line["rule"] in DROPPED_RULES and "replaced" not in line


def trusted_start(gh, cfg, repo: str, issue: int, now=None, comments: list[dict] | None = None) -> dict | None:
    """The Ghost tickets ledger's `start` line for exactly this repository
    and issue that counts, or None: written by github-actions[bot], never
    edited, from a tick.yml run of this repository on its default branch,
    started by the schedule or a dispatch, alive when the line was written.
    The earliest such line (as leadtickets.trusted_start): its block is what
    the work run holds the change to. Raises GitHubError when the ledger or
    a run cannot be read: the caller refuses then."""
    from .github import ACTIONS_BOT
    if comments is None:
        comments = ledgerread.of_repo(gh, cfg, TITLE, repo, now, MONTHS)
    branch = None
    for line in lines(comments, ACTIONS_BOT):
        if line["outcome"] != "start" or line["repo"] != repo or line["issue"] != int(issue):
            continue
        if branch is None:
            branch = starts.own_branch(gh, cfg.org, cfg.control_repo)
        if starts.checked_run(gh, cfg.org, cfg.control_repo, line["run"],
                              gh.workflow_run(cfg.org, cfg.control_repo, line["run"]), (starts.TICK,), branch, at=line["at"]):
            return line
    return None


def bot_started(item: dict, events: list[dict], bot_login: str, ready_label: str) -> bool:
    """Is this an issue the bot opened for a ghost (its body has a key's
    line) whose start label, as it is on now, the bot applied? Such a label
    counts only with a `start` line in the Ghost tickets ledger; a work run
    that finds none refuses, it does not take the issue for one without
    bounds."""
    body = "\n" + str(item.get("body") or "").replace("\r\n", "\n")
    if (item.get("user") or {}).get("login") != bot_login or not re.search(r"\n(?:" + "|".join(map(re.escape, KEY_LINES)) + r")ghost/", body):
        return False
    current = None
    for event in sorted((e for e in events if e.get("created_at")), key=lambda e: e["created_at"]):
        if (event.get("label") or {}).get("name") != ready_label:
            continue
        current = None if event.get("event") == "unlabeled" else ((event.get("actor") or {}).get("login") or "") if event.get("event") == "labeled" else current
    return current == bot_login


# ------------------------------------------------------------ the ticket

def _words(title: str) -> set:
    return set(re.findall(r"[a-z0-9]+", (title or "").casefold()))


# broker/relay.py `lab_alert_title` (2026-12-22): "Fix <AlertName>: <workload> in <namespace>",
# "Fix <AlertName> in <namespace>". An alert's name is CamelCase (two capitals at least).
_LAB_ALARM_TITLE = re.compile(r"\s*Fix ([A-Z][A-Za-z0-9_:]*[A-Z][A-Za-z0-9_:]*)(: \S.*?)?( in [a-z0-9][a-z0-9.-]{0,62})?\s*")


def alert_of(title: str) -> str:
    """The alarm a ticket is about, from the title the broker gives it
    (broker/relay.py: "Fix KubeJobFailed: db-backup in gateway", or before
    2026-12-22 "Fix what the alert <name> points at", and ": <job>" after it
    for an alarm about one job: another job's, another workload's or another
    namespace's is another alarm), or ""."""
    found = re.fullmatch(r"\s*fix what the alert (.+?) points at(: \S+)?\s*", (title or "").casefold())
    if found:
        return found.group(1).strip() + (found.group(2) or "")
    found = _LAB_ALARM_TITLE.fullmatch(title or "")
    return "".join(part or "" for part in found.groups()).casefold() if found else ""


def titles_agree(one: str, other: str) -> bool:
    """Do two titles say the same thing? The lead's rule (#75): at least
    TITLE_AGREEMENT of all the words either has are in both, or one's words
    are all in the other's. A ghost's ticket whose title agrees with an
    open item's is a duplicate and is not filed. Two alarms' tickets say the
    same only when they name the same alarm: their titles differ in that one
    word, so by the rule of words every alarm was a duplicate of the first
    (61 of 63 were never filed from 2026-12-12 to 12-17, among them
    the one that said the lab's logs were being lost)."""
    alarms = alert_of(one), alert_of(other)
    if all(alarms):
        return alarms[0] == alarms[1]
    a, b = _words(one), _words(other)
    if not a or not b:
        return False
    return a <= b or b <= a or len(a & b) / len(a | b) >= TITLE_AGREEMENT


_MAY_EDIT = re.compile(re.escape(protected.OPT_IN), re.I)


def _plain(text: str, markup: bool = True) -> str:
    """As leadtickets._plain: no mentions, HTML comments, workflow commands
    or closing keywords; outside fenced code no `<` (only with `markup`: an
    issue's Markdown; a title and the tracker's plain text are escaped
    nowhere here, the broker escapes the text once); no `agent-may-edit:`
    line (it would not count in an issue the bot opened, agentlib/task.py)."""
    text = prompts.neutralise(str(text or "")).replace("\r\n", "\n").replace("\r", "\n")
    text = _MAY_EDIT.sub(lambda m: m.group(0)[:-1] + "\u200b:", text)
    if not markup:
        return text.replace("&lt;!--", "<\u200b!--")
    return "\n".join(line if kind in ("code", "drawn", "fence") else line.replace("<", "&lt;") for kind, line in protected.fenced(text))


def _line(text, limit: int) -> str:
    """Plain text on one line, capped: `_plain` without markup, and not
    neutralised a second time (that would undo its comment break)."""
    return " ".join(_plain(text, markup=False).split())[:limit]


def _one(text, limit: int = 300, markup: bool = True) -> str:
    return prompts.one_line(_plain(text, markup), limit).replace("`", "'")


def ticket_title(entry: dict) -> str:
    """The title as written: plain text in GitHub and every tracker, so never
    escaped (docs/ticket-style.md)."""
    return prompts.title_line(_plain(entry["title"], markup=False), MAX_TITLE)


def filed_by(who: dict) -> str:
    """`Builder · Max (coder), session <ref>` from the tick's own data: the
    callsign and role of the ghost on the session (or the reviewer's seat),
    never anything the run said about itself."""
    if who.get("source") == "schedule":
        return f"the scheduled job \"{_one(who.get('schedule') or 'a job', 80)}\"" + (f" ({_one(who['callsign'], 40)})" if who.get("callsign") else "")
    if who.get("source") == "split":
        return "the size check"
    seat = {"gate": "the gate reviewer", "second": "the second reviewer"}.get(who.get("source"), "")
    name = _one(who.get("callsign") or "", 40) or ghosts.unnamed(_SEAT_ROLES.get(who.get("source"), who.get("role")), "filed_by")
    role = _one(who.get("role") or "", 40)
    text = name + (f" ({role}{', ' + seat if seat else ''})" if role else (f" ({seat})" if seat else ""))
    if who.get("session"):
        text += f", session {_one(who['session'], 200)}"
    return text


def _origin_words(origin: dict) -> str:
    where = f"{_one(origin['repo'], 100)}#{int(origin['issue'])}"
    if origin.get("pr"):
        where += f", pull request #{int(origin['pr'])}"
    if origin.get("run_url"):
        where += f" ([run]({origin['run_url']}))"
    return where


def _decision(outcome: str, rule: str, ready_label: str = "") -> str:
    if outcome == "start":
        return f"starts by itself (rule {_one(rule, 60)})"
    return f"proposed (rule {_one(rule, 60)})" + (f"; label it {_one(ready_label, 50)} to hand it to a ghost" if ready_label else "")


def document(entry: dict, made_key: str, who: dict, origin: dict, decision: str = "", first: dict | None = None) -> dict:
    """The ticket as headed sections (agentlib/ticketstyle.py `document`,
    docs/ticket-style.md): the person-facing fields the ticket has, "Who
    raised it" from the tick's own data, the worker's details, the planner's
    decision, and the key. Plain text: each renderer escapes it once. The
    session, the run and the depth are in the Ghost tickets ledger, never in
    the text. `first`: a section on top, saying whose it is (agentlib/triage.py
    `lane_section`), fixed words."""
    doc = ticketstyle.document(entry, ticketstyle.who_raised(who, origin), made_key)
    if first:
        doc["sections"].insert(0, {"heading": first["heading"], "text": first["text"]})
    if decision:
        doc["details"].append({"label": "Decided", "text": decision})
    return doc


def _markdown_text(text: str) -> str:
    return "\n".join(_plain(line) for line in str(text).split("\n"))


def ticket_body(entry: dict, made_key: str, who: dict, origin: dict, depth: int, outcome: str, rule: str, ready_label: str,
                first: dict | None = None) -> tuple[str, str]:
    """(the issue's body, what in it could still hide text from a reader, or
    ''). The ticket's document (`document`) as Markdown: the person-facing
    sections, then the details, then the key on its own line under a rule
    (no HTML: the system's issues carry none). `depth` is the ledger's."""
    doc = document(entry, made_key, who, origin, _decision(outcome, rule, ready_label), first=first)
    body = ticketstyle.markdown(doc, _markdown_text, small=False)
    return body, tasks.hidden_text(ticket_title(entry), body, system_text=True)


def public_ticket_body(entry: dict, made_key: str, who: dict, outcome: str, rule: str) -> tuple[str, str]:
    """The issue's body in a public repository (docs/lead.md, "Public
    repositories"): the same document with nothing private in it. No
    session, no origin (it may be a private repository or a digest in the
    control repository), no run link, no optional fields (they are the
    company's tracker's): who raised it by name or job only. Only a start
    is ever filed there."""
    by = (f"The scheduled job \"{_one(who.get('schedule') or 'a job', 80)}\"" if who.get("source") == "schedule"
          else "The size check" if who.get("source") == "split"
          else (_one(who.get("callsign") or "", 40) or ghosts.unnamed(_SEAT_ROLES.get(who.get("source"), who.get("role")), "public ticket")))
    public = {**entry, **{k: v for k, v in ticketshape.normal().items() if k != "paths"}}
    doc = ticketstyle.document(public, f"{by}, one of this project's own automated jobs.", made_key)
    doc["details"].append({"label": "Decided", "text": _decision(outcome, rule)})
    body = ticketstyle.markdown(doc, _markdown_text, small=False)
    return body, tasks.hidden_text(ticket_title(entry), body, system_text=True)


def tracker_text(entry: dict, made_key: str, who: dict, origin: dict, depth: int, first: dict | None = None) -> str:
    """The item's text in the company's tracker as plain lines, for a
    broker that does not render documents yet: the same document, each
    heading on a line of its own; plain text the broker escapes once. `depth`
    is the ledger's."""
    return ticketstyle.plain(document(entry, made_key, who, origin, first=first), lambda text: _plain(text, markup=False))[:7900]


def from_label(repo: str, issue: int) -> str:
    """`from:<repo>#<issue>`, the label that ties a ghost's ticket to the
    work it came from; '' when it would be longer than GitHub's 50."""
    if int(issue) <= 0:
        return ""          # no piece of work to tie it to (an alert's ticket)
    label = f"from:{repo}#{int(issue)}"
    return label if len(label) <= 50 else ""


def has_key(item: dict, made_key: str) -> bool:
    """Is this issue the ticket an earlier tick filed for this key and then
    died before writing it down? Its body has the key's line, exactly (the
    footer as it is written now, `For the system: key ...`, or as it was)."""
    body = "\n" + str(item.get("body") or "").replace("\r\n", "\n") + "\n"
    return any(f"\n{line}{made_key}\n" in body for line in KEY_LINES)
