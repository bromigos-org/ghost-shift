#!/usr/bin/env python3
"""Opens a repository's open tickets again on the lab forge when it moves
there (docs/how-it-works.md, "When a repository moves"). The last step of the
tick, GitHub's or the forge's; it does nothing while no repository's `home` is the forge, and
nothing more once a repository has its last row.

    python3 scripts/reopen.py            # the tick
    python3 scripts/reopen.py over web   # that repository's alone, in a run of its own, for up to OVER_SECONDS (tick.yml, by hand)
    python3 scripts/reopen.py check web  # reads that repository's tickets on GitHub and writes nothing anywhere
    python3 scripts/reopen.py back web      # what would have to happen at GitHub before it goes back there; writes nothing
    python3 scripts/reopen.py back web do   # does it (docs/forge-main.md, "The tickets, before it goes back")

Of each repository in projects.yml with `home: forge`:

  1. every open ticket on GitHub but the engine's own ledgers (the session
     store has those) is made again through the account broker (POST
     /v1/forge/issue), in the order of their numbers: title, text, labels,
     comments, with a first line for people that says where it is from;
  2. what the forge has is read back and held against what was sent, and then
     who wrote what, as GitHub says it, is kept in the session store
     (docs/sessions.md, "Tickets from before a move"). Never the other way
     round: a ticket without that row is not believed by anybody;
  3. when none is left, the last row: how many, their digest, what became of
     every other number on GitHub, and which of the forge's were made twice. From then on the planner reads the
     repository's tickets, and until then none of them.

Each write carries a key made of the repository, the ticket and the comment,
so a step cut short, a lost answer or the next tick finds what is there and
goes on. A label that decides something is the organisation's there
(agentlib/decidinglabels.py): none of those names is made in the repository,
and a ticket waits while the organisation lacks one. A ticket that changed on GitHub after it was made, or that somebody
wrote to on the forge before its row was kept, is made anew; the other one is
closed, and the last row says that it is no ticket. An open pull request is not moved: whoever's branch it is opens it
again, as themselves. The control repository's records stay behind.

A repository whose entry has `left_on_github` has nothing to bring over: it was
made on the forge, or left no work at GitHub but the tickets that line names.
Its last row is kept without moving one (`Mover.nothing`), unless something
speaks against the line: rows, tickets the move made, runs of the engine's on
its tickets of GitHub's, or more open there than it names. Where the company
can't read GitHub at all, the line's word stands: a person saw it in the diff.
Without that row a company with no App for GitHub could never start anything there.

A run that began before the move may still file on GitHub after the last row.
For COUNTED days such a ticket is opened here too, but without its history and
its labels: a person reads it and labels it. What else is said there in that
time is named in a warning. SECONDS bounds a tick's part; the next one does the rest. GitHub is
read and never written.

Never a failed tick: what goes wrong is a warning, and that ticket is tried
again next time. Standard library only.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, decidinglabels, ledgerread, markers, moved, origins, policy, projects, publicguard, pullkeys, runtime, sanitizer, starts  # noqa: E402
from agentlib.forgeread import ForgeError, _utc  # noqa: E402
from agentlib.forgeroute import Failed, Route  # noqa: E402
from agentlib.forgetickets import NOT_PLANNED, ForgeTickets, digest, said  # noqa: E402
from agentlib.forgewrite import ForgeWrite  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError, api as github_api  # noqa: E402
import tick_github  # noqa: E402

SECONDS = 480               # of a tick; the step's own limit in tick.yml is a little more
OVER_SECONDS = 50 * 60      # of a run of its own: its token for GitHub lives an hour, and so may its job (tick.yml)
MOST_TEXT = 60_000          # what the broker takes (broker/forgewrites.py MAX_TEXT)
MOST_LABELS = 20
MOST_TURNS = 5              # how often one ticket is made anew
COUNTED = 7                 # days after a move in which what is left or still said on GitHub is looked at
EVENTS = ("labeled", "unlabeled", "renamed", "closed", "reopened")
LEDGER = "state"            # the label of the engine's own ledgers (business.yml `labels`)


class Unmoved(Exception):
    """This ticket can't be moved now, and why."""


class Later(Exception):
    """This tick's part is done."""


def key(repo: str, number: int, turn: int, comment: int = 0) -> str:
    """The same in every tick: `turn`, how many of this ticket were made before and had to be made again."""
    return hashlib.sha256(f"reopen/{repo}/{number}/{turn}/{comment}".encode("utf-8")).hexdigest()


def _login(user) -> str:
    """An account GitHub no longer has is its `ghost`, as its own pages say."""
    return str((user or {}).get("login") or "ghost")


def _person(user) -> dict:
    return {"id": int((user or {}).get("id") or 10137), "login": _login(user)}


def read_ticket(gh, org: str, repo: str, number: int) -> dict:
    """All GitHub says of one ticket. Raises Unmoved when it changed while it was read, or isn't whole."""
    first = gh.issue(org, repo, number)
    comments, events = gh.comments(org, repo, number), gh.issue_events(org, repo, number)
    edits, trust = gh.issue_edits(org, repo, number), gh.issue_trust(org, repo, number)
    again = gh.issue(org, repo, number)
    if first.get("state") != "open" or any(first.get(name) != again.get(name) for name in ("updated_at", "state", "comments", "body", "title")):
        raise Unmoved("it changed on GitHub while it was read")
    changed = {row["id"]: row["editors"] for row in trust["comments"]}
    if len(comments) != first.get("comments") or set(changed) != {row["id"] for row in comments}:
        raise Unmoved("not all of its comments could be read")
    author, at = _person(first.get("user")), first["created_at"]
    labels = {label["name"]: label for label in first.get("labels") or []}
    # `after` of a text, `id` of a comment and `last_event` are the forge's, once it is there.
    return {"title": first["title"], "text": origins.opening(number, author["login"], at) + (first.get("body") or ""), "said": first.get("body") or "", "labels": labels,
            "comments": [{"old": row["id"], "text": origins.comment_opening(_login(row.get("user")), row["created_at"]) + (row.get("body") or ""), "said": row.get("body") or "",
                          "author": _person(row.get("user")), "created_at": row["created_at"], "editors": changed[row["id"]]} for row in sorted(comments, key=lambda row: row["id"])],
            "origin": {"author": author, "created_at": at, "seen": again["updated_at"],
                       "edits": [{"editor": edit["editor"], "at": edit["at"], "deleted_at": edit.get("deleted_at")} for edit in edits],
                       "events": [{"event": event["event"], "label": (event.get("label") or {}).get("name"), "by": _login(event.get("actor")), "at": event["created_at"]}
                                  for event in events if event.get("event") in EVENTS]}}


def fits(ticket: dict) -> None:
    if len(ticket["text"]) > MOST_TEXT or any(len(comment["text"]) > MOST_TEXT for comment in ticket["comments"]):
        raise Unmoved(f"a text of it is longer than the {MOST_TEXT:,} characters the broker takes")


class Mover:
    """One repository's. `forge`: the forge's client with nobody asked about origins: it reads what is really there."""

    def __init__(self, cfg, gh, forge, write, route, repo: str, clock=time.monotonic, until: float = float("inf"), elsewhere=lambda: False):
        self.cfg, self.org, self.gh, self.forge, self.write, self.route, self.repo = cfg, cfg.org, gh, forge, write, route, repo
        self.clock, self.until, self.elsewhere = clock, until, elsewhere
        self.moved, self.failed, self._labels, self._deciding = 0, [], set(), decidinglabels.of(cfg)
        # The engine's own account there, by its number: what anybody else wrote is never taken for a copy.
        self.engine = next((number for number, login in cfg.sessions_forge_people.items() if login == cfg.bot_login), None)
        self.late: dict = {}            # filed on GitHub after the last row -> its number here
        self.copies: dict = {}          # what the forge has of the engine's that says it was a ticket on GitHub: its number there -> its state

    def _time(self) -> None:
        if self.clock() >= self.until:
            raise Later()

    def _kept(self, what: str, body: dict) -> None:
        answer = self.route.keep_origin(what, {"repo": self.repo, **body})
        if answer not in ("kept", "same"):
            raise Unmoved(f"the store has another word on it ({answer})")

    # ------------------------------------------------------------ one ticket

    def make(self, number: int, ticket: dict, kept: set) -> dict:
        """The ticket on the forge, and its row. One the last tick was cut short in goes on, if it is still the same and
        nobody else wrote there; else it is made anew, and the last row says which is not one."""
        fits(ticket)
        for name, label in ticket["labels"].items():
            if name not in self._labels and not decidinglabels.decides(name, self._deciding):
                self.write.ensure_label(self.org, self.repo, name, str(label.get("color") or "ededed"), str(label.get("description") or "")[:200])
                self._labels.add(name)
        names = list(ticket["labels"])
        for turn in range(MOST_TURNS):
            self._time()
            # The same key and words: the one that is there already, whatever became of it.
            made = self.write.create_issue(self.org, self.repo, ticket["title"], ticket["text"], names[:MOST_LABELS], key=key(self.repo, number, turn)).get("number")
            if type(made) is not int:
                raise Unmoved("the broker did not say which ticket it made")
            if self.goes_on(made, ticket, kept):
                break
        else:
            raise Unmoved(f"made {MOST_TURNS} times, and each was changed")
        self.copies[made] = "open"
        if names[MOST_LABELS:]:
            self.write.add_labels(self.org, self.repo, made, names[MOST_LABELS:])
        for comment in ticket["comments"]:
            self._time()
            self.write.comment(self.org, self.repo, made, comment["text"], key=key(self.repo, number, turn, comment["old"]))
        row = {"number": made, "kind": "issue", "old": number, "origin": self.read_back(made, ticket)}
        self._kept("keep", row)
        return row

    def goes_on(self, made: int, ticket: dict, kept: set) -> bool:
        """Whether this one can still become the ticket. One that can't must be known at the end by its first line, or
        nothing would say that it is no ticket: without that line it waits for a person to delete it."""
        if made in kept:
            return False
        try:
            self.read_back(made, ticket, whole=False)
            return True
        except Unmoved as error:
            if not origins.OPENED.match(str(self.forge._raw(self.org, self.repo, made)[1].get("body") or "")):
                raise Unmoved(f"{error}, and its first line is gone: delete #{made} there, and it is made anew") from error
            self.copies.setdefault(made, "open")
            return False
        except GitHubError as error:
            if error.status != 404:
                raise
            return False            # deleted

    def read_back(self, made: int, ticket: dict, whole: bool = True) -> dict:
        """What the forge has, held against what was sent: `origin` with the forge's own numbers in it. Not `whole`: as far as it got."""
        path, found = self.forge._raw(self.org, self.repo, made)
        engine, rows = self.engine, self.forge._comments(path, found)
        every = self.forge._all_at_once(f"{path}/timeline")
        if (found.get("state"), found.get("title"), said(found.get("body"))) != ("open", ticket["title"], ticket["text"]) or (found.get("user") or {}).get("id") != engine:
            raise Unmoved(f"what the forge has as #{made} is not what was sent")
        labels = {label["name"] for label in found.get("labels") or []}
        own = sorted(label["name"] for label in found.get("labels") or [] if decidinglabels.decides(label["name"], self._deciding) and not self.forge._organisations(label))
        if own and whole:
            raise Unmoved(f"#{made} on the forge has labels of the repository's own that only count as the organisation's: {', '.join(own)}")
        if labels != set(ticket["labels"]) and (whole or not labels <= set(ticket["labels"])):
            raise Unmoved(f"#{made} on the forge has other labels")
        sent = [comment["text"] for comment in ticket["comments"]]
        if [said(row.get("body")) for row in rows] != (sent if whole else sent[:len(rows)]) or any((row.get("user") or {}).get("id") != engine for row in rows):
            raise Unmoved(f"#{made} on the forge has other comments, or somebody wrote there already")
        ids = {row["id"] for row in rows}
        if ids != {row["id"] for row in every if row.get("type") == "comment"}:
            raise Unmoved(f"the comments of #{made} on the forge and its history are not the same")
        for row in every:
            kind = row.get("type")
            if ((row.get("user") or {}).get("id") != engine and kind in ("label", "change_title", "close", "reopen", "comment")) \
                    or (kind == "label" and str(row.get("body")) != "1") or kind in ("change_title", "close", "reopen"):
                raise Unmoved(f"somebody changed #{made} on the forge already")
        return {**ticket["origin"], "after": digest(found.get("body") or ""), "last_event": max((row["id"] for row in every), default=0),
                "comments": [{"id": row["id"], "old": comment["old"], "author": comment["author"], "created_at": comment["created_at"], "after": digest(row["body"]), "editors": comment["editors"]}
                             for row, comment in zip(rows, ticket["comments"])]}

    # ------------------------------------------------------------ the repository

    def _wanted(self, item: dict) -> bool:
        return "pull_request" not in item and item.get("state") == "open" and not ledger(self.cfg, self.repo, item)

    def _find_copies(self) -> None:
        if self.engine is None:
            raise Unmoved(f"`sessions.forge.people` doesn't say which account there is {self.cfg.bot_login}")
        path = f"{self.forge._home(self.org, self.repo)}/issues"
        for found in self.forge._list(path, "number", None, state="all", type="issues"):
            if (found.get("user") or {}).get("id") == self.engine and origins.OPENED.match(str(found.get("body") or "")):
                self.copies[found["number"]] = found.get("state")

    def _listed(self) -> list:
        return self.gh.paginate(f"repos/{self.org}/{self.repo}/issues", {"state": "all", "sort": "created", "direction": "asc"}, max_pages=400)

    def _ended(self, rows: list, old: dict, twice: list) -> None:
        self._kept("end", {"count": len(rows), "digest": origins.digest_of(rows), "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "old": old, "twice": twice})

    def nothing(self, left: tuple, worked: dict | None) -> str:
        """The last row of a repository that has nothing to bring over, by projects.yml's word (`left`: the open tickets that
        stay). `worked`: `worked_on`'s. Raises Unmoved for whatever says otherwise, and then nothing is written: a person takes
        the line out, and the tickets are moved, or puts right what it says. The store itself takes the row only while it
        has no other of the repository, and for good."""
        rows, end = self.route.origins(self.repo)
        if end is not None:
            return ""
        said = "projects.yml says that nothing is to be brought over (`left_on_github`), and "
        if rows:
            raise Unmoved(f"{said}the session store has {len(rows)} of its tickets from GitHub already")
        self._find_copies()
        if self.copies:
            raise Unmoved(f"{said}{_numbers(self.copies)} on the forge came from there")
        if worked is None:
            raise Unmoved(f"{said}it is not known whether a run ever worked on its tickets there: the session store's Runs ledger was not read")
        if (numbers := worked.get(self.repo.lower())):
            raise Unmoved(f"{said}the session store has runs on its tickets and pull requests there: {_numbers(numbers)}")
        old = {**dict.fromkeys(origins.BECAME, []), "open": list(left)}
        if (listed := self._all_there()) is not None:
            still = [item["number"] for item in listed if item.get("state") == "open" and not ledger(self.cfg, self.repo, item)]
            if (more := set(still) - set(left)):
                raise Unmoved(f"{said}GitHub has {len(still)} open there; not named: {_numbers(more)}")
            old = became(listed)
        self._ended([], old, [])
        return ("nothing to bring over from GitHub" + (f" but {_numbers(left)}, which stay{'s' if len(left) == 1 else ''} there" if left else "")
                + ": its tickets are read from the forge from now on")

    def _all_there(self) -> list | None:
        """Everything GitHub has of it, or None: this company can't read it there, or GitHub has no such repository."""
        if self.gh is None:
            return None
        try:
            listed = self._listed()
            why = short(self.gh, self.org, self.repo, listed)
        except GitHubError as error:
            if error.status != 404:
                raise
            return None
        if why:
            raise Unmoved(why)
        return listed

    def run(self) -> str:
        """What there is to say of it."""
        rows, end = self.route.origins(self.repo)
        if end is not None:
            return ""
        if self.elsewhere():
            return "a run of its own opens them now, and this tick leaves them to it"
        self._find_copies()
        kept = {row["number"] for row in rows}
        now = {row["old"]: row for row in sorted(rows, key=lambda row: row["number"])}          # the newest of each

        def done(item: dict) -> bool:
            """Here as GitHub last had it, and not closed or deleted here since."""
            row = now.get(item["number"])
            return row is not None and row["origin"]["seen"] == item["updated_at"] and self.copies.get(row["number"]) == "open"
        for item in sorted(filter(self._wanted, self.gh.open_items(self.org, self.repo)), key=lambda item: item["number"]):
            if done(item):
                continue
            try:
                self._time()
                now[item["number"]] = row = self.make(item["number"], read_ticket(self.gh, self.org, self.repo, item["number"]), kept)
                rows.append(row)
                self.moved += 1
            except Later:
                return "the next tick goes on"
            except (GitHubError, Unmoved, Failed) as error:
                self.failed.append(f"#{item['number']}: {error}")
        if self.failed:
            return "not all moved: the next tick tries those again"
        while True:
            # Everything GitHub has, read after the last write: one opened, reopened or changed meanwhile is not left out.
            listed = self._listed()
            late = [item["number"] for item in listed if self._wanted(item) and not done(item)]
            if late:
                return f"{len(late)} changed on GitHub meanwhile: the next tick goes on"
            moved = {item["number"]: now[item["number"]]["number"] for item in listed if self._wanted(item)}
            twice = sorted((set(self.copies) | {row["number"] for row in rows}) - set(moved.values()))
            closing = [number for number in twice if self.copies.get(number) == "open"]
            if not closing:
                break
            for number in closing:
                self._time()
                self.write.close_issue(self.org, self.repo, number, "not_planned")
                self.copies[number] = "closed"
        if (why := short(self.gh, self.org, self.repo, listed)):
            raise Unmoved(why)          # the last row is for good: what is not in the list would be lost without a word
        self._ended(rows, became([item for item in listed if item["number"] not in moved]), twice)
        return f"all {len(moved)} are here: its tickets are read from the forge from now on"

    def later(self, now: str | None = None) -> str:
        """What GitHub was told after the last row, for COUNTED days. A ticket is opened here too, and `moved` counts it; the rest is
        named. Its text says who wrote it there, and nothing else does: so it has no label until a person gives it one."""
        rows, end = self.route.origins(self.repo)
        if end is None or not counted(end, now):
            return ""
        seen = {row["old"]: row["origin"]["seen"] for row in rows}
        known, said_there = set(seen).union(*end["old"].values()), []
        for item in sorted(self.gh.paginate(f"repos/{self.org}/{self.repo}/issues", {"state": "all", "since": end["at"], "sort": "created", "direction": "asc"}, max_pages=10), key=lambda item: item["number"]):
            number = item["number"]
            if "pull_request" in item or ledger(self.cfg, self.repo, item):
                continue
            if number in known:
                said_there += [number] if item["updated_at"] > seen.get(number, end["at"]) else []
            elif item.get("state") == "open":
                self._time()
                text = origins.opening(number, _login(item.get("user")), item["created_at"]) + (item.get("body") or "")
                if len(text) > MOST_TEXT:
                    raise Unmoved(f"#{number} is longer than the {MOST_TEXT:,} characters the broker takes")
                # The same key each tick: made once, whatever becomes of it here.
                made = self.write.create_issue(self.org, self.repo, item["title"], text, [], key=key(self.repo, number, 0)).get("number")
                self.late[number] = made
        return ("after the move GitHub was still told something on " + ", ".join(f"#{number}" for number in said_there)) if said_there else ""

    def pulls(self, now: str | None = None) -> str:
        """The count of its pull requests on GitHub at the move, for COUNTED days or until none is left over: what
        merged or was closed in the day before, what its owner opened again from the same branch, and the rest."""
        end = self.route.origins(self.repo)[1]
        if end is None:
            return ""
        if not counted(end, now):
            return ""
        moved = datetime.fromisoformat(end["at"])
        here = {pull["head"]["ref"] for pull in self.forge._all_pulls(self.org, self.repo)}
        merged = closed = again = 0
        left = []
        for pull in self.gh.paginate(f"repos/{self.org}/{self.repo}/pulls", {"state": "all", "sort": "updated", "direction": "desc"}, max_pages=5):
            if pull.get("state") == "open":
                again += pull["head"]["ref"] in here
                left += [pull["number"]] if pull["head"]["ref"] not in here else []
            elif datetime.fromisoformat(pull["closed_at"]) >= moved - timedelta(days=1):
                merged, closed = merged + bool(pull.get("merged_at")), closed + (not pull.get("merged_at"))
        return (f"of its pull requests on GitHub, {merged} merged and {closed} closed in the day before the move, {again} opened again here, {len(left)} left over: "
                + ", ".join(f"#{number}" for number in sorted(left))) if left else ""


# ------------------------------------------------------------ the way back

WRITTEN = re.compile(r"> Written on the lab's forge as #([1-9][0-9]*), ")      # how a ticket taken back starts (`Back.opening`)
SAID, CLOSED = "> Said on the lab's forge:\n\n", "Closed on the lab's forge on "
WAS = re.compile(r"> Moved here from GitHub, where it was #([1-9][0-9]*), ")
AT_GITHUB = 65_000          # what GitHub takes of one text is 65,536


class Taking(GitHub):
    """GitHub's client for the way back: the one that may write about a repository that moved, and there of its tickets alone."""

    def __init__(self, token: str, org: str, repo: str, **more):
        super().__init__(token, leftovers=True, **more)
        self._tickets = re.compile(rf"/repos/{re.escape(org)}/{re.escape(repo)}/issues(?:/[0-9]+(?:/comments)?)?", re.I)

    def _stays(self, method, url, body) -> None:
        base, path = urllib.parse.urlsplit(self.api).path.rstrip("/"), urllib.parse.urlsplit(url).path
        if not self._tickets.fullmatch(path.removeprefix(base)):
            super()._stays(method, url, body)


class Back:
    """What became of a moved repository's tickets on the forge, put down at GitHub before the repository goes back there. The tick reads
    GitHub's own tickets again from then on: one closed on the forge would start again, and one written there would be gone.

    Each step is found again by what it left at GitHub, so a run cut short is run again. With `do` False nothing is written, and `steps`
    are what would be done.

    What was written on the forge was written where only the business reads. So a ticket of it is held, before anything of it is posted,
    to what every text of the engine's is (`held`), and one that doesn't pass is named and stays there. `private`: the repositories
    nobody outside can read."""

    def __init__(self, cfg, gh, forge, route, repo: str, do: bool = False, sleep=time.sleep, private=()):
        self.private, self.public = tuple(sorted({cfg.control_repo, *private} - {repo})), True
        self.cfg, self.org, self.gh, self.forge, self.route, self.repo, self.do, self._sleep = cfg, cfg.org, gh, forge, route, repo, do, sleep
        self.engine = next((number for number, login in cfg.sessions_forge_people.items() if login == cfg.bot_login), None)
        self.steps, self.notes, self.failed, self.old = [], [], [], {}          # `old`: the forge's number -> GitHub's

    def _engines(self, row: dict) -> bool:
        return (row.get("user") or {}).get("id") == self.engine

    def _record(self, row: dict) -> bool:
        """The engine's own records on the forge: the store has them."""
        return self.repo == self.cfg.control_repo and self._engines(row) and moved.is_record(row.get("labels"), moved.RECORDS | {self.cfg.label("state"), self.cfg.label("digest")})

    def words(self, text: str) -> str:
        """A text as GitHub gets it: the numbers of moved tickets as they are there, and nothing in it that the engine reads as a mark of its own:
        the account that posts it is the engine's, whoever wrote it. A name after an @ there may be anybody's at GitHub, so it calls nobody."""
        named = rf"(?<![\w&/.-])((?:(?:{re.escape(self.org)}/)?{re.escape(self.repo)})?)#([0-9]{{6,}})\b"
        text = re.sub(named, lambda found: f"{found.group(1)}#{self.old.get(int(found.group(2)), found.group(2))}", said(text))
        text = re.sub(r"(?s)(```.*?```|`[^`\n]*`)|(?<![\w/.])@(?=\w)", lambda found: found.group(1) or "@\u200b", text)       # in code it calls nobody
        return text.replace("<!--", "&lt;!--")

    def opening(self, row: dict) -> str:
        return f"> Written on the lab's forge as #{row['number']}, by {self.forge._person(row.get('user'))['login']} on {str(row.get('created_at'))[:10]}.\n\n"

    def comments(self, number: int) -> list[str]:
        """What was said on it there, in as few comments as GitHub takes."""
        path, found = self.forge._raw(self.org, self.repo, number)
        out: list = []
        for row in self.forge._comments(path, found):
            part = f"**{self.forge._person(row.get('user'))['login']}, {str(row.get('created_at'))[:10]}:**\n\n{self.words(row.get('body'))}"
            if len(part) + len(SAID) > AT_GITHUB:
                raise Unmoved("a comment on it is longer than GitHub takes")
            if out and len(out[-1]) + len(part) + 7 <= AT_GITHUB:
                out[-1] += "\n\n---\n\n" + part
            else:
                out.append(SAID + part)
        return out

    def held(self, what: str, *texts: str) -> None:
        """Raises, with where it is written down and never the word itself, when a text holds what may not be posted."""
        texts = [text.replace("\u200b", "") for text in texts]          # (`words` puts one after an @)
        hit = "a string shaped like a credential" if any(map(sanitizer.has_secret_shape, texts)) else publicguard.find(self.cfg, *texts, private_repos=self.private) if self.public else ""
        if hit:
            raise Unmoved(f"{what} holds {hit}, so nothing of it is posted" + (" in this public repository" if self.public else ""))

    def _step(self, words: str, act) -> None:
        if self.do:
            act()
            self._sleep(1)          # GitHub asks for a second between writes
        self.steps.append(words)

    def run(self) -> None:
        rows, end = self.route.origins(self.repo)
        if end is None:
            raise Unmoved("its move to the forge has no last row, so its tickets are GitHub's still: there is nothing to take back")
        if self.engine is None:
            raise Unmoved(f"`sessions.forge.people` doesn't say which account there is {self.cfg.bot_login}")
        origins.Origins(self.repo, rows, end)           # raises when what is kept isn't whole
        self.public = policy.repo_public(self.gh.repo(self.org, self.repo))
        twice, kept = set(end["twice"]), {row["number"]: row for row in rows}
        self.old = {number: row["old"] for number, row in kept.items() if number not in twice}
        here = sorted(self.forge._list(f"{self.forge._home(self.org, self.repo)}/issues", "number", None, state="all", type="issues"), key=lambda row: row["number"])
        for row in here:
            # Filed at GitHub after the move, and opened on the forge too (`Mover.later`): it has no row.
            was = WAS.match(str(row.get("body") or "")) if self._engines(row) and row["number"] not in kept and row["number"] not in twice else None
            if was:
                self.old[row["number"]] = int(was.group(1))
        listed = [item for item in self.gh.paginate(f"repos/{self.org}/{self.repo}/issues", {"state": "all", "sort": "created", "direction": "asc"}, max_pages=400) if "pull_request" not in item]
        there = {item["number"]: item for item in listed}
        taken = {int(found.group(1)): item for item in listed if _login(item.get("user")) == self.cfg.bot_login and (found := WRITTEN.match(str(item.get("body") or "")))}
        closed_new = records = 0
        for row in here:
            number, still = row["number"], row.get("state") == "open"
            if number in twice:
                continue
            if self._record(row):
                records += 1
                continue
            try:
                if number in self.old:
                    self.one_moved(row, kept.get(number), there.get(self.old[number]))
                elif still or number in taken:
                    self.one_written(row, taken.get(number))
                else:
                    closed_new += 1
            except (GitHubError, ForgeError, Unmoved) as error:
                self.failed.append(f"#{number} on the forge: {error}")
        self.notes += ([f"{closed_new} written and closed on the forge: they stay there"] if closed_new else []) + ([f"{records} of the engine's own records: the session store has them"] if records else [])

    def one_moved(self, row: dict, kept: dict | None, item: dict | None) -> None:
        old, number = self.old[row["number"]], row["number"]
        if item is None:
            raise Unmoved(f"GitHub's list does not have #{old}, which it was there")
        if row.get("state") == "open":
            if item["state"] != "open":
                self.notes.append(f"#{old} is closed at GitHub and open on the forge (#{number}): it stays closed")
            elif kept is not None and (row.get("comments") != len(kept["origin"]["comments"]) or digest(row.get("body") or "") != kept["origin"]["after"]):
                self.notes.append(f"#{old} is open on both, and was written on on the forge since (#{number}): that stays there")
            if item["state"] == "open" and (names := {label["name"] for label in row.get("labels") or []}) != (has := {label["name"] for label in item.get("labels") or []}):
                self.notes.append(f"#{old} is open on both with other labels: on the forge (#{number}) also {', '.join(sorted(names - has)) or 'none'}, at GitHub also {', '.join(sorted(has - names)) or 'none'}")
            return
        if item["state"] != "open":
            return
        reason = "not_planned" if any(label.get("name") == NOT_PLANNED for label in row.get("labels") or []) else "completed"
        text = f"{CLOSED}{str(_utc(row.get('closed_at')) or row.get('updated_at'))[:10]} (#{number} there), as {reason.replace('_', ' ')}."

        def close():
            if not any(_login(comment.get("user")) == self.cfg.bot_login and str(comment.get("body") or "") == text for comment in self.gh.comments(self.org, self.repo, old)):
                self.gh.comment(self.org, self.repo, old, text)
            self.gh.close_issue(self.org, self.repo, old, reason)
        since = kept is not None and item["updated_at"] != kept["origin"]["seen"]
        self._step(f"close #{old} \"{item['title']}\": {text}" + (" Somebody wrote on it at GitHub since the move." if since else ""), close)

    def one_written(self, row: dict, item: dict | None) -> None:
        number = row["number"]
        if row.get("state") != "open":
            if item["state"] == "open":
                self._step(f"close #{item['number']}, taken back from #{number} on the forge, which was closed since", lambda: self.gh.close_issue(self.org, self.repo, item["number"], "completed"))
            return
        text, comments = self.opening(row) + self.words(row.get("body")), self.comments(number) if row.get("comments") else []
        names = [label["name"] for label in row.get("labels") or []]
        deciding = sorted(name for name in names if decidinglabels.decides(name, decidinglabels.of(self.cfg)))
        if deciding:
            text += f"\n\n> On the forge it had {', '.join(f'`{name}`' for name in deciding)}, which only count when they are given here."
        if len(text) > AT_GITHUB:
            raise Unmoved("its text is longer than GitHub takes")
        if item is None:
            self.held("its title, its text or a label of it", str(row["title"]), text, *names)
            self.held("what was said on it", *comments)

            def file():
                made = self.gh.create_issue(self.org, self.repo, str(row["title"]), text, sorted(set(names) - set(deciding)))
                self.old[number] = made["number"]
                for part in comments:
                    self.gh.comment(self.org, self.repo, made["number"], part)
            self._step(f"file \"{row['title']}\", #{number} on the forge, with {row.get('comments') or 0} comment(s)" + (f", without {', '.join(deciding)}" if deciding else ""), file)
            return
        self.old[number] = item["number"]
        has = [c for c in self.gh.comments(self.org, self.repo, item["number"]) if _login(c.get("user")) == self.cfg.bot_login and str(c.get("body") or "").startswith(SAID)] if comments else []
        self.held("what was said on it", *comments[len(has):])
        for part in comments[len(has):]:
            self._step(f"add to #{item['number']} what was said on #{number} on the forge", lambda part=part: self.gh.comment(self.org, self.repo, item["number"], part))


def _route(broker: str) -> Route:
    return Route(broker, lambda: brokerclient.identity_token(broker))


def lives_there(repo: str) -> bool:
    if repo in [p.name for p in projects.load_homes().projects if p.home == "forge"]:
        return True
    print("::error::No repository of that name lives on the forge (projects.yml). Run this before its `home` goes back: nobody reads its tickets there afterwards.")
    return False


def back(cfg, repo: str, do: bool, gh=None, forge=None, route=None) -> int:
    """0 when all of it is, or would be, at GitHub."""
    if not lives_there(repo):
        return 2
    broker = os.environ.get("AGENT_BROKER_URL", "")
    try:
        route = route or _route(broker)
        forge = forge or ForgeTickets(route.ask, cfg.org, people=cfg.sessions_forge_people)
        private = [p.name for p in projects.load_homes().projects if not p.public] + [name for name in cfg.exclude_repos if re.fullmatch(r"[A-Za-z0-9._-]+", name)]
        one = Back(cfg, gh or Taking(runtime.env("GH_TOKEN"), cfg.org, repo, api=github_api()), forge, route, repo, do, private=private)
        one.run()
    except (GitHubError, ForgeError, Unmoved, Failed, ValueError) as error:
        print(f"::error::{repo}: {error}")
        return 1
    for word, lines in (("done" if do else "would", one.steps), ("note", one.notes)):
        for line in lines:
            print(f"{word}: {' '.join(line.split())[:400]}")
    for line in one.failed:
        print(f"::error::{repo}, {' '.join(line.split())[:400]}")
    print(f"{repo}: {len(one.steps)} step(s) {'done' if do else 'to do, nothing written'}, {len(one.failed)} that can't be.")
    return 1 if one.failed else 0


def counted(end: dict, now: str | None = None) -> bool:
    """Still within COUNTED days of the last row."""
    today = datetime.fromisoformat(now) if now else datetime.now(timezone.utc)
    return today - datetime.fromisoformat(end["at"]) <= timedelta(days=COUNTED)


def unfinished(route, there: list) -> list:
    """Those GitHub still has to be read for: without their last row, or within COUNTED days of it."""
    out = []
    for repo in there:
        try:
            end = route.origins(repo)[1]
        except Failed as error:
            print(f"::warning::{repo}: it is not known whether its tickets are all on the forge: {error}")
            continue
        if end is None or counted(end):
            out.append(repo)
    return out


def _numbers(numbers, most: int = 20) -> str:
    found = sorted(numbers)
    return ", ".join(f"#{number}" for number in found[:most]) + (f" and {len(found) - most} more" if len(found) > most else "")


def worked_on(path: str) -> dict | None:
    """{repository, in lower case: the numbers of GitHub's that the engine's runs were about}, by the Runs ledger's lines this
    tick had from the session store (scripts/ledgers_fetch.py), those of tickets it left out too. None: not read."""
    part = (ledgerread.load_file(path, run=runtime.run_id()) or {}).get("runs")
    lines = part.get("lines") if isinstance(part, dict) else None
    if not isinstance(lines, list) or not all(isinstance(line, dict) and isinstance(line.get("body"), str) for line in lines):
        return None
    out: dict = {}

    def add(repo: str, *numbers) -> None:
        out.setdefault(repo.lower(), set()).update(number for number in numbers if 0 < number < pullkeys.FIRST)
    for line in lines:
        fields = markers.run_fields(line["body"])
        add(fields.get("repo", ""), *(int(fields[name]) for name in ("issue", "pr") if fields.get(name, "").isdigit()))
    for ticket, pulls in (part.get("left") or {}).items():
        repo, _, number = str(ticket).rpartition("#")
        add(repo, *(int(one) for one in (number, *(pulls or ())) if str(one).isdigit()))
    return out


def ledger(cfg, repo: str, item: dict) -> bool:
    """One of the engine's records, which stay on GitHub: those of the control repository, and what is labelled so elsewhere."""
    if repo == cfg.control_repo:
        return moved.is_ours(item, moved.RECORDS | {cfg.label("state"), cfg.label("digest")})
    return cfg.label(LEDGER) in {label["name"] for label in item.get("labels") or []}


def short(gh, org: str, repo: str, listed: list) -> str:
    """Whether GitHub's list of what is open lacks some, by the number GitHub itself keeps of it, pull requests and records included;
    '' when they agree. Until 26 December 2026 the engine's own client would have left all of the control repository's tickets out."""
    has, counts = sum(item.get("state") == "open" for item in listed), gh.repo(org, repo).get("open_issues_count")
    return "" if has == counts else f"GitHub counts {counts} open issues and pull requests there, and its list has {has}"


def became(listed: list) -> dict:
    """What GitHub's own list says of the numbers that did not move."""
    old: dict = {name: [] for name in origins.BECAME}
    for item in listed:
        pull, still = item.get("pull_request"), item.get("state") == "open"
        old[("open" if still else "not_planned" if item.get("state_reason") in ("not_planned", "duplicate") else "completed") if pull is None
            else "open_pulls" if still else "merged" if pull.get("merged_at") else "closed"].append(item["number"])
    return {name: sorted(set(numbers)) for name, numbers in old.items()}


def check(cfg, gh, repo: str) -> int:
    """Can every open ticket be moved as it is? Reads GitHub alone."""
    bad, comments, good = 0, 0, 0
    listed = gh.open_items(cfg.org, repo)
    if (why := short(gh, cfg.org, repo, listed)):
        bad += 1
        print(why)
    for item in listed:
        if "pull_request" in item or ledger(cfg, repo, item):
            continue
        try:
            ticket = read_ticket(gh, cfg.org, repo, item["number"])
            fits(ticket)
        except (GitHubError, Unmoved) as error:
            bad += 1
            print(f"#{item['number']}: {error}")
            continue
        good, comments = good + 1, comments + len(ticket["comments"])
    print(f"{good} ticket(s) with {comments} comment(s) can be moved, {bad - bool(why)} can't.")
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    cfg = config.load()
    if len(argv) == 2 and argv[0] == "check":
        return check(cfg, runtime.github_from_env("GH_TOKEN", leftovers=True), argv[1])
    if len(argv) in (2, 3) and argv[0] == "which" and argv[2:] in ([], ["over"]):
        # `over` does what each tick does by itself, only longer. The way back writes at GitHub, and is a person's to start.
        if argv[2:] == ["over"]:
            pass
        elif ACTIONS_BOT in (runtime.env("GITHUB_ACTOR"), runtime.env("GITHUB_TRIGGERING_ACTOR")):
            runtime.fail("The way back is started by a person (allowed_actors in business.yml), never by a workflow's own token.")
        else:
            runtime.require_actor(cfg)
        owner, _, repo = argv[1].rpartition("/")
        if owner.lower() not in ("", cfg.org.lower()) or not lives_there(repo):
            return 2
        runtime.set_output("repo", repo)
        return 0
    if len(argv) in (2, 3) and argv[0] == "back" and argv[2:] in ([], ["do"]):
        return back(cfg, argv[1], argv[2:] == ["do"])
    if len(argv) == 2 and argv[0] == "over":
        return over(cfg, argv[1])
    if argv:
        print(__doc__)
        return 2
    began, reads = time.monotonic(), lambda token: GitHub(token, api=github_api(), leftovers=True)
    try:
        moved_ones = [p for p in projects.load_homes().projects if p.home == "forge"]
        there, left = [p.name for p in moved_ones], {p.name: p.left_on_github for p in moved_ones if p.left_on_github is not None}
        if not there:
            return 0
        broker = os.environ.get("AGENT_BROKER_URL", "")
        route = _route(broker)
        forge = ForgeTickets(route.ask, cfg.org)
        write, token = ForgeWrite(broker, brokerclient.identity_token), runtime.env("GH_TOKEN")
        if token or not brokerclient.on_forge():
            return move(cfg, reads(token), forge, write, route, there, began + SECONDS, left, elsewhere=lambda: under_way(cfg, reads(token)))
        # The forge has no key of a GitHub App, and once nothing is left to read there, GitHub is not asked.
        there = unfinished(route, there)
    except (projects.ProjectsError, Failed, ValueError) as error:
        print(f"::warning::No tickets are opened again on the forge: {error}")
        return 0
    # One that has nothing there is asked for by itself: a token for all of them is refused for one GitHub doesn't know.
    for names in filter(None, ([repo for repo in there if repo not in left], *([repo] for repo in there if repo in left))):
        lent = ""
        try:
            lent = tick_github.moved_token(cfg, names)
            gh = reads(lent)
        except (tick_github.NoRead, ValueError) as error:
            if names[0] not in left or not getattr(error, "never", False):
                print(f"::warning::No tickets are opened again on the forge: {error}")
                continue
            gh = None
        try:
            move(cfg, gh, forge, write, route, names, began + SECONDS, left)
        finally:
            tick_github.give_back(lent)
    return 0


def under_way(cfg, gh) -> bool:
    """Does a run of its own open tickets now (`over`)? Two at once would do no harm that isn't put right, each write
    has its key, but they would hold each other up. Not known: no."""
    try:
        return any(run.get("status") != "completed" and not starts.a_tick(run) for run in gh.workflow_runs(cfg.org, cfg.control_repo, "tick.yml"))
    except GitHubError as error:
        print(f"::warning::whether a run of its own opens tickets now could not be read ({error.status})")
        return False


def over(cfg, repo: str) -> int:
    """One repository's, in a run that does nothing else. What is left then, the next one or the ticks do."""
    began, broker = time.monotonic(), os.environ.get("AGENT_BROKER_URL", "")
    if not lives_there(repo):
        return 2
    if repo in [p.name for p in projects.load_homes().projects if p.left_on_github is not None]:
        print(f"::error::projects.yml says that nothing of {repo} is to be brought over (`left_on_github`)")
        return 2
    route = _route(broker)
    gh = GitHub(runtime.env("GH_TOKEN"), api=github_api(), leftovers=True)
    return move(cfg, gh, ForgeTickets(route.ask, cfg.org), ForgeWrite(broker, brokerclient.identity_token), route, [repo], began + OVER_SECONDS)


def move(cfg, gh, forge, write, route, there: list, until: float, left: dict | None = None, elsewhere=lambda: False) -> int:
    """`gh` None: GitHub can't be read for these, and `left` has each."""
    left = left or {}
    for repo in there:
        mover, words = Mover(cfg, gh, forge, write, route, repo, until=until, elsewhere=elsewhere), None
        try:
            words = mover.nothing(left[repo], worked_on(os.path.join(runtime.env("RUNNER_TEMP", "/tmp"), "ledgers.json"))) if repo in left else mover.run()
            for more in () if words or gh is None else (mover.later(), mover.pulls()):
                if more:
                    print(f"::warning::{repo}: {more}")
            if mover.late:
                print(f"::warning::{repo}: filed on GitHub after the move, and opened here without their history: "
                      + ", ".join(f"#{old} is {new}" for old, new in sorted(mover.late.items())) + ". A person reads each and labels it.")
        except Later:
            words = "the next tick goes on"
        except (GitHubError, ForgeError, Unmoved, Failed) as error:
            # With `words` the row is there, and what failed is the look at what GitHub was told since. A company that is shown no such
            # repository there (`Mover._all_there`) has nothing to look at, at any tick.
            if words is None or repo not in left:
                print(f"::warning::{repo}: " + ("its last row is not kept, so nothing of it is read" if repo in left else "its tickets are not all on the forge yet") + f": {error}")
            elif isinstance(error, ForgeError) or getattr(error, "status", None) != 404:
                print(f"::warning::{repo}: what GitHub was told of it since the move is not known this tick: {error}")
            words = words or ""
        for line in mover.failed[:20]:
            print(f"::warning::{repo}{line}")
        if words or mover.moved:
            print(f"{repo}: {mover.moved} ticket(s) opened again; {words}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
