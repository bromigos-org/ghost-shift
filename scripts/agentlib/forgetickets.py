"""Tickets of a repository whose home is the lab forge (docs/how-it-works.md,
"Reading a repository on the lab forge"): its issues, their labels, who set
them and when, comments and edits, by the names and in the shapes of the
GitHub client (agentlib/github.py). As with its code (agentlib/forgeread.py),
what can't be read whole is a ForgeError, which every caller holds on.

What Forgejo (15.0.13; tests/forge_tickets_proof.py asks a real one) answers
otherwise than GitHub, and what this does about it:

* An issue carries `pull_request: null`, where GitHub leaves the name out and
  callers look for it: left out here.
* It has no reason for a close. The label NOT_PLANNED says so (the engine
  sets it, agentlib/forgewrite.py; a person may), and any other close is `completed`.
* A list filtered by labels it doesn't know is every issue: filtered here again.
* A ticket's comments and its timeline come all at once, whatever page is asked,
  and the timeline's count is of that one answer. So both are held to the
  count of comments the issue itself has. A pull request's counts its reviews too.
* Deleting a label takes who set it out of every timeline. Such a ticket has
  a label nobody put on, which starts nothing.
* A job's own token makes, renames, gives and takes the labels of its
  repository, as the account JOBS, and gives and takes the organisation's too
  (tried on 15.0.13), but can't change or make one of those. So of the labels
  that decide something (agentlib/decidinglabels.py) only the organisation's
  count, as someone other than a job left them last. What was left out or put
  back is in the ticket's `labels_by_jobs`: [{label, did: `added`, `removed`,
  `lookalike`, or `unread`: its history can't be read, and it isn't one that holds}].
* Its times are whole seconds, and callers ask what came after a label. So a
  rename in a label's second but after it, and every edit, is said to be a second later.
* A comment and a title are changed by anyone who may write, and an answer
  shows no sign of who. Who edited a text comes from what the broker kept of
  the forge's own events, `edits`, and only when they lead, digest by digest,
  from how it was opened to how it is now, which is also every text this
  client gave out of it. Otherwise reading it is an error: a text that
  changed and nobody saw by whom is never one nobody edited.

* A ticket from before its repository moved was opened again by the engine's
  account. Who wrote it and its comments, its labels' givers and its edits come
  from what GitHub said (agentlib/origins.py), then what the forge says since.

Who may be believed is the callers'. A login here is one the business gave
that account (`people`), or `<account>@forge`, which is nobody's on GitHub.

Standard library only.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import decidinglabels, forgeread, moved as moved_mod, origins as origins_mod, pullkeys
from .forgeread import ForgeError, PAGE, _utc

__all__ = ["ForgeTickets", "Unseen", "NOBODY", "NOT_PLANNED", "digest", "leads", "said"]

NOT_PLANNED = "not planned"
# The line the broker ends each text it writes with, to find it again (broker, /v1/forge/issue).
_KEY = re.compile(r"\n<!-- agent-write key=[0-9a-f]{64} by=[A-Za-z0-9_.-]{1,64}#[0-9]{1,15} -->\Z")
_CLOSES = r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b:?[ \t]+(?:(?:{full})?#|{home}/issues/){number}\b(?!/)"
_KINDS = {"close": ("closed",), "reopen": ("reopened",), "merge_pull": ("merged", "closed")}
_TOLD = frozenset(("label", "change_title", *_KINDS))        # the rows of a timeline that say who did what (`_told`)
# Requests asked side by side: a Plan needs a timeline of each of a few hundred tickets, about half a second each through the broker.
# The broker takes 4 connections from one address (broker/broker.py MAX_PER_SOURCE) and closes any more.
AT_ONCE = 3
AHEAD = 30                  # and read before they are used: no more are held at a time
CLOSER_SECONDS = 5          # the forge closes a ticket with the merge of a pull request that says so


def digest(text: str) -> str:
    """Of a text as the forge has it, the broker's own last line too: what an edit is known by."""
    return hashlib.sha256(str(text).encode("utf-8", "surrogatepass")).hexdigest()[:32]


def said(text) -> str:
    """The text as it was written, without the broker's own last line."""
    return _KEY.sub("", str(text or ""))


NOT_TOLD = "nobody was told how its text read when it was labelled or changed"
NOBODY = "nobody-seen@forge"      # who made an edit nobody saw


class Unseen(ForgeError):
    """A text is not where its known edits lead: whoever may tell the broker so names `comment` and `now`, its digest."""

    def __init__(self, path: str, message: str, repo: str, number: int, comment: int | None, now: str):
        super().__init__(0, path, message)
        self.repo, self.number, self.comment, self.now = repo, number, comment, now


TOLD_WITHIN = timedelta(minutes=10)     # how late an event may come; the forge sends each once, and never again after the broker was away
JOBS = -2       # the forge's own account that a job's token acts as (`forgejo-actions`)
LATELY = timedelta(hours=48)            # how long after its last change a listed ticket without a deciding label is still asked who took one off
LOST_WITHIN = timedelta(days=35)        # a record is written at least once a month, so whoever misses one does within this
SEEN_WITHIN = timedelta(minutes=1)      # a label's event is dated when it came; one later could be another label's


def _later(stamp: str) -> str:
    return (forgeread._time(stamp) + timedelta(seconds=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def leads(rows: list, begun: str, now: str) -> bool:
    """Do these edits, each used once and in some order, lead from the text `begun` to the text `now`?"""
    left: dict = {}
    for row in rows:
        left[row["before"]] = left.get(row["before"], 0) + 1
        left[row["after"]] = left.get(row["after"], 0) - 1
    left[begun] = left.get(begun, 0) - 1
    left[now] = left.get(now, 0) + 1
    reached, more = {begun}, True
    while more:
        more = {row["after"] for row in rows if row["before"] in reached} - reached
        reached |= more
    return not any(left.values()) and all(row["before"] in reached for row in rows)


def _parts(rows: list) -> list:
    return [rows[n:n + AHEAD] for n in range(0, len(rows), AHEAD)]


class ForgeTickets(forgeread.Forge):
    def __init__(self, ask, org: str, people: dict | None = None, edits=None, now=lambda: datetime.now(timezone.utc), deciding=frozenset(), records=None, words=None, origins=None, **more):
        """`records`: in a job that runs on the forge, (the control
        repository, `is_record`, the engine's name as `people` gives it).
        The engine has one account there and two names on GitHub: the App's
        for tickets, and github-actions[bot] for its own records, by which
        every reader tells them from a ticket. So a record of that account's,
        and what it says on one, is given by that second name.
        `words(repo, number, digest)`: the ticket's own text of that digest,
        None when it isn't kept.
        `edits(repo, number)`: what the broker kept of a ticket's texts,
        as they were told: [{comment (None: the ticket's own text), at,
        editor (the forge's account, {login, id}; None: nobody saw it),
        before (None: how it was then, whatever came before; as `after`:
        how it was when they gave or took a label), after}], the last two
        digests. Without it, who edited what can't be read. `deciding`: the
        labels that decide something besides agentlib/decidinglabels.py's
        (its `of`). `origins(repo)`: its tickets from before it moved, (rows,
        the last row or None). None: a repository that had none."""
        super().__init__(ask, org, people=people, **more)
        self._deciding = deciding
        # (repository, number) -> (when it last changed, its label events), of the tickets a list was read for.
        self._history: dict = {}
        # (repository, number) -> what a list of the open ones and its timeline said of who did what (`_told`), for `issue_reads`.
        self._events: dict = {}
        self._ahead: dict = {}          # path -> what the forge answered, or the ForgeError why not: each is used once (`_look_ahead`)
        self._edits, self._now, self._words, self._origins = edits, now, words, origins
        self._kind: dict = {}           # (repository, number) -> issue or pull, of every one read
        self._from: dict = {}           # repository -> its Origins, or the ForgeError why not
        self._records, self._is_record = records, {}         # the control repository's numbers this client has seen -> (when it last changed, is it a record of the engine's?)
        # (repository, number, comment or None) -> the digests of every text of it this client gave out.
        self._gave: dict = {}

    # ------------------------------------------------------------ the engine's own records

    def _record(self, repo: str, found: dict) -> bool:
        """Is this issue, as the forge gives it, one of the engine's records? The label makes it one, and on an ordinary ticket the same
        account posts what a ghost wrote. So only the organisation's label counts, given last by the engine's own account
        (`trusted_labels`): never a job's, nor a person's. A history that can't be read is an error, or the record would be made again."""
        if self._records is None or repo.lower() != self._records[0].lower():
            return False
        kept = self._is_record.get(found["number"])
        if kept is None or kept[0] != found.get("updated_at"):
            # A ticket opened again here is the engine's too, with every label it had: its first line says so before its row is kept, and its row after.
            ours = self._engines(found) and self._records[1](found.get("labels")) and not origins_mod.OPENED.match(said(found.get("body")))
            if ours:
                given = self._given(repo, found, self._moved(repo, found["number"], record=True))
                ours = self._records[1]([{"name": name} for name, last in given.items() if last["by"]["id"] == found["user"].get("id")])
            kept = self._is_record[found["number"]] = (found.get("updated_at"), ours)
        return kept[1]

    def _engines(self, found: dict) -> bool:
        return found.get("pull_request") is None and (self._person(found.get("user")) or {}).get("login") == self._records[2]

    def lost_record(self, owner: str, repo: str, title: str) -> int | None:
        """Before a record is made because no list has one of this title: an issue of the engine's own that has it and is no record, its
        label taken off or given by another. Taking one off changes the issue, so those that changed since LOST_WITHIN are enough."""
        if self._records is None or repo.lower() != self._records[0].lower():
            return None
        path = f"{self._home(owner, repo)}/issues"
        since = (self._now() - LOST_WITHIN).strftime("%Y-%m-%dT%H:%M:%SZ")
        for row in self._list(path, "number", None, state="all", type="issues", since=since):
            if row.get("title") == title and self._engines(row) and not self._record(repo, row):
                return row["number"]
        return None

    def _on_record(self, owner: str, repo: str, number: int) -> bool:
        if self._records is None or repo.lower() != self._records[0].lower():
            return False
        if number not in self._is_record:
            self._record(repo, self._raw(owner, repo, number)[1])
        return self._is_record[number][1]

    def _writer(self, user, record: bool):
        who = self._person(user)
        return {"login": moved_mod.OURS} if record and who is not None and who["login"] == self._records[2] else who

    # ------------------------------------------------------------ from before the move

    def _before(self, repo: str):
        """The repository's Origins; None when nobody was given to ask."""
        if self._origins is None:
            return None
        key = str(repo).lower()
        if key not in self._from:
            try:
                self._from[key] = origins_mod.Origins(repo, *self._origins(repo))
            except ForgeError as error:
                self._from[key] = error
            except OSError as error:
                self._from[key] = ForgeError(0, repo, f"its tickets from before the move could not be read ({type(error).__name__})")
        if isinstance(self._from[key], ForgeError):
            raise self._from[key]
        return self._from[key]

    def _twice(self, repo: str) -> frozenset:
        try:
            before = self._before(repo)
        except origins_mod.Moving:
            if self._records is not None and repo.lower() == self._records[0].lower():
                return frozenset()          # the engine's records are read meanwhile, and `_moved` refuses each of the others
            raise
        return before.twice if before is not None else frozenset()

    def _moved(self, repo: str, number: int, kind: str = "issue", record: bool = False) -> dict | None:
        """What GitHub said of this one, or None. `record`: it is one of the engine's own, which never moved with the tickets,
        so the engine keeps its ledgers while a control repository's tickets are still coming."""
        try:
            before = self._before(repo)
        except origins_mod.Moving:
            if record or self._is_record.get(number, (None, False))[1] and repo.lower() == self._records[0].lower():
                return None
            raise
        return before.get(number, kind) if before is not None else None

    @staticmethod
    def _unopened(text, line: str) -> str:
        """A text without the line it was opened again with."""
        text = said(text)
        return text[len(line):] if text.startswith(line) else text

    # ------------------------------------------------------------ one ticket's shape

    def _decides(self, label: dict) -> bool:
        return decidinglabels.decides(label["name"], self._deciding)

    def _organisations(self, label: dict) -> bool:
        """Told by its address: a job makes and renames the labels of its repository, and none of the organisation's."""
        path = urllib.parse.urlsplit(str(label.get("url") or "")).path
        return type(label.get("id")) is int and path.lower().endswith(f"/api/v1/orgs/{self.org}/labels/{label['id']}".lower())

    def _stands(self, labels: list, events: list | None) -> tuple[list, list]:
        """(the labels a ticket has, what jobs did to them): a label that
        decides something counts only when it is the organisation's, and as
        its newest event by anyone but a job left it. `events`: its label
        events, oldest first (`_label_events`); None when they can't be
        read: then only those that hold stay."""
        by_jobs, out = [], []
        last: dict = {}             # label id -> {label, on: as its newest event that counts left it (None: there is none), job: a job had one after that}
        for event in events or ():
            label = event["label"]
            if not self._decides(label) or not self._organisations(label):
                continue
            if event["jobs"]:
                last.setdefault(label["id"], {"label": label, "on": None})["job"] = True
            else:
                last[label["id"]] = {"label": label, "on": event["on"], "job": False}
        here = {label.get("id") for label in labels}
        for label in labels:
            if not self._decides(label):
                out.append(label)
            elif not self._organisations(label):
                by_jobs.append({"label": label["name"], "did": "lookalike"})
            elif events is None and not decidinglabels.holds(label["name"]):
                by_jobs.append({"label": label["name"], "did": "unread"})
            elif label["id"] in last and last[label["id"]]["job"] and not last[label["id"]]["on"]:
                by_jobs.append({"label": label["name"], "did": "added"})
            else:
                out.append(label)
        for number, found in last.items():
            if number not in here and found["on"] and found["job"]:
                out.append(found["label"])
                by_jobs.append({"label": found["label"]["name"], "did": "removed"})
        return out, by_jobs

    @staticmethod
    def _label_events(rows: list, path: str) -> list[dict]:
        out = []
        for row in rows:
            if row.get("type") == "label":
                label, who = row.get("label"), row.get("user")
                if not isinstance(label, dict) or not label.get("name") or type(row.get("id")) is not int or not isinstance(who, dict) or not who.get("login"):
                    raise ForgeError(0, path, "a label event without its label, or without who")
                out.append({"id": row["id"], "label": label, "on": row.get("body") == "1", "jobs": who.get("id") == JOBS, "who": who, "at": row.get("created_at")})
        return sorted(out, key=lambda event: event["id"])

    def trusted_labels(self, owner: str, repo: str, found: dict) -> dict:
        """Of an issue as the forge gives it, the labels it has now that count, with who gave each last: {name: {by: {login, id}, at}},
        `by` the forge's own account. Only the organisation's, as someone other than a job left them (`_stands`), whatever they
        decide; one nobody is known to have given is left out. A history that can't be read is a ForgeError, never "no labels"."""
        return self._given(repo, found, self._moved(repo, self._at(repo, found["number"]), "issue" if found.get("pull_request") is None else "pull"))

    def _given(self, repo: str, found: dict, moved: dict | None) -> dict:
        path = f"{self._home(self.org, repo)}/issues/{int(found['number'])}"
        labels = found.get("labels")
        if not isinstance(labels, list) or not all(isinstance(label, dict) and label.get("name") for label in labels):
            raise ForgeError(0, path, "a ticket out of shape")
        begins = moved["last_event"] if moved is not None else 0        # until there the move put them on, and nobody gave one
        given: dict = {}            # label id -> its newest event by anyone but a job
        for event in self._label_events(self._timeline(path, found), path):
            if event["id"] > begins and not event["jobs"] and self._organisations(event["label"]):
                given[event["label"]["id"]] = event
        return {label["name"]: {"by": {"login": given[label["id"]]["who"]["login"], "id": given[label["id"]]["who"].get("id")}, "at": _utc(given[label["id"]]["at"])}
                for label in labels if self._organisations(label) and label["id"] in given and given[label["id"]]["on"]}

    def _labels(self, repo: str, found: dict, path: str, alone: bool) -> list[dict]:
        """A pull request's. In a list, those a job may have put on stand: whoever acts on one reads it alone."""
        if not alone:
            return self._stands(found["labels"], [])[0]
        rows = self._timeline(f"{self._home(self.org, repo)}/issues/{int(found['number'])}", {"pull_request": found})
        return self._stands(found["labels"], self._label_events(rows, path))[0]

    def _ticket(self, repo: str, found, path: str, events: list | None = None) -> dict:
        labels = found.get("labels") if isinstance(found, dict) else None
        if (not isinstance(found, dict) or type(found.get("number")) is not int or found.get("state") not in ("open", "closed") or type(found.get("comments")) is not int
                or not isinstance(labels, list) or not all(isinstance(label, dict) and label.get("name") for label in labels)
                or not isinstance(found.get("title"), str) or "pull_request" not in found or not _utc(found.get("created_at")) or not _utc(found.get("updated_at"))):
            raise ForgeError(0, path, "a ticket out of shape")
        if str((found.get("repository") or {}).get("full_name") or "").lower() != f"{self.org}/{repo}".lower():
            raise ForgeError(0, path, "another repository's ticket")
        self._gave.setdefault((repo, self._at(repo, found["number"]), None), set()).add(digest(found.get("body") or ""))
        labels, by_jobs = self._stands(labels, events)
        still, milestone = found["state"] == "open", found.get("milestone")
        people = [p for p in map(self._person, found.get("assignees") or ()) if p]
        out = {name: found.get(name) for name in ("id", "number", "title", "state", "html_url", "url", "comments")}
        out.update(place=pullkeys.FORGE, body=said(found.get("body")), user=self._writer(found.get("user"), self._record(repo, found)), assignees=people, assignee=people[0] if people else None,
                   labels=[{"name": label["name"], "description": label.get("description") or ""} for label in labels], locked=bool(found.get("is_locked")),
                   milestone={"number": milestone.get("id"), "title": milestone.get("title")} if isinstance(milestone, dict) else None,
                   state_reason=None if still else "not_planned" if any(label["name"] == NOT_PLANNED for label in labels) else "completed",
                   **{name: _utc(found.get(name)) for name in ("created_at", "updated_at", "closed_at")})
        if by_jobs:
            out["labels_by_jobs"] = by_jobs
        pull = found["pull_request"]
        self._kind[(repo, found["number"])] = "issue" if pull is None else "pull"
        moved = self._moved(repo, found["number"], self._kind[(repo, found["number"])])
        if moved is not None:
            out.update(user={"login": moved["author"]["login"]}, created_at=moved["created_at"])
            if pull is None:
                out["body"] = self._unopened(found.get("body"), origins_mod.opening(self._before(repo).old_of(found["number"]), moved["author"]["login"], moved["created_at"]))
        if pull is not None:
            if not isinstance(pull, dict):
                raise ForgeError(0, path, "a ticket out of shape")
            out["pull_request"] = {"url": pull.get("html_url"), "html_url": pull.get("html_url"), "merged_at": _utc(pull.get("merged_at"))}
            out["draft"] = bool(pull.get("draft"))
            out["state_reason"] = None
        return out

    def _raw(self, owner: str, repo: str, number) -> tuple[str, dict]:
        """(its path, the forge's own answer) of one ticket or pull request."""
        number = self._at(repo, number)
        path = f"{self._home(owner, repo)}/issues/{number}"
        found = self._object(path)
        if found.get("number") != number:
            raise ForgeError(0, path, "another ticket than the one asked for")
        return path, found

    def issue(self, owner: str, repo: str, number: int) -> dict:
        old = self._old(owner, repo, number, "issue")
        if isinstance(old, dict):
            return old
        number = old or number
        path, found = self._raw(owner, repo, number)
        rows = self._timeline(path, found)
        out = self._ticket(repo, found, path, self._label_events(rows, path))
        if out["state"] == "closed":
            out["closed_by"] = self._closer(self._told(rows, path), path)
        return out

    def moved_tickets(self, repo: str) -> dict:
        """{GitHub's number: the one it has here} of the tickets opened again here. Raises while they are not all there, or not readable."""
        before = self._before(repo)
        return {old: row["number"] for old, row in before.by_old.items() if row["kind"] == "issue"} if before is not None else {}

    def _old(self, owner: str, repo: str, number, kind: str):
        """A number of GitHub's: the one it has here now, or what became of it there. None for one of the forge's."""
        before = self._before(repo) if type(number) is int and 0 < number < self._first else None
        if before is None:
            return None
        self._home(owner, repo)
        row = before.by_old.get(number)
        return row["number"] if row is not None and row["kind"] == kind else before.gone(number, kind)

    def pull(self, owner: str, repo: str, key) -> dict:
        old = self._old(owner, repo, key, "pull")
        return old if isinstance(old, dict) else super().pull(owner, repo, old or key)

    @staticmethod
    def _closer(events: list, path: str) -> dict | None:
        """Who closed a closed ticket. One reopened since it was read is neither done nor dropped."""
        turns = [event for event in events if event["event"] in ("closed", "reopened")]
        if turns and turns[-1]["event"] != "closed":
            raise ForgeError(0, path, "it was reopened while it was read")
        return turns[-1]["actor"] if turns else None

    # ------------------------------------------------------------ lists

    def _tickets(self, owner: str, repo: str, most: int | None = None, /, **params) -> list[dict]:
        """In the forge's order. Whole, or the first `most`. One that closed
        while a second was opened would leave the count as it was and hide a
        third from between the pages, so a whole list of more than a page is
        the same twice."""
        path = f"{self._home(owner, repo)}/issues"
        rows = self._list(path, "number", most, **params)
        if most is None and len(rows) > PAGE and {r["number"] for r in rows} != {r["number"] for r in self._list(path, "number", None, **params)}:
            raise ForgeError(0, path, "the list changed while it was read")
        twice = self._twice(repo)
        rows, out = [row for row in rows if row["number"] not in twice], []
        for some in _parts(rows):
            with self._look_ahead([f"{path}/{row['number']}/timeline" for row in some if self._doubtful(row) and self._known(repo, row) is None]):
                out += [self._ticket(repo, row, path, self._listed(repo, row, path)) for row in some]
        return out

    def _get(self, path: str, missing: tuple = (404,), /, **params) -> tuple:
        ahead = self._ahead.pop(path, None) if not params else None
        if isinstance(ahead, ForgeError):
            raise ahead
        return super()._get(path, missing, **params) if ahead is None else ahead

    @contextlib.contextmanager
    def _look_ahead(self, paths: list):
        """Asks for these a few at a time, for the reads inside it. Only the asking is side by side: each answer is held to
        its ticket where it is used, one after the other, and one that failed fails there. Nothing is used twice, and what
        nobody took is dropped at the end: a later read of that ticket asks."""
        def one(path: str):
            try:
                return super(ForgeTickets, self)._get(path)
            except ForgeError as error:
                return error
        try:
            if len(paths) > 1:
                pool = ThreadPoolExecutor(AT_ONCE)
                try:
                    self._ahead = dict(zip(paths, pool.map(one, paths)))
                finally:
                    pool.shutdown(wait=False, cancel_futures=True)
            yield
        finally:
            self._ahead = {}

    def _doubtful(self, row: dict) -> bool:
        """Is a listed ticket held to its history? The list can't show that a job took a label off, so an open one is when it
        has a label that decides something, or changed lately; else a job's last word stands."""
        if row.get("state") != "open" or not isinstance(row.get("labels"), list) or type(row.get("number")) is not int:
            return False
        touched = forgeread._time(row.get("updated_at"))
        return any(isinstance(label, dict) and label.get("name") and self._decides(label) for label in row["labels"]) or touched is None or self._now() - touched <= LATELY

    def _known(self, repo: str, row: dict) -> tuple | None:
        """Its label events, when they were read of the ticket as it is now."""
        kept = self._history.get((repo, row["number"]))
        return kept if kept is not None and kept[0] == row.get("updated_at") else None

    def _listed(self, repo: str, row: dict, path: str) -> list | None:
        """The label events a listed ticket is held to (`_doubtful`); None when they can't be read."""
        if not self._doubtful(row):
            return []
        kept = self._known(repo, row)
        if kept is None:
            where = f"{path}/{row['number']}"
            self._events.pop((repo, row["number"]), None)       # of the ticket as it was: not for `issue_reads`, whatever comes now
            try:
                rows = self._timeline(where, row)
                kept = (row.get("updated_at"), self._label_events(rows, where))
            except ForgeError as error:
                print(f"::warning::{repo}#{row['number']}: who gave it its labels can't be read ({error.message}): only those that hold it count")
                return None
            self._history[(repo, row["number"])] = kept
            self._events[(repo, row["number"])] = (where, [event for event in rows if event.get("type") in _TOLD])
        return kept[1]

    def open_items(self, owner: str, repo: str) -> list[dict]:
        """Open tickets AND pull requests, ticket-shaped (these carry `pull_request`), newest first."""
        return self._tickets(owner, repo, state="open")

    def items_since(self, owner: str, repo: str, since: str) -> list[dict]:
        return self._tickets(owner, repo, 100, state="all", since=self._since(since), sort="recentupdate")

    def closed_items(self, owner: str, repo: str, since: str, pulls: bool = True, issue_bodies: int = 0) -> list[dict]:
        """All of them; here each has its body."""
        found = self._tickets(owner, repo, state="closed", since=self._since(since), sort="recentupdate", **({} if pulls else {"type": "issues"}))
        return found if pulls else [i for i in found if "pull_request" not in i]

    def issues(self, owner: str, repo: str, labels: str | None = None, state: str = "open", since: str | None = None) -> list[dict]:
        wanted = {name.strip().lower() for name in (labels or "").split(",") if name.strip()}
        # Of the open ones all, when a wanted label decides something: a job may have taken it off, and the forge's own filter would leave the ticket out.
        ask = [] if state == "open" and any(decidinglabels.decides(name, self._deciding) for name in wanted) else sorted(wanted)
        found = self._tickets(owner, repo, state=state, type="issues", labels=",".join(ask) or None, since=self._since(since) if since else None)
        return [i for i in found if "pull_request" not in i and wanted <= {label["name"].lower() for label in i["labels"]}]

    def state_list(self, owner: str, repo: str, label: str) -> list[dict]:
        return self.issues(owner, repo, labels=label, state="all")

    def labelled_issues_graphql(self, owner: str, repo: str, label: str, *, strict: bool = False) -> list[dict]:
        """The forge's one list: it has an issue as soon as it is made, so there is no second to ask."""
        found = self.issues(owner, repo, labels=label, state="all")
        return found if strict else found[:100]

    def labelled_issue_numbers_graphql(self, owner: str, repo: str, label: str | None, state: str = "all") -> list[tuple[int, str, str]]:
        return [(i["number"], i["created_at"], i["state"]) for i in self.issues(owner, repo, labels=label, state=state)[:100]]

    def repo_labels(self, owner: str, repo: str) -> list[dict]:
        rows = self._list(f"{self._home(owner, repo)}/labels", "id")
        return [{"name": row.get("name"), "description": row.get("description") or ""} for row in rows]

    def open_milestones(self, owner: str, repo: str) -> list[dict]:
        rows = self._list(f"{self._home(owner, repo)}/milestones", "id", state="open")
        return [{"number": row.get("id"), "title": row.get("title"), "due_on": _utc(row.get("due_on"))} for row in rows]

    def _since(self, value: str) -> str:
        start = _utc(value)
        if start is None:
            raise ForgeError(0, "since", "a time out of shape")
        return start

    # ------------------------------------------------------------ comments

    def _comment(self, found, path: str, number: int | None = None, record: bool = False) -> dict:
        where = re.search(r"/(?:issues|pulls)/([0-9]+)(?:#|\Z)", str((found.get("issue_url") or found.get("pull_request_url") or "") if isinstance(found, dict) else ""))
        if (not isinstance(found, dict) or type(found.get("id")) is not int or not isinstance(found.get("body"), str) or not _utc(found.get("created_at"))
                or not _utc(found.get("updated_at")) or where is None or number not in (None, int(where.group(1)))):
            raise ForgeError(0, path, "a comment out of shape, or on another ticket")
        on = self._at(path.split("/")[2], int(where.group(1)))
        self._gave.setdefault((path.split("/")[2], on, found["id"]), set()).add(digest(found["body"]))
        out = {"id": found["id"], "user": self._writer(found.get("user"), record), "body": said(found["body"]), "created_at": _utc(found["created_at"]),
               "updated_at": _utc(found["updated_at"]), "html_url": found.get("html_url"), "issue_url": f"{path.split('/issues', 1)[0]}/issues/{on}"}
        moved = self._moved(path.split("/")[2], on, "pull" if "/pulls/" in where.string or found.get("pull_request_url") else "issue")
        if moved is None or found["id"] > moved["last_event"]:
            return out
        was = next((comment for comment in moved["comments"] if comment["id"] == found["id"]), None)
        if was is None:
            raise ForgeError(0, path, "a comment opened again without a word on who wrote it")
        # Untouched since, it is as old as it was: nobody said it anew on the day of the move.
        return {**out, "user": {"login": was["author"]["login"]}, "body": self._unopened(found["body"], origins_mod.comment_opening(was["author"]["login"], was["created_at"])),
                "created_at": was["created_at"], "updated_at": was["created_at"] if out["updated_at"] == out["created_at"] else out["updated_at"]}

    def _all_at_once(self, path: str, /, **params) -> list:
        rows, headers = self._get(path, **params)
        rows = [] if rows is None else rows
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows) or str(headers.get("x-total-count") or "") != str(len(rows)):
            raise ForgeError(0, path, "a list out of shape, or cut short")
        return rows

    def _comments(self, path: str, found: dict) -> list[dict]:
        """The forge's own answers, oldest first: as many as the ticket says it has.
        A pull request's number is of its comments and its reviews, as many as there were of those when the last comment
        came. Only the timeline lists the reviews: it must hold the same comments, and reviews enough for the rest."""
        rows = sorted(self._all_at_once(f"{path}/comments"), key=lambda row: row.get("id") or 0)
        reviews = 0
        if len(rows) < found["comments"] and found.get("pull_request") is not None:
            all_of_it = self._all_at_once(f"{path}/timeline")
            if sorted(row.get("id") or 0 for row in all_of_it if row.get("type") == "comment") != [row.get("id") or 0 for row in rows]:
                raise ForgeError(0, path, "a timeline with other comments than its list")
            reviews = sum(row.get("type") == "review" for row in all_of_it)
        if not len(rows) <= found["comments"] <= len(rows) + reviews:
            raise ForgeError(0, path, f"{len(rows)} comments" + (f" and {reviews} reviews" if reviews else "") + f" of {found['comments']}")
        return rows

    def comments(self, owner: str, repo: str, number: int, since: str | None = None) -> list[dict]:
        start = self._since(since) if since else ""
        path, found = self._raw(owner, repo, number)
        self._ticket(repo, found, path)
        record = self._record(repo, found)
        rows = [self._comment(row, path, found["number"], record) for row in self._comments(path, found)]
        return [row for row in rows if row["updated_at"] >= start]

    def comments_many(self, owner: str, wanted: list) -> dict:
        """Each one's comments. One that can't be read is left out, and the caller asks `comments` for it, which says why."""
        out = {}
        for repo, number in dict.fromkeys(wanted):
            try:
                out[(repo, number)] = self.comments(owner, repo, number)
            except ForgeError:
                continue
        return out

    def repo_comments(self, owner: str, repo: str, since: str) -> list[dict]:
        """Every one since `since`, oldest change first. The forge gives them in one answer, so none is left out: GitHub's
        client stops at the oldest 300, and until 2026-12-24 this one dropped the newer ones to match."""
        path = f"{self._home(owner, repo)}/issues/comments"
        start = self._since(since)
        twice = tuple(f"/issues/{number}" for number in self._twice(repo)) or ("\n",)
        rows = []
        for row in self._all_at_once(path, since=start):
            if str(row.get("issue_url") or "").endswith(twice):
                continue
            on = re.search(r"/issues/([0-9]+)\Z", str(row.get("issue_url") or ""))
            ours = self._records is not None and on is not None and (self._person(row.get("user")) or {}).get("login") == self._records[2]
            said_ = self._comment(row, path, record=ours and self._on_record(owner, repo, int(on.group(1))))
            if said_["updated_at"] >= start:          # one from before the move is as old as it was
                rows.append(said_)
        return sorted(rows, key=lambda row: (row["updated_at"], row["id"]))

    # ------------------------------------------------------------ who did what

    def _timeline(self, path: str, found: dict) -> list[dict]:
        """All of it, asked without a page: a page of a pull request's can be short, or empty, with more behind it (measured on 15.0.13)."""
        try:
            rows = self._all_at_once(f"{path}/timeline")
        except ForgeError as error:
            if error.status != 404:
                raise
            raise ForgeError(0, path, "a ticket without its timeline") from None         # not a ticket that isn't there
        if found.get("pull_request") is None and sum(row.get("type") == "comment" for row in rows) != found["comments"]:
            raise ForgeError(0, path, "a timeline without all of its ticket's comments")
        return rows

    def _told(self, rows: list, path: str) -> list[dict]:
        """The events GitHub would tell of. A label that decides something is only given and taken by who may (`_stands`)."""
        out = []
        for row in rows:
            kind, at = row.get("type"), _utc(row.get("created_at"))
            if kind not in _TOLD:
                continue
            who = self._person(row.get("user"))
            if at is None or who is None or type(row.get("id")) is not int:
                raise ForgeError(0, path, "an event without who or when")
            event = {"id": row["id"], "actor": who, "created_at": at}
            if kind == "label":
                label = row.get("label") or {}
                if not label.get("name"):
                    raise ForgeError(0, path, "a label event without its label")
                if not self._decides(label) or (self._organisations(label) and row["user"].get("id") != JOBS):
                    out.append({**event, "event": "labeled" if row.get("body") == "1" else "unlabeled", "label": {"name": label["name"]}})
            elif kind == "change_title":
                out.append({**event, "event": "renamed", "rename": {"from": row.get("old_title"), "to": row.get("new_title")}})
            else:
                out += [{**event, "event": name} for name in _KINDS[kind]]
        out.sort(key=lambda event: event["id"])
        labelled = set()
        for event in out:
            if event["event"] in ("labeled", "unlabeled"):
                labelled.add(event["created_at"])
            elif event["event"] == "renamed" and event["created_at"] in labelled:
                event["created_at"] = _later(event["created_at"])
        repo, number = path.split("/")[2], int(path.rsplit("/", 1)[1])
        moved = self._moved(repo, number, self._kind.get((repo, number), "issue"))
        if moved is None:
            return out
        # Up to `last_event` the forge tells of the move alone; GitHub told of the rest.
        first = [{"id": n - len(moved["events"]), "actor": {"login": event["by"]}, "created_at": event["at"], "event": event["event"],
                  **({"label": {"name": event["label"]}} if event["label"] is not None else {"rename": {"from": None, "to": None}} if event["event"] == "renamed" else {})}
                 for n, event in enumerate(moved["events"])]
        return first + [event for event in out if event["id"] > moved["last_event"]]

    def issue_events(self, owner: str, repo: str, number: int) -> list[dict]:
        """The labels put on and taken off, renames, closes and reopens, oldest first."""
        path, found = self._raw(owner, repo, number)
        self._ticket(repo, found, path)
        return self._told(self._timeline(path, found), path)

    issue_history = issue_events

    def pull_reviews(self, owner: str, repo: str, number: int) -> list[dict]:
        """Who reviewed a pull request or wrote on a line of it, each with `user`: the timeline alone lists both."""
        path, found = self._raw(owner, repo, number)
        return [{"user": self._person(row.get("user"))} for row in self._timeline(path, found) if row.get("type") in ("review", "code")]

    def issue_reads(self, owner: str, repo: str, numbers: list, branches: list) -> dict:
        """What agentlib/batchreads.py asks for at once, for the tickets it saw
        in the list of the open ones. The forge has no batch, but that list
        read the timeline of each with a label that decides something: it
        answers here. Any other is asked for by itself, and one that can't be
        read is left out, for the caller to ask for again and be told why."""
        out: dict = {"events": {}, "pulls": {}}
        for number in dict.fromkeys(numbers):
            try:
                where, rows = self._events.get((repo, number)) or (None, None)
                told = self.issue_events(owner, repo, number) if rows is None else self._told(rows, where)
                out["events"][number] = [e for e in told if e["event"] in ("labeled", "unlabeled", "renamed")]
            except ForgeError:
                continue
        for branch in dict.fromkeys(branches):
            try:
                out["pulls"][branch] = self.pulls_for_branch(owner, repo, branch)
            except ForgeError:
                break
        return out

    def _edited(self, kept: list, comment: int | None, text: str, repo: str, number: int, path: str, touched: str) -> list[dict]:
        """The edits of one text, oldest first, when they lead from how it was
        opened to how it is now. The forge may tell of two the other way
        round, so they are held to lead there in some order, not in theirs.
        Where nobody saw one, the broker's row says how it was by then
        (`before` None, no `editor`): an edit by nobody known, and the next
        ones lead on from there, unless the edits known by now lead all the
        way and through that text too (it was told of late). `touched`: when it was last
        changed in any way. The forge tells of a change after it, so of one that new an edit nobody saw is only one not told of yet."""
        def unseen(why: str) -> ForgeError:
            when = forgeread._time(touched)
            if when is None or self._now() - when < TOLD_WITHIN:
                return ForgeError(0, path, f"{why} yet")
            return Unseen(path, why, repo, number, comment, now)
        rows = [row for row in kept if row["comment"] == comment]
        if not all(_utc(row["at"]) and isinstance(row["after"], str) and row["after"] and (row["before"] is None or row["editor"]) for row in rows):
            raise ForgeError(0, path, "who edited it could not be read")
        opened = [row for row in rows if row["before"] is None and row["editor"]]
        moved = self._moved(repo, number, self._kind.get((repo, number), "issue"))
        was = None if moved is None else moved if comment is None else next((c for c in moved["comments"] if c["id"] == comment), None)
        if was is not None:
            # How it was opened again was read back then, whether or not the forge's event of it came.
            if any(row["after"] != was["after"] for row in opened):
                raise ForgeError(0, path, "it was not opened again as is kept of it")
            opened = [{"before": None, "after": was["after"], "editor": True}]
        gaps = [n for n, row in enumerate(rows) if row["before"] is None and not row["editor"]]
        now = digest(text)
        if len(opened) > 1 or not (opened or gaps):
            raise unseen("how it was opened was not seen")
        edits = [row for row in rows if row["before"] is not None]
        known = {row["after"] for row in opened + edits}
        if not (opened and leads(edits, opened[0]["after"], now) and all(rows[n]["after"] in known for n in gaps)):
            # Not every edit is known, so none of the gaps is explained: each is an edit, and the last one is where it leads on from.
            since = [row for row in rows[gaps[-1] + 1:] if row["before"] is not None] if gaps else []
            if not gaps or not leads(since, rows[gaps[-1]]["after"], now):
                raise unseen("an edit of it was not seen")
            edits += [rows[n] for n in gaps]
        if self._gave.get((repo, number, comment), {now}) != {now}:
            raise ForgeError(0, path, "its text changed while it was read")
        edits = [row for row in edits if row["before"] != row["after"]]           # the same: how it was when a label was given
        since = sorted(({"at": _later(row["at"]), "deleted_at": None, "editor": (self._person(row["editor"]) or {"login": NOBODY})["login"]} for row in edits),
                       key=lambda edit: edit["at"])
        if was is None:
            return since
        theirs = was["edits"] if comment is None else [{"at": was["created_at"], "editor": editor} for editor in was["editors"]]
        return [{"at": edit["at"], "deleted_at": edit.get("deleted_at"), "editor": edit["editor"]} for edit in theirs] + since

    def _kept(self, repo: str, number: int, path: str) -> list:
        if self._edits is None:
            raise ForgeError(0, path, "who edited it is not known here")
        try:
            kept = self._edits(repo, number)
        except OSError as error:
            raise ForgeError(0, path, f"who edited it could not be read ({type(error).__name__})") from None
        if not isinstance(kept, list) or not all(isinstance(row, dict) and {"comment", "at", "editor", "before", "after"} <= set(row) for row in kept):
            raise ForgeError(0, path, "who edited it could not be read")
        return kept

    def issue_edits(self, owner: str, repo: str, number: int) -> list[dict]:
        path, found = self._raw(owner, repo, number)
        self._ticket(repo, found, path)
        return self._edited(self._kept(repo, found["number"], path), None, found.get("body") or "", repo, found["number"], path, found["updated_at"])

    def seen_at(self, owner: str, repo: str, number: int, who: str, at: str) -> bool:
        """Was the broker told how the ticket's text was when `who` gave it a label at `at`, and do the edits since lead from that text to
        today's? Without it an edit made, labelled and taken back while the broker was away would show nowhere."""
        path, found = self._raw(owner, repo, number)
        self._ticket(repo, found, path)
        given = forgeread._time(at)
        rows = [row for row in self._kept(repo, found["number"], path) if row["comment"] is None and row["before"] is not None]
        moved = self._moved(repo, found["number"], "issue" if found.get("pull_request") is None else "pull")
        if moved is not None and any((event["event"], event["by"], event["at"]) == ("labeled", who, at) for event in moved["events"]):
            # Given on GitHub: its own edits say what changed until the move, and these what changed since.
            return leads([row for row in rows if row["before"] != row["after"]], moved["after"], digest(found.get("body") or ""))
        for row in rows:
            told = forgeread._time(row["at"])
            if (row["before"] == row["after"] and given is not None and told is not None and timedelta(seconds=-5) <= told - given <= SEEN_WITHIN
                    and (self._person(row["editor"]) or {}).get("login") == who
                    and leads([r for r in rows if r["before"] != r["after"] and forgeread._time(r["at"]) >= told], row["after"], digest(found.get("body") or ""))):
                return True
        return False

    def as_labelled(self, owner: str, repo: str, number: int, at: str) -> tuple[str | None, str]:
        """(how the ticket's text read by the last the broker was told of it before the label of `at`, how it reads now). None instead of
        the first: nothing was told by then, or its words aren't kept. For a label given on GitHub before the ticket moved: how it was opened again
        here. What was told is no proof of what the label's giver read."""
        path, found = self._raw(owner, repo, number)
        now, given = said(self._ticket(repo, found, path)["body"]), forgeread._time(at)
        told = [(forgeread._time(row["at"]), row["after"]) for row in self._kept(repo, found["number"], path) if row["comment"] is None]
        if given is None or any(when is None for when, _ in told):
            raise ForgeError(0, path, "when its text was told of could not be read")
        by_then = [row for row in told if row[0] <= given + timedelta(seconds=5)]
        last = {after for when, after in by_then if when == max(when for when, _ in by_then)}
        moved, line = self._moved(repo, found["number"], "issue" if found.get("pull_request") is None else "pull"), ""
        if moved is not None:
            line = origins_mod.opening(self._before(repo).old_of(found["number"]), moved["author"]["login"], moved["created_at"])
            if any((event["event"], event["at"]) == ("labeled", at) for event in moved["events"]):
                # Given on GitHub: how it was opened again is how it read then, unless it was edited there in between.
                last = set() if any(edit["at"] > at for edit in moved["edits"]) else {moved["after"]}
        if len(last) != 1 or self._words is None:
            return None, now
        (wanted,) = last
        try:
            then = self._words(repo, found["number"], wanted)
        except OSError as error:
            raise ForgeError(0, path, f"how it read could not be asked ({type(error).__name__})") from None
        return (self._unopened(then, line) if then is not None and digest(then) == wanted else None), now

    def issue_trust(self, owner: str, repo: str, number: int) -> dict:
        path, found = self._raw(owner, repo, number)
        return self._trust(repo, path, found, self._ticket(repo, found, path))[0]

    def _trust(self, repo: str, path: str, found: dict, ticket: dict) -> tuple[dict, list]:
        """(`issue_trust`, `issue_edits`) of a ticket just read."""
        rows = self._comments(path, found)
        kept = self._kept(repo, found["number"], path)       # after the texts, so an edit in between is one not seen
        plain = lambda who: ((who or {}).get("login") or "").removesuffix("[bot]")  # noqa: E731 - as GitHub's own answer to this says a bot
        editors = lambda comment, text, at: [e["editor"].removesuffix("[bot]") for e in self._edited(kept, comment, text, repo, found["number"], path, at)]  # noqa: E731
        edits = self._edited(kept, None, found.get("body") or "", repo, found["number"], path, found["updated_at"])
        out = {"author": plain(ticket["user"]), "editors": [e["editor"].removesuffix("[bot]") for e in edits], "comments": []}
        for row in rows:
            comment = self._comment(row, path, found["number"])
            out["comments"].append({"id": comment["id"], "author": plain(comment["user"]), "created_at": comment["created_at"], "body": comment["body"],
                                    "editors": editors(comment["id"], row["body"], row["updated_at"])})
        return out, edits

    def who_wrote_many(self, owner: str, repo: str, tickets: dict) -> dict:
        """`issue_trust` and `issue_edits` for many tickets (`tickets`: {number: with its comments}), each with the text it is
        about, as GitHub's client gives them. Each is read as `issue_trust` reads it, in that order; one that can't be is left out."""
        path, out = f"{self._home(owner, repo)}/issues", {}
        for some in _parts(sorted(tickets)):
            with self._look_ahead([f"{path}/{number}{rest}" for number in some for rest in ("", "/comments")[:1 + bool(tickets[number])]]):
                for number in some:
                    try:
                        where, found = self._raw(owner, repo, number)
                        ticket = self._ticket(repo, found, where)
                        if tickets[number]:
                            trust, edits = self._trust(repo, where, found, ticket)
                        else:
                            trust, edits = None, self._edited(self._kept(repo, number, where), None, found.get("body") or "", repo, number, where, found["updated_at"])
                        out[number] = {"title": ticket["title"], "body": ticket["body"], "updated_at": ticket["updated_at"], "issue_edits": edits,
                                       **({"issue_trust": trust} if trust is not None else {})}
                    except ForgeError:
                        continue
        return out

    # ------------------------------------------------------------ what closes a ticket

    def _closing(self, owner: str, repo: str, number: int) -> list[dict]:
        """The pull requests whose text says they close it, newest first."""
        full, before = re.escape(f"{self.org}/{repo}"), self._before(repo)
        old = before.old_of(number) if before is not None else None         # its number on GitHub, which is no other's here
        says = lambda p: re.search(_CLOSES.format(full=full, home=re.escape(str(p["html_url"] or "").split("/pulls/")[0] or "-"), number=f"(?:{number}|{old})" if old else number), p["body"], re.IGNORECASE)  # noqa: E731
        return [p for p in reversed(self._all_pulls(owner, repo)) if says(p)]

    def closing_pulls(self, owner: str, repo: str, number: int) -> list[dict]:
        number = self._at(repo, number)
        return [{"number": p["number"], "state": "merged" if p["merged"] else p["state"], "merged_at": p["merged_at"], "author": (p["user"] or {}).get("login") or "",
                 "head": p["head"]["ref"], "repo": f"{self.org}/{repo}"} for p in self._closing(owner, repo, number)[:10]]

    def closed_issues(self, owner: str, repo: str, since: str) -> list[dict]:
        out, path = [], f"{self._home(owner, repo)}/issues"
        items = [i for i in self._tickets(owner, repo, 100, state="closed", type="issues", since=self._since(since), sort="recentupdate") if "pull_request" not in i]
        events = {}
        for some in _parts(items):
            with self._look_ahead([f"{path}/{item['number']}/timeline" for item in some]):
                for item in some:
                    where = f"{path}/{item['number']}"
                    try:
                        events[item["number"]] = self._told(self._timeline(where, item), where)
                    except ForgeError:          # written on since the list, or no answer: asked for whole
                        events[item["number"]] = self.issue_events(owner, repo, item["number"])
        for item in items:
            by = self._closer(events[item["number"]], f"{repo}#{item['number']}")
            at = forgeread._time(item["closed_at"])
            closer = next((p for p in self._closing(owner, repo, item["number"]) if p["merged_at"] and at
                           and 0 <= (at - forgeread._time(p["merged_at"])).total_seconds() <= CLOSER_SECONDS), None)
            out.append({"number": item["number"], "title": item["title"], "labels": [label["name"] for label in item["labels"]], "closed_at": item["closed_at"],
                        "reason": item["state_reason"], "by": (by or {}).get("login") or "",
                        "closer": {"kind": "pull", "repo": repo, "number": closer["number"], "author": (closer["user"] or {}).get("login") or "", "branch": closer["head"]["ref"]}
                        if closer else None})
        return out

    def closed_issues_many(self, owner: str, repos: list[str], since: str) -> dict:
        out: dict = {}
        for repo in dict.fromkeys(repos):
            try:
                out[repo] = self.closed_issues(owner, repo, since)
            except ForgeError as error:
                out[repo] = error
        return out
