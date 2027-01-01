"""Runs the planner starts on the lab's forge instead of GitHub
(docs/how-it-works.md, "Runs on the lab's forge").

business.yml `forge_runs` names the repositories, and for each the kinds that
run there: `work`, `review`, `schedule`. A run belongs to the repository it
works on; a scheduled job to the control repository.

    forge_runs:
      sandbox-work: [work]

**A start.** The tick writes its start line first, as for GitHub, with one more
row (`row`), then asks the account broker for the run (`ask`, `POST
/v1/chain/start`). The broker starts it, ties the run to the line by the
line's key, and answers `same` for a line it knows, so asking twice is one run.
A start whose answer never came is not taken back: the run may exist. A later
tick finds its line, sees that the broker has no such start (`POST
/v1/chain/show`), and asks again from the row, which holds the whole request.

**A line is asked again only when it proves itself** as a started run on GitHub
would (`lines`): written by the engine, its digest that of these inputs, its
fields theirs. The planner holds its writer to the run check too. A next round
or a hand-over is its finish step's to ask for: the broker starts that step
again until its start is answered.

**A kind that can't run there yet is held** (`Place.held`): no action, no start
line, one sentence on the Status issue. It is held while the setting doesn't
list it, while its workflow file isn't on the forge's default branch, and while
the lab didn't say this tick. The control repository's own work waits besides
until `WORK_OPENS` is on that branch. A scheduled job is not: while the tick runs at
GitHub and `schedule` isn't listed, it starts there as ever, for the records it
reads are there until the tick itself moves.

**A scheduled job goes with the tick.** Listed or not, GitHub's tick starts it at
GitHub. Once the tick runs on the forge it starts there, if `schedule` is listed
and business.yml `forge_schedules` names the job. So both words may be written
down before the tick moves. The one exception is a job forge-trials.yml
names: GitHub's tick starts it on the forge, to try it there before the tick
moves (docs/schedules.md, "A job tried on the lab forge").

Standard library only.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
from datetime import datetime, timedelta

from . import brokerclient, ledgerdirect, markers, starts
from .github import ACTIONS_BOT, GitHubError

__all__ = ["KINDS", "FILE", "HELD", "Place", "WORK_OPENS", "NoAnswer", "key_of", "words_of", "run_name", "row", "lines", "after", "ask", "chains", "told", "shown", "fits", "has_file", "keeps", "letgo", "workflow_file", "as_run", "ticket_of", "NEVER_RAN", "machine_of", "ROOM_SET", "ROOM_UNSAID", "ROOM_ARM64", "ARM64", "ROOM_STEPS", "for_the_room"]

KINDS = ("work", "review", "schedule")
START_ROUTE, SHOW_ROUTE, READ_ROUTE, KEPT_ROUTE = "/v1/chain/start", "/v1/chain/show", "/v1/forge/read", "/v1/chain/kept"
MAX_LETGO = 500                      # as many as the broker takes in one call
# Left beside the lead's file by scripts/lead_tick.py, read by scripts/plan.py.
FILE = "forge-starts.json"
MAX_WORDS = 12 * 1024                # the broker's own limit on a request's words
MAX_SHOW_BYTES = 4 * 1024 * 1024
SHOW_HOURS = 72                      # as far back as a round asks
MAX_PAGES = 13                       # 500 runs each (broker/runchain.py `show`), and the first read again: 83 an hour for all of SHOW_HOURS
PAGES_SECONDS = 45                   # for all pages; the round's step has two minutes for all it fetches
# A line is asked again for this long. A little later, when no ask can still be under way, it is a start whose
# run never was: the planner takes it back (`forge_lost`) and its ticket is ready again.
AGAIN = timedelta(hours=2)
LOST = AGAIN + timedelta(minutes=15)
# How long Act waits for one start's answer: several starts share the step's time.
WAIT_SECONDS = 60
# And the fetch step for each of its few questions: what isn't said waits a tick.
QUICK_SECONDS = 15
LONGEST_RUN = 350                    # minutes: the most business.yml may give one (config.py LIMIT_RANGES)
HELD = "not on the forge yet"
# The control repository's own work starts there once this file is on its main on the forge, whatever business.yml lists. business.yml is a
# person's yes, given once for reviews and work; this only says when: the first change to land there brings the file, so reviews and the lane
# are shown to work before a ghost's ticket starts. It is an ordinary file on purpose: one approval lands it, where a workflow needs two.
WORK_OPENS = "data/work-may-start"
# May a lab ticket's run start on the forge? True once `prepare` there asks for the step `agent-lab`, the room has its work-lab.yml, and the
# broker refuses such a chain the plain step. Until then its run would work without the lab it needs, so the ticket waits.
LAB_RUNS = False
LAB_WAITS = "it is a lab ticket (its `{}` label), and runs on the lab's forge can't read the lab yet: it waits until they can"
# A run there waits for a free place: said on its ticket once it has for this long (each start does for a few seconds).
WAITS_LONG = timedelta(minutes=10)
# The room's places (lab-infra `roomModel`), as the lab says them beside the shell sets' (`POST /v1/shell-places`): the registrar's name for that
# set, and how many are taken to be there while the lab doesn't say. Every repository's models work in these: the machines are amd64.
ROOM_SET, ROOM_UNSAID = "room-model", 1
# Its places on arm64 machines (lab-infra `roomModelArm64`), and the word by which a start asks for them (broker/runchain.py ARM64): only one for
# a repository that builds there too. None while the lab says none: such a run then works where the others do.
ROOM_ARM64, ARM64 = "room-model-arm64", "arm64"
# The steps that take one (broker/runchain.py CHAINS, `place` room without `scanners`; tests/test_forge_starts.py holds the two equal), and a
# step's states before it is over (sessions/chainrows.py). SCAN_STEPS run in the room too, on the scanners' own machine: no place of these.
ROOM_STEPS, STEP_OPEN = ("agent", "agent-lab", "tests", "gate", "second-review", "model"), ("ready", "started", "claimed")
SCAN_STEPS = ("scan",)
TOO_OLD = timedelta(days=30)        # no run waits this long: the answer is no real time
# What the planner says of a run there, on its ticket's wait, and agentlib/feed.py reads.
THERE, NO_PLACE = " on the lab's forge", ": it waits for a free place since "
# Said on the ticket.
NEVER_RAN = ("The last run for this never started: the lab was asked for it for two hours, and no run came of it. Nothing was changed, and that try "
             "does not count. It is ready again and starts by itself; nobody has to do anything.")
_WAITS = {"work": "work waits", "review": "reviews wait", "schedule": "schedules wait"}
_KEY = re.compile(r"st-[0-9a-f]{32}")
_ROW = re.compile(re.escape(starts.FORGE_ROW) + r"([A-Za-z0-9_-]{1,24000}) -->")
_WORD = re.compile(r"[a-z_]{1,40}")
_STATES = {"open": ("in_progress", None), "over": ("completed", "success"), "failed": ("completed", "failure")}


class NoAnswer(Exception):
    """Nobody can say whether the run was started: its line stays, and a later tick asks again."""


# ------------------------------------------------------------------ where a run goes

class Place:
    """Where this tick's runs go. `said` is what the lab said this tick
    (scripts/lead_tick.py `forge_fetch`): {chains, files, steps}, or None.
    `steps`: the runs there that aren't over (agentlib/forgeruns.py)."""

    def __init__(self, cfg, said: dict | None = None, here: bool = False):
        self.runs = {name.lower(): kinds for name, kinds in (getattr(cfg, "forge_runs", None) or {}).items()}
        self.control, self.here = cfg.control_repo, here
        self.trials = frozenset(getattr(cfg, "forge_trials", None) or ())
        said = said if isinstance(said, dict) else {}
        self.chains = said["chains"] if isinstance(said.get("chains"), list) else None
        self.why = said["why"] if isinstance(said.get("why"), str) else ""         # why they aren't said
        self.files = said.get("files") if isinstance(said.get("files"), dict) else {}
        steps = said.get("steps")
        self.steps = steps if isinstance(steps, list) and all(isinstance(s, dict) and type(s.get("id")) is int and s.get("status") in ("queued", "in_progress")
                                                              and isinstance(s.get("updated_at"), str) for s in steps) else None
        self.keeps = said["keeps"] if isinstance(said.get("keeps"), list) else []

    def on(self) -> bool:
        return bool(self.runs) or self.here

    def _kinds(self, kind: str, repo: str):
        return self.runs.get((self.control if kind == "schedule" else repo).lower())

    def forge(self, kind: str, repo: str = "", job: str = "") -> bool:
        """Does this run start on the forge? (`held` is asked first.) A scheduled job (`job`, its id) only by a tick there: GitHub's
        doesn't read which jobs have a version for the forge (agentlib/forgejobs.py), and would start every one of them. But the
        jobs forge-trials.yml names go there from GitHub's tick too."""
        return (kind != "schedule" or self.here or job in self.trials) and kind in (self._kinds(kind, repo) or ())

    def room(self, places: dict | None):
        """How many places the lab says its room has (`places`, scripts/plan.py `shell_places_input`): a number,
        "unsaid" when it doesn't say, None when no model of these repositories works there."""
        if not any(set(kinds) & {"work", "review"} for kinds in self.runs.values()):
            return None
        return (places or {}).get(ROOM_SET, ("unsaid", 0))[0]

    def named(self, kind: str, repo: str = "") -> bool:
        """Does business.yml name this run's repository, with this kind or without it?"""
        return self._kinds(kind, repo) is not None

    def nowhere(self, kind: str, repo: str = "", job: str = "") -> bool:
        """Is this a run that starts neither there nor at GitHub? Its repository is named without its kind (a scheduled job is GitHub's while the tick is), or this tick itself runs on the forge. Act's own check, whatever the plan says."""
        return not self.forge(kind, repo, job) and (self.here or (kind != "schedule" and self._kinds(kind, repo) is not None))

    def held(self, kind: str, repo: str = "", job: str = "") -> str:
        """Why no run of this kind starts for the repository now, or ''."""
        kinds = self._kinds(kind, repo)
        if kinds is None or (kind == "schedule" and (kind not in kinds or not (self.here or job in self.trials))):
            # Not named, or a scheduled job and a tick at GitHub: GitHub's, as before. A job that itself runs on the forge has no GitHub to start it at.
            return f"{_WAITS[kind]}: {HELD}" if self.here else ""
        if kind not in kinds:
            return f"{_WAITS[kind]}: {HELD}"
        if self.chains is None:
            return f"{_WAITS[kind]}: {HELD}, the lab did not say what runs there this tick" + (f": {self.why}" if self.why else "")
        there = self.files.get(kind)
        if there is not True:
            return f"{_WAITS[kind]}: {HELD}, " + (f"{workflow_file(kind)} is not on its default branch" if there is False else
                                                 f"the lab could not say whether {workflow_file(kind)} is there")
        if kind == "work" and repo.lower() == self.control.lower() and self.files.get(WORK_OPENS) is not True:
            return f"{_WAITS[kind]}: {HELD}, " + (f"{WORK_OPENS} is not on its default branch" if self.files.get(WORK_OPENS) is False else
                                                 f"the lab could not say whether {WORK_OPENS} is there")
        return ""


def workflow_file(kind: str) -> str:
    return f".forgejo/workflows/{starts.WORKFLOWS[kind]}"


# ------------------------------------------------------------------ one start

def key_of(comment: dict) -> str:
    """The key of the ledger line a comment is, or a store's line in a comment's shape."""
    key = comment.get("key")
    return key if isinstance(key, str) and _KEY.fullmatch(key) else ledgerdirect.direct_key(comment["id"])


def words_of(inputs: dict, nonce: str) -> dict:
    """A run's inputs as GitHub is sent them, each as text, the nonce among them."""
    return {**{name: "" if value is None else str(value) for name, value in inputs.items()}, "nonce": nonce}


def run_name(kind: str, words: dict) -> str:
    """The name GitHub gives this run (the workflow's `run-name`), which everything that reads runs goes by."""
    if kind == "work":
        return markers.work_run_name(words["repo"], int(words["issue"]), words["mode"], int(words["account"]), words.get("subject") or "")
    if kind == "review":
        return markers.review_run_name(words["repo"], int(words["pr"]), words["sha"])
    return f"schedule {words['schedule']}" + "".join(f" ({said})" for name, said in (("trial", "trial"), ("events", "event"), ("late", "late")) if words.get(name))


def ticket_of(kind: str, words: dict) -> int:
    """The issue or pull request that has the working label while this run goes, or 0: a Plane item's and another kind's run mark none."""
    if kind != "work" or words.get("subject"):
        return 0
    return int(words["pr"] if words.get("mode") == "fix" and words.get("pr") else words["issue"])


def row(kind: str, words: dict) -> str:
    """The start line's third row: the whole request, for a tick that asks
    again. In base64, so that nothing in it reads as another ledger field."""
    if kind not in KINDS:
        raise ValueError("not a kind of run")
    text = json.dumps({"kind": kind, "words": words}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if len(json.dumps(words, separators=(",", ":"), ensure_ascii=True)) > MAX_WORDS:
        raise ValueError(f"a run's inputs are at most {MAX_WORDS} bytes for the forge")
    return f"{starts.FORGE_ROW}{base64.urlsafe_b64encode(text.encode('ascii')).decode('ascii').rstrip('=')} -->"


def _asked(body: str) -> dict | None:
    """{kind, words} of a line's third row, or None."""
    rows = body.replace("\r\n", "\n").split("\n")
    found = _ROW.fullmatch(rows[2].strip()) if len(rows) > 2 else None
    if found is None:
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(found.group(1) + "=" * (-len(found.group(1)) % 4)))
    except (ValueError, RecursionError):
        return None
    words = data.get("words") if isinstance(data, dict) and set(data) == {"kind", "words"} and data["kind"] in KINDS else None
    if not isinstance(words, dict) or not all(_WORD.fullmatch(name) and isinstance(value, str) for name, value in words.items()):
        return None
    return data


def lines(comments: list, wrote=lambda record: True, since: datetime | None = None) -> list[dict]:
    """The starts asked of the forge, not taken back, oldest first: {start,
    kind, words, name, run, at}. Only a line that fits its own row, written
    since `since`, and whose writer `wrote` accepts. A second line with its
    nonce, a cancel or another start, however old, ends it, as for a started
    run (starts.py `_line`): two lines are two keys, and would be two runs. Its
    writer must be accepted too, so nobody else's line can stop a start."""
    found, bound = [], {}
    for comment in comments:
        records = starts.records([comment], ACTIONS_BOT)
        if records and records[0]["nonce"]:
            bound.setdefault(records[0]["nonce"], []).append(records[0])
        asked = _asked(str(comment.get("body") or "")) if records and records[0]["kind"] == "start" else None
        if asked is None:
            continue
        record, words = records[0], asked["words"]
        try:
            fits = (record["workflow"] == asked["kind"] and bool(record["nonce"]) and record["nonce"] == words.get("nonce")
                    and record["inputs"] == starts.inputs_digest(words) and starts._fits(record["workflow"], record, words))
            name = run_name(asked["kind"], words)
            ticket_of(asked["kind"], words)        # its number is one, before anything counts on it
        except (KeyError, ValueError):
            continue
        if asked["kind"] != "schedule" and (markers.parse_run_name(name) or {}).get("kind") != asked["kind"]:
            continue                # no name a run is counted by: it would start and never be seen (a model trial's is counted another way)
        if asked["kind"] == "work" and words.get("subject") and int(words["issue"]):
            continue                # an issue's run has no Plane item
        if fits and record["at"] is not None and (since is None or record["at"] >= since):
            found.append({"start": key_of(comment), "kind": asked["kind"], "words": words, "name": name, "run": record["run"], "at": record["at"], "record": record})
    kept = []
    for line in sorted(found, key=lambda line: line["at"]):
        record = line.pop("record")
        if wrote(record) and not any(wrote(other) for other in bound[record["nonce"]] if other is not record):
            kept.append(line)
    return kept


def after(comments: list, nonce: str) -> dict | None:
    """{start, name, words} of the round or hand-over a chain's last step wrote with this nonce, its own; None when there is
    none, or more than its one line. `lines` leaves these out: only the chain that wrote one begins it."""
    mine = [(record, comment) for comment in comments for record in starts.records([comment], ACTIONS_BOT)[:1] if record["nonce"] == nonce]
    if not nonce or len(mine) != 1 or mine[0][0]["kind"] not in ("round", "handover"):
        return None
    record, comment = mine[0]
    asked = _asked(str(comment.get("body") or ""))
    if (asked is None or asked["kind"] != "work" or asked["words"].get("nonce") != nonce or record["inputs"] != starts.inputs_digest(asked["words"])
            or not starts._fits("work", record, asked["words"])):
        return None
    return {"start": key_of(comment), "name": run_name("work", asked["words"]), "words": asked["words"]}


# ------------------------------------------------------------------ the broker

_SENT = [""]


def _fresh(identity):
    """An identity token not sent before: each counts once at the broker, and the forge gives the same one twice in a second."""
    for _ in range(4):
        token = identity()
        if token != _SENT[0] or os.environ.get("AGENT_IDENTITY_FILE"):       # a pod's own is one token for many asks
            break
        time.sleep(1.1)
    _SENT[0] = token
    return token


def ask(broker: str, identity, start: str, kind: str, words: dict) -> str:
    """Ask the broker to start this run: `begun`, or `same` for one it has.
    GitHubError, as a refused dispatch raises: it refused the one time it was
    asked, and no run exists. NoAnswer: nobody can say. A refusal after a try
    that got no answer is one of those: that try may have started the run, and
    what the lab takes may have changed since. So is `asked_differently`: it
    says there is a run with this key."""
    if not brokerclient.BROKER_URL_RE.fullmatch(broker or ""):
        raise GitHubError(0, "POST", START_ROUTE, "there is no account broker to start a run on the forge through (AGENT_BROKER_URL)")
    body = {"schema": 1, "start": start, "kind": kind, "name": run_name(kind, words), "words": words}
    tries = []

    def bearer() -> str:
        tries.append(1)
        return _fresh(identity)
    try:
        status, found = brokerclient.post(broker, START_ROUTE, bearer, body, wait_for=WAIT_SECONDS)
    except (brokerclient.NoToken, OSError) as error:
        raise NoAnswer(str(error)) from None
    if status == 200 and found.get("result") in ("begun", "same"):
        return found["result"]
    if len(tries) == 1 and 400 <= status < 500 and status not in (408, 429) and found.get("error") != "asked_differently":
        # Refused before it kept anything: not a kind the lab starts there, not this job's to ask. (408 and 429
        # come from something in front of the broker, and say nothing of what it kept.)
        raise GitHubError(status, "POST", START_ROUTE, f"the account broker did not start it: {str(found.get('error') or 'refused')[:80]}")
    raise NoAnswer(f"the account broker answered {status}" + (f" ({str(found.get('error'))[:80]})" if found.get("error") else ""))


def shown(broker: str, identity, hours: int, kind: str | None = None, clock=time.monotonic) -> tuple[list | None, str]:
    """(the chains the broker still has open and those that ended within `hours`, newest first, ''), or (None, why not). A page after the other,
    each after the last chain of the one before: asked without `before`, the broker says nothing at all when there are more than fit in one
    answer. All of them or none: who takes a part for the whole starts work twice. After more than one page the first is read once more, for
    what began meanwhile: a chain that ended may have begun its ticket's next round, and seen without that one its ticket would look free.
    PAGES_SECONDS for all of it, tries and the waits between them too: what comes later isn't taken."""
    with brokerclient.within(PAGES_SECONDS):
        return _pages(broker, identity, hours, kind, clock)


def _pages(broker: str, identity, hours: int, kind: str | None, clock) -> tuple[list | None, str]:
    found, before, began, page = {}, None, clock(), 0
    while True:
        page, again = page + 1, before is None and bool(found)
        if page > MAX_PAGES:
            return None, f"the list of its runs has more than {MAX_PAGES} pages: {len(found)} read"
        ask = {"schema": 1, "hours": hours, "before": before, **({"kind": kind} if kind else {})}
        status, said, error = 0, {}, None
        try:
            status, said = brokerclient.post(broker, SHOW_ROUTE, lambda: _fresh(identity), ask, max_bytes=MAX_SHOW_BYTES, wait_for=QUICK_SECONDS)
        except (brokerclient.NoToken, OSError) as none:
            error = none
        if clock() - began > PAGES_SECONDS:
            return None, f"reading the list of its runs took more than {PAGES_SECONDS} seconds: {len(found)} read before that"
        if error is not None:
            return None, f"the account broker gave no answer for page {page} of the list of its runs ({type(error).__name__})"
        listed, more = (said.get("chains"), said.get("more")) if status == 200 and said.get("schema") == 1 else (None, None)
        if not isinstance(listed, list) or type(more) is not bool or not all(isinstance(chain, dict) and _KEY.fullmatch(str(chain.get("start"))) for chain in listed):
            return None, f"the account broker's answer for page {page} of the list of its runs can't be read (status {status})"
        new = {chain["start"]: chain for chain in listed}
        if again:
            if not new.keys() & found.keys():
                return None, "the list of its runs changed too much while it was read"
            return list({**new, **{start: chain for start, chain in found.items() if start not in new}}.values()), ""
        if more and not new.keys() - found.keys():
            return None, f"page {page} of the list of its runs goes no further than the one before"
        found.update(new)              # one that is on two pages counts once, as it was read last
        if not more and page == 1:
            return list(found.values()), ""
        before = listed[-1]["start"] if more else None


def chains(broker: str, identity) -> list | None:
    """What the broker started on the forge and hasn't ended, and what ended
    in the last SHOW_HOURS; None when it didn't say, or not whole."""
    return told(broker, identity)[0]


def fits(what: dict, most: int) -> tuple[str, str]:
    """(what a file for the plan holds, ''), or ('', why not): the plan reads `most` bytes of it, and a list cut short is none."""
    text = json.dumps(what, ensure_ascii=True, separators=(",", ":"))
    return (text, "") if len(text) <= most else ("", f"the list of its runs is {len(text)} bytes, and the plan reads {most} at most")


def told(broker: str, identity) -> tuple[list | None, str]:
    """(`chains`, ''), or (None, why nobody could say), for who tells a reader."""
    listed, why = shown(broker, identity, SHOW_HOURS)
    if listed is None:
        return None, why
    out = []
    for chain in listed:
        kept = {k: chain.get(k) for k in ("start", "kind", "name", "state", "created_at", "over_at")}
        if as_run(kept) is None:
            return None, "one of its runs can't be understood, and may be going"
        steps = chain.get("steps") if isinstance(chain.get("steps"), list) else []
        kept["waiting_since"] = chain.get("waiting_since")
        kept["machine"] = ARM64 if chain.get("machine") == ARM64 else ""
        room = [step for step in steps if isinstance(step, dict) and step.get("step") in ROOM_STEPS]
        scans = any(isinstance(step, dict) and step.get("step") in SCAN_STEPS and step.get("state") in STEP_OPEN for step in steps)
        kept["room"] = any(step.get("state") in STEP_OPEN for step in room) if room else not scans
        kept["runs"] = [step["run"] for step in steps if isinstance(step, dict) and type(step.get("run")) is int]
        out.append(kept)
    return out, ""


def machine_of(start: dict) -> str:
    """The kind of machine a start asks for: a chain's, an action's of the planner, or that of one asked for again (its line's words)."""
    said = start.get("words") if isinstance(start.get("words"), dict) else start
    return ARM64 if said.get("machine") == ARM64 else ""


def for_the_room(chain: dict) -> bool:
    """Does this start hold a place in the room, wait for one, or come to its first? Not one between two such steps, nor in its last, nor while its scanners work on their own machine."""
    return chain.get("state") == "open" and chain.get("room") is not False


def keeps(broker: str, identity) -> list:
    """The work the broker keeps for a ticket's next round, after a run on the
    forge that ended with some: [{start, repo, issue, subject, at}], `at`
    when it was kept or "". None said, a broker without the route, or a row
    that can't be read: not in the list, and kept until it ends by itself."""
    try:
        status, found = brokerclient.post(broker, KEPT_ROUTE, lambda: _fresh(identity), {"schema": 1}, max_bytes=MAX_SHOW_BYTES, wait_for=QUICK_SECONDS)
    except (brokerclient.NoToken, OSError):
        return []
    out = []
    for row in found.get("keeps") if status == 200 and found.get("schema") == 1 and isinstance(found.get("keeps"), list) else []:
        about = row.get("about") if isinstance(row, dict) and isinstance(row.get("about"), dict) else {}
        issue, subject, at = str(about.get("issue") or 0), str(about.get("subject") or ""), row.get("at") if isinstance(row, dict) else None
        if (not _KEY.fullmatch(str(row.get("start") if isinstance(row, dict) else "")) or not isinstance(about.get("repo"), str)
                or not re.fullmatch(r"[0-9]{1,9}", issue, re.ASCII) or (subject and not markers.SUBJECT_RE.fullmatch(subject))):
            continue
        try:
            at = markers.iso(markers.parse_time(at)) if at else ""
        except (AttributeError, TypeError, ValueError):
            at = ""
        out.append({"start": row["start"], "repo": about["repo"], "issue": int(issue), "subject": subject, "at": at})
    return out


def letgo(broker: str, identity, starts: list) -> int:
    """The broker lets go of these starts' kept work: how many went. NoAnswer when it didn't say; the next tick asks again."""
    try:
        status, found = brokerclient.post(broker, KEPT_ROUTE, lambda: _fresh(identity), {"schema": 1, "letgo": starts[:MAX_LETGO]}, max_bytes=MAX_SHOW_BYTES, wait_for=QUICK_SECONDS)
    except (brokerclient.NoToken, OSError) as error:
        raise NoAnswer(str(error)) from None
    if status != 200 or not isinstance(found.get("gone"), list):
        raise NoAnswer(f"the account broker answered {status}")
    return len(found["gone"])


def has_file(broker: str, identity, owner: str, control: str, path: str) -> bool | None:
    """Is this file on the default branch of the control repository's copy on the forge? None: not said."""
    try:
        status, found = brokerclient.post(broker, READ_ROUTE, lambda: _fresh(identity), {"schema": 1, "path": f"repos/{owner}/{control}/contents/{path}", "params": {}},
                             max_bytes=MAX_SHOW_BYTES, wait_for=QUICK_SECONDS)
    except (brokerclient.NoToken, OSError):
        return None
    said = found.get("status") if status == 200 and found.get("schema") == 1 else None
    return {200: True, 404: False}.get(said) if type(said) is int else None


def as_run(chain: dict) -> dict | None:
    """A start on the forge as the planner reads a run of GitHub's: its name, state and times. It has no `id`: the forge's own runs, one for each step, are in `forge_ids`. None: not readable."""
    state = _STATES.get(chain.get("state")) if isinstance(chain.get("state"), str) else None
    name, kind = chain.get("name"), chain.get("kind")
    try:
        began = markers.parse_time(chain["created_at"])
        ended = markers.parse_time(chain["over_at"]) if chain.get("over_at") else began
    except (KeyError, TypeError, ValueError):
        return None
    if (state is None or not _KEY.fullmatch(str(chain.get("start"))) or not isinstance(name, str)
            or len(name) > 500 or not isinstance(kind, str) or not name.startswith(f"{kind} ")):
        return None
    try:
        waits = markers.iso(markers.parse_time(chain["waiting_since"])) if chain.get("waiting_since") and state[1] is None else ""
        waits and markers.parse_time(waits)        # the planner reads it again: a year below 1000 is written without its zeros on Linux
    except (AttributeError, TypeError, ValueError):
        waits = ""                 # only words on the ticket: never a reason to miss a run
    return {"display_title": name, "event": "workflow_dispatch", "status": state[0], "conclusion": state[1],
            "created_at": markers.iso(began), "updated_at": markers.iso(ended), "forge_start": chain["start"], "forge_ids": chain.get("runs") or [],
            **({"waiting_since": waits} if waits else {})}
