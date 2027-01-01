"""Plan's reads asked a few at a time, ahead of the code that asks them.

Plan asks GitHub one question after another, about 0.4 s each: in the round
of 2026-12-22 19:26 UTC, 352 of Plan's 405 seconds were spent waiting for 889
answers. Most questions depend on an earlier answer, but some are known
before they are asked: every pull request of the agents' that the round
handles is first read whole (`pull`), in the order of the list. Those are
asked here up to WORKERS at once, for the next WORKERS items of the list, so
each is answered by the time the code reaches it.

What stays the same, by construction:

  * the questions: only one the code asks next, for an item it is about to
    handle, is asked ahead; each is asked once, and the code then takes that
    answer instead of asking again (`answer`);
  * the answers and their order: the code still handles one item after
    another and decides from the same answer; the plan is the same plan;
  * the counts: the same client asks, so the cost line counts each call
    once, as before (agentlib/github.py counts under its lock);
  * how it stops: a question asked ahead that fails is met by the code as
    its own answer (the same refusal, rate limit, Plan's deadline or silent
    GitHub, raised where the code asked), never kept, and nothing more is
    asked ahead (`stopped`; what was asked and not begun is cancelled): so a
    GitHub that is gone is given up on once, not once a worker. A client
    that ran out (its `exhausted`) refuses every further question unsent.
"""

from __future__ import annotations

import collections
import concurrent.futures
import re
import threading
import time

__all__ = ["AskAhead", "Place", "ReadAhead", "WORKERS"]

# Questions at once. GitHub's own guide keeps a client well under its limit
# on requests at the same time; at about 0.4 s each, 4 at once is about 600 a
# minute, and leaves room for the work runs' own calls.
WORKERS = 4


class ReadAhead:
    """`ask(name, *args)` starts `gh.<name>(*args)` on a worker; `answer`
    returns that answer once, or asks itself when none was asked, it is not
    done yet and failed, or asking ahead has stopped."""

    def __init__(self, gh, workers: int = WORKERS, reads: tuple = ("pull",)):
        self._gh, self._reads = gh, tuple(reads)
        self._lock = threading.Lock()
        self._futures: dict = {}
        self.stopped: BaseException | None = None
        self.asked = self.taken = 0
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, int(workers)), thread_name_prefix="plan-ahead")

    def ask(self, name: str, *args) -> None:
        if name not in self._reads:
            raise ValueError(f"{name} is not a read asked ahead")
        key = (name, args)
        with self._lock:
            if self.stopped is not None or key in self._futures or getattr(self._gh, "exhausted", None) is not None:
                return
            self.asked += 1
            self._futures[key] = self._pool.submit(getattr(self._gh, name), *args)

    def answer(self, name: str, *args):
        key = (name, args)
        with self._lock:
            future = self._futures.pop(key, None)
        if future is not None and not future.cancelled():
            try:
                found = future.result()
            except concurrent.futures.CancelledError:
                pass
            except BaseException as error:
                # The question was asked once, and this is its answer: the code meets it as it would have,
                # and nothing more is asked ahead. Never kept: a later ask goes to GitHub again.
                self._stop(error)
                raise
            else:
                self.taken += 1
                return found
        return getattr(self._gh, name)(*args)

    def _stop(self, error: BaseException) -> None:
        with self._lock:
            if self.stopped is None:
                self.stopped = error
            pending = list(self._futures.values())
        for future in pending:
            future.cancel()

    def close(self) -> None:
        """Nothing more is asked; what was asked and not taken is waited for and dropped."""
        with self._lock:
            if self.stopped is None:
                self.stopped = StopIteration("closed")
            pending, self._futures = list(self._futures.values()), {}
        for future in pending:
            future.cancel()
        self._pool.shutdown(wait=True)


# ------------------------------------------------------------ the last Plan's questions

# Asking ahead what the last full Plan asked (`AskAhead`).
# Questions at once and the most asked and not yet taken. Replayed on the rounds of 2026-12-23, more of either gained nothing.
ASK_WORKERS = 6
ASK_WINDOW = 24
# Unused answers, at most: this share of the round's calls (plus ASK_SLACK at its start), and never more than ASK_LEFT of what is left
# of the hour's allowance, so that a short hour goes to the code's own questions. Past it nothing more is asked ahead until the code has
# taken some, or the hour is new.
ASK_SHARE = 0.12
ASK_SLACK = 20
ASK_LEFT = 0.06
# This client's calls in any minute past which nothing is asked ahead for the moment. GitHub takes 900 points a minute for REST and 2,000
# for GraphQL, one a read (docs.github.com, "Rate limits for the REST API", read 2026-12-23); the runs' own calls come out of the same.
ASK_A_MINUTE = 450
# An answer asked ahead is used this many seconds; after that the code asks itself.
ASK_KEEPS = 120.0
# After a question GitHub refused for its limits or didn't answer: this long nothing is asked ahead, twice as long each time after.
ASK_PAUSE = 60.0
# How far apart two questions of the last Plan may stand and still be the same stretch of it, and how many must follow each other
# somewhere else in it before the code is taken to be there (`Place`).
ASK_NEAR = 60
ASK_SURE = 3
# The most questions a Plan keeps for the next one (agentlib/kept.py `questions`).
MAX_QUESTIONS = 5000

# Questions that seldom come back in the next round (0 to 36% of them on 2026-12-23, the others 74 to 100%): what lies between two commits,
# a file or a branch at one, what changed since a time.
_SELDOM = re.compile(r"/compare/|/contents/|/branches/|/pulls/[0-9]+/files|/rate_limit$|[?&](?:since|after|created)=")
_ONE_ISSUES_NEW = re.compile(r"/issues/[0-9]+/comments[?].*since=")
# Those the kept answers may spare (agentlib/kept.py `without_asking`), once a list the code reads first has shown that nothing changed:
# asked before that list they would be asked for nothing, and for the whole round.
_AFTER_A_LIST = ("comments", "issue", "list")
# An issue or a pull request, or a list of open ones: the title and labels whose events (_EVENTS) say who changed them.
_TEXT = re.compile(r"^(?P<at>.*/repos/[^/]+/[^/]+|.*/repositories/[0-9]+)/(?:issues|pulls)(?:/(?P<n>[0-9]+))?(?:[?](?!.*state=closed).*)?$")
_EVENTS = re.compile(r"^(?P<at>.*/repos/[^/]+/[^/]+|.*/repositories/[0-9]+)/issues/(?P<n>[0-9]+)/events(?:[?]|$)")


class Place:
    """Where the code is in the last Plan's list of questions, and which one comes next.

    A round asks nearly the same in nearly the same order: whole stretches stand elsewhere, some questions are gone and some are new. Until
    2026-12-23 the place was wherever the last question had stood, so one asked much earlier than last time (a run's record, at place
    1,550 of 1,649) made everything before it count as passed: 59 to 95 questions were asked ahead in a round of 1,100. Now a question
    from elsewhere moves nothing until ASK_SURE of them have followed each other there, and what was jumped over is still to come."""

    def __init__(self, urls: list, may=lambda url: True):
        self.urls, self.at, self.moves = urls, -1, 0
        self._places: dict = {}
        for index, url in enumerate(urls):
            self._places.setdefault(url, []).append(index)
        self._open = [True] * len(urls)             # not asked by the code yet
        self._may = [bool(may(url)) for url in urls]
        self._there, self._followed = None, 0

    def met(self, url: str) -> int | None:
        """The code asks this: which question of the list it is, or None."""
        places = [i for i in self._places.get(url, ()) if self._open[i]]
        if not places:
            return None

        def after(at):
            return next((i for i in places if at is not None and at < i <= at + ASK_NEAR), None)
        here, there = after(self.at), after(self._there)
        if here is not None:
            found = self.at = here
            self._there = None
        elif there is not None:
            found = self._there = there
            self._followed += 1
            if self._followed >= ASK_SURE:
                self.at, self._there, self.moves = there, None, self.moves + 1
        else:
            found = self._there = next((i for i in places if i > self.at), places[0])
            self._followed = 1
        self._open[found] = False
        return found

    def next(self) -> int | None:
        """The next one from here that nobody has asked."""
        for index in range(self.at + 1, len(self.urls)):
            if self._open[index] and self._may[index]:
                return index
        return None

    def asked(self, index: int) -> None:
        self._may[index] = False

    def passed(self, index: int) -> bool:
        return index <= self.at - ASK_NEAR


class AskAhead:
    """The last full Plan's plain reads (the GET addresses it asked), asked again a few at once a little ahead of where this round is
    in that list (`Place`).

    The same answers make the same plan: what is taken is GitHub's answer to exactly that question, read through the client's whole path
    (the kept ETags, a 304, the runs listing); the code goes on as it would have with that answer. Each answer is used in this round only,
    once, and within ASK_KEEPS seconds. Never asked ahead: a write, anything with another `Accept`, a GraphQL query. Of those, who wrote
    and edited a ticket (`issue_trust`, `issue_edits`) are the most, and they must not be: read before the text they vouch for, they would
    miss an edit made in between. An answer the code does not take is an unused call, counted (`unused`) and kept under a share.

    A question asked ahead that fails is raised where the code asks it (once, never kept). GitHub's plain refusals (a file not there, a
    branch gone) are answers like any other. After a limit, a server error or no answer nothing is asked ahead for ASK_PAUSE seconds,
    and twice as long after the next one. Until 2026-12-23 the first such failure, and an allowance under a quarter, ended it for the round."""

    def __init__(self, gh, urls, workers: int = ASK_WORKERS, clock=time.monotonic):
        self._gh, self._clock = gh, clock
        self.urls = [u for u in list(urls)[:MAX_QUESTIONS] if isinstance(u, str) and u.startswith(str(getattr(gh, "api", "")) + "/")]
        self.place = Place(self.urls, lambda url: _ONE_ISSUES_NEW.search(url) or not _SELDOM.search(url))
        self._lock = threading.Lock()
        self._futures: dict = {}        # the question's place -> its future
        self._waiting: dict = {}        # url -> its places asked ahead and not taken, in order
        self._made: dict = {}           # place -> the calls it made (none for an answer that needed no asking)
        self._turn = 0                  # questions asked ahead so far, and place -> which of them it was
        self._turns: dict = {}
        self._stale: set = set()        # places whose answer is older than the text it is about (`_text_read`)
        self.asked = self.used = 0      # calls made ahead, and those of them whose answer the code took
        self._waste = 0                 # answers that came and were too old when the code asked
        self.new = 0                    # questions of the code's that the list has not
        self.closed = False
        self._until, self._pause, self.pauses = 0.0, ASK_PAUSE, {}
        self._minute: collections.deque = collections.deque()          # (when, the client's calls by then)
        self._waited = 0.0
        self.worker = threading.local()
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, int(workers)), thread_name_prefix="plan-ask-ahead")

    @property
    def unused(self) -> int:
        return self.asked - self.used

    def start(self) -> "AskAhead":
        """On, and the client's own (`gh.ahead`) before the first question: the client tells the calls made here by it."""
        self._gh.ahead = self
        with self._lock:
            self._fill()
        return self

    # -------------------------------------------------------- whether to ask, under the lock

    def _calls(self) -> int:
        return max(int(getattr(self._gh, "calls", 0) or 0), 0)

    def _left(self) -> int | None:
        """What is left of the hour's allowance for plain reads, as GitHub last said; None when it hasn't."""
        try:
            return int(self._gh.rate["core"]["remaining"])
        except (AttributeError, KeyError, TypeError, ValueError):
            return None

    def _room(self) -> bool:
        """May one more answer turn out unused? Those the code has passed count, and so do those too old to use."""
        gone = sum(1 for index in self._futures if self.place.passed(index)) + self._waste
        left, most = self._left(), ASK_SHARE * self._calls() + ASK_SLACK
        return gone < (most if left is None else min(most, ASK_LEFT * left))

    def _busy(self, now: float) -> bool:
        """Has this client made ASK_A_MINUTE calls in the last minute, with those under way?"""
        calls = self._calls()
        if not self._minute or now - self._minute[-1][0] >= 1.0:
            self._minute.append((now, calls))
        while len(self._minute) > 1 and now - self._minute[1][0] >= 60.0:
            self._minute.popleft()
        return calls - self._minute[0][1] + sum(1 for f in self._futures.values() if not f.done()) >= ASK_A_MINUTE

    def _rest(self, why: str) -> None:
        self.pauses[why] = self.pauses.get(why, 0) + 1
        self._until, self._pause = self._clock() + self._pause, 2 * self._pause

    def _fill(self) -> None:
        now = self._clock()
        waited = float(getattr(self._gh, "limit_waited", 0.0) or 0.0)
        if waited > self._waited:
            self._waited = waited
            self._rest("GitHub's limit")
        while not self.closed and now >= self._until and getattr(self._gh, "exhausted", None) is None:
            if sum(1 for index in self._futures if not self.place.passed(index)) >= ASK_WINDOW or not self._room() or self._busy(now):
                return
            index = self.place.next()
            if index is None:
                return
            self.place.asked(index)
            url, kept = self.urls[index], getattr(self._gh, "kept", None)
            if kept is not None and kept.kind(url) in _AFTER_A_LIST:
                continue
            self._waiting.setdefault(url, []).append(index)
            self._turn += 1
            self._turns[index] = self._turn
            self._futures[index] = self._pool.submit(self._ask, url, index)

    def _text_read(self, url: str, turn: int) -> None:
        """The code has an issue or a pull request as question `turn` gave it: who changed its title or labels is told only by events asked for after it
        (planner.py: "its title was changed by ..."), so those asked before are not used."""
        text, kept = _TEXT.match(url), getattr(self._gh, "kept", None)
        if text is None or kept is not None and kept.kind(url) == "list":           # the ledgers' own issues
            return
        for index in self._futures:
            events = _EVENTS.match(self.urls[index]) if self._turns[index] < turn else None
            if events and text["n"] in (None, events["n"]) and (events["at"] == text["at"] or "/repositories/" in text["at"] + events["at"]):
                self._stale.add(index)          # a later page names its repository by a number: any may be the one

    def wrote(self) -> None:
        """The code sent a write: what was asked ahead before it is not used."""
        with self._lock:
            self._stale.update(self._futures)

    # -------------------------------------------------------- one question

    def _ask(self, url: str, index: int):
        """On a worker: (the answer, when it came)."""
        self.worker.on, self.worker.calls = True, 0
        try:
            return self._gh._read_whole(url), self._clock()
        finally:
            with self._lock:
                self._made[index] = self.worker.calls
                self.asked += self.worker.calls
            self.worker.on = False

    def take(self, url: str):
        """GitHub's answer to `url` asked ahead, or None: ask it yourself."""
        if getattr(self.worker, "on", False):
            return None
        with self._lock:
            found = self.place.met(url)
            places = self._waiting.get(url)
            index = None if not places else places.pop(places.index(found) if found in places else 0)
            if places is not None and not places:
                del self._waiting[url]
            future = self._futures.pop(index, None)
            if found is None:
                self.new += 1
            self._text_read(url, self._turn + 1 if future is None else self._turns[index])
            stale = index in self._stale
            if future is None:
                self._fill()
                return None
        began = time.monotonic()
        try:
            answer, came = future.result()
        except concurrent.futures.CancelledError:
            return None                         # called off before it ran: no call was made
        except BaseException as error:
            with self._lock:
                self.used += self._made.pop(index, 0)       # its answer is this failure, met by the code as its own would be
                status = getattr(error, "status", None)
                if type(error).__name__ == "RateLimited" or isinstance(status, int) and (status in (0, 429) or status >= 500):
                    self._rest(f"{type(error).__name__} {status}")
                self._fill()
            raise
        finally:
            self._gh.wait_seconds = float(getattr(self._gh, "wait_seconds", 0.0) or 0.0) + time.monotonic() - began
        with self._lock:
            made = self._made.pop(index, 0)
            old = stale or self._clock() - came > ASK_KEEPS
            if old:
                self._waste += made
            else:
                self.used += made
            self._fill()
        if made and not old:
            self._gh._took(url)
        return None if old else answer

    def close(self) -> dict:
        """Nothing more is asked ahead; the counts for the round's cost line."""
        with self._lock:
            self.closed = True
            for future in self._futures.values():
                future.cancel()
            self._futures, self._waiting = {}, {}
        self._pool.shutdown(wait=True)
        return {"questions": len(self.urls), "asked": self.asked, "used": self.used, "unused": self.unused, "new": self.new,
                "moves": self.place.moves, "stopped": ", ".join(f"{why} ({count})" for why, count in sorted(self.pauses.items()))}


# Asking the last full Plan's questions ahead, on (scripts/plan.py). Off: every read as before.
ASK_AHEAD = True
