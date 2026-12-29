"""The lab PRs, as the bus last saw them (control#2863, F4; docs/how-it-works.md,
"Approved work through the lab").

An approved change handed to the lab forge (label `agent-lab-pr`) has a lab
PR there before it has a pull request on GitHub: the account broker opens it
as the writer ghost and approves it as the reviewer ghost, and the lab merge
queue ships it. The forge's webhook puts each of its events on the bus
(broker/forgehooks.py), and the tick's fetch step reads them back
(`POST /v1/sessions/bus/lab-pulls`; scripts/plan_answers.py `fetch`, the
`lab_pulls` part of `plan-bus-in.json`). This folds them into one line per
ticket, so the Plan can say where a change in the lab stands, and the
ticket's tracker item can carry its "Lab PR" link, with no read of the forge
or of GitHub.

Only what the bus kept: numbers, a branch of the engine's own, a state, a
short commit, a Plane item's key. Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["fold", "load", "url", "words", "stage", "current", "WORK_SUFFIX"]

# The working copies' owner on the forge (broker/forgetokens.py WORK_SUFFIX).
WORK_SUFFIX = "-work"
_BRANCH_RE = re.compile(r"agent/issue-([1-9][0-9]{0,8})")
_REPO_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_][A-Za-z0-9_.-]{0,99})")
# The forge's web address as config.FORGE_WEB_RE takes it (`sessions.forge.web`).
_WEB_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")
REVIEWS = {"review.approved": "approved", "review.rejected": "sent back"}
# Where a lab PR stands, as one word for a tracker update's key.
STAGES = {"merged": "landed", "closed": "closed"}


def fold(events) -> dict:
    """{(repository name, issue): {"number", "state", "review", "at", "opened_at", "sha", "item", "owner", "turn"}}
    from the bus's lab PR events, oldest first: the newest lab PR of each
    ticket's branch, its newest state and its review at its newest commit (an
    event at another commit takes an earlier review away, as the lane does;
    only a ghost's or the engine's review counts, and the words never say
    whose: the lane decides on the forge's own approval). `turn` counts the changes of its stage, so a stage it
    comes back to is a new one for its tracker item. Only a lab PR
    whose opening is among the events: of one opened before the read's
    window began, a review or a close could be missing, so nothing is said."""
    out: dict = {}
    # (repository, lab PR number) -> its ticket, from its opening: a later event of the same lab PR is
    # matched by its number, whatever branch it names (the store leaves a branch it does not know out).
    tickets: dict = {}
    for event in events if isinstance(events, list) else ():
        if not isinstance(event, dict):
            continue
        repo, branch, number = str(event.get("repo") or ""), str(event.get("branch") or ""), event.get("number")
        found, named = _BRANCH_RE.fullmatch(branch), _REPO_RE.fullmatch(repo)
        if not named or not isinstance(number, int) or isinstance(number, bool) or number < 1:
            continue
        kind = str(event.get("type") or "")
        key = (named.group(2), int(found.group(1))) if found and kind == "pull_request.opened" else tickets.get((repo, number))
        if key is None:
            continue
        line = out.get(key)
        if line is None or number > line["number"]:
            # Only the engine's lab PR: the account broker opens it as the writer ghost (a person's
            # pull request on the same branch is none of the lane's, broker/forgetokens.py).
            if kind != "pull_request.opened" or event.get("sender") not in ("ghost", "engine"):
                continue
            line = out[key] = {"number": number, "state": "open", "review": "", "at": "", "sha": "", "item": "", "owner": named.group(1),
                               "turn": 0, "opened_at": str(event.get("at") or ""), "review_sha": ""}
            tickets[(repo, number)] = key
        elif number < line["number"]:
            continue
        was = stage(line)
        sha = event.get("sha") if isinstance(event.get("sha"), str) else ""
        if kind == "pull_request.synchronized" or (sha and line["review"] and sha != line["review_sha"]):
            line["review"] = ""
        # The webhook names no reviewed commit (Forgejo 15 sends `commit_id` empty), so a review
        # holds at the head it was delivered at, and only while every later event is at that head.
        if kind in REVIEWS and event.get("sender") in ("ghost", "engine"):
            # A decision that names no commit cannot stand, and it still overrides an earlier one.
            line["review"], line["review_sha"] = (REVIEWS[kind], sha) if sha else ("", "")
        if event.get("state") in ("open", "closed", "merged"):
            line["state"] = event["state"]
        for name in ("at", "sha", "item"):
            if isinstance(event.get(name), str) and event[name]:
                line[name] = event[name]
        line["turn"] += stage(line) != was
    return out


def whole(document) -> bool:
    """Was the fetch step's `lab_pulls` part read to its end?"""
    part = document.get("lab_pulls") if isinstance(document, dict) else None
    return isinstance(part, dict) and part.get("complete") is True and isinstance(part.get("events"), list)


def load(document) -> dict:
    """The fetch step's `lab_pulls` part, folded; {} when it is missing or
    was not read to its end (then nothing is said rather than something
    half-known)."""
    return fold(document["lab_pulls"]["events"]) if whole(document) else {}


def url(web: str, line: dict, repo_name: str) -> str:
    """The lab PR's page on the forge, or '' without the forge's web address."""
    if not isinstance(web, str) or not _WEB_RE.fullmatch(web.rstrip("/")):
        return ""
    return f"{web.rstrip('/')}/{line['owner']}{WORK_SUFFIX}/{repo_name}/pulls/{line['number']}"


def current(line, since: str = "") -> dict | None:
    """The line, when it says something about the ticket's change in the lab
    now: never a lab PR closed without landing (the lane took that one out;
    a new approval opens a new one), nor one opened before `since` (an ISO
    time: when the ticket's lab label last went on)."""
    if not isinstance(line, dict) or line.get("state") == "closed":
        return None
    if since and line.get("opened_at") and line["opened_at"] < since:
        return None
    return line


def stage(line: dict) -> str:
    """One word for where it stands: landed, closed, approved, sentback or open."""
    return STAGES.get(line.get("state")) or {"approved": "approved", "sent back": "sentback"}.get(line.get("review"), "open")


def words(line: dict) -> str:
    """Where the lab PR stands, in plain words."""
    state = {"merged": "landed", "closed": "closed without landing"}.get(line.get("state"), "open")
    review = f", {line['review']} in review" if line.get("review") else ""
    return f"lab PR #{line['number']} is {state}{review}"
