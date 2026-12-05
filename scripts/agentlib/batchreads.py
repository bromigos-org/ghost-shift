"""The planner's per-issue reads, answered from one GraphQL query per
repository (docs/how-it-works.md, "What Plan cost").

For every open issue that carries the start label, the planner reads its
label events (`issue_events`: who put the label on, and when, decides
whether and when it starts) and the pull requests from its branch
(`pulls_for_branch`: one open, or one merged or closed since the label,
holds it). One REST call each, per issue, per tick: most of the Plan's
`handle_issue` phase.

`Batched` wraps the GitHub client for the planner. It sees each
repository's open items as the planner lists them (`open_items`), and the
first time the planner asks for one of those reads in a repository, it asks
GitHub once, with GraphQL, for the events and branch pull requests of every
open item there that the planner may read them for
(agentlib/github.py `issue_reads`). Then it answers each read from that
answer, shaped as REST gives the fields the planner reads, in REST's order;
what the query could not answer whole, and anything else, goes to GitHub as
before. One answer per item for the whole Plan: the planner reads some
issues' events twice in one tick (a stale working label, a proof label at
the start), and both reads see the same events. The planner writes nothing
while it plans, so only a person acting in those seconds could have made
the two differ.

No decision changes: the planner's code is the same, and it is given the
same values (tests/test_batched_reads.py runs every planner test through
this).
"""

from __future__ import annotations

import copy

from . import markers

__all__ = ["Batched", "PROOF_LABEL", "CREATE_LABEL"]

# The labels whose events the planner reads besides the start and working
# labels (agentlib/planner.py PROOF_LABEL and CREATE_LABEL).
PROOF_LABEL = "proof:any"
CREATE_LABEL = "agent-may-create"


def _explains(events: list, labels: set) -> bool:
    """Do these events account for exactly these labels? The last labelled or
    unlabelled event of each label says whether it is on, and a label on
    with no event at all is not accounted for."""
    last: dict = {}
    for event in sorted((e for e in events if e.get("event") in ("labeled", "unlabeled") and e.get("created_at")), key=lambda e: e["created_at"]):
        name = (event.get("label") or {}).get("name")
        if name:
            last[name] = event["event"] == "labeled"
    if labels - set(last):
        return False
    return all(on == (name in labels) for name, on in last.items())


class Batched:
    def __init__(self, gh, org: str, labels: dict):
        """`labels`: the business's label names by key (config `label`)."""
        self._gh, self._org = gh, org
        self._ready, self._working = labels["ready"], labels["working"]
        self._open: dict[str, list] = {}
        self._loaded: set = set()
        self._events: dict = {}
        self._pulls: dict = {}
        # Reads answered from the batch, for the step's log.
        self.answered = 0

    def __getattr__(self, name):
        return getattr(self._gh, name)

    def open_items(self, owner, repo):
        items = self._gh.open_items(owner, repo)
        self._open[repo] = items
        return items

    def wanted(self, repo: str) -> tuple[list, list]:
        """The items of `repo` whose events the planner may read (the start,
        working, proof or create label on), and the branches of those that
        are issues with the start label."""
        numbers, branches = [], []
        for item in self._open.get(repo) or []:
            labels = {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}
            if not isinstance(item.get("number"), int) or not labels & {self._ready, self._working, PROOF_LABEL, CREATE_LABEL}:
                continue
            numbers.append(item["number"])
            if "pull_request" not in item and self._ready in labels:
                branches.append(markers.branch_for(item["number"]))
        return numbers, branches

    def _load(self, owner, repo) -> None:
        if repo in self._loaded:
            return
        self._loaded.add(repo)
        numbers, branches = self.wanted(repo)
        if not numbers and not branches:
            return
        try:
            found = self._gh.issue_reads(owner, repo, numbers, branches)
        except Exception:  # noqa: BLE001 - every read goes to GitHub as before
            return
        labels_of = {item["number"]: {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}
                     for item in self._open.get(repo) or [] if isinstance(item.get("number"), int)}
        for number, events in (found.get("events") or {}).items():
            # The batch's events must explain the item's labels as the
            # listing has them, both ways, or REST is asked: every label on
            # the item has a labelled event, and every label the events last
            # put on (or took off) is on (or off) now. GitHub answered some
            # items' timelines stale in a query of 35, with no error, and
            # whole when asked alone or a few at a time (2 Dec 2026): empty
            # for the newest (the related change, #996-#998, #1026, #1039, "applied by
            # an unknown account"), missing the latest label change for older
            # ones (the related change, #933, #888, #722, ... "events have not caught
            # up", for hours).
            if not _explains(events, labels_of.get(number, set())):
                continue
            self._events[(repo, number)] = events
        for branch, pulls in (found.get("pulls") or {}).items():
            self._pulls[(repo, branch)] = pulls

    def issue_events(self, owner, repo, number):
        if owner == self._org and repo in self._open:
            self._load(owner, repo)
            found = self._events.get((repo, number))
            if found is not None:
                self.answered += 1
                return copy.deepcopy(found)
        return self._gh.issue_events(owner, repo, number)

    def pulls_for_branch(self, owner, repo, branch, state="all"):
        if owner == self._org and repo in self._open and state == "all":
            self._load(owner, repo)
            found = self._pulls.get((repo, branch))
            if found is not None:
                self.answered += 1
                return copy.deepcopy(found)
        return self._gh.pulls_for_branch(owner, repo, branch, state=state)
