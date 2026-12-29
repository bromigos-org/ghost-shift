"""A founder's own coding agents as an outside lane (ticket 2267, control#2565;
docs/how-it-works.md, "Outside lanes").

A company names an outside lane in business.yml `writers.outside`: a tracker
label, or the people a ticket is assigned to, that sends a ticket to a
founder's own agents, which run on that founder's machine, never in the lab:

    writers:
      outside:
        nick:
          label: "outside:nick"
          assignees: [nick-gh]
          who: "Nick's own agents"

A ticket of the lane is not the ghosts' to start: it carries the lane's label
(or is assigned to one of its people) instead of the start label. The lane's
pull request claims it under the ghosts' own rule: a branch
`agent/issue-<N>` in the ticket's repository, into its default branch
(markers.issue_from_branch). The Board then shows the ticket with that pull
request's state (agentlib/feed.py): "Outside lane · Nick's own agents ·
pull request #12 open", or "· no pull request yet". The planner never starts,
reviews or merges anything here; the lane's people review and merge their
own pull request as any person does.

The planner sends a ticket to a lane by itself when the lane says which
(`send:` labels, title words or `agent-may-edit:` paths, as writers lanes
match; `to_send`): it puts the lane's label on an open ticket of none of
the lanes that does not carry the start label, once (a person who takes
the label off is not overruled). A ticket that carries both the lane's
label and the start label is never started by a ghost: the planner holds
it (`wait` kind `outside`) until a person takes one of the two off.

Reads: none unless a lane is named; then one list of open pull requests per
repository that has an open ticket of a lane (at most MAX_REPOS a tick),
taken from the open issues the planner listed anyway.

Standard library only.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

from . import markers

__all__ = ["OutsideLane", "OutsideError", "parse", "lane_of", "labelled", "sends", "to_send", "claim", "collect", "phrase", "MAX_REPOS",
           "MAX_TICKETS", "MAX_SENDS"]

# Repositories whose open pull requests are read for the lanes in one tick.
MAX_REPOS = 10
# Tickets of the lanes shown on the Board.
MAX_TICKETS = 40
MAX_LANES = 10
# Tickets the planner sends to a lane in one tick (`to_send`), and the most a
# lane's `send:` list may name of each kind.
MAX_SENDS = 5
MAX_SEND_ENTRIES = 20

_NAME = re.compile(r"[a-z][a-z0-9_-]{0,30}")
_LABEL = re.compile(r"[^\s,][^,\n]{0,48}[^\s,]|[^\s,]")
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")


class OutsideError(ValueError):
    pass


@dataclass(frozen=True)
class OutsideLane:
    name: str
    label: str
    assignees: tuple
    who: str
    # What the planner sends to it by itself (`send:`): labels, whole title
    # words, `agent-may-edit:` path patterns. All empty: only by hand.
    send_labels: tuple = ()
    send_words: tuple = ()
    send_paths: tuple = ()


def parse(raw, reserved=()) -> tuple:
    """business.yml `writers.outside` as lanes; OutsideError says what is
    wrong. `reserved`: the system's own labels, which no lane may take (a
    ticket with the start label is the ghosts')."""
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise OutsideError("`writers.outside` must be a mapping of lane names")
    if len(raw) > MAX_LANES:
        raise OutsideError(f"`writers.outside` names at most {MAX_LANES} lanes")
    lanes, labels, people = [], set(), set()
    for name, spec in raw.items():
        where = f"writers.outside.{name}"
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise OutsideError(f"`{where}`: a lane's name is lower-case letters, digits, - and _")
        if not isinstance(spec, dict):
            raise OutsideError(f"`{where}` must be a mapping")
        extra = sorted(set(spec) - {"label", "assignees", "who", "send"})
        if extra:
            raise OutsideError(f"unknown key(s) in {where}: {', '.join(extra)}")
        label = spec.get("label", "")
        assignees = spec.get("assignees", [])
        who = spec.get("who")
        if not isinstance(label, str) or (label and not _LABEL.fullmatch(label)):
            raise OutsideError(f"`{where}.label` is one label name of at most 50 characters")
        if not isinstance(assignees, list) or not all(isinstance(a, str) and _LOGIN.fullmatch(a) for a in assignees) or len(assignees) > 10:
            raise OutsideError(f"`{where}.assignees` is a list of at most 10 GitHub logins")
        if not label and not assignees:
            raise OutsideError(f"`{where}` needs a `label` or `assignees`: how a ticket is sent to it")
        if not isinstance(who, str) or not who.strip() or len(who) > 60 or "\n" in who:
            raise OutsideError(f"`{where}.who` names whose agents they are, in at most 60 characters (\"Nick's own agents\")")
        if label and label.lower() in {str(r).lower() for r in reserved}:
            raise OutsideError(f"`{where}.label` is one of the system's own labels; an outside lane needs a label of its own")
        if label and label.lower() in labels:
            raise OutsideError(f"`{where}.label` is another lane's label too")
        logins = {a.lower() for a in assignees}
        if logins & people:
            raise OutsideError(f"`{where}.assignees` names someone another lane names")
        send = _send(where, spec.get("send"))
        if any(send) and not label:
            raise OutsideError(f"`{where}.send` needs the lane's `label`: sending a ticket puts that label on it")
        labels.add(label.lower())
        people |= logins
        lanes.append(OutsideLane(name=name, label=label, assignees=tuple(assignees), who=who.strip(), send_labels=send[0], send_words=send[1],
                                 send_paths=send[2]))
    return tuple(lanes)


def _send(where: str, raw) -> tuple:
    """A lane's `send:` as (labels, words, paths), each lower-cased but the
    paths; OutsideError says what is wrong."""
    if raw is None:
        return (), (), ()
    if not isinstance(raw, dict):
        raise OutsideError(f"`{where}.send` must be a mapping of labels, words and paths")
    extra = sorted(set(raw) - {"labels", "words", "paths"})
    if extra:
        raise OutsideError(f"unknown key(s) in {where}.send: {', '.join(extra)}")
    out = []
    for key, pattern in (("labels", _LABEL), ("words", re.compile(r"[a-z0-9][a-z0-9 _-]{0,39}")), ("paths", re.compile(r"[^\s,]{1,120}"))):
        values = raw.get(key, [])
        if not isinstance(values, list) or len(values) > MAX_SEND_ENTRIES or not all(isinstance(v, str) and pattern.fullmatch(v) for v in values):
            raise OutsideError(f"`{where}.send.{key}` is a list of at most {MAX_SEND_ENTRIES} {key[:-1]}s")
        out.append(tuple(v if key == "paths" else v.lower() for v in values))
    return tuple(out)


def _names(values, key: str) -> set:
    return {str(v.get(key) if isinstance(v, dict) else v or "").lower() for v in values or ()}


def lane_of(lanes, issue: dict):
    """The outside lane an open issue is sent to, or None: the first lane
    whose label it carries, else the first one of whose people it is
    assigned to."""
    labels = _names(issue.get("labels"), "name")
    for lane in lanes or ():
        if lane.label and lane.label.lower() in labels:
            return lane
    people = _names(issue.get("assignees"), "login")
    for lane in lanes or ():
        if people & {a.lower() for a in lane.assignees}:
            return lane
    return None


def labelled(lanes, issue: dict):
    """The outside lane whose own label the issue carries, or None (being
    assigned to a lane's people is not enough: only the label refuses a
    ghost's start)."""
    labels = _names(issue.get("labels"), "name")
    return next((lane for lane in lanes or () if lane.label and lane.label.lower() in labels), None)


def _may_edit(issue: dict) -> list:
    return [p.strip("`'\"") for line in re.findall(r"(?im)^\s*agent-may-edit:\s*(.+)$", str(issue.get("body") or ""))
            for p in re.split(r"[\s,]+", line.strip()) if p.strip("`'\"")]


def sends(lane: OutsideLane, issue: dict) -> str:
    """Why the lane's `send:` takes this issue, in words, or ''. As writers
    lanes match: a label it names, a whole word of the title, or an
    `agent-may-edit:` path one of its patterns matches."""
    labels = _names(issue.get("labels"), "name")
    hit = next((label for label in lane.send_labels if label in labels), "")
    if hit:
        return f"it carries `{hit}`"
    title = str(issue.get("title") or "").lower()
    hit = next((word for word in lane.send_words if re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", title)), "")
    if hit:
        return f"its title says \"{hit}\""
    paths = _may_edit(issue)
    hit = next((path for path in paths for pattern in lane.send_paths
                if fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path.rstrip("/") + "/x", pattern)), "")
    return f"it may edit `{hit}`" if hit else ""


def to_send(lanes, issue: dict, held_labels=()) -> tuple:
    """(the lane the planner sends this open issue to, why), or (None, '').
    Never one already in a lane (by label or person), nor one that carries
    one of `held_labels` (the start label, a run's label: a ghost's)."""
    if not lanes or "pull_request" in issue or lane_of(lanes, issue) is not None:
        return None, ""
    labels = _names(issue.get("labels"), "name")
    if labels & {str(h).lower() for h in held_labels if h}:
        return None, ""
    for lane in lanes:
        why = sends(lane, issue) if lane.label else ""
        if why:
            return lane, why
    return None, ""


def claim(pull: dict, default_branch: str) -> int | None:
    """The issue an open pull request claims under the ghosts' rule (a branch
    `agent/issue-<N>` in the same repository, into the default branch), or
    None."""
    head, base = pull.get("head") or {}, pull.get("base") or {}
    issue = markers.issue_from_branch(str(head.get("ref") or ""))
    if issue is None or base.get("ref") != default_branch:
        return None
    if (head.get("repo") or {}).get("full_name") != (base.get("repo") or {}).get("full_name"):
        return None
    return issue


def phrase(entry: dict) -> str:
    """What the Board says of one ticket of a lane."""
    pr = entry.get("pr")
    state = ("draft pull request #{pr}" if entry.get("pr_state") == "draft" else "pull request #{pr} open").format(pr=pr) if pr else "no pull request yet"
    return f"Outside lane · {entry['who']} · {state}"


def collect(lanes, gh, org: str, open_issues: dict, branches: dict, warnings: list, start_label: str = "") -> list:
    """The open tickets of the lanes, each with the pull request that claims
    it: [{repo, issue, title, lane, who, pr, pr_state (open, draft or None),
    both (it also carries the start label)}]. `open_issues`: the planner's
    {repo: {number: issue}}; `branches`: {repo: default branch}."""
    if not lanes:
        return []
    from .github import GitHubError

    tickets = []
    for repo in sorted(open_issues):
        if repo not in branches:
            continue
        for number in sorted(open_issues[repo]):
            issue = open_issues[repo][number]
            lane = lane_of(lanes, issue)
            if lane is not None:
                tickets.append({"repo": repo, "issue": number, "title": str(issue.get("title") or "")[:300], "lane": lane.name, "who": lane.who,
                                "pr": None, "pr_state": None, "both": bool(start_label) and start_label.lower() in _names(issue.get("labels"), "name")})
    if len(tickets) > MAX_TICKETS:
        warnings.append(f"{len(tickets)} open tickets are in outside lanes; the Board shows the first {MAX_TICKETS}")
        tickets = tickets[:MAX_TICKETS]
    repos = sorted({t["repo"] for t in tickets})
    if len(repos) > MAX_REPOS:
        warnings.append(f"outside lanes: pull requests were looked up in {MAX_REPOS} of {len(repos)} repositories")
    for repo in repos[:MAX_REPOS]:
        try:
            pulls = gh.open_pulls(org, repo)
        except GitHubError as error:
            warnings.append(f"{repo}: its open pull requests could not be read ({error.status}); outside lanes' tickets show no pull request")
            continue
        claimed = {}
        for pull in pulls or []:
            issue = claim(pull, branches[repo])
            if issue is not None and isinstance(pull.get("number"), int):
                claimed.setdefault(issue, pull)
        for ticket in tickets:
            pull = claimed.get(ticket["issue"]) if ticket["repo"] == repo else None
            if pull is not None:
                ticket["pr"], ticket["pr_state"] = pull["number"], "draft" if pull.get("draft") else "open"
    return tickets
