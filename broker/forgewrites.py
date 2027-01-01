"""Writes to a moved repository's tickets on the lab forge, through the
broker (docs/security.md, "A moved repository's tickets"; POST
/v1/forge/issue).

A repository whose `home` is the forge keeps its tickets there, and no run
holds a forge token. So a run that comments on a ticket, labels it, closes or
reopens it, files one, edits one of the engine's own, or assigns it asks the
broker. The broker writes only after:

  * the run proves itself (`Broker.prove_run`, the one door for GitHub's and
    the forge's run identities; route `forge_issue`), and its token is spent
    once;
  * its workflow file may take that action (ISSUE_WRITERS), and speak as a
    ghost when it names one;
  * the repository's home is `forge` by the broker's own word (homes.py
    `home_of`). Unknown means no: nothing is written to a repository that
    has not moved.

Who acted is the forge account that wrote it: the engine's own account for a
job's words, or the ghost's (`ghost-<id>`, the engine account acting for it
with Forgejo's `Sudo`) for a ghost's words. Every comment and ticket the
broker writes ends with one hidden line, MARK, that names the ask's key and
the workflow and run that asked. The client's reads (agentlib/forgeread.py)
strip exactly that line.

Every write is safe to repeat:

  * a comment or a ticket is looked for by its key on the forge before it is
    written, so a retry after a lost answer, a broker restart or a re-run
    finds the first and answers it (`there`);
  * labels, state, assignees and an edit set a value, so a repeat changes
    nothing.

Two things the forge does differently from GitHub, both handled here (tested
on Forgejo 15.0.13):

  * a label added by a name the repository lacks is answered 200 and not
    added. So a missing label is made first, and the ticket's labels are
    checked afterwards;
  * a deleted label takes every record of who set it from the timelines.
    So nothing here deletes a label, only takes one off a ticket.

Forgejo has no `state_reason`. A ticket closed as not needed carries the
label NOT_PLANNED, put on before it closes (so no reader sees it closed
without it), and taken off after it reopens.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone

import forgetokens  # beside this file
import forgewake  # beside this file

forgetokens_work = lambda repository: f"{repository.split('/', 1)[0]}{forgewake.WORK_SUFFIX}/{repository.split('/', 1)[-1]}"  # noqa: E731

__all__ = ["ISSUE_ROUTE", "MAX_ISSUE_BODY", "ACTIONS", "ISSUE_WRITERS", "REFUSALS", "NOT_PLANNED", "MARK_RE", "mark", "strip", "allowed",
           "read_issue", "TicketWriter", "DoneKeys", "SETTLE"]

ISSUE_ROUTE = "/v1/forge/issue"
MAX_TITLE, MAX_TEXT = 255, 60000
MAX_LABELS, MAX_LABEL, MAX_ASSIGNEES = 20, 50, 10
MAX_ISSUE_BODY = 4 * MAX_TEXT + 8192        # the longest text, as UTF-8 and escaped in JSON
NOT_PLANNED = "not planned"
NOT_PLANNED_COLOR = "#cfd3d7"
NEW_LABEL_COLOR = "#ededed"
TIMEOUT_SECONDS = 20
# Listed ten at a time, so a page of the longest tickets stays within what
# the transport reads (forgetokens.MAX_ANSWER); a longer page fails closed.
# 4,000 in all: a new ticket is looked for among all that the engine wrote in
# CREATE_LOOKBACK, and in the control repository those were 1,667 in the 30
# days to 27 December 2026.
MAX_PAGES, PAGE = 400, 10
# How far back a comment or ticket the same ask wrote is looked for: a key
# older than this is a new write (the client's keys are a run's, and no run
# lives this long).
CREATE_LOOKBACK = timedelta(days=30)
# Of a ticket whose comments of those 30 days are too long to read at once:
# no more than these. A run's key is asked again within hours, but the key
# of a ticket's move (scripts/reopen.py) is the comment's own and as good a
# week later, so the shorter look is only for a ticket that long.
SHORT_LOOKBACK = timedelta(days=2)
# What a write answers that is the ask's fault, not the forge's (409): the
# rest (the forge away, refused, an odd answer) is 503, to be asked again.
# How long the organisation's labels are kept between reads (`_org_labels`).
ORG_LABELS_SECONDS = 60
REFUSALS = frozenset({"no_issue", "no_comment", "not_ours", "no_milestone", "off", "incomplete", "not_marked", "changed_meanwhile", "uncertain", "busy",
                      "no_org_label", "out_of_scope", "not_engines", "not_control", "not_state", "no_digest"})
# `no_state` (no state file to write keys to, or a failing one) is the broker's: 503.

ACTIONS = ("comment", "edit_comment", "add_labels", "remove_label", "close", "reopen", "create", "edit", "assign", "ensure_label")
_ALL = frozenset(ACTIONS)
# Which workflow file (on the default branch; Broker.prove_run checks that)
# may take which action, and whether it may speak as a ghost. Our own jobs
# only: no model runs in any of them.
ISSUE_WRITERS = {
    "tick.yml": (_ALL, True),
    # work.yml's `finish`: on its own ticket and pull request (its pass's scope); nothing else (pass-kinds-reach).
    "work.yml": (frozenset({"comment", "edit_comment", "add_labels", "remove_label", "close"}), True),
    # A work run split into short runs on the forge (work-prepare … work-finish): only its finish writes, with
    # the run's pass, held to its ticket and its own pull request as work.yml's (a00357c9's split).
    "work-finish.yml": (frozenset({"comment", "edit_comment", "add_labels", "remove_label", "close"}), True),
    "review.yml": (frozenset({"comment", "edit_comment"}), True),
    # On the forge a review's last step, a file of its own, comments; its first two only read.
    "review-report.yml": (frozenset({"comment", "edit_comment"}), True),
    # schedule.yml's `file`: new tickets in its repositories, and comments and closes on the engine's own.
    "schedule.yml": (frozenset({"create", "comment", "close", "ensure_label"}), True),
    # On the forge a file of its own files what a scheduled run found (schedule-file.yml), and another what a doctor found
    # without a model (schedule-report.yml): the same rights, and `edit` within STATE_KEEPERS' bounds alone.
    "schedule-file.yml": (frozenset({"create", "comment", "close", "ensure_label", "edit"}), True),
    "schedule-report.yml": (frozenset({"create", "comment", "close", "ensure_label", "edit"}), True),
    "desk.yml": (frozenset({"comment", "edit_comment", "add_labels", "remove_label", "create", "close", "ensure_label"}), True),
    "desk-prepare.yml": (frozenset({"comment", "add_labels", "create", "ensure_label"}), True),
    "desk-finish.yml": (frozenset({"comment", "edit_comment", "add_labels", "remove_label", "close"}), True),
    "planner-watch.yml": (frozenset({"comment", "create", "edit", "close"}), False),
}

ENGINE = "engine"
# The workflows whose only `edit` is of a doctor's own state (`_state_edit`): an issue of the run's own repository (the
# control repository), opened by the engine's account, that carries the organisation's label STATE_LABEL. They say which
# text they read (`was`), and never write over another.
STATE_KEEPERS = frozenset({"schedule-file.yml", "schedule-report.yml"})
STATE_LABEL = "agent-state"
# The ghosts' forge users (`ghost-<id>`, ids from ghosts/cast.json with `_`
# as `-`; the forge's ghosts Job makes them), the only accounts a write may
# speak as besides the engine's: never a person who took a name like one.
# tests/test_forge_write.py holds it to the cast.
GHOSTS = frozenset(f"ghost-{name}" for name in (
    "vector", "builder", "reviewer", "gatekeeper", "tester", "scout", "researcher", "writer", "analyst", "triage", "planner",
    "plan-reviewer", "architect", "risk-reviewer", "verifier", "judge", "designer", "artist", "ci-doctor", "shift-doctor", "security",
    "archivist", "ops", "release", "meeting-host", "desk", "mail"))
# The GitHub accounts each business's engine itself wrote tickets with, by name, in this
# one place: the Actions bot and the business's App (business.yml `bot_login`). Nobody
# else's counts as the engine's: not VECTOR's or the builders' account (people's requests
# go through it), not the owner's. A ticket by any other is a person's (tests hold it).
ENGINE_GITHUB_LOGINS = {
    "bromigos": frozenset({"github-actions[bot]", "bromigos-agent[bot]"}),
}
# The writes that make something, so a repeat must find it; the rest set a
# value and are simply done again.
MAKES = frozenset({"comment", "create"})
# How long a write's key is kept (DoneKeys), and how many at most (about 100
# bytes each in the state file, which all of the broker's stores share).
DONE_FOR = timedelta(days=1)
MAX_DONE = 30_000
# A comment or ticket asked of the forge with no answer: written again under
# its key only after this long with no sign of it (Forgejo finishes a write it
# took well inside it).
SETTLE = timedelta(minutes=3)
_KEY_RE = re.compile(r"[0-9a-f]{64}")
_REPO_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_WORKFLOW_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_LOGIN_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,39}")
_COLOR_RE = re.compile(r"#?[0-9a-fA-F]{6}")
MARK_RE = re.compile(r"\n<!-- agent-write key=([0-9a-f]{64}) by=[A-Za-z0-9_.-]{1,64}#[0-9]{1,15} -->\Z")


def mark(key: str, by: str) -> str:
    """The hidden last line of a text the broker writes."""
    return f"\n<!-- agent-write key={key} by={by} -->"


def strip(text) -> str:
    """A text as its writer gave it: without MARK's line."""
    return MARK_RE.sub("", text) if isinstance(text, str) else ""


def bound_key(ask: dict, workflow: str) -> str:
    """The key a write is marked with: the caller's key bound to everything it
    asks and to the workflow asking. A key seen on the forge, asked again with
    other labels, text or speaker, or by another workflow, is another write and
    never finds (or repairs) the first."""
    data = json.dumps({"ask": ask, "workflow": workflow}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


# The labels that decide something (a start, a hold, a merge, a tier, a model, an account), as
# scripts/agentlib/decidinglabels.py has them (a test compares the two). On the forge a job's token
# can make or rename a repository's label, never an organisation's: a label the organisation has
# is always taken as the organisation's (by its number), and a deciding name it lacks is refused
# (`no_org_label`), never made in a repository. Small letters.
DECIDING_NAMES = frozenset((
    "activation-gated", "already-done", "builder-review", "deep", "desk-call", "digest", "engine", "forge-shipped", "handoff", "important", "infra", "lab", "merge-queue", "money-alert",
    "moved", "needs-founder", "needs-owner", "not planned", "queued", "reask", "release-schedule", "security", "small",
))
DECIDING_PREFIXES = ("account:", "agent", "effort:", "for:", "hold", "model:", "needs:", "proof:", "schedule:", "stop:", "tier:", "trial:")


def deciding(name) -> bool:
    name = str(name).strip().lower()
    return name in DECIDING_NAMES or name.startswith(DECIDING_PREFIXES)


# A ticket changed this long after its making was touched since (Forgejo stamps a create, its
# labels with it, within a second or two).
UNTOUCHED_SECONDS = 10


def _untouched(issue: dict) -> bool:
    """Nothing changed the ticket after its making: its `updated_at` is its `created_at`
    (within UNTOUCHED_SECONDS). Either unknown: touched."""
    try:
        made = datetime.fromisoformat(str(issue.get("created_at")).replace("Z", "+00:00"))
        changed = datetime.fromisoformat(str(issue.get("updated_at")).replace("Z", "+00:00"))
    except ValueError:
        return False
    return (changed - made).total_seconds() <= UNTOUCHED_SECONDS


def ask_key(ask: dict, workflow: str) -> str:
    """The key a write is known by: `bound_key`, except for a ticket asked as `one` (a tracker
    item's in one repository, by its round): the caller's key alone, with the workflow and the
    speaker, so the item's text edited between a lost answer and the retry finds the first
    ticket (and brings it up to date) instead of filing a second for the same work."""
    if ask.get("action") == "create" and ask.get("one") is True:
        # The forge names a repository without regard to case: so does the key.
        return bound_key({"action": "create", "repo": ask["repo"].lower(), "key": ask["key"], "as": ask["as"], "one": True}, workflow)
    return bound_key(ask, workflow)


def key_of(text) -> str:
    found = MARK_RE.search(text) if isinstance(text, str) else None
    return found.group(1) if found else ""


def allowed(workflow: str, action: str, speaker: str) -> bool:
    """`workflow` may take `action`, as `speaker`."""
    entry = ISSUE_WRITERS.get(workflow)
    if entry is None or action not in entry[0]:
        return False
    return speaker == ENGINE or (entry[1] and speaker in GHOSTS)


def _text(value, most: int, empty: bool = False) -> bool:
    return isinstance(value, str) and len(value) <= most and (empty or bool(value.strip())) and "\x00" not in value


def _number(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and 0 < value < 10 ** 9


def _names(value, most: int, pattern=None) -> bool:
    return (isinstance(value, list) and len(value) <= most and all(isinstance(name, str) for name in value) and len(set(value)) == len(value)
            and all(_text(name, MAX_LABEL) and name == name.strip() and name.isprintable() and (pattern is None or pattern.fullmatch(name))
                    for name in value))


# Each action's fields beside {"repo", "action", "key", "as"}, and their checks.
_FIELDS = {
    "comment": {"issue": _number, "text": lambda v: _text(v, MAX_TEXT)},
    "edit_comment": {"comment": _number, "text": lambda v: _text(v, MAX_TEXT)},
    "add_labels": {"issue": _number, "labels": lambda v: bool(v) and _names(v, MAX_LABELS)},
    "remove_label": {"issue": _number, "label": lambda v: _names([v], 1)},
    "close": {"issue": _number, "reason": lambda v: v in ("completed", "not_planned")},
    "reopen": {"issue": _number},
    "create": {"title": lambda v: _text(v, MAX_TITLE) and v.isprintable(), "text": lambda v: _text(v, MAX_TEXT, empty=True),
               "labels": lambda v: _names(v, MAX_LABELS), "assignees": lambda v: _names(v, MAX_ASSIGNEES, _LOGIN_RE),
               "milestone": lambda v: v == "" or _number(v) or (_text(v, MAX_TITLE) and v.isprintable())},
    "edit": {"issue": _number, "text": lambda v: _text(v, MAX_TEXT, empty=True)},
    "assign": {"issue": _number, "assignees": lambda v: bool(v) and _names(v, MAX_ASSIGNEES, _LOGIN_RE)},
    "ensure_label": {"name": lambda v: _names([v], 1), "color": lambda v: isinstance(v, str) and bool(_COLOR_RE.fullmatch(v)),
                     "description": lambda v: _text(v, 200, empty=True)},
}


def read_issue(body: bytes) -> dict | None:
    """The ask, held to its action's shape, or None."""
    try:
        data = json.loads(body) if len(body) <= MAX_ISSUE_BODY else None
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("action"), str) or data["action"] not in _FIELDS:
        return None
    fields = _FIELDS[data["action"]]
    # A create may say `one`: one ticket per key, whatever its text (`ask_key`). An edit may say `was`: the SHA-256 of the text it was
    # made from, as its reader has it (`strip`).
    if set(data) - {"create": {"one"}, "edit": {"was"}}.get(data["action"], set()) != {"repo", "action", "key", "as", *fields}:
        return None
    if "was" in data and (not isinstance(data["was"], str) or not _KEY_RE.fullmatch(data["was"])):
        return None
    if "one" in data and (data["one"] is not True or data["assignees"] or data["milestone"]):
        return None                 # one per key: a ticket with no assignee and no milestone (`_one_there`)
    if not isinstance(data["repo"], str) or not _REPO_RE.fullmatch(data["repo"]) or data["repo"].endswith(".git"):
        return None
    if not isinstance(data["key"], str) or not _KEY_RE.fullmatch(data["key"]):
        return None
    if not isinstance(data["as"], str) or not (data["as"] == ENGINE or data["as"] in GHOSTS):
        return None
    if any(not check(data[name]) for name, check in fields.items()):
        return None
    # Only `close` and `reopen` move the reason (Forgejo takes a label's name without regard to case).
    if data["action"] in ("add_labels", "create") and any(str(name).lower() == NOT_PLANNED for name in data["labels"]):
        return None
    if data["action"] == "remove_label" and str(data["label"]).lower() == NOT_PLANNED:
        return None
    return data


def _shape_label(label) -> dict:
    return {"id": label.get("id"), "name": label.get("name"), "description": label.get("description") or "", "color": label.get("color") or ""}


def _shape_issue(issue: dict, held: set | None = None) -> dict:
    """The ticket as GitHub would answer it, in the fields callers read. `held`: the names it holds as
    they count (TicketWriter `_held`: the organisation's label for `not planned`, never a look-alike)."""
    labels = [_shape_label(label) for label in issue.get("labels") or [] if isinstance(label, dict)]
    state = issue.get("state")
    planned = NOT_PLANNED in held if held is not None else any(label["name"] == NOT_PLANNED for label in labels)
    reason = None if state != "closed" else "not_planned" if planned else "completed"
    return {"id": issue.get("id"), "number": issue.get("number"), "html_url": issue.get("html_url"), "title": issue.get("title"),
            "body": strip(issue.get("body")), "state": state, "state_reason": reason, "labels": labels,
            "user": {"login": (issue.get("user") or {}).get("login")}, "assignees": [{"login": a.get("login")} for a in issue.get("assignees") or [] if isinstance(a, dict)],
            "created_at": issue.get("created_at"), "updated_at": issue.get("updated_at"), "closed_at": issue.get("closed_at")}


def _shape_comment(comment: dict) -> dict:
    return {"id": comment.get("id"), "html_url": comment.get("html_url"), "body": strip(comment.get("body")),
            "user": {"login": (comment.get("user") or {}).get("login")}, "created_at": comment.get("created_at"), "updated_at": comment.get("updated_at")}


class DoneKeys:
    """Each write's key, written down before the forge is asked and kept
    DONE_FOR in the broker's state file (state.py), so a retry after a lost
    answer, a crash or a restart never does it twice:

      * `pending` (with its time): asked of the forge, outcome not known. A
        set-to-value write (labels, close, reopen, assignees, edits) is then
        never done again under that key (`uncertain`): a label added, taken
        off by a start, and added again would start the work twice. A comment
        or a ticket is looked for on the forge by its mark, and written again
        only once SETTLE has passed with no sign of it;
      * `done` (with what a replay needs of the answer: whether a label came
        off): a retry is `there`.

    Only keys, times and that one flag, never a text. Full (MAX_DONE), it
    takes no new write: refused (`busy`), never forgotten."""

    def __init__(self, clock=None):
        self.clock = clock or (lambda: datetime.now(timezone.utc).timestamp())
        self._keys: dict = {}
        self._lock = threading.Lock()
        # Until when writes are refused: the history could not be read back at this
        # start, so a write it held could be done twice. Over once every key it could
        # have held has expired (DONE_FOR), or at a restart that reads a readable file
        # (never kept in the file). /healthz says it, and the shift doctor at once.
        self.blind_until = 0.0

    def lost(self, now: float) -> None:
        """The state file's history of these keys could not be read (state.py)."""
        with self._lock:
            self.blind_until = max(self.blind_until, now + DONE_FOR.total_seconds())

    def blind(self) -> bool:
        return self.blind_until > self.clock()

    def get(self, key: str) -> tuple:
        """(state, since, result): ('', 0, {}) when unknown."""
        with self._lock:
            found = self._keys.get(key)
            if not found or found[0] <= self.clock():
                return "", 0.0, {}
            return found[1], found[2], dict(found[3])

    def forget(self, key: str) -> None:
        with self._lock:
            self._keys.pop(key, None)

    def put(self, key: str, state: str, result: dict | None = None) -> bool:
        """False when full (nothing written)."""
        with self._lock:
            now = self.clock()
            if key not in self._keys and len(self._keys) >= MAX_DONE:
                self._keys = {k: v for k, v in self._keys.items() if v[0] > now}
                if len(self._keys) >= MAX_DONE:
                    return False
            self._keys[key] = (now + DONE_FOR.total_seconds(), state, now, {k: v for k, v in (result or {}).items() if k == "removed"})
            return True

    def snapshot(self, now: float) -> dict:
        with self._lock:
            return {"keys": {k: [until, state, since, result.get("removed")] for k, (until, state, since, result) in self._keys.items() if until > now}}

    def restore(self, data: dict, now: float) -> int:
        keys = data.get("keys")
        if not isinstance(keys, dict):
            raise ValueError("forge_writes")
        kept = {}
        for key, value in list(keys.items())[:MAX_DONE]:
            if not isinstance(value, list) or len(value) != 4:
                raise ValueError("forge_writes")
            until, state, since, removed = value
            if (not isinstance(key, str) or not _KEY_RE.fullmatch(key) or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (until, since))
                    or state not in ("done", "pending") or removed not in (None, True, False)):
                raise ValueError("forge_writes")
            if until > now:
                # A clock set back keeps a key (held to DONE_FOR from now), never drops it.
                kept[key] = (min(float(until), now + DONE_FOR.total_seconds()), state, float(since), {} if removed is None else {"removed": removed})
        with self._lock:
            self._keys = kept
        return len(kept)


class _Failed(Exception):
    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


class TicketWriter:
    """The writes of POST /v1/forge/issue, on each business's forge
    (`forge`: forgetokens.ForgeTokens, whose engine account and `Sudo` they
    use)."""

    def __init__(self, forge, forge_dir: str, clock=None, done: DoneKeys | None = None, persist=None):
        self.forge, self.forge_dir = forge, forge_dir
        self.clock = clock or (lambda: datetime.now(timezone.utc).timestamp())
        self.done = done if done is not None else DoneKeys(self.clock)
        # Who wrote a ticket, by our store's record (a50f5d71's `/v1/forge/origins/who`):
        # `(method, path, business, body) -> (status, answer)`, set by main(); None: nobody's.
        self.who = None
        # GitHub's logins the engine itself wrote tickets with (ENGINE_GITHUB_LOGINS).
        self.engine_logins = ENGINE_GITHUB_LOGINS
        # Refusals by a pass's scope since this start, by why: /healthz says them, the shift doctor reads them.
        self.refused: dict = {}
        # Writes the broker's state file at once (StateFile.durable), before a write goes out:
        # True when on disk. None: no state file, so nothing is written (no_state).
        self.persist = persist or (lambda: False)
        self._org_kept: dict = {}          # (business, owner) -> (read at, the organisation's labels)
        # One write at a time to a repository: two asks with the same key
        # (a retry beside a slow first try) never both miss the other's.
        self._locks: dict = {}
        self._locks_lock = threading.Lock()

    def _lock(self, business: str, repository: str):
        with self._locks_lock:
            return self._locks.setdefault((business, repository.lower()), threading.Lock())

    # -- the forge
    def _call(self, business: str, method: str, path: str, data=None, speaker: str = ENGINE, ok=(200, 201)) -> tuple:
        status, raw = self.forge._send(business, method, path, data, "" if speaker == ENGINE else speaker, TIMEOUT_SECONDS)
        if status not in ok:
            raise _Failed(self.forge._why(status))
        if len(raw or b"") > forgetokens.MAX_ANSWER:         # the transport read no further
            raise _Failed("too_long")
        if status == 204 or not raw:
            return status, None
        try:
            return status, json.loads(raw)
        except ValueError:
            raise _Failed("forge_answer") from None

    def _make(self, business: str, path: str, data: dict, speaker: str, made_it) -> dict:
        """A POST that makes something: the forge's 201 marks it made (`made_it`) before
        its answer is read, so an answer cut short never makes it a second time."""
        status, raw = self.forge._send(business, "POST", path, data, "" if speaker == ENGINE else speaker, TIMEOUT_SECONDS)
        if status != 201:
            raise _Failed(self.forge._why(status))
        made_it()
        try:
            made = json.loads(raw)
        except ValueError:
            raise _Failed("forge_answer") from None
        if not isinstance(made, dict):
            raise _Failed("forge_answer")
        return made

    def _get(self, business: str, path: str, absent=False):
        status, data = self._call(business, "GET", path, ok=(200, 404) if absent else (200,))
        return None if status == 404 else data

    def _pages(self, business: str, path: str, params: dict):
        """Each item of a listed path, page by page (MAX_PAGES at most). A page with nothing new on it ends the list, too:
        Forgejo gives some lists whole whatever page is asked, and such a one has no short page to end with."""
        seen: set = set()
        for page in range(1, MAX_PAGES + 1):
            listed = self._get(business, f"{path}?{urllib.parse.urlencode({**params, 'limit': PAGE, 'page': page})}")
            if not isinstance(listed, list):
                raise _Failed("forge_answer")
            new = [item for item in listed if isinstance(item, dict) and item.get("id") not in seen]
            seen.update(item.get("id") for item in new)
            yield from new
            if len(listed) < PAGE:
                return
            if not new:
                print(json.dumps({"event": "forge_list", "decision": "read", "reason": "no_pages", "business": business, "path": path, "items": len(seen)}), flush=True)
                return
        raise _Failed("too_many")

    def _login(self, business: str, speaker: str) -> str:
        if speaker != ENGINE:
            return speaker
        account = forgewake.account(self.forge_dir, business)
        if account is None:
            raise _Failed("no_account")
        return account[0]

    # -- labels: made when missing, never deleted; a deciding one is the organisation's, never made
    def _labels(self, business: str, repo: str) -> dict:
        return {label.get("name"): label for label in self._pages(business, f"{repo}/labels", {})}

    def _org_labels(self, business: str, repo: str) -> dict:
        """The organisation's labels (`repo` is /repos/<owner>/<name>), by name in small letters (Forgejo
        takes a label's name without regard to case). Read again after ORG_LABELS_SECONDS: a job's token
        can change none of them, a person adds one now and then."""
        owner = repo.split("/")[2]
        now = self.clock()
        kept = self._org_kept.get((business, owner.lower()))
        if kept is not None and now - kept[0] < ORG_LABELS_SECONDS:
            return kept[1]
        found = {str(label.get("name")).lower(): label for label in self._pages(business, f"/orgs/{owner}/labels", {})
                 if isinstance(label, dict) and isinstance(label.get("id"), int)}
        self._org_kept[(business, owner.lower())] = (now, found)
        return found

    def _shaped(self, business: str, repo: str, issue: dict) -> dict:
        return _shape_issue(issue, self._held(business, repo, issue.get("labels")))

    def _org_label(self, business: str, repo: str, name: str) -> dict | None:
        """The organisation's label of that name; None when it has none and the name decides
        nothing (a repository's then); refused (`no_org_label`) when it decides something."""
        found = self._org_labels(business, repo).get(str(name).lower())
        if found is None and deciding(name):
            raise _Failed("no_org_label")
        return found

    def _held(self, business: str, repo: str, labels) -> set:
        """The names a ticket holds, in small letters, as they count: a name the organisation has (or one
        that decides something) only as the organisation's label, by its number; a repository's of that
        name never."""
        org = self._org_labels(business, repo)
        held = set()
        for label in labels or []:
            if not isinstance(label, dict):
                continue
            name = str(label.get("name"))
            if name.lower() in org:
                if label.get("id") == org[name.lower()].get("id"):
                    held.add(name.lower())
            elif not deciding(name):
                held.add(name.lower())
        return held

    def _label_ids(self, business: str, repo: str, names, speaker: str = ENGINE) -> list:
        org = self._org_labels(business, repo)
        if any(name.lower() not in org and deciding(name) for name in names):
            raise _Failed("no_org_label")       # never made in a repository: a person makes it at the organisation
        known = self._labels(business, repo) if any(name.lower() not in org for name in names) else {}
        for name in names:
            if name.lower() in org:
                continue
            if name not in known:
                _, made = self._call(business, "POST", f"{repo}/labels",
                                     {"name": name, "color": NEW_LABEL_COLOR, "description": ""},
                                     speaker, ok=(201, 409, 422))
                if isinstance(made, dict) and made.get("name") == name:
                    known[name] = made
                else:
                    known = self._labels(business, repo)
                if name not in known:
                    raise _Failed("no_label")
        return [org[name.lower()]["id"] if name.lower() in org else known[name]["id"] for name in names]

    def _put_labels(self, business: str, repo: str, number: int, names, speaker: str) -> None:
        if not names:
            return
        ids = self._label_ids(business, repo, names, speaker)
        _, now = self._call(business, "POST", f"{repo}/issues/{number}/labels", {"labels": ids}, speaker)
        # By number: the very labels asked for, the organisation's for a deciding name.
        if not set(ids) <= {label.get("id") for label in now or [] if isinstance(label, dict)}:
            raise _Failed("label_not_added")

    def _take_label(self, business: str, repo: str, number: int, name: str, speaker: str, only_if: str = "", pulls: bool = False) -> bool:
        """Take one label off; with `only_if`, only while the ticket is in that state
        (a ticket a person just closed keeps its reason). A pull request's only with
        `pulls` (remove_label's; never a close's or reopen's cleanup)."""
        issue = self._issue(business, repo, number, pulls=pulls)
        if only_if and issue.get("state") != only_if:
            return False
        # A deciding name: the organisation's label alone, by its number (a repository's of that name is not it).
        try:
            org = self._org_label(business, repo, name)
        except _Failed as failed:
            if failed.why != "no_org_label":
                raise                   # the organisation's labels not read: never taken for "none there"
            return False                # a deciding name the organisation lacks: no label of ours to take off
        # The organisation's by its number (whatever the case of its name); a repository's by its name.
        label = next((label for label in issue.get("labels") or [] if isinstance(label, dict)
                      and (label.get("id") == org["id"] if org is not None else str(label.get("name")).lower() == str(name).lower())), None)
        if label is None:
            return False
        failed = None
        try:
            if org is None:
                self._call(business, "DELETE", f"{repo}/issues/{number}/labels/{int(label['id'])}", speaker=speaker, ok=(204, 404))
            elif not any(isinstance(other, dict) and other.get("id") != label["id"] and str(other.get("name")).lower() == str(label.get("name")).lower()
                         for other in issue.get("labels") or []):
                # Forgejo 15 refuses an organisation's label by its number (422 "label does not exist" for the
                # repository) and takes it off by its name: unambiguous while the ticket holds no other of that name.
                self._call(business, "DELETE", f"{repo}/issues/{number}/labels/{urllib.parse.quote(str(label['name']), safe='')}",
                           speaker=speaker, ok=(204, 404))
            else:
                # A look-alike of the same name on it too: the whole set but that one, by number (PUT replaces it).
                keep = [int(other["id"]) for other in issue.get("labels") or [] if isinstance(other, dict) and isinstance(other.get("id"), int)
                        and other["id"] != label["id"]]
                self._call(business, "PUT", f"{repo}/issues/{number}/labels", {"labels": keep}, speaker, ok=(200,))
        except _Failed as error:
            failed = error              # a lost answer may have removed it: the re-read decides
        now = self._issue(business, repo, number, pulls=pulls)
        if any(isinstance(held, dict) and held.get("id") == label["id"] for held in now.get("labels") or []):
            raise failed or _Failed("label_not_removed")
        if only_if and now.get("state") != only_if:
            # Its state changed between the read and the removal (a person closed it): the
            # label goes back, so the ticket keeps the reason it was closed with.
            self._put_labels(business, repo, number, [name], speaker)
            raise _Failed("changed_meanwhile")
        return True

    def _issue(self, business: str, repo: str, number: int, pulls: bool = False) -> dict:
        """A ticket (or, with `pulls`, a pull request too: a comment or a label on one, as on GitHub)."""
        issue = self._get(business, f"{repo}/issues/{number}", absent=True)
        if not isinstance(issue, dict) or (issue.get("pull_request") and not pulls):
            raise _Failed("no_issue")
        return issue

    # -- finding an earlier attempt's comment or ticket by its key: only one
    # the same account wrote counts, so nobody else's text carrying the key
    # can make a write look done
    def _since(self, back=CREATE_LOOKBACK) -> str:
        return (datetime.fromtimestamp(self.clock(), timezone.utc) - back).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _find_comment(self, business: str, repo: str, number: int, key: str, login: str):
        # All at once, for Forgejo takes no page here (15.0.13, `ListIssueComments`; the timeline and the lists of tickets have
        # pages). Until 27 December 2026 they were asked for ten at a time: on a ticket with ten or more comments no page
        # was ever short, and nothing could be written on it any more (`too_many`).
        asked = lambda back: self._get(business, f"{repo}/issues/{number}/comments?{urllib.parse.urlencode({'since': self._since(back)})}")  # noqa: E731
        try:
            listed = asked(CREATE_LOOKBACK)
        except _Failed as failed:
            if failed.why != "too_long":
                raise
            listed = asked(SHORT_LOOKBACK)
        if not isinstance(listed, list):
            raise _Failed("forge_answer")
        return next((c for c in listed if isinstance(c, dict)
                     and key_of(c.get("body")) == key and (c.get("user") or {}).get("login") == login), None)

    def _find_issue(self, business: str, repo: str, key: str, login: str):
        params = {"state": "all", "type": "issues", "created_by": login, "since": self._since()}
        return next((i for i in self._pages(business, f"{repo}/issues", params)
                     if key_of(i.get("body")) == key and (i.get("user") or {}).get("login") == login and not i.get("pull_request")), None)

    # -- the ask
    # -- a pass's scope (aaf43e20's pass kinds): where a job that holds one may write
    def _ticket_target(self, business: str, repo: str, ask: dict):
        """The ticket or pull request number an ask writes on, or None (create, ensure_label)."""
        if ask["action"] == "edit_comment":
            found = self._get(business, f"{repo}/issues/comments/{ask['comment']}", absent=True)
            # On a pull request the forge leaves `issue_url` empty and says it in `pull_request_url`. Both given: no comment of ours is on two.
            said = {str(found.get(name) or "") for name in ("issue_url", "pull_request_url")} - {""} if isinstance(found, dict) else set()
            url = said.pop() if len(said) == 1 else ""
            number = url.rstrip("/").rsplit("/", 1)[-1]
            if not number.isdigit():
                raise _Failed("no_comment")
            return int(number)
        return ask.get("issue")

    def _run_branch(self, scope) -> set:
        """The branches a run's own work is on: its ticket's or its item's."""
        if getattr(scope, "issue", None):
            return {f"agent/issue-{int(scope.issue)}"}
        subject = str(getattr(scope, "subject", "") or "")
        return {f"agent/{subject.split(':', 1)[1]}"} if subject.startswith("plane:") else set()

    def _engines(self, business: str, repo: str, number: int) -> bool:
        """The ticket is the engine's by our store's record (`who`), never by the forge's
        account alone: after the move every old ticket is posted by one account."""
        if self.who is None:
            return False
        try:
            status, said = self.who("POST", "/v1/forge/origins/who", business,
                                    {"schema": 1, "repo": repo.rsplit("/", 1)[-1], "number": int(number)})
        except Exception:  # noqa: BLE001 - no answer is "a person's"
            return False
        if status != 200 or not isinstance(said, dict) or said.get("schema") != 1:
            return False
        origin = said.get("origin")
        if isinstance(origin, dict):
            return str((origin.get("author") or {}).get("login") or "") in self.engine_logins.get(business, frozenset())
        if origin is None and said.get("whole") is True:
            issue = self._issue_or_pull(business, repo, number)
            return (issue.get("user") or {}).get("login") == self._login(business, ENGINE)
        return False

    def _issue_or_pull(self, business: str, repo: str, number: int) -> dict:
        found = self._get(business, f"{repo}/issues/{number}", absent=True)
        if not isinstance(found, dict):
            raise _Failed("no_issue")
        return found

    def _is_pull(self, business: str, repo: str, number: int) -> bool:
        found = self._get(business, f"{repo}/issues/{number}", absent=True)
        if not isinstance(found, dict):
            raise _Failed("no_issue")
        return bool(found.get("pull_request"))

    def _in_scope(self, business: str, repository: str, ask: dict, scope) -> str:
        """'' when the ask is inside the pass's scope, else why not (refused, said and counted)."""
        repo = f"/repos/{repository}"
        if not scope.has(repository.rsplit("/", 1)[-1]):
            return "out_of_scope"
        target = self._ticket_target(business, repo, ask)
        issue, pull, subject = getattr(scope, "issue", None), getattr(scope, "pull", None), getattr(scope, "subject", None)
        if target is None:
            # create, ensure_label: in a scope repository. A ticket that is one per key may be there already
            # and is then brought up to date: another ticket's text, not a work or review run's to change.
            return "out_of_scope" if ask.get("one") is True and (issue or pull or subject) else ""
        if issue or subject:
            # A work run: its ticket, and a pull request only when its head branch is the run's own, read
            # fresh from the forge (the one it was sent to fix included: its number alone proves nothing).
            # Issue and pull numbers share one sequence: the run's ticket only while it is no pull request.
            if issue and target == issue and not self._is_pull(business, repo, target):
                return ""
            found = self._get(business, f"{repo}/pulls/{target}", absent=True)
            head = ((found or {}).get("head") or {}) if isinstance(found, dict) else {}
            # Its head branch is the run's own, in the repository the run pushes to (the working copy, or the
            # repository itself): never a same-named branch of another fork.
            where = str((head.get("repo") or {}).get("full_name") or "").lower()
            ours = {repository.lower(), forgetokens_work(repository).lower()}
            return "" if str(head.get("ref") or "") in self._run_branch(scope) and where in ours else "out_of_scope"
        if pull:
            # A review run: its pull request, and only while that number is one.
            return "" if target == pull and self._is_pull(business, repo, target) else "out_of_scope"
        # A schedule's pass names repositories alone: only tickets the engine wrote.
        return "" if self._engines(business, repo, target) else "not_engines"

    def write(self, business: str, repository: str, ask: dict, by: str, scope=None, own: str = "") -> tuple:
        """(the answer or None, why). `repository` is `<owner>/<name>`, the
        ticket's own repository on the forge (never its `-work` fork). `scope`:
        a pass's (None for an identity token): the ask is refused outside it.
        `own`: the repository of the run that asks, as its token says."""
        if not self.forge.on(business, repository) or not _WORKFLOW_RE.fullmatch(by.split("#", 1)[0]):
            return None, "off"
        if scope is not None:
            try:
                why = self._in_scope(business, repository, ask, scope)
            except _Failed as failed:
                why = failed.why
            if why:
                self.refused[why] = self.refused.get(why, 0) + 1
                return None, why
        if ask["action"] == "edit" and by.split("#", 1)[0] in STATE_KEEPERS:
            why = "not_control" if not own or repository.lower() != own.lower() else "no_digest" if "was" not in ask else ""
            if why:
                self.refused[why] = self.refused.get(why, 0) + 1
                return None, why
        key = ask_key(ask, by.split("#", 1)[0])
        makes = ask["action"] in MAKES
        # One business's and repository's keys never meet another's.
        done_key = hashlib.sha256(f"{business}\n{repository.lower()}\n{key}".encode()).hexdigest()
        with self._lock(business, repository):
            if self.done.blind():
                return None, "no_state"     # its history was lost: nothing is written until it could not matter
            state, since, result = self.done.get(done_key)
            if state == "done" and not makes:
                return self._replay(business, f"/repos/{repository}", ask, result), "there"
            # A doctor's state says which text it was made from: asked again, it undoes nothing (`_edit`).
            keeps = ask["action"] == "edit" and by.split("#", 1)[0] in STATE_KEEPERS
            if state == "pending" and not makes and not keeps:
                # Asked before with no known outcome: never done again under this key, so a
                # label a start took off is not put back. Said; the next decision is anew.
                if (ask["action"] == "close" and ask["reason"] == "not_planned") or ask["action"] == "reopen":
                    # Only the cleanup a failed close or reopen owes: an open ticket keeps no reason of ours.
                    try:
                        self._take_label(business, f"/repos/{repository}", ask["issue"], NOT_PLANNED, ask["as"], only_if="open")
                    except _Failed:
                        pass
                return None, "uncertain"

            def sending() -> None:
                """Written down, and on disk, just before the forge is asked: a crash after
                the forge took it and before the answer still leaves the key known."""
                if not self.done.put(done_key, "pending"):
                    raise _Failed("busy")
                if not self._durable():
                    self.done.forget(done_key)
                    raise _Failed("no_state")

            # A done comment or ticket is looked for and answered as it is, never written again,
            # even if it is gone since (`done`).
            def made_it() -> None:
                """The forge said it made it (201): never made again under this key. On disk
                at once (tried three times: the forge has it, nothing can take that back)."""
                self.done.put(done_key, "done")
                for _ in range(3):
                    if self._durable():
                        return

            settled = state != "done" and (not state or self.done.clock() - since >= SETTLE.total_seconds())
            if not makes:
                try:
                    sending()
                except _Failed as failed:
                    return None, failed.why
            try:
                answer, why = getattr(self, "_" + ask["action"])(business, f"/repos/{repository}", ask, by, settled=settled, sending=sending,
                                                                 done=state == "done", made_it=made_it)
            except _Failed as failed:
                return None, failed.why
            self.done.put(done_key, "done", answer if isinstance(answer, dict) else None)
            self._durable()                 # best effort: a crash before it leaves `pending`, which is safe
            return answer, why

    def _durable(self) -> bool:
        try:
            return bool(self.persist())
        except Exception:  # noqa: BLE001 - whatever it is, not on disk: nothing is sent
            return False

    def _replay(self, business: str, repo: str, ask: dict, result: dict) -> dict:
        """What a done set-to-value write answers when asked again: the ticket as it is
        now (the forge's word), with what the first try said (a label removed)."""
        number = ask.get("issue")
        try:
            now = self._shaped(business, repo, self._issue(business, repo, number)) if number else {}
        except _Failed:
            now = {}
        return {**now, **result, "done": True}

    def _comment(self, business, repo, ask, by, settled=True, sending=None, done=False, made_it=None):
        number, speaker = ask["issue"], ask["as"]
        self._issue(business, repo, number, pulls=True)
        key = bound_key(ask, by.split("#", 1)[0])
        found = self._find_comment(business, repo, number, key, self._login(business, speaker))
        if found is not None:
            return _shape_comment(found), "there"
        if done:
            return {"done": True}, "there"
        if not settled:
            raise _Failed("pending")        # an earlier try may still land: asked again after SETTLE
        sending()
        made = self._make(business, f"{repo}/issues/{number}/comments", {"body": ask["text"] + mark(key, by)}, ask["as"], made_it)
        # Its mark is what a retry finds it by, and its author whose it is: without either, said at once.
        if not isinstance(made, dict) or key_of(made.get("body")) != key or (made.get("user") or {}).get("login") != self._login(business, speaker):
            raise _Failed("not_marked")
        return _shape_comment(made), "written"

    def _edit_comment(self, business, repo, ask, by, settled=True, sending=None, done=False, made_it=None):
        found = self._get(business, f"{repo}/issues/comments/{ask['comment']}", absent=True)
        if not isinstance(found, dict):
            raise _Failed("no_comment")
        login = (found.get("user") or {}).get("login")
        line = MARK_RE.search(found.get("body") or "")
        if line is None or login != self._login(business, ask["as"]):
            raise _Failed("not_ours")
        # The line it was written with stays: a retry of that first write still finds it.
        text = ask["text"] + line.group(0)
        if found.get("body") == text:
            return _shape_comment(found), "there"
        self._call(business, "PATCH", f"{repo}/issues/comments/{ask['comment']}", {"body": text}, ask["as"])
        now = self._get(business, f"{repo}/issues/comments/{ask['comment']}", absent=True)
        if not isinstance(now, dict) or now.get("body") != text:
            raise _Failed("not_edited")
        return _shape_comment(now), "written"

    def _add_labels(self, business, repo, ask, by, settled=True, sending=None, done=False, made_it=None):
        self._issue(business, repo, ask["issue"], pulls=True)
        self._put_labels(business, repo, ask["issue"], ask["labels"], ask["as"])
        return self._shaped(business, repo, self._issue(business, repo, ask["issue"], pulls=True)), "written"

    def _remove_label(self, business, repo, ask, by, settled=True, sending=None, done=False, made_it=None):
        took = self._take_label(business, repo, ask["issue"], ask["label"], ask["as"], pulls=True)
        return {"removed": took}, "written" if took else "there"

    def _close(self, business, repo, ask, by, settled=True, sending=None, done=False, made_it=None):
        number, speaker = ask["issue"], ask["as"]
        issue = self._issue(business, repo, number)
        held = self._held(business, repo, issue.get("labels"))
        failed = None
        try:
            # The reason first: no reader sees the ticket closed with the wrong one.
            if ask["reason"] == "not_planned" and NOT_PLANNED not in held:
                self._put_labels(business, repo, number, [NOT_PLANNED], speaker)
            if ask["reason"] == "completed" and NOT_PLANNED in held:
                self._take_label(business, repo, number, NOT_PLANNED, speaker)
            if issue.get("state") != "closed":
                self._call(business, "PATCH", f"{repo}/issues/{number}", {"state": "closed"}, speaker, ok=(200, 201))
        except _Failed as error:
            failed = error              # a lost answer may have done it: the re-read decides
        try:
            now = self._shaped(business, repo, self._issue(business, repo, number))
        except _Failed:
            raise failed or _Failed("away") from None   # unknown: as it is, and the retry finishes it
        if now["state"] == "closed" and now["state_reason"] == ask["reason"]:
            return now, "written"
        # Not closed as asked. An open ticket keeps no `not planned` of ours: a person's
        # later close must not inherit it. Best effort.
        if now["state"] != "closed" and ask["reason"] == "not_planned":
            try:
                self._take_label(business, repo, number, NOT_PLANNED, speaker, only_if="open")
            except _Failed as cleanup:
                if cleanup.why == "changed_meanwhile":
                    raise                   # a person closed it meanwhile: said as such
        raise failed or _Failed("not_closed")

    def _reopen(self, business, repo, ask, by, settled=True, sending=None, done=False, made_it=None):
        number, speaker = ask["issue"], ask["as"]
        if self._issue(business, repo, number).get("state") != "open":
            try:
                self._call(business, "PATCH", f"{repo}/issues/{number}", {"state": "open"}, speaker, ok=(200, 201))
            except _Failed:
                pass                    # a lost answer may have done it: the re-read decides
        # Its reason comes off only once it is open: a closed ticket keeps the reason it has.
        if self._issue(business, repo, number).get("state") != "open":
            raise _Failed("not_reopened")
        self._take_label(business, repo, number, NOT_PLANNED, speaker, only_if="open")
        now = self._issue(business, repo, number)
        if now.get("state") != "open" or NOT_PLANNED in self._held(business, repo, now.get("labels")):
            raise _Failed("not_reopened")
        return self._shaped(business, repo, now), "written"

    def _create(self, business, repo, ask, by, settled=True, sending=None, done=False, made_it=None):
        speaker = ask["as"]
        key = ask_key(ask, by.split("#", 1)[0])
        found = self._find_issue(business, repo, key, self._login(business, speaker))
        if found is None and done:
            return {"done": True}, "there"
        if found is None and not settled:
            raise _Failed("pending")        # an earlier try may still land: asked again after SETTLE
        if found is not None:
            made_it()                       # it is there: never made again under this key
            if ask.get("one") is True:
                return self._one_there(business, repo, ask, speaker, found)
            # An earlier try made it. It is never changed by a replay: a label or assignee
            # missing now may have been taken off on purpose (a start), and Forgejo erases
            # the record of who set a label when the label is deleted, so nothing can tell.
            # A ticket the earlier try left without all it asked for is said, not mended.
            held = self._held(business, repo, found.get("labels"))
            assigned = {a.get("login") for a in found.get("assignees") or [] if isinstance(a, dict)}
            milestone = found.get("milestone")
            milestone = (milestone.get("id"), milestone.get("title")) if isinstance(milestone, dict) else (milestone, None)
            wanted = ask["milestone"]
            if (not {name.lower() for name in ask["labels"]} <= held or not set(ask["assignees"]) <= assigned
                    or (wanted and wanted not in milestone)):
                raise _Failed("incomplete")
            return self._shaped(business, repo, found), "there"
        sending()                           # before any change: a label the repository lacks is made below
        payload = {"title": ask["title"], "body": ask["text"] + mark(key, by), "labels": self._label_ids(business, repo, ask["labels"], speaker)}
        if ask["assignees"]:
            payload["assignees"] = list(ask["assignees"])
        if ask["milestone"]:
            wanted = ask["milestone"]
            milestone = next((m for m in self._pages(business, f"{repo}/milestones", {"state": "open"})
                              if (m.get("id") == wanted if isinstance(wanted, int) else m.get("title") == wanted)), None)
            if milestone is None:
                raise _Failed("no_milestone")
            payload["milestone"] = int(milestone["id"])
        sending()                           # again, at the send itself: SETTLE counts from here
        made = self._make(business, f"{repo}/issues", payload, speaker, made_it)
        if not isinstance(made, dict) or not isinstance(made.get("number"), int):
            raise _Failed("forge_answer")
        made = self._issue(business, repo, made["number"])
        # Its marked line is what a retry finds it by, and its author whose it is: a ticket
        # without either is said at once (a retry could not find it, and would file another).
        if key_of(made.get("body")) != key or (made.get("user") or {}).get("login") != self._login(business, speaker):
            raise _Failed("not_marked")
        if "milestone" in payload and ((made.get("milestone") or {}).get("id") if isinstance(made.get("milestone"), dict) else made.get("milestone")) != payload["milestone"]:
            raise _Failed("incomplete")
        # Labels and assignees go in with the ticket itself, in one call. Any that did not take
        # are said, never added after: by then a start may have taken one off on purpose.
        held = self._held(business, repo, made.get("labels"))
        assigned = {a.get("login") for a in made.get("assignees") or [] if isinstance(a, dict)}
        if not {name.lower() for name in ask["labels"]} <= held or not set(ask["assignees"]) <= assigned:
            raise _Failed("incomplete")
        return self._shaped(business, repo, made), "written"

    def _one_there(self, business, repo, ask, speaker, found) -> tuple:
        """A `one` ticket an earlier try made (asked with no assignee and no milestone, `read_issue`):
        taken. Started, or touched by anyone since its making (closed, assigned, commented, a label
        it was not asked with, or Forgejo's `updated_at` past its `created_at`): taken as it is, a
        ghost's ticket is never changed under it. Otherwise: a label it was asked with and lacks is
        said (`incomplete`, never put back: nothing can tell a label taken off on purpose), and
        its title and text are brought up to the item's."""
        number = found["number"]
        now = self._issue(business, repo, number)       # read again: the search's copy may be older
        asked = {str(name).lower() for name in ask["labels"]}
        names = {str(label.get("name")).lower() for label in now.get("labels") or [] if isinstance(label, dict)}
        started = (now.get("state") != "open" or now.get("assignees") or now.get("comments")
                   or not names <= asked or not _untouched(now))
        line = MARK_RE.search(now.get("body") or "")
        if started or line is None or (now.get("user") or {}).get("login") != self._login(business, speaker):
            return self._shaped(business, repo, now), "there"
        # As they count: a deciding name only as the organisation's label (a look-alike is not it).
        if not asked <= self._held(business, repo, now.get("labels")):
            raise _Failed("incomplete")
        text = ask["text"] + line.group(0)
        if now.get("title") == ask["title"] and now.get("body") == text:
            return self._shaped(business, repo, now), "there"
        self._call(business, "PATCH", f"{repo}/issues/{number}", {"title": ask["title"], "body": text}, speaker, ok=(200, 201))
        made = self._issue(business, repo, number)
        if made.get("title") != ask["title"] or made.get("body") != text:
            raise _Failed("not_edited")
        return self._shaped(business, repo, made), "written"

    def _edit(self, business, repo, ask, by, settled=True, sending=None, done=False, made_it=None):
        number, speaker = ask["issue"], ask["as"]
        issue = self._issue(business, repo, number)
        line = MARK_RE.search(issue.get("body") or "")
        keeps = by.split("#", 1)[0] in STATE_KEEPERS
        if keeps:
            self._state_edit(business, repo, issue, speaker)
        elif (issue.get("user") or {}).get("login") != self._login(business, speaker) or line is None:
            raise _Failed("not_ours")       # a person's ticket text is theirs
        text = ask["text"] + (line.group(0) if line else "")        # one that moved here has no line of ours
        if issue.get("body") == text:
            return self._shaped(business, repo, issue), "there"
        if "was" in ask and hashlib.sha256(strip(issue.get("body")).encode("utf-8", "surrogatepass")).hexdigest() != ask["was"]:
            raise _Failed("changed_meanwhile")      # another wrote it since: theirs stays
        # An edit the forge never answered may still land, over whatever was written after it. So while one of this
        # issue may, no other is sent (SETTLE; `pending` is asked again).
        # Two cases are left as they are: the forge lands it later than SETTLE, or another workflow (tick.yml) edited the
        # issue in between, whose edits this doesn't hold back. Either way an older state stays until the doctor's next run.
        out = hashlib.sha256(f"{business}\n{repo.lower()}\nstate-edit\n{number}".encode()).hexdigest()
        if keeps:
            state, since, _ = self.done.get(out)
            if state == "pending" and self.done.clock() - since < SETTLE.total_seconds():
                raise _Failed("pending")
            if not self.done.put(out, "pending"):
                raise _Failed("busy")
            sending()                       # on disk, before the forge is asked
        self._call(business, "PATCH", f"{repo}/issues/{number}", {"body": text}, speaker, ok=(200, 201))
        if keeps:
            self.done.forget(out)
        now = self._issue(business, repo, number)
        if now.get("body") != text:
            raise _Failed("not_edited")
        return self._shaped(business, repo, now), "written"

    def _state_edit(self, business: str, repo: str, issue: dict, speaker: str) -> None:
        """The issue is a doctor's state, or nothing is written. By numbers, read now: a name proves nothing here, an
        account can be renamed and a job's own token can make or rename a repository's label. And the engine's by our
        store's record too, however the run proved itself: the move posted people's tickets as the engine's account."""
        if not self._engines(business, repo, issue["number"]):
            raise _Failed("not_engines")
        ours = self._get(business, "/user")
        ours, author = ours.get("id") if isinstance(ours, dict) else None, (issue.get("user") or {}).get("id")
        if type(ours) is not int or type(author) is not int or ours <= 0 or author != ours or speaker != ENGINE:
            raise _Failed("not_ours")
        if STATE_LABEL not in self._held(business, repo, issue.get("labels")):
            raise _Failed("not_state")

    def _assign(self, business, repo, ask, by, settled=True, sending=None, done=False, made_it=None):
        # Forgejo sets the whole list (it has no call that adds one): under
        # the repository's lock no write of ours races it; a person assigning
        # in the same instant is the one case it could miss.
        number, speaker = ask["issue"], ask["as"]
        issue = self._issue(business, repo, number)
        have = [a.get("login") for a in issue.get("assignees") or [] if isinstance(a, dict)]
        wanted = have + [login for login in ask["assignees"] if login not in have]
        if wanted == have:
            return self._shaped(business, repo, issue), "there"
        self._call(business, "PATCH", f"{repo}/issues/{number}", {"assignees": wanted}, speaker, ok=(200, 201))
        made = self._issue(business, repo, number)
        if not set(ask["assignees"]) <= {a.get("login") for a in made.get("assignees") or [] if isinstance(a, dict)}:
            raise _Failed("not_assigned")
        return self._shaped(business, repo, made), "written"

    def _ensure_label(self, business, repo, ask, by, settled=True, sending=None, done=False, made_it=None):
        org = self._org_label(business, repo, ask["name"])
        if org is not None:
            # The organisation's, made by a person: never one in the repository of that name.
            return _shape_label(org), "there"
        known = self._labels(business, repo)
        if ask["name"] in known:
            return _shape_label(known[ask["name"]]), "there"
        color = ask["color"] if ask["color"].startswith("#") else "#" + ask["color"]
        _, made = self._call(business, "POST", f"{repo}/labels", {"name": ask["name"], "color": color, "description": ask["description"]}, ask["as"],
                             ok=(201, 409, 422))
        if not isinstance(made, dict) or made.get("name") != ask["name"]:
            made = self._labels(business, repo).get(ask["name"])
            if made is None:
                raise _Failed("no_label")
        return _shape_label(made), "written"
