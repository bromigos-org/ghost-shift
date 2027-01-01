"""Acts: a business making things through its own product, under a budget
its founders set (example-org/control docs/tools.md).

A business's admin configuration (admin.py, BROKER_ADMIN_CONFIG) may list,
beside its read queries, a few named ACTS. Each act is one tool of one of
the business's connections: an MCP tool (`via: mcp`) or the HTTP endpoint
its command-line tool calls (`via: http`). The act names the arguments a job
may set and their limits (type, length, allowed values; nothing passes that
is not named), the arguments the configuration fixes, what the answer may
hold (the same strict shape as a read: ids, links on the business's own
hosts, a status from a list, a cost), and how its cost is known: a fixed
cost per call, a cost field in the answer, a live estimate asked first, or
several of them, the highest counted.

The money rules, all of them here and none in a model:

  * A budget per connection: an amount per day, week or month in the
    business's time zone, in credits or a currency, with an optional cap
    per act and per run. No budget, or zero, refuses every act of it.
  * Before each call the broker RESERVES the most the act can cost (its
    fixed cost, its reserve, its live estimate: the highest) under one
    lock, and refuses with a plain reason when that would pass what is
    left of the period, the per-act cap or the per-run cap. After the call
    it SETTLES what the tool reported (or the fixed cost, the higher), and
    a tool that reports more than was reserved or estimated holds that act
    for the rest of the period.
  * The ledger is a file, append-only, one JSON line per reservation,
    call, settlement, hold and refusal, each written and synced to disk
    before the broker goes on. It holds who (a schedule's run or a ghost's
    run), which act, when, the amounts and the running total, the made
    thing's id: never an argument, an answer or a link. At start the broker
    reads it back; a reservation whose call was sent and never settled (a
    crash) is counted at what was reserved (`unknown`), one that was never
    sent is released. While running, a reservation older than
    RESERVE_SECONDS expires the same way.
  * A call whose outcome is unknown (a timeout, a dropped connection, any
    error after the request may have left) is settled at once at what was
    held (`unknown`, why `outcome_unknown`): never 0. Only proof changes
    it: the same key asked again replays the call with the act's
    idempotency header, and the product's answer settles it again at what
    it reports (0 releases it; a cost counts that cost). A replay that
    proves nothing (refused before any charge, or lost again) leaves it
    counted. The correction is a settle line of its own in the ledger, so
    a restart in between keeps whatever was last proved.
  * Switches, all the founders': `acts_switch` (on, or nothing at all is
    made), `connection_switches` (each act connection's own on or off;
    with the map, a connection it does not turn on makes nothing) and
    `outward_switch` (on, or no act that goes outward: publish, post,
    send, schedule, boost, share; with `outward_connections`, only on the
    connections it lists). And a stop file,
    `<admin dir>/<business>/acts_stop` (or `<admin dir>/<business>@stop/acts_stop`,
    the stop's own entry), read before every act: present, every act of the
    business is refused at once.

Beside the money (actrules.py): `requires` (what the run must have read
first, for the same id), `caps` (counts of acts per period, held under the
ledger's lock), `via: review` (the broker's own review by a model of another
family) and `via: carry` (a studio's file handed on by an address that never
leaves the broker).

Nothing an answer holds is ever an instruction: it is checked against the
act's shape, refused whole when anything else is in it, and only the made
thing's id, link and status, and the cost, leave the broker.

Standard library only.
"""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from datetime import time as day_time
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from admin import (MAX_TEXT_CHARS, TOOL_CALL_SECONDS, _HOST_RE, _KEY_RE, _NAME_RE, _TOOL_CODE_RE, _TOOL_RE, AdminConfigError, AdminError, AdminPropose,
                   AdminQuery, _fixed, _only, _propose, _types, check_arguments, check_shape, id_ok, tool_answer, tool_error_code)
from actrules import JUDGE_SECONDS, fetch_clip, gate_call, parse_judge, sample_shots, score_call  # the clip judge, `via: judge`
from actrules import MAX_STORED_CLIP_BYTES, parse_store_carry, poster_of, stored_keys  # a clip carried into company storage
from outwardyes import NEEDED, OutwardYes  # no outward act without a person's recorded yes
from likeness import media_act, refusal as likeness_refusal, strings as argument_strings  # no real person in a picture or a clip
from actrules import (REVIEW_SECONDS, answer_allows, cap_matches, carry_source, fixed_values, parse_caps, parse_carry, parse_requires, parse_review,
                      review_call, review_key, same_value, source_value, source_values, validate_requires)

__all__ = ["Act", "Budget", "ActsSite", "ActDesk", "SpendLedger", "parse_acts", "period_of", "OUTWARD_WORDS", "FOUNDER_WORDS", "LEDGER_NAME", "MAX_ITEMS",
           "money", "hundredths", "VERBS", "verb_of"]

MAX_ACTS = 32
# The Google Workspace acts (docs/google.md, with its broker desk): built in,
# their arguments checked by that desk's code, free. A business lists the ones
# it allows in the same `acts` list as any other act, as
# {"name": "<one of these>", "via": "google"}: one shape for every act.
GOOGLE_ACTS = ("doc_create", "doc_section", "doc_append", "folder_create", "file_upload", "file_copy", "file_rename", "file_move", "file_trash",
               "file_restore", "share", "unshare", "comment", "comment_reply", "event_create", "event_update", "event_cancel", "event_respond",
               "meeting_hold", "meeting_invite", "calendar_create", "calendar_share", "calendar_unshare", "calendar_delete")
# A request's acts: one schedule run's, at most its `may_create` (the
# engine's schedules.MAX_MAY_CREATE). The budgets cap what they cost.
MAX_ITEMS = 8
RESERVE_SECONDS = 300.0
# What a cap counts (`caps`): settled lines of these results, and holds.
CAP_COUNTED = ("made", "unknown", "refused")
# What a run read, for `requires` (ActDesk._remember): per business and run,
# at most so many ids, for so long, and at most so many runs at once.
REQUIRES_IDS = 64
REQUIRES_SECONDS = 6 * 3600.0
REQUIRES_RUNS = 512
LEDGER_NAME = "spend.jsonl"
LEDGER_LOCK = "spend.lock"
MAX_LEDGER_BYTES = 64 * 1024 * 1024
REFUSALS_KEPT_SECONDS = 8 * 86400
PERIODS = ("day", "week", "month")
_UNIT_RE = re.compile(r"credits|[a-z]{3}")
_PATH_RE = re.compile(r"/[A-Za-z0-9._/-]{0,200}")
_PATH_FIELD_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]{0,63})\}")
_HEADER_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,40}")
_FIELD_PATH_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}(\.[A-Za-z_][A-Za-z0-9_]{0,63}){0,3}")
_FROM_RE = re.compile(r"@([1-8])\.(id|link)")
# `cost.estimate.carry`: at most this many fields of a quote's answer copied
# into the act's body (a confirmation token), each at most this long.
MAX_CARRY = 4
MAX_CARRY_CHARS = 4096
# What going outward looks like in a tool's name: such a tool must be marked
# `outward: true`, and runs only while the business's outward switch is on.
# A tool whose first word is `draft`, `preview` or `estimate` keeps what it
# makes inside the business's own system and is not outward by its name, and
# one whose first word is `hold` keeps something from going out (a held email
# of an outreach sequence).
OUTWARD_WORDS = frozenset({"publish", "post", "posts", "send", "boost", "share", "schedule", "tweet", "email", "message", "broadcast",
                           "announce", "promote", "invite", "reply", "comment", "dm", "sms", "upload", "launch", "go_live", "release"})
INSIDE_WORDS = ("draft", "preview", "estimate", "hold")
# What only a founder does: approving or releasing what waits on a
# person, such as a held outreach sequence or a held email. No act may call a
# tool whose name says so, whatever switch is on: a ghost adds leads, researches
# and drafts, and its drafts stay held; a founder approves and sends.
FOUNDER_WORDS = frozenset({"approve", "release"})
# Grants per verb (docs/tools.md, "Grants per verb"): what each act
# does to the product, below the product's own permission scopes. A business
# that lists `verb_grants` lets each connection do only the verbs listed for
# it, for scheduled jobs and for ghosts separately; an act of a verb not
# granted is refused before anything is reserved or sent.
VERBS = ("read", "create", "update", "label", "archive", "send", "delete")
VERB_KINDS = ("jobs", "ghosts")
# Words in a tool's (or an act's) name that say its verb. A delete word
# anywhere wins (the strictest reading); otherwise the first word that says one.
_DELETE_WORDS = frozenset({"delete", "remove", "trash", "purge", "destroy", "erase", "wipe", "drop", "cancel", "revoke"})
_VERB_WORDS = (
    ("label", frozenset({"label", "unlabel", "tag", "untag"})),
    ("archive", frozenset({"archive", "unarchive"})),
    ("read", frozenset({"get", "list", "read", "check", "search", "find", "fetch", "show", "view", "preview", "estimate", "count", "lookup",
                        "describe", "status", "query"})),
    ("create", frozenset({"create", "make", "generate", "gen", "add", "draft", "new", "start", "research", "render", "attach", "upload", "copy",
                          "duplicate", "propose", "study", "save", "comment", "review", "judge", "carry", "store"})),
    ("update", frozenset({"update", "edit", "set", "rename", "move", "change", "patch", "hold", "snooze", "pause", "resume", "mark", "disqualify",
                          "requalify", "ignore", "watch", "complete", "log", "acknowledge", "restore", "respond", "unshare", "section", "append"})),
)
# The Google desk's acts (GOOGLE_ACTS), each by what it does.
GOOGLE_VERBS = {"doc_create": "create", "doc_section": "update", "doc_append": "update", "folder_create": "create", "file_upload": "create",
                "file_copy": "create", "file_rename": "update", "file_move": "update", "file_trash": "delete", "file_restore": "update",
                "share": "send", "unshare": "update", "comment": "create", "comment_reply": "create", "event_create": "create",
                "event_update": "update", "event_cancel": "delete", "event_respond": "update", "meeting_hold": "create", "meeting_invite": "send"}


def verb_of(tool: str, name: str = "", read_only: bool = False, outward: bool = False) -> str:
    """The verb an act's names say: `read` for a read, `send` for an act
    that goes outward, `delete` for any delete word, else the first word of
    the tool's name (then the act's) that says one; '' when none does."""
    if read_only:
        return "read"
    if outward:
        return "send"
    tool_words = [w for w in tool.lower().split("_") if w]
    name_words = [w for w in name.lower().split("_") if w]
    if set(tool_words) & _DELETE_WORDS or set(name_words) & _DELETE_WORDS:
        return "delete"
    for words in ([tool_words[0]] if tool_words else [], [name_words[0]] if name_words else [], tool_words + name_words):
        for verb, said in _VERB_WORDS:
            if set(words) & said:
                return verb
    return ""


def parse_verb_grants(raw, where: str, connections: dict) -> dict:
    """`verb_grants`: {connection (or `google`): [verbs] for every run, or
    {"jobs": [verbs], "ghosts": [verbs]}} -> {connection: {kind: frozenset}}.
    A connection the map does not name has no verb at all."""
    gwhere = f"{where}.verb_grants"
    if not isinstance(raw, dict) or len(raw) > 40:
        raise AdminConfigError(f"`{gwhere}` maps each of `{where}.connections` (or `google`) to the verbs it may do ({', '.join(VERBS)})")
    out = {}
    for connection, spec in raw.items():
        if not isinstance(connection, str) or not (connection in connections or connection == "google"):
            raise AdminConfigError(f"`{gwhere}`: `{connection}` is not one of `{where}.connections` (or `google`)")
        kinds = {kind: spec for kind in VERB_KINDS} if isinstance(spec, list) else spec
        if not isinstance(kinds, dict) or set(kinds) - set(VERB_KINDS):
            raise AdminConfigError(f"`{gwhere}.{connection}` is a list of verbs, or {{\"jobs\": [...], \"ghosts\": [...]}}")
        held = {}
        for kind in VERB_KINDS:
            verbs = kinds.get(kind, [])
            if not isinstance(verbs, list) or len(set(map(str, verbs))) != len(verbs) or not all(v in VERBS for v in verbs):
                raise AdminConfigError(f"`{gwhere}.{connection}`: verbs, once each, of {', '.join(VERBS)}")
            held[kind] = frozenset(verbs)
        out[connection] = held
    return out


# Every listed tool is one of these (docs/tools.md, "Read, write and act").
CLASSES = ("read", "write", "act")
RESULT_KEYS = ("id", "link", "status")
# `no_charge_errors`: at most this many of a product's codes.
MAX_NO_CHARGE_ERRORS = 24


def hundredths(value) -> int | None:
    """An amount as whole hundredths of its unit, rounded up (a cost is
    never counted lower than it was); None for anything not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or value > 10**12:
        return None
    return int(math.ceil(round(value * 100, 6)))


def money(amount: int) -> float | int:
    """Hundredths back to the unit, for an answer."""
    return amount // 100 if amount % 100 == 0 else amount / 100


def _founder_by_name(tool: str) -> bool:
    return bool(set(tool.lower().split("_")) & FOUNDER_WORDS)


def _outward_by_name(tool: str) -> bool:
    words = tool.split("_")
    return words[0] not in INSIDE_WORDS and bool(set(words) & OUTWARD_WORDS)


@dataclass(frozen=True)
class Act:
    name: str
    tool: str                 # the MCP tool, or for `via: http` a name for the log
    connection: str
    via: str                  # "mcp" | "http"
    path: str                 # `via: http`: the path on the connection's api_url
    fields: AdminPropose      # what a job may set (admin.py check_arguments)
    fixed: dict               # what the configuration sets; a job cannot
    answer: AdminQuery        # what the answer may hold (admin.py check_shape)
    result: dict              # "id" | "link" | "status" -> the answer's field
    per_call: int             # hundredths; 0: none
    cost_field: str           # the answer's cost field (a dotted path); "": none
    reserve: int              # hundredths held while the tool reports its own cost
    estimate: dict | None     # {"tool" | "path", "arguments", "cost_field", "wrap", "carry"}
    tolerance_pct: int        # how far a reported cost may pass the estimate
    outward: bool
    # `via: http` only: {"method": POST | GET, "path_field": a field of type
    # id that fills `{field}` in the path (and leaves the body),
    # "idempotency_header": a header that carries the act's key (hashed), so
    # a product that honours it never charges a retry twice,
    # "no_charge_statuses": the 4xx answers the product documents as
    # refused before any charge (the hold is released, nothing counted)}.
    http: dict = field(default_factory=dict)
    # `via: mcp` only: the codes of the product's own errors (an `isError`
    # answer's `error`, admin.py tool_error_code) it documents as refused
    # before any charge: such an answer releases the hold, nothing counted.
    no_charge_errors: tuple = ()
    # `cost.settled_by`: {"act": the business's act that reads a job's status
    # (`job_status`), "statuses": the statuses in which the job is finished}.
    # A made job whose answer reported no cost (`cost_not_reported`: an
    # accepted submit, counted at what was held) is settled again from the
    # cost the finished job reports, read when that act is next called for
    # its id. None: the held amount stands.
    settled_by: dict | None = None
    # `requires` (actrules.parse_requires): each {"act", "same", "as",
    # "answer": ((path, value), ...), "fresh": {"act", "field"} | None}; every
    # one must hold, from what this run read (ActDesk._requires).
    requires: tuple = ()
    # `via: review` (actrules.parse_review): the broker's own review of a
    # document by a model of another family; None for every other act.
    review: dict | None = None
    # `via: carry` (actrules.parse_carry): a made job's file handed to `to.tool`
    # by its signed address, which never leaves the broker; None otherwise.
    carry: dict | None = None
    # A free read with no id in its answer (NORTHWIND's check_article): the
    # field it takes its one id in, whose value is then the made id; "" for
    # an act whose answer names it (`result.id`).
    id_from: str = ""
    # `via: judge` (actrules.parse_judge): two of the business's clips judged
    # on sampled frames against its rubric; None for every other act.
    judge: dict | None = None
    # `approval: "each"` (docs/tools.md, "A person's yes for each act";
    # ticket 28): every call needs a person's one-time yes for exactly that
    # request (its act, its arguments, its key), which only a ghost's route
    # can carry (broker.py SessionPort.act); "" for none.
    approval: str = ""
    # What it does to the product (VERBS; `verb` in the configuration, else
    # what its names say: verb_of); '' when nothing says it.
    verb: str = ""
    # Its class (docs/tools.md, "Read, write and act"): `read`
    # (`read_only`: costs nothing, changes nothing), `act` (`approval:
    # "each"`: a person's one-time yes for each request) or `write` (every
    # other: makes or changes something under the switches and budgets).
    # Set from `class` when the configuration says it, else from those keys.
    kind: str = "write"
    # What it does, in the founders' words (`about` in the configuration; act_says).
    about: str = ""
    # `undoes` (parse_undoes): the act it takes back, {"act", "id", "hours", "from"}: what the same job did with that act,
    # inside that many hours, it may take back with no yes of its own (ActDesk.own_undo); anything else is asked each time.
    undoes: dict | None = None

    @property
    def free(self) -> bool:
        """It costs nothing by its configuration (`per_call: 0` and no other
        cost; every Google act): it needs no budget, and is still keyed and
        recorded in the ledger."""
        return not (self.per_call or self.cost_field or self.reserve or self.estimate)


def validate_outward_class(act: Act) -> None:
    """Refuse a parsed act that goes outward (sends or posts) outside the
    class that needs a person's one-time yes for each call: class `act`,
    approval "each" (ticket 2274, control#2571).

    Asked at each call (`outward_bare`), never while the configuration is
    read: a company with one such act keeps its broker and its other acts,
    and only that act's calls wait for a yes."""
    if act.outward and (act.kind != "act" or act.approval != "each"):
        raise AdminConfigError(f'`{act.name}` goes outward and needs class "act" with one-time approval for each call')


# Words that say an act touches a secret (`always_asks`).
SECRET_WORDS = frozenset({"secret", "secrets", "token", "tokens", "credential", "credentials", "password", "passwords", "key", "keys"})


def always_asks(act: Act, budget: Budget | None = None) -> str:
    """Why this act needs a fresh yes for every call, whatever yes stands
    (the owner, 15 December 2026: money, secrets and deletion): `money` for
    one that costs a currency, `deletion` or `secret` for one whose names or
    fields say so, `each` for one its company marked so, `older` for one
    that takes back what another act did (`undoes`); '' for none.

    Credits of a `budget` the founders set are not money here: they approved
    that spending with the budget, and nothing passes its act, run or period
    limit (SpendLedger.reserve refuses it, whatever yes stands)."""
    words = {w for name in (act.tool, act.name) for w in name.lower().split("_")}
    fields = {w for name in (*act.fields.fields, *act.fixed) for w in str(name).lower().split("_")}
    if act.approval:
        return "each"
    if not act.free and (budget is None or budget.unit != "credits" or budget.amount <= 0):
        return "money"
    if act.verb == "delete" or words & _DELETE_WORDS:
        return "deletion"
    if act.undoes is not None:
        return "older"          # a job's own fresh one never comes here (ActDesk.own_undo)
    return "secret" if (words | fields) & SECRET_WORDS else ""


def parse_undoes(acts: dict, raw: dict, where: str) -> dict:
    """`undoes` of each act that has it: {"act": the act it takes back, "id":
    its own required id field, the made thing's id, "hours": 1 to 72, "from":
    that act's `time` field the hours run from when it is later (a publish
    set for a go-live)}. Both are outward acts of one connection."""
    out = {}
    for name, spec in raw.items():
        uwhere, made = f"`{where}.acts` `{name}`: `undoes`", acts[name]
        if not isinstance(spec, dict) or not {"act", "id", "hours"} <= set(spec) <= {"act", "id", "hours", "from"}:
            raise AdminConfigError(f"{uwhere} is {{\"act\", \"id\", \"hours\"}}, and \"from\" when the hours run from a time the act sets")
        other = acts.get(spec["act"]) if isinstance(spec["act"], str) else None
        if other is None or other.name == name or other.connection != made.connection or not other.outward or not made.outward:
            raise AdminConfigError(f"{uwhere}.act names another outward act of the same connection")
        field_ = made.fields.fields.get(spec["id"]) if isinstance(spec["id"], str) else None
        if field_ is None or field_["type"] != "id" or not field_["required"]:
            raise AdminConfigError(f"{uwhere}.id is a required field of type id of this act")
        if isinstance(spec["hours"], bool) or not isinstance(spec["hours"], int) or not 1 <= spec["hours"] <= 72:
            raise AdminConfigError(f"{uwhere}.hours is a whole number from 1 to 72")
        if "from" in spec and (other.fields.fields.get(spec["from"]) or {}).get("type") != "time":
            raise AdminConfigError(f"{uwhere}.from is a field of type time of `{other.name}`")
        out[name] = {"act": other.name, "id": spec["id"], "hours": spec["hours"], "from": spec.get("from", "")}
    return out


def act_says(act: Act) -> str:
    """What an outward act does, in plain words for the founder who says yes
    to it: its configuration's `about`, else its name and where."""
    return act.about or f"{act.name.replace('_', ' ').capitalize()}, through {act.connection.replace('_', ' ') or 'the admin system'}"


def outward_bare(act: Act) -> bool:
    """An act that goes outward and whose own settings ask for no yes: its
    call needs one all the same (outwardyes.py)."""
    try:
        validate_outward_class(act)
    except AdminConfigError:
        return True
    return False


@dataclass(frozen=True)
class Budget:
    unit: str
    period: str
    amount: int               # hundredths per period
    per_act: int              # hundredths; 0: no cap of its own
    per_run: int


# A free act's "budget": nothing to spend, so nothing to cap; the ledger
# still keys and records each one.
FREE = Budget("credits", "day", 10**15, 0, 0)


@dataclass(frozen=True)
class ActsSite:
    acts: dict                # name -> Act
    budgets: dict             # connection -> Budget
    switch: bool              # acts_switch: "on"
    outward: bool             # outward_switch: "on"
    zone: str
    # connection_switches: {connection: True | False}, or None when the
    # business has no such map (then every connection follows acts_switch,
    # as before the map existed).
    connections_on: dict | None = None
    # `caps` (actrules.parse_caps): counts of acts per period, beside the budgets.
    caps: tuple = ()
    # `outward_connections`: the connections (or `google`) whose outward acts
    # may run while `outward_switch` is on; None: every connection's may.
    outward_connections: tuple | None = None
    # `writer_families`: the model families that write; a review act's model
    # is never of one of them.
    writer_families: tuple = ()
    # `verb_grants` (parse_verb_grants): {connection: {"jobs" | "ghosts":
    # frozenset of verbs}}, or None when the business has no such map (then
    # every listed act may run, as before the map existed).
    verb_grants: dict | None = None

    def verb_granted(self, connection: str, verb: str, who: str) -> bool:
        """May this run (`ghost/...` a ghost's, anything else a job's or the
        broker's own) do `verb` on `connection`? A read on the reading client
        (connection "") always may: it does nothing else."""
        if self.verb_grants is None or (connection == "" and verb == "read"):
            return True
        kind = "ghosts" if who.startswith("ghost/") else "jobs"
        return verb in self.verb_grants.get(connection, {}).get(kind, frozenset())

    def outward_on(self, connection: str) -> bool:
        """An outward act of this connection may run: the business's outward
        switch on and, when the business lists `outward_connections`, this
        connection among them."""
        return self.outward and (self.outward_connections is None or connection in self.outward_connections)

    def connection_on(self, connection: str) -> bool:
        """The connection's own switch: on only when the map turns it on;
        with no map at all, on (the business's switch alone decides)."""
        return self.connections_on is None or self.connections_on.get(connection, False)

    def connection_switch(self, connection: str) -> str:
        return "on" if self.connection_on(connection) else "off"


def _amount(value, where: str, zero_ok: bool = True) -> int:
    made = hundredths(value)
    if made is None or (not zero_ok and made == 0) or abs(value * 100 - round(value * 100)) > 1e-9:
        raise AdminConfigError(f"`{where}` is an amount of at most two decimals")
    return made


def _carry(carry, where: str, via: str, method: str, job_fields: set, fixed: set) -> tuple:
    """`cost.estimate.carry`: {a field of the estimate's answer: a field of
    the act's body}, at most MAX_CARRY, for `via: http` POST acts only. The
    carried value (a quote's confirmation token) holds the product to the
    price it quoted, so each destination is a field of its own: never one a
    job may set, never a fixed one, never two under one top-level field.
    Returns ((answer field, body field), ...)."""
    cwhere = f"{where}.carry"
    if (not isinstance(carry, dict) or len(carry) > MAX_CARRY
            or not all(isinstance(k, str) and _FIELD_PATH_RE.fullmatch(k) and isinstance(v, str) and _FIELD_PATH_RE.fullmatch(v)
                       for k, v in carry.items())):
        raise AdminConfigError(f"`{cwhere}` maps at most {MAX_CARRY} fields of the estimate's answer to fields of the act's body "
                               "(names like `confirmation_token` or `quote.token`)")
    if not carry:
        return ()
    if via != "http" or method != "POST":
        raise AdminConfigError(f"`{cwhere}` is for a `via: http` act that sends a body (POST)")
    tops = [destination.split(".")[0] for destination in carry.values()]
    for top in tops:
        if top in job_fields or top in fixed:
            raise AdminConfigError(f"`{cwhere}`: `{top}` is a field a job may set or a `fixed` one; a carried value goes in a field of its own")
    if len(set(tops)) != len(tops):
        raise AdminConfigError(f"`{cwhere}`: each carried value goes in a field of its own (two destinations share `{tops[0]}`)")
    return tuple(carry.items())


def _carried(body: dict, answer, carry: tuple) -> tuple:
    """(the body with each carried value in place, '') or (None, the answer
    field that is missing or not a string or number). The values are copied
    unchanged and never logged or recorded: a quote's token is a credential."""
    body = dict(body)
    for source, destination in carry:
        value = _dig(answer, source)
        if not ((isinstance(value, str) and 0 < len(value) <= MAX_CARRY_CHARS)
                or (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value))):
            return None, source
        parts = destination.split(".")
        target = body
        for part in parts[:-1]:
            target = target.setdefault(part, {})
        target[parts[-1]] = value
    return body, ""


def parse_acts(entry: dict, where: str, connections: dict, read_tools: set) -> ActsSite:
    """A business's acts, budgets and switches, strictly (docs/tools.md)."""
    zone = entry.get("time_zone", "UTC")
    try:
        if not isinstance(zone, str) or not re.fullmatch(r"[A-Za-z_]{1,30}(/[A-Za-z0-9_+-]{1,30}){0,2}", zone):
            raise ZoneInfoNotFoundError(zone)
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        raise AdminConfigError(f"`{where}.time_zone` is a time zone name (America/Los_Angeles)") from None
    switch, outward_switch = entry.get("acts_switch", "off"), entry.get("outward_switch", "off")
    if switch not in ("on", "off") or outward_switch not in ("on", "off"):
        raise AdminConfigError(f"`{where}.acts_switch` and `{where}.outward_switch` are on or off")
    connections_on = None
    if "connection_switches" in entry:
        raw_switches = entry["connection_switches"]
        if (not isinstance(raw_switches, dict)
                or not all(name in connections or name == "google" for name in raw_switches)
                or not all(value in ("on", "off") for value in raw_switches.values())):
            raise AdminConfigError(f"`{where}.connection_switches` maps each of `{where}.connections` (or `google`) to on or off; "
                                   "a connection it does not name is off")
        connections_on = {name: value == "on" for name, value in raw_switches.items()}
    outward_connections = None
    if "outward_connections" in entry:
        listed = entry["outward_connections"]
        if (not isinstance(listed, list) or len(set(map(str, listed))) != len(listed)
                or not all(isinstance(name, str) and (name in connections or name == "google") for name in listed)):
            raise AdminConfigError(f"`{where}.outward_connections` lists, once each, the connections of `{where}.connections` (or `google`) "
                                   "whose outward acts may run while `outward_switch` is on")
        outward_connections = tuple(listed)
    writers = entry.get("writer_families", [])
    if (not isinstance(writers, list) or len(writers) > 8
            or not all(isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,31}", name) for name in writers)):
        raise AdminConfigError(f"`{where}.writer_families` lists at most 8 model families that write (openai, anthropic)")
    budgets = {}
    raw_budgets = entry.get("budgets", {})
    if not isinstance(raw_budgets, dict):
        raise AdminConfigError(f"`{where}.budgets` maps a connection to its budget")
    for connection, spec in raw_budgets.items():
        bwhere = f"{where}.budgets.{connection}"
        if connection not in connections or not isinstance(spec, dict):
            raise AdminConfigError(f"`{bwhere}`: a budget is for one of `{where}.connections`")
        _only(spec, ("unit", "period", "amount", "per_act", "per_run"), bwhere)
        if not isinstance(spec.get("unit"), str) or not _UNIT_RE.fullmatch(spec["unit"]):
            raise AdminConfigError(f"`{bwhere}.unit` is credits or a currency's three letters (usd)")
        if spec.get("period") not in PERIODS:
            raise AdminConfigError(f"`{bwhere}.period` is day, week or month")
        budgets[connection] = Budget(spec["unit"], spec["period"], _amount(spec.get("amount"), f"{bwhere}.amount"),
                                     _amount(spec.get("per_act", 0), f"{bwhere}.per_act"), _amount(spec.get("per_run", 0), f"{bwhere}.per_run"))
    raw = entry.get("acts", [])
    if not isinstance(raw, list) or len(raw) > MAX_ACTS:
        raise AdminConfigError(f"`{where}.acts` lists at most {MAX_ACTS} acts")
    acts = {}
    approvals = {}
    abouts, undoings = {}, {}
    declared = {}
    kinds = {}
    for number, spec in enumerate(raw):
        awhere = f"{where}.acts[{number}]"
        if not isinstance(spec, dict):
            raise AdminConfigError(f"`{awhere}` is an object")
        if "undoes" in spec:
            undoings[spec.get("name")] = spec["undoes"]
            spec = {k: v for k, v in spec.items() if k != "undoes"}
        if "about" in spec:
            # What it does, in the founders' words: on the card that asks for a yes, and on the list of those that last.
            if not isinstance(spec["about"], str) or not re.fullmatch(r"[^\x00-\x1f\x7f]{1,160}", spec["about"]) or spec.get("via") == "google":
                raise AdminConfigError(f"`{awhere}.about` is one plain line of at most 160 characters (never on a Google act, whose words are the broker's)")
            abouts[spec.get("name")] = spec["about"]
            spec = {k: v for k, v in spec.items() if k != "about"}
        if "class" in spec:
            # Read, write or act (docs/tools.md, "Read, write and act"): what
            # the founders say a tool is, held to the keys that make it so.
            kind = spec["class"]
            if kind not in CLASSES:
                raise AdminConfigError(f"`{awhere}.class` is read, write or act")
            if kind == "read" and (spec.get("read_only") is not True or "approval" in spec):
                raise AdminConfigError(f"`{awhere}.class` read: a read is `read_only: true` (it costs nothing and changes nothing)")
            if kind == "write" and (spec.get("read_only") is True or "approval" in spec):
                raise AdminConfigError(f"`{awhere}.class` write: a write is neither `read_only` nor `approval` (that is a read or an act)")
            if kind == "act" and spec.get("approval", "each") != "each":
                raise AdminConfigError(f"`{awhere}.approval` is \"each\"")
            spec = {k: v for k, v in spec.items() if k != "class"}
            if kind == "act":
                spec["approval"] = "each"
        kinds[spec.get("name")] = "read" if spec.get("read_only") is True else "act" if "approval" in spec else "write"
        if "approval" in spec:
            # A person's yes for each call (docs/tools.md, "A person's yes for each act").
            if spec["approval"] != "each" or spec.get("via") == "google" or spec.get("read_only") is True:
                raise AdminConfigError(f"`{awhere}.approval` is \"each\": a person's yes for every call of an act that makes or changes "
                                       "something (never a read, never a Google act: those have the Google desk's own rules)")
            approvals[spec.get("name")] = spec["approval"]
            spec = {k: v for k, v in spec.items() if k != "approval"}
        if "verb" in spec:
            # What the act does, said by a person where its names do not (verb_of).
            if spec["verb"] not in VERBS:
                raise AdminConfigError(f"`{awhere}.verb` is one of {', '.join(VERBS)}")
            declared[number] = spec["verb"]
            spec = {k: v for k, v in spec.items() if k != "verb"}
        if spec.get("via") == "google":
            # A Google Workspace act: its limits are its desk's code; the
            # listing says the business allows it. Whether one call goes
            # outward (outside the business's domains) is decided per call.
            _only(spec, ("name", "via"), awhere)
            if spec.get("name") not in GOOGLE_ACTS or spec["name"] in acts:
                raise AdminConfigError(f"`{awhere}.name` is one of the Google acts ({', '.join(GOOGLE_ACTS)}), once")
            acts[spec["name"]] = Act(spec["name"], spec["name"], "google", "google", "", AdminPropose(spec["name"], 20, {}), {},
                                     AdminQuery(spec["name"], spec["name"], {}, frozenset(), {}, 1, {}, ""), {}, 0, "", 0, None, 0, False)
            continue
        if spec.get("via") == "review":
            # The broker's own review (actrules.parse_review): free, inside.
            made = Act(**parse_review(spec, awhere, connections, read_tools, set(acts), tuple(writers)))
            acts[made.name] = made
            continue
        if spec.get("via") == "judge":
            # The broker's own judge of two clips (actrules.parse_judge): free, inside.
            made = Act(**parse_judge(spec, awhere, connections, set(acts), tuple(writers)))
            acts[made.name] = made
            continue
        if spec.get("via") == "carry" and isinstance(spec.get("to"), dict) and "store" in spec["to"]:
            # A clip into the business's company storage, with its poster (actrules.parse_store_carry): free, inside.
            made = Act(**parse_store_carry(spec, awhere, connections, set(acts)))
            acts[made.name] = made
            continue
        moved = None
        if spec.get("via") == "carry":
            # A made job's file, by its signed address (actrules.parse_carry):
            # otherwise an MCP act of its own connection, calling `to.tool`.
            _only(spec, ("name", "via", "connection", "from", "to", "fields", "fixed", "answer", "result", "cost", "outward",
                         "no_charge_errors", "attaches_to", "requires"), awhere)
            moved = parse_carry(spec, awhere)
            spec = {**{k: v for k, v in spec.items() if k not in ("from", "to")}, "via": "mcp", "tool": moved["tool"]}
        _only(spec, ("name", "tool", "connection", "via", "path", "fields", "fixed", "answer", "result", "cost", "outward", "method",
                     "idempotency_header", "no_charge_statuses", "no_charge_errors", "attaches_to", "requires", "read_only"), awhere)
        name, tool, connection, via = spec.get("name"), spec.get("tool"), spec.get("connection"), spec.get("via", "mcp")
        read_only = spec.get("read_only", False)
        if not isinstance(read_only, bool):
            raise AdminConfigError(f"`{awhere}.read_only` is true or false")
        on_reading_client = connection is None and read_only and moved is None
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or name in acts:
            raise AdminConfigError(f"`{awhere}.name` is a unique short name")
        if not isinstance(tool, str) or not _TOOL_RE.fullmatch(tool) or tool in read_tools:
            raise AdminConfigError(f"`{awhere}.tool` is a tool's name, not one of the reading queries' or the proposing tool's")
        if not read_only and (_founder_by_name(tool) or _founder_by_name(name)):
            raise AdminConfigError(f"`{awhere}`: `{tool}` approves or releases what waits on a founder (a held sequence or email): "
                                   "that stays a founder's act, never a ghost's or a schedule's; list the tools that draft and hold instead")
        if on_reading_client:
            # A read marked `read_only`, with no connection: it runs on the business's reading client. It must
            # also be free, inside, over MCP, and take its one required key held to a `pattern`; checked below.
            connection = ""
        elif connection not in connections:
            # An act never uses the business's reading client: creating takes
            # a connection of its own, with the scopes (or token) for it.
            raise AdminConfigError(f"`{awhere}.connection` is one of `{where}.connections` (an act never uses the reading client; only a "
                                   "`read_only` read may, see below)")
        if via not in ("mcp", "http"):
            raise AdminConfigError(f"`{awhere}.via` is mcp, http or google")
        path = spec.get("path", "")
        placeholders = _PATH_FIELD_RE.findall(path) if isinstance(path, str) else []
        if via == "http" and (not isinstance(path, str) or not _PATH_RE.fullmatch(_PATH_FIELD_RE.sub("x", path)) or len(placeholders) > 1
                              or not connections[connection].api_url):
            raise AdminConfigError(f"`{awhere}`: `via: http` needs a `path` (with at most one `{{field}}`) and the connection's `api_url`")
        if via == "mcp" and any(key in spec for key in ("path", "method", "idempotency_header", "no_charge_statuses")):
            raise AdminConfigError(f"`{awhere}`: `path`, `method`, `idempotency_header` and `no_charge_statuses` are for `via: http`")
        method, header, free_statuses = spec.get("method", "POST"), spec.get("idempotency_header", ""), spec.get("no_charge_statuses", [])
        if method not in ("POST", "GET") or not isinstance(header, str) or (header and not _HEADER_RE.fullmatch(header)):
            raise AdminConfigError(f"`{awhere}`: `method` is POST or GET; `idempotency_header` a header's name")
        if not isinstance(free_statuses, list) or not all(isinstance(x, int) and not isinstance(x, bool) and 400 <= x <= 499 and x != 401
                                                           for x in free_statuses):
            raise AdminConfigError(f"`{awhere}.no_charge_statuses` lists 4xx statuses (never 401) the product refuses before any charge")
        free_errors = spec.get("no_charge_errors", [])
        if via == "http" and "no_charge_errors" in spec:
            raise AdminConfigError(f"`{awhere}.no_charge_errors` is for `via: mcp` (an http act lists `no_charge_statuses`)")
        if (not isinstance(free_errors, list) or len(free_errors) > MAX_NO_CHARGE_ERRORS
                or not all(isinstance(x, str) and _TOOL_CODE_RE.fullmatch(x) for x in free_errors)):
            raise AdminConfigError(f"`{awhere}.no_charge_errors` lists at most {MAX_NO_CHARGE_ERRORS} of the product's error codes "
                                   "(a-z and _, 1 to 64) it refuses before any charge")
        outward = spec.get("outward", False)
        if not isinstance(outward, bool):
            raise AdminConfigError(f"`{awhere}.outward` is true or false")
        # A `string` field may hold up to MAX_TEXT_CHARS (a whole draft's text).
        fields = _propose({"tool": tool, "per_day": 20, "fields": spec.get("fields")}, f"{awhere}", set(), MAX_TEXT_CHARS, files=True)
        # `attaches_to`: an act that only attaches something to a draft
        # (`upload_media` onto a draft post) names the draft's field: a
        # required field of type id whose name says draft. Then it is inside
        # the business, whatever its name looks like; it may never also be
        # marked outward.
        attaches_to = spec.get("attaches_to", "")
        if attaches_to and (outward or not isinstance(attaches_to, str) or attaches_to not in fields.fields
                            or fields.fields[attaches_to]["type"] != "id" or not fields.fields[attaches_to]["required"]
                            or "draft" not in attaches_to.lower()):
            raise AdminConfigError(f"`{awhere}.attaches_to` names a required field of type id that is a draft's (`draft_id`), "
                                   "and an act that attaches to a draft is never marked outward")
        # A read on the reading client only reads (free, inside, one patterned key: all checked below), whatever its name says
        # (NORTHWIND's `get_lifecycle_email_preview` names an email, and sends none).
        if not outward and not attaches_to and not on_reading_client and (_outward_by_name(tool) or _outward_by_name(name)):
            raise AdminConfigError(f"`{awhere}`: `{tool}` looks like it goes outward (publish, post, send, ...): mark it `outward: true`, "
                                   "or, if it only attaches to a draft, name the draft's field in `attaches_to`")
        if placeholders and (fields.fields.get(placeholders[0], {}).get("type") != "id" or not fields.fields[placeholders[0]]["required"]):
            raise AdminConfigError(f"`{awhere}.path`: `{{{placeholders[0]}}}` is a required field of type id")
        if method == "GET" and set(fields.fields) - set(placeholders):
            raise AdminConfigError(f"`{awhere}`: a GET act sends no body: its only field is the one in its path")
        http = {"method": method, "path_field": placeholders[0] if placeholders else "", "idempotency_header": header,
                "no_charge_statuses": tuple(free_statuses)} if via == "http" else {}
        fixed = spec.get("fixed", {})
        if not isinstance(fixed, dict) or not _fixed(fixed) or set(fixed) & set(fields.fields):
            raise AdminConfigError(f"`{awhere}.fixed` holds fixed values only, for fields a job cannot set")
        answer = spec.get("answer")
        if not isinstance(answer, dict):
            raise AdminConfigError(f"`{awhere}.answer` says what the answer may hold")
        _only(answer, ("keys", "dimensions", "max_items", "types"), f"{awhere}.answer")
        keys, dimensions, most = answer.get("keys", []), answer.get("dimensions", {}), answer.get("max_items", 20)
        # An act's answer may hold a whole document's own text (a read of a
        # draft, for a review): it never leaves the broker.
        types = _types(answer.get("types", {}), f"{awhere}.answer.types", MAX_TEXT_CHARS)
        if any(t["type"] == "phrase" for t in types.values()):
            raise AdminConfigError(f"`{awhere}.answer.types`: an act's answer holds no customer phrase")
        if not isinstance(keys, list) or not all(isinstance(k, str) and _KEY_RE.fullmatch(k) for k in keys):
            raise AdminConfigError(f"`{awhere}.answer.keys` is a list of field names")
        if not isinstance(dimensions, dict) or not all(isinstance(k, str) and _KEY_RE.fullmatch(k) and isinstance(v, list) and v
                                                       and all(isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9 _.:/-]{1,64}", x) for x in v)
                                                       for k, v in dimensions.items()):
            raise AdminConfigError(f"`{awhere}.answer.dimensions` maps a field to its allowed values")
        if isinstance(most, bool) or not isinstance(most, int) or not 1 <= most <= 200:
            raise AdminConfigError(f"`{awhere}.answer.max_items` is 1 to 200")
        shape = AdminQuery(name, tool, {}, frozenset(keys), {k: frozenset(v) for k, v in dimensions.items()}, most, types, connection)
        result = spec.get("result", {})
        if not isinstance(result, dict) or not set(result) <= set(RESULT_KEYS):
            raise AdminConfigError(f"`{awhere}.result` names the answer's `id` field, and optionally `link` and `status`")
        for part, into in result.items():
            # A field of the answer, or a dotted path into it (`asset.id`):
            # every part one the answer's `keys` or `types` name.
            if (not isinstance(into, str) or not _FIELD_PATH_RE.fullmatch(into)
                    or not all(step in keys or step in types for step in into.split(".")[:-1])):
                raise AdminConfigError(f"`{awhere}.result.{part}` is a field of the answer or a dotted path into it (`asset.id`), "
                                       "each part one the answer's `keys` or `types` name")
        leaf = {part: into.split(".")[-1] for part, into in result.items()}
        if "id" in result and types.get(leaf["id"], {}).get("type") != "id":
            raise AdminConfigError(f"`{awhere}.result.id` is a field of type id in the answer")
        if "link" in result and (types.get(leaf["link"], {}).get("type") != "url" or not types[leaf["link"]]["hosts"]):
            raise AdminConfigError(f"`{awhere}.result.link` is a field of type url with the business's own `hosts`")
        if "status" in result and leaf["status"] not in dimensions:
            raise AdminConfigError(f"`{awhere}.result.status` is a dimension of the answer (its values listed)")
        cost = spec.get("cost")
        if not isinstance(cost, dict):
            raise AdminConfigError(f"`{awhere}.cost` says how the act's cost is known")
        if "carry" in cost:
            raise AdminConfigError(f"`{awhere}.cost.carry` goes inside `{awhere}.cost.estimate`: it carries a field of the estimate's answer")
        _only(cost, ("per_call", "from_answer", "reserve", "estimate", "tolerance_pct", "settled_by"), f"{awhere}.cost")
        per_call, reserve = _amount(cost.get("per_call", 0), f"{awhere}.cost.per_call"), _amount(cost.get("reserve", 0), f"{awhere}.cost.reserve")
        cost_field = cost.get("from_answer", "")
        if not isinstance(cost_field, str) or (cost_field and not _FIELD_PATH_RE.fullmatch(cost_field)):
            raise AdminConfigError(f"`{awhere}.cost.from_answer` is the answer's cost field")
        if cost_field and cost_field.split(".")[0] not in keys:
            raise AdminConfigError(f"`{awhere}.cost.from_answer` must be a field the answer's `keys` allow")
        estimate = cost.get("estimate")
        if estimate is not None:
            ewhere = f"{awhere}.cost.estimate"
            if not isinstance(estimate, dict):
                raise AdminConfigError(f"`{ewhere}` is an object")
            _only(estimate, ("tool", "path", "arguments", "cost_field", "wrap", "carry"), ewhere)
            wrap = estimate.get("wrap", "")
            if not isinstance(wrap, str) or (wrap and (via != "http" or not _KEY_RE.fullmatch(wrap))):
                raise AdminConfigError(f"`{ewhere}.wrap` is the field the act's body goes under in the estimate's (`via: http`)")
            if via == "mcp" and (not isinstance(estimate.get("tool"), str) or not _TOOL_RE.fullmatch(estimate["tool"]) or "path" in estimate):
                raise AdminConfigError(f"`{ewhere}.tool` is the tool that estimates")
            if via == "http" and (not isinstance(estimate.get("path"), str) or not _PATH_RE.fullmatch(estimate["path"]) or "tool" in estimate):
                raise AdminConfigError(f"`{ewhere}.path` is the endpoint that estimates")
            if not isinstance(estimate.get("arguments", {}), dict) or not _fixed(estimate.get("arguments", {})):
                raise AdminConfigError(f"`{ewhere}.arguments` holds fixed values only")
            if not isinstance(estimate.get("cost_field"), str) or not _FIELD_PATH_RE.fullmatch(estimate["cost_field"]):
                raise AdminConfigError(f"`{ewhere}.cost_field` is where the estimate's cost is")
            if not cost_field:
                raise AdminConfigError(f"`{ewhere}`: an estimate is checked against the cost the tool reports (`from_answer`)")
            carry = _carry(estimate.get("carry", {}), ewhere, via, method, set(fields.fields), set(fixed))
            estimate = {"tool": estimate.get("tool", ""), "path": estimate.get("path", ""), "arguments": estimate.get("arguments", {}),
                        "cost_field": estimate["cost_field"], "wrap": wrap, "carry": carry}
        if cost_field and not (reserve or estimate or per_call):
            raise AdminConfigError(f"`{awhere}.cost`: a cost from the answer needs `reserve` or `estimate` (what is held before the call)")
        if not ("per_call" in cost or cost_field):
            # `per_call: 0` says it costs nothing (a draft in the business's
            # own calendar); its connection still needs a budget to run.
            raise AdminConfigError(f"`{awhere}.cost` has `per_call` (0 for an act that costs nothing), `from_answer`, or both")
        tolerance = cost.get("tolerance_pct", 10)
        if isinstance(tolerance, bool) or not isinstance(tolerance, int) or not 0 <= tolerance <= 100:
            raise AdminConfigError(f"`{awhere}.cost.tolerance_pct` is 0 to 100")
        settled_by = cost.get("settled_by")
        if settled_by is not None:
            swhere = f"{awhere}.cost.settled_by"
            if (not isinstance(settled_by, dict) or set(settled_by) != {"act", "statuses"} or not isinstance(settled_by["act"], str)
                    or settled_by["act"] == name or not isinstance(settled_by["statuses"], list) or not 1 <= len(settled_by["statuses"]) <= 8
                    or not all(isinstance(x, str) for x in settled_by["statuses"])):
                raise AdminConfigError(f"`{swhere}` is {{\"act\": the act that reads a job's status, \"statuses\": its finished statuses}}")
            if not cost_field:
                raise AdminConfigError(f"`{swhere}`: a job is settled again from the cost it reports (`from_answer`)")
            settled_by = {"act": settled_by["act"], "statuses": tuple(settled_by["statuses"])}
        requires = parse_requires(spec.get("requires"), f"{awhere}.requires")
        if on_reading_client:
            required = [k for k, v in fields.fields.items() if v["required"]]
            key = fields.fields.get(required[0], {}) if len(required) == 1 else {}
            if (via != "mcp" or outward or attaches_to or per_call or cost_field or reserve or estimate or requires or settled_by is not None
                    or key.get("type") != "string" or key.get("pattern") is None):
                raise AdminConfigError(f"`{awhere}`: an act on the reading client (no `connection`, `read_only: true`) is a read that costs "
                                       "nothing, is never outward, attaches to nothing, requires nothing, runs over MCP, and takes one "
                                       "required string key with a `pattern`")
        elif read_only and (outward or per_call or cost_field or reserve or estimate):
            raise AdminConfigError(f"`{awhere}.read_only`: a read costs nothing and is never outward")
        id_from = ""
        if "id" not in result:
            # Only a read: free, inside, one id taken, which is then its id.
            required = [k for k, v in fields.fields.items() if v["required"]]
            id_from = http.get("path_field") or (required[0] if len(required) == 1 else "")
            # Its one required field is an id, or a string held to a `pattern` (a business's own key, like NORTHWIND's lifecycle keys).
            key_ok = fields.fields.get(id_from, {}).get("type") == "id" or (fields.fields.get(id_from, {}).get("type") == "string"
                                                                            and fields.fields[id_from].get("pattern") is not None)
            if (not id_from or not key_ok or set(required) - {id_from} or outward or moved is not None
                    or per_call or cost_field or reserve or estimate):
                raise AdminConfigError(f"`{awhere}.result.id` names the answer's id field (of type id). Only an act that costs nothing, is "
                                       "never outward and takes one id (its one required field: of type id, or a string with a `pattern`) may "
                                       "leave it out: its id is then that field's")
        if moved is not None:
            if moved["id_field"] not in fields.fields or fields.fields[moved["id_field"]]["type"] != "id" or not fields.fields[moved["id_field"]]["required"]:
                raise AdminConfigError(f"`{awhere}.from.id_field` is a required field of type id of the act's own `fields`")
            if not set(moved["pass"]) <= set(fields.fields) - {moved["id_field"]}:
                raise AdminConfigError(f"`{awhere}.to.pass` lists fields of the act's own `fields` (never `from.id_field`)")
            if moved["field"] in fields.fields or moved["field"] in fixed:
                raise AdminConfigError(f"`{awhere}.to.field` is the field the address goes in: never one a job may set, never a `fixed` one")
        acts[name] = Act(name, tool, connection, via, path, fields, dict(fixed), shape, dict(result), per_call, cost_field, reserve, estimate,
                         tolerance, outward, http, tuple(free_errors), settled_by, requires, None, moved, id_from)
    for name, made in acts.items():
        # The act it names reads the same connection, says which job by its
        # `result.id` and in which state by its `result.status`, lists the
        # finished statuses, may hold the cost's field, and costs nothing.
        if made.settled_by is None:
            continue
        swhere = f"`{where}.acts` `{name}`: `cost.settled_by`"
        reader = acts.get(made.settled_by["act"])
        if (reader is None or reader.via == "google" or reader.connection != made.connection or "status" not in reader.result
                or not reader.free):
            raise AdminConfigError(f"{swhere} names another act of the same connection that costs nothing and has a `result.status`")
        allowed = reader.answer.dimensions.get(reader.result["status"].split(".")[-1], frozenset())
        if not set(made.settled_by["statuses"]) <= allowed:
            raise AdminConfigError(f"{swhere}: `statuses` are values of that act's status dimension")
        if made.cost_field.split(".")[0] not in reader.answer.keys:
            raise AdminConfigError(f"{swhere}: that act's answer must allow `{made.cost_field}` (its `keys`)")
    validate_requires(acts, where, _id_field)
    for name, approval in approvals.items():
        acts[name] = replace(acts[name], approval=approval)
    for name, about in abouts.items():
        acts[name] = replace(acts[name], about=about)
    for name, undoes in parse_undoes(acts, undoings, where).items():
        acts[name] = replace(acts[name], undoes=undoes)
    for name, kind in kinds.items():
        if name in acts:
            acts[name] = replace(acts[name], kind=kind)
    for name, made in acts.items():
        # The broker reads with these itself, with no person to ask.
        readers = {entry["act"] for entry in made.requires} | {entry["fresh"]["act"] for entry in made.requires if entry["fresh"]}
        readers |= {made.settled_by["act"]} if made.settled_by else set()
        if any(acts[reader].approval for reader in readers if reader in acts):
            raise AdminConfigError(f"`{where}.acts` `{name}` reads with an act that needs a person's yes for each call: the broker reads "
                                   "with it by itself, so it may not have `approval`")
    caps = parse_caps(entry.get("caps", []), f"{where}.caps", acts)
    verb_grants = parse_verb_grants(entry["verb_grants"], where, connections) if "verb_grants" in entry else None
    for name in list(acts):
        made, index = acts[name], _spec_index(raw, name)
        read_only = raw[index].get("read_only") is True or _reads_only(made)
        # The broker's own review and clip judge read the business's work; a carried file is made anew.
        said = (GOOGLE_VERBS.get(made.name, "") if made.via == "google" else "read" if made.via in ("review", "judge")
                else "create" if made.via == "carry" else verb_of(made.tool, made.name, read_only=read_only, outward=made.outward))
        verb = declared.get(index, said)
        if made.outward and verb != "send":
            raise AdminConfigError(f"`{where}.acts` `{name}` goes outward: its verb is send")
        if said == "read" and read_only and verb != "read":
            raise AdminConfigError(f"`{where}.acts` `{name}` only reads: its verb is read")
        if not verb and verb_grants is not None:
            raise AdminConfigError(f"`{where}.acts` `{name}`: its name does not say what it does; with `verb_grants`, give it a `verb` "
                                   f"({', '.join(VERBS)})")
        acts[name] = replace(made, verb=verb)
    return ActsSite(acts, budgets, switch == "on", outward_switch == "on", zone, connections_on, caps, outward_connections, tuple(writers),
                    verb_grants)


def _spec_index(raw: list, name: str) -> int:
    """Where the act of this name is in the configuration's `acts`."""
    for number, spec in enumerate(raw):
        if isinstance(spec, dict) and spec.get("name") == name:
            return number
    return -1


def _reads_only(act: Act) -> bool:
    """A free act whose answer names no made thing (its id is the one it
    was asked for: `id_from`) only reads."""
    return bool(act.id_from)


# ------------------------------------------------------------------ periods

def period_of(kind: str, zone: str, now: float) -> tuple[str, str, str]:
    """(key, start, end) of the period `now` is in, in the business's time
    zone: a day (2026-11-30), an ISO week from Monday (2026-W49) or a month
    (2026-11). Start and end are local times with their offsets."""
    tz = ZoneInfo(zone)
    today = datetime.fromtimestamp(now, tz).date()
    if kind == "day":
        first, last, key = today, today + timedelta(days=1), today.isoformat()
    elif kind == "week":
        first = today - timedelta(days=today.weekday())
        year, week, _day = first.isocalendar()
        last, key = first + timedelta(days=7), f"{year}-W{week:02d}"
    else:
        first = today.replace(day=1)
        last, key = (first.replace(year=first.year + 1, month=1) if first.month == 12 else first.replace(month=first.month + 1)), today.strftime("%Y-%m")

    def at(day: date) -> str:
        return datetime.combine(day, day_time(0), tz).isoformat()

    return key, at(first), at(last)


# ------------------------------------------------------------------ ledger

def _utc(now: float) -> str:
    return datetime.fromtimestamp(now, dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SpendLedger:
    """The spend ledger: one append-only file of JSON lines in the broker's
    state directory, each synced to disk before the broker goes on, and the
    totals it adds up to, in memory. One writer: a lock file for the life of
    the process. Never an argument, an answer, a link or a token."""

    def __init__(self, directory: str, clock=time.time, log=None):
        self.directory, self.clock = directory, clock
        self.log = log or (lambda **fields: None)
        self.path = os.path.join(directory, LEDGER_NAME)
        self._lock = threading.Lock()
        self._handle = None
        self._lock_handle = None
        self.open_reservations: dict = {}   # id -> line (with "called")
        self.spent: dict = {}               # (business, connection, period) -> hundredths settled
        self.by_run: dict = {}              # (business, connection, run) -> hundredths settled
        self.keys: dict = {}                # key -> {result, act, made_id, cost, unit, status, rid, business, connection, period, run}
        self.holds: set = set()             # (business, act, period)
        self.refusals: list = []            # (at, business, connection, act, why)
        self.counts: dict = {}              # (business, connection, period) -> {"acts", "unknown"}
        self.seq = 0

    # ---- opening
    def open(self) -> bool:
        """Take the one-writer lock, read the file back, and settle what a
        crash left open. False when the ledger cannot be used: then every
        act is refused (`no_ledger`)."""
        try:
            os.makedirs(self.directory, mode=0o700, exist_ok=True)
            handle = os.open(os.path.join(self.directory, LEDGER_LOCK), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as error:
            self.log(event="spend", result="off", reason=f"the state directory cannot be used ({type(error).__name__})")
            return False
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(handle)
            self.log(event="spend", result="off", reason="another broker holds the spend ledger's lock; no acts")
            return False
        self._lock_handle = handle
        try:
            with open(self.path, "rb") as source:
                raw = source.read(MAX_LEDGER_BYTES + 1)
        except FileNotFoundError:
            raw = b""
        except OSError as error:
            self.log(event="spend", result="off", reason=f"the spend ledger cannot be read ({type(error).__name__}); no acts")
            return False
        if len(raw) > MAX_LEDGER_BYTES:
            self.log(event="spend", result="off", reason="the spend ledger is larger than the broker reads; no acts")
            return False
        for number, line in enumerate(raw.split(b"\n")):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                self._apply(entry)
            except (ValueError, KeyError, TypeError):
                # A torn last line (a crash mid-write) is the only expected
                # damage; anything else stops acts rather than guess.
                if number == raw.count(b"\n"):
                    continue
                self.log(event="spend", result="off", reason=f"line {number + 1} of the spend ledger cannot be read; no acts")
                return False
        try:
            self._handle = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        except OSError as error:
            self.log(event="spend", result="off", reason=f"the spend ledger cannot be written ({type(error).__name__}); no acts")
            return False
        with self._lock:
            left_open = list(self.open_reservations)
            for rid in left_open:
                self._close_open(rid, "restart")
        self.log(event="spend", result="restored", reservations_closed=len(left_open), keys=len(self.keys))
        return True

    def close(self) -> None:
        """Let go of the file and its lock (a test's restart; the broker's own
        exit lets go by ending)."""
        with self._lock:
            for handle in (self._handle, self._lock_handle):
                if handle is not None:
                    os.close(handle)
            self._handle = self._lock_handle = None

    @property
    def ready(self) -> bool:
        return self._handle is not None

    def _write(self, entry: dict) -> None:
        self.seq += 1
        entry = {"v": 1, "seq": self.seq, **entry}
        data = (json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")
        os.write(self._handle, data)
        os.fsync(self._handle)
        self._apply(entry)

    def _apply(self, entry: dict) -> None:
        """One line into the totals (reading back and writing alike)."""
        kind = entry["t"]
        self.seq = max(self.seq, int(entry.get("seq", 0)))
        if kind == "reserve":
            self.open_reservations[entry["id"]] = dict(entry, called=False)
        elif kind == "call":
            if entry["id"] in self.open_reservations:
                self.open_reservations[entry["id"]]["called"] = True
        elif kind == "settle":
            held = self.open_reservations.pop(entry["id"], None)
            if held is None:
                return
            cost = int(entry["cost"])
            where = (held["business"], held["connection"], held["period"])
            run = (held["business"], held["connection"], held["run"])
            counts = self.counts.setdefault(where, {"acts": 0, "unknown": 0})
            if held.get("replaces"):
                # A replay of a call whose outcome was unknown (same key, same
                # period and run as it). Released without proof: the replay
                # proved nothing, and the earlier count stands. Otherwise the
                # product's answer settles the key again: its cost takes the
                # place of what was held, counted once, as one act; `proved`
                # and released (nothing charged, nothing made), it is no act.
                if entry["result"] == "released" and not entry.get("proved"):
                    return
                change = cost - int(held["prior"])
                self.spent[where] = self.spent.get(where, 0) + change
                self.by_run[run] = self.by_run.get(run, 0) + change
                counts["unknown"] += (entry["result"] == "unknown") - 1
                if entry["result"] == "released":
                    counts["acts"] -= 1
                    self.keys.pop(held["key"], None)
                    return
            else:
                self.spent[where] = self.spent.get(where, 0) + cost
                self.by_run[run] = self.by_run.get(run, 0) + cost
                if entry["result"] != "released":
                    counts["acts"] += 1
                if entry["result"] == "unknown":
                    counts["unknown"] += 1
            if entry["result"] != "released":
                # When it was reserved and its tag (`caps`): what a cap counts
                # it by. A replay keeps the earlier call's.
                before = self.keys.get(held["key"]) if held.get("replaces") else None
                self.keys[held["key"]] = {"result": entry["result"], "act": held["act"], "made_id": entry.get("made_id") or None, "cost": cost,
                                          "unit": held["unit"], "status": entry.get("status") or None, "rid": entry["id"],
                                          "business": held["business"], "connection": held["connection"], "period": held["period"],
                                          "run": held["run"], "why": entry.get("why") or "", "estimate": entry.get("estimate"),
                                          "at": entry.get("at") or "", "reserved": (before or {}).get("reserved") or held.get("at") or "",
                                          "tag": (before or {}).get("tag") or held.get("tag") or {}}
        elif kind == "resettle":
            # A made job settled again from what it reported once finished
            # (`cost.settled_by`): its cost takes the place of the earlier
            # count, once, in the earlier call's period and run.
            found = next((k for k, v in self.keys.items() if v.get("rid") == entry["id"]), None)
            if found is None or self.keys[found].get("resettled"):
                return
            held = self.keys[found]
            change = int(entry["cost"]) - int(held["cost"])
            where = (held["business"], held["connection"], held["period"])
            run = (held["business"], held["connection"], held["run"])
            self.spent[where] = self.spent.get(where, 0) + change
            self.by_run[run] = self.by_run.get(run, 0) + change
            held.update(cost=int(entry["cost"]), resettled=True, status=entry.get("status") or held.get("status"))
        elif kind == "hold":
            self.holds.add((entry["business"], entry["act"], entry["period"]))
        elif kind == "refuse":
            at = datetime.strptime(entry["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt_timezone.utc).timestamp()
            self.refusals.append((at, entry["business"], entry["connection"], entry["act"], entry["why"]))
            cut = self.clock() - REFUSALS_KEPT_SECONDS
            if len(self.refusals) > 2000 or (self.refusals and self.refusals[0][0] < cut):
                self.refusals = [r for r in self.refusals if r[0] >= cut][-2000:]
        else:
            raise ValueError(kind)

    def _close_open(self, rid: str, why: str) -> None:
        """A reservation that will not be settled by its call (a crash, or
        older than RESERVE_SECONDS): sent, it counts what was reserved
        (`unknown`: the product's own bill says what it cost); never sent,
        it is released."""
        held = self.open_reservations[rid]
        if held["called"]:
            # A replay's hold is what it held beyond the earlier count: the
            # key stays counted at both.
            cost = held["amount"] + int(held.get("prior", 0))
            self._write({"t": "settle", "id": rid, "at": _utc(self.clock()), "result": "unknown", "cost": cost, "why": why,
                         "spent": self._spent_with(held, cost, "unknown")})
        else:
            self._write({"t": "settle", "id": rid, "at": _utc(self.clock()), "result": "released", "cost": 0, "why": why,
                         "spent": self._spent_with(held, 0, "released")})

    def _spent_with(self, held: dict, cost: int, result: str = "", proved: bool = False) -> int:
        """The period's total once this settles (a replay's cost takes the
        place of the earlier count; a replay released without proof changes
        nothing)."""
        spent = self.spent.get((held["business"], held["connection"], held["period"]), 0)
        if held.get("replaces"):
            return spent if result == "released" and not proved else spent + cost - int(held["prior"])
        return spent + cost

    def earlier(self, key: str) -> dict | None:
        """What the ledger knows of a key already settled, or None."""
        with self._lock:
            found = self.keys.get(key)
            return dict(found) if found is not None else None

    def _reserved(self, business: str, connection: str, period: str = "", run: str = "") -> int:
        return sum(r["amount"] for r in self.open_reservations.values() if r["business"] == business and r["connection"] == connection
                   and (not period or r["period"] == period) and (not run or r["run"] == run))

    # ---- the four steps
    def refuse(self, business: str, connection: str, act: str, who: str, why: str) -> None:
        """A refusal, for the doctor and the record: the reason word, never a value."""
        if not self.ready:
            return
        with self._lock:
            try:
                self._write({"t": "refuse", "at": _utc(self.clock()), "business": business, "connection": connection, "act": act, "who": who,
                             "why": why[:40]})
            except OSError as error:
                self.log(event="spend", result="write_failed", reason=type(error).__name__)

    def _cap_used(self, business: str, cap: dict) -> int:
        """How many acts count toward this cap now (call under the lock): the
        business's acts it names, settled made, unknown or refused (made and
        its answer refused: it may well be out), or still held, reserved in
        the cap's period, whose tag (recorded when each was reserved) matches
        its `when` and, per value, the value."""
        rule = cap["cap"]
        by = ":".join(rule["by"]) if rule["by"] else ""

        def counts(act: str, at: str, tag: dict) -> bool:
            moment = _moment(at)
            return (act in rule["acts"] and moment is not None and cap["start"] <= moment < cap["end"] and cap_matches(tag, rule)
                    and (not by or (by in tag and same_value(tag[by], cap["value"]))))

        used = sum(1 for v in self.keys.values() if v["business"] == business and v["result"] in CAP_COUNTED
                   and counts(v["act"], v.get("reserved") or v.get("at") or "", v.get("tag") or {}))
        return used + sum(1 for r in self.open_reservations.values() if r["business"] == business and not r.get("replaces")
                          and counts(r["act"], r.get("at") or "", r.get("tag") or {}))

    def over_cap(self, business: str, caps: list) -> str:
        """`over_cap:<name>` for the first cap with no room left, else ''."""
        with self._lock:
            for cap in caps:
                if self._cap_used(business, cap) >= cap["limit"]:
                    return f"over_cap:{cap['name']}"
            return ""

    def cap_used(self, business: str, cap: dict) -> int:
        with self._lock:
            return self._cap_used(business, cap)

    def newest(self, business: str, act: str, made_id: str) -> dict | None:
        """The newest made line of this act with this made id: {run, at, tag}, or None."""
        with self._lock:
            found = [v for v in self.keys.values() if v["business"] == business and v["act"] == act and v["result"] == "made" and v.get("made_id") == made_id]
        return max(found, key=lambda v: v.get("at") or "", default=None)

    def made_by(self, business: str, acts, made_id: str) -> bool:
        """Whether one of these acts of the business made this id (any run's)."""
        with self._lock:
            return any(v["business"] == business and v["act"] in acts and v["result"] == "made" and v.get("made_id") == made_id
                       for v in self.keys.values())

    def reserve(self, business: str, connection: str, act: str, key: str, who: str, run: str, amount: int, budget: Budget, period: str,
                unit: str, replay: bool = False, caps: list = (), tag: dict | None = None) -> tuple:
        """("reserved", id) | ("replay", id) | ("present", earlier result) |
        ("refused", why). Under the one lock: what is settled in the period,
        plus what is reserved and not yet settled, plus this, may not pass
        the budget. With `replay`, a key whose outcome is `unknown` is held
        again for a replay of its call: only what this hold passes the
        earlier count by, in the earlier call's period and run."""
        now = self.clock()
        with self._lock:
            if not self.ready:
                return "refused", "no_ledger"
            for rid, held in list(self.open_reservations.items()):
                if held["expires"] <= now:
                    self._close_open(rid, "expired")
            earlier = self.keys.get(key)
            if earlier is not None and not (replay and earlier["result"] == "unknown" and earlier.get("rid")):
                return "present", dict(earlier)
            if any(r["key"] == key for r in self.open_reservations.values()):
                return "refused", "in_flight"
            if earlier is None:
                # The caps, under the same lock as the budget: two runs at
                # once cannot both take the last one.
                for cap in caps:
                    if self._cap_used(business, cap) >= cap["limit"]:
                        return "refused", f"over_cap:{cap['name']}"
            prior = 0
            if earlier is not None:
                prior, period, run = int(earlier["cost"]), earlier["period"], earlier["run"]
                business, connection = earlier["business"], earlier["connection"]
            whole, amount = amount, max(0, amount - prior)
            if (business, act, period) in self.holds:
                return "refused", "held"
            if budget.amount <= 0:
                return "refused", "no_budget"
            # A replay that holds nothing beyond the earlier count spends
            # nothing new: the caps were checked when that was held.
            capped = earlier is None or amount > 0
            if capped and budget.per_act and whole > budget.per_act:
                return "refused", "over_per_act"
            if capped and budget.per_run and self.by_run.get((business, connection, run), 0) + self._reserved(business, connection, run=run) + amount > budget.per_run:
                return "refused", "over_per_run"
            used = self.spent.get((business, connection, period), 0) + self._reserved(business, connection, period=period)
            if capped and used + amount > budget.amount:
                return "refused", "over_budget"
            rid = "rsv_" + secrets.token_hex(8)
            line = {"t": "reserve", "id": rid, "at": _utc(now), "business": business, "connection": connection, "act": act, "key": key,
                    "who": who, "run": run, "amount": amount, "unit": unit, "period": period, "expires": now + RESERVE_SECONDS}
            if earlier is not None:
                line.update(replaces=earlier["rid"], prior=prior)
            elif tag:
                line["tag"] = tag
            try:
                self._write(line)
            except OSError as error:
                self.log(event="spend", result="write_failed", reason=type(error).__name__)
                return "refused", "ledger_unwritable"
            return ("replay" if earlier is not None else "reserved"), rid

    def called(self, rid: str) -> bool:
        """Written before the call is sent: from here, a crash counts the
        reservation (the product may have spent it)."""
        with self._lock:
            if rid not in self.open_reservations:
                return False
            try:
                self._write({"t": "call", "id": rid, "at": _utc(self.clock())})
            except OSError as error:
                self.log(event="spend", result="write_failed", reason=type(error).__name__)
                return False
            return True

    def settle(self, rid: str, result: str, cost: int, made_id: str = "", status: str = "", hold: str = "", why: str = "",
               proved: bool = False, estimate: int = 0) -> int:
        """What the call cost, and what it made (its id only). Returns the
        period's total after it. With `hold`, the act is held for the rest
        of the period (its cost passed what was reserved or estimated). A
        replay's settlement takes the place of the earlier `unknown` one:
        `cost` is then the key's whole cost; `proved` with `released`, the
        product's answer showed nothing was charged and nothing made."""
        with self._lock:
            held = self.open_reservations.get(rid)
            if held is None:
                return 0
            spent = self._spent_with(held, cost, result, proved)
            entry = {"t": "settle", "id": rid, "at": _utc(self.clock()), "result": result, "cost": cost, "spent": spent}
            if why:
                entry["why"] = why[:40]
            if proved:
                entry["proved"] = True
            if made_id:
                entry["made_id"] = made_id
            if status:
                entry["status"] = status
            if estimate:
                entry["estimate"] = estimate
            try:
                self._write(entry)
                if hold:
                    self._write({"t": "hold", "at": _utc(self.clock()), "business": held["business"], "act": held["act"], "period": held["period"],
                                 "why": hold})
            except OSError as error:
                # The reservation stays open and expires as `unknown`: counted.
                self.log(event="spend", result="write_failed", reason=type(error).__name__)
            return spent

    def release(self, rid: str, why: str, before_send: bool = False) -> None:
        """The call was never sent: nothing was spent. `before_send`: its
        `call` line is written, and the broker knows the tool was not asked
        (the login or the session failed)."""
        with self._lock:
            if rid in self.open_reservations and (before_send or not self.open_reservations[rid]["called"]):
                try:
                    held = self.open_reservations[rid]
                    self._write({"t": "settle", "id": rid, "at": _utc(self.clock()), "result": "released", "cost": 0, "why": why,
                                 "spent": self._spent_with(held, 0, "released")})
                except OSError as error:
                    self.log(event="spend", result="write_failed", reason=type(error).__name__)

    def resettle(self, business: str, act: str, made_id: str, reported: int, status: str, tolerance_pct: int) -> dict | None:
        """A made job of `act`, counted at what was held because its answer
        reported no cost (`cost_not_reported`), settled again from the cost
        it reported once finished: a refund lowers the count, a charge above
        what was held (or past the estimate's tolerance) is counted in full
        and holds the act for the rest of the period, as at a call. Once per
        job; its own line in the ledger, naming the reservation. None when
        there is no such job, or it was settled before."""
        with self._lock:
            if not self.ready:
                return None
            found = next((v for v in self.keys.values() if v["business"] == business and v["act"] == act and v.get("made_id") == made_id
                          and v["result"] == "made" and v.get("why") == "cost_not_reported" and not v.get("resettled")), None)
            if found is None:
                return None
            prior, estimate = int(found["cost"]), int(found.get("estimate") or 0)
            hold = ""
            if reported > prior:
                hold = "cost_over_reservation"
            elif estimate and reported * 100 > estimate * (100 + tolerance_pct):
                hold = "cost_over_estimate"
            where = (found["business"], found["connection"], found["period"])
            try:
                self._write({"t": "resettle", "id": found["rid"], "at": _utc(self.clock()), "cost": reported, "prior": prior, "status": status[:64],
                             "why": f"job_{status}"[:40], "spent": self.spent.get(where, 0) + reported - prior})
                if hold:
                    self._write({"t": "hold", "at": _utc(self.clock()), "business": found["business"], "act": act, "period": found["period"],
                                 "why": hold})
            except OSError as error:
                self.log(event="spend", result="write_failed", reason=type(error).__name__)
                return None
            return {"act": act, "id": made_id, "cost": reported, "was": prior, "hold": hold, "period": found["period"]}

    def unsettled(self, business: str, acts: set, tries: int) -> list:
        """The made jobs of `acts` (each with `cost.settled_by`) that still
        count what was held (`cost_not_reported`, no `resettle` line), each
        with the broker's own status reads of it so far (the keys
        `settle/<reservation>/<n>`, n from 1 to `tries`): what ActDesk.settle_reads
        reads next. From the ledger alone, so a restart picks up where it was."""
        with self._lock:
            out = []
            for found in self.keys.values():
                if (found["business"] != business or found["act"] not in acts or found["result"] != "made" or found.get("why") != "cost_not_reported"
                        or found.get("resettled") or not found.get("made_id") or not found.get("rid")):
                    continue
                reads = []
                for n in range(1, tries + 1):
                    read = self.keys.get(f"{SETTLE_KEY}/{found['rid']}/{n}")
                    if read is None:
                        break
                    reads.append({"result": read["result"], "status": read.get("status"), "at": read.get("at") or ""})
                out.append({"act": found["act"], "rid": found["rid"], "made_id": found["made_id"], "at": found.get("at") or "", "reads": reads})
            return out

    def view(self, business: str, connection: str, period: str) -> dict:
        with self._lock:
            return {"spent": self.spent.get((business, connection, period), 0), "reserved": self._reserved(business, connection, period=period),
                    **self.counts.get((business, connection, period), {"acts": 0, "unknown": 0}),
                    "held": sorted(act for (b, act, p) in self.holds if b == business and p == period),
                    "refusals": [(at, act, why) for at, b, c, act, why in self.refusals if b == business and c == connection]}


# ------------------------------------------------------------------ the desk

def _dig(data, path: str):
    for part in path.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data


# How long the receiver's word on a founders' stop (StopBells) stands ahead
# of the mounted file: long enough for the lab's secret store to copy the
# change (its 5-minute refresh) and the kubelet to update the file, after
# which the file, the stop's own entry in Vault, is the truth again.
BELL_HOLD_SECONDS = 900.0

# The body of a call whose outcome is unknown, kept in memory only (never
# written: it may hold a quote's token) so that a replay with the same key
# sends exactly the same request, which a product that honours the key
# answers with the earlier job and no second charge. At most this many, for
# at most this long; after a restart the replay asks a fresh quote instead.
KEPT_BODIES = 64
KEPT_SECONDS = 86400.0

# The broker's own status read of a job counted at what was held
# (`cost.settled_by`, ActDesk.settle_reads): the first some minutes after the
# submit, then more only while the job is still under way, a few at most,
# within a window from the submit; after it the job keeps what was held. Each
# pass reads at most so many jobs, and starts no read after so long. Each read
# is the `settled_by` act itself, keyed `settle/<reservation>/<n>`.
SETTLE_KEY = "settle"
SETTLE_READ_FIRST_SECONDS = 300.0
SETTLE_READ_GAP_SECONDS = 600.0
SETTLE_READ_TRIES = 4
SETTLE_READ_WINDOW_SECONDS = 3600.0
SETTLE_READS_PER_PASS = 10
SETTLE_PASS_SECONDS = 60.0


def _moment(at: str) -> float | None:
    """A ledger line's `at` (UTC, to the second) as a moment, or None."""
    try:
        return datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt_timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


# The ledger tag that says when an act takes effect, kept for the act that may take it back (ActDesk.own_undo).
UNDO_FROM = "undo.from"


def _whose(run: str) -> str:
    """A scheduled job by its name, whichever run; a ghost's run by itself."""
    parts = str(run).split("/")
    return "/".join(parts[:2]) if parts[0] == "schedule" else str(run)


def _id_field(reader: Act | None) -> str:
    """The field of a status act that takes the job's id: its path's field
    (`/jobs/{job_id}`), or else its one required field, of type id; '' when
    it has no such field or needs another (then it is never read by itself)."""
    if reader is None:
        return ""
    fields = reader.fields.fields
    required = {name for name, spec in fields.items() if spec.get("required")}
    name = (reader.http or {}).get("path_field") or (next(iter(required)) if len(required) == 1 else "")
    if not name or (fields.get(name) or {}).get("type") != "id" or required - {name}:
        return ""
    return name


# A product's code on a refused quote: `error.code` or `code` (NORTHWIND's API
# answers `{"error": {"code": "validation", ...}}`), or an MCP tool error's
# `error` itself. Anything else is no code; the message is never kept.
_QUOTE_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")


def _quote_refused(what: str, data: dict) -> str:
    """`no_estimate:<what>:<code>`, or `no_estimate:<what>` when the answer
    holds no code of the safe shape, or when the code would not fit the
    reason's 60 characters whole (never a cut code)."""
    error = data.get("error")
    for code in ((error.get("code") if isinstance(error, dict) else error), data.get("code")):
        if isinstance(code, str) and _QUOTE_CODE_RE.fullmatch(code):
            reason = f"no_estimate:{what}:{code}"
            return reason if len(reason) <= 60 else f"no_estimate:{what}"
    return f"no_estimate:{what}"


def _never_sent(error: AdminError) -> bool:
    """Whether a send that raised certainly never reached the product: the
    name did not resolve, or the connection was refused. Anything else (a
    timeout, a reset, a dropped connection) may have come after the request
    left."""
    cause = error.__cause__
    reason = getattr(cause, "reason", None) if isinstance(cause, urllib.error.URLError) else cause
    return isinstance(reason, (socket.gaierror, ConnectionRefusedError))


class StopBells:
    """The founders' stop as the connections receiver rang it, at once,
    after it changed the stop's entry in Vault (broker StopPort; docs/
    connections.md, "Tokens and the stop"). A ring is a newer word than the
    mounted file for BELL_HOLD_SECONDS: a stop rung is in effect at once,
    and so is a lift. After that the file decides, as before. A ring is kept
    in the state file (state.py), so a broker that restarts in between
    still holds it; a broker with no state keeps it in memory only, and the
    file catches up within the hold (fail safe for a stop: the stop's entry
    is written before the ring)."""

    def __init__(self, clock=time.time, hold: float = BELL_HOLD_SECONDS):
        self.clock, self.hold = clock, hold
        self._bells: dict = {}             # business -> (stopped, at)
        self._lock = threading.Lock()

    def ring(self, business: str, stopped: bool, now: float | None = None) -> None:
        with self._lock:
            self._bells[business] = (bool(stopped), self.clock() if now is None else now)

    def word(self, business: str, now: float | None = None) -> bool | None:
        """The rung word while it stands, else None (the file decides)."""
        now = self.clock() if now is None else now
        with self._lock:
            held = self._bells.get(business)
        if held is None or not 0 <= now - held[1] < self.hold:
            return None
        return held[0]

    def snapshot(self, now: float) -> dict:
        with self._lock:
            return {b: [stopped, at] for b, (stopped, at) in self._bells.items() if 0 <= now - at < self.hold}

    def restore(self, data: dict, now: float) -> int:
        kept = {}
        for business, entry in (data or {}).items():
            if (isinstance(business, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,39}", business) and isinstance(entry, list) and len(entry) == 2
                    and isinstance(entry[0], bool) and isinstance(entry[1], (int, float)) and not isinstance(entry[1], bool)
                    and 0 <= now - entry[1] < self.hold):
                kept[business] = (entry[0], float(entry[1]))
        with self._lock:
            self._bells.update(kept)
        return len(kept)


@dataclass
class ActDesk:
    """Acts for every business: the admin desk's connections (admin.py
    AdminDesk), the spend ledger, the stop files, and the receiver's rung
    word on a stop (StopBells), which stands ahead of the file a while."""
    admin: object = None                 # AdminDesk
    ledger: SpendLedger | None = None
    stop_dir: str = ""
    clock: object = time.time
    # What happens to an outward act with no recorded yes (outwardyes.py): recorded, or refused.
    yes: OutwardYes = field(default_factory=OutwardYes)
    bells: StopBells = field(default_factory=StopBells)
    kept: dict = field(default_factory=dict)      # key -> (the body sent, when): calls whose outcome is unknown
    kept_lock: threading.Lock = field(default_factory=threading.Lock)
    # The business's accounts folder (BROKER_ACCOUNTS_DIR): a review act's key file.
    accounts_dir: str = ""
    # The clip judge's tools (`via: judge`): ffmpeg (BROKER_FFMPEG, in the
    # image), and the fetch and the frames, replaceable in tests.
    ffmpeg: str = "/usr/local/bin/ffmpeg"
    fetch_clip: object = staticmethod(fetch_clip)
    sample_shots: object = staticmethod(sample_shots)
    # Company storage for a carried clip (`to: store`): the media desk's
    # store_object(business, key, body) -> '' or why; None, and it is refused.
    store: object = None
    # Why the business's company storage cannot take a file now ('' when it can).
    storage_off: object = None
    poster_of: object = staticmethod(poster_of)
    # What each run read, for `requires`: (business, who) -> {(act, id field,
    # id): ({answer path: value}, when)}. In memory only; a restart forgets,
    # and the run reads again.
    reads: dict = field(default_factory=dict)
    reads_lock: threading.Lock = field(default_factory=threading.Lock)

    def largest_file(self) -> int:
        """The largest `max_bytes` of any act's `base64` field: what a ghost's
        act route must take (broker.py SessionPort.body_limit); 0 for none."""
        most = 0
        for site in getattr(self.admin, "sites", {}).values() if self.admin is not None else ():
            for act in (site.acts.acts.values() if site.acts is not None else ()):
                most = max([most] + [spec["max_bytes"] or 0 for spec in act.fields.fields.values() if spec["type"] == "base64"])
        return most

    def _remember(self, business: str, site: ActsSite, act: Act, who: str, arguments: dict, data: dict) -> None:
        """An answer of an act that another act `requires`: kept for this run,
        by each id field those requirements name, only the fields they (and
        the caps) use, and only plain values."""
        entries = [entry for other in site.acts.values() for entry in other.requires if entry["act"] == act.name]
        if not entries:
            return
        paths = set()
        for entry in entries:
            paths |= {path for path, _value in entry["answer"]}
            if entry["fresh"]:
                paths.add(entry["fresh"]["field"])
        for cap in site.caps:
            paths |= {name for kind, name in source_values(cap) if kind == "requires"}
        kept = {}
        for path in paths:
            value = _dig(data, path) if answer_allows(act, path) else None
            if isinstance(value, (str, bool, int, float)) and not (isinstance(value, str) and len(value) > 200):
                kept[path] = value
        now = self.clock()
        with self.reads_lock:
            for old in [k for k, run in self.reads.items() if not run or now - max(at for _held, at in run.values()) > REQUIRES_SECONDS]:
                del self.reads[old]
            run = self.reads.pop((business, who), {})
            self.reads[(business, who)] = run
            for as_field in dict.fromkeys(entry["as"] for entry in entries):
                the_id = arguments.get(as_field)
                if isinstance(the_id, str):
                    run.pop((act.name, as_field, the_id), None)
                    run[(act.name, as_field, the_id)] = (kept, now)
            while len(run) > REQUIRES_IDS:
                del run[next(iter(run))]
            while len(self.reads) > REQUIRES_RUNS:
                del self.reads[next(iter(self.reads))]

    def _requires(self, act: Act, business: str, who: str, arguments: dict) -> tuple:
        """('', [held answer, ...]) when this run read every required act for
        the same id within REQUIRES_SECONDS and each answer holds the values
        required; else (`requires:<act>`, [])."""
        now = self.clock()
        helds = []
        with self.reads_lock:
            run = self.reads.get((business, who), {})
            for entry in act.requires:
                found = run.get((entry["act"], entry["as"], arguments.get(entry["same"])))
                if found is None or now - found[1] > REQUIRES_SECONDS:
                    return f"requires:{entry['act']}", []
                held = found[0]
                if not all(path in held and same_value(held[path], value) for path, value in entry["answer"]):
                    return f"requires:{entry['act']}", []
                helds.append(dict(held))
        return "", helds

    def _caps(self, site: ActsSite, act: Act, arguments: dict, helds: list) -> tuple:
        """(caps, tag, '') for the caps this act counts toward now, each with
        its period's bounds, its value and its limit, and the tag its ledger
        line records (each source the caps name, only when its value is one
        they name); or ([], None, `over_cap:<name>:<value>`) for a value a
        per-value cap has no count for (a missing value: `missing`)."""
        mine = [cap for cap in site.caps if act.name in cap["acts"]]
        if not mine:
            return [], None, ""
        tag = {}
        for cap in mine:
            for source, values in source_values(cap).items():
                found, value = source_value(source, arguments, helds, act, site.acts)
                if found and any(same_value(value, v) for v in values):
                    tag[":".join(source)] = value
        now, out = self.clock(), []
        for cap in mine:
            if not cap_matches(tag, cap):
                continue
            value, limit = None, cap["count"]
            if cap["by"]:
                found, value = source_value(cap["by"], arguments, helds, act, site.acts)
                if not found:
                    return [], None, f"over_cap:{cap['name']}:missing"
                if not isinstance(value, str) or value not in cap["counts"]:
                    fixed = fixed_values(act, cap["by"], site.acts) or ()
                    shown = value if isinstance(value, str) and value in fixed else "unlisted"
                    return [], None, f"over_cap:{cap['name']}:{shown}"
                limit = cap["counts"][value]
            _key, start, end = period_of(cap["period"], site.zone, now)
            out.append({"name": cap["name"], "cap": cap, "value": value, "limit": limit,
                        "start": datetime.fromisoformat(start).timestamp(), "end": datetime.fromisoformat(end).timestamp()})
        return out, tag, ""

    def _read_for(self, business: str, site: ActsSite, reader: Act, the_id: str, who: str, key: str, raw: bool = False) -> tuple:
        """(result, keep): the broker's own call of a read act for one id, as
        a job would call it (its switches, checks, shape, free cost, ledger
        lines), keyed `<key>/<n>` afresh; `keep` holds its shaped answer
        (`data`) and, with `raw`, its whole answer (`raw`), in memory only."""
        keep = {"raw": raw}
        sub = {"key": f"{key}/{secrets.token_hex(4)}", "act": reader.name, "arguments": {_id_field(reader): the_id}}
        result = {"key": sub["key"], "act": reader.name, "result": "refused", "why": ""}
        try:
            self._one(business, site, sub, who, result, [], keep=keep)
        except Exception as error:  # noqa: BLE001  (a read that fails is no proof)
            result.update(result="failed", why=f"broker_error:{type(error).__name__}")
        return result, keep

    def _keep(self, key: str, body: dict) -> None:
        with self.kept_lock:
            now = self.clock()
            for old in [k for k, (_body, at) in self.kept.items() if now - at > KEPT_SECONDS]:
                del self.kept[old]
            self.kept[key] = (body, now)
            while len(self.kept) > KEPT_BODIES:
                del self.kept[next(iter(self.kept))]

    def _kept(self, key: str) -> dict | None:
        with self.kept_lock:
            found = self.kept.get(key)
            return dict(found[0]) if found is not None and self.clock() - found[1] <= KEPT_SECONDS else None

    def _forget(self, key: str) -> None:
        with self.kept_lock:
            self.kept.pop(key, None)

    def site(self, business: str) -> ActsSite | None:
        held = getattr(self.admin, "sites", {}).get(business) if self.admin is not None else None
        return held.acts if held is not None else None

    def stopped(self, business: str) -> bool:
        """The founders' stop: `<dir>/<business>/acts_stop`, or the stop's own
        entry the lab mounts beside the admin client, `<dir>/<business>@stop/acts_stop`
        (Vault fleet/admin/<business>-stop, which the receiver writes:
        docs/connections.md, "Tokens and the stop")."""
        word = self.bells.word(business, self.clock())
        if word is not None:
            return word
        return self.stop_file(business)

    def stop_file(self, business: str) -> bool:
        """Whether the stop's mounted file is there (the truth after the
        receiver's word has stood its hold, and after a restart)."""
        if not self.stop_dir:
            return False
        return any(os.path.lexists(os.path.join(self.stop_dir, folder, "acts_stop")) for folder in (business, f"{business}@stop"))

    # ---- what a job may know
    def totals(self, business: str) -> list:
        """Per connection with a budget: spent of budget this period, for the
        board, the phone, the desktop, the doctor and the weekly line."""
        site = self.site(business)
        if site is None:
            return []
        now = self.clock()
        stopped = self.stopped(business)
        out = []
        for connection, budget in sorted(site.budgets.items()):
            key, start, end = period_of(budget.period, site.zone, now)
            seen = self.ledger.view(business, connection, key) if self.ledger is not None and self.ledger.ready else {
                "spent": 0, "reserved": 0, "acts": 0, "unknown": 0, "held": [], "refusals": []}
            day_ago = now - 86400
            refusals = [r for r in seen["refusals"] if r[0] >= day_ago]
            out.append({"connection": connection, "unit": budget.unit, "period": budget.period, "period_key": key, "period_start": start,
                        "period_end": end, "budget": money(budget.amount), "spent": money(seen["spent"]), "reserved": money(seen["reserved"]),
                        "left": money(max(0, budget.amount - seen["spent"] - seen["reserved"])),
                        "share": round(seen["spent"] / budget.amount, 4) if budget.amount else None,
                        "acts": seen["acts"], "unknown": seen["unknown"], "held": seen["held"],
                        "refused_24h": len(refusals),
                        "refused_for_budget_24h": sum(1 for r in refusals if r[2] in ("over_budget", "over_per_act", "over_per_run", "no_budget", "held")),
                        "switch": "on" if site.switch and site.connection_on(connection) and not stopped else "off",
                        "connection_switch": site.connection_switch(connection),
                        "ledger": bool(self.ledger is not None and self.ledger.ready)})
        return out

    def catalog(self, business: str) -> dict | None:
        """What a model may ask for: each act's name, what it makes it with
        (the fields a job may set and their limits), whether it goes
        outward, its connection's budget; and the totals. Never a tool's
        real name, a host or a fixed argument."""
        site = self.site(business)
        if site is None:
            return None
        acts = []
        for act in site.acts.values():
            if act.via == "google":
                continue          # the Google desk's tools describe its own acts
            fields = {name: {k: (list(v) if isinstance(v, tuple) else v.pattern if isinstance(v, re.Pattern) else v)
                             for k, v in spec.items() if v not in (None, "", ()) and k != "hosts"}
                      for name, spec in act.fields.fields.items()}
            budget = site.budgets.get(act.connection)
            entry = {"act": act.name, "fields": fields, "outward": act.outward, "connection": act.connection or "reading", "verb": act.verb or None,
                     **({"approval": "each"} if self.needs_yes(act) else {}), "class": act.kind,
                     "connection_switch": site.connection_switch(act.connection) if act.connection else "on",
                     "unit": budget.unit if budget else None,
                     "available": self._available(site, act, business) or self._held(business, act) or "yes"}
            if act.requires:
                # What this run must read first, for the same id, and what it must answer.
                entry["requires"] = [{"act": r["act"], "answer": dict(r["answer"]), **({"fresh": r["fresh"]["act"]} if r["fresh"] else {})}
                                     for r in act.requires]
            if act.review is not None:
                entry["review"] = {"family": act.review["family"]}
            if act.judge is not None:
                entry["judge"] = {"family": act.judge["family"]}
            acts.append(entry)
        named = {act.connection for act in site.acts.values() if act.connection} | set(site.budgets) | set(site.connections_on or {})
        out = {"acts": acts, "spend": self.totals(business), "switch": "on" if site.switch and not self.stopped(business) else "off",
               "connection_switches": {name: site.connection_switch(name) for name in sorted(named)},
               "outward_switch": "on" if site.outward else "off"}
        if site.outward_connections is not None:
            out["outward_connections"] = list(site.outward_connections)
        if site.verb_grants is not None:
            # What each connection may do, for jobs and for ghosts (docs/tools.md, "Grants per verb").
            out["verb_grants"] = {name: {kind: sorted(verbs, key=VERBS.index) for kind, verbs in kinds.items()}
                                  for name, kinds in sorted(site.verb_grants.items())}
        if site.caps:
            out["caps"] = self.cap_totals(business)
        return out

    def needs_yes(self, act: Act) -> bool:
        """Whether this act's calls run only with a person's yes: its own
        setting, or, once the outward rule is enforced, going outward."""
        return bool(act.approval) or (self.yes.enforcing and outward_bare(act))

    def lasting_yes(self, business: str, act: Act, who: str) -> bool:
        """Whether a yes that lasts covers this outward act for this run now:
        never for one that is asked every time (`always_asks`)."""
        return outward_bare(act) and not self.asks_each(business, act) and self.yes.lasting(business, "act", act.name, who, says=act_says(act))

    def own_undo(self, business: str, act: Act, who: str, arguments) -> bool:
        """Whether this call takes back what the same job (or the same ghost's
        run) did, inside its window: then it needs no yes of its own, since
        undoing a mistake quickly must never wait for a person. Read from the
        ledger: the newest made line of the act it undoes with that id, by
        any run of the same job, its hours counted from when it was made or,
        where that act sets a time (`from`), from then when later. Anything
        older, another job's, or that the ledger does not have (a person made
        it in the product) is not."""
        rule = act.undoes
        target = arguments.get(rule["id"]) if rule is not None and isinstance(arguments, dict) else None
        if not isinstance(target, str) or not target or self.ledger is None:
            return False
        found = self.ledger.newest(business, rule["act"], target)
        made = _moment(found["at"]) if found is not None else None
        if made is None or _whose(found["run"]) != _whose(who):
            return False
        tag = found.get("tag") or {}
        begins = max(made, _moment(tag.get(UNDO_FROM)) or made)
        return made <= self.clock() <= begins + rule["hours"] * 3600

    def asks_each(self, business: str, act: Act) -> str:
        """`always_asks`, with the budget the act spends from."""
        site = self.site(business)
        return always_asks(act, site.budgets.get(act.connection) if site is not None else None)

    def cap_totals(self, business: str) -> list:
        """Each cap, how many it allows and how many count toward it now
        (per value, for a per-value cap), this period."""
        site = self.site(business)
        if site is None or self.ledger is None or not self.ledger.ready:
            return []
        now, out = self.clock(), []
        for cap in site.caps:
            key, start, end = period_of(cap["period"], site.zone, now)
            bounds = {"start": datetime.fromisoformat(start).timestamp(), "end": datetime.fromisoformat(end).timestamp()}
            line = {"name": cap["name"], "acts": sorted(cap["acts"]), "period": cap["period"], "period_key": key}
            if cap["by"]:
                line["by"] = ":".join(cap["by"])
                line["counts"] = dict(cap["counts"])
                line["used"] = {value: self.ledger.cap_used(business, {"name": cap["name"], "cap": cap, "value": value, "limit": n, **bounds})
                                for value, n in cap["counts"].items()}
            else:
                line["count"] = cap["count"]
                line["used"] = self.ledger.cap_used(business, {"name": cap["name"], "cap": cap, "value": None, "limit": cap["count"], **bounds})
            if cap["when"]:
                line["when"] = {":".join(source): list(values) for source, values in cap["when"]}
            out.append(line)
        return out

    def _held(self, business: str, act: Act, recheck: bool = False) -> str:
        """'' unless the act's MCP tool (or its estimate's) is held because its
        definition changed since it was pinned (tooldefs.py). `recheck`: ask
        the server again when due (AdminDesk.held), before an act only."""
        held = getattr(self.admin, "held", None)
        if act.via != "mcp" or not callable(held):
            return ""
        tools = [act.tool] + ([act.estimate["tool"]] if act.estimate is not None and act.estimate.get("tool") else [])
        return next((why for why in (held(business, act.connection or "", tool, recheck) for tool in tools) if why), "")

    def _available(self, site: ActsSite, act: Act, business: str) -> str:
        """'' when the act may run now (before the budget), else why not."""
        if not site.switch:
            return "acts_off"
        if self.stopped(business):
            return "stopped"
        if act.connection and not site.connection_on(act.connection):
            # A read on the reading client (connection "") has no connection switch of its own: the acts switch decides.
            return f"connection_off:{act.connection}"
        if act.outward and not site.outward:
            return "outward_off"
        if act.outward and not site.outward_on(act.connection):
            return f"outward_off:{act.connection}"
        budget = site.budgets.get(act.connection)
        if not act.free and (budget is None or budget.amount <= 0):
            return "no_budget"
        if self.ledger is None or not self.ledger.ready:
            return "no_ledger"
        return ""

    @staticmethod
    def _verb(site: ActsSite, act: Act, who: str) -> str:
        """'' when this run may do the act's verb on its connection
        (`verb_grants`), else why not: `verb_not_granted:<connection>:<verb>`."""
        if site.verb_granted(act.connection, act.verb, who):
            return ""
        return f"verb_not_granted:{act.connection or 'reading'}:{act.verb or 'unclassified'}"

    # ---- making things
    def act(self, business: str, items: list, who: str, approved: frozenset = frozenset()) -> list:
        """Each item ({key, act, arguments}) in order. An argument "@<n>.id"
        or "@<n>.link" is the made thing of item n of this same request
        (a video, then its draft in the calendar). Results: [{key, act,
        result: made | present | refused | failed | unknown, why, made {id,
        link, status}, cost, unit, spent, budget, left, period}].
        `approved`: the keys whose person's yes the caller checked, for this
        very request (an act with `approval: each`, or one that goes outward,
        runs only with its key here; the ghost's route alone sets it)."""
        site = self.site(business)
        results = []
        for item in items:
            result = {"key": item["key"], "act": str(item.get("act"))[:48], "result": "refused", "why": ""}
            results.append(result)
            try:
                self._one(business, site, item, who, result, results, approved=approved)
            except Exception as error:  # noqa: BLE001  (a bug must not leave money unaccounted: the reservation expires as counted)
                result.update(result="failed", why=f"broker_error:{type(error).__name__}"[:60])
            if result.pop("bare", False) and result["result"] != "present":
                # It went outward with no yes: `record` mode writes down that it would have been refused, and how it ended.
                act = site.acts[result["act"]]
                self.yes.record(business, "act", act.name, who, result["result"], says=act_says(act), asks=self.asks_each(business, act))
        return results

    def _refuse(self, business: str, connection: str, act: str, who: str, result: dict, why: str) -> None:
        result.update(result="refused", why=why)
        if self.ledger is not None:
            self.ledger.refuse(business, connection, act, who, why.split(":")[0])

    def _one(self, business: str, site: ActsSite | None, item: dict, who: str, result: dict, done: list, keep: dict | None = None,
             approved: frozenset = frozenset()) -> None:
        act = site.acts.get(item.get("act")) if site is not None else None
        if act is None:
            result["why"] = "unknown_act"
            return
        if act.via == "google":
            # Made on the Google desk's own routes, which call `external`.
            result["why"] = "google_act_on_its_route"
            return
        why = self._available(site, act, business) or self._verb(site, act, who) or self._held(business, act, recheck=True)
        if not why and act.approval and keep is None and item["key"] not in approved:
            # No person's yes for this very request: refused before anything is checked further, held or sent.
            why = NEEDED
        # One that goes outward needs the yes whatever its settings say. A key the ledger has was let through when it was
        # made: asked again it is answered as it stands, and nothing new goes out.
        if (not why and outward_bare(act) and keep is None and item["key"] not in approved
                and not (self.ledger is not None and item["key"] in self.ledger.keys) and not self.own_undo(business, act, who, item.get("arguments"))
                and not self.lasting_yes(business, act, who)):
            if self.yes.enforcing:
                why = NEEDED
                self.yes.refused(business, "act", act.name, who, says=act_says(act), asks=self.asks_each(business, act))
            else:
                result["bare"] = True
        if why:
            self._refuse(business, act.connection, act.name, who, result, why)
            return
        arguments = dict(item.get("arguments") or {})
        for name, value in list(arguments.items()):
            found = _FROM_RE.fullmatch(value) if isinstance(value, str) else None
            if found:
                earlier = done[int(found.group(1)) - 1] if int(found.group(1)) < len(done) else None
                made = (earlier or {}).get("made") or {}
                if earlier is None or earlier.get("result") not in ("made", "present") or not made.get(found.group(2)):
                    self._refuse(business, act.connection, act.name, who, result, f"arguments: {name}: item {found.group(1)} made no {found.group(2)}")
                    return
                arguments[name] = made[found.group(2)]
        wrong = check_arguments(arguments, act.fields, self.clock())
        if wrong:
            self._refuse(business, act.connection, act.name, who, result, "arguments: " + wrong)
            return
        # A picture or a clip never depicts a real person: an act
        # whose names say it makes one is refused, before anything is held or
        # sent, when the words the run set name a person or ask for a look-alike.
        if media_act(act.tool, act.name):
            why = likeness_refusal(*argument_strings(arguments))
            if why:
                self._refuse(business, act.connection, act.name, who, result, "likeness: " + why)
                return
        if act.review is not None:
            self._review(business, site, act, arguments, who, item["key"], result)
            return
        if act.judge is not None:
            self._judge(business, site, act, arguments, who, item["key"], result)
            return
        if act.carry is not None and act.carry.get("store"):
            self._store(business, site, act, arguments, who, item["key"], result)
            return
        # What this run read first (`requires`), in memory; then the caps,
        # before anything is sent: a fresh read, a carried file's source, a
        # quote. The ledger checks the caps again under its lock.
        helds = []
        if act.requires:
            why, helds = self._requires(act, business, who, arguments)
            if why:
                self._refuse(business, act.connection, act.name, who, result, why)
                return
        caps, tag, why = self._caps(site, act, arguments, helds)
        starts = next((o.undoes["from"] for o in site.acts.values() if o.undoes is not None and o.undoes["act"] == act.name and o.undoes["from"]), "")
        if starts and isinstance(arguments.get(starts), str):
            # When it takes effect, for the act that may take it back (`own_undo`): a time, never another argument.
            try:
                tag = {**(tag or {}), UNDO_FROM: _utc(datetime.fromisoformat(arguments[starts].replace("Z", "+00:00")).timestamp())}
            except ValueError:
                pass
        if not why and caps and self.ledger is not None:
            why = self.ledger.over_cap(business, caps)
        if why:
            self._refuse(business, act.connection, act.name, who, result, why)
            return
        for entry, held in zip(act.requires, helds):
            if entry["fresh"] is None:
                continue
            # Still the version that was checked: the read again, now.
            again, keep_fresh = self._read_for(business, site, site.acts[entry["fresh"]["act"]], arguments[entry["same"]], who,
                                               f"{item['key']}/fresh")
            current = _dig(keep_fresh.get("data"), entry["fresh"]["field"]) if again["result"] == "made" else None
            if current is None:
                self._refuse(business, act.connection, act.name, who, result, f"requires:{entry['act']}:unverified")
                return
            if entry["fresh"]["field"] not in held or not same_value(held[entry["fresh"]["field"]], current):
                self._refuse(business, act.connection, act.name, who, result, f"requires:{entry['act']}:stale")
                return
        carried = None
        if act.carry is not None:
            carried, why = self._carry(business, site, act, arguments, who, item["key"])
            if why:
                self._refuse(business, act.connection, act.name, who, result, why)
                return
            result["carried"] = carried[1]
        budget = site.budgets.get(act.connection) or FREE
        period, _start, _end = period_of(budget.period, site.zone, self.clock())
        result.update(unit=budget.unit, period=period, budget=money(budget.amount))
        sent = {**act.fixed, **arguments}
        if carried is not None:
            # Only the fields it passes on, and the address, which goes
            # nowhere else: not the result, the ledger, a log or a reason.
            sent = {**act.fixed, **{name: arguments[name] for name in act.carry["pass"] if name in arguments}, act.carry["field"]: carried[0]}
        deadline = self.admin.monotonic() + 90.0
        key = item["key"]
        # A key whose earlier call has an unknown outcome is replayed, when
        # the act sends the product its key (`idempotency_header`): the
        # product answers one key once, so the replay is never a second
        # charge, and its answer is the proof of what the earlier call cost.
        # The same body when the broker still has it (in memory), else a
        # fresh quote. Without such a header the key stays counted as it is.
        earlier = self.ledger.earlier(key) if self.ledger is not None and self.ledger.ready else None
        replay = bool(earlier is not None and earlier["result"] == "unknown" and earlier["act"] == act.name and act.via == "http"
                      and act.http.get("idempotency_header"))
        kept = self._kept(key) if replay else None
        estimate, answer = 0, None
        if act.estimate is not None and kept is None:
            try:
                body = ({**act.estimate["arguments"], act.estimate["wrap"]: sent} if act.estimate.get("wrap")
                        else {**sent, **act.estimate["arguments"]})
                answer = self._call(business, act, act.estimate["tool"] or act.tool, act.estimate["path"] or act.path, body, deadline, estimate=True)
            except AdminError as error:
                self._refuse(business, act.connection, act.name, who, result, f"no_estimate:{error.reason}"[:60])
                return
            if isinstance(answer, dict) and answer.get("__tool_error__"):
                # The quote's own refusal (an MCP tool error): its code, never its message.
                self._refuse(business, act.connection, act.name, who, result, _quote_refused("tool_error", answer))
                return
            estimate = hundredths(_dig(answer, act.estimate["cost_field"]))
            if estimate is None:
                self._refuse(business, act.connection, act.name, who, result, "no_estimate")
                return
            result["estimate"] = money(estimate)
        amount = earlier["cost"] if kept is not None else max(act.per_call, act.reserve, estimate)
        state, held = self.ledger.reserve(business, act.connection, act.name, key, who, who, amount, budget, period, budget.unit, replay=replay,
                                          caps=caps, tag=tag)
        if state == "present":
            result.update(result="present", why="sent_before", earlier=held["result"], made={"id": held["made_id"], "link": None, "status": held["status"]},
                          cost=money(held["cost"]))
            self._totals_into(business, act, result)
            return
        if state == "refused":
            self._refuse(business, act.connection, act.name, who, result, held)
            self._totals_into(business, act, result)
            return
        rid, replaying = held, state == "replay"
        # What the key counts while its outcome is unknown: what this call
        # holds, and on a replay never less than the earlier count.
        whole = max(amount, earlier["cost"]) if replaying else amount

        def still_unknown(why: str) -> None:
            # The replay proved nothing: the earlier count stands.
            result.update(result="unknown", why=f"outcome_unknown:{why}"[:60], cost=money(earlier["cost"]))
            self._totals_into(business, act, result)

        if kept is not None:
            sent = kept
        elif act.estimate is not None and act.estimate.get("carry"):
            # The quote's own fields (its confirmation token) go into the body
            # unchanged, so the product charges the price it quoted, or refuses
            # before any charge. A quote without them is never submitted.
            sent, missing = _carried(sent, answer, act.estimate["carry"])
            if sent is None:
                self.ledger.release(rid, "no_carry")
                if replaying:
                    still_unknown(f"no_carry:{missing}")
                    return
                self._refuse(business, act.connection, act.name, who, result, f"no_carry:{missing}"[:60])
                result["cost"] = 0
                self._totals_into(business, act, result)
                return
        if not self.ledger.called(rid):
            self.ledger.release(rid, "ledger_unwritable")
            self._refuse(business, act.connection, act.name, who, result, "ledger_unwritable")
            return
        try:
            data = self._call(business, act, act.tool, act.path, sent, deadline, rid, key=key)
        except AdminError as error:
            if error.status == -2:
                # The product answered with a status it documents as refused
                # before any charge (`no_charge_statuses`): released, nothing counted.
                # On a replay that proves only that the replay cost nothing (a
                # product may check the price, the credits or the body before
                # the key): the earlier call stays counted.
                self.ledger.release(rid, error.reason[:40], before_send=True)
                if replaying:
                    still_unknown(error.reason)
                    return
                self._refuse(business, act.connection, act.name, who, result, error.reason[:60])
                result["cost"] = 0
                self._totals_into(business, act, result)
                return
            if error.status != -1:
                # Refused before the tool was asked (no credentials, a login or
                # a session that failed): nothing was spent.
                self.ledger.release(rid, error.reason, before_send=True)
                if replaying:
                    still_unknown(error.reason)
                    return
                result.update(result="failed", why=error.reason, cost=0)
            else:
                # The request may have left, and no answer to trust: counted
                # at once at what was held, never 0, until a replay proves
                # otherwise.
                spent = self.ledger.settle(rid, "unknown", whole, why="outcome_unknown")
                if act.via == "http" and act.http.get("idempotency_header"):
                    self._keep(key, sent)
                result.update(result="unknown", why=f"outcome_unknown:{error.reason}"[:60], cost=money(whole), spent=money(spent))
            self._totals_into(business, act, result)
            return
        if replaying:
            self._forget(key)
        reported = hundredths(_dig(data, act.cost_field)) if act.cost_field and isinstance(data, dict) else None
        if act.cost_field and reported is None:
            cost, cost_note = whole, "cost_not_reported"
        else:
            cost, cost_note = max(act.per_call, reported or 0), ""
        hold = ""
        if cost > whole:
            hold = "cost_over_reservation"
        elif estimate and reported is not None and reported * 100 > estimate * (100 + act.tolerance_pct):
            hold = "cost_over_estimate"
        # A read's whole answer, for the broker's own use (a carried file's
        # address): copied before its shape takes anything out, never kept.
        raw = copy.deepcopy(data) if keep is not None and keep.get("raw") and isinstance(data, dict) else None
        if replaying and (not isinstance(data, dict) or data.get("__tool_error__") or check_shape(copy.deepcopy(data), act.answer)):
            # A replay's error or an answer refused for its shape proves
            # nothing: never counted below what was held.
            cost = max(cost, whole)
        if isinstance(data, dict) and data.get("__tool_error__"):
            # The product's own error. Its code (an MCP answer's `error`, held
            # to a safe shape: admin.py tool_error_code) goes into the reason.
            # A code the act lists in `no_charge_errors` is one the product
            # documents as refused before any charge: the hold is released,
            # nothing counted. Any other, or none, is counted, as before.
            code = data.get("__tool_code__") or ""
            why = f"tool_error:{code}" if code else "tool_error"
            if code and code in act.no_charge_errors and not replaying:
                self.ledger.release(rid, why[:40], before_send=True)
                self._refuse(business, act.connection, act.name, who, result, why)
                result["cost"] = 0
                self._totals_into(business, act, result)
                return
            spent = self.ledger.settle(rid, "failed", cost, hold=hold, why=why)
            result.update(result="failed", why=why, cost=money(cost), spent=money(spent))
            self._totals_into(business, act, result)
            return
        too_long: list = []
        where = check_shape(data, act.answer, too_long=too_long) if isinstance(data, dict) else "$: not an object"
        if where:
            # Refused whole: nothing of it leaves the broker. It was made and
            # most likely paid for, so its cost counts.
            spent = self.ledger.settle(rid, "refused", cost, hold=hold)
            result.update(result="refused", why=f"answer: {where}"[:200], cost=money(cost), spent=money(spent))
            self._totals_into(business, act, result)
            return
        # Each of id, link and status: a field of the answer or a dotted path
        # into it (`asset.id`), already held to its type by check_shape.
        made = {part: (_dig(data, into) if isinstance(_dig(data, into), str) else None) for part, into in act.result.items()}
        if act.id_from:
            # A read with no id in its answer: the id it was asked for.
            made["id"] = arguments.get(act.id_from)
            spec = act.fields.fields[act.id_from]
            made_id = made["id"] if (id_ok(made["id"], spec.get("prefix", "")) if spec["type"] == "id"
                                     else isinstance(made["id"], str) and spec["pattern"].fullmatch(made["id"]) is not None) else ""
        else:
            made_id = made.get("id") if id_ok(made.get("id"), act.answer.types.get(act.result["id"].split(".")[-1], {}).get("prefix", "")) else ""
        if replaying and cost == 0:
            # The product's own answer to the same key, in the act's shape,
            # says nothing was charged: the held amount is released.
            spent = self.ledger.settle(rid, "released", 0, hold=hold, why="replay_no_charge", proved=True)
            result.update(result="released", why="replay_no_charge", made={"id": made_id or None, "link": None, "status": made.get("status")},
                          cost=0, spent=money(spent))
            self._totals_into(business, act, result)
            return
        if not made_id:
            spent = self.ledger.settle(rid, "refused", cost, hold=hold)
            result.update(result="refused", why="answer: no id of what was made", cost=money(cost), spent=money(spent))
            self._totals_into(business, act, result)
            return
        replayed = "replayed" if replaying else ""
        spent = self.ledger.settle(rid, "made", cost, made_id, made.get("status") or "", hold=hold, why=replayed or (cost_note if not hold else ""),
                                   estimate=estimate)
        self._settle_reported(business, site, act, data, made_id, made.get("status") or "", result)
        self._remember(business, site, act, who, arguments, data)
        if keep is not None:
            keep.update(data=data, raw=raw, too_long=too_long)
        result.update(result="made", why=hold or replayed or cost_note or "ok", made={"id": made_id, "link": made.get("link"), "status": made.get("status")},
                      cost=money(cost), spent=money(spent))
        self._totals_into(business, act, result)

    def _carry(self, business: str, site: ActsSite, act: Act, arguments: dict, who: str, key: str) -> tuple:
        """((signed address, {bucket, object}), '') or (None, why): the job is
        one this business made (any run's), the broker reads it itself, and
        its file's address passes carry_source."""
        carry = act.carry
        job_id = arguments[carry["id_field"]]
        if not self.ledger.made_by(business, carry["made_by"], job_id):
            return None, "carry:not_ours"
        read, keep = self._read_for(business, site, site.acts[carry["act"]], job_id, who, f"{key}/from", raw=True)
        if read["result"] != "made" or keep.get("raw") is None:
            return None, "carry:read_failed"
        if carry["ready"] and (read.get("made") or {}).get("status") not in carry["ready"]:
            return None, "carry:not_ready"
        address, named, why = carry_source(keep["raw"], carry)
        keep.clear()
        return ((address, named), "") if address else (None, why)

    def _review(self, business: str, site: ActsSite, act: Act, arguments: dict, who: str, key: str, result: dict) -> None:
        """A `via: review` act: the read for the id, then the document and the
        fixed prompt to a model of another family (actrules.review_call). Free,
        keyed and recorded like any act; a review that cannot be had (the
        read, the key, the gateway, an answer not of the shape) is a failure
        and is released, so the same key may ask again. Its answer, the
        broker's own, is kept for `requires`."""
        review = act.review
        the_id = arguments[review["id_field"]]
        period, _start, _end = period_of(FREE.period, site.zone, self.clock())
        result.update(unit=FREE.unit, period=period)
        state, rid = self.ledger.reserve(business, act.connection, act.name, key, who, who, 0, FREE, period, FREE.unit)
        if state == "present":
            result.update(result="present", why="sent_before", earlier=rid["result"], made={"id": rid["made_id"], "link": None, "status": rid["status"]},
                          cost=0)
            return
        if state == "refused":
            self._refuse(business, act.connection, act.name, who, result, rid)
            return

        def failed(why: str) -> None:
            self.ledger.release(rid, why[:40], before_send=True)
            result.update(result="failed", why=why[:60], cost=0)

        read, keep = self._read_for(business, site, site.acts[review["read"]], the_id, who, f"{key}/read")
        if read["result"] != "made":
            failed(f"review:read_failed:{str(read.get('why')).split(':')[0]}")
            return
        doc, version = _dig(keep.get("data"), review["doc"]), _dig(keep.get("data"), review["version"])
        longer = f"$.{review['doc']}" in (keep.get("too_long") or [])
        keep.clear()
        if longer:
            # Longer than the field's `max`: never a part of it sent. Not
            # passed, so a publish that requires the review is refused.
            problems = [{"claim": "", "why": "too long to review"}]
            self.ledger.called(rid)
            self.ledger.settle(rid, "made", 0, the_id, "not_passed", why="too_long")
            kept = {"passed": False, "problems": problems, "version": version, "family": review["family"], "model": review["model"]}
            self._remember(business, site, act, who, arguments, kept)
            result.update(result="made", why="too_long", made={"id": the_id, "link": None, "status": "not_passed"}, cost=0,
                          review={"passed": False, "problems": problems, "family": review["family"], "model": review["model"]})
            return
        if not isinstance(doc, str) or doc.strip() in ("", "{}", "[]", '""'):
            failed("review:no_document")
            return
        secret = review_key(self.accounts_dir, business, review["key_file"])
        if not secret:
            failed("review:no_key")
            return
        if not self.ledger.called(rid):
            failed("ledger_unwritable")
            return
        passed, problems, why = review_call(self.admin.send, review, doc, secret, REVIEW_SECONDS)
        if why:
            failed(f"review_failed:{why}")
            return
        status = "passed" if passed else "not_passed"
        self.ledger.settle(rid, "made", 0, the_id, status)
        kept = {"passed": passed, "problems": problems, "version": version, "family": review["family"], "model": review["model"]}
        self._remember(business, site, act, who, arguments, kept)
        result.update(result="made", why="ok", made={"id": the_id, "link": None, "status": status}, cost=0,
                      review={"passed": passed, "problems": problems, "family": review["family"], "model": review["model"]})

    def _judge(self, business: str, site: ActsSite, act: Act, arguments: dict, who: str, key: str, result: dict) -> None:
        """A `via: judge` act: for the trial and the baseline, the job must be
        one this business made, the broker reads it itself, its file's signed
        address passes carry_source, the clip is fetched into a private
        folder and cut into shots, three frames a shot, and the clip removed.
        Then each clip's frames go through the founders' QC prompt, verbatim
        (actrules.gate_call), and both clips' frames to one blind comparative
        score (actrules.score_call). Free, keyed and recorded; a judge that
        cannot be had is a failure and is released, so the same key may ask
        again. Only frames reach the model; no address, clip or frame is
        logged, written down or returned."""
        judge = act.judge
        period, _start, _end = period_of(FREE.period, site.zone, self.clock())
        result.update(unit=FREE.unit, period=period)
        state, rid = self.ledger.reserve(business, act.connection, act.name, key, who, who, 0, FREE, period, FREE.unit)
        if state == "present":
            result.update(result="present", why="sent_before", earlier=rid["result"], made={"id": rid["made_id"], "link": None, "status": rid["status"]},
                          cost=0)
            return
        if state == "refused":
            self._refuse(business, act.connection, act.name, who, result, rid)
            return

        def failed(why: str) -> None:
            self.ledger.release(rid, why[:40], before_send=True)
            result.update(result="failed", why=why[:60], cost=0)

        secret = review_key(self.accounts_dir, business, judge["key_file"])
        if not secret:
            failed("judge:no_key")
            return
        shots: dict = {}
        for which in ("trial", "baseline"):
            job_id = arguments[which]
            if not self.ledger.made_by(business, judge["made_by"], job_id):
                failed(f"judge:{which}:not_ours")
                return
            read, keep = self._read_for(business, site, site.acts[judge["act"]], job_id, who, f"{key}/{which}", raw=True)
            if read["result"] != "made" or keep.get("raw") is None:
                failed(f"judge:{which}:read_failed")
                return
            if judge["ready"] and (read.get("made") or {}).get("status") not in judge["ready"]:
                failed(f"judge:{which}:not_ready")
                return
            address, _named, why = carry_source(keep["raw"], judge)
            keep.clear()
            if not address:
                failed(f"judge:{which}:{why.split(':')[-1]}")
                return
            with tempfile.TemporaryDirectory(prefix="judge-") as folder:
                clip = os.path.join(folder, "clip")
                why = self.fetch_clip(address, clip)
                if not why:
                    shots[which], why = self.sample_shots(self.ffmpeg, clip)
            if why:
                failed(f"judge:{which}:{why}")
                return
        if not self.ledger.called(rid):
            failed("ledger_unwritable")
            return
        answer = {"family": judge["family"], "model": judge["model"]}
        for which in ("trial", "baseline"):
            gate, why = gate_call(self.admin.send, judge, shots[which], secret, JUDGE_SECONDS)
            if why:
                failed(f"judge_failed:gate:{why}")
                return
            answer[which] = {"gate": gate, "shots": len(shots[which])}
        scores, why = score_call(self.admin.send, judge, shots.pop("trial"), shots.pop("baseline"), arguments.get("prompt") or "", secret,
                                 JUDGE_SECONDS)
        if why:
            failed(f"judge_failed:score:{why}")
            return
        for which in ("trial", "baseline"):
            answer[which]["score"] = scores[which]
        answer["delta"] = scores["trial"]["score"] - scores["baseline"]["score"]
        self.ledger.settle(rid, "made", 0, arguments["trial"], "judged")
        self._remember(business, site, act, who, arguments, answer)
        result.update(result="made", why="ok", made={"id": arguments["trial"], "link": None, "status": "judged"}, cost=0, judge=answer)

    def _store(self, business: str, site: ActsSite, act: Act, arguments: dict, who: str, key: str, result: dict) -> None:
        """A `via: carry` act to `store`: the job must be one this business
        made, the broker reads it itself, its file's signed address passes
        carry_source, the clip is fetched into a private folder (at most
        MAX_STORED_CLIP_BYTES), a poster frame is made, and both go into the
        business's company storage under the run that asked:
        `<business>/<run>-<attempt>/<name>.mp4` and `.jpg`, the keys a page's
        clip and a tracker item take. Free, keyed and recorded; a failure is
        released. No address or file is logged, written down or returned."""
        carry = act.carry
        period, _start, _end = period_of(FREE.period, site.zone, self.clock())
        result.update(unit=FREE.unit, period=period)
        state, rid = self.ledger.reserve(business, act.connection, act.name, key, who, who, 0, FREE, period, FREE.unit)
        if state == "present":
            result.update(result="present", why="sent_before", earlier=rid["result"], made={"id": rid["made_id"], "link": None, "status": rid["status"]},
                          cost=0)
            return
        if state == "refused":
            self._refuse(business, act.connection, act.name, who, result, rid)
            return

        def failed(why: str) -> None:
            self.ledger.release(rid, why[:40], before_send=True)
            result.update(result="failed", why=why[:60], cost=0)

        video_key, poster_key = stored_keys(business, who, arguments[carry["store"]])
        if video_key is None:
            failed("store:bad_name_or_run")
            return
        off = "company storage is off for this business" if self.store is None else (self.storage_off(business) if self.storage_off else "")
        if off:
            # Asked before anything is read or fetched; the broker started all the same.
            failed(f"store:{off}")
            return
        job_id = arguments[carry["id_field"]]
        if not self.ledger.made_by(business, carry["made_by"], job_id):
            failed("store:not_ours")
            return
        read, keep = self._read_for(business, site, site.acts[carry["act"]], job_id, who, f"{key}/from", raw=True)
        if read["result"] != "made" or keep.get("raw") is None:
            failed("store:read_failed")
            return
        if carry["ready"] and (read.get("made") or {}).get("status") not in carry["ready"]:
            failed("store:not_ready")
            return
        address, _named, why = carry_source(keep["raw"], carry)
        keep.clear()
        if not address:
            failed(f"store:{why.split(':')[-1]}")
            return
        with tempfile.TemporaryDirectory(prefix="store-") as folder:
            clip = os.path.join(folder, "clip")
            why = self.fetch_clip(address, clip)
            if not why and os.path.getsize(clip) > MAX_STORED_CLIP_BYTES:
                why = "fetch:too_large"
            poster = None
            if not why:
                poster, why = self.poster_of(self.ffmpeg, clip)
            if why:
                failed(f"store:{why}")
                return
            with open(clip, "rb") as handle:
                body = handle.read()
        if not self.ledger.called(rid):
            failed("ledger_unwritable")
            return
        for stored, data in ((video_key, body), (poster_key, poster)):
            why = self.store(business, stored, data)
            if why:
                failed(f"store:{why}")
                return
        answer = {"video": video_key, "poster": poster_key, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
        self.ledger.settle(rid, "made", 0, video_key, "stored")
        self._remember(business, site, act, who, arguments, answer)
        result.update(result="made", why="ok", made={"id": video_key, "link": None, "status": "stored"}, cost=0, stored=answer)

    def _settle_reported(self, business: str, site: ActsSite, reader: Act, data: dict, job_id: str, status: str, result: dict) -> None:
        """`reader` is the act that reads a job's status (`job_status`), and
        it answered for `job_id`: for each act it settles (`cost.settled_by`)
        whose job this is, finished, the job's own reported cost settles it
        again (SpendLedger.resettle). A job that never reports, or is not
        finished, keeps what was held."""
        for made in site.acts.values():
            if made.settled_by is None or made.settled_by["act"] != reader.name or status not in made.settled_by["statuses"]:
                continue
            reported = hundredths(_dig(data, made.cost_field))
            if reported is None:
                continue
            settled = self.ledger.resettle(business, made.name, job_id, max(made.per_call, reported), status, made.tolerance_pct)
            if settled is not None:
                result["settled"] = {"act": made.name, "id": job_id, "cost": money(settled["cost"]), "was": money(settled["was"]),
                                     **({"held": settled["hold"]} if settled["hold"] else {})}
                self._totals_into(business, made, result)

    def settle_reads(self, limit: int = SETTLE_READS_PER_PASS) -> list:
        """One pass of the broker's own status reads (run by the connections
        reporter's loop, before it reports the totals): for each made job
        still counted at what was held (`cost_not_reported`, never settled
        again), the `settled_by` act is called for its id once by itself,
        exactly as a job would call it (the same fields, checks, answer shape,
        ledger lines and free cost; the key `settle/<reservation>/<n>`), so
        a finished job's cost, a failed one's refund, settles it without
        anyone asking. The first read SETTLE_READ_FIRST_SECONDS after the
        submit; another only while the last read did not see it finished,
        SETTLE_READ_GAP_SECONDS after it, SETTLE_READ_TRIES at most, none
        SETTLE_READ_WINDOW_SECONDS after the submit. At most `limit` reads a
        pass (oldest job first), none started after SETTLE_PASS_SECONDS.
        Nothing is read for a business whose acts are off, stopped, or whose
        connection is off: a free read still reaches the product, and the
        stop stops everything; the job keeps what was held. One line per
        business with a job due, for the log; never a job's id."""
        out = []
        if self.admin is None or self.ledger is None or not self.ledger.ready:
            return out
        now, began = self.clock(), self.admin.monotonic()
        left = limit
        for business in sorted(getattr(self.admin, "sites", {})):
            site = self.site(business)
            if site is None:
                continue
            settles = {act.name: act for act in site.acts.values() if act.settled_by is not None}
            if not settles:
                continue
            due = []
            for job in self.ledger.unsettled(business, set(settles), SETTLE_READ_TRIES):
                made = settles[job["act"]]
                submitted = _moment(job["at"])
                if submitted is None or now > submitted + SETTLE_READ_WINDOW_SECONDS or len(job["reads"]) >= SETTLE_READ_TRIES:
                    continue
                if job["reads"]:
                    last = job["reads"][-1]
                    if last["result"] == "made" and last["status"] in made.settled_by["statuses"]:
                        continue          # it finished and reported no cost: it keeps what was held
                    after = _moment(last["at"])
                    if after is None or now < after + SETTLE_READ_GAP_SECONDS:
                        continue
                elif now < submitted + SETTLE_READ_FIRST_SECONDS:
                    continue
                due.append((submitted, job, made))
            if not due:
                continue
            due.sort(key=lambda d: d[0])
            line = {"business": business, "due": len(due), "reads": []}
            out.append(line)
            skipped, deferred = {}, 0
            for _submitted, job, made in due:
                reader = site.acts.get(made.settled_by["act"])
                field_name = _id_field(reader)
                why = self._available(site, reader, business) if field_name else "no_id_field"
                if why:
                    # Nothing is sent and nothing written: the stop, a switch, the ledger.
                    skipped[why] = skipped.get(why, 0) + 1
                    continue
                if left <= 0 or self.admin.monotonic() - began > SETTLE_PASS_SECONDS:
                    deferred += 1             # the next pass
                    continue
                left -= 1
                n = len(job["reads"]) + 1
                who = f"{SETTLE_KEY}/{job['rid']}"
                (result,) = self.act(business, [{"key": f"{who}/{n}", "act": reader.name, "arguments": {field_name: job["made_id"]}}], who)
                read = {"act": made.name, "reservation": job["rid"], "try": n, "result": result["result"]}
                if result.get("why") and result["result"] != "made":
                    read["why"] = str(result["why"])[:60]
                status = (result.get("made") or {}).get("status")
                if status:
                    read["status"] = status
                if result.get("settled"):
                    read["settled"] = {k: result["settled"][k] for k in ("cost", "was", "held") if k in result["settled"]}
                line["reads"].append(read)
            line["result"] = "read" if line["reads"] else "skipped" if skipped else "deferred"
            if skipped:
                line["skipped"] = skipped
            if deferred:
                line["deferred"] = deferred
        return out

    def external(self, business: str, name: str, key: str, who: str, outward: bool, perform) -> dict:
        """An act another desk of the broker carries out (the Google desk's
        acts, docs/google.md), under the same listing, switches, stop file,
        ledger and keys: allowed only when the business lists it; `outward`
        (this call reaches outside the business, as that desk decides) only
        while `outward_switch` is on. `perform()` does it and returns (id,
        link, status); an exception it raises is a failure (counted as
        nothing: these acts are free). Each key once, across restarts."""
        result = {"key": key, "act": name, "result": "refused", "why": ""}
        site = self.site(business)
        act = site.acts.get(name) if site is not None else None
        if act is None or act.via != "google":
            result["why"] = "not_listed"
            return result
        why = self._available(site, act, business) or ("outward_off" if outward and not site.outward else "")
        if not why and outward and not site.outward_on("google"):
            why = "outward_off:google"
        # This call's verb: a share or an invite outside the business is a send whatever the act's own.
        why = why or self._verb(site, replace(act, verb="send") if outward else act, who)
        if not why and outward and self.yes.enforcing and not (self.ledger is not None and key in self.ledger.keys):
            why = NEEDED          # this route carries no person's yes
        if why:
            self._refuse(business, act.connection, name, who, result, why)
            return result
        period, _start, _end = period_of(FREE.period, site.zone, self.clock())
        state, held = self.ledger.reserve(business, act.connection, name, key, who, who, 0, FREE, period, FREE.unit)
        if state == "present":
            result.update(result="present", why="sent_before", earlier=held["result"], made={"id": held["made_id"], "link": None, "status": held["status"]})
            return result
        if state == "refused":
            self._refuse(business, act.connection, name, who, result, held)
            return result
        self.ledger.called(held)
        try:
            made_id, link, status = perform()
        except Exception as error:  # noqa: BLE001  (the desk's own failure; nothing was spent)
            self.ledger.settle(held, "failed", 0)
            result.update(result="failed", why=str(getattr(error, "reason", type(error).__name__))[:60])
            return result
        made_id = made_id if isinstance(made_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", made_id) else ""
        self.ledger.settle(held, "made", 0, made_id, status if isinstance(status, str) else "")
        result.update(result="made", why="ok", made={"id": made_id or None, "link": link, "status": status}, cost=0)
        if outward:
            self.yes.record(business, "google", name, who, "made")
        return result

    def _totals_into(self, business: str, act: Act, result: dict) -> None:
        for total in self.totals(business):
            if total["connection"] == act.connection:
                result.update(spent=total["spent"], left=total["left"], budget=total["budget"], period=total["period_key"], unit=total["unit"])

    def _call(self, business: str, act: Act, tool: str, path: str, arguments: dict, deadline: float, rid: str = "", key: str = "",
              estimate: bool = False) -> dict:
        """One call through the act's connection: the MCP tool, or a JSON
        POST to the endpoint the product's command-line tool calls. The
        answer as JSON; `{"__tool_error__": true, ...}` for a tool's own
        error (its cost fields kept). Raises AdminError; `status` -1 means
        the request was sent."""
        desk, site = self.admin, self.admin.sites[business]
        if act.via == "http":
            token = desk._token(business, site, deadline, act.connection)
            http = act.http or {"method": "POST", "path_field": "", "idempotency_header": "", "no_charge_statuses": ()}
            method = "POST" if estimate else http["method"]
            body = dict(arguments)
            if http["path_field"] and not estimate:
                # The field's value is an id (checked against its spec): no
                # slash, no dot-dot, nothing but the id's own characters.
                path = path.replace("{" + http["path_field"] + "}", urllib.parse.quote(str(body.pop(http["path_field"])), safe=""))
            url = site.connections[act.connection].api_url.rstrip("/") + path
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-broker"}
            if http["idempotency_header"] and key and not estimate:
                # The act's own key, hashed with its business: the same act sent
                # again (a retry, a restart) is the same request to the product.
                headers[http["idempotency_header"]] = hashlib.sha256(f"{business}|{key}".encode()).hexdigest()[:40]
            left = deadline - desk.monotonic()
            if left <= 0:
                raise AdminError("deadline")
            try:
                status, _headers, raw = desk.send(method, url, headers, None if method == "GET" else json.dumps(body).encode(), min(60.0, left))
            except AdminError as error:
                # No HTTP answer (admin._send): a timeout or a dropped
                # connection may come after the request left, so it is sent
                # (-1) unless it certainly never reached the product.
                raise AdminError(error.reason[:40], 0 if _never_sent(error) else -1) from None
            except OSError as error:
                raise AdminError(f"unreachable:{type(error).__name__}"[:40], -1) from None
            try:
                data = json.loads(raw.decode("utf-8")) if raw else None
            except (ValueError, UnicodeDecodeError):
                data = None
            if status == 401:
                raise AdminError("token_refused", -1)
            if status in http["no_charge_statuses"] and not estimate:
                code = (data.get("code") or (data.get("error") or {}).get("code") if isinstance(data, dict) and isinstance(data.get("error", {}), dict)
                        else None) if isinstance(data, dict) else None
                code = code if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,39}", code) else ""
                raise AdminError(f"http_{status}" + (f":{code}" if code else ""), -2)
            if estimate and not 200 <= status < 300 and isinstance(data, dict):
                # A quote the product refused with a JSON body: its status and
                # code go into the reason (`no_estimate:http_400:validation`);
                # nothing was held, nothing is counted.
                raise AdminError(_quote_refused(f"http_{status}", data)[len("no_estimate:"):], 0)
            if not 200 <= status < 300:
                if isinstance(data, dict):
                    return {"__tool_error__": True, **{k: v for k, v in data.items() if k not in ("__tool_error__", "__tool_code__")}}
                raise AdminError(f"http_{status}", -1)
            if not isinstance(data, dict):
                raise AdminError("not_json", -1)
            return data
        opened = desk._session(business, site, deadline, act.connection)
        held = opened.gate(tool) if callable(getattr(opened, "gate", None)) else ""
        if held:
            # Its definition changed since it was pinned (tooldefs.py): never
            # asked, so nothing was spent.
            opened.close()
            raise AdminError(held, 0)
        try:
            status, reply, _size = opened.call(tool, arguments, TOOL_CALL_SECONDS)
        except (AdminError, OSError) as error:
            raise AdminError(getattr(error, "reason", type(error).__name__)[:40], -1) from None
        finally:
            opened.close()
        if status != 200 or not isinstance(reply, dict):
            raise AdminError(f"http_{status}" if status != 200 else "no_result", -1)
        data = tool_answer(reply)
        if reply.get("isError") is True:
            # Its cost fields kept; its code (`__tool_code__`) read here, from
            # the answer's own `error`, so nothing in the answer can set it.
            kept = {k: v for k, v in data.items() if k not in ("__tool_error__", "__tool_code__")} if isinstance(data, dict) else {}
            return {"__tool_error__": True, "__tool_code__": tool_error_code(data), **kept}
        if not isinstance(data, dict):
            raise AdminError("not_json", -1)
        return data
