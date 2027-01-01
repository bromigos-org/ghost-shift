"""The clock of a tick on the lab's forge (docs/events.md, "The forge's
clock"; docs/security.md, "Whose tick counts").

GitHub's tick is started by heartbeat.yml, a chain of runs at GitHub. A tick
on the forge must not need GitHub, so its clock is here: for each business
whose switch says `forge` (ticks.py), the broker starts the tick's file on
the forge

  * at once when the bell rang (webhook.py `Wakes`: a Plane event, the lead,
    a person's choice, the desk, an event), at most every two minutes, and
  * when none was started for EVERY_SECONDS,

unless one already waits to run: it will read everything as it is then. A
running one may have read too early, so for a bell one more is started to
wait behind it. The forge's own schedule in the file stays as the net under
this.

It starts it as the forge's engine account (forgewake.py `account`, held
already for the mirrors), the one account whose dispatch counts as the tick
(forgeid.py). It sends the file's name and the branch, never a word from
anywhere, and the tick decides everything itself.

A dead tick must not depend on the tick. A lab alarm becomes a ticket for the
ghosts, and without a tick no ghost takes one up. So when the broker has let
no tick in for DEAD_SECONDS, it starts one itself, once, whatever the forge's
list of runs says. If none came TRIED_SECONDS later either, one must-see line
goes to the company's channel (`keeper.notice`, kind `tick_missing`): since
when, and what was tried. Once a silence, asked again until the store took
it. What was tried and told is kept over a restart (ticks.py `Doors`). A tick the forge skipped is one
somebody switched off (AGENTS_ENABLED): nothing is started for that
reason and nothing is said. The usual start every ten minutes goes on (the
forge skips it too), so the tick is back soon after it is switched on. A
broker without an account on the forge can't see that, and says so once.

When the forge's list of runs can't be read, the start is made all the same:
two ticks take turns (the file's concurrency group), and none is worse.

Ticks that come and then fail are told too (kind `tick_failing`): once when
the newest three that finished all failed. And the shift doctor files its
digest where its tick runs, so the tick keeper asks here for the newest one
(`digest`).

A business whose switch is another word has no clock here: the switch is read
at the broker's start, and turning it is a new start. Standard library only.
"""

from __future__ import annotations

import base64
import json
import threading
import time
import urllib.parse
from datetime import datetime

import forgewake  # beside this file

__all__ = ["TickClock", "FAILING_KIND", "stored", "Clocked", "clocked", "EVERY_SECONDS", "DEAD_SECONDS", "TRIED_SECONDS", "NOTICE_KIND"]

EVERY_SECONDS = 600             # business.yml `limits.tick_minutes`, its default
DEAD_SECONDS = 50 * 60         # longer than ticks.py HANDOVER_SECONDS and one tick more
TRIED_SECONDS = 10 * 60
BELL_SECONDS = 120              # the bell starts no more than one in this time
SKIPPED_SECONDS = 3 * EVERY_SECONDS     # a skipped run older than this says nothing of now
RETRY_SECONDS = 60              # after a start the forge did not take
LOOK_SECONDS = 30               # the longest wait on the bell
TIMEOUT_SECONDS = 10
MAX_ANSWER = 2 * 1024 * 1024
PAGE = 20
NOTICE_KIND = "tick_missing"
FAILING_KIND = "tick_failing"
FAIL_RUNS = 3                   # as tickkeeper.py counts GitHub's: the newest finished ticks, all failed
WAITING = ("waiting", "blocked", "queued", "pending")


class Clocked:
    """One business's tick on its forge: the API, the repository, the file, the branch."""

    def __init__(self, url: str, repository: str, file: str, branch: str):
        self.url, self.repository, self.file, self.branch = url, repository, file.rsplit("/", 1)[1], branch


def clocked(settings, forges: dict) -> dict:
    """{business: Clocked} for each whose switch says `forge`. One whose forge
    the events configuration doesn't name (`forges`) has a clock that can't
    start a tick (the sandbox, which has no account on the forge it lives on:
    there the file's own schedule starts it), and is watched all the same."""
    out = {}
    for business in settings.businesses:
        if business.tick.side != "forge":
            continue
        for repository in business.forge.repositories:
            for file in repository.routes.get("tick", ()):
                out[business.name] = Clocked(forges.get(business.name, ""), repository.repository, file, repository.branch)
    return out


def _at(text) -> float:
    """A run's time as the forge writes it; 0.0 when it is none."""
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return 0.0


def stored(receipts) -> bool:
    """True when the store holds the one event sent, from now or from before today: a refusal comes with a 200 too."""
    return isinstance(receipts, list) and len(receipts) == 1 and isinstance(receipts[0], dict) and receipts[0].get("status") in ("appended", "duplicate", "conflict")


class TickClock:
    def __init__(self, business: str, tick: Clocked, forge_dir: str, wakes, doors, http, log, notice, clock=time.time):
        """`doors`: ticks.py `Doors`, which knows when the broker last let
        this business's tick in, and what this clock did about a dead one.
        `notice(line, kind)`: one must-see line; True when the store took it."""
        self.business, self.tick, self.forge_dir, self.wakes = business, tick, forge_dir, wakes
        self.doors, self.http, self.log, self.notice, self.clock = doors, http, log, notice, clock
        self.started = clock() - EVERY_SECONDS + 2 * LOOK_SECONDS     # soon after the broker's start, when it listens
        self.retry_at = 0.0
        self.owed: set = set()          # bells whose tick is not started yet
        self.said = ""
        self.failing = 0                # the first run of the failing streak that was told

    # ------------------------------------------------------------- the forge

    def ask(self, method: str, path: str, body: dict | None = None) -> tuple:
        """(status, answer) of one call on the tick's repository; 0 without the account, -1 when the forge is away."""
        found = forgewake.account(self.forge_dir, self.business) if self.tick.url else None
        if found is None:
            return 0, None
        auth = base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode()
        headers = {"Authorization": f"Basic {auth}", "Accept": "application/json", "User-Agent": "agent-broker", "Content-Type": "application/json"}
        try:
            status, raw = self.http(method, f"{self.tick.url}/api/v1/repos/{self.tick.repository}/{path}", headers,
                                    None if body is None else json.dumps(body).encode(), TIMEOUT_SECONDS)
        except OSError:
            return -1, None
        try:
            return status, json.loads(raw[:MAX_ANSWER]) if raw else None
        except ValueError:
            return status, None

    def runs(self) -> list | None:
        """The tick's newest runs on its branch, newest first; None when they can't be read."""
        status, answer = self.ask("GET", f"actions/runs?limit={PAGE}&workflow_id={self.tick.file}")
        found = answer.get("workflow_runs") if status == 200 and isinstance(answer, dict) else None
        if not isinstance(found, list):
            return None
        ours = [r for r in found if isinstance(r, dict) and r.get("workflow_id") == self.tick.file and r.get("prettyref") == self.tick.branch and isinstance(r.get("id"), int)]
        return sorted(ours, key=lambda r: r["id"], reverse=True)

    def start(self, why: str) -> bool:
        status, _answer = self.ask("POST", f"actions/workflows/{self.tick.file}/dispatches", {"ref": self.tick.branch})
        good = status in (200, 201, 204)
        self.say("started" if good else {0: "no_account", -1: "forge_away", 401: "forge_refused", 403: "forge_refused", 404: "no_such_file"}.get(status, "forge_error"),
                 why=why, status=status, always=good)
        return good

    def say(self, result: str, always: bool = False, **more) -> None:
        """A line for each start, and for each change of what stands in its way."""
        if always or result != self.said:
            self.log(event="tick_clock", result=result, business=self.business, **more)
        self.said = result

    # -------------------------------------------------------------- the clock

    def step(self) -> None:
        """Wait for the bell, at most LOOK_SECONDS, then do what is due."""
        woken, because = self.wakes.wait(self.business, LOOK_SECONDS, listener="clock")
        if woken:
            self.owed |= set(because)
        now = self.clock()
        if self.dead(now):
            return
        if now < self.retry_at or not (now - self.started >= EVERY_SECONDS or self.owed and now - self.started >= BELL_SECONDS):
            return
        runs = self.runs() or []
        self.watch_failing(runs)
        if any(run.get("status") in WAITING for run in runs):
            self.say("one_waits")
            self.started, self.owed = now, set()
            return
        if not self.owed and any(run.get("status") == "running" for run in runs):
            self.say("one_runs")
            self.started = now
            return
        if self.start("bell: " + ", ".join(sorted(self.owed)) if self.owed else "due"):
            self.started, self.owed = now, set()
        else:
            self.retry_at = now + RETRY_SECONDS

    def watch_failing(self, runs: list) -> None:
        ended = [run for run in runs if run.get("status") in ("success", "failure")]
        streak = next((ended[:n] for n, run in enumerate(ended) if run["status"] == "success"), ended)
        if len(streak) < FAIL_RUNS:
            if ended:
                self.failing = 0
            return
        if self.failing:
            return
        line = f"The ghosts' tick came and failed {len(streak)} times in a row on our forge, so no new work starts. The newest is run {streak[0]['id']}."
        self.log(event="tick_clock", result="failing", business=self.business, failed=len(streak), run=streak[0]["id"])
        if self.notice(line, FAILING_KIND):
            self.failing = streak[-1]["id"]

    def digest(self, schedule: str) -> tuple | None:
        """(number, created at) of the newest digest a schedule filed on the forge; (None, None) without one, None when it can't be read."""
        status, answer = self.ask("GET", f"issues?state=all&type=issues&limit=10&labels={urllib.parse.quote('schedule:' + schedule, safe='')}")
        if status != 200 or not isinstance(answer, list):
            return None
        found = [(issue["number"], _at(issue.get("created_at"))) for issue in answer if isinstance(issue, dict) and isinstance(issue.get("number"), int)
                 and {"digest", "schedule:" + schedule} <= {label.get("name") for label in issue.get("labels") or [] if isinstance(label, dict)}]
        return max((entry for entry in found if entry[1]), key=lambda entry: entry[1], default=(None, None))

    def silent(self, now: float) -> float:
        """Seconds since a tick was last let in, or since the tick counts here."""
        return now - self.doors.heard(self.business, "forge")

    def dead(self, now: float) -> bool:
        """No tick for too long: one start of our own, then one line. True when it started one now."""
        tried = self.doors.tried(self.business)
        if tried is not None and self.doors.heard(self.business, "forge") > tried[0]:
            self.log(event="tick_clock", result="tick_came_back", business=self.business, told=tried[2])
            tried = self.doors.tried(self.business, None)
        if self.silent(now) < DEAD_SECONDS or tried is not None and (tried[2] or now - tried[0] < TRIED_SECONDS):
            return False
        runs = self.runs()
        if runs and runs[0].get("status") == "skipped" and now - _at(runs[0].get("created")) < SKIPPED_SECONDS:
            self.say("switched_off")
            self.doors.tried(self.business, None)
            return False
        if self.silent(now) < DEAD_SECONDS:         # one came while the forge answered
            return False
        if tried is None:
            good = self.start("none_came")
            did = "started one itself" if good else "could not start one: " + {
                "no_account": "it has no account there", "forge_away": "the forge does not answer"}.get(self.said, "the forge refused")
            self.doors.tried(self.business, now, did, False)
            if good:
                self.started, self.owed = now, set()
            return good
        line = (f"No tick ran for {int(self.silent(now) // 60)} minutes, so the ghosts stand still. "
                f"{int((now - tried[0]) // 60)} minutes ago the broker {tried[1]}, and none came.")
        told = bool(self.notice(line, NOTICE_KIND))
        self.log(event="tick_clock", result="told" if told else "not_told", business=self.business, line=line)
        if told:
            self.doors.tried(self.business, tried[0], tried[1], True)
        return False

    def run(self) -> None:
        while True:
            try:
                self.step()
            except Exception as error:  # noqa: BLE001  (a clock that dies would be the dead tick it watches for)
                self.log(event="tick_clock", result="error", business=self.business, reason=type(error).__name__)
                time.sleep(LOOK_SECONDS)

    def begin(self) -> None:
        threading.Thread(target=self.run, name=f"tick-clock-{self.business}", daemon=True).start()
