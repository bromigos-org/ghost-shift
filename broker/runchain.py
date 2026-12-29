"""A ghost's run on the lab forge as a chain of runs: the broker's side
(docs/security.md, "A run as a chain of runs"; the rows are the session
store's, sessions/runchain.py).

On GitHub one run's jobs hand each other files. On the forge a model's jobs
are runs of a repository of their own (the room), and the jobs that decide and
write are runs of the control repository (home). So here a chain is a straight
line of runs, home and room in turn:

  * The tick begins one (`/v1/chain/start`): the start line's key, the run's
    name and what its first run is told.
  * A home run has two jobs. `Open` alone has an identity token, and handles
    nothing a model wrote: it names the job `Work` and leaves its passes here
    (`/v1/chain/open`). `Work` takes them in its first step, before anything of
    a model's is there, with the token the forge gives every job
    (`/v1/chain/take`): once, within TAKE_SECONDS, and only while the forge says
    it is that job of that run. With the grant it gets it asks for the next room
    run and brings its files (`/v1/chain/ask`), or ends (`/v1/chain/end`), as
    long as its try goes on. It can start nothing else.
  * A room run's first job registers it (`/v1/ticket`) and its model job claims
    it, once (`/v1/redeem`, forgeruns.py). The claim's answer carries a grant:
    it reads that step's files and writes that step's result, and nothing else
    (runfiles.py).
  * The result makes the next home run due, in the same moment. The keeper
    here starts it.

What a chain may be is CHAINS, in code: which file each step is, where it
runs, which job may claim it and for what, and what may come after it. A run
says which step it is; that it is that one, the store says, from the run's
number: only the run this broker started for the step counts.

**Nothing waits for a person.** The keeper looks every LOOK_SECONDS and
whenever a step is due. A start is written down before the forge is asked. If
the forge's answer is lost, the run is looked for by its inputs and its
starter, and started again only when the forge has said there is none. A run
that ended and left nothing is started again, three tries in all; then the
chain goes to its last step, which says why.

Off without a configuration. Standard library only.
"""

from __future__ import annotations

import base64
import collections
import hashlib
import http.client
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime

import forgeid  # beside this file
import forgestart  # beside this file
import forgewake  # beside this file
import runfiles  # beside this file

__all__ = ["CHAINS", "Chain", "ChainConfig", "ChainConfigError", "ForgeLook", "HAND_EVENT", "Keeper", "RunChain", "Site", "Step", "allowed", "observed", "parse_chain_config", "step_of", "ARM64"]

LOOK_SECONDS = 60
SWEEP_SECONDS = 300
COPY_SECONDS = 60
SWEEP_MOST_SECONDS = 15          # of one sweep, which starts wait for
UNSURE_SECONDS = 900             # a start that can be neither found nor said to be missing is made again after this
MOST_BATCHES = 5                 # of 10 starts, before the keeper looks for what got lost
AWAY_SECONDS = 3600              # and this long after a start when the forge doesn't say at all
AGAIN_SECONDS = 60               # how long a start the forge would not take waits
STILL_SECONDS = 120              # how soon a run that waits or runs is looked at again
MAX_START_BYTES = 16 * 1024      # of /v1/chain/start: `words` is at most 12 KiB
MAX_ASK_BYTES = 16 * 1024
MAX_WORDS = 12 * 1024
MAX_SHOW_HOURS = 360
MAX_FILES = 6
MAX_IN_BYTES = 512 * 1024 * 1024             # all of a step's files together
# But a scan's: every repository with its whole history (scripts/schedule.py MAX_SCAN_BYTES), 656 MB on 2026-12-22.
MAX_SCAN_IN_BYTES = 1664 * 1024 * 1024
OUT_BYTES = {"session": 8 * 1024 * 1024, "out": 80 * 1024 * 1024}
# How long a grant lives: an asker's while it sends, a reader's a home run's length, a claim's a model's longest run.
ASK_SECONDS, OPEN_SECONDS, CLAIM_SECONDS = 3600, 6 * 3600, 12 * 3600
HAND_EVENT = "workflow_dispatch"
LOOK_PAGES, LOOK_PAGE = 10, 20       # a run comes with its whole event
MAX_LOOK_BYTES = 4 * 1024 * 1024

# The one job of a home run that may take its chain, and how long what it is left waits for it.
HOME_JOB = "Work"
TAKE_SECONDS = 15 * 60
MAX_HELD, MAX_HELD_VALUE = 5, 200      # the last step has five passes; scripts/home_files.py says the same number

START_RE = re.compile(r"st-[0-9a-f]{32}")
_STEP_RE = re.compile(r"[a-z][a-z-]{0,30}")
_REPOSITORY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_LOGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
_HELD_RE = re.compile(r"[a-z][a-z_]{0,30}")
_NUMBER_RE = re.compile(r"[1-9][0-9]{0,17}")
GRANT_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_HASH_RE = re.compile(r"[0-9a-f]{64}")
_SHARED_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}@[0-9a-f]{40}")
_FROM_RE = re.compile(r"([a-z][a-z-]{0,30})/([a-z][a-z0-9-]{0,30})")
CHECKS_KEPT_SECONDS, MOST_CHECKS_KEPT, TELL_SECONDS = 120, 500, 2
_FOR_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}@[0-9a-f]{40}")
_WHY_BAD = re.compile(r"[^a-z0-9_ .:-]")


class ChainConfigError(ValueError):
    """The configuration's file is not one: the broker does not start."""


@dataclass(frozen=True)
class Step:
    place: str                  # `home` or `room`
    workflow: str
    # A room step: the job that may claim it, what it may be for, and the home step its result goes to. A home step that another
    # may ask for has a purpose too: it gets that one's files, and no model runs in between.
    job: str = ""
    purposes: tuple = ()
    then: str = ""
    lab: bool = False           # its pod may read the lab (another ServiceAccount): only for a ticket that is for it (`_lab`)
    # A home step: the steps it may ask for, and whether it may close the chain.
    asks: tuple = ()
    ends: bool = False
    # A room step: its result is the ticket's work, which a chain may leave for the next round (`end` with `keep`).
    works: bool = False
    # A room step: has the room a file for it on arm64 machines too? Its pods there are others (`forgeruns.RunSite.arm64_account`).
    arm64: bool = False
    # A room step: open scanners, no model. Its pods are others too (`forgeruns.RunSite.scan_account`), and take no other step's job.
    scanners: bool = False

    def on(self, machine) -> "Step":
        """This step as a chain begun for that kind of machine has it: by a file and a job of its own on ARM64, where it has them. Every other
        chain's is the amd64 one, which every repository builds on: a word that got lost costs a place, never a run."""
        if machine != ARM64 or not self.arm64:
            return self
        return replace(self, workflow=self.workflow.replace(".yml", f"-{ARM64}.yml"), job=f"{self.job} ({ARM64})")


@dataclass(frozen=True)
class Chain:
    first: str
    last: str                   # where every failure goes
    # The business's workflow on GitHub whose purposes (`workflows` in the broker's configuration) hold for the chain.
    github: str
    steps: dict
    # Does the same ticket's work go on in further rounds: may its last step begin the next (`next` of `/v1/chain/end`), and a
    # step read an ended chain's results (`/v1/chain/earlier`)? The store tells one ticket from another by the words `repo`,
    # `issue` and `subject`; a chain without them may do neither, or it could begin and read any.
    rounds: bool = False


# The one kind of machine a start may ask for (`machine` in its words, which the tick alone sets): agents projects.yml, `arch: any`.
ARM64 = "arm64"

# The scheduled jobs whose model may read the open web on the forge (docs/security.md, "A scheduled job that reads the web"), by
# business: their work is reading public pages. The start of such a chain is named by the tick (agents scripts/agentlib/forgestarts.py
# `run_name`), and its name is what is looked up here: no step, no file and no brief can say it. A job that is not named has no such
# word, whatever its `tools` say. A new one is a line here, read as any change of who may do what.
WEB_JOBS = {"bromigos": frozenset(("ideas-scout", "model-watch-daily", "ui-scout", "os-scout", "rice-watch", "standards-watch", "model-watch",
                                   "competitor-watch", "visual-watch"))}
_SCHEDULE_RE = re.compile(r"schedule ([a-z0-9][a-z0-9-]{0,59})(?: \((?:trial|event|late)\))*")


def web_job(business: str, kind: str, step: str, name) -> str:
    """The scheduled job whose model step may read the open web, by its chain's name, or ""."""
    found = _SCHEDULE_RE.fullmatch(name) if (kind, step) == ("schedule", "model") and isinstance(name, str) else None
    return found[1] if found is not None and found[1] in WEB_JOBS.get(business, ()) else ""


# One chain a kind. A step's file and name are the workflow's own; a file serves one chain.
CHAINS = {
    "work": Chain("prepare", "finish", "work.yml", {
        "prepare": Step("home", "work.yml", asks=("agent", "agent-lab")),
        "agent": Step("room", "work.yml", job="Agent", purposes=("author", "author-gpt", "author-local"), then="verify", works=True, arm64=True),
        "agent-lab": Step("room", "work-lab.yml", job="Agent (lab)", purposes=("author", "author-gpt", "author-local"), then="verify", lab=True, works=True),
        "verify": Step("home", "work-verify.yml", asks=("tests", "gate")),
        "tests": Step("room", "tests.yml", job="Tests", purposes=("tests",), then="judge", arm64=True),
        "judge": Step("home", "work-judge.yml", asks=("gate",)),
        "gate": Step("room", "gate.yml", job="Gate", purposes=("review-gate",), then="decide", arm64=True),
        "decide": Step("home", "work-decide.yml", asks=("second-review",)),
        "second-review": Step("room", "second-review.yml", job="Second review", purposes=("second-review",), then="finish", arm64=True),
        "finish": Step("home", "work-finish.yml", ends=True),
    }, rounds=True),
    # A scheduled job. Its first step may find nothing to do and close the chain; `file` writes what the model found, or why there is none.
    "schedule": Chain("prepare", "file", "schedule.yml", {
        "prepare": Step("home", "schedule.yml", asks=("model", "report", "scan"), ends=True),
        "model": Step("room", "schedule.yml", job="Model", purposes=("schedule", "schedule-local"), then="file"),
        "file": Step("home", "schedule-file.yml", ends=True),
        # What needs no model: `prepare`'s own findings go straight to it, whether or not a room is there. Nothing in it is a model's.
        "report": Step("home", "schedule-report.yml", purposes=("report",), ends=True),
        # A security job's (docs/security-ghost.md): the scanners get the repositories and nothing else, and no room step asks for another.
        # So `scanned` hands what they found to the model. A scan that failed three times goes to `file`, which says so.
        "scan": Step("room", "scan.yml", job="Scan", purposes=("scan",), then="scanned", scanners=True),
        "scanned": Step("home", "schedule-scanned.yml", asks=("model",)),
    }),
    # A pull request's review (scripts/review.py). `decide` only says whether a second reviewer is asked; `report` reads both answers again,
    # writes the one verdict, and is where every failure goes. Each room file serves both chains.
    "review": Chain("read", "report", "review.yml", {
        "read": Step("home", "review.yml", asks=("gate",)),
        "gate": Step("room", "gate.yml", job="Gate", purposes=("review-gate",), then="decide", arm64=True),
        "decide": Step("home", "review-decide.yml", asks=("second-review",)),
        "second-review": Step("room", "second-review.yml", job="Second review", purposes=("review",), then="report", arm64=True),
        "report": Step("home", "review-report.yml", ends=True),
    }),
}
# A room step for these gets its files and nothing else: no account, no key, no session, no way out.
FILES_ONLY = ("tests", "scan")


def reads_lab(step: str) -> bool:
    """Whether a step of this name has a pod that may read the lab."""
    return any(step in chain.steps and chain.steps[step].lab for chain in CHAINS.values())


def runs_scanners(step: str) -> bool:
    """Whether a step of this name runs the open scanners, in pods of their own."""
    return any(step in chain.steps and chain.steps[step].scanners for chain in CHAINS.values())


def start_kind(workflow: str) -> str:
    """The kind of forgestart.STARTS that starts this file of a chain."""
    return f"chain:{workflow}"


def allowed(site: "Site") -> dict:
    """What forgestart.ForgeStarter may start for a business: kind -> its repositories."""
    out: dict = {}
    for kind in site.kinds:
        for step in CHAINS[kind].steps.values():
            for file in {step.workflow, step.on(ARM64).workflow}:
                out.setdefault(start_kind(file), set()).update(site.homes if step.place == "home" else (site.room,))
    return out


# {a home workflow file: its chain's kind}. Only a chain starts these on the forge.
HOME_KINDS = {step.workflow: kind for kind, chain in CHAINS.items() for step in chain.steps.values() if step.place == "home"}


def step_of(kind: str, step: str) -> Step | None:
    chain = CHAINS.get(kind)
    return chain.steps.get(step) if chain is not None else None


# ------------------------------------------------------------- configuration

@dataclass(frozen=True)
class Site:
    business: str
    homes: tuple                # the control repositories whose chains run here
    room: str
    kinds: tuple                # the kinds of chain that may begin
    # A start by hand (`hand_start`): one workflow file of a home, these accounts, these targets. Empty: none.
    hand_workflow: str = ""
    hand_actors: tuple = ()     # their names
    hand_ids: tuple = ()        # (name, number) of each, as the forge has them
    hand_targets: tuple = ()
    hand_kinds: tuple = ("work",)
    # Whose tickets may have a run that reads the lab: repository -> the number of its `lab` label. Empty: nobody's.
    lab: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ChainConfig:
    sites: dict
    files_url: str
    endpoint: str
    bucket: str
    region: str


def parse_chain_config(text: str, businesses) -> ChainConfig:
    """`{"businesses": {"<name>": {"homes": [...], "room", "kinds": [...],
    "hand_start"?: {"workflow", "actors": {name: number}, "targets", "kinds"?: ["work"]}}}, "files_url",
    "storage": {"endpoint", "bucket", "region"?}}`; a mistake stops the broker."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ChainConfigError(f"not JSON: {error}") from None
    if not isinstance(data, dict) or set(data) != {"businesses", "files_url", "storage"} or not isinstance(data["businesses"], dict):
        raise ChainConfigError('{"businesses": {...}, "files_url": "http://...", "storage": {...}}')
    if len(data["businesses"]) != 1:
        raise ChainConfigError("businesses: one, this broker's own (no chains: no file)")
    if not isinstance(data["files_url"], str) or not re.fullmatch(r"http://[a-z0-9.-]{1,253}(:[0-9]{2,5})?/v1/run/files", data["files_url"]):
        raise ChainConfigError("files_url: this broker's own listener for the files, http://<service>:<port>/v1/run/files")
    storage = data["storage"]
    if not isinstance(storage, dict) or set(storage) - {"region"} != {"endpoint", "bucket"}:
        raise ChainConfigError("storage: {endpoint, bucket, region?}")
    if not isinstance(storage["endpoint"], str) or not re.fullmatch(r"https?://[a-z0-9.-]{1,253}(:[0-9]{2,5})?", storage["endpoint"]):
        raise ChainConfigError("storage.endpoint: the object storage's address, with no path")
    if not isinstance(storage["bucket"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", storage["bucket"]):
        raise ChainConfigError("storage.bucket: a bucket's name")
    region = storage.get("region", "us-east-1")
    if not isinstance(region, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", region):
        raise ChainConfigError("storage.region: a region's name")
    sites = {}
    for name, entry in data["businesses"].items():
        at = f"businesses.{name}"
        if name not in businesses:
            raise ChainConfigError(f"{at}: not a business of this broker")
        if not isinstance(entry, dict) or set(entry) - {"hand_start", "lab"} != {"homes", "room", "kinds"}:
            raise ChainConfigError(f"{at}: {{homes, room, kinds, hand_start?, lab?}}")
        homes, room, kinds = entry["homes"], entry["room"], entry["kinds"]
        if (not isinstance(homes, list) or not 1 <= len(homes) <= 10 or not isinstance(room, str)
                or not all(isinstance(r, str) and _REPOSITORY_RE.fullmatch(r) for r in [*homes, room]) or len({r.lower() for r in [*homes, room]}) != len(homes) + 1):
            raise ChainConfigError(f"{at}: `homes` is a list of control repositories and `room` the one where models run, all different")
        if not isinstance(kinds, list) or not kinds or not all(isinstance(k, str) and k in CHAINS for k in kinds) or len(set(kinds)) != len(kinds):
            raise ChainConfigError(f"{at}.kinds: of {', '.join(sorted(CHAINS))}")
        hand = entry.get("hand_start")
        found = ("", (), (), (), ("work",))
        if hand is not None:
            if not isinstance(hand, dict) or set(hand) - {"kinds"} != {"workflow", "actors", "targets"}:
                raise ChainConfigError(f"{at}.hand_start: {{workflow, actors, targets, kinds?}}")
            by_hand = hand.get("kinds", ["work"])
            if not isinstance(by_hand, list) or not by_hand or not all(isinstance(k, str) and k in kinds for k in by_hand) or len(set(by_hand)) != len(by_hand):
                raise ChainConfigError(f"{at}.hand_start.kinds: of this business's own `kinds`")
            if not isinstance(hand["workflow"], str) or not re.fullmatch(r"\.forgejo/workflows/[a-z0-9][a-z0-9-]{0,60}\.yml", hand["workflow"]):
                raise ChainConfigError(f"{at}.hand_start.workflow: a file of .forgejo/workflows")
            if (not isinstance(hand["targets"], list) or not 1 <= len(hand["targets"]) <= 5
                    or not all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", v) for v in hand["targets"])):
                raise ChainConfigError(f"{at}.hand_start.targets: a list of 1 to 5 repositories' names")
            if (not isinstance(hand["actors"], dict) or not 1 <= len(hand["actors"]) <= 5
                    or not all(_LOGIN_RE.fullmatch(k) and type(v) is int and v > 0 for k, v in hand["actors"].items())):
                raise ChainConfigError(f"{at}.hand_start.actors: 1 to 5 forge accounts, each name with its number")
            if any(a.lower() in ("forgejo-actions", forgestart.ENGINE) for a in hand["actors"]):
                raise ChainConfigError(f"{at}.hand_start.actors: a person's account, never a job's or the engine's")
            found = (hand["workflow"], tuple(hand["actors"]), tuple(hand["actors"].items()), tuple(hand["targets"]), tuple(by_hand))
        lab = entry.get("lab", {})
        if (not isinstance(lab, dict) or len(lab) > 10 or not all(_REPOSITORY_RE.fullmatch(k) and type(v) is int and v > 0 for k, v in lab.items())
                or len({k.split("/", 1)[1].lower() for k in lab}) != len(lab)):
            raise ChainConfigError(f"{at}.lab: {{repository: the number of its `lab` label}}, at most 10")
        sites[name] = Site(name, tuple(homes), room, tuple(kinds), *found, lab=lab)
    return ChainConfig(sites, data["files_url"], storage["endpoint"], storage["bucket"], region)


# ----------------------------------------------------------------- the forge

class ForgeLook:
    """What the forge says of its runs, read as the engine's account."""

    def __init__(self, urls: dict, forge_dir: str, http_):
        self.urls, self.forge_dir, self.http = dict(urls), forge_dir, http_

    def _get(self, business: str, path: str) -> tuple:
        """(status, document); 0 when the forge gave no answer. An empty text for a document that can't be read (or was longer than this reads)."""
        found = forgewake.account(self.forge_dir, business)
        if found is None or business not in self.urls:
            return 0, None
        auth = base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode()
        headers = {"Authorization": f"Basic {auth}", "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, raw = self.http("GET", f"{self.urls[business]}/api/v1/repos/{path}", headers, None, forgestart.TIMEOUT_SECONDS)
        except (OSError, ValueError, http.client.HTTPException):
            return 0, None
        try:
            return status, json.loads(raw) if status == 200 else None
        except ValueError:
            return status, ""

    def state(self, business: str, repository: str, run: str) -> str:
        """`going`, `ended:<how>`, `gone`, or `away`."""
        status, document = self._get(business, f"{repository}/actions/runs/{run}")
        if status == 404:
            return "gone"
        word = document.get("status") if isinstance(document, dict) else None
        if not isinstance(word, str):
            return "away"
        return f"ended:{word}" if word in ("success", "failure", "cancelled", "skipped") else "going"

    def running(self, business: str, repository: str, run: str) -> bool | None:
        """Whether this very run is running now; None when the forge did not say. A run that waits, for a runner or to be
        run again, is not: what asks for it is a job of it (labreads.py)."""
        status, document = self._get(business, f"{repository}/actions/runs/{run}")
        if status == 404:
            return False
        word = document.get("status") if isinstance(document, dict) and str(document.get("id")) == run else None
        return word == "running" if isinstance(word, str) and word != "unknown" else None

    def starter(self, business: str, repository: str, run: str) -> tuple | None:
        """(name, number) of the account that started the run; None when the forge did not say."""
        _status, document = self._get(business, f"{repository}/actions/runs/{run}")
        user = document.get("trigger_user") if isinstance(document, dict) else None
        return (user.get("login"), user.get("id")) if isinstance(user, dict) else None

    def labelled(self, business: str, repository: str, issue: str, label: int) -> bool | None:
        """Whether an issue has this label (by its number) now, and somebody else than a job's token was the last to set it.
        None when the forge did not say. Its timeline has an entry of `type` "label" for each change, the oldest first:
        `body` "1" for one that was set, empty for one taken off, and the label under its name of today (15.0.13)."""
        status, labels = self._get(business, f"{repository}/issues/{issue}/labels")
        if status == 404:
            return False
        if status != 200 or not isinstance(labels, list):
            return None
        if not any(isinstance(row, dict) and row.get("id") == label for row in labels):
            return False
        # Without a page it is given whole. With pages, one can come empty before the last: what the asker may not see is left out after it was cut.
        status, rows = self._get(business, f"{repository}/issues/{issue}/timeline")
        if status != 200 or not (rows is None or isinstance(rows, list)):       # too long to read: an entry of it may be the one that counts
            return None
        setter = None
        for row in rows or []:
            if isinstance(row, dict) and row.get("type") == "label" and row.get("body") == "1" and isinstance(row.get("label"), dict) and row["label"].get("id") == label:
                setter = row["user"].get("login") if isinstance(row.get("user"), dict) else ""
        return bool(setter) and setter.lower() != forgeid.FORGE_ACTOR

    def find(self, business: str, repository: str, workflow: str, inputs: dict, since: float, earlier=()) -> tuple:
        """(the number of the run the engine started since then with exactly these inputs, "found"); "" with `not_there` when the
        forge has no such run, `unsure` when there is more than this reads or one of the engine's can't be read, and `forge_away`.
        A run a job started with the same inputs has another starter, and is none; nor are the `earlier` runs of the same try."""
        unsure = False
        for page in range(1, LOOK_PAGES + 1):
            status, document = self._get(business, f"{repository}/actions/runs?limit={LOOK_PAGE}&page={page}")
            rows = document.get("workflow_runs") if isinstance(document, dict) else None
            if status != 200:
                return "", "forge_away"
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                return "", "unsure"             # a page too long to read stays so: it must not hold the chain for ever
            older = False
            for row in rows:
                if _moment(row.get("created")) < since:
                    older = True
                    continue
                same = None if str(row.get("id")) in earlier else self._is(row, workflow, inputs)
                if same:
                    return str(row["id"]), "found"
                unsure = unsure or same is False
            if older or len(rows) < LOOK_PAGE:
                return "", "unsure" if unsure else "not_there"
        return "", "unsure"

    @staticmethod
    def _is(row: dict, workflow: str, inputs: dict) -> bool | None:
        """True: this run. None: another one. False: one of the engine's for this file that the forge gave without readable inputs."""
        user = row.get("trigger_user")
        if not isinstance(user, dict) or user.get("login") != forgestart.ENGINE or row.get("workflow_id") != workflow:
            return None
        try:
            found = json.loads(row["event_payload"])["inputs"]
        except (KeyError, ValueError, TypeError):
            return False
        if not isinstance(found, dict) or type(row.get("id")) is not int:
            return False
        return True if found == inputs else None


def _moment(value) -> float:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return time.time()              # unreadable: never taken for an old one


# ------------------------------------------------------------------ the chain

UNAVAILABLE = (503, {"error": "unavailable"}, {"Retry-After": "10"})
NOT_YET = (503, {"error": "not_yet"}, {"Retry-After": "5"})
FORBIDDEN = (403, {"error": "forbidden"})
NOT_HELD = (409, {"error": "not_held"})
BAD = (400, {"error": "bad_request"})
# What the store refuses, said to a run by name; anything else is `forbidden`.
_SAID = ("old_try", "another_run", "over", "asked_differently", "claimed_before", "not_registered", "asked_for_more", "no_such_file", "waited_long", "unknown_start")


def whole_try(value) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[1-3]", value):
        return int(value)
    return value if type(value) is int and 1 <= value <= 3 else None


def named(data, more: tuple = ()) -> dict | None:
    """{"start", "step", "try"} of a request that has exactly these and `more`."""
    if not isinstance(data, dict) or set(data) - {"schema"} != {"start", "step", "try", *more} or data.get("schema", 1) != 1:
        return None
    number = whole_try(data["try"])
    if not isinstance(data["start"], str) or not START_RE.fullmatch(data["start"]) or not isinstance(data["step"], str) or not _STEP_RE.fullmatch(data["step"]) or number is None:
        return None
    return {"start": data["start"], "step": data["step"], "try": number}


def ticket_of(about) -> tuple | None:
    """Which ticket a chain is about, by the store's row (`about`): (repository, "issue" or "subject", which). The subject only where there
    is no number, for a start by hand may leave it out beside one. None for a chain that began with no ticket: no two of them are the same."""
    if not isinstance(about, dict) or not isinstance(about.get("repo"), str) or not about["repo"]:
        return None
    issue, subject = about.get("issue") or "0", about.get("subject")
    if not isinstance(issue, str) or not re.fullmatch(r"0|[1-9][0-9]{0,8}", issue):
        return None
    if issue != "0":
        return about["repo"].lower(), "issue", issue
    return (about["repo"].lower(), "subject", subject) if isinstance(subject, str) and subject else None


def _hash(grant: str) -> str:
    return hashlib.sha256(grant.encode("ascii")).hexdigest()


class RunChain:
    """`store(method, path, business, body) -> (status, answer)`, the session
    store as the relay writer (broker.py `claude_store`)."""

    def __init__(self, config: ChainConfig, store, log, wake=lambda: None, look: "ForgeLook | None" = None, clock=time.time):
        self.config, self._store, self.log, self.wake, self.look, self.clock = config, store, log, wake, look, clock
        # What `Open` left for `Work`: run -> {business, asked, by, repository, held (None: given), until}. Never written down.
        self.held: dict = {}
        self.taken_twice: collections.deque = collections.deque(maxlen=50)      # (when, start, step), for the shift doctor
        self.closed: list = []                  # (business, repository, ticket) that closed, for the store to hear
        self.checks_ended: dict = {}            # (business, repository@commit) -> [when the forge said a run on it ended, the store is to hear it]
        self.lock = threading.Lock()
        # Told when a step's run is done, waits or is replaced: (business, run, step). For what was given to that run alone,
        # to be taken back; it returns at once. It may be told twice, and not at all when the broker restarts just then.
        self.ended = lambda business, run, step: None
        # Whether this run's control repository may have this chain at all (forgeid.py `may`): (business, `who`'s answer).
        self.within = lambda business, by: True

    def done(self, business: str, run, step: str) -> None:
        try:
            if run:
                self.ended(business, str(run), step)
        except Exception as error:  # noqa: BLE001 - whoever listens never stops a chain
            self.log(event="run_chain", result="failed", part="ended", business=business, reason=type(error).__name__)

    def site(self, business: str) -> Site | None:
        return self.config.sites.get(business)

    def hand_file(self, business: str) -> str:
        site = self.site(business)
        return site.hand_workflow.rsplit("/", 1)[-1] if site is not None else ""

    def ask_store(self, business: str, do: str, **more) -> dict | None:
        """The store's answer, which may be a refusal; None when it did not take the ask."""
        status, answer = self._store("POST", "/v1/chain", business, {"schema": 1, "do": do, **more})
        return answer if status == 200 and isinstance(answer, dict) else None

    def _refusal(self, answer: dict) -> tuple:
        why = answer["refused"]
        if why == "unknown_run":            # the broker is still writing its number down
            return NOT_YET
        return (409, {"error": why, **({"file": answer["file"]} if "file" in answer else {})}) if why in _SAID else FORBIDDEN

    # ---- the tick

    def start(self, business: str, home: str, data, hand: bool = False) -> tuple:
        """A chain begins. `home` is the control repository the caller's own token names."""
        site = self.site(business)
        if not isinstance(data, dict) or set(data) != {"schema", "start", "kind", "name", "words"} or data["schema"] != 1 or not self._begins(data):
            return BAD
        if site is None or home not in site.homes or not isinstance(data["kind"], str) or data["kind"] not in site.kinds:
            return 409, {"error": "not_there"}
        if hand and (data["kind"] not in site.hand_kinds or data["words"].get("repo") not in site.hand_targets):
            return FORBIDDEN
        if data["words"].get("machine", ARM64) != ARM64:
            return BAD                          # amd64 is what a start that names no machine gets
        chain = CHAINS[data["kind"]]
        answer = self.ask_store(business, "begin", start=data["start"], home=home, kind=data["kind"], name=data["name"], words=data["words"],
                                step=chain.first, **{"else": chain.last})
        if answer is None:
            return UNAVAILABLE
        if "refused" in answer:
            return self._refusal(answer)
        self.wake()
        return 200, {"schema": 1, "result": answer["result"]}

    def show(self, business: str, home: str, data) -> tuple:
        """The chains of the caller's own control repository: the open ones and those that ended within `hours`, the newest first. With `before`
        (the last start it was shown, or null) a page of them and whether there are more; without, all of them or 503: who takes a part for the
        whole starts the rest again."""
        if (not isinstance(data, dict) or not {"schema", "hours"} <= set(data) <= {"schema", "hours", "kind", "before"} or data["schema"] != 1
                or type(data["hours"]) is not int or not 0 <= data["hours"] <= MAX_SHOW_HOURS):
            return BAD
        kind, before = data.get("kind"), data.get("before")
        if not (kind is None or (isinstance(kind, str) and _STEP_RE.fullmatch(kind))) or not (before is None or (isinstance(before, str) and START_RE.fullmatch(before))):
            return BAD
        answer = self.ask_store(business, "show", home=home, kind=kind, hours=data["hours"], before=before, most=500)
        if answer is None or (answer.get("more") and "before" not in data):
            return UNAVAILABLE
        if "refused" in answer:
            return self._refusal(answer)
        chains = [{**c, "steps": [{**s, "run": int(s["run"]) if s["run"] else None} for s in c["steps"]]} for c in answer["chains"]]
        return 200, {"schema": 1, "chains": chains, **({"more": answer["more"]} if "before" in data else {})}

    # ---- a home run

    def who(self, business: str, run: str) -> tuple:
        """({start, step, try, workflow, repository} this broker started the
        run for, None), or (None, an answer)."""
        answer = self.ask_store(business, "runs", runs=[run])
        if answer is None:
            return None, UNAVAILABLE
        found = answer["runs"].get(run)
        return (found, None) if found is not None else (None, NOT_YET)

    def holder(self, business: str, grant: str, settled: bool = False) -> tuple:
        """Whose a grant of `take` is, while that try goes on: ({"start", "step", "try", "run", "workflow", "repository", "name",
        "about"}, None), or (None, an answer). `about` is the ticket the chain began with (`repo`, `issue`, `subject`). For
        every route here that a home run asks something of. `settled`: also when its step is done, for one that only says
        again what was answered."""
        answer = self.ask_store(business, "holder", grant=_hash(grant)) if GRANT_RE.fullmatch(grant) else {"refused": "no_grant"}
        if answer is None:
            return None, UNAVAILABLE
        if "refused" in answer:
            return None, self._refusal(answer)
        if not answer["on"] and not settled:
            return None, FORBIDDEN
        found, no = self.who(business, answer["run"])
        return (None, no) if found is None else ({**found, "run": answer["run"]}, None)

    def open(self, business: str, run: str, attempt: str, data) -> tuple:
        """`Open`, by its identity token: which job takes this run's chain, and what it is left. Kept here in memory alone;
        a restart loses it, and the step is tried again."""
        asked = named(data, ("job", "hold"))
        if (asked is None or data["job"] != HOME_JOB or not isinstance(data["hold"], dict) or len(data["hold"]) > MAX_HELD
                or not all(_HELD_RE.fullmatch(k) and isinstance(v, str) and 1 <= len(v) <= MAX_HELD_VALUE and v.isascii() and v.isprintable() for k, v in data["hold"].items())):
            return BAD
        by, answer = self.who(business, run)
        if by is None:
            return answer
        if {k: by[k] for k in asked} != asked or attempt != "1" or not self.within(business, by):
            return FORBIDDEN
        now = self.clock()
        with self.lock:
            for old in [k for k, h in self.held.items() if h["until"] <= now]:
                del self.held[old]
            before = self.held.get(run)
            if before is not None and before["held"] is None:
                return NOT_HELD                         # given already: nothing is given twice
            self.held[run] = {"business": business, "asked": asked, "by": by, "repository": by["repository"], "held": dict(data["hold"]), "until": now + TAKE_SECONDS}
        return 200, {"schema": 1, "held": True}

    def take(self, data, job_of) -> tuple:
        """(the answer, why) for `Work`: its chain, its grant and what it was left, once. `job_of(business, job token, repository)`:
        ((run, job's name), None) as the forge says it, or (None, why). A 503 has spent nothing."""
        asked = named(data, ("run_id", "run_attempt", "job_token"))
        run = data["run_id"] if asked is not None else None
        if asked is None or not isinstance(run, str) or not _NUMBER_RE.fullmatch(run) or data["run_attempt"] != "1" or not isinstance(data["job_token"], str):
            return BAD, "bad_request"
        with self.lock:
            kept = dict(self.held.get(run) or {})
        if not kept:
            return NOT_HELD, "never_held"
        job, why = job_of(kept["business"], data["job_token"], kept["repository"])
        if job is None:
            return (UNAVAILABLE, "job_check_unavailable") if why == "unavailable" else (NOT_HELD, why)
        if job != (run, HOME_JOB):
            return NOT_HELD, "another_job"
        if not self.within(kept["business"], kept["by"]):
            return FORBIDDEN, "outside_its_limit"
        now = self.clock()
        with self.lock:
            entry = self.held.get(run)
            if entry is None or entry["until"] <= now:
                return NOT_HELD, "too_late"
            if entry["held"] is None:
                self.taken_twice.append((now, asked["start"], asked["step"]))
                return NOT_HELD, "given_before"
            if entry["asked"] != asked:
                return NOT_HELD, "another_step"
            left, entry["held"] = entry["held"], None       # given from here on, whatever becomes of the answer
        answer = self._open(kept["business"], run, asked)
        if answer[0] == 503:
            with self.lock:
                if self.held.get(run) is entry:
                    entry["held"] = left                    # nothing was given
            return answer, "store_unavailable"
        if answer[0] != 200:
            return answer, str(answer[1]["error"])
        return (200, {**answer[1], "held": left}), "ok"

    def earlier(self, business: str, by: dict, data) -> tuple:
        """The results of an ended chain of the same control repository, for a run that goes on with its work: of the same
        ticket: by its start, or by the number of one of its home runs, `{"run": "<number>"}`."""
        asked = data.get("earlier") if isinstance(data, dict) and set(data) - {"schema"} == {"earlier"} else None
        form = START_RE
        if isinstance(asked, dict) and set(asked) == {"run"}:
            asked, form = asked["run"], _NUMBER_RE
        if not isinstance(asked, str) or not form.fullmatch(asked):
            return BAD
        chain = next((c for c in CHAINS.values() if (s := c.steps.get(by["step"])) and s.place == "home" and s.workflow == by["workflow"]), None)
        if chain is None or not chain.rounds:
            return FORBIDDEN
        return self._open(business, by["run"], {k: by[k] for k in ("start", "step", "try")}, asked)

    def _open(self, business: str, run: str, asked: dict, earlier: str = "") -> tuple:
        grant = secrets.token_urlsafe(32)
        answer = self.ask_store(business, "earlier" if earlier else "open", **asked, run=run, grant=_hash(grant), seconds=OPEN_SECONDS, **({"earlier": earlier} if earlier else {}))
        if answer is None:
            return UNAVAILABLE
        if "refused" in answer:
            return self._refusal(answer)
        # What the run is about goes by `words`; the machine its room steps ask for is said beside them (a review's `read` takes no word it doesn't know).
        machine = answer["words"].get("machine") if isinstance(answer.get("words"), dict) else None
        if machine is not None:
            answer = {**answer, "words": {k: v for k, v in answer["words"].items() if k != "machine"}, "machine": machine}
        return 200, {"start": earlier or asked["start"], **answer, "grant": grant, "files_url": self.config.files_url}

    def ask(self, business: str, by: dict, data) -> tuple:
        """The next step, a room's or one of home's own, with its files. Who asks is `holder`'s word; what may be asked for is the chain's table."""
        if not isinstance(data, dict) or not {"step", "purpose", "files"} <= set(data) or data.get("schema", 1) != 1:
            return BAD
        kind = next((k for k, c in CHAINS.items() if (s := c.steps.get(by["step"])) and s.place == "home" and s.workflow == by["workflow"]), None)
        mine, step = step_of(kind, by["step"]), step_of(kind, data["step"]) if isinstance(data["step"], str) else None
        if step is None or data["step"] not in mine.asks or data["purpose"] not in step.purposes:
            return FORBIDDEN
        words = {k: v for k, v in data.items() if k not in ("schema", "step", "files")}
        if step.lab and (no := self._lab(business, by)) is not None:
            return no
        if not step.lab and step.place == "room" and (by.get("about") or {}).get("lab") == "yes" and any(CHAINS[kind].steps[s].lab for s in mine.asks):
            return 409, {"error": "lab_only"}           # this chain began for a ticket that needs the lab: without it the work would go wrong unseen
        files, why = self._files(data["files"], MAX_SCAN_IN_BYTES if data["step"] == "scan" else MAX_IN_BYTES)
        if set(words) - {"purpose", "account", "session_anchor", "repository", "issue", "acts", "google"} or not self._words(words) or files is None:
            return why or BAD
        if data["purpose"] in FILES_ONLY or step.place == "home":
            if set(words) != {"purpose"}:
                return BAD
        elif type(words.get("account")) is not int or not 1 <= words["account"] <= 99:
            return BAD
        job = web_job(business, kind, data["step"], by.get("name"))
        if job:
            words["web_job"] = job          # the broker's own word: no asker may send it
        grant = secrets.token_urlsafe(32)
        answer = self.ask_store(business, "ask", start=by["start"], by=by["step"], by_try=by["try"], run=by["run"], step=data["step"], place=step.place, then=step.then or None,
                                words=words, files=files, grant=_hash(grant), seconds=ASK_SECONDS, **{"else": CHAINS[kind].last})
        if answer is None:
            return UNAVAILABLE
        if "refused" in answer:
            return self._refusal(answer)
        if answer["state"] == "ready":
            self.wake()
            self.done(business, by["run"], by["step"])
        return 200, {**answer, "grant": grant if answer["send"] else None, "files_url": self.config.files_url}

    def _lab(self, business: str, by: dict) -> tuple | None:
        """None when this chain's ticket may have a run that reads the lab, else the answer. Three things, none of them the
        asker's word: its repository is on the list, the tick said so when the chain began (`lab` in its words), and the
        ticket has the label now, last set by somebody else than a job's own token (`forgejo-actions`): what a job runs, a
        model may have written. The label counts by its number, since a job may rename another one to `lab`."""
        about = by.get("about") or {}
        repo, issue = about.get("repo"), str(about.get("issue") or "")
        found = next(((name, label) for name, label in self.site(business).lab.items() if isinstance(repo, str) and name.split("/", 1)[1].lower() == repo.lower()), None)
        if found is None or about.get("lab") != "yes" or not _NUMBER_RE.fullmatch(issue):
            return 409, {"error": "not_lab"}
        said = self.look.labelled(business, found[0], issue, found[1]) if self.look is not None else None
        return None if said else UNAVAILABLE if said is None else (409, {"error": "not_lab"})

    def end(self, business: str, by: dict, data) -> tuple:
        """`stop`: on to the last step, which finds `words` as its own. `over`: the chain is done. `wait`: the same step again, in the same try, when the commit's
        checks are done or after `seconds`: no runner is held meanwhile."""
        if not isinstance(data, dict) or data.get("schema", 1) != 1:
            return BAD
        to, keys = data.get("to"), set(data) - {"schema"}
        at = {k: by[k] for k in ("start", "step", "try", "run")}
        if to == "wait":
            if (keys != {"to", "for", "seconds"} or not (data["for"] is None or (isinstance(data["for"], str) and _FOR_RE.fullmatch(data["for"])))
                    or type(data["seconds"]) is not int or not 30 <= data["seconds"] <= 1800):
                return BAD
            answer = self.ask_store(business, "wait", **at, seconds=data["seconds"], **{"for": data["for"]})
        else:
            again = data.get("next")
            if to not in ("stop", "over") or keys - {"why", "next", "words", "keep"} != {"to"} or "keep" in keys and (to != "over" or data["keep"] is not True) or "words" in keys and (to != "stop" or not self._words(data["words"])) or not (data.get("why") is None or isinstance(data["why"], str)):
                return BAD
            if again is not None and (to != "over" or not isinstance(again, dict) or set(again) != {"start", "name", "words"} or not self._begins(again)):
                return BAD
            mine = next((s for c in CHAINS.values() if (s := c.steps.get(by["step"])) and s.place == "home" and s.workflow == by["workflow"]), None)
            if mine is None or (to == "over") != mine.ends and not (mine.ends and mine.asks):
                return FORBIDDEN
            if again is not None:
                # The same ticket's next round, by the store's own look at both; of this kind, from its first step.
                chain = next(c for c in CHAINS.values() if c.steps.get(by["step"]) is mine)
                if not chain.rounds:
                    return FORBIDDEN
                again = {**again, "step": chain.first, "else": chain.last}
            # What stays for the ticket's next round is the model's own result, and nothing else a chain left.
            keep = [name for c in CHAINS.values() if c.steps.get(by["step"]) is mine for name, s in c.steps.items() if s.place == "room" and s.works] if "keep" in keys else None
            if keep == []:                      # a chain without further rounds: said, or its last step would think it kept
                return FORBIDDEN
            answer = self.ask_store(business, "end", **at, to=to, why=why_words(data.get("why")) or None, next=again,
                                    **({"words": data["words"]} if "words" in keys else {}), **({"keep": keep} if keep else {}))
        if answer is None:
            return UNAVAILABLE
        if "refused" in answer:
            return self._refusal(answer)
        if to == "wait" and data["for"] is not None:
            self._missed(business, data["for"])
        self.wake()
        self.done(business, by["run"], by["step"])
        kept = answer.get("keep")
        if kept is not None:
            self.log(event="run_chain", result="work_kept" if kept["kept"] else "work_not_kept", business=business, start=by["start"], bytes=kept["bytes"],
                     **{k: kept[k] for k in ("why", "limit", "until") if k in kept})
        return 200, {"schema": 1, "result": answer["result"], **({"keep": kept} if kept is not None else {})}

    def kept(self, business: str, home: str, data) -> tuple:
        """For the tick: whose work is kept for a next round, of its own control repository; and with `letgo`, that these
        chains' need not be any more, for their ticket is closed or its work landed."""
        if not isinstance(data, dict) or data.get("schema") != 1 or not set(data) <= {"schema", "letgo"}:
            return BAD
        if "letgo" not in data:
            answer = self.ask_store(business, "keeps", home=home)
            return UNAVAILABLE if answer is None else (200, {"schema": 1, "keeps": answer["keeps"]}) if "refused" not in answer else self._refusal(answer)
        starts = data["letgo"]
        if not isinstance(starts, list) or not 1 <= len(starts) <= 500 or not all(isinstance(s, str) and START_RE.fullmatch(s) for s in starts):
            return BAD
        answer = self.ask_store(business, "letgo", home=home, starts=starts, ticket=None)
        if answer is None:
            return UNAVAILABLE
        if "refused" in answer:
            return self._refusal(answer)
        if answer["gone"]:
            self.log(event="run_chain", result="work_let_go", business=business, starts=answer["gone"], by="tick")
        return 200, {"schema": 1, "gone": answer["gone"]}

    def ticket_closed(self, business: str, repo: str, issue: str) -> None:
        """The forge said a ticket closed. Only written down, as `checks_done`; what is lost here the tick lets go."""
        if self.site(business) is None:
            return
        with self.lock:
            if len(self.closed) < MOST_CHECKS_KEPT:
                self.closed.append((business, repo, issue))
        self.wake()

    def tell_closed(self, business: str) -> None:
        began = self.clock()
        while self.clock() - began <= TELL_SECONDS:
            with self.lock:
                entry = next((e for e in self.closed if e[0] == business), None)
                if entry is None:
                    return
                self.closed.remove(entry)
            answer = self.ask_store(business, "letgo", home=None, starts=None, ticket={"repo": entry[1], "issue": entry[2]})
            if answer is None:
                return                          # the tick lets it go
            if answer.get("gone"):
                self.log(event="run_chain", result="work_let_go", business=business, starts=answer["gone"], by="event")
        self.wake()

    def checks_done(self, business: str, repositories, commit: str, by: tuple = ("", "")) -> bool:
        """The forge said a run on a commit ended: who waits for its checks is due now. `repositories`: the names it goes by
        (the working copy's on the forge, and the company's own). Only written down here: the keeper tells the store, for the
        webhook has no time for that. `by`: (the run's repository, its workflow's file). A chain's own runs are nobody's
        checks: a step that waits for its control repository's commit would wake itself, each time it ends to wait. Whether it was taken."""
        names, site = [name for r in repositories if _FOR_RE.fullmatch(name := f"{r}@{commit}")], self.site(business)
        if site is None or not names:
            return False
        places = {"room"} if by[0].lower() == site.room.lower() else {"home"} if by[0].lower() in {r.lower() for r in site.homes} else set()
        if any(s.place in places and by[1] in (s.workflow, s.on(ARM64).workflow) for c in CHAINS.values() for s in c.steps.values()):
            return False
        with self.lock:
            if len(self.checks_ended) >= MOST_CHECKS_KEPT:
                return False                    # each waiting step looks again at its time
            for name in names:
                self.checks_ended[business, name] = [self.clock(), True]
        self.wake()
        return True

    def _missed(self, business: str, name) -> None:
        """A step waits from now on: for something that ended while it was looking? That wakes it, once, or it would never wait."""
        with self.lock:
            ended = self.checks_ended.get((business, name))
            if ended is not None:
                ended[1] = True

    def tell_checks(self, business: str) -> None:
        """The store hears which commits had a run end. One that woke nobody is kept a while, for a step that looked just
        before and says only now that it waits."""
        with self.lock:
            now = self.clock()
            self.checks_ended = {k: v for k, v in self.checks_ended.items() if v[0] > now - CHECKS_KEPT_SECONDS}
            new = [(k, v) for k, v in self.checks_ended.items() if k[0] == business and v[1]]
        for key, entry in new:
            if self.clock() - now > TELL_SECONDS:
                self.wake()                     # the rest after what is due was started: none of that waits long for a slow store
                return
            with self.lock:
                entry[1] = False
            answer = self.ask_store(business, "woke", **{"for": key[1]})
            if answer is None:
                return                          # each waiting step looks again at its time
            if answer.get("woken"):
                with self.lock:
                    if self.checks_ended.get(key) is entry:         # used up, whoever began to wait meanwhile; a newer word is another entry
                        del self.checks_ended[key]

    # ---- a room run

    def serves(self, business: str, repository: str, workflow: str) -> bool:
        """Whether this file of this room is a step's of the chains that run here: then what a run of it is for, its row says alone."""
        site = self.site(business)
        return site is not None and repository.lower() == site.room.lower() and any(
            step.place == "room" and workflow in (step.workflow, step.on(ARM64).workflow) for kind in site.kinds for step in CHAINS[kind].steps.values())

    def register(self, business: str, repository: str, workflow: str, run: str, data) -> tuple:
        """({"kind", "step": Step, "words"}, None) when this run is the one started for the step it names; else (None, an answer)."""
        asked, site = named(data), self.site(business)
        if asked is None or site is None or repository.lower() != site.room.lower():
            return None, FORBIDDEN
        answer = self.ask_store(business, "register", **asked, place="room", run=run)
        if answer is None:
            return None, UNAVAILABLE
        if "refused" in answer:
            return None, self._refusal(answer)
        step = step_of(answer["kind"], asked["step"])
        step = step.on(answer.get("machine")) if step is not None else None
        if step is None or step.place != "room" or step.workflow != workflow:
            return None, FORBIDDEN
        return {"kind": answer["kind"], "step": step, "words": answer["words"]}, None

    def claim(self, business: str, run: str, asked: dict, pod: str, tries: int = 2) -> tuple:
        """(the claim's part of the redeem answer, None), or (None, an answer).
        Asked again with the same grant when the store's answer was lost: the pod can't claim twice."""
        grant = secrets.token_urlsafe(32)
        answer = None
        for _ in range(tries):
            answer = self.ask_store(business, "claim", **asked, run=run, pod=pod[:260], grant=_hash(grant), seconds=CLAIM_SECONDS)
            if answer is not None:
                break
        if answer is None:
            return None, UNAVAILABLE
        if "refused" in answer:
            return None, self._refusal(answer)
        return {**asked, "try": str(asked["try"]), "grant": grant, "files_url": self.config.files_url,
                "in": {name: {"sha256": f["sha256"], "bytes": f["bytes"]} for name, f in answer["in"].items()}, "out": dict(OUT_BYTES)}, None

    # ---- shapes

    def _begins(self, data: dict) -> bool:
        """A start's key, name and words."""
        return (isinstance(data["start"], str) and START_RE.fullmatch(data["start"]) is not None and isinstance(data["name"], str)
                and 1 <= len(data["name"]) <= 200 and data["name"].isprintable() and self._words(data["words"]))

    @staticmethod
    def _words(value) -> bool:
        return isinstance(value, dict) and len(json.dumps(value, separators=(",", ":"))) <= MAX_WORDS

    @staticmethod
    def _files(value, most: int) -> tuple:
        """(the files as the store takes them, None), or (None, an answer or None)."""
        if not isinstance(value, dict) or len(value) > MAX_FILES:
            return None, None
        out, total = {}, 0
        for name, entry in value.items():
            if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or runfiles.way_of(name) != "in" or not isinstance(entry, dict):
                return None, None
            if set(entry) == {"from"}:
                found = _FROM_RE.fullmatch(entry["from"]) if isinstance(entry["from"], str) else None
                if found is None:
                    return None, None
                entry = {"from": f"{found[1]}/{runfiles.way_of(found[2])}/{found[2]}"}
            elif (set(entry) - {"shared"} != {"sha256", "bytes"} or not isinstance(entry["sha256"], str) or not _HASH_RE.fullmatch(entry["sha256"])
                    or type(entry["bytes"]) is not int or entry["bytes"] < 1 or ("shared" in entry and not (isinstance(entry["shared"], str) and _SHARED_RE.fullmatch(entry["shared"])))):
                return None, None
            else:
                total += entry["bytes"]
            out[name] = dict(entry)
        if total > most:
            return None, (413, {"error": "too_big", "bytes": total, "limit": most})
        return out, None


def why_words(value) -> str:
    """A reason in the few characters a row takes."""
    text = _WHY_BAD.sub(" ", str(value or "").lower()).strip()[:200].strip()
    return text if text and text[0].isalnum() else f"x {text}"[:200].strip() if text else ""


# ------------------------------------------------------------------ the keeper

@dataclass
class Keeper:
    """The one thread that starts what is due and finds what got lost."""
    chain: RunChain
    starter: forgestart.ForgeStarter
    look: ForgeLook
    delete: object                      # (key) -> True when the storage has it no more
    log: object
    clock: object = time.time
    swept: float = 0.0
    copy: object = None                 # (key, to) -> True when the storage made it
    copied: float = 0.0
    changed: threading.Event = field(default_factory=threading.Event)

    def wake(self) -> None:
        self.changed.set()

    def start(self, stop: threading.Event) -> None:
        def run():
            while not stop.is_set():
                self.changed.wait(LOOK_SECONDS)
                self.changed.clear()
                self.once()
        threading.Thread(target=run, name="run-chain", daemon=True).start()

    def once(self) -> None:
        for business in self.chain.config.sites:
            for part in (self.chain.tell_checks, self.starts, self.lost, self.chain.tell_closed, self.copies, self.sweep):
                try:
                    part(business)
                except Exception as error:  # noqa: BLE001 - one bad row never ends the keeper
                    self.log(event="run_chain", result="failed", part=part.__name__, business=business, reason=type(error).__name__)

    @staticmethod
    def _sent(step: dict) -> dict:
        return {"start": step["start"], "step": step["step"], "try": str(step["try"])}

    def _where(self, business: str, step: dict) -> tuple:
        """(the repository this step's run is of, its workflow file)."""
        site, found = self.chain.site(business), step_of(step["kind"], step["step"])
        return (step["home"] if step["place"] == "home" else site.room), found.on(step.get("machine")).workflow if found is not None and found.place == step["place"] else ""

    def _said(self, business: str, step: dict, result: str, **more) -> None:
        self.log(event="run_chain", result=result, business=business, start=step["start"], step=step["step"], number=step["try"], **more)

    @staticmethod
    def _at(step: dict) -> dict:
        return {"start": step["start"], "step": step["step"], "try": step["try"]}

    def starts(self, business: str) -> None:
        for _ in range(MOST_BATCHES):
            answer = self.chain.ask_store(business, "take", most=10)
            steps = answer["steps"] if answer else []
            for step in steps:
                self.dispatch(business, step)
            if len(steps) < 10:
                return
        self.changed.set()                  # the rest right after what got lost was looked for: a long queue never keeps that waiting

    def dispatch(self, business: str, step: dict) -> None:
        """The row is `started` already. An answer that got lost is left so: `lost` looks for the run a minute later."""
        repository, workflow = self._where(business, step)
        what, run = self.starter.start(business, start_kind(workflow), repository, self._sent(step)) if workflow else ("no_such_step", 0)
        self._said(business, step, what, repo=repository, run=run or None)
        if what == "started" and run:
            self.keep(business, step, repository, workflow, str(run), "answer")
        elif what not in ("started", "away"):
            self.chain.ask_store(business, "unsent", **self._at(step), turn=step["turn"], why=what, seconds=AGAIN_SECONDS)

    def keep(self, business: str, step: dict, repository: str, workflow: str, run: str, proved: str) -> None:
        for _ in range(3):
            answer = self.chain.ask_store(business, "sent", **self._at(step), turn=step["turn"], run=run, repository=repository, workflow=workflow, proved=proved)
            if answer is not None:
                if "refused" in answer:
                    self._said(business, step, "not_kept", run=run, reason=answer["refused"])
                return
        # Not written down: `lost` finds the run by its inputs.

    def lost(self, business: str) -> None:
        answer = self.chain.ask_store(business, "watch", most=20)
        for step in answer["steps"] if answer else []:
            repository, workflow = self._where(business, step)
            if step["run"] is None:
                started = _moment(step["started_at"])
                run, word = self.look.find(business, repository, workflow, self._sent(step), started - 60, step["earlier"])
                self._said(business, step, word, run=run or None)
                if run:
                    self.keep(business, step, repository, workflow, run, "inputs")
                elif word == "not_there" or self.clock() - started > {"unsure": UNSURE_SECONDS}.get(word, AWAY_SECONDS):
                    # Should the first run come after all, only the run written down gets anything (`open`, `register`).
                    self.chain.ask_store(business, "unsent", **self._at(step), turn=step["turn"], why=word, seconds=5)
                continue
            state = self.look.state(business, repository, step["run"])
            if state.startswith("ended:") or state == "gone":
                answer = self.chain.ask_store(business, "ended", **self._at(step), run=step["run"], why=state.replace("ended:", "the run ended: ") if state != "gone" else "the run is gone")
                self.chain.done(business, step["run"], step["step"])
                self._said(business, step, "ended", run=step["run"], reason=state, then=(answer or {}).get("result") or (answer or {}).get("refused"))
            else:
                self.chain.ask_store(business, "look", **self._at(step), turn=step["turn"], seconds=STILL_SECONDS)

    def copies(self, business: str) -> None:
        """Kept work gets its own copy, under `kept/`. Until it has one the first files stand, for a day."""
        if self.copy is None or self.clock() - self.copied < COPY_SECONDS:
            return
        self.copied = began = self.clock()
        answer = self.chain.ask_store(business, "copies", most=20)
        for start in (answer or {}).get("lost", ()):
            self.log(event="run_chain", result="work_not_kept", business=business, start=start, why="never_copied")
        for one in (answer or {}).get("copies", ()):
            if self.clock() - began > SWEEP_MOST_SECONDS:
                break                           # named again
            if self.copy(one["from"], one["to"]):
                self.chain.ask_store(business, "copied", key=one["to"])
            else:
                self.log(event="run_chain", result="copy_failed", business=business)

    def sweep(self, business: str) -> None:
        if self.clock() - self.swept < SWEEP_SECONDS:
            return
        self.swept = self.clock()
        answer = self.chain.ask_store(business, "sweep", most=100)
        keys = answer["keys"] if answer else []
        gone, began = [], self.clock()
        for key in keys:
            if self.clock() - began > SWEEP_MOST_SECONDS:
                break                           # a slow storage: starts go first, and the store names the rest again
            if self.delete(key):
                gone.append(key)
        if gone:
            self.chain.ask_store(business, "swept", keys=gone)
        if keys:
            self.log(event="run_chain", result="swept", business=business, files=len(gone), left=len(keys) - len(gone))


# Why a chain's work didn't stay for its ticket's next round, of the words the store has for it: those somebody has to hear of.
LOST = ("no_room", "too_big", "never_copied")


def observed(chain: RunChain, business: str, streams: dict, now: float) -> dict | None:
    """For /v1/observe: how many chains go, the oldest, those that failed in the last day, those whose work did not stay for
    the next round, and what is kept. None: the store did not say."""
    rows, before = {}, None
    while True:                                             # the newest come first, and the oldest is the one to hear of
        answer = chain.ask_store(business, "show", home=None, kind=None, hours=24, before=before, most=500)
        if answer is None or "refused" in answer:
            return None
        rows.update((c["start"], c) for c in answer["chains"])
        if not answer.get("more") or not answer["chains"]:
            break
        before = answer["chains"][-1]["start"]
    going = [c for c in rows.values() if c["state"] == "open"]
    lost = [c for c in rows.values() if c.get("not_kept") in LOST]
    return {"schema": 1, "open": len(going), "oldest_seconds": int(max((now - _moment(c["created_at"]) for c in going), default=0)),
            "failed": [{"start": c["start"], "home": c["home"], "name": c["name"], "why": c["why"], "at": c["over_at"]} for c in rows.values() if c["state"] == "failed"][:20],
            # Without room every ticket is one, so those of another cause are never behind them.
            "no_room": sum(1 for c in lost if c["not_kept"] == "no_room"),
            "not_kept": [{"start": c["start"], "name": c["name"], "why": c["not_kept"], "at": c["over_at"]} for c in lost if c["not_kept"] != "no_room"][:20],
            "taken_twice": [{"at": int(at), "start": start, "step": step} for at, start, step in list(chain.taken_twice) if now - at < 86400],
            "kept": answer["kept"], "streams": streams}
