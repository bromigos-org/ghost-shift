"""A run's pass: how a job with no identity of its own writes what its run may
write (docs/security.md, "A run's pass").

The jobs that write a run's records handle what a model wrote, and a job that
does holds no right to identity tokens: such a token could be asked for with
any audience, for any service that trusts them. So a job of the same run that
may hold one, and handles nothing of a model's, asks the broker for a pass and
hands it on. It opens the one route of each of its kinds (KINDS) and nothing
else: `ledger`, the run's own ledger lines; `ledger_read`, the ledgers of its own
control repository; `forge_read`, `forge_issue` and
`forge_log`, what a job reads and writes on the lab's forge of a repository that
moved there. A pass of a forge kind has a scope: the repositories,
and the ticket and pull request, the run is about. A run at GitHub gets `ledger`
alone (broker.py `GITHUB_PASS_KINDS`).

A pass is 256 random bits. The broker keeps its SHA-256 only, with what the
identity token proved: the business, the place (`github` or `forge`), the
repository, the run and its attempt, and the workflow file. All of that is
stamped from here, never from a request. It is good many times, for
PASS_SECONDS; for a run the session store knows to be over it is refused
there (sessions.py `run_over`), and for the other kinds by the broker
(broker.py `_run_ended`), which looks at most every LOOK_SECONDS.

The scope is what the asking job says, for no token names a run's inputs; only
a chain's run on the forge has it from the store (`chain_scope`). That
job runs main's code and no model, and no job is handed a pass unless the start
check held the inputs to the planner's line: the trust an App token minted in
these workflows has.

Kept in the broker's state file (state.py), so a restart forgets none but one
made in its last second. A pass that is not known is refused: the writer then
does what it does without one.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, replace

__all__ = ["PASS_RE", "PASS_SECONDS", "MAX_PASSES", "LOOK_SECONDS", "KINDS", "MAX_ASK_BYTES", "MAX_SCOPES", "CHAIN", "Scope", "Pass", "Passes", "read_ask", "chain_scope"]

PASS_RE = re.compile(r"[A-Za-z0-9_-]{43}")
# The longest a run can go on: its jobs' own limits add up to about 14 hours (work.yml, a six-hour agent job among
# them), and a job can wait hours for a runner.
PASS_SECONDS = 24 * 3600
# A day's runs of every business, several times over. Full, the oldest goes: its run writes as it did before.
MAX_PASSES = 10_000
# How often it is asked whether a pass's run is over, at most.
LOOK_SECONDS = 300
# How long that may take in all, however slowly the answer comes: past it nobody said.
LOOK_WAIT = 6
# How many of these may be out at once, those nobody waits for any more among them; one more is not asked.
MAX_LOOKS = 8
# All the scopes held, in characters of the state file (`snapshot`), which the broker's other stores share: past it the
# oldest pass with a scope goes. MAX_PASSES counts the `ledger` passes and those with a scope each by themselves.
MAX_SCOPES = 2 * 1024 * 1024
# {a pass's kind: the one route it opens, by its name in `prove_writer`}.
# Four of them read, each as much as a GitHub token of one right does (forgereads.py PASS_KINDS): `forge_read` all of it.
KINDS = {"ledger": "ledger_write", "ledger_read": "ledger_read", "verdict": "verdict", "forge_read": "forge_read", "forge_tickets": "forge_tickets", "forge_pulls": "forge_pulls", "forge_code": "forge_code",
         "forge_issue": "forge_issue", "forge_log": "forge_log"}
# The kinds that have no scope: what they open is the run's own, by the run alone.
UNSCOPED = ("ledger", "ledger_read")
# The shape of an ask (`read_ask`): every repository a business may have moved, several times over.
MAX_ASK_BYTES, MAX_REPOS, MAX_NUMBER = 4096, 100, 10 ** 9
_REPO_NAME_RE, _SUBJECT_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"), re.compile(r"plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
PLACES = ("github", "forge")
# The scope of a chain's run, in its ask: the ticket or pull request the chain began with.
CHAIN = "chain"
_REVIEW_NAME_RE = re.compile(r"review ([A-Za-z0-9_][A-Za-z0-9_.-]{0,99})#([1-9][0-9]{0,8}) [0-9a-f]{40}")
_TEXTS = {"business": re.compile(r"[a-z0-9][a-z0-9-]{0,59}"), "place": re.compile("|".join(PLACES)),
          "repository": re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}"),
          "workflow": re.compile(r"[a-z0-9][a-z0-9-]{0,60}\.yml"), "run_id": re.compile(r"[1-9][0-9]{0,17}"), "run_attempt": re.compile(r"[1-9][0-9]{0,5}")}


@dataclass(frozen=True)
class Scope:
    """What a run is about, as its clean job said: the names of its repositories, in the run's own organisation. None of
    the others means "not known when it was asked" (a work run's pull request), never "any"."""
    repos: tuple
    issue: int | None = None
    pull: int | None = None
    subject: str | None = None

    def has(self, repo: str) -> bool:
        return isinstance(repo, str) and repo.lower() in {name.lower() for name in self.repos}

    def size(self) -> int:
        """Its characters in the state file, about, its kinds and its pass's other texts with it."""
        return sum(len(name) + 4 for name in self.repos) + 200

    def document(self) -> dict:
        return {"repos": list(self.repos), "issue": self.issue, "pull": self.pull, "subject": self.subject}


def _scope(data) -> Scope | None:
    """A scope from its document, every field of it there and in shape; None otherwise."""
    if not isinstance(data, dict) or set(data) != {"repos", "issue", "pull", "subject"} or not isinstance(data["repos"], list) or not 1 <= len(data["repos"]) <= MAX_REPOS:
        return None
    if not all(isinstance(name, str) and _REPO_NAME_RE.fullmatch(name) for name in data["repos"]) or len({name.lower() for name in data["repos"]}) != len(data["repos"]):
        return None
    if any(data[name] is not None and (type(data[name]) is not int or not 1 <= data[name] < MAX_NUMBER) for name in ("issue", "pull")):
        return None
    if data["subject"] is not None and (not isinstance(data["subject"], str) or not _SUBJECT_RE.fullmatch(data["subject"])):
        return None
    return Scope(tuple(data["repos"]), data["issue"], data["pull"], data["subject"])


def _once(items) -> dict:
    """An object whose every key is there once: two readers must not each be satisfied by another of the two."""
    found = dict(items)
    if len(found) != len(items):
        raise ValueError("a key twice")
    return found


def _kinds(data) -> tuple | None:
    if not isinstance(data, list) or not data or not all(isinstance(kind, str) and kind in KINDS for kind in data) or len(set(data)) != len(data):
        return None
    if set(data) & set(UNSCOPED) and len(data) > 1:
        return None         # each a pass of its own: who reads the ledgers needn't write them, and neither has a scope
    return tuple(data)


def read_ask(body: bytes) -> tuple | None:
    """(kinds, scope) of an ask for a pass, or None. An empty body is a `ledger` pass, as before there were kinds; else
    {"schema": 1, "kinds": [...], "scope": {"repos", "issue", "pull", "subject"}}. A pass of UNSCOPED has none (null).
    A run of a chain on the forge can't name its ticket and says CHAIN for the scope: the broker takes it from the store
    (`chain_scope`), so whoever gets that word here must put a Scope in its place."""
    if body.strip() in (b"", b"{}"):
        return ("ledger",), None
    try:
        data = json.loads(body, object_pairs_hook=_once) if len(body) <= MAX_ASK_BYTES else None
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {"schema", "kinds", "scope"} or type(data["schema"]) is not int or data["schema"] != 1:
        return None
    kinds = _kinds(data["kinds"])
    if kinds is None:
        return None
    if kinds[0] in UNSCOPED:
        return (kinds, None) if data["scope"] is None else None
    scope = CHAIN if data["scope"] == CHAIN else _scope(data["scope"])
    return None if scope is None else (kinds, scope)


def chain_scope(kind: str, name: str, about: dict) -> Scope | None:
    """What a chain on the forge is about, from the store's row of its run (runchain.py `who`): the one repository its start
    named, with the ticket. A review's pull request is in its chain's name, `review <repository>#<number> <commit>`, and a
    review whose name isn't that, or is another repository's, has no scope. None too for a chain that began with no
    repository (a scheduled job's)."""
    if not isinstance(about, dict) or not isinstance(about.get("repo"), str):
        return None
    issue, subject, pull = about.get("issue") or "0", about.get("subject") or None, None
    if not isinstance(issue, str) or not re.fullmatch(r"0|[1-9][0-9]{0,8}", issue):
        return None
    if kind == "review":
        found = _REVIEW_NAME_RE.fullmatch(name) if isinstance(name, str) else None
        if found is None or found[1].lower() != about["repo"].lower():
            return None
        pull = int(found[2])
    return _scope({"repos": [about["repo"]], "issue": int(issue) or None, "pull": pull, "subject": subject})


@dataclass(frozen=True)
class Pass:
    business: str
    place: str
    repository: str
    workflow: str
    run_id: str
    run_attempt: str
    expires: float
    kinds: tuple = ("ledger",)
    scope: Scope | None = None
    # Whether the run's repository is public, as the token it was asked with says; None when that didn't, or for `ledger`.
    public: bool | None = None


def _key(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _within(seconds: float, looks: threading.Semaphore, ask, held: Pass):
    """`ask(held)`, or None when it took longer, failed, or as many others as may be are still out."""
    said: list = []
    if not looks.acquire(blocking=False):
        return None

    def run() -> None:
        try:
            said.append(ask(held))
        except Exception:  # noqa: BLE001 - nobody said
            pass
        finally:
            looks.release()
    asking = threading.Thread(target=run, name="pass-look", daemon=True)
    asking.start()
    asking.join(seconds)
    return said[0] if said else None


class Passes:
    """The passes given out, by their SHA-256."""

    def __init__(self, most: int = MAX_PASSES):
        self._lock, self._held, self._most = threading.Lock(), {}, most
        self._looked: dict = {}         # a pass's hash -> when its run was last asked after
        self._looks = threading.BoundedSemaphore(MAX_LOOKS)
        self._asking: dict = {}         # a pass's hash -> the lock of who asks now

    def __len__(self) -> int:
        return len(self._held)

    def give(self, business: str, place: str, repository: str, workflow: str, run_id: str, run_attempt: str, now: float,
             kinds: tuple = ("ledger",), scope: Scope | None = None, public: bool | None = None) -> tuple:
        """A new pass of this run, and when it ends. The caller proved the run; the text is nowhere but in the answer."""
        value, made = secrets.token_urlsafe(32), Pass(business, place, repository, workflow, run_id, run_attempt, now + PASS_SECONDS, kinds, scope, public if scope is not None else None)
        with self._lock:
            self._sweep(now)
            # Room for it: the oldest of its own sort go, `ledger` passes or those with a scope, never one of the other.
            like = [(other, held.scope.size() if held.scope is not None else 0) for other, held in self._held.items() if (held.scope is None) == (scope is None)]
            size = sum(each for _other, each in like) + (scope.size() if scope is not None else 0)
            for left, (other, each) in zip(range(len(like), 0, -1), like):
                if left < self._most and size <= MAX_SCOPES:
                    break
                self._drop(other)
                size -= each
            self._held[_key(value)] = made
            self._looked[_key(value)] = now         # its run asked for it a moment ago
        return value, made.expires

    def find(self, value: str, now: float) -> Pass | None:
        if not PASS_RE.fullmatch(value or ""):
            return None
        with self._lock:
            found = self._held.get(_key(value))
        return found if found is not None and found.expires > now else None

    def rebind(self, value: str, run_attempt: int) -> None:
        """This pass is of a later attempt of its run now, which the caller found going on. Its end stays."""
        with self._lock:
            held = self._held.get(_key(value))
            if held is not None and run_attempt > int(held.run_attempt):
                self._held[_key(value)] = replace(held, run_attempt=str(int(run_attempt)))

    def _sweep(self, now: float) -> None:
        for key in [key for key, held in self._held.items() if held.expires <= now]:
            self._drop(key)

    def _drop(self, key: str) -> None:
        for table in (self._held, self._looked, self._asking):
            table.pop(key, None)

    def ended(self, value: str, now: float, ask) -> bool:
        """Whether this pass's run is over: `ask(pass)` says True, False, or None when nobody could say (then it is not
        taken for over). Asked at most every LOOK_SECONDS a pass; who comes while it is asked waits for that answer.
        Once over, the pass is forgotten. One whose own time ended while this waited is over too."""
        key, began = _key(value), time.monotonic()
        with self._lock:
            asking = self._asking.setdefault(key, threading.Lock()) if key in self._held else None
        if asking is None:
            return True
        with asking:
            with self._lock:
                held = self._held.get(key)
                if held is None:
                    return True
                if held.expires <= now + time.monotonic() - began:
                    return True
                if now - self._looked.get(key, -1e12) < LOOK_SECONDS:
                    return False
            over = _within(LOOK_WAIT, self._looks, ask, held) is True
            with self._lock:
                if over:
                    self._drop(key)
                if key not in self._held:
                    return True         # over, or its place went to another meanwhile
                self._looked[key] = now
        return held.expires <= now + time.monotonic() - began

    def snapshot(self, now: float) -> dict:
        with self._lock:
            # A `ledger` pass as it was before there were kinds, so the broker before this one still reads it.
            return {"held": {key: [*(getattr(held, name) for name in _TEXTS), held.expires, *([] if held.kinds == ("ledger",) else [list(held.kinds), held.scope and held.scope.document(), held.public])]
                             for key, held in self._held.items() if held.expires > now}}

    def restore(self, data: dict, now: float) -> int:
        """The snapshot read back, each part checked as if it came in now; one out of shape is left out."""
        found = {}
        for key, entry in (data.get("held") or {}).items():
            if not re.fullmatch(r"[0-9a-f]{64}", key) or not isinstance(entry, list) or len(entry) not in (len(_TEXTS) + 1, len(_TEXTS) + 4):
                continue
            texts, expires = entry[:len(_TEXTS)], entry[len(_TEXTS)]
            kinds, scope, public = (_kinds(entry[-3]), _scope(entry[-2]), entry[-1]) if len(entry) > len(_TEXTS) + 1 else (("ledger",), None, None)
            if kinds is None or (kinds == ("ledger",)) != (len(entry) == len(_TEXTS) + 1) or (kinds[0] in UNSCOPED) != (scope is None):
                continue
            if public is not None and not isinstance(public, bool):
                continue
            if not all(isinstance(text, str) and pattern.fullmatch(text) for text, pattern in zip(texts, _TEXTS.values())):
                continue
            if isinstance(expires, bool) or not isinstance(expires, (int, float)) or not now < expires <= now + PASS_SECONDS:
                continue
            found[key] = Pass(*texts, float(expires), kinds, scope, public)
        with self._lock:
            newest = sorted(found.items(), key=lambda item: item[1].expires)
            kept = {key for scoped in (False, True) for key, _held in [item for item in newest if (item[1].scope is not None) == scoped][-self._most:]}
            self._held, self._looked = {key: held for key, held in newest if key in kept}, {}
            return len(self._held)
