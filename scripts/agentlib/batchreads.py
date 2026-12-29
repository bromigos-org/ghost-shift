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

Who wrote and edited a ticket (`issue_trust`, `issue_edits`; 222 of a round's
361 GraphQL queries on 2026-12-23) comes from a batch too, of the tickets the
round before asked it of (`memory`). Those answers decide whom Plan trusts, so
they are used only for the very text they were asked about: the batch is asked
after this round's list of the repository, brings the title and body it speaks
of, and counts for a ticket only when they are the listed ones. Once the code
reads that text again, its batch answer is dropped and it is asked alone, as is
every ticket the batch left out: no answer is never "nobody edited it".

No decision changes: the planner's code is the same, and it is given the
same values (tests/test_batched_reads.py runs every planner test through
this).

`OnForge` is the same for the repositories on the lab forge. `Batched` wraps
GitHub's client, and the client that asks each repository where it lives
(agentlib/homes.py) stands in front of it, so nothing batched a repository
that moved: on 2026-12-28, the first round with agents' 308 tickets there,
their histories were asked one after the other and the Plan took 882 s of
its 900.
"""

from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor

from . import markers, pullkeys
from .forgeread import ForgeError
from .forgetickets import AT_ONCE
from .github import GitHubError

__all__ = ["Batched", "OnForge", "PROOF_LABEL", "CREATE_LABEL"]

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
        self._who: dict = {}            # (repo, number) -> what `who_wrote_many` said of it, until its text is read again
        self._asked_who: set = set()
        # Reads answered from the batch, for the step's log.
        self.answered = 0
        # The incremental Plan's memory (agentlib/incremental.py `Objects`),
        # when the tick keeps one: how many label and title events the tick
        # before read of an issue whose updated_at did not move. GitHub only
        # adds those, so a batch answer with fewer is behind (control#4334)
        # and REST is asked.
        self.memory = None

    def __getattr__(self, name):
        return getattr(self._gh, name)

    def open_items(self, owner, repo):
        items = self._gh.open_items(owner, repo)
        self._open[repo] = items
        self._read_again(owner, repo, items)
        return items

    # ------------------------------------------------------------ who wrote and edited a ticket

    def _read_again(self, owner, repo, items) -> None:
        """The code has these tickets' texts afresh: what the batch said counts on only where it spoke of the very same one,
        title, text and `updated_at` (GitHub moves that with every edit). Each was dropped until 2026-12-23: 65 of the 112
        tickets a round had in its batches were read again unchanged, and who wrote them was asked of each alone."""
        for item in items if isinstance(items, list) and owner == self._org else ():
            key = (repo, item.get("number") if isinstance(item, dict) else None)
            said = self._who.get(key)
            if said is not None and not (said["title"] == item.get("title") and said["body"] == (item.get("body") or "") and said["updated_at"] == item.get("updated_at")):
                del self._who[key]

    def issue(self, owner, repo, number):
        try:
            item = self._gh.issue(owner, repo, number)
        except BaseException:
            self._read_again(owner, repo, [{"number": int(number)}])
            raise
        self._read_again(owner, repo, [{**(item if isinstance(item, dict) else {}), "number": int(number)}])
        return item

    def issues(self, owner, repo, *args, **kwargs):
        items = self._gh.issues(owner, repo, *args, **kwargs)
        self._read_again(owner, repo, items)
        return items

    def comments(self, owner, repo, number, *args, **kwargs):
        """When they aren't, word for word, those the batch spoke of, who edited the ticket's comments is asked afresh too."""
        found = self._gh.comments(owner, repo, number, *args, **kwargs)
        held = (self._who.get((repo, number)) or {}).get("issue_trust") if owner == self._org else None
        if held is not None:
            said, now = {c["id"]: c["body"] for c in held["comments"]}, {c.get("id"): c.get("body") or "" for c in found}
            if any(said.get(which) != body for which, body in now.items()) or (not args and not kwargs and len(said) != len(now)):
                del self._who[(repo, number)]["issue_trust"]
        return found

    def _ask_who(self, owner, repo) -> None:
        """Once a repository, at the first such read there: the open tickets the round before asked it of."""
        if repo in self._asked_who:
            return
        self._asked_who.add(repo)
        before = getattr(self.memory, "old", None)
        listed = {item["number"]: item for item in self._open.get(repo) or [] if isinstance(item.get("number"), int) and "pull_request" not in item}
        asks: dict = {}
        for number in listed if isinstance(before, dict) else ():
            reads = (before.get((repo, number)) or {}).get("reads") or {}
            if "issue_trust" in reads or "issue_edits" in reads:
                asks[number] = "issue_trust" in reads
        if len(asks) < 2:
            return
        try:
            found = self._gh.who_wrote_many(owner, repo, asks)
        except Exception:  # noqa: BLE001 - each is asked alone, as before
            return
        for number, said in found.items():
            item = listed.get(number) or {}
            if said["title"] == item.get("title") and said["body"] == (item.get("body") or "") and said["updated_at"] >= str(item.get("updated_at") or "~"):
                self._who[(repo, number)] = said

    def _who_wrote(self, kind, owner, repo, number):
        if owner == self._org and repo in self._open:
            self._ask_who(owner, repo)
            found = (self._who.get((repo, number)) or {}).get(kind)
            if found is not None:
                self.answered += 1
                return copy.deepcopy(found)
        return getattr(self._gh, kind)(owner, repo, number)

    def issue_trust(self, owner, repo, number):
        return self._who_wrote("issue_trust", owner, repo, number)

    def issue_edits(self, owner, repo, number):
        return self._who_wrote("issue_edits", owner, repo, number)

    # ------------------------------------------------------------ events and pull requests

    def wanted(self, repo: str) -> tuple[list, list]:
        """The items of `repo` whose events the planner may read (the start,
        working, proof or create label on), and the branches of those that
        are issues with the start or working label (the working ones for the
        reviewer's scope, planner `verdict_scope`)."""
        numbers, branches = [], []
        for item in self._open.get(repo) or []:
            labels = {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}
            if not isinstance(item.get("number"), int) or not labels & {self._ready, self._working, PROOF_LABEL, CREATE_LABEL}:
                continue
            numbers.append(item["number"])
            if "pull_request" not in item and labels & {self._ready, self._working}:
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
            # for the newest (control#989, #996-#998, #1026, #1039, "applied by
            # an unknown account"), missing the latest label change for older
            # ones (control#965, #933, #888, #722, ... "events have not caught
            # up", for hours). Most of it was GitHub's cut at 310 events a
            # query (agentlib/github.py EVENTS_MOST, 2026-12-23).
            if not _explains(events, labels_of.get(number, set())):
                continue
            self._events[(repo, number)] = events
        for branch, pulls in (found.get("pulls") or {}).items():
            self._pulls[(repo, branch)] = pulls

    def issue_events(self, owner, repo, number):
        if owner == self._org and repo in self._open:
            self._load(owner, repo)
            found = self._events.get((repo, number))
            if found is not None and self._behind(repo, number, found):
                # Every later read of it this tick goes to REST too, so the
                # planner's reads of one issue agree.
                del self._events[(repo, number)]
                found = None
            if found is not None:
                self.answered += 1
                return copy.deepcopy(found)
        return self._gh.issue_events(owner, repo, number)

    def _behind(self, repo, number, events) -> bool:
        """Does the batch give fewer events than the tick before read of this
        issue, with its updated_at the same? GitHub answered some timelines
        of a batch hours behind (2 and 14 December 2026); one that misses
        only events that change no label now (a rename, a label put on and
        taken off) still explains the labels (`_explains`). REST answers it
        whole. When the memory cannot be read, the batch answers as before
        and the log says so; once the count shows the batch behind, REST is
        asked whatever the noting of it does."""
        if self.memory is None:
            return False
        try:
            floor = self.memory.events_floor(repo, number)
        except Exception as error:  # noqa: BLE001 - said, and the batch answers as without memory
            print(f"::warning::The incremental Plan's memory of {repo}#{number} could not be read "
                  f"({type(error).__name__}: {error}); its label events come from the batch.")
            return False
        if not isinstance(floor, int) or len(events) >= floor:
            return False
        try:
            self.memory.note_behind(repo, number)
        except Exception as error:  # noqa: BLE001 - said; REST is still asked
            print(f"::warning::{repo}#{number}'s batch answer was behind the tick before's and is read from REST, "
                  f"but noting it failed ({type(error).__name__}: {error}).")
        return True

    def pulls_for_branch(self, owner, repo, branch, state="all"):
        if owner == self._org and repo in self._open and state == "all":
            self._load(owner, repo)
            found = self._pulls.get((repo, branch))
            if found is not None:
                self.answered += 1
                return copy.deepcopy(found)
        return self._gh.pulls_for_branch(owner, repo, branch, state=state)


class OnForge(Batched):
    """In front of the client by home, for the repositories on the lab forge alone; every other read passes through it.

    The list of the open tickets already read the history of each one that `wanted` names (agentlib/forgetickets.py
    `issue_reads`), so those cost no request. Comments asked for many tickets are read AT_ONCE side by side, and one
    ticket's whole comments once a round.

    Before a ticket's first start the planner asks who edited it, and of one that somebody else wrote whether its text
    was on record when its label went on (`seen_at`): four requests, one after the other. It goes through the tickets in
    the list's order, so the first such question asks the same of the next AHEAD that may start, side by side. As on
    GitHub an edit answer counts only for the very text the list gave; and whatever failed or fits not exactly is asked
    alone, when its turn comes, so an error is raised where it always was."""
    AHEAD = 12

    def __init__(self, gh, org: str, labels: dict):
        super().__init__(gh, org, labels)
        self._said: dict = {}           # (repo, number) -> the ticket's comments, all of them
        self._tried: set = set()        # (question, repo, number) asked ahead
        self._seen: dict = {}           # (repo, number) -> (who, at, the text it was listed with, `seen_at`)

    def _there(self, owner, repo, number=pullkeys.FIRST) -> bool:
        """Is it read from the forge? A control repository's records stay at GitHub, with GitHub's numbers. One whose home
        can't be told passes through, and the client by home says why."""
        try:
            return owner == self._org and type(number) is int and number >= pullkeys.FIRST and self._gh.lives_on_forge(repo)
        except ForgeError:
            return False

    def open_items(self, owner, repo):
        if self._there(owner, repo):
            return super().open_items(owner, repo)
        return self._gh.open_items(owner, repo)

    @staticmethod
    def _text(item: dict) -> tuple:
        return item.get("title"), item.get("body") or "", item.get("updated_at")

    def _read_again(self, owner, repo, items) -> None:
        super()._read_again(owner, repo, items)
        for item in items if isinstance(items, list) and owner == self._org else ():
            key = (repo, item.get("number") if isinstance(item, dict) else None)
            if key in self._seen and self._seen[key][2] != self._text(item):
                del self._seen[key]

    def comments(self, owner, repo, number, *args, **kwargs):
        if args or kwargs or not self._there(owner, repo, number):
            return self._gh.comments(owner, repo, number, *args, **kwargs)
        if (repo, number) not in self._said:
            self._said[(repo, number)] = self._gh.comments(owner, repo, number)
        else:
            self.answered += 1
        return copy.deepcopy(self._said[(repo, number)])

    def comments_many(self, owner, wanted):
        """One that can't be read is left out, and the caller asks `comments` for it, which says why. The forge's come first:
        when GitHub refuses its part, they are held for the caller that then asks one by one."""
        wanted = list(dict.fromkeys(wanted))
        there = [key for key in wanted if self._there(owner, *key)]
        ask = [key for key in there if key not in self._said]
        found = self._beside(lambda key: self._gh.comments(owner, *key), ask)
        self._said.update({key: said for key, said in zip(ask, found) if said is not None})

        out = {key: copy.deepcopy(self._said[key]) for key in there if key in self._said}
        ours = set(there)
        others = [key for key in wanted if key not in ours]
        return out | (dict(self._gh.comments_many(owner, others)) if others else {})

    @staticmethod
    def _beside(read, asked: list) -> list:
        """`read` of each, AT_ONCE side by side; None for one that failed. The caller waits for them all."""
        def one(what):
            try:
                return read(what)
            except GitHubError:         # the forge's own too
                return None
        pool = ThreadPoolExecutor(AT_ONCE)
        try:
            return list(pool.map(one, asked))
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _next(self, question: str, owner, repo, number, alike=lambda _item, _first: True) -> list:
        """The listed ticket `number` and the AHEAD - 1 after it that may start too and were not asked this yet; [] when it
        was, or is none of those."""
        if owner != self._org or (question, repo, number) in self._tried:
            return []
        waits = [item for item in self._open.get(repo) or [] if "pull_request" not in item
                 and {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []} & {self._ready, self._working} == {self._ready}]
        at = next((n for n, item in enumerate(waits) if item.get("number") == number), None)
        some = [] if at is None else [item for item in waits[at:] if (question, repo, item["number"]) not in self._tried and alike(item, waits[at])][:self.AHEAD]
        self._tried |= {(question, repo, item["number"]) for item in some}
        return some

    def issue_edits(self, owner, repo, number):
        some = self._next("edits", owner, repo, number)
        for item, found in zip(some, self._beside(lambda item: self._gh.who_wrote_many(owner, repo, {item["number"]: False}).get(item["number"]), some)):
            if found is not None and found["title"] == item.get("title") and found["body"] == (item.get("body") or "") and found["updated_at"] == item.get("updated_at"):
                self._who[(repo, item["number"])] = found
        return super().issue_edits(owner, repo, number)

    def _labelled(self, repo, number) -> tuple:
        """(who, when) of its last start label, by the histories the list read."""
        given = [event for event in self._events.get((repo, number)) or [] if event.get("event") == "labeled" and (event.get("label") or {}).get("name") == self._ready]
        return ((given[-1].get("actor") or {}).get("login"), given[-1].get("created_at")) if given else (None, None)

    def seen_at(self, owner, repo, number, who, at):
        """Ahead for the tickets of the same author alone: of one that a person who may start work wrote, it is never asked."""
        some = [item for item in self._next("seen", owner, repo, number, lambda item, first: item.get("user") == first.get("user"))
                if self._labelled(repo, item["number"]) != (None, None)]
        for item, found in zip(some, self._beside(lambda item: self._gh.seen_at(owner, repo, item["number"], *self._labelled(repo, item["number"])), some)):
            if found is not None:
                self._seen[(repo, item["number"])] = (*self._labelled(repo, item["number"]), self._text(item), found)
        held = self._seen.get((repo, number)) if owner == self._org else None
        if held is not None and held[:2] == (who, at):
            self.answered += 1
            return held[3]
        return self._gh.seen_at(owner, repo, number, who, at)
