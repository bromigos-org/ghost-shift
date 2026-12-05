#!/usr/bin/env python3
"""The session store: one index and one append-only event log for every kind
of work the fleet and the people around it do. docs/sessions.md is the whole
picture; this is the summary.

Three listeners, each with its own routes and nothing else:

    8091  writers   POST /v1/append        Authorization: Bearer <writer token>
                    {"schema": 1, "events": [...]}  -> {"schema": 1, "receipts": [...]}
    8092  readers   GET /v1/me
                    GET /v1/t/{tenant}/sessions?lane=&kind=&q=&updated_after=&limit=&cursor=
                    GET /v1/t/{tenant}/sessions/{id}
                    GET /v1/t/{tenant}/calls/{YYYY-MM-DD}     (what came out of a founders' call)
                    GET /v1/t/{tenant}/resolve?ref=<GS-n | org/repo#n | plane:PROJ-n | lead:<id> | brodec:<job>>
                    GET /v1/t/{tenant}/sessions/{id}/events?after=&limit=
                    GET /v1/t/{tenant}/sessions/{id}/stream     (server-sent events)
                    GET /v1/t/{tenant}/changes?after=
                    every one with Authorization: Bearer <Bromigos access token>
    8093  health    GET /healthz, GET /readyz   (the kubelet)
    8094  service   the Lab board's and the BRODEC bridge's reads (slice 2a)

Slice 2a added reserved requests and their signed answers, read places,
presence, preferences and notices; slice 2b adds owners' devices as writers
(their coding sessions, registered with a generation per pane), messages
between a company's sessions (notes, never instructions, never keystrokes),
proof editions cut from the files runs stored, and the writer lease as a
data model only. docs/sessions.md has every route.

Who can connect to which port is the lab's network policy's to say: the
writers' port lets in the broker's pod and the leads' pods, the readers'
port Traefik, and no business lane reaches either. That is the first
protection; what follows is the second.

Writers. Each has a bearer token, read from its file on every request and
compared in constant time with every writer's. The tenant comes from the
token (a lead's names one tenant) or, for the broker's relay, from the
`Session-Tenant` header the broker sets after it verified the tick's
identity token, and only among the tenants that writer may write for. Never
from the body. Each writer has a profile that bounds what it may append:
which adapters, which session anchors, which session kinds.

Readers. A Bromigos access token (a JWT Hydra signed, `bromigos login`):
RS256 or ES256 against the identity service's published keys (cached; a
stale copy is used for at most a day when they cannot be fetched, then
nothing verifies), issuer exactly https://auth.bromigos.org/, the scope
`lab:read` in `scp`, and `sub` a member of the tenant asked for. An unknown
tenant and one the account is not a member of are both 404: no oracle.

The log. Sequence numbers are gapless per session, assigned inside the
append transaction under the tenant's row lock; a tenant-wide sequence feeds
the change cursor; NOTIFY in the same transaction wakes the live streams on
commit. Every event has an idempotency key, (adapter, key): a repeat with
the same content returns the first receipt (`duplicate`), a repeat with
different content is refused (`conflict`) and logged. Nothing is updated in
place: a fact revised upstream is a `correction` event pointing at the old
one. Every request runs as the database role `sessions_app` with the
tenant set (`SET LOCAL app.tenant`), so Postgres row-level security keeps
tenants apart even if a query here forgets to.

No decision reads this store. The fleet's ledgers are the authority; this
is a projection of them that can be rebuilt (the tick's `--backfill`).

Standard library plus psycopg 3 (Postgres) and cryptography (the JWT
signature check).
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import math
import os
import queue
import re
import secrets
import signal
import socket
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

# agentlib/sessionids.py: beside this file in the image, in scripts/ in the
# repository. One implementation of the ids for the store and its writers.
_HERE = os.path.dirname(os.path.abspath(__file__))
for _candidate in (_HERE, os.path.join(os.path.dirname(_HERE), "scripts")):
    if os.path.isfile(os.path.join(_candidate, "agentlib", "sessionids.py")):
        if _candidate not in sys.path:
            sys.path.insert(0, _candidate)
        break
from agentlib import sessionids as ids  # noqa: E402
from agentlib import scrub  # noqa: E402  (the same scrubber as the sandbox)

if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import objstore  # noqa: E402  (beside this file, in the image too)
import overview  # noqa: E402  (beside this file: the job catalog, the calendar, the crew, the Command Center)
import tracker  # noqa: E402  (beside this file: the tracker projection)
import channelwork  # noqa: E402  (beside this file: work posts in the channels, card edges)
import stats  # noqa: E402  (beside this file: the dashboards' statistics)
import progress as progress_mod  # noqa: E402  (beside this file: larger pieces of work for the desktop's Progress)
import schedboard  # noqa: E402  (beside this file: the Schedules screen)
import schedpreview  # noqa: E402  (beside this file: the Schedules screen's preview and words box)
import schedact  # noqa: E402  (beside this file: acting on a job from the Schedules screen)
import schedtemplates  # noqa: E402  (beside this file: the Schedules screen's templates)
import wakes  # noqa: E402  (beside this file: what wakes the system)
import plans  # noqa: E402  (beside this file: every subscription, the related change)
import calendar_feed  # noqa: E402  (beside this file: the business's own calendar)
import sources  # noqa: E402
import calls  # noqa: E402  (beside this file: a founders' call as events)  (beside this file: the accounts' usage and the projects' releases)
import transcripts  # noqa: E402  (beside this file: a session's live transcript)
import connection_feed  # noqa: E402  (beside this file: a business's connections)
import documents as documents_mod  # noqa: E402  (beside this file: every company document in one index)
import mailstore as mailbox_mod  # noqa: E402  (beside this file: what the mail keeper did in each mailbox, and Undo)
import attention  # noqa: E402  (beside this file: when a session notifies, its card and its purpose line)
import outbound  # noqa: E402  (beside this file: the founders' notices out to Slack or Discord)
import otelspans  # noqa: E402  (beside this file: the log as OpenTelemetry spans, the related change)
import learning  # noqa: E402  (beside this file: VECTOR learns the owner's answers before it answers for him)
import wheels  # noqa: E402  (beside this file: the wheel, a ghost's terminal taken by an owner)
import deskrequests  # noqa: E402  (beside this file: an owner starts or stops VECTOR's desk from the app)
import keeping  # noqa: E402  (beside this file: the card keeper's verdicts, parked cards, the digest line)
import waitwords  # noqa: E402  (beside this file: what a card waits for and who moves it, in plain words)
import questions  # noqa: E402  (beside this file: the question a waiting card asks, the related change)
import links as links_mod  # noqa: E402  (beside this file: the link graph, the related change)


def _waits(kind: str, snapshot: dict) -> tuple:
    """(waits_for, mover) of a session for every screen, or (None, None):
    a closed one, one in Needs you (its card asks), or one that is not work."""
    lane = snapshot.get("lane")
    if kind not in attention.PURPOSE_KINDS or lane in (None, "done", "needs_you", "lead", "proposed"):
        if lane == "lead" or (lane in ("needs_you", "proposed") and snapshot.get("owner_level") is False):
            return waitwords.other({"kind": "proposal" if lane == "proposed" else "stuck"}, snapshot)
        return None, None
    if lane == "not_yet":
        return waitwords.not_yet(snapshot.get("plain"))
    return waitwords.live(snapshot, kind)
import pages  # noqa: E402  (beside this file: living pages and dashboards)
import sealed  # noqa: E402  (beside this file: a page shared outside, drawn once to plain HTML)
import lines  # noqa: E402  (beside this file: a line of work's people)
import linestatus  # noqa: E402  (beside this file: a line of work's Status)
import emoji as emoji_mod  # noqa: E402  (beside this file: a company's own emoji and packs)

MIGRATIONS = os.path.join(_HERE, "migrations")
SCHEMA = 1

# ------------------------------------------------------------------ limits

MAX_TOKEN_CHARS = 8192
MAX_HEADER_BYTES = 16384
MAX_HEADER_LINES = 50
MAX_APPEND_BYTES = 512 * 1024
# The tick's question of which ledger lines are held (POST /v1/held): only
# the ledgers' adapter, whose keys are immutable comment ids, and a tick's worth.
# And the tick markers (`wakes/tick/<run id>`, adapter `wakes`): the session
# store's run sends one after each tick's other events, and reads the newest
# it holds back as its cursor (docs/sessions.md, "The session store's run").
HELD_ADAPTERS = ("gh-ledger", "wakes")
MAX_HELD_KEYS = 2000
# An owners-only job's digest (docs/schedules.md, "Owners only"): its text
# at most MAX_SCHEDULE_DIGEST characters, the request at most this.
MAX_SCHEDULE_DIGEST = 65536
MAX_SCHEDULE_DIGEST_BYTES = 6 * MAX_SCHEDULE_DIGEST + 4096
# A batch of transcript lines from a run (docs/sessions.md, "Transcripts"):
# up to 200 lines, the broker's body limit on the grant's port plus the run
# it adds.
MAX_TRANSCRIPT_BODY_BYTES = 72 * 1024
MAX_WHEEL_OUT_BYTES = 80 * 1024   # a run's post of terminal output (base64), or its state
# Comments that steer (docs/sessions.md): what the tick sends in one call.
MAX_STEERS, MAX_STEER_TEXT, MAX_STEERS_BYTES = 20, 2000, 64 * 1024
_STEER_KEY_RE = re.compile(r"gh/[1-9][0-9]{0,18}/[1-9][0-9]{0,18}/[0-9a-f]{12}")
_LOGIN_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
MAX_BODY_BYTES = 1024
MAX_BATCH = 200
MAX_PAYLOAD_BYTES = 16 * 1024
MAX_DEPTH = 8
MAX_EVIDENCE = 10
MAX_STREAMS = 64
HEARTBEAT_SECONDS = 15.0
# The change streams (docs/sessions.md, "Change streams"): a page of events
# per wake, how far behind a resume may be before it is told to reload its
# snapshot instead of replaying, how many types a filter may name, how long
# a lab service's stream on the writers' port lasts before it comes back
# (its token is read again then), and how many it may hold at once.
LIVE_PAGE = 200
LIVE_REPLAY_MAX = 1000
LIVE_MAX_TYPES = 20
LIVE_WRITER_SECONDS = 3600
LIVE_WRITER_STREAMS = 8
_LIVE_TYPE_RE = re.compile(r"[a-z][a-z_]{0,30}\.(?:[a-z][a-z_]{0,30}|\*)")
# A long poll of the notices looks again at least this often even without
# a wake (a missed notification, a held notice whose hour came).
NOTICE_WAIT_RECHECK_SECONDS = 5.0
# The account broker is one source for every ghost's run: each working run holds an
# orders poll open through it, and a run at the wheel an input poll too.
WRITER_LIMITS = {"request_seconds": 30.0, "idle_seconds": 10.0, "max_connections": 96, "max_per_source": 80}
# Every reader arrives through Traefik, one address: the per-source bound is
# the overall one. Streams hold a connection each; the rest is for pages.
READER_LIMITS = {"request_seconds": 10.0, "idle_seconds": 5.0, "max_connections": MAX_STREAMS + 32, "max_per_source": MAX_STREAMS + 32}
HEALTH_LIMITS = {"request_seconds": 2.0, "idle_seconds": 2.0, "max_connections": 16, "max_per_source": 16}
# The service readers (the board's follower, the bridge): a few pods.
SERVICE_LIMITS = {"request_seconds": 10.0, "idle_seconds": 5.0, "max_connections": 32, "max_per_source": 16}
RESPONSE_SECONDS = 10.0
POOL_SIZE = 10
POOL_WAIT_SECONDS = 5.0
STATEMENT_TIMEOUT_MS = 15000
JWKS_SECONDS = 5.0
MAX_JWKS_BYTES = 65536
MAX_JWKS_KEYS = 16
MIN_RSA_BITS = 2048
DEFAULT_RETENTION = {"index_days": 730, "work_days": 730, "sensitive_days": 90, "transcript_days": transcripts.DEFAULT_DAYS}

ISSUER = "https://auth.bromigos.org/"
JWKS_URL = "https://auth.bromigos.org/.well-known/jwks.json"
READ_SCOPE = "lab:read"
# Slice 2b: notes, registering one's own sessions, their mailboxes, the
# device writer (a personal access token may carry it); proof editions (a
# person's act only, never a token).
SEND_SCOPE = "ghosts:send"
SHARE_SCOPE = "ghosts:share"
# A personal access token, checked through the account system's
# introspection (account.bromigos.org/api/tokens/introspect), never offline.
INTROSPECT_URL = "https://account.bromigos.org/api/tokens/introspect"
INTROSPECT_SECONDS = 5.0
INTROSPECT_CACHE_SECONDS = 60
INTROSPECT_NEGATIVE_SECONDS = 10
MAX_INTROSPECT_ENTRIES = 2000
# What a token of the account system may never carry here, whatever it says:
# answering and sharing are a person's acts (platform identity/shared/scopes.ts).
PAT_NEVER = ("ghosts:answer", "ghosts:share")

# ------------------------------------------------------------------ shapes

_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_WRITER_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32,256}")
_BEARER_WRITER_RE = re.compile(r"[Bb]earer ([A-Za-z0-9_-]{32,256})")
_BEARER_JWT_RE = re.compile(r"[Bb]earer ([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)")
_BEARER_PAT_RE = re.compile(r"[Bb]earer (bmg_pat_[A-Za-z0-9]{20,80})")
_B64URL_RE = re.compile(r"[A-Za-z0-9_-]*")
_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_URL_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?(/[A-Za-z0-9._~/%#?=&+:@!$'()*,;-]{0,500})?")
_OPEN_RE = re.compile(r"(?:https://[!-~]{1,500})|(?:[a-z][a-z0-9+.-]{1,20}:[!-~]{1,300})")
_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,30}")
_SUB_RE = re.compile(r"[!-~]{1,128}")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_REQUEST_LINE_RE = re.compile(r"([A-Z]{1,10}) (/[!-~]{0,1000}) HTTP/1\.[01]")
_HEADER_RE = re.compile(r"([!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}):[ \t]*([ -~\t]*)")
_SHORT_RE = re.compile(r"GS-([1-9][0-9]{0,15})")
_SES_RE = re.compile(r"ses_[0-9a-hjkmnp-tv-z]{26}")
_CARD_KEY_RE = re.compile(r"request:req_[0-9a-hjkmnp-tv-z]{26}|stop:ses_[0-9a-hjkmnp-tv-z]{26}:[1-9][0-9]{0,15}")
_KIND_RE = re.compile(r"[a-z_]{1,20}\.[a-z_]{1,30}")
_REPO_REF_RE = re.compile(r"([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,9})")
_PLANE_REF_RE = re.compile(r"plane:([A-Z0-9]{1,12}-[1-9][0-9]{0,9})")
_LEAD_REF_RE = re.compile(r"lead:([0-9a-f]{32}|[!-~]{1,255})")
_BRODEC_REF_RE = re.compile(r"brodec:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")

# Credential-shaped strings, redacted before anything is kept. The shapes
# the control repository's sanitiser knows (scripts/agentlib/sanitizer.py),
# copied as the lead copies them: this image carries nothing else of it.
_SECRETS = (
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{30,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "[REDACTED_AWS_KEY_ID]"),
    (re.compile(r"xox[abpsr]-[A-Za-z0-9-]{10,}"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,2000}\.eyJ[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{10,2000}"), "[REDACTED_JWT]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"(?i)((?:[A-Za-z0-9]{1,40}[_-]){0,6}(?:token|oauth|secret|api[_-]?key|password|passwd)(?:[_-](?:key|token|value))?[\"']?\s*[=:]\s*[\"']?)"
                r"[^\s\"']{8,}"), r"\1[REDACTED]"),
)


def redact(text: str) -> str:
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


# What each shape is called when a person is told they pasted one.
_SECRET_WORDS = {"[REDACTED_GITHUB_TOKEN]": "a GitHub token", "[REDACTED_ANTHROPIC_KEY]": "an Anthropic key", "[REDACTED_API_KEY]": "an API key",
                 "[REDACTED_AWS_KEY_ID]": "an AWS key", "[REDACTED_SLACK_TOKEN]": "a Slack token", "[REDACTED_JWT]": "a signed token (JWT)",
                 "[REDACTED_PRIVATE_KEY]": "a private key"}


def secrets_in(text) -> list:
    """The credential shapes `redact` takes out of these words, each named
    once in plain words, in the order redact meets them; [] for none."""
    if not isinstance(text, str):
        return []
    found = []
    for pattern, replacement in _SECRETS:
        if pattern.search(text):
            found.append(_SECRET_WORDS.get(replacement, "a password or token"))
            text = pattern.sub(replacement, text)
    return list(dict.fromkeys(found))


def rotate_words(found: list) -> str:
    """What a person who pasted a credential is told, in the answer and on a
    notice card: it was taken out of what is kept, but it left their hands."""
    return (f"Your message held {', '.join(found)}. It was taken out before the message was kept, but it was sent: "
            "rotate it now.")


# ------------------------------------------------------------- the vocabulary

SLICE1_TYPES = (
    "session.opened", "ref.added", "intake.received", "intake.outcome", "ticket.filed", "attempt.started", "attempt.cancelled", "attempt.finished",
    "state.changed", "review.verdict", "contract.recorded", "decision.recorded", "receipt.published", "pr.opened", "pr.merged", "pr.closed",
    "correction",
)
# Slice 2a (docs/sessions.md, "Ghosts" and "Requests").
SLICE2A_TYPES = (
    "ghost.assigned", "request.opened", "request.revised", "request.answered", "request.expired", "request.withdrawn", "ghost.report",
    # The lead's word on a ghost's question it does not decide (docs/sessions.md, "The lead answers"): no basis on record, or a person's.
    "request.noted",
    # The ticket a ghost was given, sent once per run before its model starts (docs/sessions.md, "The ticket a ghost was given").
    "ticket.given",
)
# Slice 2b (docs/sessions.md, "Your own sessions", "Messages", "Proof editions").
SLICE2B_TYPES = (
    "session.registered", "endpoint.changed", "message.sent", "message.state", "artifact.recorded", "edition.sealed", "edition.revoked",
    "edition.published",
)
# The job catalog (docs/sessions.md, "Schedules and the calendar"): the tick
# publishes each company's scheduled jobs into each job's standing session.
CATALOG_TYPES = overview.SCHEDULE_TYPES
# The tracker (docs/sessions.md, "The tracker"): the tick publishes what each
# project of the company's tracker holds, metadata only, into the project's
# standing session.
TRACKER_TYPES = tracker.TYPES
# The business's own calendar (docs/sessions.md, "The business's calendar"):
# the tick publishes the events of the calendars a business marked shareable
# (time, title, call or meeting) into its standing calendar session.
CALENDAR_TYPES = calendar_feed.TYPES
# The owner's feedback and direction (docs/sessions.md, "Feedback" and
# "Direction"): written by the store from the people's routes, with the words
# on their own rows, never in an event.
OWNER_TYPES = ("feedback.given", "direction.given", "choice.made", "choice.outcome")
# The model accounts' usage and what each project shipped (docs/sessions.md,
# "Accounts and releases"), each from its own adapter into its own standing session.
SOURCE_TYPES = sources.TYPES
# A business's connections (docs/sessions.md, "Connections"): the account
# broker's catalogue, into the company's standing session `connections:lab`.
CONNECTION_TYPES = connection_feed.TYPES
# What a founder connected, changed or disconnected, from the connections
# receiver (sessions/connect.py), into the same standing session.
CHANGE_TYPES = connection_feed.CHANGE_TYPES
# Every company document in one index (docs/sessions.md, "Documents"): the
# account broker's documents reporter, into the company's `documents:lab`.
DOCUMENT_TYPES = documents_mod.TYPES
# What the lead's mail keeper did in a mailbox (mailstore.py), from the broker, into `mail:<account>`.
MAIL_TYPES = mailbox_mod.TYPES
# A founders' call (docs/sessions.md, "Where work came from"): what was said
# in it and where each ask stands, and the pages made in it (calls.py).
CALL_TYPES = calls.TYPES
# The wheel (docs/sessions.md, "The wheel"): every take, hold, hand-back and
# expiry, written by the store from its own routes.
WHEEL_TYPES = ("wheel.requested", "wheel.held", "wheel.returned", "wheel.finished", "wheel.expired")
# The card keeper's verdicts (docs/sessions.md, "The card keeper"): the
# Keeper ledger's lines, each in its card's session or `keeper:cards`.
KEEPER_TYPES = keeping.TYPES
# A person tagged by an agent (docs/sessions.md, "Tags"): who tagged whom,
# on what, and why in one line. Metadata only; the notice maker tells that
# person, in the apps and (outbound.py) in the company's Slack or Discord.
TAG_TYPES = ("tag.made",)
TAG_ON = ("ticket", "page", "call", "research", "goal", "next_step", "session")
_TAG_REF_RE = re.compile(r"[A-Za-z0-9._#/:-]{1,80}")
# Pages (docs/pages.md): each version made and each broker reading that
# changed, written by the store from the pages' routes, metadata only.
PAGE_TYPES = pages.TYPES
# Lines of work (docs/sessions.md, "Lines of work"): each change to a line's people, written by the store.
LINE_TYPES = ("line.member",)
# Messages in a channel (docs/sessions.md, "Messages in a channel"): an answer
# to a founder's message and a post nobody asked for, written by the store
# from their routes into the line's session; their words stay on their rows.
CHANNEL_TYPES = ("direction.answered", "line.posted", "line.reacted")
# A company's own emoji (docs/sessions.md, "Custom emoji"): added, removed, a pack installed; never an image.
EMOJI_TYPES = emoji_mod.TYPES
# The company's goals (docs/sessions.md, "Goals"): the objectives of its goals.md, sent by the tick into `goals:company`.
GOAL_TYPES = ("goals.synced",)
EVENT_TYPES = (SLICE1_TYPES + SLICE2A_TYPES + SLICE2B_TYPES + CATALOG_TYPES + OWNER_TYPES + TRACKER_TYPES + CALENDAR_TYPES + SOURCE_TYPES
               + CONNECTION_TYPES + CHANGE_TYPES + WHEEL_TYPES + CALL_TYPES + KEEPER_TYPES + PAGE_TYPES + TAG_TYPES + LINE_TYPES + CHANNEL_TYPES + EMOJI_TYPES
               + GOAL_TYPES + DOCUMENT_TYPES + MAIL_TYPES)
# Written by the store itself, never by a writer: messages and editions are
# made through their own routes, and the store logs what happened.
STORE_TYPES = ("session.opened", "request.answered", "request.expired", "request.noted", "endpoint.changed", "message.sent", "message.state", "edition.sealed",
               "edition.revoked", "edition.published") + OWNER_TYPES + WHEEL_TYPES + PAGE_TYPES + LINE_TYPES + CHANNEL_TYPES + EMOJI_TYPES
_SLICE1_WRITABLE = tuple(t for t in SLICE1_TYPES if t not in STORE_TYPES)
# A request's category. The reserved ones are the owner's alone: the store
# forces `eligible` to the owner and refuses any option of kind `choose`, so
# no answer to one can approve it. The owner does those acts on the surfaces
# that already sign them.
RESERVED = ("money", "arming", "funds", "legal", "secret", "send_as_person")
CATEGORIES = ("direction", "clarify", "priority", "design") + RESERVED
OPTION_KINDS = ("choose", "decline", "alternative", "owner_does_it")
SURFACES = ("phone", "watch", "desktop", "tui", "cli", "board")   # `board`: the Lab board, acting for its signed-in owner
GHOST_ASSIGNED_BY = ("pin", "role", "registry", "rotation",
                     # The ladder's hand-off to a writer of another model family: a new ghost takes the session (docs/ghosts.md).
                     "handoff")
SEATS = ("gate", "second")
OWNER_ONLY = {"roles": ["owner"], "subs": []}
MAX_REQUEST_SECONDS = 7 * 86400
PRESENCE_SECONDS = 120
NOTICE_DAYS = 30
CLOCK_SECONDS = 30
NOTICE_POLL_SECONDS = 2.0
MAX_WAIT_SECONDS = 25
# Messages (slice 2b): per unordered pair of parties, at most 8 an hour and
# 20 a day, at most 6 in one thread, at most 3 hops down a reply chain;
# a note lives at most a day. Over a cap a message is held until the owner
# releases or drops it.
PAIR_HOUR_CAP, PAIR_DAY_CAP, THREAD_CAP, MAX_HOP = 8, 20, 6, 3
MAX_MESSAGE_SECONDS, DEFAULT_MESSAGE_SECONDS = 86400, 3600
# A person's note to a fleet ghost may wait for the work's next run
# (docs/sessions.md, "A note to a running ghost"): kept up to a week.
MAX_WAITING_NOTE_SECONDS = 7 * 86400
# A run that called the store through its grant this recently is working now.
GHOST_LIVE_SECONDS = 600
_RUN_RE = re.compile(r"[0-9]{1,15}\.[0-9]{1,4}")
MAILBOX_ACCEPT = ("off", "preview", "on")
SENDER_KINDS = ("ghost", "vector", "person")
MESSAGE_STATES = ("queued", "delivered", "read", "answered", "held", "expired", "stale_pane", "refused", "declined", "withdrawn")
ENGINES = ("claude", "codex")
ENDPOINT_ADAPTERS = ("herdr", "claude", "codex", "brodecd")
# Proof editions (slice 2b).
MAX_EDITION_ITEMS = 20
MAX_EDITION_AUDIENCE = 20
MAX_EDITION_SECONDS = 90 * 86400
MAX_PUBLISH_SECONDS = 30 * 86400
MAX_DEVICE_BATCH = 50
LOCK_TEXT = "A shift needs you"
RESOLUTION_DOMAIN = b"org.bromigos.sessions.resolution:v1\n"
ANSWER_SCOPE = "ghosts:answer"
SESSION_KINDS = ("fleet_task", "schedule", "review", "machine_job", "interactive", "assistant", "tracker", "calendar", "accounts", "release",
                 "connections", "call", "keeper", "pages", "wakes", "line", "emoji", "goals", "events", "documents", "mail")
ORIGINS = ("owner", "lead", "plane", "schedule", "machine", "interactive", "vector", "tracker", "calendar", "accounts", "release", "connections", "call",
           "keeper", "pages", "wakes", "line", "emoji", "goals", "events", "documents", "mail")
# Where work came from (docs/sessions.md, "Where work came from"): a founders'
# call and the line of its record, `meeting/<date>/L0123` (migration 024).
ORIGIN_REF_RE = re.compile(r"meeting/(20[0-9]{2}-[0-9]{2}-[0-9]{2})/L[0-9]{4,6}")
CALL_DATE_RE = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])")
ACTOR_KINDS = ("person", "ghost", "planner", "lead", "vector", "system")
CLASSES = ("index", "work", "sensitive")
EVIDENCE_KINDS = ("url", "ledger", "artifact")
CAPABILITY_STATES = ("available", "elsewhere", "unavailable", "not_enabled")
# `control`: queue, steer and stop (where the session is controlled).
CAPABILITIES = ("events", "transcript", "diff", "receipt", "terminal", "screen", "control", "message", "steer")
ATTEMPT_MODES = ("new", "fix", "restart", "review", "schedule", "interactive", "job")
PROVIDERS = ("github", "plane", "linear", "lead", "brodec", "herdr", "claude", "codex", "matrix")

# What a writer may append. The tenant is never the writer's to choose
# beyond its configured list; the anchors and kinds bound which sessions it
# can open; the adapters, which idempotency keys it can use.
PROFILES = {
    "relay": {
        "adapters": ("gh-ledger", "gh-run", "gh-pr", "feed", "catalog", "tracker", "calendar", "accounts", "release", "connections", "call", "keeper", "wakes",
                     "goals", "events", "documents", "mail"),
        "anchors": ("lead", "plane", "github", "schedule", "tracker", "calendar", "accounts", "release", "connections", "call", "keeper", "wakes", "goals", "events",
                    "documents", "mail"),
        "kinds": ("fleet_task", "schedule", "review", "tracker", "calendar", "accounts", "release", "connections", "call", "keeper", "wakes", "goals", "events",
                  "documents", "mail"),
        # Slice 2b: the files a run stored, from its receipt's Media section.
        # The job catalog: each job's record, from the control repository's
        # schedules/ and the status feed (adapter `catalog`, anchor
        # `schedule:<id>`, and nothing else there).
        # The tracker: each project's index, from the account broker's
        # `/v1/plane/index` (adapter `tracker`, anchor `tracker:<kind>/<PROJECT>`,
        # and nothing else there).
        # The business's calendar: the shareable calendars' events, from the
        # account broker's `/v1/google/calendar` (adapter `calendar`, anchor
        # `calendar:google`, and nothing else there).
        # The accounts' usage (adapter `accounts`, anchor `accounts:<engine>`)
        # and the projects' releases (adapter `release`, anchor `release:<n>`),
        # each only there. The broker's own catalogue of the business's
        # connections (adapter `connections`, anchor `connections:lab`, and
        # nothing else there): the broker sends it itself, not the tick.
        # The card keeper's verdicts (adapter `keeper`): in a card's own
        # session, or a tracker card's in `keeper:cards`, and only there.
        # The event bus (docs/events.md): what happened at an outside
        # source, from the broker's relay follower (adapter `events`, anchor
        # `events:<source>`, and nothing else there). Every company
        # document (docs/sessions.md, "Documents"): each Google account's
        # recently changed files, from the broker's documents reporter
        # (adapter `documents`, anchor `documents:lab`, and nothing else there).
        "types": (_SLICE1_WRITABLE + ("ghost.assigned", "artifact.recorded") + CATALOG_TYPES + TRACKER_TYPES + CALENDAR_TYPES + SOURCE_TYPES + GOAL_TYPES
                  + CONNECTION_TYPES + CALL_TYPES + KEEPER_TYPES + DOCUMENT_TYPES + MAIL_TYPES),
    },
    "lead": {
        "adapters": ("lead",),
        "anchors": ("lead", "assistant"),
        "kinds": ("fleet_task", "assistant"),
        # The lead may ask the owner which reading of a `split` intake.
        "types": _SLICE1_WRITABLE + ("request.opened",) + TAG_TYPES,
    },
    # A ghost in a lane, through the account broker's session grant: its
    # own session only (the anchor the broker sets), and only these. A
    # scheduled job's ghost (the shift doctor) writes to its schedule's
    # session, anchored on the schedule's issue in the control repository.
    "ghost": {
        "adapters": ("ghost",),
        "anchors": ("lead", "plane", "github"),
        "kinds": ("fleet_task", "schedule"),
        "types": ("request.opened", "request.revised", "request.withdrawn", "ghost.report", "ticket.given") + TAG_TYPES,
    },
    # The BRODEC bridge relays the owner's answers (POST /v1/relay/answer)
    # and appends nothing.
    "bridge": {"adapters": (), "anchors": (), "kinds": (), "types": ()},
    # Slice 2b: a person's own device (brodecd, the Claude Code and Codex
    # hooks, `bromigos ghosts register`), with that person's token on the
    # people's port (POST /v1/t/{t}/own/append). Never a writer token: this
    # profile has no token file. The first account to open an anchor owns it.
    "device": {
        "adapters": ("brodecd", "interactive"),
        "anchors": ("brodec", "claude", "codex"),
        "kinds": ("machine_job", "interactive"),
        "types": ("session.registered", "state.changed", "attempt.started", "attempt.cancelled", "attempt.finished", "ref.added", "pr.opened"),
    },
    # Slice 2b: the edition publisher (a CronJob): reads what to copy off the
    # lab and what to remove, and says when it did. Appends nothing.
    "publisher": {"adapters": (), "anchors": (), "kinds": (), "types": ()},
    # The connections receiver (sessions/connect.py, token `writer_connect`):
    # what a founder connected, changed or disconnected, into the company's
    # `connections:lab` session, and nothing else anywhere.
    "connect": {"adapters": ("connect",), "anchors": ("connections",), "kinds": ("connections",), "types": CHANGE_TYPES},
}
# Profiles a writer token may have (the device profile is a person's).
WRITER_PROFILES = ("relay", "lead", "ghost", "bridge", "publisher", "connect")
# The service readers' profiles (port 8094): what each may read.
READER_PROFILES = ("board", "bridge")
# How often an adapter's writer reports when all is well (the tick, every
# ten minutes, sends its feed and its ledgers' events again each time): a
# source not heard from in this long is stale. None: it reports only when
# something happens (the lead, when the owner speaks).
STALE_AFTER_SECONDS = {"feed": 1800, "gh-ledger": 1800, "catalog": 1800, "tracker": 1800, "calendar": 1800, "accounts": 1800, "connections": connection_feed.STALE_SECONDS, "connect": None, "release": None, "keeper": None, "call": None, "wakes": 1800, "events": None, "documents": documents_mod.STALE_SECONDS, "mail": None, "gh-run": None, "gh-pr": None, "lead": None, "ghost": None, "brodecd": None,
                       "interactive": None, "goals": None}
SOURCE_KEYS = {
    # A ledger comment is one key; a second event from the same comment (the
    # issue it joins to a session) gets a short suffix.
    # A stored file of a run (slice 2b): `…/media/<n>`.
    "gh-ledger": re.compile(r"[1-9][0-9]{0,9}/[1-9][0-9]{0,19}(?:/[a-z]{1,10}(?:/[0-9]{1,3})?)?"),
    "gh-run": re.compile(r"run/[1-9][0-9]{0,19}/[a-z0-9][a-z0-9._-]{0,40}"),
    "gh-pr": re.compile(r"pr/[1-9][0-9]{0,18}/[1-9][0-9]{0,9}/(?:opened|merged|closed)"),
    "feed": re.compile(r"state/ses_[0-9a-hjkmnp-tv-z]{26}/[0-9a-f]{64}"),
    "lead": re.compile(r"intake/[!-~]{1,255}|outcome/[0-9a-f]{32}|ask/[0-9a-f]{32}"),
    # The account broker's session grant: the run, its attempt, and the key
    # the ghost gave (docs/sessions.md, "The ghost writer").
    "ghost": re.compile(r"run/[1-9][0-9]{0,19}\.[1-9][0-9]{0,3}/[a-z0-9][a-z0-9._-]{0,63}"),
    # A person's device (slice 2b): a brodecd job's events, and an
    # interactive session's (the engine, the machine and the engine's own
    # session uuid, which is the anchor's). Each key names its own session.
    "brodecd": re.compile(r"job/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/[a-z0-9][a-z0-9._-]{0,40}"),
    # The job catalog: the job and the SHA-256 of what the tick says of it,
    # or `removed`.
    "catalog": overview.KEY_RE,
    # The tracker: the project, the entry and the SHA-256 of its record.
    "tracker": tracker.KEY_RE,
    # The business's calendar: one pass's word.
    "calendar": re.compile(r"calendar/google/[0-9A-Z-]{1,40}"),
    # The company's goals: their words' fingerprint and the day (agentlib/goalsfeed.py).
    "goals": re.compile(r"goals/[0-9a-f]{24}/20[0-9]{6}"),
    # The accounts' usage and the projects' releases (sources.py).
    "accounts": sources.USAGE_KEY_RE,
    "release": sources.RELEASE_KEY_RE,
    # A founders' call: the call, the item or page, and the SHA-256 of what it says (calls.py).
    "call": calls.KEY_RE,
    # A business's connections: the broker's pass, a UTC time.
    "connections": connection_feed.KEY_RE,
    # The card keeper: the card, the run that wrote its line, the line's SHA-256.
    "keeper": keeping.SOURCE_KEY_RE,
    # The receiver: the connection and a random key a change.
    "connect": connection_feed.CHANGE_KEY_RE,
    # What wakes the system (sessions/wakes.py).
    "wakes": sources.WAKE_KEY_RE,
    # The event bus: the source and its delivery, and an act's record (docs/events.md).
    "events": sources.EVENTS_KEY_RE,
    # Every company document: one account's pass and its page (documents.py).
    "documents": documents_mod.KEY_RE,
    # What the mail keeper did in a mailbox: a pass, an act, a founder's own move (mailstore.py).
    "mail": mailbox_mod.KEY_RE,
    "interactive": re.compile(r"(?:claude|codex)/[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                              r"/[a-z0-9][a-z0-9._-]{0,40}"),
}

# Each event type's payload: an allowlist of keys and what each may hold.
#   ("line", n)  one line of text, at most n characters, cleaned
#   ("text", n)  text with line breaks, at most n characters, cleaned
#   ("int",)     a whole number;  ("bool",)  true or false
#   ("url",)     an https address
#   ("counts",)  an object of short keys to whole numbers or short words
#   ("time",)    an RFC 3339 time in UTC
#   ("one", words) one of these words
#   ("object", {key: spec})       an object with at most these keys
#   ("list", n, {key: spec})      at most n such objects
# A value may always be null. Nothing else enters: no issue bodies, no
# transcripts, nothing from a production system (docs/sessions.md).
_L = lambda n: ("line", n)  # noqa: E731
_X = lambda n: ("text", n)  # noqa: E731
_I, _B, _U, _C, _T = ("int",), ("bool",), ("url",), ("counts",), ("time",)
#   ("date",)               a calendar date, YYYY-MM-DD
#   ("lines", n, m)         at most n distinct lines of at most m characters
_D = ("date",)
#   ("words", n, allowed)  at most n distinct words of `allowed`
#   ("subs", n)            at most n distinct account ids
# Who moves next (the shift's groups on every screen). `quota`: held until
# an account's usage window resets, a timed wait and never a failure.
NEXT_ACTORS = ("owner", "ghost", "reviewer", "planner", "schedule", "quota", "nobody")
# What a waiting session waits for, and the kinds of choice a person is
# offered (agentlib/feed.py `plain_words`): every surface draws the same buttons.
WAITING_ON = ("free_slot", "reviewer", "account_reset", "owner", "ghost", "schedule", "other")
# Why a ticket waits (state.changed `held`): the classes of the tick's "Ready tickets" line
# (scripts/agentlib/held.py CLASSES, the same words), and who has it now.
HELD_CLASSES = ("working", "stuck", "has-pr", "blocked", "parked", "split", "needs-split", "size", "needs-file", "for-builder", "paused", "untrusted",
                "ledger", "queued-slots", "queued-tick", "queued-account", "queued-read", "review", "checks", "merging", "unexplained", "other")
HELD_WHO = ("ghost", "reviewer", "vector", "founder", "builder", "system", "nobody")
# Where a card stands between "worked on" and "fully done" (state.changed
# `flow_step`; the status feed's, agentlib/feed.py FLOW_STEPS; the related change).
FLOW_STEPS = ("review", "merge", "pin", "roll", "publish", "check", "live")
CHOICE_KINDS = ("retry", "retry_narrow", "handoff", "drop", "accept", "decline", "run_again", "pause_job", "resume_job", "answer", "stop", "pause",
                "resume", "edit_job", "duplicate_job", "remove_job", "add_job")
# The choices the decide route carries today (the tick acts on them); the rest
# have routes of their own or come with triage and the job catalog.
CHOICE_ROUTE_KINDS = ("retry", "retry_narrow", "handoff", "drop", "accept", "decline", "run_again", "pause_job", "resume_job")
SESSION_CHOICE_KINDS = ("retry", "retry_narrow", "handoff", "drop")    # POST /v1/t/{t}/sessions/{id}/decide
ITEM_CHOICE_KINDS = ("accept", "decline")                               # POST /v1/t/{t}/intake/{ref}/decide
ORDER_KINDS = ("stop", "pause", "resume")                               # POST /v1/t/{t}/sessions/{id}/orders
JOB_CHOICE_KINDS = ("run_again", "pause_job", "resume_job")             # POST /v1/t/{t}/schedules/{id}/run and /pause
# The receipt (scripts/agentlib/receipt.py): the agent's parts and the
# system's own verification, as records, never the rendered text.
_RECEIPT = {
    "delivered": _X(2000), "why": _X(2000), "check_it_yourself": _X(800), "release": _L(20), "outcome": _L(40),
    "verification": ("list", 24, {"key": _L(40), "outcome": ("one", ("passed", "failed")), "words": _L(300), "detail": _X(1000)}),
    "not_verified": ("list", 12, {"what": _L(400), "why": _L(400), "by": ("one", ("system", "agent"))}),
    "found_not_fixed": ("list", 10, {"what": _L(400)}),
    "tried_and_rejected": ("list", 10, {"what": _L(400)}),
    "decisions": ("list", 10, {"what": _L(400), "why": _L(400), "undo": _L(400)}),
    "measurement": ("object", {"state": _L(20), "metric": _L(200)}),
}
_FLEET = {"repo": _L(100), "repo_id": _I, "issue": _I, "pr": _I, "run_id": _I, "url": _U, "sha": _L(64), "ledger": _L(20)}
# A code-carrying step's diff in brief (the related change, "A step's diff"): files and counts only, the
# hunks are read by GET /v1/t/{t}/sessions/{sid}/diffs/{seq}.
DIFF_STATUSES = ("added", "removed", "modified", "renamed", "copied")
_DIFF_SUMMARY = ("object", {"totals": ("object", {"files": _I, "added": _I, "removed": _I}), "truncated": _B,
                            "files": ("list", 50, {"path": _L(300), "status": ("one", DIFF_STATUSES), "added": _I, "removed": _I})})
PAYLOADS = {
    "session.opened": {"kind": _L(20), "title": _L(120), "origin": _L(20), "anchor": _L(200)},
    "ref.added": {"provider": _L(20), "native_kind": _L(20), "native_id": _L(200), "display": _L(200), "url": _U, "confidence": _L(10)},
    "intake.received": {"intake_id": _L(64), "ref": _L(255), "channel": _L(40), "provenance": _L(40), "received_at": _L(40), "quote": _X(500)},
    "intake.outcome": {"intake_id": _L(64), "outcome": _L(20), "request_id": _L(64), "line": _X(600), "repo": _L(100), "kind": _L(40),
                       "agreement": _L(10)},
    "ticket.filed": {**_FLEET, "source": _L(20), "request_id": _L(64), "intake_id": _L(64), "item": _L(64), "project": _L(64), "ref": _L(40),
                     "outcome": _L(20), "rule": _L(60), "title": _L(120),
                     # A ticket a ghost filed (docs/tickets.md, "Tickets from the
                     # ghosts"), on the session it was filed from: who filed it
                     # (the ghost's id and role, the seat for a reviewer), its
                     # kind and its depth in a chain of ghost-filed tickets.
                     "ghost": _L(41), "role": _L(40), "seat": _L(20), "kind": _L(40), "depth": _I, "where": _L(20)},
    "attempt.started": {**_FLEET, "number": _I, "mode": _L(20), "account": _L(40), "epoch": _L(20), "task": _L(64), "workflow": _L(40), "kind": _L(20),
                        # Which model family writes the run: `gpt` (Codex on the lab gateway), absent for Claude.
                        "family": ("one", ("claude", "gpt")),
                        # Who writes it, in names (docs/sessions.md, "Which model"): the family, the model's
                        # display name, the harness, the plan or account by its display name (never an id or a
                        # token) and, when the engine recorded one, why it was chosen.
                        "writer": ("object", {"family": ("one", ("claude", "gpt", "lab")), "model": _L(60), "harness": _L(40), "plan": _L(60),
                                              "why": _L(20)})},
    "attempt.cancelled": {**_FLEET, "reason": _L(200), "epoch": _L(20), "workflow": _L(40)},
    "attempt.finished": {**_FLEET, "outcome": _L(40), "summary": _X(1000), "duration_seconds": _I, "turns": _I, "workflow": _L(40),
                         "diff_summary": _DIFF_SUMMARY},
    "state.changed": {**_FLEET, "lane": _L(40), "phrase": _L(200), "attempt": _I, "next_actor": ("one", NEXT_ACTORS), "until": _T, "origin": _L(20),
                      "plane_url": _U,
                      # For people (docs/ticket-style.md): one everyday sentence,
                      # what it waits for, and the choices when a person must decide.
                      "plain": _L(160), "waiting_on": ("one", WAITING_ON),
                      "ask": ("object", {"question": _L(120), "choices": ("list", 6, {"id": _L(24), "label": _L(40), "does": _L(160),
                                                                                       "kind": ("one", CHOICE_KINDS)}),
                                         # The writer's pick among the choices, with why (the card's "My pick").
                                         "pick": ("object", {"choice": _L(24), "why": _L(200)})}),
                      # Triage (docs/lead.md): false when what needs a person
                      # is the coordinator's, not the owner's; null: the owner's.
                      "owner_level": _B,
                      # Whose lane triage put the ticket in (docs/lead.md, "Triage"):
                      # `owner` is never the lead's to answer (docs/sessions.md, "Learning").
                      "triage_lane": ("one", ("owner", "coordinator", "lead", "queued")),
                      # Why it waits, in the classes of the tick's "Ready tickets" line (docs/sessions.md, "Why it waits"):
                      # the class, its words and who has it now.
                      "held": ("object", {"class": ("one", HELD_CLASSES), "words": _L(120), "who": ("one", HELD_WHO)}),
                      # Where it stands between worked on and fully done (docs/status-feed.md, `flow`): the review, the merge,
                      # then, merged, the lab pin, the roll-out, the publish, the Done-when check, and live.
                      "flow_step": ("one", FLOW_STEPS)},
    "review.verdict": {**_FLEET, "diff_summary": _DIFF_SUMMARY, "reviewer": _L(80), "round": _I, "model": _L(60), "note": _X(1000), "verdict": _L(40), "risk": _L(20), "base": _L(64), "engine": _L(20), "error": _L(40), "coverage": _C,
                       "reasons": _X(2000), "ghost": _L(41),
                       # The reasons as readable points (docs/ticket-style.md); `reasons` stays the reviewer's own words.
                       "points": ("list", 12, {"status": ("one", ("fixed", "still_open", "new", "passed")), "severity": ("one", ("blocking", "should", "nit")),
                                               "plain": _L(240), "where": _L(120), "detail": _X(1000),
                                               # How often it would bite and how bad, 1 to 10 each (agentlib/verdict.py
                                               # `findings`): for ordering and the findings table, never a verdict.
                                               "how_often": _I, "how_bad": _I})},
    "contract.recorded": {**_FLEET, "kind": _L(20), "task": _L(64), "done_means": _X(1000), "text": _X(4000)},
    "decision.recorded": {**_FLEET, "what": _L(400), "why": _L(400), "undo": _L(400), "text": _X(4000), "count": _I},
    "receipt.published": {**_FLEET, **_RECEIPT},
    "pr.opened": {**_FLEET, "display": _L(200), "title": _L(200), "branch": _L(120), "diff_summary": _DIFF_SUMMARY},
    "pr.merged": {**_FLEET, "display": _L(200), "title": _L(200), "branch": _L(120)},
    "pr.closed": {**_FLEET, "display": _L(200), "title": _L(200), "branch": _L(120)},
    "correction": {"why": _L(300), "reason": _L(300), "field": _L(40), "value": _X(1000)},
    # Slice 2a. A ghost on the session (no `seat`, kept for life) or on a
    # review seat (`seat`; never the session's).
    "ghost.assigned": {**_FLEET, "id": _L(41), "roster": _L(40), "assigned_by": ("one", GHOST_ASSIGNED_BY), "identity_version": _L(40),
                       "seat": ("one", SEATS),
                       # A hand-off (`assigned_by: handoff`): the ghost it was handed from.
                       "from": _L(41)},
    "request.opened": {**_FLEET, "request_id": _L(30), "short_id": _L(20), "version": _I},
    "request.revised": {**_FLEET, "request_id": _L(30), "short_id": _L(20), "version": _I},
    "request.withdrawn": {**_FLEET, "request_id": _L(30), "short_id": _L(20), "why": _L(200)},
    "request.answered": {"request_id": _L(30), "short_id": _L(20), "version": _I, "choice": _L(24), "option_kind": ("one", OPTION_KINDS),
                         "note": _L(300), "via": _L(20), "resolution": ("object", {}), "sig": _L(200), "evidence": ("object", {})},
    "request.expired": {"request_id": _L(30), "short_id": _L(20), "version": _I},
    "request.noted": {"request_id": _L(30), "short_id": _L(20), "version": _I, "note": ("one", ("no_basis", "for_a_person")), "why": _L(300),
                      "retry": ("one", ("files",)), "grounds": _I, "rules": _I},
    # The text itself is kept on the `ticket_text` row only: the event has the run, the size and the hash.
    "ticket.given": {"run_id": _I, "title": _L(500), "text": _X(31000), "contract": _X(4000), "chars": _I, "sha256": _L(64)},
    "ghost.report": {**_FLEET, "text": _X(1000), "refs": ("list", 10, {"kind": _L(20), "ref": _L(200)})},
    # Slice 2b. A person's coding session on a pane: the store fills in the
    # endpoint's generation.
    "session.registered": {"engine": ("one", ENGINES), "engine_session": _L(36),
                           "endpoint": ("object", {"adapter": ("one", ENDPOINT_ADAPTERS), "machine_id": _L(64), "pane_id": _L(64), "generation": _I})},
    "endpoint.changed": {"state": _L(20), "generation": _I, "machine_id": _L(64), "pane_id": _L(64), "by_session": _L(30)},
    # A message's metadata only: its text is on the message (class
    # sensitive), shown to members through the messages route, never in an
    # event (service readers and viewers read events).
    "message.sent": {"message_id": _L(30), "number": _I, "kind": _L(10), "from_session": _L(30), "from_short": _L(20),
                     "from_actor": ("object", {"kind": _L(20), "id": _L(128)}), "to_session": _L(30), "hop": _I, "thread_root": _L(30),
                     "reply_to": _L(30), "refs": ("list", 10, {"kind": _L(20), "ref": _L(200)}), "expires_at": _T, "state": _L(20),
                     "reason": _L(40), "bound_generation": _I},
    "message.state": {"message_id": _L(30), "state": _L(20), "reason": _L(40), "by": _L(20)},
    "artifact.recorded": {**_FLEET, "artifact_id": _L(30), "bucket": _L(63), "key": _L(300), "name": _L(80), "kind": _L(20), "bytes": _I,
                          "sha256": _L(64), "state": ("one", ("before", "after", "other")), "caption": _L(120)},
    "edition.sealed": {"edition_id": _L(30), "number": _I, "items": _I, "sealed_sha256": _L(64), "expires_at": _T},
    "edition.revoked": {"edition_id": _L(30), "number": _I},
    "edition.published": {"edition_id": _L(30), "number": _I, "expires_at": _T},
}
# The job catalog: a job's record, whole each time. Metadata only: never the
# job's prompt, never a digest's text, never anything a run read or wrote.
_SCHEDULE = {
    "id": _L(63), "title": _L(120), "when": _L(60), "timezone": _L(64), "kind": ("one", overview.KINDS), "ghost_role": _L(40), "ghost": _L(41),
    "tools": ("words", 4, overview.TOOLS), "may_file": _I, "auto_start": _B, "visibility": ("one", overview.VISIBILITY), "file_to": _L(100),
    "model_tier": ("one", overview.TIERS), "model": _L(60), "enabled": _B, "next_run": _T, "window_hours": _I,
    "last_run": ("object", {"at": _T, "result": ("one", overview.RESULTS), "words": _L(200), "url": _U, "digest_url": _U, "tickets": _I,
                            # The Schedules screen (docs/sessions.md): what started the run, which
                            # model wrote it, how long it took, the step that failed.
                            "started_by": ("one", schedboard.STARTED_BY), "model": _L(60), "duration_s": _I, "failed_step": _L(80),
                            "choice_id": _L(30),
                            # The tick's one late run of a missed slot (docs/schedules.md, "When a job is due").
                            "late": _B,
                            # `wrote`: which model wrote the run's digest (docs/schedules.md, "Claude, in order").
                            "wrote": ("one", ("claude", "gateway", "local")),
                            # Whose a failed run is (docs/lead.md, "The owner's lane"): the system's
                            # while it runs again, the coordinator's once it keeps failing.
                            "for": ("one", ("system", "coordinator")), "failures": _I,
                            # The job's own screen (docs/sessions.md, "Schedules"): what the run filed, by
                            # name, and the plan or account it ran on, by its display name.
                            "filed": ("list", 10, {"title": _L(160), "url": _U, "kind": ("one", ("ticket", "tracker_item", "page", "digest")),
                                                   "state": _L(20)}),
                            "plan": _L(60)}),
    # The page the job keeps (schedules `page: true`, its title from pages/<job>.json).
    "page": _B, "page_title": _L(120),
    # The Schedules screen: the job's one-line purpose, its group, whether a run
    # with unchanged inputs is skipped, the lane it runs on, why a due job is
    # held (the tick's fixed words), and the template it was made from.
    "purpose": _L(120), "category": ("one", schedboard.CATEGORIES), "skip_unchanged": _B, "quiet_hours": _I, "runner": _L(60), "note": _L(200),
    "template": _L(63),
    # Who may see the job and its digests (docs/schedules.md, "Owners only"):
    # `owners` keeps its session, runs and digests to the company's owners.
    "audience": ("one", ("members", "owners")),
    # An owners-only job's page session (docs/pages.md, "A job's own page"):
    # its own issue's anchor, `github:<repository number>#<issue>`, which the
    # catalog marks the owners' with the job's own (overview.check_payload).
    "page_session": _L(40),
    # How many days its digests are kept in the store before they are removed
    # (docs/schedules.md, "Kept only so long"); its issues hold a stub.
    "keep_days": _I,
    # An automation that runs on something other than a clock (`kind:
    # automation`, no `when`): what sets it off, whether it is on, how often it fired.
    "trigger": ("object", {"kind": _L(40), "words": _L(120)}), "state": ("one", ("on", "off", "waiting", "unknown")), "fired_24h": _I,
    "failed_24h": _I, "last_fired": _T,
    # A rota job's projects (the project keeper): each one's health as code
    # computed it, numbers and states only, never a title or a person's text.
    "projects": ("list", 40, {
        "project": _L(100), "status": _L(20), "overall": ("one", ("healthy", "attention", "unknown")), "ci": ("one", ("green", "red", "none", "running")),
        "open_bugs": _I, "untriaged_bugs": _I, "days_since_release": _I, "unreleased_commits": _I, "docs_gaps": _I, "checked_at": _T,
        "checks": ("object", {name: ("one", ("ok", "attention", "unknown")) for name in ("ci_green", "bugs_triaged", "deps_current", "docs_match", "release_cadence")}),
    }),
}
PAYLOADS["schedule.registered"] = dict(_SCHEDULE)
PAYLOADS["schedule.changed"] = dict(_SCHEDULE)
PAYLOADS["schedule.removed"] = {"id": _L(63)}
PAYLOADS["tag.made"] = {"whom": ("object", {"kind": ("one", ("person", "owners", "ghost")), "id": _L(128)}),
                        "on": ("object", {"kind": ("one", TAG_ON), "ref": _L(80), "title": _L(120), "url": _U}), "why": _L(200),
                        # A ghost's run, as the account broker adds it to every grant's event.
                        "run_id": _I}
# Never the comment or the text: they are on the feedback and direction rows.
PAYLOADS["feedback.given"] = {"feedback_id": _L(30), "target_kind": ("one", ("session", "schedule", "ghost")), "target": _L(64),
                              "rating": ("one", ("up", "down")), "has_comment": _B, "surface": _L(20)}
PAYLOADS["direction.given"] = {"direction_id": _L(30), "surface": _L(20), "voice": _B,
                               # Where it goes (docs/sessions.md, "Messages in a channel"); never its words or links.
                               "target": ("object", {"kind": ("one", ("line", "company", "goal")), "ref": _L(64)}), "to": _L(48)}
PAYLOADS["direction.answered"] = {"direction_id": _L(30), "by_kind": ("one", ("vector", "ghost")), "did_kind": ("one", ("ticket", "page", "steer", "answer"))}
PAYLOADS["line.posted"] = {"post_id": _L(30), "author_kind": ("one", ("vector", "ghost", "job")), "attachments": _I}
PAYLOADS["emoji.changed"] = {"name": _L(32), "action": ("one", ("added", "removed", "installed")), "pack": _L(40), "count": _I}
PAYLOADS["goals.synced"] = {"quarter": _L(10), "status": ("one", ("draft", "approved")),
                            "objectives": ("list", 40, {"id": _L(8), "north_star": _L(8), "text": _L(300), "check": _L(300)})}
PAYLOADS["line.reacted"] = {"item_kind": ("one", ("message", "post", "answer", "thread")), "item_id": _L(120),
                            "by_kind": ("one", ("person", "vector", "ghost", "job")), "emoji": _L(40), "on": _B}
# Pages (docs/pages.md): each version and each changed reading, never a
# widget, a number or a page's words beyond its title.
_PAGE_VERSION = {"page_id": _L(30), "name": _L(60), "title": _L(120), "version": _I, "sha256": _L(64), "previous_sha256": _L(64),
                 "state": ("one", pages.STATES), "home_kind": ("one", ("call", "session", "company")), "home_ref": _L(64), "call": _L(10),
                 "by_kind": ("one", ("person", "vector", "ghost")), "widgets": _I, "audience": ("one", pages.AUDIENCES), "pinned": _B}
PAYLOADS["page.made"] = dict(_PAGE_VERSION)
PAYLOADS["page.updated"] = dict(_PAGE_VERSION)
PAYLOADS["page.group"] = {"group_id": _L(30), "name": _L(60), "title": _L(120), "kind": ("one", pages.GROUP_KINDS), "pinned": _B,
                          "action": ("one", ("saved", "added", "removed")), "added": _I, "page_id": _L(30)}
PAYLOADS["page.item"] = {"page_id": _L(30), "identity": _L(80), "position": _I, "owner_kind": ("one", pages.OWNER_KINDS), "owner": _L(80),
                         "action": ("one", ("assigned", "handed", "opened")), "by_kind": ("one", ("person", "vector", "ghost")), "direction_id": _L(30)}
PAYLOADS["page.shown"] = {"page_id": _L(30), "number": _I, "version": _I, "occasion": ("one", pages.SHOWN_OCCASIONS), "call_date": _D, "bytes": _I,
                          "capped": _I}
PAYLOADS["page.comment"] = {"page_id": _L(30), "number": _I, "parent": _I, "widget": _L(40), "action": ("one", ("made", "resolved", "opened")),
                            "by_kind": ("one", ("person", "vector", "ghost")), "to_vector": _B, "direction_id": _L(30)}
PAYLOADS["page.life"] = {"page_id": _L(30), "action": ("one", ("deleted", "restored", "review", "rights", "unseen")), "until": _L(30),
                         "edit": ("one", pages.RIGHT_ROLES), "delete": ("one", pages.RIGHT_ROLES), "audience": ("one", pages.RIGHT_ROLES),
                         "ghosts": ("one", ("open", "closed")), "why": _L(200)}
PAYLOADS["page.share"] = {"page_id": _L(30), "share_id": _L(30), "action": ("one", ("shared", "kept", "revoked", "lapsed", "removed")), "lapses_at": _L(30),
                          "kind": ("one", ("company", "line", "person", "outside")), "people": _I}
PAYLOADS["line.member"] = {"line": _L(64), "action": ("one", lines.ACTIONS), "person": _L(30), "role": ("one", ("lead", "member")),
                           "audience": ("one", ("members", "owners")), "by_kind": ("one", ("person", "steward")), "change_id": _L(30), "undoes": _L(30),
                           "rule": _L(60)}
PAYLOADS["page.data"] = {"source": _L(60), "params_sha": _L(64), "state": ("one", pages.READING_STATES), "data_sha": _L(64), "as_of": _T}
# A person's choice on a card and what came of it (docs/sessions.md, "Choices"):
# the kind and the outcome's plain line, never the brief.
PAYLOADS["choice.made"] = {"choice_id": _L(30), "choice": ("one", CHOICE_KINDS), "surface": _L(20), "ref": _L(24), "schedule_id": _L(64), "live": _B}
PAYLOADS["choice.outcome"] = {"choice_id": _L(30), "state": ("one", ("done", "refused")), "line": _L(200), "url": _U}
# The wheel: who and when come from the event's actor and time; counts, never a key.
PAYLOADS["wheel.requested"] = {"epoch": _I, "surface": _L(20)}
PAYLOADS["wheel.held"] = {"epoch": _I}
PAYLOADS["wheel.returned"] = PAYLOADS["wheel.finished"] = PAYLOADS["wheel.expired"] = {
    "epoch": _I, "reason": _L(40), "mode": ("one", ("ghost", "finish")), "minutes": _I, "input_frames": _I, "watchers": _I, "changed": _B}
# The tracker: metadata only. Never a description, a comment or anyone's
# address; a person is their display name, a ghost its roster id. One
# exception, for the owner's card (docs/sessions.md, "Cards"): `card`, the
# person-facing words of a ticket the system itself filed, read back from its
# own Tracker ledger (what it is, why it is his, what was checked).
_WHO = {"kind": ("one", tracker.ASSIGNEE_KINDS), "ghost": _L(41), "name": _L(80)}
_TRACKER = {"tracker": ("one", tracker.KINDS), "project": _L(12), "pass": _L(40)}
PAYLOADS["tracker.item"] = {
    **_TRACKER, "item": _L(64), "ref": _L(40), "title": _L(120), "state": _L(60), "group": ("one", tracker.GROUPS),
    "priority": ("one", tracker.PRIORITIES), "assignees": ("list", 10, _WHO), "due": _D, "start": _D, "cycle": _L(64), "modules": ("lines", 5, 64),
    "labels": ("lines", 10, 50), "intake": ("one", tracker.INTAKE), "link_only": _B, "handed": _B,
    "mirror_of": ("object", {"tracker": _L(20), "ref": _L(40), "url": _U}), "url": _U,
    "card": ("object", {"what": _L(200), "why_you": _L(300), "checked": _L(300)}),
}
PAYLOADS["tracker.cycle"] = {**_TRACKER, "cycle": _L(64), "name": _L(80), "start": _D, "end": _D, "total": _I, "done": _I}
PAYLOADS["tracker.module"] = {**_TRACKER, "module": _L(64), "name": _L(80), "status": _L(20), "start": _D, "target": _D, "total": _I, "done": _I,
                              "lead": ("object", _WHO)}
# `removed` is the store's: what the pass did not name, written by the store.
# The business's calendar: time, title and kind only. Never an attendee, a
# description, a link or a private event (the broker sends none).
PAYLOADS["connections.synced"] = connection_feed.PAYLOAD
PAYLOADS["connection.changed"] = connection_feed.CHANGE_PAYLOAD
PAYLOADS["documents.synced"] = documents_mod.PAYLOAD
PAYLOADS.update(mailbox_mod.PAYLOADS)
PAYLOADS["calendar.synced"] = {"pass": _L(40), "timezone": _L(64), "events": ("list", calendar_feed.MAX_EVENTS, {
    "id": _L(200), "start": _T, "end": _T, "all_day": _B, "title": _L(120), "kind": ("one", calendar_feed.KINDS)})}
PAYLOADS["tracker.synced"] = {**_TRACKER, "complete": _B, "items": _I, "cycles": _I, "modules": _I, "timezone": _L(64),
                              "removed": ("list", tracker.MAX_REMOVED, {"what": ("one", ("item", "cycle", "module")), "id": _L(64)})}
# The model accounts' usage (sources.py): one account's latest reading, as the
# status feed has it from the Accounts ledger. `used_pct` is the binding
# window's used share in whole percent (above 100 past a window's cap);
# `until`, a resting account's return.
# The card keeper's verdict (keeping.py): one line of the Keeper ledger.
PAYLOADS["keeper.verdict"] = {**_FLEET, "card": _L(120), "source": ("one", ("github", "plane")), "verdict": ("one", keeping.VERDICTS),
                              "by": ("one", keeping.BY), "evidence": _L(120), "lane": ("one", keeping.LANES), "line": _L(300), "title": _L(120),
                              "run": _I, "decision": ("one", ("accept", "decline")), "who": _L(40)}
# What the coordinator's lane waits on (keeping.py `waiting`): each ticket
# read this tick with the first thing it waits on, and what the tick handed
# back to the ghosts or closed by itself.
PAYLOADS["keeper.waiting"] = {"date": _L(10), "items": ("list", 60, {"ref": _L(20), "kind": ("one", keeping.WAITS_KINDS), "line": _L(200), "since": _T}),
                              "readied": ("list", 40, {"ref": _L(20)}), "closed": ("list", 40, {"ref": _L(20)})}
# A day's allowance the system reached (keeping.py `NOTICE`, the related change): the founders' channel hears it as an alert.
PAYLOADS["keeper.notice"] = {"kind": ("one", keeping.NOTICE_KINDS), "date": _L(10), "line": _L(160)}
# Which sessions the tick's feed carried (keeping.py `carried`).
PAYLOADS["keeper.carried"] = {"at": _T, "complete": _B, "sessions": ("list", keeping.MAX_CARRIED, {"id": _L(40)})}
PAYLOADS["account.usage"] = {"engine": ("one", sources.USAGE_ENGINES), "account": _L(20), "label": _L(40), "state": ("one", sources.STATES),
                             "until": _T, "used_pct": _I, "window": _L(40), "resets_at": _T, "as_of": _T,
                             # How much of the window went to scheduled jobs and to coding (estimates).
                             "scheduled_pct": _I, "coding_pct": _I,
                             # The five-hour window coding fills, with its own reading's time.
                             "five_hour_pct": _I, "five_hour_resets_at": _T, "five_hour_as_of": _T,
                             # The plan's tier by name; Copilot's month in credits (`used` of
                             # `limit`, the gateway's estimate); the lab's models' load now.
                             "plan": _L(60), "used": _I, "limit": _I, "load_pct": _I}
# What a project shipped (sources.py): a published release or a deploy run,
# and the pull requests it carried (by merge commit), never their text.
PAYLOADS["release.published"] = {"repo": _L(100), "repo_id": _I, "kind": ("one", ("release", "deploy")), "id": _L(64), "name": _L(120),
                                 "url": _U, "at": _T, "sha": _L(64), "previous": _L(100), "prerelease": _B, "where": _L(120),
                                 "workflow": _L(100), "complete": _B, "commits": _I,
                                 "prs": ("list", sources.MAX_PRS, {"pr": _I})}
# A founders' call (calls.py): an item said in it and where it stands, and a
# page made in it with its version. Never the call's words or a page's content.
PAYLOADS[calls.ITEM_TYPE] = {"identity": _L(80), "type": ("one", calls.ITEM_TYPES), "title": _L(120), "owner": _L(80), "due": _L(60),
                             "outward": _B, "state": ("one", calls.STATES), "ref": _L(120), "url": _U, "rule": _L(60)}
PAYLOADS[calls.PAGE_MADE] = PAYLOADS[calls.PAGE_UPDATED] = {"name": _L(80), "title": _L(120), "key": _L(200), "version": _I, "sha256": _L(64),
                                                            "previous_sha256": _L(64), "kind": _L(20), "url": _U, "page_id": _L(30)}
# What wakes the system (sessions/wakes.py): a trigger's definition, as the
# engine has it (agentlib/wakes.py), and one firing only the tick can see.
PAYLOADS["wake.defined"] = {"trigger": _L(40), "name": _L(80), "listens_for": _L(240), "starts": _L(240), "where": _L(200),
                            "counted_by": ("one", sources.COUNTED_BY), "jobs": ("lines", 20, 63)}
PAYLOADS["wake.fired"] = {"trigger": _L(40), "at": _T, "by": _L(20), "run_id": _I, "ref": _L(140)}
# One tick's fleet reading (docs/sessions.md, "The fleet"): whether it went
# through, its ready tickets and starts, the work slots, and its runs on each
# runner set with the set's size where the shift doctor read it. Counts only.
PAYLOADS[sources.FLEET_TICK] = {"run_id": _I, "at": _T, "ok": _B, "act": ("one", sources.FLEET_ACTS), "started": _I, "ready": _I,
                                "slots": ("object", {"in_use": _I, "capacity": _I}),
                                "runners": ("list", sources.MAX_FLEET_RUNNERS, {"set": ("one", sources.FLEET_SETS), "label": _L(80), "running": _I,
                                                                                "queued": _I, "max": _I, "max_as_of": _T})}
# The event bus (docs/events.md): the identity of one thing that happened at
# an outside source, never what the source said. `facts` are the few short
# fields the registry allows for the source; `refs` the other subjects the
# same delivery touched.
PAYLOADS[sources.EVENT_TYPE] = {"source": _L(31), "type": _L(48), "subject": _L(120), "delivery": _L(128), "at": _T,
                                "facts": ("list", sources.MAX_EVENT_FACTS, {"name": _L(30), "value": _L(120)}),
                                "refs": ("lines", sources.MAX_EVENT_REFS, 120)}
# What the broker's router did for an event (docs/events.md, "Subscribers"):
# the act, the alert's own delivery and subject, and the few facts a screen
# links by: the ticket (`repo#n` or a tracker ref), the tick's outcome and
# rule, the event that caused it (an incident's close), the policy's name or
# the sender's domain (`about`, an allowlisted fact), the repository, and the
# minutes an escalation waited; for a direct act, its verb, result and reason.
# Never what the source said.
PAYLOADS[sources.ACTED_TYPE] = {"source": _L(31), "delivery": _L(128), "subject": _L(120), "act": ("one", sources.ACTS), "at": _T, "ref": _L(120),
                                "outcome": ("one", ("started", "proposed", "never")), "rule": _L(60), "cause": _L(128), "about": _L(120),
                                "repo": _L(100), "after": _I,
                                # A direct act (broker/directacts.py): its verb, what came of it and why.
                                "verb": ("one", ("rollback_revision", "restart_service", "run_job", "run_scheduler_job", "snooze_alert")),
                                "result": ("one", ("done", "refused", "failed", "skipped")), "reason": _L(120)}
FEEDBACK_TARGETS =("session", "schedule", "ghost")
MAX_FEEDBACK_CHARS, MAX_DIRECTION_CHARS = 500, 2000
# A scheduled job's window of the owners' feedback (POST /v1/schedule/feedback):
# at most 30 days, 100 targets, 5 comments a target and 200 in all.
MAX_FEEDBACK_DAYS, MAX_FEEDBACK_TARGETS, MAX_FEEDBACK_TARGET_COMMENTS, MAX_FEEDBACK_COMMENTS = 30, 100, 5, 200
DIRECTION_DOMAIN = b"org.bromigos.sessions.direction:v1\n"
# An order's signed record (docs/sessions.md, "Orders"): its own domain, so
# a resolution's or a direction's signature never verifies as an order's.
ORDER_DOMAIN = b"org.bromigos.sessions.order:v1\n"
# A desk grant's context (docs/sessions.md, "VECTOR's desk in the app"): a
# grant and a resolution are never interchangeable under the store's key,
# since each is signed over its own fixed prefix and checked against it.
DESK_GRANT_DOMAIN = b"bromigos-desk-grant.v1\0"
DESK_GRANT_AUDIENCE = "desk-viewer"
DESK_GRANT_SECONDS = 300
DESK_GRANT_KINDS = ("view", "wheel")
# How long a member's ask for an order waits for an owner.
ORDER_ASK_SECONDS = 86400
# The tick's read of its ghosts' settled questions (docs/how-it-works.md, "A
# parked run"): a parked run's archive is kept 14 days, so a day more is enough.
SETTLED_DAYS = 15
SETTLED_MAX = 200
ORDER_LABELS = {"stop": "Stop it", "pause": "Pause it", "resume": "Resume it"}
# A job VECTOR drafted (the lead's `schedule` kind), on the request that asks
# the owner's yes: what the card shows. The lead's alone.
SCHEDULE_PREVIEW = ("object", {
    "action": ("one", ("add", "change", "pause", "resume", "run")), "company": _L(41), "id": _L(63), "title": _L(120), "when": _L(60),
    "cron": _L(60), "timezone": _L(64), "next_run": _T, "tools": ("words", 4, overview.TOOLS), "may_file": _I, "auto_start": _B,
    "model_tier": ("one", overview.TIERS), "ghost_role": _L(40), "because": ("one", ("asked", "feedback")),
    "pr": ("object", {"repo": _L(100), "number": _I, "url": _U}),
})
# A request's own fields, on request.opened and request.revised. `detail`
# is class sensitive: it is kept on the request (cleared after the tenant's
# sensitive_days) and never in the event, whose class is `work`.
REQUEST_FIELDS = {
    "category": ("one", CATEGORIES), "question": _L(200), "detail": _X(1000), "scope": _L(200),
    "cost": ("object", {"amount_minor": _I, "currency": _L(3)}), "audience": ("object", {"count": _I, "who": _L(200)}),
    "options": ("list", 5, {"id": _L(24), "label": _L(80), "effect": _L(200), "kind": ("one", OPTION_KINDS)}),
    "recommendation": _L(24), "why": _L(300), "eligible": ("object", {"roles": ("words", 2, ("owner", "member")), "subs": ("subs", 10)}),
    "expires_at": _T, "continue": _B, "schedule": SCHEDULE_PREVIEW,
    # The card (docs/sessions.md, "Cards"): what the asker checked, and why it
    # picks its recommendation. Plain words, shown beside the question.
    "checked": _L(300), "pick_why": _L(200),
    # What the card asks someone to look at (docs/sessions.md, "What to look at"): pictures, clips and pages, each with
    # the option it shows; drawn inside the card, above its choices.
    "look": ("list", 6, {"kind": ("one", ("picture", "clip", "page")), "key": _L(200), "page": _L(40), "caption": _L(120), "option": _L(24)}),
}
for _kind in ("request.opened", "request.revised"):
    PAYLOADS[_kind].update(REQUEST_FIELDS)
assert set(PAYLOADS) == set(EVENT_TYPES)


# -------------------------------------------------------------------- JSON

def _pairs(items):
    out = {}
    for key, value in items:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _no_constant(_name):
    raise ValueError("not a JSON number")


def _nests_deeper(raw: bytes, limit: int) -> bool:
    """Do the objects and lists in this JSON text nest deeper than `limit`?
    On the bytes, without a parser (the broker's check)."""
    depth, in_string, escaped = 0, False, False
    for byte in raw:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:
                escaped = True
            elif byte == 0x22:
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x7B, 0x5B):
            depth += 1
            if depth > limit:
                return True
        elif byte in (0x7D, 0x5D):
            depth -= 1
    return False


def json_object(raw: bytes, depth: int = MAX_DEPTH) -> dict:
    """One strict JSON object: no key twice, no NaN, nothing nested deeper
    than `depth`, every string writable as UTF-8."""
    if _nests_deeper(raw, depth):
        raise ValueError("too deep")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_no_constant)
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError, UnicodeError) as error:
        raise ValueError("not JSON") from error
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def dumps(value) -> bytes:
    """Compact ASCII JSON, with the characters the feed never carries raw
    written as escapes (every reader treats these strings as other people's
    words)."""
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False, default=_default)
    for character in "`<>&@":
        text = text.replace(character, f"\\u{ord(character):04x}")
    return text.encode("ascii")


def canonical(value) -> bytes:
    """The bytes a digest is taken of: sorted keys, compact, ASCII."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False, sort_keys=True, default=_default).encode("ascii")


def _default(value):
    if isinstance(value, datetime):
        return iso(value)
    raise TypeError(type(value).__name__)


def iso(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if not moment.microsecond else moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_time(value: str) -> datetime | None:
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_print_lock = threading.Lock()


def log_line(**fields) -> None:
    line = json.dumps({"time": _utc_now(), **fields}, separators=(",", ":"), sort_keys=True, default=str)
    with _print_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


# ------------------------------------------------------------ configuration

class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Tenant:
    slug: str
    id: str
    members: tuple
    retention: dict
    # How screens show the company: its name, and an index 0 to 7 into each
    # client's own company palette (its place in the configuration, unless
    # the chart sets one).
    name: str = ""
    color: int = 0
    # Each member's display names in the company's trackers (a sub to a
    # tuple of names), so "assigned to you" needs no address in any event.
    tracker_names: tuple = ()
    # How many of its own emoji the company keeps (`emoji_max`).
    emoji_max: int = emoji_mod.MAX_DEFAULT
    # Where the company's live view of VECTOR's desk answers (`desk_view`,
    # https://host): the app opens it with a desk grant (docs/sessions.md,
    # "VECTOR's desk in the app"). "" when the company has none.
    desk_view: str = ""

    def names_of(self, sub: str | None) -> tuple:
        return next((names for who, names in self.tracker_names if who == sub), ()) if sub else ()


@dataclass(frozen=True)
class Writer:
    name: str
    profile: str
    token_file: str
    tenants: tuple
    subs: tuple = ()


@dataclass(frozen=True)
class Reader:
    """A service reader on port 8094 (docs/sessions.md, "Service readers"):
    the Lab board (`board`) or the BRODEC bridge (`bridge`)."""
    name: str
    profile: str
    token_file: str
    tenants: tuple
    subs: tuple = ()


@dataclass(frozen=True)
class Config:
    tenants: dict
    writers: tuple
    issuer: str = ISSUER
    jwks_url: str = JWKS_URL
    scope: str = READ_SCOPE
    answer_scope: str = ANSWER_SCOPE
    leeway_seconds: int = 60
    jwks_ttl_seconds: int = 3600
    jwks_max_stale_seconds: int = 86400
    jwks_refetch_seconds: int = 30
    readers: tuple = ()
    # The ghosts a session may wear: the public identity index's ids
    # (agents ghosts/public-index.json). Anything else is `unknown_ghost`.
    ghost_ids: frozenset = frozenset()
    # The ed25519 key that signs resolutions (PEM, PKCS#8), and the public
    # key it replaced while a rotation lasts.
    resolution_key_file: str = ""
    resolution_previous_public_file: str = ""
    # Slice 2b.
    send_scope: str = SEND_SCOPE
    share_scope: str = SHARE_SCOPE
    # Personal access tokens through the account system's introspection;
    # no key file, no PATs (only Hydra access tokens, checked offline).
    introspect_url: str = INTROSPECT_URL
    introspect_key_file: str = ""
    # The agent-media bucket the store streams edition items from, with the
    # read-only user's keys; None, and items are unavailable (503).
    media: objstore.Bucket | None = None
    # Where published editions are served (the public R2 host); "", and
    # publishing is not enabled.
    publish_base: str = ""
    # Where a message sent out to Slack or Discord links to (the board's or
    # BRODEC's address, docs/sessions.md "Out to Slack or Discord"); "", and
    # links are the bare routes.
    notify_link_base: str = ""
    # The Schedules screen's words box: a model asked only when the rules in
    # code cannot read the words (an OpenAI-shaped endpoint, the lab's
    # gateway); None, and the box asks the person instead.
    parse_model: object = None
    # The lab's trace store's collector (otelspans.py, the related change): the log
    # sent as OpenTelemetry spans, no content; "", and nothing is sent.
    traces_endpoint: str = ""


def parse_config(text: str) -> Config:
    """The configuration file: one strict JSON object, unknown keys refused.

        {"tenants": {"<slug>": {"members": [{"sub": "...", "role": "owner"}],
                                "retention": {"index_days": 730, ...}}},
         "writers": {"<name>": {"profile": "relay" | "lead",
                                "token_file": "/writers/<file>",
                                "tenants": ["<slug>", ...]}}}
    """
    try:
        data = json_object(text.encode("utf-8"))
    except ValueError as error:
        raise ConfigError("the configuration is not one JSON object") from error
    known = {"tenants", "writers", "issuer", "jwks_url", "scope", "answer_scope", "leeway_seconds", "jwks_ttl_seconds", "jwks_max_stale_seconds",
             "jwks_refetch_seconds", "readers", "ghost_ids", "resolution_key_file", "resolution_previous_public_file", "send_scope", "share_scope",
             "introspect", "media", "publish", "parse_model", "notify", "traces"}
    extra = sorted(set(data) - known)
    if extra:
        raise ConfigError(f"unknown key(s) in the configuration: {', '.join(extra)}")
    raw = data.get("tenants")
    if not isinstance(raw, dict) or not raw:
        raise ConfigError("`tenants` must name at least one tenant")
    tenants = {}
    for slug, entry in raw.items():
        if not isinstance(slug, str) or not _NAME_RE.fullmatch(slug):
            raise ConfigError("a tenant's slug has an unexpected shape")
        if not isinstance(entry, dict) or set(entry) - {"members", "retention", "name", "color", "emoji_max", "desk_view"}:
            raise ConfigError(f"`tenants.{slug}` may have `members`, `retention`, `name`, `color`, `emoji_max` and `desk_view` only")
        desk_view = entry.get("desk_view", "")
        if desk_view != "" and (not isinstance(desk_view, str) or not re.fullmatch(r"https://[a-z0-9]([a-z0-9.-]{0,198}[a-z0-9])?(:[0-9]{1,5})?", desk_view)):
            raise ConfigError(f"`tenants.{slug}.desk_view` is https://host[:port], nothing after it")
        name = entry.get("name", slug)
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .&'-]{0,39}", name):
            raise ConfigError(f"`tenants.{slug}.name` is a short plain name")
        color = entry.get("color", len(tenants) % 8)
        if isinstance(color, bool) or not isinstance(color, int) or not 0 <= color <= 7:
            raise ConfigError(f"`tenants.{slug}.color` is a whole number from 0 to 7")
        members, names = [], []
        for member in entry.get("members", []):
            if (not isinstance(member, dict) or not {"sub", "role"} <= set(member) or set(member) - {"sub", "role", "tracker_names"}
                    or not isinstance(member["sub"], str) or not _SUB_RE.fullmatch(member["sub"]) or member["role"] not in ("owner", "member", "viewer")):
                raise ConfigError(f"a member of `{slug}` is not {{sub, role: owner|member|viewer, tracker_names?}}")
            members.append((member["sub"], member["role"]))
            said = member.get("tracker_names", [])
            if (not isinstance(said, list) or len(said) > 5 or len(set(map(str, said))) != len(said)
                    or not all(isinstance(n, str) and re.fullmatch(r"[^\x00-\x1f\x7f]{1,80}", n) and n.strip() == n for n in said)):
                raise ConfigError(f"`tracker_names` of a member of `{slug}` is a list of at most 5 display names")
            if said:
                names.append((member["sub"], tuple(said)))
        if len({sub for sub, _ in members}) != len(members):
            raise ConfigError(f"`{slug}` names a member twice")
        retention = dict(DEFAULT_RETENTION)
        for key, value in (entry.get("retention") or {}).items():
            # `pages_days` (none by default): a page nobody opened in that many days is deleted as a tombstone (docs/pages.md, "When nobody looks").
            if key not in (*DEFAULT_RETENTION, "pages_days") or isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 3650:
                raise ConfigError(f"`tenants.{slug}.retention` takes index_days, work_days, sensitive_days, transcript_days, pages_days: 1 to 3650")
            retention[key] = value
        # How many of its own emoji a company keeps (docs/sessions.md, "Custom emoji").
        emoji_max = entry.get("emoji_max", emoji_mod.MAX_DEFAULT)
        if isinstance(emoji_max, bool) or not isinstance(emoji_max, int) or not 1 <= emoji_max <= 5000:
            raise ConfigError(f"`tenants.{slug}.emoji_max` is a whole number from 1 to 5000")
        tenants[slug] = Tenant(slug, ids.tenant_id(slug), tuple(members), retention, name, color, tuple(names), emoji_max, desk_view)
    writers = []
    raw = data.get("writers")
    if not isinstance(raw, dict):
        raise ConfigError("`writers` must be a mapping of name to writer")
    def path_of(value, where: str) -> str:
        if not isinstance(value, str) or not value.startswith("/") or "\x00" in value or len(value) > 500:
            raise ConfigError(f"`{where}` must be an absolute path")
        return value

    def tenants_of(value, where: str) -> tuple:
        if not isinstance(value, list) or not value or not all(isinstance(n, str) and n in tenants for n in value) or len(set(value)) != len(value):
            raise ConfigError(f"`{where}` must list configured tenants")
        return tuple(value)

    def subs_of(value, names: tuple, where: str) -> tuple:
        members = {sub for slug in names for sub, _role in tenants[slug].members}
        if not isinstance(value, list) or not value or not all(isinstance(v, str) and v in members for v in value) or len(set(value)) != len(value):
            raise ConfigError(f"`{where}` must list members of its tenants")
        return tuple(value)

    for name, entry in raw.items():
        if not isinstance(name, str) or not _WRITER_RE.fullmatch(name):
            raise ConfigError("a writer's name has an unexpected shape")
        bridge = isinstance(entry, dict) and entry.get("profile") == "bridge"
        bound_lead = isinstance(entry, dict) and entry.get("profile") == "lead" and "subs" in entry
        if not isinstance(entry, dict) or set(entry) != ({"profile", "token_file", "tenants", "subs"} if bridge or bound_lead else {"profile", "token_file", "tenants"}):
            raise ConfigError(f"`writers.{name}` has exactly: profile, token_file, tenants (and subs, for a bridge or owner-bound lead)")
        if entry["profile"] not in WRITER_PROFILES:
            raise ConfigError(f"`writers.{name}.profile` is one of: {', '.join(WRITER_PROFILES)}")
        path = path_of(entry["token_file"], f"writers.{name}.token_file")
        names = tenants_of(entry["tenants"], f"writers.{name}.tenants")
        if entry["profile"] == "lead" and len(names) != 1:
            raise ConfigError(f"`writers.{name}`: a lead writes for exactly one tenant")
        subs = subs_of(entry["subs"], names, f"writers.{name}.subs") if bridge or bound_lead else ()
        if bound_lead and (len(subs) != 1 or (subs[0], "owner") not in tenants[names[0]].members):
            raise ConfigError(f"`writers.{name}.subs`: coordination names exactly one owner of its tenant")
        writers.append(Writer(name, entry["profile"], path, names, subs))
    readers = []
    raw = data.get("readers", {})
    if not isinstance(raw, dict):
        raise ConfigError("`readers` must be a mapping of name to service reader")
    for name, entry in raw.items():
        if not isinstance(name, str) or not _WRITER_RE.fullmatch(name):
            raise ConfigError("a reader's name has an unexpected shape")
        if not isinstance(entry, dict) or entry.get("profile") not in READER_PROFILES:
            raise ConfigError(f"`readers.{name}.profile` is one of: {', '.join(READER_PROFILES)}")
        bridge = entry["profile"] == "bridge"
        if set(entry) != ({"profile", "token_file", "tenants", "subs"} if bridge else {"profile", "token_file", "tenants"}):
            raise ConfigError(f"`readers.{name}` has exactly: profile, token_file, tenants (and subs, for a bridge)")
        names = tenants_of(entry["tenants"], f"readers.{name}.tenants")
        readers.append(Reader(name, entry["profile"], path_of(entry["token_file"], f"readers.{name}.token_file"), names,
                              subs_of(entry["subs"], names, f"readers.{name}.subs") if bridge else ()))
    files = {w.token_file for w in writers} | {r.token_file for r in readers}
    if len(files) != len(writers) + len(readers):
        raise ConfigError("every writer and reader has a token file of its own")
    ghost_ids = data.get("ghost_ids", [])
    if not isinstance(ghost_ids, list) or len(ghost_ids) > 500 or not all(isinstance(g, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,40}", g) for g in ghost_ids):
        raise ConfigError("`ghost_ids` must be a list of ghost ids (the public identity index)")
    settings = {}
    for key, low, high in (("leeway_seconds", 0, 300), ("jwks_ttl_seconds", 60, 86400), ("jwks_max_stale_seconds", 0, 86400),
                           ("jwks_refetch_seconds", 5, 3600)):
        if key in data:
            value = data[key]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ConfigError(f"`{key}` must be a whole number from {low} to {high}")
            settings[key] = value
    for key in ("issuer", "jwks_url"):
        if key in data:
            if not isinstance(data[key], str) or not data[key].startswith("https://") or len(data[key]) > 300:
                raise ConfigError(f"`{key}` must be an https address")
            settings[key] = data[key]
    for key in ("scope", "answer_scope", "send_scope", "share_scope"):
        if key in data:
            if not isinstance(data[key], str) or not re.fullmatch(r"[a-z][a-z0-9:._-]{0,60}", data[key]):
                raise ConfigError(f"`{key}` has an unexpected shape")
            settings[key] = data[key]
    for key in ("resolution_key_file", "resolution_previous_public_file"):
        if key in data:
            settings[key] = path_of(data[key], key)
    if "introspect" in data:
        raw = data["introspect"]
        if not isinstance(raw, dict) or set(raw) - {"url", "key_file"} or "key_file" not in raw:
            raise ConfigError("`introspect` has `key_file` (and `url`)")
        if "url" in raw:
            if not isinstance(raw["url"], str) or not raw["url"].startswith("https://") or len(raw["url"]) > 300:
                raise ConfigError("`introspect.url` must be an https address")
            settings["introspect_url"] = raw["url"]
        settings["introspect_key_file"] = path_of(raw["key_file"], "introspect.key_file")
    if "media" in data:
        raw = data["media"]
        if not isinstance(raw, dict) or set(raw) != {"endpoint", "bucket", "region", "access_key_file", "secret_key_file"}:
            raise ConfigError("`media` has exactly: endpoint, bucket, region, access_key_file, secret_key_file")
        if not isinstance(raw["endpoint"], str) or not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?", raw["endpoint"]):
            raise ConfigError("`media.endpoint` is http(s)://host[:port]")
        if not isinstance(raw["bucket"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", raw["bucket"]):
            raise ConfigError("`media.bucket` is a bucket name")
        if not isinstance(raw["region"], str) or not re.fullmatch(r"[a-z0-9-]{1,40}", raw["region"]):
            raise ConfigError("`media.region` is a region name")
        settings["media"] = objstore.Bucket(raw["endpoint"], raw["bucket"], raw["region"], path_of(raw["access_key_file"], "media.access_key_file"),
                                            path_of(raw["secret_key_file"], "media.secret_key_file"))
    if "publish" in data:
        raw = data["publish"]
        if (not isinstance(raw, dict) or set(raw) != {"public_base"} or not isinstance(raw["public_base"], str)
                or not re.fullmatch(r"https://[A-Za-z0-9.-]{1,200}(/[A-Za-z0-9._~-]{1,60}){0,3}", raw["public_base"])):
            raise ConfigError("`publish` has exactly `public_base`, an https address with no trailing slash")
        settings["publish_base"] = raw["public_base"]
    if "notify" in data:
        raw = data["notify"]
        if (not isinstance(raw, dict) or set(raw) != {"link_base"} or not isinstance(raw["link_base"], str)
                or not re.fullmatch(r"https://[A-Za-z0-9.-]{1,200}(/[A-Za-z0-9._~-]{1,60}){0,3}(/#)?", raw["link_base"])):
            raise ConfigError("`notify` has exactly `link_base`, an https address with no trailing slash, or ending /# for a page "
                              "that routes by its hash (the Lab board's)")
        settings["notify_link_base"] = raw["link_base"]
    if "parse_model" in data:
        raw = data["parse_model"]
        if (not isinstance(raw, dict) or set(raw) != {"url", "model", "key_file"} or not isinstance(raw["url"], str)
                or not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]{0,120})?", raw["url"])
                or not isinstance(raw["model"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}", raw["model"])):
            raise ConfigError("`parse_model` has exactly: url (the chat completions address), model, key_file")
        settings["parse_model"] = schedpreview.ModelSettings(raw["url"], raw["model"], path_of(raw["key_file"], "parse_model.key_file"))
    if "traces" in data:
        # The lab's trace store's collector (otelspans.py): the log as spans, no content.
        raw = data["traces"]
        if (not isinstance(raw, dict) or set(raw) != {"endpoint"} or not isinstance(raw["endpoint"], str)
                or not re.fullmatch(r"https?://[a-z0-9.-]{1,200}(:[0-9]{1,5})?", raw["endpoint"])):
            raise ConfigError("`traces` has exactly `endpoint`, the collector's http://host:port (OTLP over HTTP)")
        settings["traces_endpoint"] = raw["endpoint"]
    return Config(tenants=tenants, writers=tuple(writers), readers=tuple(readers), ghost_ids=frozenset(ghost_ids), **settings)


def read_token(path: str) -> bytes | None:
    """A writer's token from its mounted file, read now (a rotated file
    counts at once). None when missing or not a token."""
    try:
        with open(path, "rb") as handle:
            value = handle.read(1024).decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value.encode("ascii") if _TOKEN_RE.fullmatch(value) else None


class NoKey(Exception):
    """The resolution signing key cannot be read: no answer is taken."""


class Signer:
    """Signs resolutions with the store's ed25519 key (Vault
    `fleet/arc/sessions` field `resolution_key`, mounted as a file). The
    file is read when it changes, so a rotated key counts without a
    restart. The signature is over
    "org.bromigos.sessions.resolution:v1\n" + canonical(R); anyone checks it
    against GET /v1/keys."""

    def __init__(self, key_file: str = "", previous_public_file: str = ""):
        self.key_file, self.previous_public_file = key_file, previous_public_file
        self._lock = threading.Lock()
        self._cached = (None, None)

    def _key(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        if not self.key_file:
            raise NoKey()
        try:
            stamp = os.stat(self.key_file).st_mtime_ns
            with self._lock:
                if self._cached[0] == stamp:
                    return self._cached[1]
            with open(self.key_file, "rb") as handle:
                raw = handle.read(4096)
            key = serialization.load_pem_private_key(raw, password=None)
        except (OSError, ValueError, TypeError):
            raise NoKey() from None
        if not isinstance(key, Ed25519PrivateKey):
            raise NoKey()
        with self._lock:
            self._cached = (stamp, key)
        return key

    @staticmethod
    def _public(key) -> str:
        from cryptography.hazmat.primitives import serialization

        raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return "ed25519:" + base64.b64encode(raw).decode("ascii")

    def sign(self, resolution: dict, domain: bytes = RESOLUTION_DOMAIN) -> str:
        return "ed25519:" + base64.b64encode(self._key().sign(domain + canonical(resolution))).decode("ascii")

    def public_keys(self) -> list:
        """The current key, and the one before it while a rotation lasts."""
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        out = [self._public(self._key().public_key())]
        if self.previous_public_file:
            try:
                with open(self.previous_public_file, "rb") as handle:
                    previous = serialization.load_pem_public_key(handle.read(4096))
                if isinstance(previous, Ed25519PublicKey):
                    out.append(self._public(previous))
            except (OSError, ValueError, TypeError):
                pass
        return out


def desk_grant(signer, tenant: str, kind: str, sub: str, role: str, now: int) -> dict:
    """A grant for the desk viewer: who (sub, role), which company, view or
    wheel, for DESK_GRANT_SECONDS, once (its nonce). `grant` is its exact
    bytes (canonical JSON, base64url), `sig` is over DESK_GRANT_DOMAIN and
    those bytes, under the store's key as /v1/keys lists it."""
    body = {"v": 1, "aud": DESK_GRANT_AUDIENCE, "tenant": tenant, "kind": kind, "sub": sub, "role": role, "iat": now,
            "exp": now + DESK_GRANT_SECONDS, "nonce": secrets.token_hex(16)}
    return {"grant": base64.urlsafe_b64encode(canonical(body)).decode("ascii").rstrip("="), "sig": signer.sign(body, domain=DESK_GRANT_DOMAIN),
            "expires_at": iso(datetime.fromtimestamp(body["exp"], timezone.utc))}


def verify_resolution(resolution: dict, sig: str, public_keys: list, domain: bytes = RESOLUTION_DOMAIN) -> bool:
    """Does `sig` sign `resolution` under one of `public_keys` (as /v1/keys
    lists them)? For the clients and the tests; the store never needs it.
    `domain`: DIRECTION_DOMAIN for a direction's receipt, ORDER_DOMAIN for
    an order's record."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    if not isinstance(sig, str) or not sig.startswith("ed25519:"):
        return False
    try:
        signature = base64.b64decode(sig[8:], validate=True)
    except (binascii.Error, ValueError):
        return False
    for entry in public_keys:
        try:
            key = Ed25519PublicKey.from_public_bytes(base64.b64decode(entry[8:], validate=True))
            key.verify(signature, domain + canonical(resolution))
            return True
        except (InvalidSignature, ValueError, binascii.Error):
            continue
    return False


# ------------------------------------------------------- the readers' tokens

class Refused(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Unavailable(Exception):
    """The identity service's keys cannot be had: nothing verifies."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def fetch_url(url: str, timeout: float = JWKS_SECONDS, max_bytes: int = MAX_JWKS_BYTES) -> bytes:
    """GET with a bound on time and size, https only, no redirects, no proxy."""
    if not url.startswith("https://"):
        raise ValueError("not https")
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "session-store"})
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            raise ValueError("not 200")
        raw = response.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("too large")
    return raw


def _b64url(part: str) -> bytes:
    if not _B64URL_RE.fullmatch(part):
        raise ValueError("not base64url")
    try:
        return base64.b64decode(part + "=" * (-len(part) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("not base64url") from error


def parse_jwks(raw: bytes) -> dict:
    """{kid: (alg, public key)}: RSA keys of 2048 bits or more for RS256, and
    P-256 keys for ES256. Anything else is left out."""
    from cryptography.hazmat.primitives.asymmetric import ec, rsa

    document = json_object(raw)
    entries = document.get("keys")
    if not isinstance(entries, list) or len(entries) > MAX_JWKS_KEYS:
        raise ValueError("not a JWKS document")
    keys = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        kid = entry.get("kid")
        if not isinstance(kid, str) or not 1 <= len(kid) <= 200 or kid in keys or entry.get("use", "sig") != "sig":
            continue
        try:
            if entry.get("kty") == "RSA" and entry.get("alg", "RS256") == "RS256":
                n = int.from_bytes(_b64url(entry.get("n") or ""), "big")
                e = int.from_bytes(_b64url(entry.get("e") or ""), "big")
                if MIN_RSA_BITS <= n.bit_length() <= 8192:
                    keys[kid] = ("RS256", rsa.RSAPublicNumbers(e, n).public_key())
            elif entry.get("kty") == "EC" and entry.get("crv") == "P-256" and entry.get("alg", "ES256") == "ES256":
                x = int.from_bytes(_b64url(entry.get("x") or ""), "big")
                y = int.from_bytes(_b64url(entry.get("y") or ""), "big")
                keys[kid] = ("ES256", ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key())
        except (ValueError, TypeError):
            continue
    if not keys:
        raise ValueError("no usable key")
    return keys


class Jwks:
    """The identity service's signing keys, cached: fetched again when older
    than `ttl` or when a token names a key that is not here, never more
    often than every `refetch` seconds. When a fetch fails, the keys held
    are used for `max_stale` more seconds, then nothing verifies. A request
    that wants keys while another is fetching them waits for that fetch
    (a store that had just started once answered two reads `unavailable`
    in the second it fetched them, 2 December 2026)."""

    def __init__(self, fetch, ttl: float, max_stale: float, refetch: float, clock=time.monotonic, log=None):
        self._fetch, self._ttl, self._max_stale, self._refetch, self._clock = fetch, ttl, max_stale, refetch, clock
        self._log = log or (lambda **_fields: None)
        self._lock = threading.Lock()
        self._fetching = threading.Lock()
        self._keys: dict = {}
        self._fetched_at = -math.inf
        self._tried_at = -math.inf

    def key(self, kid: str):
        with self._lock:
            now = self._clock()
            wanted = now - self._fetched_at > self._ttl or kid not in self._keys
            # The fetch is claimed under the lock, so a request that comes
            # after the claim always finds it held and waits for it.
            mine = wanted and now - self._tried_at >= self._refetch and self._fetching.acquire(blocking=False)
            if mine:
                self._tried_at = now
        if mine:
            try:
                keys = parse_jwks(self._fetch())
            except Exception as error:  # noqa: BLE001  (a broken fetch leaves the old keys)
                self._log(event="jwks", result="failed", reason=type(error).__name__)
            else:
                with self._lock:
                    self._keys, self._fetched_at = keys, self._clock()
                self._log(event="jwks", result="fetched", keys=len(keys))
            finally:
                self._fetching.release()
        elif wanted:
            with self._fetching:      # another request's fetch, if one is under way
                pass
        with self._lock:
            if self._clock() - self._fetched_at > self._ttl + self._max_stale:
                raise Unavailable()
            return self._keys.get(kid)


def verify_reader(token: str, jwks: Jwks, config: Config, now: float) -> dict:
    """The claims of a Bromigos access token good for reading here, or
    Refused. Nothing from the token is believed before its signature has
    checked."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    if len(token) > MAX_TOKEN_CHARS:
        raise Refused("malformed_token")
    try:
        head_part, body_part, signature_part = token.split(".")
        header = json_object(_b64url(head_part))
        signature = _b64url(signature_part)
    except ValueError:
        raise Refused("malformed_token") from None
    alg = header.get("alg")
    if alg not in ("RS256", "ES256"):
        raise Refused("alg_not_allowed")
    if "crit" in header:
        raise Refused("malformed_token")
    kid = header.get("kid")
    if not isinstance(kid, str) or not 1 <= len(kid) <= 200:
        raise Refused("no_key_id")
    found = jwks.key(kid)
    if found is None:
        raise Refused("unknown_key")
    key_alg, key = found
    if key_alg != alg:
        raise Refused("alg_mismatch")
    signed = f"{head_part}.{body_part}".encode("ascii")
    try:
        if alg == "RS256":
            key.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
        else:
            if len(signature) != 64:
                raise Refused("bad_signature")
            r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
            key.verify(encode_dss_signature(r, s), signed, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise Refused("bad_signature") from None
    try:
        claims = json_object(_b64url(body_part))
    except ValueError:
        raise Refused("malformed_token") from None
    if claims.get("iss") != config.issuer:
        raise Refused("wrong_issuer")
    exp, iat, nbf = claims.get("exp"), claims.get("iat"), claims.get("nbf")

    def number(value) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    if not number(exp) or (iat is not None and not number(iat)) or (nbf is not None and not number(nbf)):
        raise Refused("bad_times")
    leeway = config.leeway_seconds
    if now >= exp + leeway:
        raise Refused("expired")
    if nbf is not None and now < nbf - leeway:
        raise Refused("not_yet_valid")
    if iat is not None and iat > now + leeway:
        raise Refused("issued_in_the_future")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not _SUB_RE.fullmatch(sub):
        raise Refused("no_subject")
    # Reading needs `lab:read`; answering, the read place, presence and
    # preferences need `ghosts:answer`; notes and one's own sessions
    # `ghosts:send`; editions `ghosts:share`. A token with none is no
    # reader's.
    if not scopes_of(claims) & {config.scope, config.answer_scope, config.send_scope, config.share_scope}:
        raise Refused("scope_missing")
    return claims


def _introspect_fetch(url: str, key: str, token: str) -> dict:
    """One call to the account system's introspection, as a service (its
    key in X-Bromigos-Service-Key). https only, no redirects, no proxy."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=json.dumps({"token": token}).encode("ascii"), method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "session-store",
                                              "X-Bromigos-Service-Key": key})
    with opener.open(request, timeout=INTROSPECT_SECONDS) as response:
        if response.status != 200:
            raise ValueError("not 200")
        raw = response.read(16385)
    if len(raw) > 16384:
        raise ValueError("too large")
    return json_object(raw)


class Introspector:
    """Personal access tokens (`bmg_pat_…`, platform identity docs/cli-
    contract.md section 7): checked by the account system, never offline.
    A live answer is kept at most a minute (never past the token's own
    expiry), a dead one ten seconds. A PAT never carries `ghosts:answer` or
    `ghosts:share` here, whatever the answer says: answering and sharing are
    a person's acts."""

    def __init__(self, config: Config, fetch=_introspect_fetch, clock=time.monotonic, wall=time.time, log=None):
        self.config, self._fetch, self._clock, self._wall = config, fetch, clock, wall
        self._log = log or (lambda **_fields: None)
        self._lock = threading.Lock()
        self._cache: dict = {}

    def check(self, token: str) -> dict:
        """The claims to act on, or Refused / Unavailable."""
        if not self.config.introspect_key_file:
            raise Refused("pats_off")
        digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        now = self._clock()
        with self._lock:
            held = self._cache.get(digest)
            if held is not None and held[1] > now:
                if held[0] is None:
                    raise Refused("pat_inactive")
                return dict(held[0])
        key = read_token(self.config.introspect_key_file)
        if key is None:
            raise Unavailable()
        try:
            answer = self._fetch(self.config.introspect_url, key.decode("ascii"), token)
        except Exception as error:  # noqa: BLE001  (a broken call is unavailable, never a pass)
            self._log(event="introspect", result="failed", reason=type(error).__name__)
            raise Unavailable() from None
        claims, keep = None, INTROSPECT_NEGATIVE_SECONDS
        exp, sub, scopes = answer.get("exp"), answer.get("sub"), answer.get("scopes")
        if (answer.get("active") is True and answer.get("token_type") == "personal_access_token" and isinstance(sub, str) and _SUB_RE.fullmatch(sub)
                and isinstance(exp, (int, float)) and not isinstance(exp, bool) and exp > self._wall() and isinstance(scopes, list)):
            claims = {"sub": sub, "exp": int(exp), "scp": [s for s in scopes if isinstance(s, str) and s not in PAT_NEVER], "token_type": "pat"}
            keep = min(INTROSPECT_CACHE_SECONDS, max(0, exp - self._wall()))
        with self._lock:
            if len(self._cache) >= MAX_INTROSPECT_ENTRIES:
                self._cache = {k: v for k, v in self._cache.items() if v[1] > now}
                if len(self._cache) >= MAX_INTROSPECT_ENTRIES:
                    self._cache.clear()
            self._cache[digest] = (claims, now + keep)
        if claims is None:
            raise Refused("pat_inactive")
        return dict(claims)


def scopes_of(claims: dict) -> frozenset:
    scopes = claims.get("scp")
    if isinstance(scopes, list):
        return frozenset(s for s in scopes if isinstance(s, str))
    if isinstance(claims.get("scope"), str):
        return frozenset(claims["scope"].split(" "))
    return frozenset()


# ----------------------------------------------------------------- database

class Busy(Exception):
    """No database connection could be had in time."""


class _Undo(Exception):
    """Roll the transaction back and answer this instead (an owner's yes
    to a member's ask whose order cannot be given now)."""

    def __init__(self, answer: tuple):
        super().__init__("undo")
        self.answer = answer


class Pool:
    """A few Postgres connections, made when needed, handed out one at a
    time, autocommit (every use is one explicit transaction). A connection
    that broke, or that is left inside a transaction, is closed, not kept."""

    def __init__(self, connect, size: int = POOL_SIZE):
        self._connect = connect
        self._slots = threading.BoundedSemaphore(size)
        self._idle: list = []
        self._lock = threading.Lock()

    @contextlib.contextmanager
    def connection(self):
        import psycopg
        from psycopg import pq

        if not self._slots.acquire(timeout=POOL_WAIT_SECONDS):
            raise Busy()
        conn = None
        try:
            with self._lock:
                conn = self._idle.pop() if self._idle else None
            if conn is None:
                try:
                    conn = self._connect()
                except psycopg.Error as error:
                    raise Busy() from error
            try:
                yield conn
            except BaseException:
                if conn.closed or conn.info.transaction_status != pq.TransactionStatus.IDLE:
                    with contextlib.suppress(Exception):
                        conn.close()
                    conn = None
                raise
        finally:
            if conn is not None:
                if conn.closed or conn.info.transaction_status != pq.TransactionStatus.IDLE:
                    with contextlib.suppress(Exception):
                        conn.close()
                else:
                    with self._lock:
                        self._idle.append(conn)
            self._slots.release()

    def close(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, []
        for conn in idle:
            with contextlib.suppress(Exception):
                conn.close()


def connect_factory(conninfo: str):
    def connect():
        import psycopg

        return psycopg.connect(conninfo, autocommit=True, connect_timeout=5, application_name="session-store",
                               options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS}")
    return connect


def as_tenant(conn, tenant_id: str) -> None:
    """Inside a transaction: the request role, and the one tenant whose rows
    it may see. Row-level security does the rest."""
    conn.execute("SET LOCAL ROLE sessions_app")
    conn.execute("SELECT set_config('app.tenant', %s, true)", (tenant_id,))


def migrate(conn, directory: str = MIGRATIONS, log=log_line) -> int:
    """Apply the migrations not yet applied, each in its own transaction, in
    order, under an advisory lock. A migration that was applied and whose
    file has changed since stops the store: history is never rewritten.
    Returns the schema version."""
    files = sorted(name for name in os.listdir(directory) if re.fullmatch(r"[0-9]{3}_[a-z0-9_]{1,60}\.sql", name))
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(7461521)")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version int PRIMARY KEY, name text NOT NULL, sha256 text NOT NULL, "
                     "applied_at timestamptz NOT NULL DEFAULT now())")
        conn.execute("REVOKE ALL ON schema_migrations FROM PUBLIC")
        applied = {row[0]: (row[1], row[2]) for row in conn.execute("SELECT version, name, sha256 FROM schema_migrations")}
    version = 0
    for name in files:
        number = int(name[:3])
        with open(os.path.join(directory, name), "rb") as handle:
            text = handle.read()
        digest = hashlib.sha256(text).hexdigest()
        if number in applied:
            if applied[number] != (name, digest):
                raise RuntimeError(f"migration {name} differs from the one applied")
            version = number
            continue
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(7461521)")
            if conn.execute("SELECT 1 FROM schema_migrations WHERE version = %s", (number,)).fetchone():
                version = number
                continue
            conn.execute(text.decode("utf-8"))
            conn.execute("INSERT INTO schema_migrations (version, name, sha256) VALUES (%s, %s, %s)", (number, name, digest))
        log(event="migration", result="applied", name=name)
        version = number
    return version


def check_roles(conn) -> None:
    row = conn.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sessions_app' AND NOT rolbypassrls AND NOT rolsuper), "
                       "CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sessions_app') "
                       "THEN pg_has_role(current_user, 'sessions_app', 'MEMBER') ELSE false END, "
                       "(SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user)").fetchone()
    if not row[0] or not row[1]:
        raise RuntimeError("the role sessions_app is missing, may bypass row-level security, or is not granted to this login")
    if row[2]:
        raise RuntimeError("the store's login role must not be a superuser or bypass row-level security")


def seed(conn, config: Config, log=log_line) -> None:
    """The configured tenants and their members, as the owner. A member who
    is no longer configured is removed; a tenant who is not is left alone
    (offboarding is a step of its own)."""
    from psycopg.types.json import Jsonb

    with conn.transaction():
        for tenant in config.tenants.values():
            conn.execute("INSERT INTO tenant (id, slug, retention) VALUES (%s, %s, %s) ON CONFLICT (id) DO UPDATE SET retention = EXCLUDED.retention",
                         (tenant.id, tenant.slug, Jsonb(tenant.retention)))
            subs = [sub for sub, _ in tenant.members]
            conn.execute("DELETE FROM member WHERE tenant_id = %s AND NOT (sub = ANY(%s))", (tenant.id, subs))
            # A person who left takes their personal state along: read
            # places, presence, preferences and notices.
            for table in ("reader_cursor", "presence", "notify_pref", "notice"):
                conn.execute(f"DELETE FROM {table} WHERE tenant_id = %s AND NOT (sub = ANY(%s))", (tenant.id, subs))
            conn.execute("INSERT INTO notice_cursor (tenant_id, last_tenant_seq) SELECT id, last_tenant_seq FROM tenant WHERE id = %s ON CONFLICT DO NOTHING",
                         (tenant.id,))
            for sub, role in tenant.members:
                conn.execute("INSERT INTO member (tenant_id, sub, role) VALUES (%s, %s, %s) ON CONFLICT (tenant_id, sub) DO UPDATE SET role = EXCLUDED.role",
                             (tenant.id, sub, role))
    log(event="seed", tenants=sorted(config.tenants), members=sum(len(t.members) for t in config.tenants.values()))


# ------------------------------------------------------------ what is written

class Invalid(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _clean_line(value: str, limit: int, where: str) -> str:
    text = " ".join(redact(_CONTROL_RE.sub("", value)).split())
    if len(text) > limit:
        raise Invalid(f"{where}_too_long")
    return text


def _clean_text(value: str, limit: int, where: str) -> str:
    text = redact(_CONTROL_RE.sub("", value.replace("\r\n", "\n"))).strip()
    if len(text) > limit:
        raise Invalid(f"{where}_too_long")
    return text


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and -(2 ** 62) < value < 2 ** 62


def _value(spec: tuple, value, where: str):
    if value is None:
        return None
    kind = spec[0]
    if kind == "line":
        if not isinstance(value, str):
            raise Invalid(f"{where}_not_text")
        return _clean_line(value, spec[1], where)
    if kind == "text":
        if not isinstance(value, str):
            raise Invalid(f"{where}_not_text")
        return _clean_text(value, spec[1], where)
    if kind == "int":
        if not _whole(value):
            raise Invalid(f"{where}_not_a_number")
        return value
    if kind == "bool":
        if not isinstance(value, bool):
            raise Invalid(f"{where}_not_true_or_false")
        return value
    if kind == "url":
        if not isinstance(value, str) or not _URL_RE.fullmatch(value):
            raise Invalid(f"{where}_not_an_address")
        return value
    if kind == "counts":
        if not isinstance(value, dict) or len(value) > 20:
            raise Invalid(f"{where}_not_counts")
        out = {}
        for key, item in value.items():
            if not _KEY_RE.fullmatch(key) or not (_whole(item) or (isinstance(item, str) and re.fullmatch(r"[a-z0-9_-]{1,20}", item))):
                raise Invalid(f"{where}_not_counts")
            out[key] = item
        return out
    if kind == "time":
        if parse_time(value) is None:
            raise Invalid(f"{where}_not_a_time")
        return value
    if kind == "date":
        if tracker.parse_date(value) is None:
            raise Invalid(f"{where}_not_a_date")
        return value
    if kind == "lines":
        if not isinstance(value, list) or len(value) > spec[1] or not all(isinstance(v, str) for v in value) or len(set(value)) != len(value):
            raise Invalid(f"{where}_not_a_list")
        return [_clean_line(v, spec[2], where) for v in value]
    if kind == "one":
        if value not in spec[1]:
            raise Invalid(f"{where}_not_known")
        return value
    if kind == "words":
        if not isinstance(value, list) or len(value) > spec[1] or len(set(map(str, value))) != len(value) or any(v not in spec[2] for v in value):
            raise Invalid(f"{where}_not_known")
        return list(value)
    if kind == "subs":
        if (not isinstance(value, list) or len(value) > spec[1] or not all(isinstance(v, str) and _SUB_RE.fullmatch(v) for v in value)
                or len(set(value)) != len(value)):
            raise Invalid(f"{where}_not_accounts")
        return list(value)
    if kind == "object":
        return _record(spec[1], value, where)
    if kind == "list":
        if not isinstance(value, list) or len(value) > spec[1]:
            raise Invalid(f"{where}_not_a_list")
        return [_record(spec[2], item, f"{where}[]") for item in value]
    raise Invalid(f"{where}_unknown_kind")


def _record(fields: dict, value, where: str) -> dict:
    if not isinstance(value, dict):
        raise Invalid(f"{where}_not_an_object")
    extra = sorted(set(value) - set(fields))
    if extra:
        raise Invalid(f"{where}_key_not_allowed:{extra[0][:30]}")
    return {key: _value(fields[key], item, f"{where}.{key}") for key, item in value.items()}


def _payload(kind: str, payload) -> dict:
    if not isinstance(payload, dict):
        raise Invalid("payload_not_an_object")
    spec = PAYLOADS[kind]
    extra = sorted(set(payload) - set(spec))
    if extra:
        raise Invalid(f"payload_key_not_allowed:{extra[0][:30]}")
    out = {key: _value(spec[key], value, f"payload.{key}") for key, value in payload.items()}
    if len(dumps(out)) > MAX_PAYLOAD_BYTES:
        raise Invalid("payload_too_large")
    return out


def _capabilities(value) -> dict:
    if not isinstance(value, dict) or len(value) > len(CAPABILITIES):
        raise Invalid("capabilities_not_an_object")
    out = {}
    for name, entry in value.items():
        if name not in CAPABILITIES or not isinstance(entry, dict) or set(entry) != {"state", "say", "open"}:
            raise Invalid("capability_not_known")
        if entry["state"] not in CAPABILITY_STATES:
            raise Invalid("capability_state_not_known")
        say = _value(_L(200), entry["say"], "capability.say") if entry["say"] is not None else None
        if entry["open"] is not None and (not isinstance(entry["open"], str) or not _OPEN_RE.fullmatch(entry["open"])):
            raise Invalid("capability_open_not_a_place")
        out[name] = {"state": entry["state"], "say": say, "open": entry["open"]}
    return out


@dataclass
class Append:
    """One event a writer sent, checked and cleaned, ready to store."""
    type: str
    anchor: str
    session_id: str
    work_id: str
    kind: str
    title: str | None
    origin: str | None
    goal_quote: str | None
    acceptance_ref: str | None
    display: str | None
    url: str | None
    capabilities: dict | None
    occurred_at: datetime
    actor: dict
    attempt: dict | None
    parent_seq: int | None
    adapter: str
    key: str
    source_url: str | None
    cls: str
    payload: dict
    evidence: list
    digest: str = ""
    event_id: str = ""
    # The device writer's account (slice 2b): it opens the anchor, or must
    # be the one that did.
    opener: str | None = None
    # A `tracker.synced`: the entries its pass did not name (the store's).
    removed: list | None = None
    # The founders' call and line the work came from (migration 024).
    origin_ref: str | None = None


_EVENT_KEYS = {"type", "session", "occurred_at", "actor", "attempt", "parent_seq", "source", "class", "payload", "evidence"}
_SESSION_KEYS = {"anchor", "id", "kind", "title", "origin", "origin_ref", "goal_quote", "acceptance_ref", "display", "url", "capabilities", "share_titles"}
# What a device may send only when its owner turned on `share_titles`: the
# task's own words (docs/sessions.md, "Your own sessions").
_TASK_TEXT_SESSION = ("title", "goal_quote", "acceptance_ref")
_TASK_TEXT_PAYLOAD = ("summary", "title", "phrase")
_ATTEMPT_KEYS = {"native", "id", "mode", "engine", "model", "account", "revision", "started_at", "ended_at", "outcome", "limits", "used"}
_NATIVE_RE = re.compile(r"ghrun:[1-9][0-9]{0,19}|brodec:[0-9a-f-]{36}:turn[0-9]{1,6}|herdr:[A-Za-z0-9._-]{1,64}:[0-9]{1,12}")


def check_event(raw, tenant: Tenant, writer: Writer) -> Append:
    """One event of a batch, against the writer's profile: Append, or Invalid."""
    profile = PROFILES[writer.profile]
    if not isinstance(raw, dict):
        raise Invalid("event_not_an_object")
    extra = sorted(set(raw) - _EVENT_KEYS)
    if extra:
        raise Invalid(f"event_key_not_allowed:{extra[0][:30]}")
    kind = raw.get("type")
    if kind not in EVENT_TYPES or kind in STORE_TYPES:
        raise Invalid("type_not_known")
    if kind not in profile["types"]:
        raise Invalid("type_not_for_this_writer")
    session = raw.get("session")
    if not isinstance(session, dict) or set(session) - _SESSION_KEYS:
        raise Invalid("session_not_an_object")
    anchor = session.get("anchor")
    if not ids.valid_anchor(anchor):
        raise Invalid("anchor_not_valid")
    if anchor.split(":", 1)[0] not in profile["anchors"]:
        raise Invalid("anchor_not_for_this_writer")
    session_id = ids.session_id(tenant.id, anchor)
    if session.get("id") is not None and session["id"] != session_id:
        raise Invalid("session_id_does_not_match_anchor")
    session_kind = session.get("kind")
    if session_kind not in SESSION_KINDS or session_kind not in profile["kinds"]:
        raise Invalid("session_kind_not_for_this_writer")
    if (session_kind == "assistant") != anchor.startswith("assistant:"):
        raise Invalid("session_kind_does_not_match_anchor")
    if anchor.startswith("schedule:") and session_kind != "schedule":
        raise Invalid("session_kind_does_not_match_anchor")
    if (session_kind == "tracker") != anchor.startswith("tracker:"):
        raise Invalid("session_kind_does_not_match_anchor")
    if (session_kind == "calendar") != anchor.startswith("calendar:"):
        raise Invalid("session_kind_does_not_match_anchor")
    if (session_kind == "connections") != anchor.startswith("connections:"):
        raise Invalid("session_kind_does_not_match_anchor")
    if (session_kind == "keeper") != anchor.startswith("keeper:"):
        raise Invalid("session_kind_does_not_match_anchor")
    # The company's goals (docs/sessions.md, "Goals"): a session kind of its own.
    if (session_kind == "goals") != anchor.startswith("goals:"):
        raise Invalid("session_kind_does_not_match_anchor")
    origin = session.get("origin")
    if origin is not None and origin not in ORIGINS:
        raise Invalid("origin_not_known")
    # A call's reference: only the relay's (the tick, from its ledger), only
    # on a fleet task, and only with the origin `call` (and the other way round).
    origin_ref = session.get("origin_ref")
    if origin_ref is not None and not (isinstance(origin_ref, str) and ORIGIN_REF_RE.fullmatch(origin_ref)):
        raise Invalid("origin_ref_not_valid")
    if (origin_ref is not None) != (origin == "call"):
        raise Invalid("origin_ref_needs_origin_call")
    if origin_ref is not None and (writer.profile != "relay" or session_kind != "fleet_task"):
        raise Invalid("origin_ref_not_for_this_writer")
    capabilities = _capabilities(session["capabilities"]) if session.get("capabilities") is not None else None
    if session.get("url") is not None and not (isinstance(session["url"], str) and _URL_RE.fullmatch(session["url"])):
        raise Invalid("session_url_not_an_address")
    occurred = parse_time(raw.get("occurred_at"))
    if occurred is None:
        raise Invalid("occurred_at_not_a_time")
    actor = raw.get("actor")
    if (not isinstance(actor, dict) or set(actor) != {"kind", "id"} or actor["kind"] not in ACTOR_KINDS or not isinstance(actor["id"], str)
            or not re.fullmatch(r"[!-~]{1,80}", actor["id"])):
        raise Invalid("actor_not_valid")
    attempt = raw.get("attempt")
    if attempt is not None:
        attempt = _attempt(attempt, tenant, session_id)
    parent_seq = raw.get("parent_seq")
    if parent_seq is not None and (not _whole(parent_seq) or parent_seq < 1):
        raise Invalid("parent_seq_not_valid")
    if kind == "correction" and parent_seq is None:
        raise Invalid("correction_needs_parent_seq")
    source = raw.get("source")
    if not isinstance(source, dict) or set(source) - {"adapter", "key", "url"} or not {"adapter", "key"} <= set(source):
        raise Invalid("source_not_valid")
    adapter, key = source["adapter"], source["key"]
    if adapter not in profile["adapters"] or not isinstance(key, str) or not SOURCE_KEYS[adapter].fullmatch(key):
        raise Invalid("source_not_for_this_writer")
    if adapter == "feed" and (kind != "state.changed" or key.split("/")[1] != session_id):
        raise Invalid("feed_key_names_another_session")
    # The job catalog: its own adapter, its own anchors, its own types, and
    # nothing else on either side.
    if (adapter == "catalog") != (kind in CATALOG_TYPES) or (adapter == "catalog") != anchor.startswith("schedule:"):
        raise Invalid("catalog_events_need_the_catalog_adapter")
    # The tracker: the same, its own adapter, anchors and types.
    if (adapter == "tracker") != (kind in TRACKER_TYPES) or (adapter == "tracker") != anchor.startswith("tracker:"):
        raise Invalid("tracker_events_need_the_tracker_adapter")
    # The business's calendar: the same again.
    if (adapter == "calendar") != (kind in CALENDAR_TYPES) or (adapter == "calendar") != anchor.startswith("calendar:"):
        raise Invalid("calendar_events_need_the_calendar_adapter")
    # The company's goals: only the goals' adapter, only its event, only in `goals:company` (docs/sessions.md, "Goals").
    if (adapter == "goals") != (kind in GOAL_TYPES) or (adapter == "goals") != anchor.startswith("goals:"):
        raise Invalid("goals_events_need_the_goals_adapter")
    # A business's connections: the same again.
    if (adapter == "connections") != (kind in CONNECTION_TYPES) or (adapter == "connect") != (kind in CHANGE_TYPES) \
            or (adapter in ("connections", "connect")) != anchor.startswith("connections:"):
        raise Invalid("connections_events_need_the_connections_adapter")
    # Every company document: the same again, its own adapter, anchor, kind and type.
    if (adapter == documents_mod.ADAPTER) != (kind in DOCUMENT_TYPES) or (adapter == documents_mod.ADAPTER) != (anchor == documents_mod.ANCHOR):
        raise Invalid("documents_events_need_the_documents_adapter")
    if (session_kind == documents_mod.KIND) != anchor.startswith("documents:"):
        raise Invalid("session_kind_does_not_match_anchor")
    # A mailbox: its own adapter, anchor (`mail:<account>`), kind and types (mailstore.py).
    if (adapter == mailbox_mod.ADAPTER) != (kind in MAIL_TYPES) or (adapter == mailbox_mod.ADAPTER) != anchor.startswith(mailbox_mod.ANCHOR_PREFIX):
        raise Invalid("mail_events_need_the_mail_adapter")
    if (session_kind == mailbox_mod.KIND) != anchor.startswith(mailbox_mod.ANCHOR_PREFIX):
        raise Invalid("session_kind_does_not_match_anchor")
    # A founders' call: the same, its own adapter, anchor, kind and types.
    if (adapter == "call") != (kind in CALL_TYPES) or (adapter == "call") != anchor.startswith(calls.ANCHOR_PREFIX):
        raise Invalid("call_events_need_the_call_adapter")
    if anchor.startswith(calls.ANCHOR_PREFIX) != (session_kind == calls.KIND):
        raise Invalid("session_kind_does_not_match_anchor")
    # The accounts' usage and the projects' releases: the same, each its own.
    for word, prefix in sources.ANCHOR_PREFIX.items():
        mine = sources.ADAPTERS.get(kind) == word
        if (adapter == word) != mine or (adapter == word) != anchor.startswith(prefix):
            raise Invalid(f"{word}_events_need_the_{word}_adapter")
        if anchor.startswith(prefix) != (session_kind == sources.KINDS[word]):
            raise Invalid("session_kind_does_not_match_anchor")
    source_url = source.get("url")
    if source_url is not None and not (isinstance(source_url, str) and _URL_RE.fullmatch(source_url)):
        raise Invalid("source_url_not_an_address")
    cls = raw.get("class")
    if cls not in CLASSES:
        raise Invalid("class_not_known")
    payload = _payload(kind, raw.get("payload", {}))
    if kind == "ref.added":
        _ref_payload(payload)
    if kind in ("request.opened", "request.revised", "request.withdrawn"):
        _request_payload(kind, payload)
    if kind == "ghost.assigned" and (not payload.get("id") or not payload.get("assigned_by")):
        raise Invalid("ghost_needs_id_and_assigned_by")
    if kind == "state.changed" and isinstance(payload.get("ask"), dict) and payload["ask"].get("pick") is not None:
        pick = payload["ask"]["pick"]
        if pick.get("choice") not in {c.get("id") for c in payload["ask"].get("choices") or []}:
            raise Invalid("ask_pick_not_a_choice")
    if "share_titles" in session and (writer.profile != "device" or not isinstance(session["share_titles"], bool)):
        raise Invalid("session_not_an_object")
    if writer.profile == "device":
        # Each key names its own session: a brodecd job's id, or the
        # engine, machine and engine session of the anchor.
        scheme, _, rest = anchor.partition(":")
        if adapter == "brodecd" and (scheme != "brodec" or key.split("/")[1] != rest.split("/", 1)[1]):
            raise Invalid("device_key_names_another_session")
        if adapter == "interactive" and (scheme not in ("claude", "codex") or "/".join(key.split("/")[:3]) != f"{scheme}/{rest}"):
            raise Invalid("device_key_names_another_session")
        if not session.get("share_titles") and (any(session.get(k) is not None for k in _TASK_TEXT_SESSION)
                                                or any(payload.get(k) is not None for k in _TASK_TEXT_PAYLOAD)):
            raise Invalid("task_text_needs_share_titles")
    evidence = raw.get("evidence") or []
    if not isinstance(evidence, list) or len(evidence) > MAX_EVIDENCE:
        raise Invalid("evidence_not_a_list")
    for item in evidence:
        if (not isinstance(item, dict) or set(item) - {"kind", "ref", "sha256"} or item.get("kind") not in EVIDENCE_KINDS
                or not isinstance(item.get("ref"), str) or not re.fullmatch(r"[!-~]{1,500}", item["ref"])
                or (item.get("sha256") is not None and not (isinstance(item["sha256"], str) and _SHA_RE.fullmatch(item["sha256"])))):
            raise Invalid("evidence_not_valid")

    def line(name, limit):
        value = session.get(name)
        if value is None:
            return None
        if not isinstance(value, str):
            raise Invalid(f"session.{name}_not_text")
        return _clean_line(value, limit, f"session.{name}")

    goal = session.get("goal_quote")
    if goal is not None:
        if not isinstance(goal, str):
            raise Invalid("session.goal_quote_not_text")
        goal = _clean_text(goal, 500, "session.goal_quote")
    event = Append(
        type=kind, anchor=anchor, session_id=session_id, work_id=ids.work_id(tenant.id, anchor), kind=session_kind, title=line("title", 120),
        origin=origin, goal_quote=goal, acceptance_ref=line("acceptance_ref", 300), display=line("display", 200), url=session.get("url"),
        capabilities=capabilities, occurred_at=occurred, actor={"kind": actor["kind"], "id": actor["id"]}, attempt=attempt, parent_seq=parent_seq,
        adapter=adapter, key=key, source_url=source_url, cls=cls, payload=payload, evidence=evidence,
    )
    event.origin_ref = origin_ref
    event.event_id = ids.event_id(tenant.id, adapter, key)
    # What counts as "the same event" for a repeat: everything it says,
    # after cleaning, not the order its writer put the keys in.
    event.digest = hashlib.sha256(canonical({
        "type": kind, "session": session_id, "kind": session_kind, "occurred_at": iso(occurred), "actor": event.actor, "attempt": attempt,
        "parent_seq": parent_seq, "class": cls, "payload": payload, "evidence": evidence,
    })).hexdigest()
    return event


def _goals_unchanged(conn, tenant_id: str, session_id: str, payload: dict) -> bool:
    """The latest `goals.synced` in the goals session says these same words."""
    row = conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'goals.synced' ORDER BY seq DESC LIMIT 1",
                       (tenant_id, session_id)).fetchone()
    return row is not None and canonical(row[0]) == canonical(payload)


def _attempt(raw, tenant: Tenant, session_id: str) -> dict:
    if not isinstance(raw, dict) or set(raw) - _ATTEMPT_KEYS:
        raise Invalid("attempt_not_valid")
    native = raw.get("native")
    if not isinstance(native, str) or not _NATIVE_RE.fullmatch(native):
        raise Invalid("attempt_native_not_valid")
    attempt_id = ids.attempt_id(tenant.id, session_id, native)
    if raw.get("id") is not None and raw["id"] != attempt_id:
        raise Invalid("attempt_id_does_not_match")
    out = {"native": native, "id": attempt_id}
    if raw.get("mode") is not None:
        if raw["mode"] not in ATTEMPT_MODES:
            raise Invalid("attempt_mode_not_known")
        out["mode"] = raw["mode"]
    for name in ("engine", "model", "account", "revision", "outcome"):
        if raw.get(name) is not None:
            out[name] = _value(_L(80), raw[name], f"attempt.{name}")
    for name in ("started_at", "ended_at"):
        if raw.get(name) is not None:
            if parse_time(raw[name]) is None:
                raise Invalid(f"attempt.{name}_not_a_time")
            out[name] = raw[name]
    for name in ("limits", "used"):
        if raw.get(name) is not None:
            out[name] = _value(_C, raw[name], f"attempt.{name}")
    return out


_REQ_RE = re.compile(r"req_[0-9a-hjkmnp-tv-z]{26}")
_OPTION_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")


def _options(options) -> None:
    if not isinstance(options, list) or not 2 <= len(options) <= 5:
        raise Invalid("request_needs_2_to_5_options")
    seen = set()
    for option in options:
        if not option.get("id") or not _OPTION_ID_RE.fullmatch(option["id"]) or option["id"] in seen:
            raise Invalid("request_option_id_not_valid")
        if not option.get("label") or not option.get("kind"):
            raise Invalid("request_option_needs_label_and_kind")
        seen.add(option["id"])


def reserved_check(category: str, options: list, eligible: dict | None) -> dict:
    """The line no request crosses: a reserved category is the owner's alone
    and has no option of kind `choose`. Returns the eligible set to keep."""
    if category in RESERVED:
        if any(option.get("kind") == "choose" for option in options or []):
            raise Invalid("reserved_refuses_choose")
        return dict(OWNER_ONLY, roles=list(OWNER_ONLY["roles"]), subs=[])
    eligible = eligible or {"roles": ["owner", "member"], "subs": []}
    out = {"roles": [r for r in ("owner", "member") if r in (eligible.get("roles") or [])], "subs": sorted(eligible.get("subs") or [])}
    if not out["roles"] and not out["subs"]:
        raise Invalid("request_eligible_names_nobody")
    return out


def _request_payload(kind: str, payload: dict) -> None:
    """A request's fields as a writer may send them (docs/sessions.md,
    "Requests"). The store fills in `request_id`, `short_id` and `version`
    of a new request; a revision or a withdrawal names its request."""
    if kind == "request.opened":
        if any(payload.get(key) is not None for key in ("request_id", "short_id", "version")):
            raise Invalid("request_id_is_the_stores")
        for key in ("category", "question", "options", "expires_at"):
            if not payload.get(key):
                raise Invalid(f"request_needs_{key}")
    else:
        if not isinstance(payload.get("request_id"), str) or not _REQ_RE.fullmatch(payload["request_id"]):
            raise Invalid("request_id_not_valid")
        if payload.get("short_id") is not None or payload.get("version") is not None:
            raise Invalid("request_short_id_is_the_stores")
    if kind == "request.withdrawn":
        return
    if payload.get("options") is not None:
        _options(payload["options"])
        if payload.get("recommendation") is not None and payload["recommendation"] not in {o["id"] for o in payload["options"]}:
            raise Invalid("request_recommendation_not_an_option")
    if payload.get("look") is not None:
        _look(payload["look"], payload.get("options"))
    if kind == "request.opened":
        payload["eligible"] = reserved_check(payload["category"], payload["options"], payload.get("eligible"))


LOOK_PICTURE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}/[0-9]{1,15}-[0-9]{1,3}/[a-z0-9][a-z0-9_-]{0,63}\.(?:png|jpg|jpeg|webp|gif)")
LOOK_CLIP_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}/[0-9]{1,15}-[0-9]{1,3}/[a-z0-9][a-z0-9_-]{0,63}\.(?:mp4|webm)")


def _own_look(tenant, look: list) -> list:
    """The look items as kept: a stored file only of this company's own (its key starts with the company's name)."""
    for item in look:
        if item.get("key") and item["key"].split("/", 1)[0] != tenant.slug:
            raise _Refusal("request_look_not_this_companys_file")
    return [{k: item[k] for k in ("kind", "key", "page", "caption", "option") if item.get(k) is not None} for item in look]


def _look(look, options) -> None:
    """A request's look items (docs/sessions.md, "What to look at"): a picture or a clip by its stored file's key, or a
    page by its id; never a web address. An item's option is one of the request's options (on a revision without
    options, the store checks it against the request's own)."""
    if not isinstance(look, list) or not 1 <= len(look) <= 6:
        raise Invalid("request_look_not_valid")
    ids_ = {o["id"] for o in options} if options else None
    for item in look:
        kind = item.get("kind")
        if kind == "page":
            if not isinstance(item.get("page"), str) or not pages.PAGE_ID_RE.fullmatch(item["page"]) or item.get("key") is not None:
                raise Invalid("request_look_page_not_valid")
        elif kind in ("picture", "clip"):
            pattern = LOOK_PICTURE_RE if kind == "picture" else LOOK_CLIP_RE
            if not isinstance(item.get("key"), str) or not pattern.fullmatch(item["key"]) or item.get("page") is not None:
                raise Invalid(f"request_look_{kind}_not_a_stored_file")
        else:
            raise Invalid("request_look_kind_not_known")
        if item.get("option") is not None and ids_ is not None and item["option"] not in ids_:
            raise Invalid("request_look_option_not_an_option")


def _ref_payload(payload: dict) -> None:
    for name in ("provider", "native_kind", "native_id"):
        if not payload.get(name):
            raise Invalid(f"ref_needs_{name}")
    if payload["provider"] not in PROVIDERS:
        raise Invalid("ref_provider_not_known")
    if payload.get("confidence", "exact") not in ("exact", "proposed", None):
        raise Invalid("ref_confidence_not_known")


def _older_state(snapshot: dict, occurred_at: datetime) -> bool:
    """Is a state of this time older than the one the snapshot holds?"""
    held = parse_time(snapshot.get("updated_at")) if isinstance(snapshot.get("updated_at"), str) else None
    return held is not None and occurred_at < held


def _same_state(snapshot: dict, payload: dict) -> bool:
    return all(snapshot.get(k) == payload.get(k) for k in ("lane", "phrase", "next_actor", "until", "plain", "waiting_on", "ask", "owner_level", "held",
                                                           "triage_lane", "flow_step"))


def anchor_ref(anchor: str) -> tuple | None:
    """(provider, native_kind, native_id) a session's anchor records."""
    scheme, _, rest = anchor.partition(":")
    if scheme == "lead":
        return "lead", "request", rest
    if scheme == "plane":
        return "plane", "item", rest
    if scheme == "github":
        return "github", "issue", rest
    if scheme == "brodec":
        return "brodec", "job", rest.split("/", 1)[1]
    if scheme == "claude":
        return "claude", "session", rest.split("/", 1)[1]
    return None


# ------------------------------------------------------------------- the store

_SESSION_COLUMNS = ("s.id, s.kind, s.short_id, s.snapshot, s.last_seq, s.ghost, s.capabilities, s.endpoint, s.parent_session_id, s.opened_at, "
                    "s.closed_at, s.updated_at, s.anchor, w.id, w.title, w.origin, w.goal_quote, w.acceptance_ref, s.purpose, w.origin_ref")
_EVENT_COLUMNS = ("event_id, seq, tenant_seq, type, occurred_at, recorded_at, actor, attempt_id, parent_seq, source_adapter, source_key, source_url, "
                  "class, expires_at, payload, evidence, session_id")


class Notifier:
    """One connection that LISTENs on `ses_events` and wakes the streams
    waiting on the session a notification names. If it breaks, it is made
    again; meanwhile every stream still looks at the database at least
    every heartbeat, so nothing waits for a notification forever."""

    def __init__(self, connect, log=log_line):
        self._connect, self._log = connect, log
        self._lock = threading.Lock()
        self._waiting: dict = {}
        self.stop = threading.Event()

    # The channels it listens on: the event log's, the transcripts'
    # (docs/sessions.md, "Transcripts") and the notices', each waking only
    # its own waiters. A waiter on the session ANY ("*") is woken by every
    # notification of its tenant on that channel: the change streams, and a
    # long poll of the notices.
    CHANNELS = ("ses_events", transcripts.NOTIFY_CHANNEL, "ses_notices")
    ANY = "*"

    def subscribe(self, tenant_id: str, session_id: str, channel: str = "ses_events", flag: threading.Event | None = None) -> threading.Event:
        flag = flag or threading.Event()
        with self._lock:
            self._waiting.setdefault((channel, tenant_id, session_id), set()).add(flag)
        return flag

    def unsubscribe(self, tenant_id: str, session_id: str, flag: threading.Event, channel: str = "ses_events") -> None:
        with self._lock:
            flags = self._waiting.get((channel, tenant_id, session_id))
            if flags is not None:
                flags.discard(flag)
                if not flags:
                    del self._waiting[(channel, tenant_id, session_id)]

    def wake(self, payload: str, channel: str = "ses_events") -> None:
        tenant_id, _, rest = payload.partition(":")
        session_id = rest.partition(":")[0]
        with self._lock:
            flags = list(self._waiting.get((channel, tenant_id, session_id), ())) + list(self._waiting.get((channel, tenant_id, self.ANY), ()))
        for flag in flags:
            flag.set()

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                conn = self._connect()
            except Exception as error:  # noqa: BLE001
                self._log(event="listen", result="failed", reason=type(error).__name__)
                self.stop.wait(5)
                continue
            try:
                for channel in self.CHANNELS:
                    conn.execute(f"LISTEN {channel}")
                self._log(event="listen", result="listening")
                while not self.stop.is_set():
                    for note in conn.notifies(timeout=2.0):
                        self.wake(note.payload, note.channel)
            except Exception as error:  # noqa: BLE001
                self._log(event="listen", result="broken", reason=type(error).__name__)
                self.stop.wait(2)
            finally:
                with contextlib.suppress(Exception):
                    conn.close()


class _Refusal(Exception):
    """An event refused inside its transaction: everything it did is rolled
    back, the session it would have opened too."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason



def category_of(conn, tenant, request_id: str) -> str | None:
    row = conn.execute("SELECT category FROM request WHERE tenant_id = %s AND id = %s", (tenant.id, request_id)).fetchone()
    return row[0] if row else None

class Store:
    def __init__(self, config: Config, pool: Pool, log=log_line, clock=time.time, signer=None):
        self.config, self.pool, self.log, self.clock = config, pool, log, clock
        self.signer = signer or Signer(config.resolution_key_file, config.resolution_previous_public_file)
        # Called with a tenant id after something was written (the notifier
        # thread's poke).
        self.after_commit = lambda tenant_id: None
        # The wheel's live terminals, in memory only (wheels.py).
        self.wheels = wheels.Wheels()
        # Whether the edition publisher counts when shared pages are opened
        # (its last report and when, in memory: a restart says "days" until
        # its next run). docs/pages.md, "Sharing".
        self.opened_counting = (False, None)

    # -- writing -------------------------------------------------------------
    def append(self, tenant: Tenant, writer: Writer, raw_events: list, anchor: str | None = None, opener: str | None = None) -> list:
        """Each event in its own transaction, in order. A receipt each.
        `anchor`: the one session a `ghost` writer may write to, as the
        account broker set it (Session-Anchor). `opener`: a `device`
        writer's account (slice 2b)."""
        receipts, notes = [], []
        for index, raw in enumerate(raw_events):
            try:
                event = check_event(raw, tenant, writer)
                if writer.profile == "device":
                    if not opener:
                        raise Invalid("device_needs_an_account")
                    if event.actor["kind"] != "person":
                        raise Invalid("actor_not_for_this_writer")
                    # The person is who their token says, whatever the body says.
                    event.actor = {"kind": "person", "id": opener[:80]}
                    event.opener = opener
                if writer.profile == "ghost" and event.anchor != anchor:
                    raise Invalid("anchor_not_for_this_grant")
                if writer.profile == "ghost" and event.actor["kind"] != "ghost":
                    raise Invalid("actor_not_for_this_writer")
                if event.type == "ghost.assigned" and event.payload.get("id") not in self.config.ghost_ids:
                    raise Invalid("unknown_ghost")
                if event.type in ("request.opened", "request.revised") and event.payload.get("schedule") is not None and writer.profile != "lead":
                    raise Invalid("schedule_draft_is_the_leads")
                if event.type in CATALOG_TYPES:
                    reason = overview.check_payload(event.type, event.payload, event.anchor, event.key, self.config.ghost_ids)
                    if reason:
                        raise Invalid(reason)
                if event.type in TRACKER_TYPES:
                    reason = tracker.check_payload(event.type, event.payload, event.anchor, event.key, self.config.ghost_ids)
                    if reason:
                        raise Invalid(reason)
                if event.type in CALENDAR_TYPES:
                    reason = calendar_feed.check_payload(event.type, event.payload, event.anchor, event.key)
                    if reason:
                        raise Invalid(reason)
                if event.type in KEEPER_TYPES:
                    reason = keeping.check_payload(event.payload, event.anchor, event.key, event.type)
                    if reason:
                        raise Invalid(reason)
                if event.type in SOURCE_TYPES:
                    reason = sources.check_payload(event.type, event.payload, event.anchor, event.key)
                    if reason:
                        raise Invalid(reason)
                if event.type in CALL_TYPES:
                    reason = calls.check_payload(event.type, event.payload, event.anchor, event.key)
                    if reason:
                        raise Invalid(reason)
                if event.type in CONNECTION_TYPES + CHANGE_TYPES:
                    reason = connection_feed.check_payload(event.type, event.payload, event.anchor, event.key)
                    if reason:
                        raise Invalid(reason)
                if event.type in DOCUMENT_TYPES:
                    reason = documents_mod.check_payload(event.type, event.payload, event.anchor, event.key)
                    if reason:
                        raise Invalid(reason)
                if event.type in MAIL_TYPES:
                    reason = mailbox_mod.check_payload(event.type, event.payload, event.anchor, event.key)
                    if reason:
                        raise Invalid(reason)
            except Invalid as invalid:
                self.log(event="append", decision="refused", reason=invalid.reason, writer=writer.name, tenant=tenant.slug, index=index)
                receipts.append({"status": "refused", "reason": invalid.reason})
                continue
            try:
                receipt = self._append_one(tenant, event)
            except Busy:
                raise
            except Exception as error:  # noqa: BLE001
                import psycopg

                if isinstance(error, psycopg.OperationalError):
                    raise Busy() from error
                if not isinstance(error, psycopg.Error):
                    raise
                receipt = {"status": "refused", "reason": f"database_refused:{type(error).__name__}"[:60]}
            if receipt["status"] in ("conflict", "refused"):
                self.log(event="append", decision=receipt["status"], reason=receipt.get("reason", ""), writer=writer.name, tenant=tenant.slug, index=index,
                         adapter=event.adapter, key=event.key)
            receipts.append(receipt)
            if event.type in ("schedule.changed", "schedule.registered") and receipt["status"] in ("appended", "unchanged"):
                self._open_page_session(tenant, event.payload)
            if receipt["status"] == "appended" and event.type == "ghost.report" and writer.profile == "ghost":
                notes.append(event)
        self._seen(tenant, raw_events, receipts)
        if any(r["status"] == "appended" for r in receipts):
            self.after_commit(tenant.id)
        for event in notes:
            # A ghost's work note, also in its ticket's channel (docs/sessions.md, "Work in the channels").
            self.note_post(tenant, event)
        return receipts

    def _seen(self, tenant: Tenant, raw_events: list, receipts: list) -> None:
        """Each adapter of the batch that had an event taken (appended, a
        repeat, unchanged) was heard from now; one that appended, too."""
        taken, added = set(), set()
        for raw, receipt in zip(raw_events, receipts):
            adapter = ((raw or {}).get("source") or {}).get("adapter") if isinstance(raw, dict) else None
            if adapter not in SOURCE_KEYS or receipt["status"] not in ("appended", "duplicate", "unchanged"):
                continue
            taken.add(adapter)
            if receipt["status"] == "appended":
                added.add(adapter)
        if not taken:
            return
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            if "catalog" in taken:
                # The tick sends the job catalog every tick: the hours it was
                # heard say whether "the system was off" when a run was missed.
                conn.execute("INSERT INTO tick_heard (tenant_id, hour) VALUES (%s, date_trunc('hour', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC') ON CONFLICT DO NOTHING", (tenant.id,))
            for adapter in sorted(taken):
                conn.execute("INSERT INTO source_seen (tenant_id, adapter, last_ok_at, last_event_at) VALUES (%s, %s, now(), CASE WHEN %s THEN now() END) "
                             "ON CONFLICT (tenant_id, adapter) DO UPDATE SET last_ok_at = now(), "
                             "last_event_at = CASE WHEN %s THEN now() ELSE source_seen.last_event_at END",
                             (tenant.id, adapter, adapter in added, adapter in added))

    def _append_one(self, tenant: Tenant, event: Append) -> dict:
        try:
            return self._append_in(tenant, event)
        except _Refusal as refusal:
            return {"status": "refused", "reason": refusal.reason}

    def _append_in(self, tenant: Tenant, event: Append) -> dict:
        from psycopg.types.json import Jsonb

        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT retention, next_short, last_tenant_seq, next_request FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,)).fetchone()
            if row is None:
                return {"status": "refused", "reason": "tenant_not_seeded"}
            retention, next_short, tenant_seq, next_request = {**DEFAULT_RETENTION, **(row[0] or {})}, row[1], row[2], row[3]
            if event.type == "state.changed":
                # A state is information about now: what the snapshot
                # already says is not written again, whatever its key. The
                # tick sends the feed's state every tick, at a new time.
                current = conn.execute("SELECT last_seq, snapshot FROM session WHERE tenant_id = %s AND id = %s FOR UPDATE",
                                       (tenant.id, event.session_id)).fetchone()
                if current is not None and _same_state(current[1] or {}, event.payload):
                    return {"status": "unchanged", "session_id": event.session_id, "seq": current[0]}
                if current is not None and event.adapter == "feed" and _older_state(current[1] or {}, event.occurred_at):
                    # A tick's feed older than the state the session shows
                    # (two runs of the session store's run that overlapped,
                    # one late): what is now stays now.
                    return {"status": "unchanged", "stale": True, "session_id": event.session_id, "seq": current[0]}
            if event.type in CATALOG_TYPES:
                # A job's record the catalog already holds is not written
                # again, whatever its key: the tick sends every job every tick.
                if overview.unchanged(conn, tenant.id, event.type, event.payload["id"], event.payload):
                    if event.type != "schedule.removed":
                        # Its page session is marked on every record, unchanged ones too: the record that first
                        # named it may have come before the session existed (overview.mark_page_session).
                        overview.mark_page_session(conn, tenant.id, event.payload, lambda anchor: ids.session_id(tenant.id, anchor),
                                                   told=lambda **fields: self.log(event="schedule_page_session", tenant=tenant.slug, **fields))
                    found = conn.execute("SELECT last_seq FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, event.session_id)).fetchone()
                    return {"status": "unchanged", "session_id": event.session_id, "seq": found[0] if found else None}
                event.type = overview.stored_type(conn, tenant.id, event.type, event.payload["id"])
            if event.type in TRACKER_TYPES:
                # An entry the projection already holds is not written again,
                # whatever its key (the pass's word is noted on it); a pass's
                # `synced` only when it removes something or says something new.
                if event.type == "tracker.synced":
                    event.removed, same = tracker.synced_removals(conn, tenant.id, event.payload)
                else:
                    same = tracker.unchanged(conn, tenant.id, event.type, event.payload)
                if same:
                    found = conn.execute("SELECT last_seq FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, event.session_id)).fetchone()
                    return {"status": "unchanged", "session_id": event.session_id, "seq": found[0] if found else None}
            if event.type in CALENDAR_TYPES and calendar_feed.unchanged(conn, tenant.id, event.payload):
                # The list the store already holds is not written again, whatever the pass.
                found = conn.execute("SELECT last_seq FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, event.session_id)).fetchone()
                return {"status": "unchanged", "session_id": event.session_id, "seq": found[0] if found else None}
            if event.type in CONNECTION_TYPES and connection_feed.unchanged(conn, tenant.id, event.payload):
                # The catalogue the store already holds is not written again, whatever the pass.
                found = conn.execute("SELECT last_seq FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, event.session_id)).fetchone()
                return {"status": "unchanged", "session_id": event.session_id, "seq": found[0] if found else None}
            if event.type in DOCUMENT_TYPES and documents_mod.unchanged(conn, tenant.id, event.payload):
                # Every file the store already holds as it is: the reporter reads an overlapping window.
                found = conn.execute("SELECT last_seq FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, event.session_id)).fetchone()
                return {"status": "unchanged", "session_id": event.session_id, "seq": found[0] if found else None}
            if event.type in SOURCE_TYPES and sources.unchanged(conn, tenant.id, event.type, event.payload):
                # An account's reading the store already has: the tick sends every account every tick.
                found = conn.execute("SELECT last_seq FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, event.session_id)).fetchone()
                return {"status": "unchanged", "session_id": event.session_id, "seq": found[0] if found else None}
            if event.type in GOAL_TYPES and _goals_unchanged(conn, tenant.id, event.session_id, event.payload):
                # The goals the store already holds, whatever the tick's time:
                # the tick sends goals.md every tick, keyed by its words and
                # the day, and the event's time is part of its digest, so a
                # later tick's same words were refused as other content
                # (2026-12-03, exampleco) (docs/sessions.md, "Goals").
                found = conn.execute("SELECT last_seq FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, event.session_id)).fetchone()
                return {"status": "unchanged", "session_id": event.session_id, "seq": found[0] if found else None}
            seen = conn.execute("SELECT session_id, seq, event_id, digest FROM event WHERE tenant_id = %s AND source_adapter = %s AND source_key = %s",
                                (tenant.id, event.adapter, event.key)).fetchone()
            base, hops = event.key, 0
            # Goals changed back to an earlier day's words are the latest again: a new event, keyed after the one before.
            while seen is not None and event.adapter in ("feed", "catalog", "tracker", "accounts", "release", "wakes", "goals") and seen[3] != event.digest and hops < 100:
                # The feed's key names a state (lane, phrase, who moves
                # next), and a session can come back to a state it was in
                # before (the snapshot says otherwise, checked above): each
                # return is a new event, keyed after the one before it.
                event.key = f"{base}#{seen[1]}"
                seen = conn.execute("SELECT session_id, seq, event_id, digest FROM event WHERE tenant_id = %s AND source_adapter = %s AND source_key = %s",
                                    (tenant.id, event.adapter, event.key)).fetchone()
                hops += 1
            if event.key != base:
                event.event_id = ids.event_id(tenant.id, event.adapter, event.key)
            if seen is not None:
                if seen[3] == event.digest:
                    receipt = {"status": "duplicate", "duplicate": True, "session_id": seen[0], "seq": seen[1], "event_id": seen[2]}
                    if event.origin_ref:
                        # Sent before the store knew the call (docs/sessions.md,
                        # "Where work came from"): its work learns it now.
                        self._origin_ref(conn, tenant, event)
                    if event.type == "request.opened":
                        request_id = ids.request_id(tenant.id, seen[0], f"{event.adapter}|{event.key}")
                        found = conn.execute("SELECT short_id FROM request WHERE tenant_id = %s AND id = %s", (tenant.id, request_id)).fetchone()
                        if found:
                            receipt.update(request_id=request_id, short_id=f"Q-{found[0]}")
                    return receipt
                return {"status": "conflict", "reason": "same_key_other_content", "session_id": seen[0], "seq": seen[1], "event_id": seen[2]}
            now = datetime.now(timezone.utc)
            session = conn.execute("SELECT last_seq, snapshot, closed_at, kind, opened_by FROM session WHERE tenant_id = %s AND id = %s FOR UPDATE",
                                   (tenant.id, event.session_id)).fetchone()
            if session is None:
                origin = event.origin or {"assistant": "vector", "schedule": "schedule", "tracker": "tracker", "calendar": "calendar",
                                          "accounts": "accounts", "release": "release", "connections": "connections", "call": "call", "keeper": "keeper", "wakes": "wakes",
                                          "events": "events", "documents": "documents", "mail": "mail"}.get(
                    event.kind, "lead" if event.anchor.startswith("lead:") else "owner")
                conn.execute("INSERT INTO work (tenant_id, id, title, origin, goal_quote, acceptance_ref, origin_ref) VALUES (%s, %s, %s, %s, %s, %s, %s) "
                             "ON CONFLICT (tenant_id, id) DO NOTHING",
                             (tenant.id, event.work_id, event.title or "", origin, event.goal_quote, event.acceptance_ref, event.origin_ref))
                conn.execute("INSERT INTO session (tenant_id, id, work_id, kind, anchor, short_id, capabilities, opened_at, updated_at, opened_by, audience) "
                             "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                             (tenant.id, event.session_id, event.work_id, event.kind, event.anchor, next_short, Jsonb(event.capabilities or {}),
                              event.occurred_at, event.occurred_at, event.opener,
                              # The documents index's events name a founder's own account's files: owners alone (docs/sessions.md, "Documents").
                              # And a mailbox's: a founder's own mail, owners alone (docs/sessions.md, "The mailbox").
                              # And an owners-only job's page session, opened after the catalog named it (docs/pages.md, "A job's own page").
                              "owners" if event.kind in (documents_mod.KIND, mailbox_mod.KIND)
                              or overview.owners_page_anchor(conn, tenant.id, event.anchor) else "members"))
                next_short += 1
                tenant_seq += 1
                opened = {"kind": event.kind, "title": event.title, "origin": origin, "anchor": event.anchor}
                opened_key = f"open/{event.session_id}"
                self._insert_event(conn, tenant, event.session_id, 1, tenant_seq, "session.opened", event.occurred_at, {"kind": "system", "id": "store"},
                                   None, None, "store", opened_key, None, "index", retention, opened, [],
                                   hashlib.sha256(canonical(opened)).hexdigest(), ids.event_id(tenant.id, "store", opened_key), now)
                found = anchor_ref(event.anchor)
                if found is not None:
                    self._ref(conn, tenant, found[0], found[1], found[2], "session", event.session_id, "exact", event.display, event.url)
                session = (1, {}, None, event.kind, event.opener)
            elif event.opener is not None and session[4] != event.opener:
                # A device's anchor is its first account's: no one else
                # appends to it (slice 2b).
                conn.execute("UPDATE tenant SET next_short = %s, last_tenant_seq = %s WHERE id = %s", (next_short, tenant_seq, tenant.id))
                return {"status": "refused", "reason": "anchor_not_yours", "session_id": event.session_id}
            last_seq, snapshot, closed_at = session[0], session[1] or {}, session[2]
            if event.type == "state.changed":
                if _same_state(snapshot, event.payload):
                    conn.execute("UPDATE tenant SET next_short = %s, last_tenant_seq = %s WHERE id = %s", (next_short, tenant_seq, tenant.id))
                    return {"status": "unchanged", "session_id": event.session_id, "seq": last_seq}
            if event.parent_seq is not None and event.parent_seq > last_seq:
                conn.execute("UPDATE tenant SET next_short = %s, last_tenant_seq = %s WHERE id = %s", (next_short, tenant_seq, tenant.id))
                return {"status": "refused", "reason": "parent_seq_not_in_session", "session_id": event.session_id}
            attempt_id = self._attempt(conn, tenant, event) if event.attempt else None
            applied = self._apply(conn, tenant, event, last_seq + 1, now, next_request, attempt_id)
            if applied.get("skip"):
                conn.execute("UPDATE tenant SET next_short = %s, last_tenant_seq = %s WHERE id = %s", (next_short, tenant_seq, tenant.id))
                return applied["receipt"]
            next_request = applied.get("next_request", next_request)
            seq = last_seq + 1
            tenant_seq += 1
            self._insert_event(conn, tenant, event.session_id, seq, tenant_seq, event.type, event.occurred_at, event.actor, attempt_id, event.parent_seq,
                               event.adapter, event.key, event.source_url, event.cls, retention, applied.get("payload", event.payload), event.evidence,
                               event.digest, event.event_id, now)
            updates, values = ["last_seq = %s", "updated_at = GREATEST(updated_at, %s)"], [seq, event.occurred_at]
            if applied.get("ghost") is not None:
                updates.append("ghost = %s")
                values.append(Jsonb(applied["ghost"]))
            if applied.get("endpoint") is not None:
                updates.append("endpoint = %s")
                values.append(Jsonb(applied["endpoint"]))
            if event.type == "state.changed":
                snapshot = {"lane": event.payload.get("lane"), "phrase": event.payload.get("phrase"), "next_actor": event.payload.get("next_actor"),
                            "until": event.payload.get("until"), "plain": event.payload.get("plain"), "waiting_on": event.payload.get("waiting_on"),
                            "ask": event.payload.get("ask"), "owner_level": event.payload.get("owner_level"), "held": event.payload.get("held"),
                            # Whose lane triage put it in: every screen's "VECTOR is sorting this out" reads it from here.
                            "triage_lane": event.payload.get("triage_lane"),
                            "updated_at": iso(event.occurred_at), **({"flow_step": event.payload["flow_step"]} if event.payload.get("flow_step") else {})}
                updates.append("snapshot = %s")
                values.append(Jsonb(snapshot))
            if event.capabilities is not None:
                updates.append("capabilities = %s")
                values.append(Jsonb(event.capabilities))
            if event.type in ("pr.merged", "pr.closed") and closed_at is None:
                updates.append("closed_at = %s")
                values.append(event.occurred_at)
            if event.type == "attempt.started" and closed_at is not None:
                updates.append("closed_at = NULL")
            conn.execute(f"UPDATE session SET {', '.join(updates)} WHERE tenant_id = %s AND id = %s", (*values, tenant.id, event.session_id))
            if event.type in attention.FACT_TYPES:
                # The purpose line from the facts (docs/sessions.md, "Purpose").
                attention.refresh(conn, tenant.id, event.session_id, event.type, seq, now, Jsonb)
            if event.title:
                conn.execute("UPDATE work SET title = %s WHERE tenant_id = %s AND id = (SELECT work_id FROM session WHERE tenant_id = %s AND id = %s) "
                             "AND title IS DISTINCT FROM %s", (event.title, tenant.id, tenant.id, event.session_id, event.title))
            if event.origin_ref:
                self._origin_ref(conn, tenant, event)
            if event.goal_quote or event.acceptance_ref:
                conn.execute("UPDATE work SET goal_quote = COALESCE(goal_quote, %s), acceptance_ref = COALESCE(%s, acceptance_ref) "
                             "WHERE tenant_id = %s AND id = (SELECT work_id FROM session WHERE tenant_id = %s AND id = %s)",
                             (event.goal_quote, event.acceptance_ref, tenant.id, tenant.id, event.session_id))
            receipt = {"status": "appended", "duplicate": False, "session_id": event.session_id, "seq": seq, "event_id": event.event_id,
                       **applied.get("receipt", {})}
            if event.type == "ref.added":
                p = event.payload
                if not self._ref(conn, tenant, p["provider"], p["native_kind"], p["native_id"], "session", event.session_id,
                                 p.get("confidence") or "exact", p.get("display"), p.get("url")):
                    receipt["ref_conflict"] = True
            conn.execute("UPDATE tenant SET next_short = %s, last_tenant_seq = %s, next_request = %s WHERE id = %s",
                         (next_short, tenant_seq, next_request, tenant.id))
            # What the event did to other sessions (a pane another session
            # registered on), logged by the store after it.
            for later in applied.get("after", ()):
                later(conn, now)
            return receipt

    def _apply(self, conn, tenant: Tenant, event: Append, seq: int, now: datetime, next_request: int, attempt_id: str | None) -> dict:
        """What a slice-2a event does besides being logged: the session's
        ghost, a request opened, revised or withdrawn. Returns {payload (what
        is stored), receipt (added to the receipt), ghost (the session's new
        ghost), next_request, skip (not written at all)}; raises _Refusal."""
        from psycopg.types.json import Jsonb

        kind, payload = event.type, event.payload
        if kind == "ghost.assigned":
            if payload.get("seat"):
                return {}   # a review seat's ghost: on the attempt and the event, never the session's
            current = conn.execute("SELECT ghost FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, event.session_id)).fetchone()[0]
            handoff = payload.get("assigned_by") == "handoff"
            if current is not None and not (handoff and (current or {}).get("id") != payload.get("id")):
                # Kept for life: a later assignment is answered and not written; only the
                # ladder's hand-off to another model family puts a new ghost on (docs/ghosts.md).
                return {"skip": True, "receipt": {"status": "kept", "session_id": event.session_id, "ghost": (current or {}).get("id")}}
            if handoff and current:
                # The card's edge: whom it was handed off from (docs/sessions.md, "Card edges"). The old ghost's posts stay its own.
                old = (current or {}).get("id")
                channelwork.edge_row(conn, tenant, event.session_id, {"kind": "handed_off_from", "why": None,
                                                                      "to": {"kind": "ghost", "ref": old, "anchor": None, "title": ghost_name(old)}},
                                     "tick", None, "ladder", event.occurred_at, ids)
            return {"ghost": {k: payload.get(k) for k in ("id", "roster", "assigned_by", "identity_version")}}
        if kind == "correction" and payload.get("field") == "ghost":
            # The one way to change a session's ghost: a correction that names
            # a newer identity version.
            current = conn.execute("SELECT ghost FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, event.session_id)).fetchone()[0] or {}
            try:
                ghost = json.loads(payload.get("value") or "")
            except ValueError:
                raise _Refusal("ghost_correction_not_valid") from None
            if (not isinstance(ghost, dict) or set(ghost) != {"id", "roster", "assigned_by", "identity_version"} or ghost["id"] not in self.config.ghost_ids
                    or ghost["assigned_by"] not in GHOST_ASSIGNED_BY or not isinstance(ghost["identity_version"], str)
                    or not re.fullmatch(r"[0-9a-f]{40}|unknown", ghost["identity_version"]) or not isinstance(ghost["roster"], str)
                    or ghost["identity_version"] == current.get("identity_version")):
                raise _Refusal("ghost_correction_not_valid")
            return {"ghost": ghost}
        if kind == "ticket.given":
            # Once per run: what the run's prompt gave the ghost, kept on its row
            # (class sensitive), never in the event (docs/sessions.md, "The ticket a ghost was given").
            run_id = payload.get("run_id")
            if not isinstance(run_id, int) or isinstance(run_id, bool) or run_id < 1 or not isinstance(payload.get("text"), str):
                raise _Refusal("ticket_given_not_valid")
            title, text, contract = payload.get("title"), payload["text"], payload.get("contract")
            digest = hashlib.sha256(canonical({"title": title, "text": text, "contract": contract})).hexdigest()
            if conn.execute("SELECT 1 FROM ticket_text WHERE tenant_id = %s AND session_id = %s AND run_id = %s",
                            (tenant.id, event.session_id, run_id)).fetchone():
                raise _Refusal("ticket_given_already")
            conn.execute("INSERT INTO ticket_text (tenant_id, session_id, run_id, title, body, contract, sha256, created_at) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", (tenant.id, event.session_id, run_id, title, text, contract, digest, now))
            return {"payload": {"run_id": run_id, "chars": len(text), "sha256": digest}}
        if kind == "request.opened":
            expires = parse_time(payload["expires_at"])
            if expires is None or not now < expires <= now + timedelta(seconds=MAX_REQUEST_SECONDS + 60):
                raise _Refusal("request_expiry_not_valid")
            request_id = ids.request_id(tenant.id, event.session_id, f"{event.adapter}|{event.key}")
            short = next_request
            stored = {k: v for k, v in payload.items() if k != "detail"}
            stored.update(request_id=request_id, short_id=f"Q-{short}", version=1)
            conn.execute(
                "INSERT INTO request (tenant_id, id, short_id, session_id, attempt_id, requester, source_adapter, version, category, question, detail, scope, "
                "cost, audience, options, recommendation, why, eligible, expires_at, continue_work, opened_seq, created_at, updated_at, schedule, checked, pick_why, "
                "look) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (tenant.id, request_id, short, event.session_id, attempt_id, Jsonb(event.actor), event.adapter, payload["category"], payload["question"],
                 payload.get("detail"), payload.get("scope"), Jsonb(payload["cost"]) if payload.get("cost") else None,
                 Jsonb(payload["audience"]) if payload.get("audience") else None, Jsonb(payload["options"]), payload.get("recommendation"), payload.get("why"),
                 Jsonb(payload["eligible"]), expires, bool(payload.get("continue")), seq, now, now,
                 Jsonb(payload["schedule"]) if payload.get("schedule") else None, payload.get("checked"), payload.get("pick_why"),
                 Jsonb(_own_look(tenant, payload["look"])) if payload.get("look") else None))
            return {"payload": stored, "next_request": short + 1, "receipt": {"request_id": request_id, "short_id": f"Q-{short}"}}
        if kind in ("request.revised", "request.withdrawn"):
            row = conn.execute("SELECT session_id, source_adapter, state, short_id, version, category, options, eligible, created_at, question, "
                               "recommendation FROM request WHERE tenant_id = %s AND id = %s FOR UPDATE", (tenant.id, payload["request_id"])).fetchone()
            if row is None or row[0] != event.session_id:
                raise _Refusal("request_not_in_this_session")
            if row[1] != event.adapter:
                raise _Refusal("request_not_this_writers")
            if row[2] != "open":
                raise _Refusal("request_not_open")
            if kind == "request.withdrawn":
                conn.execute("UPDATE request SET state = 'withdrawn', updated_at = %s WHERE tenant_id = %s AND id = %s", (now, tenant.id, payload["request_id"]))
                return {"payload": {**payload, "short_id": f"Q-{row[3]}"}}
            category = payload.get("category") or row[5]
            options = payload.get("options") or row[6]
            recommendation = payload["recommendation"] if "recommendation" in payload else row[10]
            if recommendation is not None and recommendation not in {o["id"] for o in options}:
                raise _Refusal("request_recommendation_not_an_option")
            try:
                eligible = reserved_check(category, options, payload.get("eligible") or (row[7] if category not in RESERVED else None))
            except Invalid as invalid:
                raise _Refusal(invalid.reason) from None
            sets = {"category": category, "options": Jsonb(options), "eligible": Jsonb(eligible), "recommendation": recommendation}
            for key, column in (("question", "question"), ("detail", "detail"), ("scope", "scope"), ("why", "why"), ("checked", "checked"),
                                ("pick_why", "pick_why")):
                if key in payload:
                    sets[column] = payload[key]
            for key in ("cost", "audience", "schedule"):
                if key in payload:
                    sets[key] = Jsonb(payload[key]) if payload[key] else None
            if "look" in payload:
                look = payload["look"] or None
                if look and any(item.get("option") is not None and item["option"] not in {o["id"] for o in options} for item in look):
                    raise _Refusal("request_look_option_not_an_option")
                sets["look"] = Jsonb(_own_look(tenant, look)) if look else None
            if "continue" in payload:
                sets["continue_work"] = bool(payload["continue"])
            if payload.get("expires_at") is not None:
                expires = parse_time(payload["expires_at"])
                if expires is None or not now < expires <= row[8] + timedelta(seconds=MAX_REQUEST_SECONDS + 60):
                    raise _Refusal("request_expiry_not_valid")
                sets["expires_at"] = expires
            version = row[4] + 1
            assignments = ", ".join(f"{column} = %s" for column in sets)
            conn.execute(f"UPDATE request SET {assignments}, version = %s, updated_at = %s WHERE tenant_id = %s AND id = %s",
                         (*sets.values(), version, now, tenant.id, payload["request_id"]))
            stored = {k: v for k, v in payload.items() if k != "detail"}
            stored.update(short_id=f"Q-{row[3]}", version=version, eligible=eligible)
            return {"payload": stored}
        if kind == "session.registered":
            return self._register(conn, tenant, event, now)
        if kind == "artifact.recorded":
            return self._artifact(conn, tenant, event, seq, attempt_id)
        if kind in CATALOG_TYPES:
            return overview.apply(conn, tenant.id, kind, event.session_id, seq, payload, event.occurred_at, now, Jsonb,
                                  session_of=lambda anchor: ids.session_id(tenant.id, anchor),
                                  told=lambda **fields: self.log(event="schedule_page_session", tenant=tenant.slug, **fields))
        if kind in TRACKER_TYPES:
            return {"payload": tracker.apply(conn, tenant.id, kind, event.session_id, seq, payload, now, Jsonb, event.removed)}
        if kind in CALENDAR_TYPES:
            return {"payload": calendar_feed.apply(conn, tenant.id, event.session_id, seq, payload, now, Jsonb)}
        if kind in CONNECTION_TYPES:
            return {"payload": connection_feed.apply(conn, tenant.id, event.session_id, seq, payload, now, Jsonb)}
        if kind in DOCUMENT_TYPES:
            return {"payload": documents_mod.apply(conn, tenant.id, event.session_id, seq, payload, now)}
        return {}

    def _register(self, conn, tenant: Tenant, event: Append, now: datetime) -> dict:
        """A person's coding session on a pane (slice 2b): the pane's
        generation goes up, a session registered there before is superseded
        and its queued notes go stale, and this session's endpoint names the
        new generation. A Herdr pane takes mail only through a registered
        engine session, never by pane id alone."""
        payload, endpoint = event.payload, event.payload.get("endpoint") or {}
        if not payload.get("engine") or not payload.get("engine_session") or not all(endpoint.get(k) for k in ("adapter", "machine_id", "pane_id")):
            raise _Refusal("registration_needs_engine_and_endpoint")
        if endpoint.get("generation") is not None:
            raise _Refusal("generation_is_the_stores")
        if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", payload["engine_session"]):
            raise _Refusal("engine_session_not_a_uuid")
        scheme, _, rest = event.anchor.partition(":")
        if scheme in ENGINES and (payload["engine"] != scheme or payload["engine_session"] != rest.split("/", 1)[1]):
            raise _Refusal("engine_session_not_the_anchors")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", endpoint["machine_id"]) or not re.fullmatch(r"[A-Za-z0-9%][A-Za-z0-9._:%-]{0,63}",
                                                                                                             endpoint["pane_id"]):
            raise _Refusal("endpoint_not_valid")
        generation = conn.execute("INSERT INTO endpoint_gen (tenant_id, machine_id, pane_id, generation) VALUES (%s, %s, %s, 1) "
                                  "ON CONFLICT (tenant_id, machine_id, pane_id) DO UPDATE SET generation = endpoint_gen.generation + 1 "
                                  "RETURNING generation", (tenant.id, endpoint["machine_id"], endpoint["pane_id"])).fetchone()[0]
        others = conn.execute("UPDATE registration SET state = 'superseded', updated_at = %s WHERE tenant_id = %s AND machine_id = %s AND pane_id = %s "
                              "AND state = 'active' AND session_id <> %s RETURNING session_id, generation",
                              (now, tenant.id, endpoint["machine_id"], endpoint["pane_id"], event.session_id)).fetchall()
        conn.execute("INSERT INTO registration (tenant_id, session_id, registered_by, engine, engine_session, adapter, machine_id, pane_id, generation, "
                     "state, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'active', %s, %s) "
                     "ON CONFLICT (tenant_id, session_id) DO UPDATE SET engine = EXCLUDED.engine, engine_session = EXCLUDED.engine_session, "
                     "adapter = EXCLUDED.adapter, machine_id = EXCLUDED.machine_id, pane_id = EXCLUDED.pane_id, generation = EXCLUDED.generation, "
                     "state = 'active', updated_at = EXCLUDED.updated_at",
                     (tenant.id, event.session_id, event.opener, payload["engine"], payload["engine_session"], endpoint["adapter"], endpoint["machine_id"],
                      endpoint["pane_id"], generation, now, now))
        new_endpoint = {"adapter": endpoint["adapter"], "machine_id": endpoint["machine_id"], "pane_id": endpoint["pane_id"], "generation": generation}

        def after(conn, now, session_id=event.session_id, others=others):
            self._stale(conn, tenant, session_id, generation, now)
            for other, old in others:
                self._message_event(conn, tenant, other, "endpoint.changed", f"endpoint/{other}/{generation}",
                                    {"state": "superseded", "generation": old, "machine_id": endpoint["machine_id"], "pane_id": endpoint["pane_id"],
                                     "by_session": session_id}, now)
                self._stale(conn, tenant, other, None, now)
                conn.execute("UPDATE session SET endpoint = NULL WHERE tenant_id = %s AND id = %s", (tenant.id, other))

        return {"payload": {**payload, "endpoint": new_endpoint}, "endpoint": new_endpoint, "after": (after,),
                "receipt": {"generation": generation}}

    def _artifact(self, conn, tenant: Tenant, event: Append, seq: int, attempt_id: str | None) -> dict:
        """A file a run stored in the agent-media bucket, from the receipt's
        Media section (slice 2b): only under this company's own prefix, and
        only in the bucket the store reads, when it reads one."""
        payload = event.payload
        for key in ("bucket", "key", "name", "kind", "bytes"):
            if payload.get(key) in (None, ""):
                raise _Refusal(f"artifact_needs_{key}")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", payload["bucket"]):
            raise _Refusal("artifact_bucket_not_valid")
        if self.config.media is not None and payload["bucket"] != self.config.media.bucket:
            raise _Refusal("artifact_bucket_not_known")
        parts = payload["key"].split("/")
        if len(parts) != 3 or parts[0] != tenant.slug or parts[2] != payload["name"] or not re.fullmatch(r"[0-9]{1,20}-[0-9]{1,3}", parts[1]) \
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}(\.[a-z0-9_-]{1,10}){1,2}", payload["name"]):
            raise _Refusal("artifact_key_not_this_companys")
        if payload["bytes"] <= 0 or (payload.get("sha256") is not None and not _SHA_RE.fullmatch(payload["sha256"])):
            raise _Refusal("artifact_not_valid")
        artifact_id = ids.artifact_id(tenant.id, payload["bucket"], payload["key"])
        conn.execute("INSERT INTO artifact (tenant_id, id, session_id, attempt_id, bucket, key, name, kind, bytes, sha256, recorded_seq) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                     (tenant.id, artifact_id, event.session_id, attempt_id, payload["bucket"], payload["key"], payload["name"], payload["kind"],
                      payload["bytes"], payload.get("sha256"), seq))
        return {"payload": {**payload, "artifact_id": artifact_id}, "receipt": {"artifact_id": artifact_id}}

    def _insert_event(self, conn, tenant, session_id, seq, tenant_seq, kind, occurred, actor, attempt_id, parent_seq, adapter, key, url, cls,
                      retention, payload, evidence, digest, event_id, now) -> None:
        from psycopg.types.json import Jsonb

        expires = now + timedelta(days=retention.get(f"{cls}_days", DEFAULT_RETENTION[f"{cls}_days"]))
        conn.execute("INSERT INTO event (event_id, seq, tenant_seq, type, occurred_at, recorded_at, actor, attempt_id, parent_seq, source_adapter, "
                     "source_key, source_url, class, expires_at, payload, evidence, tenant_id, session_id, digest) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     (event_id, seq, tenant_seq, kind, occurred, now, Jsonb(actor), attempt_id, parent_seq, adapter, key, url, cls, expires,
                      Jsonb(payload), Jsonb(evidence), tenant.id, session_id, digest))
        conn.execute("UPDATE session SET last_seq = %s WHERE tenant_id = %s AND id = %s", (seq, tenant.id, session_id))
        conn.execute("SELECT pg_notify('ses_events', %s)", (f"{tenant.id}:{session_id}:{seq}",))

    def _attempt(self, conn, tenant: Tenant, event: Append) -> str:
        from psycopg.types.json import Jsonb

        a = event.attempt
        exists = conn.execute("SELECT 1 FROM attempt WHERE tenant_id = %s AND id = %s", (tenant.id, a["id"])).fetchone()
        started = parse_time(a.get("started_at")) if a.get("started_at") else (event.occurred_at if event.type == "attempt.started" else None)
        ended = parse_time(a.get("ended_at")) if a.get("ended_at") else (event.occurred_at if event.type in ("attempt.finished", "attempt.cancelled") else None)
        outcome = a.get("outcome") or ("cancelled" if event.type == "attempt.cancelled" else None)
        if exists is None:
            previous = conn.execute("SELECT id FROM attempt WHERE tenant_id = %s AND session_id = %s ORDER BY created_at DESC, id DESC LIMIT 1",
                                    (tenant.id, event.session_id)).fetchone()
            conn.execute("INSERT INTO attempt (tenant_id, id, session_id, native, mode, engine, model, account, revision, started_at, ended_at, outcome, "
                         "limits, used, previous_attempt_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (tenant.id, a["id"], event.session_id, a["native"], a.get("mode"), a.get("engine"), a.get("model"), a.get("account"),
                          a.get("revision"), started, ended, outcome, Jsonb(a["limits"]) if a.get("limits") else None,
                          Jsonb(a["used"]) if a.get("used") else None, previous[0] if previous else None))
            if a["native"].startswith("ghrun:"):
                self._ref(conn, tenant, "github", "run", a["native"][6:], "attempt", a["id"], "exact", None, None)
        else:
            conn.execute("UPDATE attempt SET mode = COALESCE(%s, mode), engine = COALESCE(%s, engine), model = COALESCE(%s, model), "
                         "account = COALESCE(%s, account), revision = COALESCE(%s, revision), started_at = COALESCE(started_at, %s), "
                         "ended_at = COALESCE(%s, ended_at), outcome = COALESCE(%s, outcome), limits = COALESCE(%s, limits), used = COALESCE(%s, used) "
                         "WHERE tenant_id = %s AND id = %s",
                         (a.get("mode"), a.get("engine"), a.get("model"), a.get("account"), a.get("revision"), started, ended, outcome,
                          Jsonb(a["limits"]) if a.get("limits") else None, Jsonb(a["used"]) if a.get("used") else None, tenant.id, a["id"]))
        return a["id"]

    def _ref(self, conn, tenant, provider, native_kind, native_id, entity_type, entity_id, confidence, display, url) -> bool:
        """Record a provider's id for an entity. Matches come only from
        recorded keys: the first mapping stands, and a second one that
        names another entity is not made (False)."""
        conn.execute("INSERT INTO provider_ref (tenant_id, provider, native_kind, native_id, entity_type, entity_id, confidence, display, url) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                     (tenant.id, provider, native_kind, native_id, entity_type, entity_id, confidence, display, url))
        row = conn.execute("SELECT entity_type, entity_id FROM provider_ref WHERE tenant_id = %s AND provider = %s AND native_kind = %s AND native_id = %s",
                           (tenant.id, provider, native_kind, native_id)).fetchone()
        if row is not None and (row[0], row[1]) == (entity_type, entity_id):
            if display or url:
                conn.execute("UPDATE provider_ref SET display = COALESCE(%s, display), url = COALESCE(%s, url) WHERE tenant_id = %s AND provider = %s "
                             "AND native_kind = %s AND native_id = %s", (display, url, tenant.id, provider, native_kind, native_id))
            return True
        self.log(event="ref", decision="conflict", tenant=tenant.slug, provider=provider, native_kind=native_kind)
        return False

    # -- reading -------------------------------------------------------------
    def member_role(self, tenant: Tenant, sub: str) -> str | None:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT role FROM member WHERE tenant_id = %s AND sub = %s", (tenant.id, sub)).fetchone()
        return row[0] if row else None

    def tenants_of(self, sub: str) -> list:
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SET LOCAL ROLE sessions_app")
            rows = conn.execute("SELECT slug, role FROM tenants_of(%s)", (sub,)).fetchall()
        return [{"slug": slug, "role": role} for slug, role in rows]

    @staticmethod
    def _origin_ref(conn, tenant: Tenant, event: Append) -> None:
        """A work item opened before the store knew where it came from (an
        older store took its records without it) gets its call once, from
        any later record that carries it; a reference it has stays."""
        conn.execute("UPDATE work SET origin = 'call', origin_ref = %s WHERE tenant_id = %s AND id = %s AND origin_ref IS NULL",
                     (event.origin_ref, tenant.id, event.work_id))

    @staticmethod
    def _session_row(tenant: Tenant, row) -> dict:
        capabilities = row[6] or {}
        waits_for, mover = _waits(row[1], row[3] or {})
        # A waiting card's question, who it waits on, the recommended answer and when it closes
        # (docs/sessions.md, "The question a card asks"): only on a card that waits, else no key,
        # so a screen still reads the snapshot's own `held`.
        held = questions.held_of((row[3] or {}).get("lane"), row[3] or {}, mover) if row[10] is None and row[1] in attention.PURPOSE_KINDS else None
        return {
            "session_id": row[0], "short_id": f"GS-{row[2]}", "address": f"{tenant.slug}/{row[0]}", "kind": row[1],
            "title": row[14] or overview.untitled(row[1], row[2]),
            "snapshot": row[3] or {}, "ghost": row[5], "last_seq": row[4], "updated_at": iso(row[11]), "opened_at": iso(row[9]), "closed_at": iso(row[10]),
            "capabilities_summary": {name: (entry or {}).get("state") for name, entry in capabilities.items()},
            # docs/sessions.md, "Purpose" and "Cards": the goal, the state and
            # the stage the facts allow; and, when it asks a choice, the card.
            "purpose": attention.public(row[18]), "card": attention.card_for_session(row[3], row[18]),
            # Whether it is a card on the Board at all (work toward a result, never a job's or
            # VECTOR's standing session), and what it waits for and who moves it next
            # (docs/sessions.md, "Command Center": waitwords.py).
            "on_board": row[1] in attention.PURPOSE_KINDS,
            "waits_for": waits_for, "mover": mover, **({"held": held} if held else {}),
        }

    def sessions(self, tenant: Tenant, lane=None, kind=None, q=None, updated_after=None, limit=50, cursor=None, role=None) -> dict:
        where, values = ["s.tenant_id = %s"], [tenant.id]
        if not overview.owner_sees(role):
            # An owners-only job's session is listed for owners alone (docs/schedules.md, "Owners only").
            where.append("s.audience = 'members'")
        if lane:
            where.append("s.snapshot->>'lane' = %s")
            values.append(lane)
        if kind:
            where.append("s.kind = %s")
            values.append(kind)
        else:
            # A tracker's index session is the anchor its items are logged
            # under, not work anyone does: it is listed only when asked for
            # by kind, so no screen shows "Tracker: BROMI" as a session.
            # Nor the card keeper's or the calendar's standing sessions: state, not work (decided 2026-12-02,
            # when "The card keeper" stood on the owner's Board under "Waiting on something"); nor a channel's.
            where.append("s.kind NOT IN ('tracker', 'accounts', 'release', 'connections', 'call', 'pages', 'wakes', 'keeper', 'calendar', 'line', 'emoji', 'goals', 'events', 'documents', 'mail')")
        if q:
            short = _SHORT_RE.fullmatch(q)
            if short:
                where.append("s.short_id = %s")
                values.append(int(short.group(1)))
            else:
                where.append("w.title ILIKE %s ESCAPE '\\'")
                values.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        if updated_after is not None:
            where.append("s.updated_at > %s")
            values.append(updated_after)
        if cursor is not None:
            where.append("(s.updated_at, s.id) < (%s, %s)")
            values.extend(cursor)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute(f"SELECT {_SESSION_COLUMNS} FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                                f"WHERE {' AND '.join(where)} ORDER BY s.updated_at DESC, s.id DESC LIMIT %s", (*values, limit + 1)).fetchall()
            seen = conn.execute("SELECT adapter, last_ok_at, last_event_at FROM source_seen WHERE tenant_id = %s ORDER BY adapter", (tenant.id,)).fetchall()
            # Which model writes and reviews each (docs/sessions.md, "Which model").
            models = waitwords.models_of(conn, tenant.id, [row[0] for row in rows[:limit]])
        sources = []
        for adapter, last_ok, last_event in seen:
            interval = STALE_AFTER_SECONDS.get(adapter)
            sources.append({"adapter": adapter, "last_ok_at": iso(last_ok), "last_event_at": iso(last_event),
                            "stale_after": iso(last_ok + timedelta(seconds=interval)) if interval else None})
        more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = None
        if more and rows:
            last = rows[-1]
            next_cursor = base64.urlsafe_b64encode(json.dumps([last[11].isoformat(), last[0]]).encode()).decode().rstrip("=")
        listed = [{**self._session_row(tenant, row), **(models.get(row[0]) or {})} for row in rows]
        # Cards waiting on the same person for the same decision, as one group with a count (this page's).
        return {"schema": SCHEMA, "sessions": listed, "next": next_cursor, "sources": sources, "held_groups": questions.groups(listed)}

    def call(self, tenant: Tenant, date: str) -> dict:
        """One founders' call and everything that came out of it, with where
        each stands: the tracker's items labelled `meeting:<date>` (the
        wrap-up files them so, metadata only), and every session whose work
        came from that call (`origin_ref`) or from one of those items (a
        Plane item's anchor), each with its last pull request. Nothing of
        the call's words: those stay in the tracker."""
        label, prefix = f"meeting:{date}", f"meeting/{date}/"
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            entries = conn.execute("SELECT tracker, project, native_id, record, removed_at, session_id FROM tracker_entry "
                                   "WHERE tenant_id = %s AND what = 'item' AND record->'labels' ? %s ORDER BY project, native_id",
                                   (tenant.id, label)).fetchall()
            anchors = [f"plane:{e[2]}" for e in entries if e[0] == "plane"]
            rows = conn.execute(f"SELECT {_SESSION_COLUMNS} FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                                "WHERE s.tenant_id = %s AND (w.origin_ref LIKE %s OR s.anchor = ANY(%s)) ORDER BY s.opened_at, s.id LIMIT 200",
                                (tenant.id, prefix + "%", anchors)).fetchall()
            # What was said and made in the call, as its own session's events (calls.py).
            call_session = ids.session_id(tenant.id, f"{calls.ANCHOR_PREFIX}{date}")
            said, made = calls.items(conn, tenant.id, call_session), calls.pages(conn, tenant.id, call_session)
            pulls = {r[0]: (r[1], r[2]) for r in conn.execute(
                "SELECT DISTINCT ON (session_id) session_id, type, payload FROM event WHERE tenant_id = %s AND session_id = ANY(%s) "
                "AND type IN ('pr.opened', 'pr.merged', 'pr.closed') ORDER BY session_id, seq DESC", (tenant.id, [r[0] for r in rows])).fetchall()}
        by_anchor = {row[12]: row[0] for row in rows}
        items = []
        for tracker_kind, project, native, record, removed, _session in entries:
            record = record or {}
            items.append({"tracker": tracker_kind, "project": project, "ref": record.get("ref"), "title": record.get("title"), "state": record.get("state"),
                          "group": record.get("group"), "url": record.get("url"), "removed": removed is not None,
                          "session_id": by_anchor.get(f"plane:{native}") if tracker_kind == "plane" else None})
        work = []
        for row in rows:
            out = self._session_row(tenant, row)
            ref = row[19]
            out["origin"] = {"kind": row[15], "ref": ref, "line": int(ref.rsplit("/L", 1)[1]) if ref else None}
            kind, payload = pulls.get(row[0], (None, None))
            out["pull_request"] = ({"state": {"pr.opened": "open", "pr.merged": "merged", "pr.closed": "closed"}[kind], "display": (payload or {}).get("display"),
                                    "url": (payload or {}).get("url"), "title": (payload or {}).get("title")} if kind else None)
            work.append(out)
        return {"schema": SCHEMA, "call": {"date": date, "label": label, "company": tenant.slug, "session_id": call_session}, "items": items,
                "work": work, "said": said, "pages": made}

    def session(self, tenant: Tenant, session_id: str) -> dict | None:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute(f"SELECT {_SESSION_COLUMNS} FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                               "WHERE s.tenant_id = %s AND s.id = %s", (tenant.id, session_id)).fetchone()
            if row is None:
                return None
            attempts = conn.execute("SELECT id, native, mode, engine, model, account, revision, started_at, ended_at, outcome, limits, used, "
                                    "previous_attempt_id FROM attempt WHERE tenant_id = %s AND session_id = %s ORDER BY created_at, id",
                                    (tenant.id, session_id)).fetchall()
            attempt_ids = [a[0] for a in attempts]
            refs = conn.execute("SELECT provider, native_kind, native_id, entity_type, entity_id, confidence, display, url FROM provider_ref "
                                "WHERE tenant_id = %s AND entity_id = ANY(%s) ORDER BY created_at, provider, native_kind, native_id",
                                (tenant.id, [session_id, row[13], *attempt_ids])).fetchall()
            said = transcripts.state_of(conn, tenant.id, session_id, datetime.now(timezone.utc), self._transcript_days(conn, tenant))
            # The way back to the pages its ticket was made from (docs/pages.md, "Links").
            made_from = pages.pages_of_session(conn, tenant.id, [r[6] for r in refs if r[0] in ("github", "plane") and r[6]]
                                               + [r[2] for r in refs if r[0] == "plane" and r[1] == "ref"])
        out = self._session_row(tenant, row)
        out.update({
            "schema": SCHEMA, "anchor": row[12], "endpoint": row[7], "parent_session_id": row[8], "capabilities": row[6] or {},
            "work": {"work_id": row[13], "title": row[14], "origin": row[15], "goal_quote": row[16], "acceptance_ref": row[17], "origin_ref": row[19]},
            "attempts": [{"attempt_id": a[0], "native": a[1], "mode": a[2], "engine": a[3], "model": a[4], "account": a[5], "revision": a[6],
                          "started_at": iso(a[7]), "ended_at": iso(a[8]), "outcome": a[9], "limits": a[10], "used": a[11], "previous_attempt_id": a[12]}
                         for a in attempts],
            "provider_refs": [{"provider": r[0], "native_kind": r[1], "native_id": r[2], "entity_type": r[3], "entity_id": r[4], "confidence": r[5],
                               "display": r[6], "url": r[7]} for r in refs],
            # Where its transcript stands (docs/sessions.md, "Transcripts"): counts and words, never a line.
            "transcript": said,
            "pages": made_from,
        })
        return out

    def resolve(self, tenant: Tenant, ref: str) -> str | None:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)

            def by_ref(provider, kinds, value, display=False):
                column = "lower(display) = lower(%s)" if display else "native_id = %s"
                row = conn.execute(f"SELECT entity_type, entity_id FROM provider_ref WHERE tenant_id = %s AND provider = %s AND native_kind = ANY(%s) "
                                   f"AND {column} ORDER BY created_at DESC LIMIT 1", (tenant.id, provider, list(kinds), value)).fetchone()
                if row is None:
                    return None
                if row[0] == "session":
                    return row[1]
                if row[0] == "attempt":
                    found = conn.execute("SELECT session_id FROM attempt WHERE tenant_id = %s AND id = %s", (tenant.id, row[1])).fetchone()
                    return found[0] if found else None
                found = conn.execute("SELECT id FROM session WHERE tenant_id = %s AND work_id = %s ORDER BY opened_at, id LIMIT 1",
                                     (tenant.id, row[1])).fetchone()
                return found[0] if found else None

            if ids.ID_RE.fullmatch(ref) and ref.startswith("ses_"):
                row = conn.execute("SELECT id FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, ref)).fetchone()
                return row[0] if row else None
            short = _SHORT_RE.fullmatch(ref)
            if short:
                row = conn.execute("SELECT id FROM session WHERE tenant_id = %s AND short_id = %s", (tenant.id, int(short.group(1)))).fetchone()
                return row[0] if row else None
            if _REPO_REF_RE.fullmatch(ref):
                return by_ref("github", ("issue",), ref, display=True) or by_ref("github", ("pr",), ref, display=True)
            match = _PLANE_REF_RE.fullmatch(ref)
            if match:
                return by_ref("plane", ("ref",), match.group(1)) or by_ref("plane", ("item",), match.group(1), display=True)
            if ref.startswith("plane:"):
                return by_ref("plane", ("item",), ref[6:])
            match = _BRODEC_REF_RE.fullmatch(ref)
            if match:
                return by_ref("brodec", ("job",), match.group(1))
            match = _LEAD_REF_RE.fullmatch(ref)
            if match:
                return by_ref("lead", ("request", "intake", "ref"), match.group(1))
        return None

    @staticmethod
    def _event(row) -> dict:
        return {"event_id": row[0], "session_id": row[16], "seq": row[1], "tenant_seq": row[2], "type": row[3], "occurred_at": iso(row[4]),
                "recorded_at": iso(row[5]), "actor": row[6], "attempt_id": row[7], "parent_seq": row[8],
                "source": {"adapter": row[9], "key": row[10], "url": row[11]}, "class": row[12], "expires_at": iso(row[13]), "payload": row[14],
                "evidence": row[15]}

    def events(self, tenant: Tenant, session_id: str, after: int, limit: int) -> dict | None:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            if conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone() is None:
                return None
            rows = conn.execute(f"SELECT {_EVENT_COLUMNS} FROM event WHERE tenant_id = %s AND session_id = %s AND seq > %s ORDER BY seq LIMIT %s",
                                (tenant.id, session_id, after, limit)).fetchall()
        events = [self._event(row) for row in rows]
        return {"schema": SCHEMA, "events": events, "next": events[-1]["seq"] if len(events) == limit else None}

    def schedule_digest(self, tenant: Tenant, data: dict) -> tuple:
        """Keep an owners-only job's digest (checked by check_schedule_digest):
        only for a job of the catalog that is owners-only now; each run's
        once (the same again is `kept`)."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT definition, removed_at FROM schedule WHERE tenant_id = %s AND id = %s", (tenant.id, data["schedule"])).fetchone()
            if row is None or row[1] is not None:
                return 404, error("not_found", "No such job in the catalog.")
            definition = row[0] or {}
            keep_days = definition.get("keep_days") if isinstance(definition.get("keep_days"), int) and not isinstance(definition.get("keep_days"), bool) else 0
            if definition.get("audience") != "owners" and not 1 <= keep_days <= 365:
                # Never a way to put text beside a job whose digest is its issue.
                return 409, error("not_owners_only", "This job is neither owners-only nor kept only so long: its digest is its issue.")
            keep_until = now + timedelta(days=keep_days) if keep_days else None
            made = conn.execute("INSERT INTO schedule_digest (tenant_id, schedule_id, run_id, run_attempt, title, body, digest_url, written_at, keep_until) "
                                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING run_id",
                                (tenant.id, data["schedule"], data["run_id"], data["run_attempt"], data["title"], data["body"], data.get("digest_url"),
                                 now, keep_until)).fetchone()
        return 200, {"schema": SCHEMA, "status": "written" if made else "kept"}

    def line_status(self, tenant: Tenant, repo: str, role) -> dict:
        """A repository's line of work's Status (linestatus.py)."""
        hidden = self.hidden_sessions(tenant, role)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            return linestatus.status(conn, tenant.id, repo, hidden, datetime.now(timezone.utc))

    def hidden_sessions(self, tenant: Tenant, role) -> frozenset:
        """The owners-only sessions `role` may not see (overview.hidden_sessions)."""
        if overview.owner_sees(role):
            return frozenset()
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            return overview.hidden_sessions(conn, tenant.id, role)

    def changes(self, tenant: Tenant, after: int, limit: int = 500, role="owner") -> dict:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT session_id, seq, type, tenant_seq FROM event WHERE tenant_id = %s AND tenant_seq > %s ORDER BY tenant_seq LIMIT %s",
                                (tenant.id, after, limit)).fetchall()
            hidden = overview.hidden_sessions(conn, tenant.id, role)
        changes = [{"session_id": r[0], "seq": r[1], "type": r[2], "tenant_seq": r[3]} for r in rows if r[0] not in hidden]
        return {"schema": SCHEMA, "changes": changes, "next": rows[-1][3] if len(rows) == limit else None}

    # -- out to Slack or Discord (docs/sessions.md, "Out to Slack or Discord") ---

    def notify_take(self, tenant: Tenant, limit: int = 20) -> list:
        """The messages due now, for the company's account broker to post:
        taken (offered again if no answer comes in outbound.TAKE_SECONDS),
        each with the founder's sub and the message the store made."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("UPDATE notify_out SET state = 'queued', taken_at = NULL WHERE tenant_id = %s AND state = 'taken' "
                         "AND taken_at < now() - make_interval(secs => %s)", (tenant.id, outbound.TAKE_SECONDS))
            rows = conn.execute("SELECT out_id, sub, kind, items, channel FROM notify_out WHERE tenant_id = %s AND state = 'queued' AND due_at <= now() "
                                "ORDER BY due_at, out_id LIMIT %s FOR UPDATE SKIP LOCKED", (tenant.id, limit)).fetchall()
            if rows:
                conn.execute("UPDATE notify_out SET state = 'taken', taken_at = now(), attempts = attempts + 1 WHERE tenant_id = %s AND out_id = ANY(%s)",
                             (tenant.id, [r[0] for r in rows]))
            # Each line as the founder's card says it now: a retried message
            # never repeats an expiry that has passed (found in the lab on
            # 2026-12-01: a digest built at 1:00 still said "expires 09:24"
            # when it got through at 2:23). A company-level message (no
            # founder: must-see, a test) names no expiry.
            fresh = {}
            for sub in {r[1] for r in rows if r[1] is not None}:
                fresh[sub] = {n["open"]: n["because"] for n in notices_live(conn, tenant, sub)}
        name = tenant.name or tenant.slug
        # `sub` null: the company's own channel. `channel`: the one channel a test goes to.
        return [{"out_id": r[0], "sub": r[1], "kind": r[2], **({"channel": r[4]} if r[4] else {}),
                 "message": outbound.message(name, r[2], [outbound.refresh(i, fresh.get(r[1], {})) for i in (r[3] or [])], self.config.notify_link_base)}
                for r in rows]

    def notify_held(self, tenant: Tenant, company: list, held: list) -> None:
        """The broker's word with a take: the company's channels (its
        `channel` setting) and which of them it holds an address for. A
        channel no longer the company's is marked so."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            for connection in company:
                conn.execute("INSERT INTO notify_channel (tenant_id, connection, company, held, seen_at) VALUES (%s, %s, true, %s, now()) "
                             "ON CONFLICT (tenant_id, connection) DO UPDATE SET company = true, held = EXCLUDED.held, seen_at = now()",
                             (tenant.id, connection, connection in held))
            conn.execute("UPDATE notify_channel SET company = false, held = false WHERE tenant_id = %s AND company AND NOT (connection = ANY(%s))",
                         (tenant.id, company))

    def notify_channels(self, tenant: Tenant) -> dict:
        """Each notice channel's delivery health, as the store keeps it, for
        the broker's Connections rows (a restart starts from this count)."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT connection, failures, last_ok, last_refused, why FROM notify_channel WHERE tenant_id = %s", (tenant.id,)).fetchall()
        return {r[0]: {"failures": r[1], "last_ok": iso(r[2]), "last_refused": iso(r[3]), "why": r[4]} for r in rows}

    def notify_channel_result(self, tenant: Tenant, channels: dict) -> None:
        """One message's outcome on each channel: a failure adds one, a good
        send clears the count."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            for connection, outcome in sorted(channels.items()):
                if outcome["ok"]:
                    conn.execute("INSERT INTO notify_channel (tenant_id, connection, failures, last_ok) VALUES (%s, %s, 0, now()) "
                                 "ON CONFLICT (tenant_id, connection) DO UPDATE SET failures = 0, last_ok = now(), why = NULL", (tenant.id, connection))
                else:
                    conn.execute("INSERT INTO notify_channel (tenant_id, connection, failures, last_refused, why) VALUES (%s, %s, 1, now(), %s) "
                                 "ON CONFLICT (tenant_id, connection) DO UPDATE SET failures = notify_channel.failures + 1, last_refused = now(), "
                                 "why = EXCLUDED.why", (tenant.id, connection, outcome["why"]))

    def notify_result(self, tenant: Tenant, out_id: int, state: str, error: str | None, channels: dict | None = None) -> tuple:
        """What the broker made of a message: sent, or failed (offered again
        after outbound.BACKOFF_MINUTES, then failed for good). A test is tried
        once: what the broker said is kept for the founder who asked. A
        company-level message (no founder) has no card to tell."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT state, attempts, error, sub, items, kind FROM notify_out WHERE tenant_id = %s AND out_id = %s FOR UPDATE",
                               (tenant.id, out_id)).fetchone()
            if row is None:
                return NOT_FOUND
            if row[0] in ("sent", "failed", "dropped"):
                return 200, {"schema": SCHEMA, "status": "kept", "state": row[0]}
            if row[5] == "test":
                conn.execute("UPDATE notify_out SET state = %s, sent_at = CASE WHEN %s = 'sent' THEN now() END, error = %s, outcome = %s "
                             "WHERE tenant_id = %s AND out_id = %s", (state, state, error, _jsonb({"channels": channels or {}}), tenant.id, out_id))
                return 200, {"schema": SCHEMA, "status": "recorded", "state": state}
            company = row[3] is None
            if state == "sent":
                conn.execute("UPDATE notify_out SET state = 'sent', sent_at = now(), error = NULL WHERE tenant_id = %s AND out_id = %s", (tenant.id, out_id))
                if row[2] and not company:         # it had failed before: the card says it got there after all
                    self._tell_card(conn, tenant, row[3], row[4], {"state": "delivered", "on": outside_on(row[2]), "retry_at": None,
                                                                   "line": f"The notice to {outside_words(outside_on(row[2]))} was delivered after all."})
                return 200, {"schema": SCHEMA, "status": "recorded", "state": "sent"}
            on = outside_on(error)
            if row[1] > len(outbound.BACKOFF_MINUTES):
                conn.execute("UPDATE notify_out SET state = 'failed', error = %s WHERE tenant_id = %s AND out_id = %s", (error, tenant.id, out_id))
                if not company:
                    self._tell_card(conn, tenant, row[3], row[4], {"state": "not_delivered", "on": on, "retry_at": None,
                                                                     "line": f"The notice to {outside_words(on)} was not delivered; it is not tried again."})
                return 200, {"schema": SCHEMA, "status": "recorded", "state": "failed"}
            wait = outbound.BACKOFF_MINUTES[max(0, row[1] - 1)]
            retry = conn.execute("UPDATE notify_out SET state = 'queued', taken_at = NULL, error = %s, due_at = now() + make_interval(mins => %s) "
                                 "WHERE tenant_id = %s AND out_id = %s RETURNING due_at", (error, wait, tenant.id, out_id)).fetchone()[0]
            sub, items = row[3], row[4]
            if not company:
                when = retry.astimezone(_zone(load_prefs(conn, tenant, sub)))
                self._tell_card(conn, tenant, sub, items, {"state": "retrying", "on": on, "retry_at": iso(retry),
                                                           "line": f"The notice to {outside_words(on)} was not delivered; it is tried again at "
                                                                   f"{when.strftime('%H:%M %Z')}."})
            return 200, {"schema": SCHEMA, "status": "recorded", "state": "queued", "retry_at": iso(retry)}

    # -- what will and will not be sent out ------------------------------------------

    def notify_outside(self, tenant: Tenant, sub: str, role: str | None, now: datetime) -> dict:
        """What will and will not reach the company's Slack or Discord, for a
        founder (docs/sessions.md, "What will be sent"): each channel and
        whether it is delivering, the company's must-see kinds on or off
        (who turned one off, when), and this founder's own kinds and cadence."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT connection, company, held, seen_at, failures, last_ok, last_refused, why FROM notify_channel "
                                "WHERE tenant_id = %s ORDER BY connection", (tenant.id,)).fetchall()
            kinds = company_kinds(conn, tenant)
            mine = load_prefs(conn, tenant, sub).get("outbound") if role in ("owner", "member") else None
        fresh = now - timedelta(seconds=outbound.HELD_SECONDS)
        heard = any(r[3] is not None for r in rows)
        channels = []
        for connection, company, held, seen_at, failures, last_ok, last_refused, why in rows:
            connected = bool(company and held and seen_at is not None and seen_at > fresh)
            channels.append({"connection": connection, "provider": "slack" if connection.startswith("notify_slack") else "discord",
                             "company": bool(company), "connected": connected,
                             "delivering": connected and failures < outbound.NOT_DELIVERING_AFTER,
                             "failures": failures, "why": why, "last_ok": iso(last_ok), "last_refused": iso(last_refused), "seen_at": iso(seen_at)})
        live = [c for c in channels if c["connected"]]
        delivering = [c for c in live if c["delivering"]]
        company_kinds_out = [dict(k, changed_by=self.changed_by(tenant, k["changed_by"]), will_send=k["on"] and bool(live)) for k in kinds.values()]
        own = {"what": list(mine["what"]) if mine else [], "cadence": mine["cadence"] if mine else None,
               "kinds": [{"kind": k, "on": bool(mine) and k in mine["what"]} for k in outbound.KINDS],
               "will_send": bool(mine) and bool(mine["what"]) and bool(live)}
        says = []
        if not heard:
            says.append("The lab's broker has not said which channels it holds: nothing goes out until it does.")
        elif not live:
            says.append("No channel of the company's is connected: nothing goes to Slack or Discord.")
        for c in live:
            words = "Slack" if c["provider"] == "slack" else "Discord"
            says.append(f"{c['connection']} ({words}) is connected and delivering." if c["delivering"] else
                        f"{c['connection']} ({words}) is connected but not delivering: its last {c['failures']} messages failed ({c['why']}).")
        for k in company_kinds_out:
            says.append(f"The company's {k['kind']} notices are {'on' if k['on'] else 'off'}" + ("" if k["will_send"] or not k["on"] else ", but no channel takes them")
                        + ("." if k["on"] or not k["changed_at"] else f", turned off at {k['changed_at']}."))
        says.append(("Your own notices: " + ", ".join(own["what"]) + f", {own['cadence']}.") if own["what"] else "Your own notices are off.")
        return {"schema": SCHEMA, "company": tenant.slug, "channels": channels, "channels_heard": heard,
                "company_kinds": company_kinds_out, "mine": own, "says": [s[:200] for s in says]}

    def set_company_kind(self, tenant: Tenant, sub: str, role: str | None, data) -> tuple:
        """An owner turns one of the company's must-see kinds off, or back on:
        a row on the record with who and when, never changed or deleted."""
        if role != "owner":
            return 403, error("forbidden", "only an owner turns the company's must-see notices off or on")
        if (not isinstance(data, dict) or set(data) - {"schema", "kind", "on", "surface"} or data.get("kind") not in outbound.MUST_SEE
                or not isinstance(data.get("on"), bool) or data.get("surface", "cli") not in SURFACES):
            return 400, error("bad_request", f"kind: one of {', '.join(outbound.MUST_SEE)}; on: true or false")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            before = company_kinds(conn, tenant)[data["kind"]]["on"]
            if before != data["on"]:
                conn.execute("INSERT INTO notify_company_kind (tenant_id, kind, state, by_sub, surface, at) VALUES (%s, %s, %s, %s, %s, %s)",
                             (tenant.id, data["kind"], "on" if data["on"] else "off", sub[:128], data.get("surface", "cli"), now))
            kinds = company_kinds(conn, tenant)
        self.log(event="must_see", decision="switched" if before != data["on"] else "unchanged", tenant=tenant.slug, kind=data["kind"], on=data["on"])
        k = kinds[data["kind"]]
        return 200, {"schema": SCHEMA, "status": "switched" if before != data["on"] else "unchanged", "kind": k["kind"], "on": k["on"],
                     "changed_by": self.changed_by(tenant, k["changed_by"]), "changed_at": k["changed_at"]}

    # -- a founder's test message, through the connections receiver ---------------

    def notify_test(self, tenant: Tenant, channel: str, by: str) -> tuple:
        """One fixed test message on a named channel (`kind` test, no
        founder): through the outbox, the broker and the webhook, like any
        message, tried once. One waiting at a time per channel: asked again
        while one waits, the answer is that one."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            waiting = conn.execute("SELECT out_id FROM notify_out WHERE tenant_id = %s AND kind = 'test' AND channel = %s AND state IN ('queued', 'taken') "
                                   "ORDER BY out_id DESC LIMIT 1", (tenant.id, channel)).fetchone()
            if waiting is not None:
                out_id, status = waiting[0], "waiting"
            else:
                out_id = conn.execute("INSERT INTO notify_out (tenant_id, sub, kind, due_at, items, channel) VALUES (%s, NULL, 'test', now(), %s, %s) "
                                      "RETURNING out_id", (tenant.id, _jsonb([outbound.test_item(tenant.name or tenant.slug)]), channel)).fetchone()[0]
                status = "queued"
        self.log(event="notify_test", decision=status, tenant=tenant.slug, channel=channel, by=by[:80])
        return 202, {"schema": SCHEMA, "status": status, "test_id": out_id, "channel": channel}

    def notify_test_result(self, tenant: Tenant, out_id: int, now: datetime) -> tuple:
        """What became of a test (docs/connections.md, "A test message"):
        `state` queued, taken, sent or failed; `why` the broker's reason,
        with its `no_address` and `not_a_webhook` told apart: a webhook
        stored through the receiver less than outbound.HELD_SECONDS ago that
        the broker does not hold yet is `not_yet_in_broker`, else nothing
        stored is `no_webhook_stored` and something stored that is not a
        webhook address stays `not_a_webhook`. And how the channel stands
        now."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT state, error, channel, outcome, created_at FROM notify_out WHERE tenant_id = %s AND out_id = %s "
                               "AND kind = 'test'", (tenant.id, out_id)).fetchone()
            if row is None:
                return NOT_FOUND
            state, error, channel = row[0], row[1], row[2]
            health = conn.execute("SELECT failures, held, company, seen_at, last_ok, last_refused, why FROM notify_channel WHERE tenant_id = %s "
                                  "AND connection = %s", (tenant.id, channel)).fetchone()
            why = None
            if state == "failed":
                why = (((row[3] or {}).get("channels") or {}).get(channel) or {}).get("why") or (error or "failed").split(":")[0]
                if why in ("no_address", "not_a_webhook"):
                    stored = conn.execute("SELECT max(e.occurred_at) FROM event e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
                                          "WHERE e.tenant_id = %s AND s.anchor = %s AND e.type = 'connection.changed' AND e.payload->>'connection' = ANY(%s) "
                                          "AND e.payload->>'action' IN ('connected', 'stored')",
                                          (tenant.id, connection_feed.ANCHOR, [f"notify.{channel}", f"tool.{channel}"])).fetchone()[0]
                    if stored is not None and now - stored < timedelta(seconds=outbound.HELD_SECONDS):
                        why = "not_yet_in_broker"
                    elif why == "no_address":
                        why = "no_webhook_stored"
            elif state == "queued" and now - row[4] > timedelta(seconds=outbound.TEST_TAKE_SECONDS):
                why = "broker_not_taking"
        failures = health[0] if health else 0
        return 200, {"schema": SCHEMA, "test_id": out_id, "channel": channel, "state": state,
                     "took": True if state == "sent" else False if state == "failed" else None, "why": why,
                     "channel_state": "not_delivering" if failures >= outbound.NOT_DELIVERING_AFTER else "delivering" if health and health[4] else "unknown",
                     "failures": failures, "asked_at": iso(row[4])}

    @staticmethod
    def _tell_card(conn, tenant: Tenant, sub: str, items, outside: dict) -> int:
        """A card-only update (no banner) to each of the founder's live
        notices that message carried, with what became of it outside."""
        opens = {i.get("open") for i in (items or []) if isinstance(i, dict)}
        told = 0
        for live in notices_live(conn, tenant, sub):
            if live["open"] in opens:
                insert_notice(conn, tenant, sub, live["collapse_key"], live["session_id"], live["request_id"], "update", live["priority"], "card", None,
                              live["because"], live["open"], live["source_seq"], outside=outside)
                told += 1
        return told

    # -- the change streams (docs/sessions.md, "Change streams") -----------------

    def live_head(self, tenant: Tenant) -> int:
        """The tenant's newest `tenant_seq` (0 for none)."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            return conn.execute("SELECT coalesce(max(tenant_seq), 0) FROM event WHERE tenant_id = %s", (tenant.id,)).fetchone()[0]

    def live_page(self, tenant: Tenant, after: int, kinds: tuple = (), session_id: str | None = None, limit: int = LIVE_PAGE) -> tuple:
        """(the events after `after` that match, oldest first; the cursor to
        go on from). The cursor passes the events the filter skipped, so a
        resume never scans them again. `tenant_seq` is taken under the
        tenant's row lock in the append transaction, so what commits first
        has the lower number and nothing appears behind a cursor later."""
        exact = [k for k in kinds if not k.endswith(".*")]
        prefixes = [k[:-1] for k in kinds if k.endswith(".*")]
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            head = conn.execute("SELECT coalesce(max(tenant_seq), 0) FROM event WHERE tenant_id = %s", (tenant.id,)).fetchone()[0]
            if head <= after:
                return [], after
            sql = f"SELECT {_EVENT_COLUMNS} FROM event WHERE tenant_id = %s AND tenant_seq > %s AND tenant_seq <= %s"
            args: list = [tenant.id, after, head]
            if kinds:
                sql += " AND (type = ANY(%s) OR EXISTS (SELECT 1 FROM unnest(%s::text[]) AS p(prefix) WHERE starts_with(type, p.prefix)))"
                args += [exact, prefixes]
            if session_id:
                sql += " AND session_id = %s"
                args.append(session_id)
            rows = conn.execute(sql + " ORDER BY tenant_seq LIMIT %s", (*args, limit)).fetchall()
        events = [self._event(row) for row in rows]
        return events, (events[-1]["tenant_seq"] if len(events) == limit else head)

    @staticmethod
    def live_meta(event: dict) -> dict:
        """What a viewer and a lab service read of an event: that it
        happened, where and when, never what it says."""
        return {"event_id": event["event_id"], "session_id": event["session_id"], "seq": event["seq"], "tenant_seq": event["tenant_seq"],
                "type": event["type"], "occurred_at": event["occurred_at"], "recorded_at": event["recorded_at"], "class": event["class"],
                "actor": {"kind": (event.get("actor") or {}).get("kind")}}

    # -- requests and answers (slice 2a) ---------------------------------------

    _REQ_COLUMNS = ("r.id, r.short_id, r.session_id, s.short_id, r.category, r.question, r.detail, r.scope, r.cost, r.audience, r.options, "
                    "r.recommendation, r.why, r.eligible, r.expires_at, r.continue_work, r.state, r.version, r.resolution, r.resolution_sig, r.requester, "
                    "r.created_at, r.updated_at, r.attempt_id, s.anchor, s.ghost, r.schedule, r.checked, r.pick_why, r.order_kind, "
                    "(SELECT c.id FROM choice c WHERE c.tenant_id = r.tenant_id AND c.request_id = r.id), r.look")

    def look_items(self, tenant: Tenant, look: list, role: str | None) -> list:
        """A card's look items as a surface draws them: a picture or a clip with its stored file's id once the store has
        recorded it (`renders/<id>`, `url`), a page with its title when this reader may open it. An item a reader
        may not open, or whose file is not recorded yet, says so (`ready: false`), never an address it can't open."""
        keys = [i["key"] for i in look if i.get("key")]
        page_ids = [i["page"] for i in look if i.get("page")]
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            found = dict(conn.execute("SELECT key, id FROM artifact WHERE tenant_id = %s AND key = ANY(%s)", (tenant.id, keys)).fetchall()) if keys else {}
            titles = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, title, audience FROM page WHERE tenant_id = %s AND id = ANY(%s) "
                                                               "AND deleted_at IS NULL", (tenant.id, page_ids)).fetchall()} if page_ids else {}
        out = []
        for item in look:
            entry = {"kind": item["kind"], "caption": item.get("caption"), "option": item.get("option")}
            if item["kind"] == "page":
                title = titles.get(item["page"])
                readable = title is not None and pages.may_read(title[1], role)
                entry.update(page_id=item["page"] if readable else None, title=title[0] if readable else None, ready=readable)
            else:
                art = found.get(item["key"])
                entry.update(name=item["key"].rsplit("/", 1)[1], artifact_id=art, url=f"/v1/t/{tenant.slug}/renders/{art}" if art else None,
                             ready=art is not None)
            out.append(entry)
        return out

    @staticmethod
    def eligible_me(eligible: dict, sub: str | None, role: str | None) -> bool:
        """May this member answer? Never a viewer, never a service."""
        if not sub or role not in ("owner", "member"):
            return False
        return role in (eligible or {}).get("roles", []) or sub in (eligible or {}).get("subs", [])

    def _request_row(self, tenant: Tenant, row, sub=None, role=None, full=False, detail=True) -> dict:
        out = {"request_id": row[0], "short_id": f"Q-{row[1]}", "session_id": row[2], "short_session": f"GS-{row[3]}", "category": row[4],
               "reserved": row[4] in RESERVED, "question": row[5], "cost": row[8], "audience": row[9], "recommendation": row[11],
               "expires_at": iso(row[14]), "state": row[16], "version": row[17], "eligible_me": self.eligible_me(row[13], sub, role),
               # The question names this signed-in person (`eligible.subs`): asked of them by name, not of a role.
               # A surface shows it in "Needs you" though it is not reserved (docs/sessions.md, "Requests").
               "names_me": bool(sub) and role in ("owner", "member") and sub in ((row[13] or {}).get("subs") or [])}
        if full:
            out.update({
                "address": f"{tenant.slug}/{row[2]}", "detail": row[6] if detail else None, "scope": row[7], "options": row[10], "why": row[12],
                "eligible": row[13], "continue": row[15], "requester": row[20], "created_at": iso(row[21]), "updated_at": iso(row[22]),
                "attempt_id": row[23], "ghost": row[25], "resolution": row[18], "sig": row[19], "schedule": schedact.with_words(row[26]),
                "checked": row[27], "pick_why": row[28],
                # A member's ask for an order: which, and the order an owner's yes placed.
                "order": {"kind": row[29], "order_id": row[30]} if row[29] else None,
            })
            # What it asks someone to look at, drawn inside the card (docs/sessions.md, "What to look at").
            out["look"] = self.look_items(tenant, row[31], role) if row[31] else []
            # The one shape every card that asks the owner something has.
            out["card"] = attention.card_for_request(out)
        return out

    def _find_request(self, conn, tenant: Tenant, ref: str, lock: bool = False):
        short = re.fullmatch(r"Q-([1-9][0-9]{0,15})", ref or "")
        where = "r.short_id = %s" if short else "r.id = %s"
        value = int(short.group(1)) if short else ref
        if not short and not _REQ_RE.fullmatch(ref or ""):
            return None
        return conn.execute(f"SELECT {self._REQ_COLUMNS} FROM request r JOIN session s ON s.tenant_id = r.tenant_id AND s.id = r.session_id "
                            f"WHERE r.tenant_id = %s AND {where}" + (" FOR UPDATE OF r" if lock else ""), (tenant.id, value)).fetchone()

    def requests(self, tenant: Tenant, state: str = "open", session: str | None = None, limit: int = 50, cursor: int | None = None,
                 sub: str | None = None, role: str | None = None) -> dict:
        where, values = ["r.tenant_id = %s"], [tenant.id]
        if state != "all":
            where.append("r.state = %s")
            values.append(state)
        if session:
            where.append("r.session_id = %s")
            values.append(session)
        if not overview.owner_sees(role):
            where.append("s.audience = 'members'")
        if cursor is not None:
            where.append("r.short_id < %s")
            values.append(cursor)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute(f"SELECT {self._REQ_COLUMNS} FROM request r JOIN session s ON s.tenant_id = r.tenant_id AND s.id = r.session_id "
                                f"WHERE {' AND '.join(where)} ORDER BY r.short_id DESC LIMIT %s", (*values, limit + 1)).fetchall()
        more, rows = len(rows) > limit, rows[:limit]
        return {"schema": SCHEMA, "requests": [self._request_row(tenant, row, sub, role) for row in rows],
                "next": str(rows[-1][1]) if more and rows else None}

    def open_requests_for(self, tenant: Tenant, sub: str, role: str, limit: int = 100) -> list:
        """The open requests this person may answer, in full (options,
        recommendation, cost), for the Command Center's inline answers."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute(f"SELECT {self._REQ_COLUMNS} FROM request r JOIN session s ON s.tenant_id = r.tenant_id AND s.id = r.session_id "
                                "WHERE r.tenant_id = %s AND r.state = 'open'" + ("" if overview.owner_sees(role) else " AND s.audience = 'members'")
                                + " ORDER BY r.expires_at, r.short_id LIMIT %s", (tenant.id, limit)).fetchall()
        out = [self._request_row(tenant, row, sub, role, full=True) for row in rows]
        return [r for r in out if r["eligible_me"]]

    def request(self, tenant: Tenant, ref: str, sub: str | None = None, role: str | None = None, detail: bool = True) -> dict | None:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = self._find_request(conn, tenant, ref)
            if row is not None and row[2] in overview.hidden_sessions(conn, tenant.id, role):
                row = None
        if row is None:
            return None
        return {"schema": SCHEMA, **self._request_row(tenant, row, sub, role, full=True, detail=detail)}

    def _next_seq(self, conn, tenant: Tenant, session_id: str) -> int:
        return conn.execute("SELECT last_seq FROM session WHERE tenant_id = %s AND id = %s FOR UPDATE", (tenant.id, session_id)).fetchone()[0] + 1

    def _store_event(self, conn, tenant: Tenant, session_id: str, seq: int, kind: str, key: str, payload: dict, now: datetime,
                     actor: dict | None = None) -> int:
        """An event the store writes itself (`request.answered`,
        `request.expired`, and since slice 2b the messages', editions' and
        endpoints'), inside a transaction that holds the tenant's row.
        Returns its tenant_seq."""
        row = conn.execute("SELECT retention, last_tenant_seq FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,)).fetchone()
        retention, tenant_seq = {**DEFAULT_RETENTION, **(row[0] or {})}, row[1] + 1
        self._insert_event(conn, tenant, session_id, seq, tenant_seq, kind, now, actor or {"kind": "system", "id": "store"}, None, None, "store", key, None,
                           "work", retention, payload, [], hashlib.sha256(canonical(payload)).hexdigest(), ids.event_id(tenant.id, "store", key), now)
        conn.execute("UPDATE session SET updated_at = GREATEST(updated_at, %s) WHERE tenant_id = %s AND id = %s", (now, tenant.id, session_id))
        conn.execute("UPDATE tenant SET last_tenant_seq = %s WHERE id = %s", (tenant_seq, tenant.id))
        return tenant_seq

    def answer(self, tenant: Tenant, ref: str, sub: str, role: str | None, version: int, choice: str, note: str | None, answer_key: str,
               device: str | None, via: str, relayed_by: str | None = None, evidence: dict | None = None, as_lead: bool = False) -> tuple:
        """One answer: (HTTP status, body). The first answer wins: the
        request's row is updated only where it is still open at this
        version, under the tenant's row lock that every append takes too.
        The resolution R is signed; a repeated `answer_key` gets the first
        receipt back. Nothing executes: the lead reads resolutions and files
        a start like any other (docs/lead.md)."""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        try:
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
                row = self._find_request(conn, tenant, ref, lock=True)
                if row is None:
                    return NOT_FOUND
                request_id, short, session_id, state, current, options = row[0], row[1], row[2], row[16], row[17], row[10] or []
                repeated = conn.execute("SELECT sub FROM answer_key WHERE tenant_id = %s AND request_id = %s AND answer_key = %s",
                                        (tenant.id, request_id, answer_key)).fetchone()
                if repeated is not None and repeated[0] == sub and state == "answered":
                    return 200, {"schema": SCHEMA, "status": "duplicate", "resolution": row[18], "sig": row[19],
                                 **({"order_id": row[30]} if row[29] else {})}
                if not as_lead and not self.eligible_me(row[13], sub, role):
                    return 403, error("not_eligible", "this request is not yours to answer")
                # An owner overrules VECTOR's own decision from the card (docs/sessions.md, "The lead
                # answers"): once, only a decision VECTOR made (not an answer from the record), to another option.
                overrule = (state == "answered" and not as_lead and role == "owner" and (row[18] or {}).get("role") == "lead"
                            and (row[18] or {}).get("choice") != choice and self._vector_decided(conn, tenant, request_id))
                if state == "answered" and not overrule:
                    given = row[18] or {}
                    label = next((o.get("label") for o in options if o.get("id") == given.get("choice")), None)
                    return 409, {**error("already_answered", "answered already"),
                                 "resolution": {"choice": given.get("choice"), "choice_label": label, "via": given.get("via"), "answered_at": given.get("answered_at")}}
                if state == "withdrawn":
                    return 409, error("withdrawn", "the ghost withdrew this request")
                if not overrule and (state == "expired" or row[14] <= now):
                    return 409, error("expired", "this request expired; nothing was approved")
                if version != current:
                    return 409, {**error("stale_version", "the request changed; read it again"), "current_version": current}
                option = next((o for o in options if o.get("id") == choice), None)
                if option is None:
                    return 400, error("bad_request", "no such option")
                if row[4] in RESERVED and option.get("kind") == "choose":
                    return 409, error("forbidden", "a reserved request has no approving option")
                order_kind = row[29]
                if order_kind and (as_lead or role != "owner"):
                    # A member's ask for an order: an owner's own answer, never the
                    # lead's (whatever its learning says) and never anyone else's.
                    return 403, error("not_eligible", "only an owner answers an ask for an order")
                seq = self._next_seq(conn, tenant, session_id)
                resolution = {"v": 1, "tenant": tenant.slug, "request_id": request_id, "short_id": f"Q-{short}", "version": current, "choice": choice,
                              "option_kind": option["kind"], "answered_by": sub, "role": role, "via": via, "device": device, "answered_at": iso(now),
                              "event": {"session_id": session_id, "seq": seq}}
                if relayed_by:
                    resolution["relayed_by"] = relayed_by
                try:
                    sig = self.signer.sign(resolution)
                except NoKey:
                    self.log(event="answer", decision="unavailable", reason="no_signing_key", tenant=tenant.slug)
                    raise Busy() from None
                # An overrule leaves the request's row as it is: what the ghost was told stays
                # the record (migration 003); the owner's word is its own signed event.
                updated = 1 if overrule else conn.execute(
                    "UPDATE request SET state = 'answered', resolution = %s, resolution_sig = %s, updated_at = %s "
                    "WHERE tenant_id = %s AND id = %s AND state = 'open' AND version = %s",
                    (Jsonb(resolution), sig, now, tenant.id, request_id, current)).rowcount
                if updated != 1:
                    raise Busy()
                if role == "owner" and not as_lead and not order_kind and not overrule:
                    # The lead's dry run: did it predict his answer? (docs/sessions.md, "Learning")
                    self._learn_owner_answer(conn, tenant, request_id, choice, note, sub, now)
                payload = {"request_id": request_id, "short_id": f"Q-{short}", "version": current, "choice": choice, "option_kind": option["kind"],
                           "note": note, "via": via, "resolution": resolution, "sig": sig}
                if evidence:
                    payload["evidence"] = evidence
                if overrule:
                    payload["overrules"] = {"choice": (row[18] or {}).get("choice"), "by": "VECTOR"}
                self._store_event(conn, tenant, session_id, seq, "request.answered", f"answer/{request_id}" + ("/overrule" if overrule else ""), payload, now)
                conn.execute("INSERT INTO answer_key (tenant_id, request_id, answer_key, sub) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                             (tenant.id, request_id, answer_key, sub))
                placed = None
                if order_kind and option["kind"] == "choose":
                    # An owner's yes to a member's ask is that owner's order, in this
                    # same transaction: when the order cannot be given now, nothing
                    # is answered either, and the card stays open with the reason.
                    asked_by = (row[20] or {}).get("id")
                    placed = self._order_in(conn, tenant, sub, role, session_id, order_kind, hashlib.sha256(request_id.encode()).hexdigest()[:32], None,
                                            via, request_id=request_id, asked_by=asked_by)
                    if placed[0] != 202:
                        raise _Undo(placed)
        except _Undo as undo:
            return undo.answer
        self.log(event="answer", decision="overruled" if overrule else "applied", tenant=tenant.slug, request=f"Q-{short}", via=via, relayed=bool(relayed_by),
                 role=role)
        self.after_commit(tenant.id)
        body = {"schema": SCHEMA, "status": "overruled" if overrule else "applied", "resolution": resolution, "sig": sig}
        if placed is not None:
            body["order"] = {k: placed[1][k] for k in ("order_id", "order", "live", "say", "record", "sig")}
        return 200, body

    @staticmethod
    def _vector_decided(conn, tenant: Tenant, request_id: str) -> bool:
        """Was this request's answer VECTOR's own decision (`decided`), not
        yet overruled?"""
        rows = conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND type = 'request.answered' AND payload->>'request_id' = %s "
                            "ORDER BY seq", (tenant.id, request_id)).fetchall()
        return len(rows) == 1 and ((rows[0][0] or {}).get("evidence") or {}).get("decided") is True

    def resolutions(self, tenant: Tenant, after: int, limit: int = 100) -> dict:
        """The lead's poll: every answered request of the tenant after a
        tenant_seq, with its signed resolution."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT e.tenant_seq, e.payload, r.short_id, r.session_id, s.anchor, r.category, r.continue_work, r.id, r.options, "
                                "s.short_id, (SELECT p.display FROM provider_ref p WHERE p.tenant_id = s.tenant_id AND p.entity_type = 'session' "
                                "AND p.entity_id = s.id AND p.provider = 'github' AND p.native_kind = 'issue' ORDER BY p.created_at LIMIT 1) FROM event e "
                                "JOIN request r ON r.tenant_id = e.tenant_id AND r.id = e.payload->>'request_id' "
                                "JOIN session s ON s.tenant_id = r.tenant_id AND s.id = r.session_id "
                                "WHERE e.tenant_id = %s AND e.type = 'request.answered' AND e.tenant_seq > %s ORDER BY e.tenant_seq LIMIT %s",
                                (tenant.id, after, limit)).fetchall()

        def label(options, choice):
            return next((o.get("label") for o in options or [] if o.get("id") == choice), None)

        out = [{"tenant_seq": r[0], "resolution": r[1].get("resolution"), "sig": r[1].get("sig"), "note": r[1].get("note"),
                "request": {"request_id": r[7], "short_id": f"Q-{r[2]}", "session_id": r[3], "short_session": f"GS-{r[9]}", "anchor": r[4],
                            "issue": r[10], "category": r[5], "continue": r[6], "choice_label": label(r[8], r[1].get("choice"))}}
               for r in rows]
        return {"schema": SCHEMA, "resolutions": out, "next": out[-1]["tenant_seq"] if out else after}

    def ghost_inbox(self, tenant: Tenant, session_id: str, after: int, limit: int = 50, run: str | None = None) -> dict:
        """What a ghost reads through its grant: the answers to, and the
        expiry of, its own session's requests."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT tenant_seq, type, payload FROM event WHERE tenant_id = %s AND session_id = %s "
                                "AND type IN ('request.answered', 'request.expired', 'request.noted') AND tenant_seq > %s ORDER BY tenant_seq LIMIT %s",
                                (tenant.id, session_id, after, limit)).fetchall()
            # Slice 2b: the notes queued for this session (until the ghost's
            # hook says it put them into a turn).
            notes = self.ghost_notes(conn, tenant, session_id, datetime.now(timezone.utc), run)
        out = [{"tenant_seq": r[0], "state": "answered" if r[1] == "request.answered" else (r[2].get("note") if r[1] == "request.noted" else "expired"),
                "request_id": r[2].get("request_id"),
                "short_id": r[2].get("short_id"), "version": r[2].get("version"), "choice": r[2].get("choice"), "option_kind": r[2].get("option_kind"),
                "note": r[2].get("note"), "resolution": r[2].get("resolution"), "sig": r[2].get("sig")} for r in rows]
        return {"schema": SCHEMA, "resolutions": out, "next": out[-1]["tenant_seq"] if out else after, "notes": notes}

    # -- people: read place, presence, preferences, notices --------------------

    def seen(self, tenant: Tenant, sub: str, session_id: str, seq: int, device: str | None) -> int | None:
        """Move a person's read place forward (never back). Personal: no
        event, and a job's state does not change. A result notice the place
        now covers is retracted."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT last_seq FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
            if row is None:
                return None
            seen_seq = conn.execute("INSERT INTO reader_cursor (tenant_id, sub, session_id, seen_seq, device) VALUES (%s, %s, %s, %s, %s) "
                                    "ON CONFLICT (tenant_id, sub, session_id) DO UPDATE SET seen_seq = GREATEST(reader_cursor.seen_seq, EXCLUDED.seen_seq), "
                                    "seen_at = now(), device = EXCLUDED.device RETURNING seen_seq",
                                    (tenant.id, sub, session_id, min(seq, row[0]), device)).fetchone()[0]
            for live in notices_live(conn, tenant, sub, f"{tenant.slug}/{session_id}"):
                # A request's card stays until it is answered; reading the session does not answer it.
                if live["request_id"] is None and live["source_seq"] <= seen_seq:
                    insert_notice(conn, tenant, sub, live["collapse_key"], session_id, None, "retract", live["priority"], "banner", None, live["because"],
                                  live["open"], live["source_seq"])
        return seen_seq

    def presence(self, sub: str, device: str, surface: str, active: bool) -> datetime | None:
        """Where a person is looking, for two minutes, in each company they
        may act in. None when they may act in none."""
        until = datetime.now(timezone.utc) + timedelta(seconds=PRESENCE_SECONDS if active else 0)
        wrote = False
        for entry in self.tenants_of(sub):
            tenant = self.config.tenants.get(entry["slug"])
            if tenant is None or entry["role"] == "viewer":
                continue
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                conn.execute("INSERT INTO presence (tenant_id, sub, device, surface, active_until) VALUES (%s, %s, %s, %s, %s) "
                             "ON CONFLICT (tenant_id, sub, device) DO UPDATE SET surface = EXCLUDED.surface, active_until = EXCLUDED.active_until",
                             (tenant.id, sub, device, surface, until))
                if active:
                    # When they were last seen: one row a person, overwritten, never a history (docs/sessions.md, "People").
                    conn.execute("INSERT INTO person_seen (tenant_id, sub, seen_at, surface) VALUES (%s, %s, now(), %s) ON CONFLICT (tenant_id, sub) "
                                 "DO UPDATE SET seen_at = EXCLUDED.seen_at, surface = EXCLUDED.surface", (tenant.id, sub, surface))
            wrote = True
        return until if wrote else None

    def people(self, tenant: Tenant, viewer: str | None, now: datetime) -> dict:
        """The company's people, for anyone in it (docs/sessions.md, "People"):
        each one's name as the company knows it, role, and whether they are
        here now or when they were last seen (or only "away", when the
        company keeps times off). Never an account id; never another
        company's people. Ghosts are the crew's (`/v1/crew`)."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            here = {r[0]: r[1] for r in conn.execute("SELECT DISTINCT ON (sub) sub, surface FROM presence WHERE tenant_id = %s AND active_until > %s "
                                                     "ORDER BY sub, active_until DESC", (tenant.id, now)).fetchall()}
            seen = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT sub, seen_at, surface FROM person_seen WHERE tenant_id = %s", (tenant.id,)).fetchall()}
            row = conn.execute("SELECT show_times FROM people_policy WHERE tenant_id = %s", (tenant.id,)).fetchone()
        show_times = row[0] if row else True
        order = {"owner": 0, "member": 1, "viewer": 2}
        people = []
        for sub, role in sorted(tenant.members, key=lambda m: (order.get(m[1], 3), self.person_name(tenant, m[0]).lower())):
            person = {"person_id": person_ref(tenant.id, sub), "name": self.person_name(tenant, sub), "role": role, "me": sub == viewer}
            if sub in here:
                person["presence"] = {"state": "here", "surface": here[sub]}
            elif sub in seen:
                person["presence"] = {"state": "away", **({"last_seen": iso(seen[sub][0]), "surface": seen[sub][1]} if show_times else {})}
            else:
                person["presence"] = {"state": "away"}
            people.append(person)
        return {"schema": SCHEMA, "company": tenant.slug, "show_times": show_times, "people": people}

    def person_ref_of(self, tenant: Tenant, sub: str | None) -> str | None:
        return person_ref(tenant.id, sub) if sub else None

    def sub_of_ref(self, tenant: Tenant, ref) -> str | None:
        """The company's person a handle names (never across companies)."""
        return next((sub for sub, _r in tenant.members if isinstance(ref, str) and person_ref(tenant.id, sub) == ref), None)

    def line_change(self, tenant: Tenant, who: dict, line: str, what: str, data: dict) -> tuple:
        """A change to a line of work's people (docs/sessions.md, "Lines of work"): a person's, an owner's, or the steward's."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        try:
            with self.pool.connection() as conn, conn.transaction():
                lines.fold(conn, tenant.id)    # with the store's own rights, this company only
                as_tenant(conn, tenant.id)
                conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
                why = _clean_line(redact(data["why"]), 300, "why") if isinstance(data.get("why"), str) and data["why"].strip() else None
                rule = data.get("rule")
                if what == "undo":
                    done = lines.undo(self, conn, tenant, who, data["change_id"], now)
                elif what == "audience":
                    done = lines.change(self, conn, tenant, who, line, "audience", now, audience=data.get("audience"), why=why)
                else:
                    sub = data.get("sub") or self.sub_of_ref(tenant, data.get("person_id"))
                    if sub is None:
                        return 400, error("bad_request", "not one of the company's people")
                    action = {"add": "joined", "remove": "left", "lead": "lead", "flag": "flagged", "unflag": "unflagged"}[what]
                    done = lines.change(self, conn, tenant, who, line, action, now, sub=sub, why=why, rule=rule)
                    if action == "flagged":
                        # Told before anything happens: the person flagged, and the line's lead.
                        name, line = lines.name_of(self, tenant, sub), done["line"]
                        text = (f"{name} has had no work on {done.get('name') or line} lately and comes off it in {lines.FLAG_NOTICE_DAYS} days unless someone keeps them "
                                "(Undo on the line)")[:160]
                        for told in {s for s in (sub, done.get("lead")) if s and not s.startswith("ghost:")}:
                            insert_notice(conn, tenant, told, f"line-flag:{line}:{sub}", None, None, "show", "digest", "card", None, text, f"/lines/{line}", 0)
        except lines.Refused as refused:
            return refused.status, error(refused.code, refused.message)
        except Invalid:
            return BAD_REQUEST
        self.after_commit(tenant.id)
        # Never an account id in an answer: the person and the line's lead by their handles within the company.
        return 200, {"schema": SCHEMA, **{k: v for k, v in done.items() if k not in ("sub", "lead")},
                     "person_id": lines.store_person(self, tenant, done["sub"]) if done.get("sub") else None,
                     "lead_id": lines.store_person(self, tenant, done["lead"]) if done.get("lead") else None}

    def set_people_policy(self, tenant: Tenant, sub: str, role: str | None, data) -> tuple:
        """An owner says whether the company shows when each person was last seen, or only "away"."""
        from psycopg.types.json import Jsonb

        if role != "owner":
            return 403, error("forbidden", "an owner decides whether last-seen times are shown")
        if not isinstance(data, dict) or set(data) - {"schema", "show_times"} or not isinstance(data.get("show_times"), bool):
            return 400, error("bad_request", "show_times: true or false")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("INSERT INTO people_policy (tenant_id, show_times, set_by, set_at) VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id) "
                         "DO UPDATE SET show_times = EXCLUDED.show_times, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at",
                         (tenant.id, data["show_times"], Jsonb({"kind": "person", "id": sub[:80]}), now))
        return 200, {"schema": SCHEMA, "show_times": data["show_times"]}

    def prefs(self, sub: str) -> dict:
        """The person's preferences in each company where they may act (a
        viewer gets no notices, so has none): what PUT takes back whole."""
        out = {}
        for entry in self.tenants_of(sub):
            tenant = self.config.tenants.get(entry["slug"])
            if tenant is None or entry["role"] == "viewer":
                continue
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                out[tenant.slug] = load_prefs(conn, tenant, sub)
        return {"schema": SCHEMA, "tenants": out}

    def put_prefs(self, sub: str, wanted: dict) -> tuple:
        roles = {entry["slug"]: entry["role"] for entry in self.tenants_of(sub)}
        if any(slug not in roles or slug not in self.config.tenants for slug in wanted):
            return NOT_FOUND
        if any(roles[slug] == "viewer" for slug in wanted):
            return 403, error("forbidden", "a viewer reads only")
        for slug, prefs in wanted.items():
            tenant = self.config.tenants[slug]
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                conn.execute("INSERT INTO notify_pref (tenant_id, sub, quiet, completions, critical_through_quiet, digest_at, outbound, updated_at) "
                             "VALUES (%s, %s, %s, %s, %s, %s, %s, now()) ON CONFLICT (tenant_id, sub) DO UPDATE SET quiet = EXCLUDED.quiet, "
                             "completions = EXCLUDED.completions, critical_through_quiet = EXCLUDED.critical_through_quiet, digest_at = EXCLUDED.digest_at, "
                             "outbound = EXCLUDED.outbound, updated_at = now()",
                             (tenant.id, sub, _jsonb(prefs["quiet"]), prefs["completions"], prefs["critical_through_quiet"], prefs["digest_at"],
                              _jsonb(prefs.get("outbound"))))
        return 200, self.prefs(sub)

    def notices(self, tenants: list, subs: set, after: int, limit: int = 200) -> dict:
        """Notices for these accounts in these tenants after a notice_seq,
        oldest first: one cursor across a person's companies."""
        found = []
        for tenant in tenants:
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                rows = conn.execute("SELECT notice_seq, sub, collapse_key, action, priority, deliver, because, open_path, lock_text, hold_until, session_id, "
                                    "request_id, outside FROM notice WHERE tenant_id = %s AND sub = ANY(%s) AND notice_seq > %s ORDER BY notice_seq LIMIT %s",
                                    (tenant.id, sorted(subs), after, limit)).fetchall()
            found += [{"notice_seq": r[0], "tenant": tenant.slug, "sub": r[1], "collapse_key": r[2], "action": r[3], "priority": r[4], "deliver": r[5],
                       "because": r[6], "open": r[7], "lock_text": r[8], "hold_until": iso(r[9]), "session_id": r[10], "request_id": r[11],
                       "outside": r[12]} for r in rows]
        found.sort(key=lambda n: n["notice_seq"])
        found = found[:limit]
        return {"schema": SCHEMA, "notices": found, "next": found[-1]["notice_seq"] if found else after}

    def inbox(self, tenant: Tenant, sub: str, role: str) -> dict:
        """What needs this person: the open requests they may answer, and the
        sessions with a result they have not read."""
        open_requests = [r for r in self.requests(tenant, "open", limit=200, sub=sub, role=role)["requests"] if r["eligible_me"]]
        unread = []
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            for live in notices_live(conn, tenant, sub):
                if live["request_id"] or not live["session_id"]:
                    continue
                row = conn.execute("SELECT s.short_id, w.title, s.ghost, s.last_seq, rc.seen_seq FROM session s JOIN work w ON w.tenant_id = s.tenant_id "
                                   "AND w.id = s.work_id LEFT JOIN reader_cursor rc ON rc.tenant_id = s.tenant_id AND rc.session_id = s.id AND rc.sub = %s "
                                   "WHERE s.tenant_id = %s AND s.id = %s", (sub, tenant.id, live["session_id"])).fetchone()
                if row is not None:
                    unread.append({"session_id": live["session_id"], "short_id": f"GS-{row[0]}", "title": row[1], "ghost": row[2], "last_seq": row[3],
                                   "seen_seq": row[4] or 0, "because": live["because"]})
        return {"schema": SCHEMA, "requests": open_requests, "unread": unread}

    def people_extras(self, tenant: Tenant, session_ids: list, sub: str | None) -> tuple[dict, dict]:
        """({session: open request count}, {session: the caller's seen_seq})."""
        if not session_ids:
            return {}, {}
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            counts = dict(conn.execute("SELECT session_id, count(*) FROM request WHERE tenant_id = %s AND state = 'open' AND session_id = ANY(%s) "
                                       "GROUP BY session_id", (tenant.id, session_ids)).fetchall())
            cursors = dict(conn.execute("SELECT session_id, seen_seq FROM reader_cursor WHERE tenant_id = %s AND sub = %s AND session_id = ANY(%s)",
                                        (tenant.id, sub, session_ids)).fetchall()) if sub else {}
        return counts, cursors

    # -- messages (slice 2b) -----------------------------------------------------
    #
    # A note or an ask from one session (or a person) to another session of
    # the same company. Information, never an instruction and never an
    # approval: it reaches an interactive session only through its own hook,
    # between turns, and a fleet ghost through the PostToolUse hook its run
    # installs. Nothing here types into a terminal.

    _MSG_COLUMNS = ("m.id, m.number, m.from_session, m.from_actor, m.to_session, m.kind, m.text, m.refs, m.reply_to, m.thread_root, m.hop, "
                    "m.expires_at, m.bound_generation, m.state, m.reason, m.created_at, m.updated_at, fs.short_id, fs.ghost, ts.short_id, "
                    "m.delivered_to, m.reply, m.ack")

    def _session_by_ref(self, conn, tenant: Tenant, ref: str, lock: bool = False):
        """(id, short_id, kind, opened_by, ghost) of a session named by
        `ses_…` or `GS-n` in this tenant, or None."""
        short = _SHORT_RE.fullmatch(ref or "")
        if short:
            where, value = "short_id = %s", int(short.group(1))
        elif isinstance(ref, str) and ids.ID_RE.fullmatch(ref) and ref.startswith("ses_"):
            where, value = "id = %s", ref
        else:
            return None
        return conn.execute(f"SELECT id, short_id, kind, opened_by, ghost FROM session WHERE tenant_id = %s AND {where}" + (" FOR UPDATE" if lock else ""),
                            (tenant.id, value)).fetchone()

    @staticmethod
    def _mailbox_of(conn, tenant: Tenant, session_id: str, kind: str) -> tuple:
        """(accept, from kinds): the row, or the default by kind (off for an
        interactive session, on for the others)."""
        row = conn.execute("SELECT accept, from_kinds FROM mailbox WHERE tenant_id = %s AND session_id = %s", (tenant.id, session_id)).fetchone()
        if row is not None:
            return row[0], list(row[1] or [])
        return ("off" if kind == "interactive" else "on"), list(SENDER_KINDS)

    @staticmethod
    def _registration_of(conn, tenant: Tenant, session_id: str, active: bool = True):
        """(registered_by, engine, engine_session, adapter, machine_id, pane_id, generation, state) or None."""
        return conn.execute("SELECT registered_by, engine, engine_session, adapter, machine_id, pane_id, generation, state FROM registration "
                            "WHERE tenant_id = %s AND session_id = %s" + (" AND state = 'active'" if active else ""), (tenant.id, session_id)).fetchone()

    def _message_event(self, conn, tenant: Tenant, session_id: str, kind: str, key: str, payload: dict, now: datetime, actor: dict | None = None) -> None:
        seq = self._next_seq(conn, tenant, session_id)
        self._store_event(conn, tenant, session_id, seq, kind, key, payload, now, actor=actor)

    def _stale(self, conn, tenant: Tenant, session_id: str, generation: int | None, now: datetime) -> int:
        """Notes queued for an older generation of this session's pane
        become `stale_pane`: they are never put into the new session."""
        rows = conn.execute("UPDATE message SET state = 'stale_pane', reason = 'generation_moved_on', updated_at = %s WHERE tenant_id = %s "
                            "AND to_session = %s AND state IN ('queued', 'held') AND bound_generation IS NOT NULL "
                            "AND (%s::bigint IS NULL OR bound_generation <> %s) RETURNING id", (now, tenant.id, session_id, generation, generation)).fetchall()
        for (message_id,) in rows:
            self._message_event(conn, tenant, session_id, "message.state", f"message/{message_id}/stale_pane",
                                {"message_id": message_id, "state": "stale_pane", "reason": "generation_moved_on", "by": "store"}, now)
        return len(rows)

    def send_message(self, tenant: Tenant, sender: dict, to_ref: str, data: dict, screened: list = ()) -> tuple:
        """One message: (HTTP status, body). `sender` is {party: the sending
        session's id or person:<sub>, session_id, actor {kind, id}, kind:
        ghost|vector|person}; `data` was checked by check_message. Same
        tenant only: a session of any other company is not found, like one
        that does not exist (no oracle). `screened`: the credentials a
        person's words held before they were taken out (`secrets_in`); the
        person is told to rotate them."""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            number = conn.execute("SELECT next_message FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,)).fetchone()[0]
            to = self._session_by_ref(conn, tenant, to_ref)
            if to is None:
                return NOT_FOUND
            if sender.get("session_id") == to[0]:
                return 400, error("bad_request", "a session does not message itself")
            waits = sender["kind"] == "person" and to[2] == "fleet_task" and sender.get("session_id") is None
            if data["expires_in"] is None:
                data = {**data, "expires_in": MAX_WAITING_NOTE_SECONDS if waits else DEFAULT_MESSAGE_SECONDS}
            elif data["expires_in"] > MAX_MESSAGE_SECONDS and not waits:
                return 400, error("bad_request", "only a person's note to a ghost's work waits longer than a day")
            if data["kind"] == "steer":
                caps = conn.execute("SELECT capabilities FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, to[0])).fetchone()[0] or {}
                if not waits or (caps.get("steer") or {}).get("state") != "available":
                    return 409, {**error("not_enabled", "steering is not turned on for this session"),
                                 "say": "Steering isn't turned on for this ghost's work. Send a note instead: the ghost reads it as information."}
            message_id = ids.message_id(tenant.id, sender["party"], data["key"])
            digest = hashlib.sha256(canonical({"to": to[0], "kind": data["kind"], "text": data["text"], "reply_to": data["reply_to"],
                                               "refs": data["refs"], "expires_in": data["expires_in"]})).hexdigest()
            found = conn.execute("SELECT state, digest, number, reason FROM message WHERE tenant_id = %s AND id = %s", (tenant.id, message_id)).fetchone()
            if found is not None:
                if found[1] != digest:
                    return 409, error("conflict", "this key was used for another message")
                return 200, {"schema": SCHEMA, "status": "duplicate", "message_id": message_id, "number": found[2], "state": found[0], "reason": found[3],
                             **({"delivery": self._delivery(conn, tenant, to, now)} if waits else {})}
            hop, thread_root, parent = 1, message_id, None
            if data["reply_to"]:
                parent = conn.execute("SELECT from_session, to_session, hop, thread_root, state FROM message WHERE tenant_id = %s AND id = %s FOR UPDATE",
                                      (tenant.id, data["reply_to"])).fetchone()
                if parent is None or to[0] not in (parent[0], parent[1]):
                    return 400, error("bad_request", "a reply goes back to the conversation it answers")
                hop, thread_root = parent[2] + 1, parent[3]
                if hop > MAX_HOP:
                    self.log(event="message", decision="refused", reason="hop_limit", tenant=tenant.slug)
                    return 409, error("round_cap", "a reply chain stops at three hops: a fourth is refused")
            pair_key = "|".join(sorted((sender["party"], to[0])))
            accept, from_kinds = self._mailbox_of(conn, tenant, to[0], to[2])
            state, reason = "queued", None
            if sender["kind"] not in from_kinds:
                state, reason = "refused", "sender_not_accepted"
            else:
                hour, day = conn.execute("SELECT count(*) FILTER (WHERE created_at > %s), count(*) FROM message WHERE tenant_id = %s AND pair_key = %s "
                                         "AND created_at > %s AND state <> 'refused'",
                                         (now - timedelta(hours=1), tenant.id, pair_key, now - timedelta(days=1))).fetchone()
                thread = conn.execute("SELECT count(*) FROM message WHERE tenant_id = %s AND thread_root = %s AND state <> 'refused'",
                                      (tenant.id, thread_root)).fetchone()[0] if parent is not None else 0
                if hour >= PAIR_HOUR_CAP or day >= PAIR_DAY_CAP or thread >= THREAD_CAP:
                    state, reason = "held", "round_cap"
            registration = self._registration_of(conn, tenant, to[0])
            bound = registration[6] if registration else None
            expires = now + timedelta(seconds=data["expires_in"])
            conn.execute("INSERT INTO message (tenant_id, id, number, from_session, from_actor, to_session, kind, text, refs, reply_to, thread_root, hop, "
                         "pair_key, expires_at, bound_generation, digest, state, reason, created_at, updated_at) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (tenant.id, message_id, number, sender.get("session_id"), Jsonb(sender["actor"]), to[0], data["kind"], data["text"],
                          Jsonb(data["refs"]), data["reply_to"], thread_root, hop, pair_key, expires, bound, digest, state, reason, now, now))
            conn.execute("UPDATE tenant SET next_message = %s WHERE id = %s", (number + 1, tenant.id))
            from_short = None
            if sender.get("session_id"):
                row = conn.execute("SELECT short_id FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, sender["session_id"])).fetchone()
                from_short = f"GS-{row[0]}" if row else None
            self._message_event(conn, tenant, to[0], "message.sent", f"message/{message_id}", {
                "message_id": message_id, "number": number, "kind": data["kind"], "from_session": sender.get("session_id"), "from_short": from_short,
                "from_actor": sender["actor"], "to_session": to[0], "hop": hop, "thread_root": thread_root, "reply_to": data["reply_to"],
                "refs": data["refs"], "expires_at": iso(expires), "state": state, "reason": reason, "bound_generation": bound,
            }, now, actor=sender["actor"])
            # A reply from the session a message went to answers it.
            if parent is not None and parent[4] in ("queued", "delivered", "read") and sender.get("session_id") == parent[1]:
                conn.execute("UPDATE message SET state = 'answered', updated_at = %s WHERE tenant_id = %s AND id = %s", (now, tenant.id, data["reply_to"]))
                self._message_event(conn, tenant, parent[1], "message.state", f"message/{data['reply_to']}/answered",
                                    {"message_id": data["reply_to"], "state": "answered", "reason": None, "by": "store"}, now)
            delivery = self._delivery(conn, tenant, to, now) if waits else None
            screened = list(screened) if sender["kind"] == "person" else []
            if screened:
                # A key or token pasted in: kept without it, and the poster told to rotate it (the related change).
                insert_notice(conn, tenant, sender["actor"]["id"], f"secret-pasted:{message_id}", to[0], None, "show", "digest", "card", None,
                              rotate_words(screened), f"/c/{tenant.slug}/s/{to[0]}", 0)
        self.log(event="message", decision=state, reason=reason or "ok", tenant=tenant.slug, sender=sender["kind"], hop=hop)
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "status": "sent", "message_id": message_id, "number": number, "state": state, "reason": reason,
                     "expires_at": iso(expires), **({"delivery": delivery} if delivery else {}),
                     **({"screened": screened, "say": rotate_words(screened)} if screened else {})}

    def _delivery(self, conn, tenant: Tenant, to, now: datetime) -> dict:
        """When a person's note to a ghost's work will be read, in the words a
        screen prints: now (a run is working), at its next run, or not at all
        unless the work starts again (the session ended)."""
        short = f"GS-{to[1]}"
        closed = conn.execute("SELECT closed_at FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, to[0])).fetchone()[0]
        if closed is not None:
            last = conn.execute("SELECT type FROM event WHERE tenant_id = %s AND session_id = %s AND type IN ('pr.merged', 'pr.closed') "
                                "ORDER BY seq DESC LIMIT 1", (tenant.id, to[0])).fetchone()
            how = "merged" if last and last[0] == "pr.merged" else "closed"
            return {"when": "ended", "say": f"{short} has ended ({how}). Your note is kept, but nothing reads it unless the work starts again."}
        seen = conn.execute("SELECT last_at FROM ghost_seen WHERE tenant_id = %s AND session_id = %s", (tenant.id, to[0])).fetchone()
        if seen and seen[0] > now - timedelta(seconds=GHOST_LIVE_SECONDS):
            return {"when": "now", "say": f"A ghost is working on {short}: it reads your note before its next step."}
        return {"when": "next_run", "say": f"No ghost is working on {short} right now. Your note waits and is handed to its next run when it starts "
                                           f"(kept for a week)."}

    def _note(self, tenant: Tenant, row, body: bool = True) -> dict:
        """A message as a reader sees it. `body`: the text too (members);
        a viewer reads only what it is and where it went."""
        actor = row[3] or {}
        return {"message_id": row[0], "number": row[1], "kind": row[5], "text": row[6] if body else None, "refs": row[7], "reply_to": row[8],
                "thread_root": row[9], "hop": row[10], "expires_at": iso(row[11]), "bound_generation": row[12], "state": row[13], "reason": row[14],
                "created_at": iso(row[15]), "updated_at": iso(row[16]), "to_session": row[4], "to_short": f"GS-{row[19]}" if row[19] else None,
                "from": {"session_id": row[2], "short_id": f"GS-{row[17]}" if row[17] else None, "kind": actor.get("kind"),
                         "ghost": (row[18] or {}).get("id") if row[2] else None,
                         "sub": actor.get("id") if actor.get("kind") == "person" else None},
                "tenant": tenant.slug,
                # Talk and steer (docs/sessions.md, "A note to a running ghost"): the run that took it, the ghost's answer.
                "delivered_to": row[20], "reply": row[21] if body else None,
                "ack": ({**row[22], "changes": row[22].get("changes") if body else None} if row[22] else None)}

    def _notes_query(self, where: str) -> str:
        return (f"SELECT {self._MSG_COLUMNS} FROM message m LEFT JOIN session fs ON fs.tenant_id = m.tenant_id AND fs.id = m.from_session "
                f"JOIN session ts ON ts.tenant_id = m.tenant_id AND ts.id = m.to_session WHERE m.tenant_id = %s AND {where}")

    def messages(self, tenant: Tenant, session_id: str, after: int, body: bool, limit: int = 200) -> dict | None:
        """A session's messages, to it and from it, after a message number."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            if conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone() is None:
                return None
            rows = conn.execute(self._notes_query("(m.to_session = %s OR m.from_session = %s) AND m.number > %s") + " ORDER BY m.number LIMIT %s",
                                (tenant.id, session_id, session_id, after, limit)).fetchall()
            notes = [self._note(tenant, row, body) for row in rows]
            # Reactions on a work thread's messages, for those who read their words (docs/sessions.md, "Reactions").
            reacted = self._reactions_of(conn, tenant, "thread", [n["message_id"] for n in notes if n.get("message_id")], None) if body else {}
        for note in notes:
            if body:
                note["reactions"] = reacted.get(note.get("message_id"), [])
        return {"schema": SCHEMA, "messages": notes, "next": notes[-1]["number"] if len(notes) == limit else None}

    def mailbox(self, tenant: Tenant, sub: str, session_id: str, generation: int, engine_session: str) -> tuple:
        """What a registered session's own hook fetches at the start of a
        turn: its queued notes, only if its mailbox takes notes, only for the
        account that registered it, and only while the generation and the
        engine session are the ones registered now. Otherwise `stale_pane`:
        a recycled pane never gets the old session's mail."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            session = self._session_by_ref(conn, tenant, session_id, lock=True)
            if session is None:
                return NOT_FOUND
            registration = self._registration_of(conn, tenant, session[0])
            if registration is None or registration[0] != sub:
                return 403, error("forbidden", "only the account that registered this session reads its mailbox")
            if registration[6] != generation or registration[2] != engine_session:
                return 409, {**error("stale_pane", "this pane moved on to another session; register again"), "generation": registration[6]}
            self._stale(conn, tenant, session[0], generation, now)
            accept, from_kinds = self._mailbox_of(conn, tenant, session[0], session[2])
            rows = [] if accept == "off" else conn.execute(
                self._notes_query("m.to_session = %s AND m.state = 'queued' AND m.expires_at > %s AND (m.bound_generation IS NULL OR m.bound_generation = %s)")
                + " ORDER BY m.number LIMIT 50", (tenant.id, session[0], now, generation)).fetchall()
        notes = [self._note(tenant, row) for row in rows]
        return 200, {"schema": SCHEMA, "accept": accept, "from": from_kinds, "generation": generation, "notes": notes}

    def set_mailbox(self, tenant: Tenant, sub: str, role: str, session_id: str, accept: str, from_kinds: list) -> tuple:
        """Only the account that registered (or opened) the session, or an
        owner of the company, sets its mailbox."""
        from psycopg.types.json import Jsonb

        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            session = self._session_by_ref(conn, tenant, session_id)
            if session is None:
                return NOT_FOUND
            registration = self._registration_of(conn, tenant, session[0], active=False)
            if not (role == "owner" or (registration is not None and registration[0] == sub) or session[3] == sub):
                return 403, error("forbidden", "only the session's own account or an owner sets its mailbox")
            conn.execute("INSERT INTO mailbox (tenant_id, session_id, accept, from_kinds, updated_by, updated_at) VALUES (%s, %s, %s, %s, %s, now()) "
                         "ON CONFLICT (tenant_id, session_id) DO UPDATE SET accept = EXCLUDED.accept, from_kinds = EXCLUDED.from_kinds, "
                         "updated_by = EXCLUDED.updated_by, updated_at = now()", (tenant.id, session[0], accept, Jsonb(from_kinds), sub))
        return 200, {"schema": SCHEMA, "session_id": session[0], "accept": accept, "from": from_kinds}

    def message_state(self, tenant: Tenant, sub: str, message_id: str, state: str, generation: int) -> tuple:
        """A registered session's hook says what became of a note:
        delivered (put into the turn), read, or declined (the owner said no
        in preview). Only for its own account and its current generation."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT to_session, state, bound_generation FROM message WHERE tenant_id = %s AND id = %s FOR UPDATE",
                               (tenant.id, message_id)).fetchone()
            registration = self._registration_of(conn, tenant, row[0]) if row else None
            if row is None or registration is None or registration[0] != sub:
                return NOT_FOUND
            if registration[6] != generation or (row[2] is not None and row[2] != generation):
                self._stale(conn, tenant, row[0], registration[6], now)
                return 409, {**error("stale_pane", "this note was for another session on that pane; it is never delivered"), "generation": registration[6]}
            return self._move(conn, tenant, message_id, row[0], row[1], state, now, by="hook")

    def _move(self, conn, tenant: Tenant, message_id: str, to_session: str, current: str, state: str, now: datetime, by: str, reason=None,
              run: str | None = None) -> tuple:
        allowed = {"delivered": ("queued",), "read": ("queued", "delivered"), "declined": ("queued", "delivered", "held"),
                   "queued": ("held",)}[state]
        if current == state:
            return 200, {"schema": SCHEMA, "message_id": message_id, "state": state, "status": "unchanged"}
        if current not in allowed:
            return 409, {**error("conflict", f"a {current} message cannot become {state}"), "state": current}
        conn.execute("UPDATE message SET state = %s, reason = %s, updated_at = %s WHERE tenant_id = %s AND id = %s", (state, reason, now, tenant.id, message_id))
        # A note queued again for a new run is delivered and read again: one key per run.
        self._message_event(conn, tenant, to_session, "message.state", f"message/{message_id}/{state}" + ("" if state != "queued" else f"/{iso(now)}")
                            + (f"/{run}" if run and state in ("delivered", "read") else ""),
                            {"message_id": message_id, "state": state, "reason": reason, "by": by}, now)
        return 200, {"schema": SCHEMA, "message_id": message_id, "state": state, "status": "applied"}

    def release(self, tenant: Tenant, role: str, message_id: str, drop: bool) -> tuple:
        """An owner releases a message held at a cap (it is queued, bound to
        the recipient's current generation) or drops it (declined)."""
        if role != "owner":
            return 403, error("forbidden", "only an owner releases or drops a held message")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            row = conn.execute("SELECT to_session, state FROM message WHERE tenant_id = %s AND id = %s FOR UPDATE", (tenant.id, message_id)).fetchone()
            if row is None:
                return NOT_FOUND
            if row[1] != "held":
                return 409, {**error("conflict", "only a held message is released or dropped"), "state": row[1]}
            if drop:
                answer = self._move(conn, tenant, message_id, row[0], "held", "declined", now, by="owner", reason="dropped_by_owner")
            else:
                registration = self._registration_of(conn, tenant, row[0])
                conn.execute("UPDATE message SET bound_generation = %s WHERE tenant_id = %s AND id = %s",
                             (registration[6] if registration else None, tenant.id, message_id))
                answer = self._move(conn, tenant, message_id, row[0], "held", "queued", now, by="owner", reason="released_by_owner")
        self.after_commit(tenant.id)
        return answer

    def ghost_notes(self, conn, tenant: Tenant, session_id: str, now: datetime, run: str | None = None) -> list:
        """The notes of a fleet ghost's own session that its run should put
        into a turn (its PostToolUse hook): the queued ones, and those this
        same run took but never said it read (an answer lost on the way:
        shown again by this run, never by another)."""
        kind = conn.execute("SELECT kind FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
        if kind is None:
            return []
        accept, _from = self._mailbox_of(conn, tenant, session_id, kind[0])
        if accept == "off":
            return []
        rows = conn.execute(self._notes_query("m.to_session = %s AND m.expires_at > %s AND m.bound_generation IS NULL "
                                              "AND (m.state = 'queued' OR (m.state = 'delivered' AND m.delivered_to = %s))")
                            + " ORDER BY m.number LIMIT 20", (tenant.id, session_id, now, run or "-")).fetchall()
        return [self._note(tenant, row) for row in rows]

    def ghost_seen(self, tenant: Tenant, session_id: str, run: str) -> None:
        """A run of this session called through its grant. When the run is a
        new one, a note an earlier run took and never read goes back in the
        queue for this one (it never reached that run's model, or the
        machine went before it could say so)."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            if conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone() is None:
                return
            before = conn.execute("SELECT run FROM ghost_seen WHERE tenant_id = %s AND session_id = %s FOR UPDATE", (tenant.id, session_id)).fetchone()
            conn.execute("INSERT INTO ghost_seen (tenant_id, session_id, run, last_at) VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id, session_id) "
                         "DO UPDATE SET run = EXCLUDED.run, last_at = EXCLUDED.last_at", (tenant.id, session_id, run, now))
            if before is not None and before[0] == run:
                return
            rows = conn.execute("UPDATE message SET state = 'queued', delivered_to = NULL, reason = 'not_read_by_its_run', updated_at = %s "
                                "WHERE tenant_id = %s AND to_session = %s AND state = 'delivered' AND delivered_to IS NOT NULL AND delivered_to <> %s "
                                "RETURNING id", (now, tenant.id, session_id, run)).fetchall()
            for (message_id,) in rows:
                self._message_event(conn, tenant, session_id, "message.state", f"message/{message_id}/queued/{run}",
                                    {"message_id": message_id, "state": "queued", "reason": "not_read_by_its_run", "by": "store"}, now)
        if before is None or before[0] != run:
            self.after_commit(tenant.id)

    def _who_sent(self, tenant: Tenant, row) -> str:
        """The sender of a note, in words for the transcript."""
        actor = row[3] or {}
        if row[2]:
            return f"GS-{row[17]}" if row[17] else "another session"
        if actor.get("kind") == "person" and str(actor.get("id") or "").startswith("github:"):
            # An allowed actor's comment on the ticket's GitHub issue (docs/sessions.md, "Comments that steer").
            return f"{actor['id'][7:]} (a comment on the GitHub issue)"
        if actor.get("kind") == "person":
            names = tenant.names_of(actor.get("id"))
            role = next((r for who, r in tenant.members if who == actor.get("id")), None)
            return names[0] if names else ({"owner": "an owner", "member": "a member"}.get(role, "a person"))
        return "someone"

    def ghost_delivered(self, tenant: Tenant, session_id: str, message_id: str, run: str | None = None) -> tuple:
        """The run's hook is about to put this note into a turn. A note goes
        to one run: the same run may claim it again (its answer was lost),
        another run may not. The transcript shows it arriving."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT to_session, state, delivered_to FROM message WHERE tenant_id = %s AND id = %s FOR UPDATE",
                               (tenant.id, message_id)).fetchone()
            if row is None or row[0] != session_id:
                return NOT_FOUND
            if row[1] != "queued" and run is not None and row[2] is not None and row[2] != run:
                return 409, {**error("conflict", "another run of this session took this note"), "state": row[1]}
            answer = self._move(conn, tenant, message_id, row[0], row[1], "delivered", now, by="ghost", run=run)
            if answer[0] == 200 and answer[1].get("status") == "applied":
                if run is not None:
                    conn.execute("UPDATE message SET delivered_to = %s WHERE tenant_id = %s AND id = %s", (run, tenant.id, message_id))
                note = conn.execute(self._notes_query("m.id = %s"), (tenant.id, message_id)).fetchone()
                label = {"steer": "A steer", "ask": "A question"}.get(note[5], "A note")
                transcripts.add(conn, tenant.id, session_id, f"note/{message_id}", "note", f"{label} from {self._who_sent(tenant, note)}: {note[6]}", now, run)
        self.after_commit(tenant.id)
        return answer

    def ghost_read(self, tenant: Tenant, session_id: str, message_id: str, run: str | None = None) -> tuple:
        """The run's model took another step after the note reached it."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT to_session, state, delivered_to FROM message WHERE tenant_id = %s AND id = %s FOR UPDATE",
                               (tenant.id, message_id)).fetchone()
            if row is None or row[0] != session_id:
                return NOT_FOUND
            if row[1] in ("answered", "acknowledged"):
                return 200, {"schema": SCHEMA, "message_id": message_id, "state": row[1], "status": "unchanged"}
            if run is not None and row[2] is not None and row[2] != run:
                return 409, {**error("conflict", "another run of this session took this note"), "state": row[1]}
            answer = self._move(conn, tenant, message_id, row[0], row[1], "read", now, by="ghost", run=run)
        self.after_commit(tenant.id)
        return answer

    def ghost_reply(self, tenant: Tenant, session_id: str, message_id: str, data: dict, run: str | None = None) -> tuple:
        """The ghost answers a note sent to its session: its words (`text`),
        and for a steer what it changes in its plan (`changes`) and whether
        the steer conflicts with the ticket's acceptance (`conflicts`). Once:
        the same answer again is `unchanged`, another is a conflict."""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT to_session, state, kind, reply, ack, delivered_to FROM message WHERE tenant_id = %s AND id = %s FOR UPDATE",
                               (tenant.id, message_id)).fetchone()
            if row is None or row[0] != session_id:
                return NOT_FOUND
            steer = row[2] == "steer"
            if steer and (data.get("changes") is None or data.get("conflicts") is None):
                return 400, error("bad_request", "a steer is acknowledged with `changes` (what it changes in the plan) and `conflicts` (true or false)")
            ack = {"changes": data["changes"], "conflicts": data["conflicts"]} if steer else None
            if row[1] in ("answered", "acknowledged"):
                if row[3] == data.get("text") and row[4] == ack:
                    return 200, {"schema": SCHEMA, "message_id": message_id, "state": row[1], "status": "unchanged"}
                return 409, {**error("conflict", "this note was answered already"), "state": row[1]}
            if row[1] not in ("delivered", "read"):
                return 409, {**error("conflict", f"a {row[1]} note cannot be answered"), "state": row[1]}
            if run is not None and row[5] is not None and row[5] != run:
                return 409, {**error("conflict", "another run of this session took this note"), "state": row[1]}
            state = "acknowledged" if steer else "answered"
            conn.execute("UPDATE message SET state = %s, reply = %s, ack = %s, updated_at = %s WHERE tenant_id = %s AND id = %s",
                         (state, data.get("text"), Jsonb(ack) if ack else None, now, tenant.id, message_id))
            payload = {"message_id": message_id, "state": state, "reason": None, "by": "ghost"}
            if steer:
                payload["conflicts"] = bool(data["conflicts"])
            self._message_event(conn, tenant, session_id, "message.state", f"message/{message_id}/{state}", payload, now)
            note = conn.execute(self._notes_query("m.id = %s"), (tenant.id, message_id)).fetchone()
            who = self._who_sent(tenant, note)
            if steer:
                words = (f"Steer from {who}: it conflicts with the ticket's acceptance, so the ghost did not follow it. {data['changes']}" if data["conflicts"]
                         else f"Steer from {who} acknowledged. It changes: {data['changes']}")
                if data.get("text"):
                    words += f"\n{data['text']}"
            else:
                words = f"Reply to {who}: {data['text']}"
            transcripts.add(conn, tenant.id, session_id, f"reply/{message_id}", "reply", words, now, run)
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "message_id": message_id, "state": state, "status": "applied"}

    # -- transcripts ---------------------------------------------------------------

    def transcript_append(self, tenant: Tenant, session_id: str, run: str, lines: list) -> tuple:
        """A run's batch for its own session (the grant's anchor). The session
        must exist: the tick opens it when it starts the run, and a run that
        is quicker is told to send again (`409 no_session_yet`)."""
        now = datetime.now(timezone.utc)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            if conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone() is None:
                return 409, error("no_session_yet", "the session is not open yet; send the same lines again in a little while")
            answer = transcripts.append(conn, tenant.id, session_id, run, lines, now)
        return 200, {"schema": SCHEMA, **answer}

    def _transcript_days(self, conn, tenant: Tenant) -> int:
        row = conn.execute("SELECT retention FROM tenant WHERE id = %s", (tenant.id,)).fetchone()
        return {**DEFAULT_RETENTION, **((row[0] if row else None) or {})}["transcript_days"]

    def transcript(self, tenant: Tenant, session_id: str, after: int, limit: int, body: bool) -> dict | None:
        """A page of a session's transcript and where it stands; None for a
        session that is not there."""
        now = datetime.now(timezone.utc)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            if conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone() is None:
                return None
            lines = transcripts.page(conn, tenant.id, session_id, after, limit, body)
            state = transcripts.state_of(conn, tenant.id, session_id, now, self._transcript_days(conn, tenant))
        return {"schema": SCHEMA, "lines": lines, "next": lines[-1]["n"] if lines and lines[-1]["n"] < state["lines"] else None, "state": state}

    # -- proof editions (slice 2b) ------------------------------------------------

    _EDN_COLUMNS = ("e.id, e.session_id, e.number, e.created_by, e.items, e.audience, e.note, e.expires_at, e.state, e.previewed_at, e.sealed_at, "
                    "e.sealed_sha256, e.revoked_at, e.publish, e.created_at, s.short_id, e.digest")

    def create_edition(self, tenant: Tenant, sub: str, role: str | None, session_id: str, data: dict) -> tuple:
        """A draft: items from this session's stored files, an audience, an
        expiry. `data` was checked by check_edition."""
        from psycopg.types.json import Jsonb

        if role not in ("owner", "member"):
            return 403, error("forbidden", "a viewer reads only")
        digest = hashlib.sha256(canonical({k: data[k] for k in ("items", "audience", "expires_at", "note")})).hexdigest()
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            session = conn.execute("SELECT id, next_edition FROM session WHERE tenant_id = %s AND id = %s FOR UPDATE", (tenant.id, session_id)).fetchone()
            if session is None:
                return NOT_FOUND
            edition_id = ids.edition_id(tenant.id, session_id, sub, data["key"])
            found = conn.execute("SELECT digest, number, state FROM edition WHERE tenant_id = %s AND id = %s", (tenant.id, edition_id)).fetchone()
            if found is not None:
                if found[0] != digest:
                    return 409, error("conflict", "this key was used for another edition")
                return 200, {"schema": SCHEMA, "status": "duplicate", "edition_id": edition_id, "number": found[1], "state": found[2]}
            wanted = sorted({item["artifact_id"] for item in data["items"]})
            have = {r[0] for r in conn.execute("SELECT id FROM artifact WHERE tenant_id = %s AND session_id = %s AND id = ANY(%s)",
                                               (tenant.id, session_id, wanted)).fetchall()}
            if have != set(wanted):
                return 400, error("bad_request", "an item names a file this session did not store")
            number = session[1]
            conn.execute("UPDATE session SET next_edition = %s WHERE tenant_id = %s AND id = %s", (number + 1, tenant.id, session_id))
            conn.execute("INSERT INTO edition (tenant_id, id, session_id, number, created_by, items, audience, note, expires_at, digest) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (tenant.id, edition_id, session_id, number, sub, Jsonb(data["items"]), Jsonb(data["audience"]), data["note"],
                          parse_time(data["expires_at"]), digest))
        self.log(event="edition", decision="draft", tenant=tenant.slug, items=len(data["items"]))
        return 200, {"schema": SCHEMA, "status": "created", "edition_id": edition_id, "number": number, "state": "draft"}

    @staticmethod
    def edition_access(row, sub: str | None, role: str | None, now: datetime) -> str | None:
        """`manage` (who cut it, or an owner), `audience` (a recipient of a
        sealed or revoked edition), or None (404). A sub in the audience
        need not be a member of the company."""
        if sub and (row[3] == sub or role == "owner"):
            return "manage"
        audience = row[5] or {}
        if row[8] != "draft" and ((sub and sub in audience.get("subs", [])) or (role in ("owner", "member") and role in audience.get("roles", []))):
            return "audience"
        return None

    def _edition_row(self, conn, tenant: Tenant, edition_id: str, lock: bool = False):
        if not isinstance(edition_id, str) or not re.fullmatch(r"edn_[0-9a-hjkmnp-tv-z]{26}", edition_id):
            return None
        return conn.execute(f"SELECT {self._EDN_COLUMNS} FROM edition e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
                            "WHERE e.tenant_id = %s AND e.id = %s" + (" FOR UPDATE OF e" if lock else ""), (tenant.id, edition_id)).fetchone()

    def _edition_view(self, conn, tenant: Tenant, row, manage: bool) -> dict:
        items = row[4] or []
        files = {r[0]: r for r in conn.execute("SELECT id, name, kind, bytes, sha256 FROM artifact WHERE tenant_id = %s AND id = ANY(%s)",
                                                (tenant.id, sorted({i["artifact_id"] for i in items}))).fetchall()}
        publish = row[13] or None
        out = {
            "schema": SCHEMA, "edition_id": row[0], "session_id": row[1], "short_session": f"GS-{row[15]}", "number": row[2], "state": row[8],
            "note": row[6], "expires_at": iso(row[7]), "sealed_at": iso(row[10]), "sealed_sha256": row[11],
            "items": [{"n": n, "artifact_id": item["artifact_id"], "name": files[item["artifact_id"]][1], "kind": files[item["artifact_id"]][2],
                       "bytes": files[item["artifact_id"]][3], "sha256": files[item["artifact_id"]][4], "clip": item.get("clip"), "hunk": item.get("hunk"),
                       "url": f"/v1/t/{tenant.slug}/editions/{row[0]}/items/{n}"}
                      for n, item in enumerate(items, 1) if item["artifact_id"] in files],
            "published": {"expires_at": publish.get("expires_at"), "state": publish.get("state")} if publish else None,
            "manage": manage,
        }
        if manage:
            out.update(audience=row[5], created_by=row[3], previewed_at=iso(row[9]), revoked_at=iso(row[12]), created_at=iso(row[14]))
            if publish:
                out["published"]["url"] = publish.get("url")
        return out

    def edition(self, tenant: Tenant, edition_id: str, sub: str | None, role: str | None) -> tuple:
        now = datetime.now(timezone.utc)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = self._edition_row(conn, tenant, edition_id)
            access = self.edition_access(row, sub, role, now) if row else None
            if access is None:
                return NOT_FOUND
            if access == "audience":
                if row[8] == "revoked":
                    return 410, error("withdrawn", "This edition was withdrawn")
                if row[7] <= now:
                    return 410, error("expired", "This edition has expired")
            return 200, self._edition_view(conn, tenant, row, access == "manage")

    def preview_edition(self, tenant: Tenant, edition_id: str, sub: str, role: str | None, as_: str) -> tuple:
        """What one recipient would see (a sub, or a role), exactly; the one
        who cuts the edition looks before sealing it."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = self._edition_row(conn, tenant, edition_id, lock=True)
            if row is None or self.edition_access(row, sub, role, now) != "manage":
                return NOT_FOUND
            if as_ in ("owner", "member"):
                target_sub, target_role = None, as_
            else:
                target_sub = as_
                found = conn.execute("SELECT role FROM member WHERE tenant_id = %s AND sub = %s", (tenant.id, as_)).fetchone()
                target_role = found[0] if found else None
            # As the recipient would see it once sealed.
            sealed = list(row)
            sealed[8], sealed[3] = "sealed", ""
            access = self.edition_access(sealed, target_sub, target_role, now)
            if row[8] == "draft":
                conn.execute("UPDATE edition SET previewed_at = %s, updated_at = %s WHERE tenant_id = %s AND id = %s", (now, now, tenant.id, edition_id))
            # An owner sees every edition of the company; a recipient, as one.
            visible = access is not None and row[8] != "revoked" and row[7] > now
            view = self._edition_view(conn, tenant, row, False) if visible else None
            if view:
                view["state"] = "sealed" if row[8] == "draft" else row[8]
        return 200, {"schema": SCHEMA, "as": as_, "visible": visible, "edition": view,
                     "says": None if visible else ("This edition was withdrawn" if row[8] == "revoked" and access == "audience" else "not found")}

    def edition_item(self, tenant: Tenant, edition_id: str, n: int, sub: str | None, role: str | None) -> tuple:
        """(status, body) or (200, artifact row) for the port to stream."""
        now = datetime.now(timezone.utc)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = self._edition_row(conn, tenant, edition_id)
            access = self.edition_access(row, sub, role, now) if row else None
            if access is None:
                return NOT_FOUND
            if access == "audience" and row[8] == "revoked":
                return 410, error("withdrawn", "This edition was withdrawn")
            if access == "audience" and row[7] <= now:
                return 410, error("expired", "This edition has expired")
            items = row[4] or []
            if not 1 <= n <= len(items):
                return NOT_FOUND
            found = conn.execute("SELECT bucket, key, name, kind, bytes FROM artifact WHERE tenant_id = %s AND id = %s",
                                 (tenant.id, items[n - 1]["artifact_id"])).fetchone()
        if found is None:
            return NOT_FOUND
        return 200, {"bucket": found[0], "key": found[1], "name": found[2], "kind": found[3], "bytes": found[4]}

    def seal_edition(self, tenant: Tenant, edition_id: str, sub: str, role: str | None) -> tuple:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            row = self._edition_row(conn, tenant, edition_id, lock=True)
            if row is None or self.edition_access(row, sub, role, now) != "manage":
                return NOT_FOUND
            if row[8] == "sealed":
                return 200, {"schema": SCHEMA, "status": "unchanged", "edition_id": edition_id, "number": row[2], "state": "sealed", "sealed_sha256": row[11]}
            if row[8] == "revoked":
                return 409, error("withdrawn", "this edition was withdrawn")
            if row[9] is None:
                return 409, error("not_previewed", "preview the edition first: it is sealed as its recipients will see it")
            if row[7] <= now:
                return 409, error("expired", "this edition's expiry has passed")
            items = row[4] or []
            files = {r[0]: r for r in conn.execute("SELECT id, sha256, bytes FROM artifact WHERE tenant_id = %s AND id = ANY(%s)",
                                                    (tenant.id, sorted({i["artifact_id"] for i in items}))).fetchall()}
            if any(not files.get(i["artifact_id"]) or not files[i["artifact_id"]][1] for i in items):
                return 409, error("bad_request", "an item has no checksum, so it cannot be sealed")
            sealed = hashlib.sha256(canonical({
                "v": 1, "edition_id": edition_id, "session_id": row[1], "number": row[2], "audience": row[5], "expires_at": iso(row[7]),
                "items": [{"n": n, "artifact_id": i["artifact_id"], "sha256": files[i["artifact_id"]][1], "bytes": files[i["artifact_id"]][2],
                           "clip": i.get("clip"), "hunk": i.get("hunk")} for n, i in enumerate(items, 1)],
            })).hexdigest()
            conn.execute("UPDATE edition SET state = 'sealed', sealed_at = %s, sealed_sha256 = %s, updated_at = %s WHERE tenant_id = %s AND id = %s",
                         (now, sealed, now, tenant.id, edition_id))
            self._message_event(conn, tenant, row[1], "edition.sealed", f"edition/{edition_id}/sealed",
                                {"edition_id": edition_id, "number": row[2], "items": len(items), "sealed_sha256": sealed, "expires_at": iso(row[7])},
                                now, actor={"kind": "person", "id": sub[:80]})
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "status": "applied", "edition_id": edition_id, "number": row[2], "state": "sealed", "sealed_sha256": sealed}

    def revoke_edition(self, tenant: Tenant, edition_id: str, sub: str, role: str | None) -> tuple:
        """Withdrawn for its whole audience at once, and its off-lab copy
        removed by the publisher's next pass. (A download made before can't
        be recalled.)"""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            row = self._edition_row(conn, tenant, edition_id, lock=True)
            if row is None or self.edition_access(row, sub, role, now) != "manage":
                return NOT_FOUND
            if row[8] == "revoked":
                return 200, {"schema": SCHEMA, "status": "unchanged", "edition_id": edition_id, "state": "revoked"}
            publish = row[13]
            if publish and publish.get("state") in ("pending", "live"):
                publish = {**publish, "state": "removing"}
            conn.execute("UPDATE edition SET state = 'revoked', revoked_at = %s, publish = %s, updated_at = %s WHERE tenant_id = %s AND id = %s",
                         (now, Jsonb(publish) if publish else None, now, tenant.id, edition_id))
            if row[8] == "sealed":
                self._message_event(conn, tenant, row[1], "edition.revoked", f"edition/{edition_id}/revoked", {"edition_id": edition_id, "number": row[2]},
                                    now, actor={"kind": "person", "id": sub[:80]})
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "status": "applied", "edition_id": edition_id, "state": "revoked"}

    def publish_edition(self, tenant: Tenant, edition_id: str, sub: str, role: str | None, expires_at: datetime) -> tuple:
        """A read-only copy off the lab, with an expiry of at most 30 days:
        the edition publisher copies the sealed items to a random 128-bit
        path and writes a static page that fetches only from there."""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        if not self.config.publish_base:
            return 409, error("not_enabled", "publishing editions is not set up in this lab")
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = self._edition_row(conn, tenant, edition_id, lock=True)
            if row is None or self.edition_access(row, sub, role, now) != "manage":
                return NOT_FOUND
            if row[8] != "sealed":
                return 409, error("withdrawn" if row[8] == "revoked" else "bad_request",
                                  "this edition was withdrawn" if row[8] == "revoked" else "seal the edition first")
            if not now < expires_at <= min(now + timedelta(seconds=MAX_PUBLISH_SECONDS), row[7]):
                return 400, error("bad_request", "expires_at: after now, at most 30 days ahead and not after the edition's own expiry")
            publish = row[13]
            if publish and publish.get("state") in ("pending", "live"):
                return 200, {"schema": SCHEMA, "status": "unchanged", "public_url": publish["url"], "expires_at": publish["expires_at"],
                             "state": publish["state"]}
            path = secrets.token_hex(16)
            publish = {"path": path, "url": f"{self.config.publish_base}/{path}/", "expires_at": iso(expires_at), "state": "pending"}
            conn.execute("UPDATE edition SET publish = %s, updated_at = %s WHERE tenant_id = %s AND id = %s", (Jsonb(publish), now, tenant.id, edition_id))
        self.log(event="edition", decision="publish_queued", tenant=tenant.slug)
        return 200, {"schema": SCHEMA, "status": "queued", "public_url": publish["url"], "expires_at": publish["expires_at"], "state": "pending"}

    def editions_of(self, tenant: Tenant, session_id: str, sub: str | None, role: str | None, service: bool = False) -> dict | None:
        """A session's editions this reader may see. A service reader (the
        board's proof shelf) gets the metadata of the sealed ones only."""
        now = datetime.now(timezone.utc)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            if conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone() is None:
                return None
            rows = conn.execute(f"SELECT {self._EDN_COLUMNS} FROM edition e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
                                "WHERE e.tenant_id = %s AND e.session_id = %s ORDER BY e.number", (tenant.id, session_id)).fetchall()
        out = []
        for row in rows:
            if service:
                if row[8] != "sealed" or row[7] <= now:
                    continue
            else:
                access = self.edition_access(row, sub, role, now)
                if access is None or (access == "audience" and (row[8] == "revoked" or row[7] <= now)):
                    continue
            out.append({"edition_id": row[0], "number": row[2], "state": row[8], "items": len(row[4] or []), "note": row[6],
                        "expires_at": iso(row[7]), "sealed_at": iso(row[10]), "published": bool(row[13] and row[13].get("state") == "live")})
        return {"schema": SCHEMA, "editions": out}

    # -- the edition publisher (slice 2b) -------------------------------------------

    def publish_queue(self, tenants: list) -> dict:
        """What the publisher copies off the lab (sealed editions with a
        publish pending), and what it removes (revoked, or past the
        published expiry)."""
        now = datetime.now(timezone.utc)
        publish, remove = [], []
        for tenant in tenants:
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                rows = conn.execute(f"SELECT {self._EDN_COLUMNS} FROM edition e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
                                    "WHERE e.tenant_id = %s AND e.publish IS NOT NULL AND e.publish->>'state' IN ('pending', 'live', 'removing') "
                                    "ORDER BY e.updated_at LIMIT 50", (tenant.id,)).fetchall()
                for row in rows:
                    p = row[13]
                    gone = row[8] == "revoked" or p["state"] == "removing" or parse_time(p["expires_at"]) <= now or row[7] <= now
                    if gone:
                        remove.append({"tenant": tenant.slug, "edition_id": row[0], "path": p["path"]})
                    elif p["state"] == "pending":
                        items = row[4] or []
                        files = {r[0]: r for r in conn.execute("SELECT id, bucket, key, name, kind, bytes, sha256 FROM artifact WHERE tenant_id = %s "
                                                                "AND id = ANY(%s)", (tenant.id, sorted({i["artifact_id"] for i in items}))).fetchall()}
                        publish.append({
                            "tenant": tenant.slug, "edition_id": row[0], "path": p["path"], "expires_at": p["expires_at"], "number": row[2],
                            "short_session": f"GS-{row[15]}", "note": row[6], "sealed_sha256": row[11],
                            "items": [{"n": n, "bucket": files[i["artifact_id"]][1], "key": files[i["artifact_id"]][2], "name": files[i["artifact_id"]][3],
                                       "kind": files[i["artifact_id"]][4], "bytes": files[i["artifact_id"]][5], "sha256": files[i["artifact_id"]][6],
                                       "clip": i.get("clip"), "hunk": i.get("hunk")} for n, i in enumerate(items, 1) if i["artifact_id"] in files],
                        })
        pages_, pages_remove, watch, keep = [], [], [], []
        for tenant in tenants:
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                for share_id, state, path, html, digest in conn.execute(
                        "SELECT id, state, path, html, sha256 FROM page_share WHERE tenant_id = %s AND kind = 'outside' "
                        "AND state IN ('pending', 'live', 'revoking', 'lapsing') "
                        "ORDER BY created_at LIMIT 200", (tenant.id,)).fetchall():
                    if state == "pending":
                        pages_.append({"tenant": tenant.slug, "share_id": share_id, "path": path, "html": html, "sha256": digest})
                        keep.append(path)
                    elif state == "live":
                        watch.append({"tenant": tenant.slug, "share_id": share_id, "path": path})
                        keep.append(path)
                    else:
                        pages_remove.append({"tenant": tenant.slug, "share_id": share_id, "path": path, "why": "revoked" if state == "revoking" else "lapsed"})
                # Every path the bucket may hold for this company: anything else there is swept away.
                keep += [r[0] for r in conn.execute("SELECT publish->>'path' FROM edition WHERE tenant_id = %s AND publish IS NOT NULL "
                                                    "AND publish->>'state' IN ('pending', 'live', 'removing')", (tenant.id,)).fetchall() if r[0]]
        return {"schema": SCHEMA, "publish": publish, "remove": remove, "pages": pages_, "page_remove": pages_remove, "watch": watch,
                "keep_paths": sorted(set(keep) | {j["path"] for j in remove}), "tenants": [t.slug for t in tenants]}

    def page_share_report(self, tenant: Tenant, share_id: str, path: str, done: str) -> tuple:
        """The publisher says a shared copy is up, or gone (revoked or lapsed)."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            row = conn.execute("SELECT state, path, page_id FROM page_share WHERE tenant_id = %s AND id = %s FOR UPDATE", (tenant.id, share_id)).fetchone()
            if row is None or row[1] != path:
                return NOT_FOUND
            if done == "live":
                if row[0] != "pending":
                    return 409, {**error("conflict", "this copy is not waiting to go up"), "state": row[0]}
                url = f"{self.config.publish_base.rstrip('/')}/{path}/" if getattr(self.config, "publish_base", None) else None
                conn.execute("UPDATE page_share SET state = 'live', published_at = %s, url = %s WHERE tenant_id = %s AND id = %s", (now, url, tenant.id, share_id))
                state = "live"
            else:
                if row[0] not in ("revoking", "lapsing"):
                    return 409, {**error("conflict", "this copy is not being removed"), "state": row[0]}
                state = "removed" if row[0] == "revoking" else "lapsed"
                conn.execute("UPDATE page_share SET state = %s, html = NULL, label = NULL, ended_at = %s WHERE tenant_id = %s AND id = %s",
                             (state, now, tenant.id, share_id))
            session_id = self.ensure_session(conn, tenant, pages.ANCHOR, pages.KIND, "Pages", "pages", now)
            self._store_event(conn, tenant, session_id, self._next_seq(conn, tenant, session_id), "page.share",
                              f"page-share/{share_id}/{state}/{iso(now)}", {"page_id": row[2], "share_id": share_id,
                                                                             "action": {"live": "shared", "removed": "removed", "lapsed": "lapsed"}[state],
                                                                             "lapses_at": None, "kind": "outside"}, now)
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "share_id": share_id, "state": state}

    COUNTING_FRESH = 1800.0

    def note_counting(self, counting: bool) -> None:
        self.opened_counting = (bool(counting), time.monotonic())

    def lapse_by(self) -> str:
        """`use`: a link lapses after its days with no opening (the publisher
        reported, within half an hour, that it reads the openings). `days`:
        it lapses its days after it went up or was last kept."""
        counting, at = self.opened_counting
        return "use" if counting and at is not None and time.monotonic() - at < self.COUNTING_FRESH else "days"

    def page_share_opened(self, tenant: Tenant, opened: list) -> tuple:
        """When each shared copy was last opened, as the host's analytics say
        (read by the publisher, outward): its lapse date moves with it."""
        policy = pages.share_policy(self, tenant)
        changed = 0
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            for entry in opened:
                at = parse_time(entry["at"])
                changed += len(conn.execute("UPDATE page_share SET last_opened_at = %s, lapses_at = GREATEST(lapses_at, %s), warned_at = CASE WHEN "
                                            "lapses_at < %s THEN NULL ELSE warned_at END WHERE tenant_id = %s AND path = %s AND state = 'live' "
                                            "AND (last_opened_at IS NULL OR last_opened_at < %s) RETURNING id",
                                            (at, at + timedelta(days=policy["lapse_days"]), at + timedelta(days=policy["lapse_days"]), tenant.id,
                                             entry["path"], at)).fetchall())
        return 200, {"schema": SCHEMA, "changed": changed}

    def publish_report(self, tenant: Tenant, edition_id: str, path: str, done: str) -> tuple:
        """The publisher says a copy is up (`live`) or gone (`removed`)."""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            row = self._edition_row(conn, tenant, edition_id, lock=True)
            if row is None or not row[13] or row[13].get("path") != path:
                return NOT_FOUND
            publish = dict(row[13])
            if done == "live":
                if publish["state"] != "pending" or row[8] != "sealed":
                    return 409, {**error("conflict", "this copy is not waiting to go up"), "state": publish["state"]}
                publish.update(state="live", published_at=iso(now))
            else:
                publish.update(state="removed", removed_at=iso(now))
            conn.execute("UPDATE edition SET publish = %s, updated_at = %s WHERE tenant_id = %s AND id = %s", (Jsonb(publish), now, tenant.id, edition_id))
            if done == "live":
                self._message_event(conn, tenant, row[1], "edition.published", f"edition/{edition_id}/published/{hashlib.sha256(path.encode()).hexdigest()[:16]}",
                                    {"edition_id": edition_id, "number": row[2], "expires_at": publish["expires_at"]}, now)
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "edition_id": edition_id, "state": publish["state"]}

    # -- the owner's feedback and direction ------------------------------------
    #
    # Information, never approval: nothing here starts, stops or changes
    # anything. The lead reads both (its writers' port) and turns them into
    # what it would make of the owner's words in his private chat: a start
    # request the tick decides by policy.yml, or a drafted change that waits
    # for the owner's yes. The words stay on their rows (class sensitive),
    # never in an event.

    def _open_page_session(self, tenant: Tenant, payload: dict) -> None:
        """An owners-only page job's page session that no event has opened yet
        (`not_open`): the store opens it itself, the owners' from its first
        line, so every path (the page save and its read back, the Files tab,
        the money view) sees one owners' session (docs/pages.md, "A job's own
        page"). Only for an issue's anchor a live owners-only job's record
        names; in its own transaction, after the record's."""
        definition = overview.definition_of(payload)
        anchor = definition.get("page_session")
        if not anchor or definition.get("audience") != "owners" or payload.get("page") is not True:
            return
        now = datetime.now(timezone.utc)
        session_id = ids.session_id(tenant.id, anchor)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            if conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone():
                return
            if not overview.owners_page_anchor(conn, tenant.id, anchor):
                return
            title = f"{str(payload.get('title') or payload.get('id') or 'A job')[:100]}: its page"
            self.ensure_session(conn, tenant, anchor, "fleet_task", title, "schedule", now)
            conn.execute("UPDATE session SET audience = 'owners' WHERE tenant_id = %s AND id = %s", (tenant.id, session_id))
        self.log(event="schedule_page_session", tenant=tenant.slug, job=payload.get("id"), page_session=anchor, session=session_id, result="opened")

    def ensure_session(self, conn, tenant: Tenant, anchor: str, kind: str, title: str, origin: str, now: datetime) -> str:
        """A standing session (VECTOR's) that may not exist yet, opened by the
        store with its `session.opened`, inside the caller's transaction."""
        from psycopg.types.json import Jsonb

        session_id = ids.session_id(tenant.id, anchor)
        if conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone():
            return session_id
        row = conn.execute("SELECT retention, next_short, last_tenant_seq FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,)).fetchone()
        retention, short, tenant_seq = {**DEFAULT_RETENTION, **(row[0] or {})}, row[1], row[2] + 1
        work_id = ids.work_id(tenant.id, anchor)
        conn.execute("INSERT INTO work (tenant_id, id, title, origin) VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id, id) DO NOTHING",
                     (tenant.id, work_id, title, origin))
        conn.execute("INSERT INTO session (tenant_id, id, work_id, kind, anchor, short_id, capabilities, opened_at, updated_at) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)", (tenant.id, session_id, work_id, kind, anchor, short, Jsonb({}), now, now))
        opened = {"kind": kind, "title": title, "origin": origin, "anchor": anchor}
        key = f"open/{session_id}"
        self._insert_event(conn, tenant, session_id, 1, tenant_seq, "session.opened", now, {"kind": "system", "id": "store"}, None, None, "store", key, None,
                           "index", retention, opened, [], hashlib.sha256(canonical(opened)).hexdigest(), ids.event_id(tenant.id, "store", key), now)
        conn.execute("UPDATE tenant SET next_short = %s, last_tenant_seq = %s WHERE id = %s", (short + 1, tenant_seq, tenant.id))
        return session_id

    def _feedback_target(self, conn, tenant: Tenant, kind: str, ref: str, now: datetime) -> str | None:
        """The session a feedback goes into: the session itself, a job's
        standing session, or for a ghost the company's VECTOR session."""
        if kind == "session":
            found = self._session_by_ref(conn, tenant, ref)
            return found[0] if found else None
        if kind == "schedule":
            if not overview.ID_RE.fullmatch(ref):
                return None
            row = conn.execute("SELECT session_id FROM schedule WHERE tenant_id = %s AND id = %s", (tenant.id, ref)).fetchone()
            return row[0] if row else None
        if ref not in self.config.ghost_ids:
            return None
        return self.ensure_session(conn, tenant, "assistant:vector", "assistant", "VECTOR", "vector", now)

    def give_feedback(self, tenant: Tenant, sub: str, role: str | None, data: dict, surface: str) -> tuple:
        if role != "owner":
            return 403, error("forbidden", "feedback is the owners'")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        target, rating, comment = data["target"], data.get("rating"), data.get("comment")
        feedback_id = ids.feedback_id(tenant.id, sub, data["key"])
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            before = conn.execute("SELECT id, created_at, session_id, seq, target_kind, target, rating, comment FROM feedback "
                                  "WHERE tenant_id = %s AND sub = %s AND feedback_key = %s", (tenant.id, sub, data["key"])).fetchone()
            if before is not None:
                if (before[4], before[5], before[6], before[7]) != (target["kind"], target["ref"], rating, comment):
                    return 409, error("conflict", "this key was used for other feedback")
                return 200, {"schema": SCHEMA, "status": "duplicate", "feedback_id": before[0], "at": iso(before[1]),
                             "event": {"session_id": before[2], "seq": before[3]}}
            session_id = self._feedback_target(conn, tenant, target["kind"], target["ref"], now)
            if session_id is None:
                return NOT_FOUND
            seq = self._next_seq(conn, tenant, session_id)
            payload = {"feedback_id": feedback_id, "target_kind": target["kind"], "target": target["ref"], "rating": rating,
                       "has_comment": comment is not None, "surface": surface}
            tenant_seq = self._store_event(conn, tenant, session_id, seq, "feedback.given", f"feedback/{feedback_id}", payload, now,
                                           actor={"kind": "person", "id": sub[:80]})
            conn.execute("INSERT INTO feedback (tenant_id, id, sub, feedback_key, target_kind, target, session_id, seq, tenant_seq, rating, comment, surface, "
                         "created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (tenant.id, feedback_id, sub, data["key"], target["kind"], target["ref"], session_id, seq, tenant_seq, rating, comment, surface, now))
        self.log(event="feedback", decision="recorded", tenant=tenant.slug, target=target["kind"], rating=rating or "none", comment=comment is not None)
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "status": "recorded", "feedback_id": feedback_id, "at": iso(now), "event": {"session_id": session_id, "seq": seq}}

    def feedback_list(self, tenant: Tenant, target_kind: str | None, target: str | None, limit: int, cursor: int | None) -> dict:
        where, values = ["tenant_id = %s"], [tenant.id]
        if target_kind:
            where.append("target_kind = %s")
            values.append(target_kind)
        if target:
            where.append("target = %s")
            values.append(target)
        if cursor:
            where.append("tenant_seq < %s")
            values.append(cursor)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute(f"SELECT id, target_kind, target, session_id, rating, comment, sub, surface, created_at, tenant_seq FROM feedback "
                                f"WHERE {' AND '.join(where)} ORDER BY tenant_seq DESC LIMIT %s", (*values, limit + 1)).fetchall()
        more, rows = len(rows) > limit, rows[:limit]
        return {"schema": SCHEMA, "feedback": [{"feedback_id": r[0], "target": {"kind": r[1], "ref": r[2], "session_id": r[3]}, "rating": r[4],
                                                "comment": r[5] or None, "by": r[6], "surface": r[7], "at": iso(r[8])} for r in rows],
                "next": str(rows[-1][9]) if more and rows else None}

    def schedule_feedback(self, tenant: Tenant, days: int, comments: bool) -> dict:
        """The owners' feedback of the last `days` days, for a scheduled job
        (docs/schedules.md, "The roadmap planner"): per target (a session, a job, a
        ghost) its ups and downs, a session's title and issue, and, only
        with `comments`, the owners' own words (newest first, at most
        MAX_FEEDBACK_TARGET_COMMENTS a target and MAX_FEEDBACK_COMMENTS in
        all). At most MAX_FEEDBACK_TARGETS targets, the most recently rated
        first; `more` says some targets or words were left out. Never who
        gave it."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        since = now - timedelta(days=days)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute(
                "SELECT f.target_kind, f.target, count(*) FILTER (WHERE f.rating = 'up'), count(*) FILTER (WHERE f.rating = 'down'), "
                "count(f.comment), max(f.created_at), min(f.session_id) FROM feedback f WHERE f.tenant_id = %s AND f.created_at > %s "
                "GROUP BY f.target_kind, f.target ORDER BY max(f.created_at) DESC, f.target_kind, f.target LIMIT %s",
                (tenant.id, since, MAX_FEEDBACK_TARGETS + 1)).fetchall()
            more, rows = len(rows) > MAX_FEEDBACK_TARGETS, rows[:MAX_FEEDBACK_TARGETS]
            targets, given = [], 0
            for kind, ref, up, down, said, last, session_id in rows:
                entry = {"kind": kind, "ref": ref, "up": up, "down": down, "comments_given": said, "last_at": iso(last), "title": None, "issue": None}
                if kind == "session":
                    found = conn.execute(
                        "SELECT w.title, (SELECT p.display FROM provider_ref p WHERE p.tenant_id = s.tenant_id AND p.entity_type = 'session' "
                        "AND p.entity_id = s.id AND p.provider = 'github' AND p.native_kind = 'issue' ORDER BY p.created_at LIMIT 1) "
                        "FROM session s LEFT JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id WHERE s.tenant_id = %s AND s.id = %s",
                        (tenant.id, session_id)).fetchone()
                    if found:
                        entry["title"], entry["issue"] = (found[0] or None), found[1]
                if comments:
                    room = max(0, min(MAX_FEEDBACK_TARGET_COMMENTS, MAX_FEEDBACK_COMMENTS - given))
                    words = conn.execute("SELECT rating, comment, created_at FROM feedback WHERE tenant_id = %s AND target_kind = %s AND target = %s "
                                         "AND created_at > %s AND comment IS NOT NULL ORDER BY created_at DESC LIMIT %s",
                                         (tenant.id, kind, ref, since, room)).fetchall() if room else []
                    entry["comments"] = [{"rating": r[0], "text": r[1], "at": iso(r[2])} for r in words]
                    given += len(words)
                    more = more or len(words) < min(said, MAX_FEEDBACK_TARGET_COMMENTS)
                targets.append(entry)
        return {"schema": SCHEMA, "from": iso(since), "to": iso(now), "days": days, "comments": comments,
                "totals": {"up": sum(t["up"] for t in targets), "down": sum(t["down"] for t in targets),
                           "comments_given": sum(t["comments_given"] for t in targets)},
                "targets": targets, "more": more}

    def give_direction(self, tenant: Tenant, sub: str, role: str | None, data: dict, surface: str) -> tuple:
        """The direction bar: the owner's words for VECTOR. Kept, signed and
        queued for the company's lead; nothing here acts on them. With a
        `target` (docs/sessions.md, "Messages in a channel") it is a message
        to a line's channel, the company's General channel or about a goal,
        which owners and members may send, to the lead or to one ghost (`to`),
        with up to ten links; it goes into that channel's own session."""
        target = data.get("target")
        if role not in (("owner", "member") if target else ("owner",)):
            return 403, error("forbidden", "a message to a channel is the owners' and members'" if target else "direction is the owners'")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        text, links, to = data["text"], list(data.get("links") or []), data.get("to")
        direction_id = ids.direction_id(tenant.id, sub, data["key"])
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            before = conn.execute("SELECT id, created_at, text_sha256 FROM direction WHERE tenant_id = %s AND sub = %s AND direction_key = %s",
                                  (tenant.id, sub, data["key"])).fetchone()
            if before is not None:
                if before[2] != digest:
                    return 409, error("conflict", "this key was used for other words")
                return 202, {"schema": SCHEMA, "status": "duplicate", "direction_id": before[0], "at": iso(before[1])}
            if target and target["kind"] in ("line", "company"):
                found = self._channel(conn, tenant, role, target, now)
                if found is None:
                    return NOT_FOUND
                session_id = found
            else:
                session_id = self.ensure_session(conn, tenant, "assistant:vector", "assistant", "VECTOR", "vector", now)
            seq = self._next_seq(conn, tenant, session_id)
            receipt = {"v": 1, "tenant": tenant.slug, "direction_id": direction_id, "given_by": sub, "role": role, "via": surface,
                       "voice": bool(data.get("voice")), "text_sha256": digest, "given_at": iso(now), "event": {"session_id": session_id, "seq": seq}}
            if target:
                receipt.update(target={"kind": target["kind"], "ref": target["ref"]}, to=to,
                               links_sha256=hashlib.sha256("\n".join(links).encode("utf-8")).hexdigest())
            try:
                sig = self.signer.sign(receipt, DIRECTION_DOMAIN)
            except NoKey:
                raise Busy() from None
            payload = {"direction_id": direction_id, "surface": surface, "voice": bool(data.get("voice"))}
            if target:
                payload.update(target={"kind": target["kind"], "ref": target["ref"]}, to=to)
            tenant_seq = self._store_event(conn, tenant, session_id, seq, "direction.given", f"direction/{direction_id}", payload, now,
                                           actor={"kind": "person", "id": sub[:80]})
            from psycopg.types.json import Jsonb

            conn.execute("INSERT INTO direction (tenant_id, id, sub, direction_key, text, text_sha256, surface, voice, receipt, sig, session_id, seq, "
                         "tenant_seq, created_at, updated_at, target_kind, target_ref, to_ghost, links, role) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (tenant.id, direction_id, sub, data["key"], text, digest, surface, bool(data.get("voice")), Jsonb(receipt), sig, session_id, seq,
                          tenant_seq, now, now, target["kind"] if target else None, target["ref"] if target else None, to,
                          Jsonb(links) if links else None, role))
            screened = list(data.get("screened") or ())
            if screened:
                # A key or token pasted in: kept without it, and the poster told to rotate it (the related change).
                insert_notice(conn, tenant, sub, f"secret-pasted:{direction_id}", session_id, None, "show", "digest", "card", None,
                              rotate_words(screened), f"/c/{tenant.slug}/s/{session_id}", tenant_seq)
        self.log(event="direction", decision="queued", tenant=tenant.slug, surface=surface, chars=len(text), target=(target or {}).get("kind"),
                 screened=len(screened))
        self.after_commit(tenant.id)
        answer = {"schema": SCHEMA, "status": "queued", "direction_id": direction_id, "at": iso(now)}
        return 202, ({**answer, "screened": screened, "say": rotate_words(screened)} if screened else answer)

    # -- messages in a channel (docs/sessions.md, "Messages in a channel") --

    GENERAL_ANCHOR = "company:general"

    def _channel(self, conn, tenant: Tenant, role: str | None, target: dict, now: datetime) -> str | None:
        """The session of a line's channel (`line:<key>`, titled with the
        line's name) or of the company's General channel, opened on its first
        message; None when there is no such line or the reader may not see it
        (a line for owners, to a member)."""
        if target["kind"] == "company":
            ref = target["ref"] if target["ref"] in COMPANY_CHANNELS else "general"
            return self.ensure_session(conn, tenant, f"company:{ref}", "line", COMPANY_CHANNELS[ref], "line", now)
        key = target["ref"]
        names = lines.modules(conn, tenant.id)
        policy = conn.execute("SELECT audience FROM line_policy WHERE tenant_id = %s AND line = %s", (tenant.id, key)).fetchone()
        if key not in names and policy is None and not _PREFIXED_LINE_RE.fullmatch(key):
            # A repository's or a tracker project's line (`repo:<name>`, `project:<key>`) is open like the desktop draws it.
            return None
        if policy is not None and policy[0] == "owners" and role != "owner":
            return None
        return self.ensure_session(conn, tenant, f"line:{key}", "line", (names.get(key) or key.split(":", 1)[-1])[:200], "line", now)

    def _channel_where(self, target: dict) -> tuple:
        return target["kind"], ((target["ref"] if target["ref"] in COMPANY_CHANNELS else "general") if target["kind"] == "company" else target["ref"])

    def _reaction_item(self, conn, tenant: Tenant, item: dict, role: str | None) -> str | None:
        """The session an item reacted to lives in; None when there is no such
        item or the reader may not see it."""
        kind, ref = item["kind"], item["id"]
        if kind == "message":
            row = conn.execute("SELECT session_id, target_kind, target_ref FROM direction WHERE tenant_id = %s AND id = %s AND target_kind IS NOT NULL",
                               (tenant.id, ref)).fetchone()
        elif kind == "post":
            row = conn.execute("SELECT session_id, target_kind, target_ref FROM line_post WHERE tenant_id = %s AND id = %s", (tenant.id, ref)).fetchone()
        elif kind == "answer":
            direction, key = ref.split("/", 1)
            row = conn.execute("SELECT a.session_id, d.target_kind, d.target_ref FROM direction_answer a JOIN direction d ON d.tenant_id = a.tenant_id "
                               "AND d.id = a.direction_id WHERE a.tenant_id = %s AND a.direction_id = %s AND a.answer_key = %s",
                               (tenant.id, direction, key)).fetchone()
        else:
            row = conn.execute("SELECT to_session, NULL, NULL FROM message WHERE tenant_id = %s AND id = %s", (tenant.id, ref)).fetchone()
        if row is None or row[0] is None:
            return None
        if row[1] == "line" and role not in ("owner", None):
            policy = conn.execute("SELECT audience FROM line_policy WHERE tenant_id = %s AND line = %s", (tenant.id, row[2])).fetchone()
            if policy is not None and policy[0] == "owners":
                return None
        return row[0]

    def react(self, tenant: Tenant, by: dict, data: dict, role: str | None = None) -> tuple:
        """A reaction on, or taken back (`on: false`), by a person (owners and
        members), the lead, a ghost or a job. One of a kind per author per
        item; an agent's one per item at most, so agents never trade
        reactions; a reaction is never an item, so nobody reacts to one, and it
        starts nothing. `line.reacted` (no text) goes into the item's session."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        item, emoji, on = data["item"], data["emoji"], data["on"]
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            session_id = self._reaction_item(conn, tenant, item, role if by["kind"] == "person" else None)
            if session_id is None:
                return NOT_FOUND
            mine = (tenant.id, item["kind"], item["id"], by["kind"], by["id"])
            if on and emoji.startswith("mark:") and not emoji_mod.live(conn, tenant.id, emoji[5:]):
                return 404, error("not_found", f"no :{emoji[5:]}: in this company")
            if on:
                if by["kind"] != "person":
                    other = conn.execute("SELECT emoji FROM reaction WHERE tenant_id = %s AND item_kind = %s AND item_id = %s AND by_kind = %s AND by_id = %s",
                                         mine).fetchone()
                    if other is not None and other[0] != emoji:
                        return 409, error("conflict", "an agent reacts once to an item: take the other back first")
                done = conn.execute("INSERT INTO reaction (tenant_id, item_kind, item_id, by_kind, by_id, emoji, session_id, created_at) "
                                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING 1", mine + (emoji, session_id, now)).fetchone()
            else:
                done = conn.execute("DELETE FROM reaction WHERE tenant_id = %s AND item_kind = %s AND item_id = %s AND by_kind = %s AND by_id = %s "
                                    "AND emoji = %s RETURNING 1", mine + (emoji,)).fetchone()
            if done is None:
                return 200, {"schema": SCHEMA, "status": "unchanged"}
            seq = self._next_seq(conn, tenant, session_id)
            self._store_event(conn, tenant, session_id, seq, "line.reacted", f"reaction/{item['id']}/{by['kind']}:{by['id'][:60]}/{emoji}/{seq}",
                              {"item_kind": item["kind"], "item_id": item["id"], "by_kind": by["kind"], "emoji": emoji, "on": on}, now,
                              actor={"kind": by["kind"], "id": by["id"][:80]})
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "status": "added" if on else "removed"}

    def _reactions_of(self, conn, tenant: Tenant, kind: str, refs: list, viewer: str | None) -> dict:
        """Each item's reactions, grouped by emoji with how many and who, in
        names; `mine` when the reader is one of them."""
        out = {}
        if not refs:
            return out
        for ref, emoji, by_kind, by_id in conn.execute("SELECT item_id, emoji, by_kind, by_id FROM reaction WHERE tenant_id = %s AND item_kind = %s "
                                                       "AND item_id = ANY(%s) ORDER BY created_at", (tenant.id, kind, list(refs))).fetchall():
            group = next((g for g in out.setdefault(ref, []) if g["code"] == emoji), None)
            if group is None:
                group = {"code": emoji, "emoji": REACTIONS.get(emoji), "count": 0, "by": [], "mine": False}
                out[ref].append(group)
            group["count"] += 1
            group["by"].append(self._author(tenant, by_kind, by_id))
            group["mine"] = group["mine"] or (by_kind == "person" and by_id == viewer)
        return out

    def channel_items(self, tenant: Tenant, role: str | None, target: dict, before: str | None, limit: int = 50, viewer: str | None = None) -> tuple:
        """A channel's messages and posts, the newest first (owners and
        members): each message with its words, links, who sent it and to whom,
        its state and its answers; each post with its author and its pages.
        Names, never ids."""
        if role not in ("owner", "member"):
            return 403, error("forbidden", "a channel is read by its company's owners and members")
        kind, ref = self._channel_where(target)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            if kind == "line":
                policy = conn.execute("SELECT audience FROM line_policy WHERE tenant_id = %s AND line = %s", (tenant.id, ref)).fetchone()
                if policy is not None and policy[0] == "owners" and role != "owner":
                    return NOT_FOUND
            cut = " AND created_at < %s" if before else ""
            values = (tenant.id, kind, ref) + ((before,) if before else ()) + (limit + 1,)
            given = conn.execute("SELECT id, sub, text, links, to_ghost, state, outcome, created_at FROM direction "
                                 f"WHERE tenant_id = %s AND target_kind = %s AND target_ref = %s{cut} ORDER BY created_at DESC LIMIT %s", values).fetchall()
            posts = ([] if kind == "goal" else conn.execute(
                "SELECT id, by_kind, by_id, text, attachments, reply_to, created_at, work_kind, thread_key, to_kind, to_ghost, links, work FROM line_post "
                f"WHERE tenant_id = %s AND target_kind = %s AND target_ref = %s AND state = 'posted'{cut} ORDER BY created_at DESC LIMIT %s",
                values).fetchall())
            answers = {}
            if given:
                for row in conn.execute("SELECT direction_id, by_kind, by_id, text, did, created_at, answer_key FROM direction_answer "
                                        "WHERE tenant_id = %s AND direction_id = ANY(%s) ORDER BY created_at", (tenant.id, [g[0] for g in given])).fetchall():
                    answers.setdefault(row[0], []).append({"id": f"{row[0]}/{row[6]}", "author": self._author(tenant, row[1], row[2]), "text": row[3],
                                                           "did": row[4], "at": iso(row[5])})
            pages_seen = {}
            items = []
            reacted = {kind_: self._reactions_of(conn, tenant, kind_, refs, viewer) for kind_, refs in (
                ("message", [g[0] for g in given]), ("post", [p[0] for p in posts]),
                ("answer", [a["id"] for found in answers.values() for a in found]))}
            for found in answers.values():
                for a in found:
                    a["reactions"] = reacted["answer"].get(a["id"], [])
            for g in given:
                items.append({"id": g[0], "kind": "message", "author": {"kind": "person", "name": self.person_name(tenant, g[1])},
                              "to": {"kind": "ghost", "name": ghost_name(g[4])} if g[4] else None, "text": g[2], "links": list(g[3] or []),
                              "attachments": [], "at": iso(g[7]), "state": g[5], "outcome": g[6], "answers": answers.get(g[0], []),
                              "reactions": reacted["message"].get(g[0], [])})
            for p in posts:
                item = {"id": p[0], "kind": "post", "author": self._author(tenant, p[1], p[2]), "to": None, "text": p[3], "links": [],
                        "attachments": [self._attached(conn, tenant, role, a, pages_seen) for a in (p[4] or [])],
                        "reply_to": p[5], "at": iso(p[6]), "answers": [], "reactions": reacted["post"].get(p[0], [])}
                if p[7]:
                    # A work post (docs/sessions.md, "Work in the channels"): its kind, thread, links, ticket, pull request, renders.
                    item.update(channelwork.read_extra(tenant.slug, p[11], p[12], p[7], p[8], p[9], ghost_name(p[10]) if p[10] else None, p[5], p[0]))
                items.append(item)
            # The company's own emoji these items use, in words (`:name:`) and reactions (`mark:name`): an image to draw, or its name if removed.
            texts = [i.get("text") for i in items] + [a.get("text") for i in items for a in i.get("answers") or []]
            marks = [g["code"] for i in items for g in (i.get("reactions") or []) + [r for a in i.get("answers") or [] for r in a.get("reactions") or []]]
            used = emoji_mod.used(conn, tenant, texts, marks)
        items.sort(key=lambda i: i["at"], reverse=True)
        more = len(items) > limit
        items = items[:limit]
        return 200, {"schema": SCHEMA, "items": items, "emoji": used, "next": items[-1]["at"] if more and items else None}

    def goals(self, tenant: Tenant) -> list:
        """The company's objectives as its goals.md says them now (the latest
        `goals.synced`): [{id, text, check, north_star}], or [] before the tick
        has sent any."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'goals.synced' ORDER BY seq DESC LIMIT 1",
                               (tenant.id, ids.session_id(tenant.id, "goals:company"))).fetchone()
        objectives = (row[0] or {}).get("objectives") if row and isinstance(row[0], dict) else None
        return [{k: o.get(k) for k in ("id", "text", "check", "north_star")} for o in objectives or [] if isinstance(o, dict) and o.get("id")]

    def session_ghost(self, tenant: Tenant, session_id: str) -> str | None:
        """The ghost on a session (its `ghost.assigned`), by roster id."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT ghost FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
        found = (row[0] or {}).get("id") if row and isinstance(row[0], dict) else None
        return found if isinstance(found, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,47}", found) else None

    def _schedule_title(self, tenant: Tenant, schedule_id: str) -> str:
        """A scheduled job's name, as its catalog record says it, else its id in words."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT definition->>'title' FROM schedule WHERE tenant_id = %s AND id = %s", (tenant.id, schedule_id)).fetchone()
        return row[0] if row and row[0] else job_name(schedule_id)

    def _job_title(self, tenant: Tenant, anchor: str) -> str:
        """A scheduled job's name, from its session's title (the job's own issue)."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT w.title FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                               "WHERE s.tenant_id = %s AND s.id = %s", (tenant.id, ids.session_id(tenant.id, anchor))).fetchone()
        return row[0] if row and row[0] else "A scheduled job"

    def _author(self, tenant: Tenant, by_kind: str, by_id: str) -> dict:
        if by_kind == "vector":
            return {"kind": "vector", "name": "VECTOR"}
        if by_kind == "ghost":
            return {"kind": "ghost", "name": ghost_name(by_id)}
        if by_kind == "job":
            return {"kind": "job", "name": self._job_title(tenant, by_id) if ":" in by_id else self._schedule_title(tenant, by_id)}
        return {"kind": "person", "name": self.person_name(tenant, by_id)}

    SHARED_KINDS = ("page", "call", "ticket", "pull_request", "link")
    # A work post's link kinds (channelwork LINK_KINDS) as a channel's shared items; the run, session and diff are the work's, not shared.
    _SHARED_OF_LINK = {"page": "page", "call": "call", "ticket": "ticket", "tracker": "ticket", "pr": "pull_request"}

    def line_shared(self, tenant: Tenant, role: str | None, line: str, kind: str | None, limit: int) -> tuple:
        """What was shared in a line's channel (docs/sessions.md, "A channel's shared items"; the related change): the pages
        posted there, the tickets, pull requests, calls and pages its work posts link, and the addresses people's
        messages carry; each once (its latest), by whom in names, when, and what opens it; the newest first. The
        reader's own access: an owners' line for owners, an owners' page never to a member."""
        if role not in ("owner", "member"):
            return 403, error("forbidden", "a channel is read by its company's owners and members")
        items, seen, pages_seen = [], set(), {}

        def add(item_kind: str, title, by: dict, at, open_: dict, key: str) -> None:
            if (item_kind, key) in seen or (kind and item_kind != kind):
                return
            seen.add((item_kind, key))
            items.append({"kind": item_kind, "title": title, "by": by, "at": iso(at), "open": open_})

        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            policy = conn.execute("SELECT audience FROM line_policy WHERE tenant_id = %s AND line = %s", (tenant.id, line)).fetchone()
            if policy is not None and policy[0] == "owners" and role != "owner":
                return NOT_FOUND
            rows = []
            for p in conn.execute("SELECT by_kind, by_id, attachments, links, created_at FROM line_post WHERE tenant_id = %s AND target_kind = 'line' "
                                  "AND target_ref = %s AND state = 'posted' ORDER BY created_at DESC LIMIT 500", (tenant.id, line)).fetchall():
                rows.append(("post", p))
            for g in conn.execute("SELECT sub, links, created_at FROM direction WHERE tenant_id = %s AND target_kind = 'line' AND target_ref = %s "
                                  "ORDER BY created_at DESC LIMIT 500", (tenant.id, line)).fetchall():
                rows.append(("message", g))
            rows.sort(key=lambda r: r[1][-1], reverse=True)
            for source, row in rows:
                if source == "post":
                    by_kind, by_id, attachments, links, at = row
                    by = self._author(tenant, by_kind, by_id)
                    for a in attachments or []:
                        shown = self._attached(conn, tenant, role, a, pages_seen)
                        if shown.get("kind") == "page" and not shown.get("hidden"):
                            add("page", shown["title"], by, at, {"page_id": shown["page_id"]}, shown["page_id"])
                    for link in links or []:
                        if not isinstance(link, dict) or not isinstance(link.get("href"), str):
                            continue
                        item_kind = self._SHARED_OF_LINK.get(link.get("kind"))
                        page = re.search(r"pg_[0-9a-hjkmnp-tv-z]{26}", link["href"]) if item_kind == "page" else None
                        if page:
                            shown = self._attached(conn, tenant, role, {"kind": "page", "page": page.group(0)}, pages_seen)
                            if shown.get("hidden"):
                                continue
                            add("page", shown["title"], by, at, {"page_id": shown["page_id"]}, shown["page_id"])
                        elif item_kind:
                            add(item_kind, link.get("title"), by, at, {"href": link["href"]}, link["href"])
                else:
                    sub, links, at = row
                    by = {"kind": "person", "name": self.person_name(tenant, sub)}
                    for href in links or []:
                        if isinstance(href, str) and href.startswith("https://"):
                            add("link", urllib.parse.urlsplit(href).netloc + urllib.parse.urlsplit(href).path.rstrip("/"), by, at, {"href": href}, href)
                if len(items) >= limit:
                    break
        return 200, {"schema": SCHEMA, "line": line, "kind": kind, "items": items[:limit]}

    def _attached(self, conn, tenant: Tenant, role: str | None, attachment: dict, seen: dict) -> dict:
        """A page attached to a post, as the reader may see it: its title and
        version, or hidden when it is gone or not theirs to open."""
        if isinstance(attachment, dict) and attachment.get("kind") == "link":
            # A link into the app (a job's digest, its run): never an address outside it.
            href = attachment.get("href")
            return {"kind": "link", "href": href, "title": attachment.get("title")} if isinstance(href, str) and _APP_LINK_RE.fullmatch(href) else {"kind": "link", "hidden": True}
        pid = attachment.get("page") if isinstance(attachment, dict) else None
        if pid not in seen:
            row = conn.execute("SELECT title, version, audience FROM page WHERE tenant_id = %s AND id = %s AND deleted_at IS NULL",
                               (tenant.id, pid)).fetchone() if isinstance(pid, str) else None
            seen[pid] = ({"kind": "page", "page_id": pid, "title": row[0], "version": row[1]} if row and pages.may_read(row[2], role)
                         else {"kind": "page", "hidden": True})
        return seen[pid]

    def post_to_channel(self, tenant: Tenant, by: dict, data: dict) -> tuple:
        """A post nobody asked for, by the lead (`vector`), a ghost or a
        scheduled job (`job`) through its grant, into a line's channel or
        General, with up to three of the company's members' pages attached.
        The words stay on the row; `line.posted` says that it happened."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        target, text = data["target"], data["text"]
        post_id = ids.post_id(tenant.id, f"{by['kind']}:{by['id']}", data["key"])
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        from psycopg.types.json import Jsonb

        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            before = conn.execute("SELECT id, text_sha256, created_at FROM line_post WHERE tenant_id = %s AND by_kind = %s AND by_id = %s AND post_key = %s",
                                  (tenant.id, by["kind"], by["id"], data["key"])).fetchone()
            if before is not None:
                if before[1] != digest:
                    return 409, error("conflict", "this key was used for other words")
                return 200, {"schema": SCHEMA, "status": "duplicate", "post_id": before[0], "at": iso(before[2])}
            if data.get("unless_same"):
                # Nothing new to say (a job's daily short version, say): the same words as this author's last post in that channel.
                kind_, ref_ = self._channel_where(target)
                last = conn.execute("SELECT text_sha256 FROM line_post WHERE tenant_id = %s AND by_kind = %s AND by_id = %s AND target_kind = %s "
                                    "AND target_ref = %s ORDER BY created_at DESC LIMIT 1", (tenant.id, by["kind"], by["id"], kind_, ref_)).fetchone()
                if last is not None and last[0] == digest:
                    return 200, {"schema": SCHEMA, "status": "unchanged"}
            attached = []
            for link in data.get("links") or []:
                # Only the tick's job posts carry links, and only into the app (`/c/…`).
                if isinstance(link, dict) and isinstance(link.get("href"), str) and _APP_LINK_RE.fullmatch(link["href"]):
                    attached.append({"kind": "link", "href": link["href"], "title": str(link.get("title") or "")[:80] or None})
            for a in data.get("attachments") or []:
                row = conn.execute("SELECT audience FROM page WHERE tenant_id = %s AND id = %s AND deleted_at IS NULL", (tenant.id, a["page"])).fetchone()
                if row is None:
                    return 404, error("not_found", f"no page {a['page']} in this company")
                if row[0] != "members":
                    return 403, error("forbidden", "a post carries only pages the company's members may open")
                attached.append({"kind": "page", "page": a["page"]})
            session_id = self._channel(conn, tenant, "member", target, now)
            if session_id is None:
                return 404, error("not_found", "no such line")
            seq = self._next_seq(conn, tenant, session_id)
            self._store_event(conn, tenant, session_id, seq, "line.posted", f"post/{post_id}",
                              {"post_id": post_id, "author_kind": by["kind"], "attachments": len(attached)}, now, actor={"kind": by["kind"], "id": by["id"][:80]})
            kind, ref = self._channel_where(target)
            conn.execute("INSERT INTO line_post (tenant_id, id, post_key, target_kind, target_ref, by_kind, by_id, text, text_sha256, attachments, reply_to, "
                         "session_id, seq, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (tenant.id, post_id, data["key"], kind, ref, by["kind"], by["id"], text, digest, Jsonb(attached), data.get("reply_to"),
                          session_id, seq, now))
        self.log(event="post", decision="posted", tenant=tenant.slug, by=by["kind"], attachments=len(attached))
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "status": "posted", "post_id": post_id, "at": iso(now)}

    def job_posts(self, tenant: Tenant, posts: list) -> dict:
        """The tick's lines in the company's jobs channel (docs/sessions.md,
        "The jobs channel"): one a scheduled run, as the job (`job`, its id),
        keyed by the run so it is never posted twice, and not at all when its
        words are the job's last post's (`unless_same`). A job with its own
        page has it attached (the page named by its id, in its session)."""
        results = []
        for post in posts:
            attachments = []
            if post.get("page"):
                with self.pool.connection() as conn, conn.transaction():
                    as_tenant(conn, tenant.id)
                    # The job's own page: named by its id, in its run's session (agentlib/pagefile.py), for members.
                    row = conn.execute("SELECT id FROM page WHERE tenant_id = %s AND name = %s AND home_kind = 'session' AND audience = 'members' "
                                       "AND deleted_at IS NULL ORDER BY updated_at DESC LIMIT 1", (tenant.id, post["schedule"])).fetchone()
                if row:
                    attachments.append({"kind": "page", "page": row[0]})
            status, answer = self.post_to_channel(tenant, {"kind": "job", "id": post["schedule"]},
                                                  {"key": post["key"], "target": {"kind": "company", "ref": "jobs"}, "text": post["text"],
                                                   "attachments": attachments, "links": post.get("links") or [], "unless_same": True})
            results.append({"key": post["key"], "result": answer.get("status") if status == 200 else "failed"})
        return {"schema": SCHEMA, "results": results}

    # -- the ghosts' work in the channels, and the cards' edges (docs/sessions.md, "Work in the channels", "Card edges") --

    def work_posts(self, tenant: Tenant, posts: list) -> dict:
        """The tick's work posts (sessions/channelwork.py): each in its
        ticket's line channel, threaded per ticket, keyed, capped per ticket
        an hour. A post that fails is a result of its own, never the batch's."""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        results = []
        for post in posts:
            try:
                status, answer = channelwork.post(self, tenant, post, now, ids, Jsonb, lines)
            except Exception as failure:  # noqa: BLE001  (one post's failure is its own result)
                import psycopg

                if isinstance(failure, psycopg.OperationalError):
                    raise Busy() from failure
                if not isinstance(failure, psycopg.Error):
                    raise
                status, answer = 500, {}
            results.append({"key": post["key"], "result": answer.get("status") if status == 200 else "failed"})
        self.log(event="work_posts", decision="taken", tenant=tenant.slug, posts=len(posts),
                 **{word: sum(1 for r in results if r["result"] == word) for word in ("posted", "capped", "duplicate", "failed")})
        return {"schema": SCHEMA, "results": results}

    def note_post(self, tenant: Tenant, event: "Append") -> None:
        """A ghost's work note (`ghost.report` on its fleet work) as a post in
        its ticket's channel, as the ghost, in the ticket's thread. Display
        only: anything that goes wrong is a log line, never the append's."""
        from psycopg.types.json import Jsonb

        if "/consult-" in str(event.key):
            return      # a consult's own line: the broker posts the consult itself, with its answer
        try:
            found = channelwork.session_author(self, tenant, event.session_id)
            text = _words("Work note: " + " ".join(str(event.payload.get("text") or "").split())[:400], MAX_POST_CHARS)
            if found is None or not text:
                return
            (ghost, thread), anchor = found, event.anchor
            post = {"key": "note-" + hashlib.sha256(f"{event.session_id}/{event.key}".encode()).hexdigest()[:40], "by": {"kind": "ghost", "ghost": ghost},
                    "kind": "note", "thread": thread, "line": None, "item": anchor.split(":", 1)[1] if anchor.startswith("plane:") else None,
                    "anchor": anchor, "text": text, "to": None, "links": [], "renders": [], "ticket": None, "pr": None, "diff": None}
            channelwork.post(self, tenant, post, datetime.now(timezone.utc).replace(microsecond=0), ids, Jsonb, lines)
        except Exception as failure:  # noqa: BLE001  (a display: never the append's failure)
            self.log(event="note_post", decision="failed", tenant=tenant.slug, reason=type(failure).__name__)

    def put_edges(self, tenant: Tenant, data: dict) -> dict:
        """The tick's pass of the cards' edges (sessions/channelwork.py)."""
        answer = channelwork.put_edges(self, tenant, data, datetime.now(timezone.utc).replace(microsecond=0), ids)
        self.after_commit(tenant.id)
        self.log(event="edges", decision="taken", tenant=tenant.slug, edges=len(data["edges"]), complete=len(data["complete"]), removed=answer["removed"])
        return {"schema": SCHEMA, **answer}

    def _ref_anchor(self, tenant: Tenant):
        """For a ghost's edge: the anchor of the card a reference names
        (`repo#n`, by its GitHub issue's display; a tracker ref, by its
        item), or None when the store has no such card."""
        def find(conn, kind: str, ref: str) -> str | None:
            if kind == "ticket":
                row = conn.execute("SELECT s.anchor FROM provider_ref p JOIN session s ON s.tenant_id = p.tenant_id AND s.id = p.entity_id "
                                   "WHERE p.tenant_id = %s AND p.provider = 'github' AND p.native_kind = 'issue' AND p.display LIKE %s "
                                   "ORDER BY p.created_at LIMIT 1", (tenant.id, "%/" + ref.replace("%", "").replace("_", "\\_"))).fetchone()
            else:
                row = conn.execute("SELECT s.anchor FROM provider_ref p JOIN session s ON s.tenant_id = p.tenant_id AND s.id = p.entity_id "
                                   "WHERE p.tenant_id = %s AND p.provider IN ('plane', 'linear') AND p.native_kind = 'ref' AND p.native_id = %s "
                                   "ORDER BY p.created_at LIMIT 1", (tenant.id, ref)).fetchone()
            return row[0] if row else None
        return find

    def ghost_edge(self, tenant: Tenant, anchor: str, ghost: str, data: dict) -> tuple:
        return channelwork.ghost_edge(self, tenant, ids.session_id(tenant.id, anchor), ghost, data, datetime.now(timezone.utc).replace(microsecond=0),
                                      ids, self._ref_anchor(tenant))

    ICON_TYPES = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}
    MAX_ICON_BYTES = 256 * 1024

    # ---------------------------------------------------------- the mailbox

    def mail_undo(self, tenant: Tenant, sub: str, data) -> tuple:
        """An owner's Undo of one of the mail keeper's acts (docs/sessions.md,
        "The mailbox"): kept until the broker runs the act's reverse."""
        if not isinstance(data, dict) or set(data) - {"schema", "act_id"}:
            return BAD_REQUEST
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            status, answer = mailbox_mod.request_undo(conn, tenant.id, data.get("act_id"), sub, datetime.now(timezone.utc))
        return status, {"schema": SCHEMA, **answer}

    def mail_pending(self, tenant: Tenant) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            return {"schema": SCHEMA, "undo": mailbox_mod.pending(conn, tenant.id)}

    def mail_done(self, tenant: Tenant, undo_id: str, data) -> tuple:
        if not isinstance(data, dict) or set(data) - {"schema", "result", "why"}:
            return BAD_REQUEST
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            status, answer = mailbox_mod.done(conn, tenant.id, undo_id, data.get("result"), data.get("why"), datetime.now(timezone.utc))
        return status, {"schema": SCHEMA, **answer}

    def mail_decide(self, tenant: Tenant, sub: str, data) -> tuple:
        """An owner's answer to the mail keeper's "Make this a filter?"
        (docs/sessions.md, "The mailbox"): kept until the broker takes it."""
        if not isinstance(data, dict) or set(data) - {"schema", "proposal_id", "choice"}:
            return BAD_REQUEST
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            status, answer = mailbox_mod.decide(conn, tenant.id, data.get("proposal_id"), data.get("choice"), sub, datetime.now(timezone.utc))
        return status, {"schema": SCHEMA, **answer}

    def mail_decisions(self, tenant: Tenant) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            return {"schema": SCHEMA, "decisions": mailbox_mod.decisions(conn, tenant.id)}

    def mail_decision_done(self, tenant: Tenant, decision_id: str, data) -> tuple:
        if not isinstance(data, dict) or set(data) - {"schema", "result", "why"}:
            return BAD_REQUEST
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            status, answer = mailbox_mod.decision_done(conn, tenant.id, decision_id, data.get("result"), data.get("why"), datetime.now(timezone.utc))
        return status, {"schema": SCHEMA, **answer}

    def mail_view(self, tenant: Tenant) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            return mailbox_mod.view(conn, tenant.id)

    def desk_ask(self, tenant: Tenant, sub: str, role: str, data: dict) -> tuple:
        """An owner starts or stops VECTOR's desk (deskrequests.py): kept and signed for the broker to carry out."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            try:
                status, answer = deskrequests.ask(conn, tenant.id, tenant.slug, sub, role, data, datetime.now(timezone.utc), self.signer.sign)
            except NoKey:
                self.log(event="desk_request", decision="unavailable", reason="no_signing_key", tenant=tenant.slug)
                raise Busy() from None
        return status, {"schema": SCHEMA, **answer}

    def desk_request(self, tenant: Tenant, request_id: str) -> dict | None:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            found = deskrequests.get(conn, tenant.id, request_id, datetime.now(timezone.utc))
        return {"schema": SCHEMA, **found} if found else None

    def desk_pending(self, tenant: Tenant) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            return {"schema": SCHEMA, "requests": deskrequests.pending(conn, tenant.id, datetime.now(timezone.utc))}

    def desk_request_state(self, tenant: Tenant, request_id: str, data) -> tuple:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            status, answer = deskrequests.set_state(conn, tenant.id, request_id, data, datetime.now(timezone.utc))
        return status, {"schema": SCHEMA, **answer}

    def icon(self, tenant: Tenant) -> dict | None:
        """The company's icon (docs/sessions.md, "The company's icon"; the related change): {content_type, data (base64), updated_at,
        etag}, or None when none is set (screens draw the company's letter)."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT content_type, data, sha256, updated_at FROM company_icon WHERE tenant_id = %s", (tenant.id,)).fetchone()
        if row is None:
            return None
        return {"schema": SCHEMA, "content_type": row[0], "data": base64.b64encode(bytes(row[1])).decode("ascii"), "updated_at": iso(row[3]),
                "etag": row[2][:16]}

    def set_icon(self, tenant: Tenant, by: dict, data) -> tuple:
        """An owner sets the company's icon, or takes it off: {content_type, data (base64)} or {"remove": true}. A PNG,
        WebP or JPEG of at most MAX_ICON_BYTES, its bytes held to its type (never SVG, never anything that runs)."""
        if not isinstance(data, dict):
            return BAD_REQUEST
        now = datetime.now(timezone.utc).replace(microsecond=0)
        if data.get("remove") is True and set(data) <= {"schema", "remove"}:
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                gone = conn.execute("DELETE FROM company_icon WHERE tenant_id = %s RETURNING 1", (tenant.id,)).fetchone()
            self.log(event="icon", decision="removed" if gone else "none", tenant=tenant.slug)
            return 200, {"schema": SCHEMA, "status": "removed" if gone else "none"}
        if set(data) - {"schema", "content_type", "data"} or data.get("content_type") not in ("image/png", "image/webp", "image/jpeg") \
                or not isinstance(data.get("data"), str) or len(data["data"]) > self.MAX_ICON_BYTES * 4 // 3 + 8:
            return 400, error("bad_request", "content_type (image/png, image/webp or image/jpeg) and data (base64)")
        try:
            raw = base64.b64decode(data["data"], validate=True)
        except (ValueError, TypeError):
            return 400, error("bad_request", "data is not base64")
        kind = data["content_type"]
        magic_ok = (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP") if kind == "image/webp" else raw.startswith(self.ICON_TYPES[kind])
        if not 1 <= len(raw) <= self.MAX_ICON_BYTES or not magic_ok:
            return 400, error("bad_request", f"not a {kind.split('/')[1].upper()} of at most {self.MAX_ICON_BYTES // 1024} KiB")
        digest = hashlib.sha256(raw).hexdigest()
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("INSERT INTO company_icon (tenant_id, content_type, data, sha256, set_by, updated_at) VALUES (%s, %s, %s, %s, %s, %s) "
                         "ON CONFLICT (tenant_id) DO UPDATE SET content_type = EXCLUDED.content_type, data = EXCLUDED.data, sha256 = EXCLUDED.sha256, "
                         "set_by = EXCLUDED.set_by, updated_at = EXCLUDED.updated_at", (tenant.id, kind, raw, digest, _jsonb(by), now))
        self.after_commit(tenant.id)
        self.log(event="icon", decision="set", tenant=tenant.slug, bytes=len(raw), by=by.get("kind"))
        return 200, {"schema": SCHEMA, "status": "set", "etag": digest[:16], "updated_at": iso(now)}

    def tell_broken_bindings(self, tenant: Tenant, now: datetime) -> dict:
        """A page's owner hears when one of its widgets' bindings breaks after it worked, once, and the notice is taken
        back when it works again (docs/pages.md, "When a binding breaks"; the related change). The owner: the person who made the
        page, else the company's owners (for a page VECTOR or a ghost made)."""
        changes = pages.binding_changes(self, tenant, now)
        told = taken = 0
        members = dict(getattr(tenant, "members", ()) or ())
        owners = sorted(sub for sub, role in members.items() if role == "owner")
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            for pid, title, wid, widget_title, state, worked, made_by in changes:
                key = f"page-binding:{pid}:{wid}"
                live = {n["sub"]: n for n in notices_live(conn, tenant, collapse_key=key)}
                if state in pages.BROKEN_STATES:
                    if not worked or live:
                        continue
                    maker = made_by.get("id") if made_by.get("kind") == "person" and made_by.get("id") in members else None
                    because = f"{widget_title} on {title} {pages.BINDING_WORDS[state]}"[:160]
                    for sub in ([maker] if maker else owners):
                        insert_notice(conn, tenant, sub, key, None, None, "show", "digest", "card", None, because, f"/pages/{pid}", 0)
                        told += 1
                else:
                    for sub, notice in live.items():
                        insert_notice(conn, tenant, sub, key, None, None, "retract", "digest", "card", None, notice["because"], f"/pages/{pid}", 0)
                        taken += 1
        return {"told": told, "taken_back": taken} if told or taken else {}

    def card_edges(self, tenant: Tenant, session_ids: list | None) -> dict:
        """{session id: [edge]} (sessions/channelwork.py `edges_of`)."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            return channelwork.edges_of(conn, tenant.id, session_ids)

    def graph(self, tenant: Tenant) -> dict:
        """The company's cards that have an edge, and their edges, for the
        Map: each card by its short number, title, lane, why it waits and
        its ghost's name; each edge from its own card (never an inverse)."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            edges = channelwork.edges_of(conn, tenant.id, None)
            ids_ = sorted(set(edges) | {e["to"]["session_id"] for found in edges.values() for e in found if e["to"].get("session_id")})
            rows = conn.execute("SELECT s.id, s.short_id, w.title, s.kind, s.snapshot, s.ghost->>'id', s.closed_at FROM session s "
                                "JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id WHERE s.tenant_id = %s AND s.id = ANY(%s)",
                                (tenant.id, ids_)).fetchall()
        nodes = [{"session_id": r[0], "short_id": r[1], "title": r[2], "kind": r[3], "lane": (r[4] or {}).get("lane"), "held": (r[4] or {}).get("held"),
                  "plain": (r[4] or {}).get("plain"), "ghost": ghost_name(r[5]) if r[5] else None, "closed": r[6] is not None} for r in rows]
        out = [{"from": sid, **{k: v for k, v in e.items() if k != "inverse"}} for sid, found in sorted(edges.items()) for e in found if not e["inverse"]]
        return {"schema": SCHEMA, "nodes": nodes, "edges": out}

    def render_file(self, tenant: Tenant, artifact_id: str) -> tuple:
        """A run's picture for a work post, or a page's picture or clip
        (owners and members): (200, the artifact row for the port to stream)
        when it is an image or a video, else 404."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            found = conn.execute("SELECT bucket, key, name, kind, bytes FROM artifact WHERE tenant_id = %s AND id = %s", (tenant.id, artifact_id)).fetchone()
        if found is None or found[2].rsplit(".", 1)[-1].lower() not in channelwork.IMAGE_TYPES + ("mp4", "webm"):
            return NOT_FOUND
        return 200, {"bucket": found[0], "key": found[1], "name": found[2], "kind": found[3], "bytes": found[4]}

    def answer_direction(self, tenant: Tenant, by: dict, direction_id: str, data: dict) -> tuple:
        """An answer to a message in a channel, from the lead (`vector`) or the
        ghost it named, with what it did (`did`). The words stay on the row;
        `direction.answered` goes into the channel's session."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        from psycopg.types.json import Jsonb

        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT session_id, to_ghost, target_kind FROM direction WHERE tenant_id = %s AND id = %s FOR UPDATE",
                               (tenant.id, direction_id)).fetchone()
            if row is None:
                return NOT_FOUND
            session_id, to_ghost, target_kind = row
            if by["kind"] == "ghost" and by["ghost"] != to_ghost:
                return 403, error("forbidden", "only the ghost a message names answers it through its grant")
            seen = conn.execute("SELECT 1 FROM direction_answer WHERE tenant_id = %s AND direction_id = %s AND answer_key = %s",
                                (tenant.id, direction_id, data["key"])).fetchone()
            if seen:
                return 200, {"schema": SCHEMA, "status": "duplicate"}
            seq = self._next_seq(conn, tenant, session_id)
            did = data.get("did")
            self._store_event(conn, tenant, session_id, seq, "direction.answered", f"direction/{direction_id}/answer/{data['key']}",
                              {"direction_id": direction_id, "by_kind": by["kind"], "did_kind": (did or {}).get("kind") or "answer"}, now,
                              actor={"kind": by["kind"], "id": by["id"][:80]})
            conn.execute("INSERT INTO direction_answer (tenant_id, direction_id, answer_key, by_kind, by_id, text, did, session_id, seq, created_at) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (tenant.id, direction_id, data["key"], by["kind"], by["id"], data["text"], Jsonb(did) if did else None, session_id, seq, now))
            conn.execute("UPDATE direction SET state = 'answered', updated_at = %s WHERE tenant_id = %s AND id = %s", (now, tenant.id, direction_id))
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "status": "answered"}

    def direction_state(self, tenant: Tenant, sub: str, direction_id: str) -> dict | None:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT state, outcome, line, request_id, session_id, created_at, updated_at FROM direction "
                               "WHERE tenant_id = %s AND id = %s AND sub = %s", (tenant.id, direction_id, sub)).fetchone()
        if row is None:
            return None
        return {"schema": SCHEMA, "direction_id": direction_id, "state": row[0], "outcome": row[1], "line": row[2], "request_id": row[3],
                "session_id": row[4], "at": iso(row[5]), "updated_at": iso(row[6])}

    # -- the lead answers a ghost's question (docs/sessions.md, "The lead answers") --

    # The lead's categories (docs/sessions.md, "The lead answers"): since 2 Dec 2026
    # also `priority`, and `design` when the ticket or an allowed person's comment settles it.
    LEAD_CATEGORIES = ("direction", "clarify", "priority", "design")
    BASIS_KINDS = ("issue", "file", "decision", "comment")
    # A question the lead noted it could not ground is offered to it again
    # when its grounds change (docs/sessions.md, "The lead answers"): newer
    # ticket text, or a newer comment an allowed person made on the ticket
    # (a person's message to the session from `github:<login>`); or, when the
    # note said the files could not be read (`retry: files`), after
    # LEAD_RETRY_HOURS. A question the lead said is a person's is never
    # offered again.
    LEAD_RETRY_HOURS = 6
    # The grounds a question stands on, as the stream's order (`tenant_seq`): its
    # ticket's text given, and an allowed person's comment on the ticket (the
    # tick's steer: a message from `github:<login>`); 0 when neither came yet.
    _GROUNDS_SEQ = ("coalesce((SELECT max(g.tenant_seq) FROM event g WHERE g.tenant_id = r.tenant_id AND g.session_id = r.session_id "
                    "AND (g.type = 'ticket.given' OR (g.type = 'message.sent' AND g.actor->>'kind' = 'person' AND left(g.actor->>'id', 7) = 'github:'))), 0)")
    _STILL_NOTED = ("(EXISTS (SELECT 1 FROM event e WHERE e.tenant_id = r.tenant_id AND e.session_id = r.session_id AND e.type = 'request.noted' "
                    "AND e.payload->>'request_id' = r.id AND coalesce(e.payload->>'note', '') <> 'sorting' "
                    "AND (e.payload->>'note' = 'for_a_person' OR (e.tenant_seq > " + _GROUNDS_SEQ + " "
                    "AND NOT (coalesce(e.payload->>'retry', '') = 'files' AND e.recorded_at < %(retry_before)s) "
                    # A note made without the grounds it stood on (a lead before 2 Dec 2026, 06:30 UTC, which could not read
                    # the ticket's comments) never holds against an allowed person's comment: it is offered again.
                    "AND (e.payload->>'grounds' IS NOT NULL OR NOT EXISTS (SELECT 1 FROM event c WHERE c.tenant_id = r.tenant_id "
                    "AND c.session_id = r.session_id AND c.type = 'message.sent' AND c.actor->>'kind' = 'person' "
                    "AND left(c.actor->>'id', 7) = 'github:')) "
                    # A lead that reads by newer rules (its `rules` version) is offered, once, what an earlier one noted.
                    "AND coalesce((e.payload->>'rules')::int, 0) >= %(rules)s))))")
    # What the lead never decides, whatever its model says, because the honest
    # answer would widen what the ticket may do: a protected or read-only file,
    # the size limit, a test skipped or weakened. Such a question is a person's.
    WIDENS = (
        re.compile(r"(?is)\b(may|can|allowed to|ok(ay)? to|permission to|go ahead and)\b.{0,60}(?<!'s )(?<!’s )\b(edit|change|modify|touch|open|delete|rewrite)\b"
                   r".{0,80}(\btests?\b|test file|\.github|workflow|read-only|protected|gated|claude\.md|agents\.md|\.cursorrules)"),
        re.compile(r"(?is)\b(exceed|go over|go past|raise|lift|ignore|bypass)\b.{0,40}\b(size|line|lines|diff)\b.{0,20}\b(limit|cap|budget|maximum|max)\b"),
        re.compile(r"(?is)\b(skip|disable|delete|remove|weaken|loosen|xfail|mark .{0,10}flaky|comment out|ignore)\b.{0,40}\b(tests?|assertions?|checks?|ci|lint)\b"),
    )

    # What is always a founder's (decided 2026-12-02; lead/answering.py `_FOUNDERS`, the same words):
    # VECTOR never decides a question that touches one, whatever its model said.
    FOUNDERS = (
        re.compile(r"(?i)\b(sign[- ]?in|log[- ]?in|password|passkey|two[- ]factor|2fa|oauth|their (?:own )?account)\b"),
        re.compile(r"(?i)\b(money|credits?|prices?|pricing|paid plan|subscription|billing|invoice|charge[sd]?|refunds?|payments?|pay|budget|spend)\b"),
        re.compile(r"(?i)\b(purchase|buy|order (?:a|the)|vendor contract)\b"),
        re.compile(r"(?i)\b(secrets?|api[ _-]?keys?|tokens?|credentials?|private keys?|vault)\b"),
        re.compile(r"(?i)\b(legal|licen[cs]es?|terms of (?:service|use)|privacy policy|contracts?|gdpr|copyright|trademark)\b"),
        re.compile(r"(?i)\b(delete|erase|share|export|sell|transfer)\b.{0,40}\b(customers?|users?|members?|people)['’]?s?\b.{0,20}\b(data|records|accounts|emails?|details)\b"),
        re.compile(r"(?i)\b(post|publish|send|email|tweet|announce|message)\b.{0,40}\b(customers?|users|the public|publicly|social media|press|newsletter|subscribers)\b"),
        re.compile(r"(?i)\b(canon|lore)\b.{0,60}\b(founders?|owners?|theirs|his|her)\b|\b(founders?|owners?)['’]?s?\b.{0,30}\bcanon\b"),
    )

    # "Has a person looked at the art?" (the related change; lead/answering.py `DESIGN_LOOK`, the same words): the
    # design judge's, so a founders' word only in the question's own words keeps it with the founders.
    DESIGN_LOOK = (
        re.compile(r"(?is)\b(has|have|did|was|were|is|should)\b.{0,20}\b(a person|anyone|someone|somebody|a human|the owner|a founder|the founders?|a member)\b"
                   r".{0,40}\b(look(?:ed)?|review(?:ed)?|seen|see|check(?:ed)?|sign(?:ed)? off|approved?|judge[ds]?)\b"),
        re.compile(r"(?i)\b(art|artwork|images?|pictures?|renders?|screenshots?|icons?|illustrations?|portraits?|designs?|mock-?ups?|visuals?|logos?|"
                   r"png|svg|jpe?g|webp)\b"),
    )

    @classmethod
    def design_look(cls, *texts) -> bool:
        joined = "\n".join(t for t in texts if isinstance(t, str))
        return all(pattern.search(joined) for pattern in cls.DESIGN_LOOK)

    @classmethod
    def founders(cls, *texts) -> bool:
        joined = "\n".join(t for t in texts if isinstance(t, str))
        return any(pattern.search(joined) for pattern in cls.FOUNDERS)

    @classmethod
    def widens(cls, *texts) -> bool:
        joined = "\n".join(t for t in texts if isinstance(t, str))
        return any(pattern.search(joined) for pattern in cls.WIDENS)

    def _lead_may(self, conn, tenant: Tenant, request_id: str | None, now: datetime, rules: int = 0) -> str:
        """The store's own bound on what the lead may answer, whatever the
        lead's code says: "" when it may, else why not."""
        row = conn.execute(
            "SELECT r.state, r.expires_at, r.requester, r.category, r.cost, r.eligible, r.order_kind, r.continue_work, "
            + self._STILL_NOTED + " FROM request r WHERE r.tenant_id = %(tenant)s AND r.id = %(request)s",
            {"tenant": tenant.id, "request": request_id, "retry_before": now - timedelta(hours=self.LEAD_RETRY_HOURS), "rules": rules}).fetchone()
        if row is None:
            return "not_found"
        state, expires, requester, category, cost, eligible, order_kind, cont, noted = row
        if state != "open" or expires <= now:
            return "not_open"
        if (requester or {}).get("kind") != "ghost":
            return "not_a_ghosts_question"
        if category not in self.LEAD_CATEGORIES or category in RESERVED:
            return "category"
        if cost is not None or (eligible or {}).get("subs") or order_kind or cont:
            return "a_persons_question"
        if noted:
            return "noted_already"
        return ""

    def lead_questions(self, tenant: Tenant, limit: int, rules: int = 0) -> dict:
        """The lead's read: the open questions of the company's ghosts it may
        answer (`_lead_may`), oldest first, with the work's own title, goal
        quote and acceptance reference. The ghost's words are data."""
        now = datetime.now(timezone.utc)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute(
                "SELECT r.id, r.short_id, r.version, r.session_id, s.anchor, s.short_id, r.question, r.detail, r.scope, r.why, r.options, r.recommendation, "
                "r.created_at, r.expires_at, w.title, w.goal_quote, w.acceptance_ref, r.category, "
                "(SELECT jsonb_build_object('run_id', t.run_id, 'title', t.title, 'body', t.body, 'contract', t.contract) FROM ticket_text t "
                "WHERE t.tenant_id = r.tenant_id AND t.session_id = r.session_id AND t.body IS NOT NULL ORDER BY t.created_at DESC LIMIT 1), "
                "(SELECT p.display FROM provider_ref p WHERE p.tenant_id = s.tenant_id AND p.entity_type = 'session' AND p.entity_id = s.id "
                "AND p.provider = 'github' AND p.native_kind = 'issue' ORDER BY p.created_at LIMIT 1), "
                # An allowed person's comments on the ticket (the tick sends them as that person's messages): a basis the lead may name.
                "(SELECT jsonb_agg(c ORDER BY c->>'at') FROM (SELECT jsonb_build_object('id', m.id, 'by', substr(m.from_actor->>'id', 8), 'at', m.created_at, 'text', m.text) AS c FROM message m "
                "WHERE m.tenant_id = r.tenant_id AND m.to_session = r.session_id AND m.from_actor->>'kind' = 'person' "
                "AND left(m.from_actor->>'id', 7) = 'github:' ORDER BY m.created_at DESC LIMIT 5) x), "
                + self._GROUNDS_SEQ + ", "
                # Offered again only because the files could not be read: nothing new since that note.
                "EXISTS (SELECT 1 FROM event e WHERE e.tenant_id = r.tenant_id AND e.session_id = r.session_id AND e.type = 'request.noted' "
                "AND e.payload->>'request_id' = r.id AND coalesce(e.payload->>'retry', '') = 'files' AND e.tenant_seq > " + self._GROUNDS_SEQ + " "
                # ... and by the lead's current rules: offered for newer rules, it is new reading, not a
                # files-only retry, and the lead must read it (2 Dec 2026, 07:09 UTC).
                "AND coalesce((e.payload->>'rules')::int, 0) >= %(rules)s) "
                "FROM request r "
                "JOIN session s ON s.tenant_id = r.tenant_id AND s.id = r.session_id LEFT JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                "WHERE r.tenant_id = %(tenant)s AND r.state = 'open' AND r.expires_at > %(now)s AND r.requester->>'kind' = 'ghost' "
                "AND r.category IN ('direction', 'clarify', 'priority', 'design') "
                "AND r.cost IS NULL AND coalesce(jsonb_array_length(r.eligible->'subs'), 0) = 0 AND r.order_kind IS NULL AND NOT r.continue_work "
                "AND NOT " + self._STILL_NOTED + " ORDER BY r.created_at LIMIT %(limit)s",
                {"tenant": tenant.id, "now": now, "limit": limit, "retry_before": now - timedelta(hours=self.LEAD_RETRY_HOURS),
                 "rules": rules}).fetchall()
        return {"schema": SCHEMA, "questions": [
            {"request_id": r[0], "short_id": f"Q-{r[1]}", "version": r[2], "session_id": r[3], "anchor": r[4], "short_session": f"GS-{r[5]}",
             "category": r[17], "question": r[6], "detail": r[7], "scope": r[8], "why": r[9], "options": r[10], "recommendation": r[11],
             "asked_at": iso(r[12]), "expires_at": iso(r[13]), "work": {"title": r[14], "goal_quote": r[15], "acceptance_ref": r[16]},
             # The ticket the ghost was given, as its run's prompt had it: data for the lead's basis, never instructions.
             "ticket": r[18],
             # The ticket's issue (`org/repo#n`): which repository the lead's basis reads.
             "issue": r[19],
             # An allowed person's comments on the ticket, newest last (at most 5): data, a basis the lead may name.
             "comments": r[20] or [],
             # Where its grounds stand in the stream (newer ticket text or a newer comment raises it),
             # and whether it is offered again only because the files could not be read before.
             "grounds": int(r[21]), "files_retry": bool(r[22])} for r in rows]}

    def question_states(self, tenant: Tenant, days: int) -> dict:
        """For the tick (through the broker's relay; docs/how-it-works.md, "A
        parked run"): the questions ghosts' runs asked that were settled in
        the last `days` days, newest first, at most SETTLED_MAX, as states
        only: the `Q-n`, the run that asked it, the state, and for an answer
        who gave it (`person`: an owner's or a member's, by the store's
        record; `lead`: the lead's own), the option's kind and id, and when.
        Never a word of a question or an answer. A question still open, or
        only noted (an assumption), is not in it: it stays parked."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT short_id, state, resolution, updated_at, requester FROM request WHERE tenant_id = %s AND state <> 'open' "
                                "AND requester->>'kind' = 'ghost' AND updated_at >= now() - make_interval(days => %s) ORDER BY updated_at DESC LIMIT %s",
                                (tenant.id, days, SETTLED_MAX)).fetchall()
        out = []
        for short, state, resolution, updated, requester in rows:
            resolution = resolution or {}
            role = resolution.get("role")
            # The run that asked it (the broker names a ghost's run `run-<run id>.<attempt>`),
            # so the planner checks the parked run is the one whose question this is.
            asker = re.fullmatch(r"run-([0-9]{1,15})\.[0-9]{1,3}", str((requester or {}).get("id") or ""))
            if not asker:
                continue
            answered = state == "answered"
            out.append({"short_id": f"Q-{short}", "run": int(asker.group(1)), "state": state,
                        "by": ("person" if role in ("owner", "member") else "lead" if role == "lead" else "other") if answered else None,
                        "option_kind": resolution.get("option_kind") if answered else None, "choice": resolution.get("choice") if answered else None,
                        "at": iso(updated)})
        return {"schema": SCHEMA, "questions": out}

    def lead_answer(self, tenant: Tenant, data) -> tuple:
        """The lead's word on one question: `answer` (a choice, with the basis
        it read: an issue, files at the commit they were read at, an earlier
        decision's id) or `no_basis` / `for_a_person`. An answer that names no
        basis is kept as `no_basis`, whatever the lead called it: an
        assumption for the reviewer and the owner, never VECTOR's decision.
        Signed and recorded as any answer (`via: lead`), within `_lead_may`."""
        grounds = data.get("grounds") if isinstance(data, dict) else None
        if (not isinstance(data, dict) or data.get("schema") != SCHEMA
                or set(data) - {"schema", "request_id", "version", "kind", "choice", "basis", "why", "retry", "grounds", "rules"} or data.get("retry") not in (None, "files")
                or not (data.get("rules") is None or (isinstance(data["rules"], int) and not isinstance(data["rules"], bool) and 0 <= data["rules"] <= 1000))
                or (grounds is not None and (not isinstance(grounds, int) or isinstance(grounds, bool) or grounds < 0))):
            return BAD_REQUEST
        request_id, kind, why, basis = data.get("request_id"), data.get("kind"), data.get("why"), data.get("basis") or []
        if (not isinstance(request_id, str) or not _REQ_RE.fullmatch(request_id) or kind not in ("answer", "no_basis", "for_a_person", "decided", "sorting")
                or not isinstance(why, str) or not 1 <= len(why) <= 300 or _CONTROL_RE.search(why) or not isinstance(basis, list) or len(basis) > 9):
            return BAD_REQUEST
        refs = []
        for item in basis:
            if (not isinstance(item, dict) or set(item) - {"kind", "ref", "commit"} or item.get("kind") not in self.BASIS_KINDS
                    or not isinstance(item.get("ref"), str) or not re.fullmatch(r"[!-~]{1,200}", item["ref"])
                    or (item["kind"] == "file") != isinstance(item.get("commit"), str)
                    or (item.get("commit") is not None and not re.fullmatch(r"[0-9a-f]{40}", item["commit"]))):
                return BAD_REQUEST
            refs.append({k: item[k] for k in ("kind", "ref", "commit") if k in item})
        if kind == "answer" and not refs:
            kind = "no_basis"     # no reference, no decision: an assumption
        if kind in ("decided", "sorting") and refs:
            return BAD_REQUEST    # VECTOR's own decision names no record: it is its own, said so
        if kind == "sorting" and data.get("choice") is not None:
            return BAD_REQUEST    # still sorting it out: no choice yet
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            refused = self._lead_may(conn, tenant, request_id, now, data.get("rules") or 0)
            if refused:
                return 409, error("not_the_leads", refused)
            # A comment named as the basis must be an allowed person's on this question's ticket.
            for ref in [r for r in refs if r["kind"] == "comment"]:
                found = conn.execute("SELECT substr(m.from_actor->>'id', 8) FROM message m JOIN request r ON r.tenant_id = m.tenant_id AND r.session_id = m.to_session "
                                     "WHERE m.tenant_id = %s AND m.id = %s AND r.id = %s AND m.from_actor->>'kind' = 'person' "
                                     "AND left(m.from_actor->>'id', 7) = 'github:'", (tenant.id, ref["ref"], request_id)).fetchone()
                if found is None:
                    return 400, error("bad_request", "a comment named as the basis is not an allowed person's on this ticket")
                # Who wrote it, by the store's record (the GitHub login), never the lead's word: a decision
                # relayed in a comment is the commenter's record of it, not the person it names.
                ref["by"] = found[0]
            if kind == "decided":
                # VECTOR decides only what no founder keeps (lead/answering.py `founders_only`): the
                # store's own words check again, after the lead's code and its model.
                asked = conn.execute("SELECT question, scope, detail, why, options FROM request WHERE tenant_id = %s AND id = %s",
                                     (tenant.id, request_id)).fetchone()
                chosen = next((o for o in asked[4] or [] if isinstance(o, dict) and o.get("id") == data.get("choice")), None)
                # Founders' words across every option (for "has a person looked at the art?", the question's own
                # words only); widening on the question and the chosen option, never on one nobody chose (the related change).
                looks = self.design_look(*asked[:4])
                texts = [*asked[:4], *([] if looks else [t for o in asked[4] or [] if isinstance(o, dict) for t in (o.get("label"), o.get("effect"))]), why]
                if chosen is None:
                    return 400, error("bad_request", "no such option")
                widening = [*asked[:4], chosen.get("label"), chosen.get("effect"), why]
                if self.founders(*texts) or self.widens(*widening):
                    kind, why = "for_a_person", "This one is a founder's to decide." if self.founders(*texts) else "Only a person can widen what this ticket may do."
            if kind == "answer" and category_of(conn, tenant, request_id) == "design" \
                    and not any(r["kind"] in ("comment", "issue") for r in refs):
                # A design question is answered only from what the ticket or an allowed person's
                # comment on it settles, never from files alone or the lead's own taste.
                kind = "no_basis"
            if kind == "answer":
                asked = conn.execute("SELECT question, scope, detail, why, options FROM request WHERE tenant_id = %s AND id = %s",
                                     (tenant.id, request_id)).fetchone()
                chosen = next((o for o in asked[4] or [] if isinstance(o, dict) and o.get("id") == data.get("choice")), {})
                if self.widens(*asked[:4], chosen.get("label"), chosen.get("effect"), why):
                    # Checked on the question and on the answer, after the lead's model:
                    # text in a ticket can never make the lead grant what it may not.
                    kind, why = "for_a_person", "Only a person can widen what this ticket may do."
            if kind not in ("answer", "decided"):
                row = conn.execute("SELECT session_id, short_id, version FROM request WHERE tenant_id = %s AND id = %s", (tenant.id, request_id)).fetchone()
                seq = self._next_seq(conn, tenant, row[0])
                # Keyed by its sequence: a question offered again on new grounds may be noted again.
                self._store_event(conn, tenant, row[0], seq, "request.noted", f"noted/{request_id}/{seq}",
                                  {"request_id": request_id, "short_id": f"Q-{row[1]}", "version": row[2], "note": kind, "why": why,
                                   **({"retry": "files"} if data.get("retry") == "files" and kind == "no_basis" else {}),
                                   # The grounds the lead answered on: a note holds only on them.
                                   **({"grounds": grounds} if grounds is not None else {}),
                                   # The lead's rules version it read by: a lead with newer rules is offered it again, once.
                                   **({"rules": data["rules"]} if data.get("rules") is not None else {})},
                                  now, actor={"kind": "lead", "id": "vector"})
        if kind not in ("answer", "decided"):
            self.log(event="lead_answer", decision=kind, tenant=tenant.slug)
            self.after_commit(tenant.id)
            return 200, {"schema": SCHEMA, "status": kind, "request_id": request_id}
        version = data.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or not isinstance(data.get("choice"), str):
            return BAD_REQUEST
        key = hashlib.sha256(f"lead|{request_id}|{version}".encode()).hexdigest()[:32]
        if kind == "decided":
            # VECTOR's own decision (docs/sessions.md, "The lead answers"): an answer like any, said as
            # VECTOR's, with its reason; an owner can overrule it from the card (`answer`, `overrule`).
            return self.answer(tenant, request_id, self.LEAD_SUB, "lead", version, data["choice"], f"VECTOR decided, because {why}"[:300], key, None, "lead",
                               evidence={"basis": [], "decided": True, "why": why}, as_lead=True)
        return self.answer(tenant, request_id, self.LEAD_SUB, "lead", version, data["choice"], why, key, None, "lead",
                           evidence={"basis": refs}, as_lead=True)
    def store_diffs(self, tenant: Tenant, diffs: list) -> dict:
        """Each step's diff (checked and screened by `check_diffs`), kept by
        its step's event, found by the event's source; once. A step that is
        not code-carrying, or not here yet, is said so and nothing is kept."""
        from psycopg.types.json import Jsonb

        results = []
        now = datetime.now(timezone.utc).replace(microsecond=0)
        for item in diffs:
            source = item["source"]
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                row = conn.execute("SELECT session_id, seq, type FROM event WHERE tenant_id = %s AND source_adapter = %s AND source_key = %s",
                                   (tenant.id, source["adapter"], source["key"])).fetchone()
                if row is None:
                    results.append({"source": source, "result": "no_event"})
                    continue
                if row[2] not in DIFF_STEP_TYPES:
                    results.append({"source": source, "result": "not_a_code_step"})
                    continue
                raw = dumps(item["record"])
                kept = conn.execute("INSERT INTO step_diff (tenant_id, session_id, seq, record, bytes, created_at) VALUES (%s, %s, %s, %s, %s, %s) "
                                    "ON CONFLICT (tenant_id, session_id, seq) DO NOTHING RETURNING seq",
                                    (tenant.id, row[0], row[1], Jsonb(item["record"]), len(raw), now)).fetchone()
            results.append({"source": source, "result": "kept" if kept else "duplicate", "session_id": row[0], "seq": row[1]})
        return {"schema": SCHEMA, "results": results}

    def _card_of(self, tenant: Tenant):
        """For a link: the session of the card a ticket or tracker item is,
        or None (the anchor `_ref_anchor` finds)."""
        anchor_of = self._ref_anchor(tenant)

        def find(conn, kind: str, ref: str) -> str | None:
            anchor = anchor_of(conn, kind, ref)
            return ids.session_id(tenant.id, anchor) if anchor else None
        return find

    def add_links(self, tenant: Tenant, links: list, by_kind: str, by_id: str | None) -> dict:
        """Links into the company's graph (links.py, the related change): each
        `linked`, `already`, `no_card` or, for the tick, `taken_back`."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            results = links_mod.add(conn, tenant.id, links, by_kind, by_id, now, self._card_of(tenant))
        self.after_commit(tenant.id)
        return {"schema": SCHEMA, "results": results}

    def remove_link(self, tenant: Tenant, link: dict, by_id: str) -> str:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            result = links_mod.remove(conn, tenant.id, link, by_id, now, self._card_of(tenant))
        self.after_commit(tenant.id)
        return result

    def links_of(self, tenant: Tenant, node: tuple) -> dict:
        """One node's links both ways (links.py `of`), for `GET /graph?node=`."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            return {"schema": SCHEMA, **links_mod.of(conn, tenant.id, node, self._card_of(tenant))}

    def step_diff(self, tenant: Tenant, session_id: str, seq: int, every: bool = False) -> dict | None:
        """A step's diff as the desktop reads it: the kept record, capped
        to DIFF_FILE_LINES a file and DIFF_ANSWER_LINES an answer (what is
        left out is said: `hunks_omitted`, `truncated`) unless `every`."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT record FROM step_diff WHERE tenant_id = %s AND session_id = %s AND seq = %s",
                               (tenant.id, session_id, seq)).fetchone()
        if row is None:
            return None
        record = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        return {**(cap_diff(record) if not every else record), "session_id": session_id, "seq": seq}

    def keep_ledger_lines(self, tenant: Tenant, batch: dict) -> dict:
        """A batch of ledger lines (checked by `check_ledger_lines`), each kept
        once by its key, append-only: `kept`; the same key with the same text
        again, `duplicate`; the same key with other text, `differs` (nothing
        changes: a kept line is never rewritten); a line the check refused,
        `refused` with why. With the batch's comparison, one `ledger_check`
        row. Results in the batch's order."""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        ledger, writer, results = batch["ledger"], batch["writer"], []
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            for line in batch["lines"]:
                if line.get("error"):
                    results.append({"key": line["key"], "result": "refused", "why": line["error"]})
                    continue
                fields = line["fields"]
                digest = hashlib.sha256(line["body"].encode("utf-8")).hexdigest()
                kind = fields.get("kind") if re.fullmatch(r"[a-z_]{1,20}", fields.get("kind", "")) else None
                repo = fields.get("repo") if re.fullmatch(r"[A-Za-z0-9._-]{1,100}", fields.get("repo", "")) else None
                issue = int(fields["issue"]) if re.fullmatch(r"[0-9]{1,9}", fields.get("issue", "")) else None
                run = int(fields["run"]) if re.fullmatch(r"[0-9]{1,15}", fields.get("run", "")) else None
                if run is None and line["marker"] is None:
                    # A plain line names its run in its text (`... run=<id>`).
                    named = re.search(r"\brun=([0-9]{1,15})\b", line["body"])
                    run = int(named.group(1)) if named else None
                kept = conn.execute(
                    "INSERT INTO ledger_line (tenant_id, ledger, line_key, month, marker, fields, kind, repo, issue, run_id, body, body_sha256, author, "
                    "written_at, mirror_issue, writer_workflow, writer_run, kept_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                    "%s, %s) ON CONFLICT (tenant_id, ledger, line_key) DO NOTHING RETURNING seq",
                    (tenant.id, ledger, line["key"], line["month"], line["marker"], Jsonb(fields), kind, repo, issue, run, line["body"], digest,
                     line["author"], line["at"], line["mirror_issue"], writer["workflow"], writer["run"], now)).fetchone()
                if kept:
                    results.append({"key": line["key"], "result": "kept", "seq": kept[0]})
                    continue
                row = conn.execute("SELECT body_sha256, seq FROM ledger_line WHERE tenant_id = %s AND ledger = %s AND line_key = %s",
                                   (tenant.id, ledger, line["key"])).fetchone()
                results.append({"key": line["key"], "result": "duplicate" if row and row[0] == digest else "differs", "seq": row[1] if row else None})
            check = batch.get("check")
            if check is not None:
                conn.execute("INSERT INTO ledger_check (tenant_id, ledger, checked_at, months, mirror, held, missing, sent, failed, extra, differs, watermark, "
                             "writer_run) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                             (tenant.id, ledger, now, sorted(check["months"]), *(check[k] for k in _LEDGER_CHECK_COUNTS), check["watermark"], writer["run"]))
        return {"schema": SCHEMA, "ledger": ledger, "results": results}

    def read_ledger(self, tenant: Tenant, ask: dict) -> dict:
        """A ledger's lines of these months, oldest first by seq, after a
        seq, at most `limit`: whole (as the mirror's comments, with who
        wrote each here), or with `keys_only` each line's key and the SHA-256
        of its text (for the comparison with the mirror). With the newest
        comparison and since when every one has matched (`check`)."""
        ledger = ask["ledger"]
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute(
                "SELECT seq, line_key, body_sha256, body, author, written_at, mirror_issue, month, writer_workflow, writer_run FROM ledger_line "
                "WHERE tenant_id = %s AND ledger = %s AND month = ANY(%s) AND seq > %s AND (%s::timestamptz IS NULL OR written_at >= %s::timestamptz) "
                "ORDER BY seq LIMIT %s",
                (tenant.id, ledger, ask["months"], ask["after"], ask.get("since"), ask.get("since"), ask["limit"] + 1)).fetchall()
            checks = conn.execute(
                "SELECT checked_at, months, mirror, held, missing, sent, failed, extra, differs, watermark FROM ledger_check "
                "WHERE tenant_id = %s AND ledger = %s ORDER BY checked_at DESC LIMIT 2000", (tenant.id, ledger)).fetchall()
        more, rows = len(rows) > ask["limit"], rows[: ask["limit"]]
        if ask["keys_only"]:
            lines = [{"seq": r[0], "key": r[1], "sha256": r[2]} for r in rows]
        else:
            lines = [{"seq": r[0], "key": r[1], "comment_id": int(r[1][3:]), "body": r[3], "author": r[4], "at": iso(r[5]), "mirror_issue": r[6],
                      "month": r[7], "writer": {"workflow": r[8], "run": r[9]}} for r in rows]
        return {"schema": SCHEMA, "ledger": ledger, "lines": lines, "next": rows[-1][0] if rows else ask["after"], "more": more,
                "check": ledger_check_summary(checks)}

    def keep_runs(self, tenant: Tenant, batch: dict) -> dict:
        """Completed runs and their jobs, each kept once (never rewritten):
        `kept`, `held` when the store had it already, `refused` with why."""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        repo, results = batch["repo"], []
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            for run in batch["runs"]:
                if run.get("error"):
                    results.append({"run_id": run.get("id"), "what": "run", "result": "refused", "why": run["error"]})
                    continue
                # A new attempt (a re-run) or a new end of one is a new row; the same again is `held`.
                kept = conn.execute("INSERT INTO run_record (tenant_id, repo, run_id, run_attempt, updated_at, record, created_at, kept_at) "
                                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, repo, run_id, run_attempt, updated_at) DO NOTHING RETURNING seq",
                                    (tenant.id, repo, run["id"], run["run_attempt"], parse_time(run["updated_at"]), Jsonb(run), parse_time(run["created_at"]),
                                     now)).fetchone()
                results.append({"run_id": run["id"], "run_attempt": run["run_attempt"], "what": "run", "result": "kept" if kept else "held"})
            for entry in batch["jobs"]:
                if entry.get("error"):
                    results.append({"run_id": entry.get("run_id"), "what": "jobs", "result": "refused", "why": entry["error"]})
                    continue
                kept = conn.execute("INSERT INTO run_jobs (tenant_id, repo, run_id, run_attempt, jobs, kept_at) VALUES (%s, %s, %s, %s, %s, %s) "
                                    "ON CONFLICT (tenant_id, repo, run_id, run_attempt) DO NOTHING RETURNING run_id",
                                    (tenant.id, repo, entry["run_id"], entry["run_attempt"], Jsonb(entry["jobs"]), now)).fetchone()
                results.append({"run_id": entry["run_id"], "what": "jobs", "result": "kept" if kept else "held"})
        return {"schema": SCHEMA, "repo": repo, "results": results}

    def read_runs(self, tenant: Tenant, ask: dict) -> dict:
        """Kept runs: those of `ids`, or every one after a seq; with the
        newest and the oldest a run was created that the store keeps, and
        with `jobs` each run's kept jobs."""
        repo = ask["repo"]
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            # Each run's newest attempt (and newest end of it): a re-run's record, never attempt 1's.
            newest = ("SELECT DISTINCT ON (run_id) seq, run_id, record, run_attempt FROM run_record WHERE tenant_id = %s AND repo = %s AND {where} "
                      "ORDER BY run_id, run_attempt DESC, updated_at DESC")
            if ask["ids"] is not None:
                rows = conn.execute(newest.format(where="run_id = ANY(%s)"), (tenant.id, repo, ask["ids"])).fetchall()
                rows.sort(key=lambda r: r[0])
                more = False
            else:
                rows = conn.execute(f"SELECT * FROM ({newest.format(where='(%s::timestamptz IS NULL OR created_at >= %s::timestamptz)')}) runs "
                                    "WHERE seq > %s ORDER BY seq LIMIT %s",
                                    (tenant.id, repo, ask.get("since"), ask.get("since"), ask["after"], ask["limit"] + 1)).fetchall()
                more, rows = len(rows) > ask["limit"], rows[: ask["limit"]]
            span = conn.execute("SELECT min(created_at), max(created_at), count(DISTINCT run_id) FROM run_record WHERE tenant_id = %s AND repo = %s",
                                (tenant.id, repo)).fetchone()
            jobs = {}
            if ask["jobs"] and rows:
                # The jobs of the attempt read, said with it: a reader takes them only for that attempt.
                for run_id, attempt, found in conn.execute(
                        "SELECT run_id, run_attempt, jobs FROM run_jobs WHERE tenant_id = %s AND repo = %s AND (run_id, run_attempt) IN "
                        "(SELECT * FROM unnest(%s::bigint[], %s::int[]))",
                        (tenant.id, repo, [r[1] for r in rows], [r[3] for r in rows])).fetchall():
                    jobs[str(run_id)] = {"run_attempt": attempt, "jobs": found}
        runs = [r[2] if isinstance(r[2], dict) else json.loads(r[2]) for r in rows]
        return {"schema": SCHEMA, "repo": repo, "runs": runs, "jobs": jobs, "next": rows[-1][0] if rows else ask["after"], "more": more,
                "oldest": iso(span[0]), "newest": iso(span[1]), "count": span[2]}

    def ticket_given(self, tenant: Tenant, session_id: str) -> dict | None:
        """The newest ticket text the session's ghost was given, or None."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT run_id, title, body, contract, sha256, created_at FROM ticket_text WHERE tenant_id = %s AND session_id = %s "
                               "ORDER BY created_at DESC LIMIT 1", (tenant.id, session_id)).fetchone()
        if row is None:
            return None
        return {"schema": SCHEMA, "session_id": session_id, "run_id": row[0], "title": row[1], "body": row[2], "contract": row[3], "sha256": row[4],
                "at": iso(row[5]), "cleared": row[2] is None}

    def lead_feedback(self, tenant: Tenant, after: int, limit: int) -> dict:
        """The lead's poll: the company's feedback after a tenant_seq, with
        the comments (the owner's words, which the lead already holds in his
        chat)."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT tenant_seq, id, target_kind, target, session_id, rating, comment, created_at FROM feedback "
                                "WHERE tenant_id = %s AND tenant_seq > %s ORDER BY tenant_seq LIMIT %s", (tenant.id, after, limit)).fetchall()
        out = [{"tenant_seq": r[0], "feedback_id": r[1], "target": {"kind": r[2], "ref": r[3], "session_id": r[4]}, "rating": r[5],
                "comment": r[6] or None, "at": iso(r[7])} for r in rows]
        return {"schema": SCHEMA, "feedback": out, "next": out[-1]["tenant_seq"] if out else after}

    def lead_directions(self, tenant: Tenant, after: int, limit: int) -> dict:
        """The lead's poll: the owner's directions after a tenant_seq, each
        with the store's signed receipt."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT tenant_seq, id, text, receipt, sig, state, target_kind, target_ref, to_ghost, links, sub FROM direction "
                                "WHERE tenant_id = %s AND tenant_seq > %s ORDER BY tenant_seq LIMIT %s", (tenant.id, after, limit)).fetchall()
            names = lines.modules(conn, tenant.id) if any(r[6] == "line" for r in rows) else {}
        # A message to a channel says where it went (`where`: the line's name, General, or the goal), to whom, its links and who sent it in words
        # (docs/sessions.md, "Messages in a channel").
        out = [{"tenant_seq": r[0], "direction_id": r[1], "text": r[2] or None, "receipt": r[3], "sig": r[4], "state": r[5],
                **({"target": {"kind": r[6], "ref": r[7]}, "where": (names.get(r[7]) or r[7]) if r[6] == "line" else "General" if r[6] == "company" else r[7],
                    "to": r[8], "links": list(r[9] or []), "from": self.person_name(tenant, r[10])} if r[6] else {})}
               for r in rows]
        return {"schema": SCHEMA, "directions": out, "next": out[-1]["tenant_seq"] if out else after}

    def direction_outcome(self, tenant: Tenant, direction_id: str, data: dict) -> tuple:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            updated = conn.execute("UPDATE direction SET state = %s, outcome = COALESCE(%s, outcome), line = COALESCE(%s, line), "
                                   "request_id = COALESCE(%s, request_id), updated_at = %s WHERE tenant_id = %s AND id = %s AND state <> 'answered' "
                                   "RETURNING id", (data["state"], data.get("outcome"), data.get("line"), data.get("request_id"), now, tenant.id,
                                                    direction_id)).fetchone()
            if updated is None:
                exists = conn.execute("SELECT state FROM direction WHERE tenant_id = %s AND id = %s", (tenant.id, direction_id)).fetchone()
                if exists is None:
                    return NOT_FOUND
                return 200, {"schema": SCHEMA, "status": "kept", "state": exists[0]}
        return 200, {"schema": SCHEMA, "status": "recorded", "state": data["state"]}

    # ----------------------------------------------------------- choices

    def make_choice(self, tenant: Tenant, sub: str, role: str | None, session_id: str, data: dict, surface: str, by_lead: bool = False) -> tuple:
        """A person's choice on a card (docs/sessions.md, "Choices"): only an
        owner's, only a choice the session's card offers right now, `drop`
        only with `confirm: true`, one queued at a time per session. Kept for
        the tick, which carries it out; nothing here acts on it."""
        if role != "owner" and not by_lead:
            return 403, error("forbidden", "a choice is the owners'")
        kind, brief = data["choice"], data.get("brief")
        if kind == "drop" and data.get("confirm") is not True:
            return 400, error("confirm_needed", "dropping a ticket needs confirm: true")
        if kind == "retry_narrow" and not brief:
            return 400, error("brief_needed", "say what to leave out")

        def offered(conn):
            row = conn.execute("SELECT snapshot, closed_at FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
            if row is None:
                return None
            kinds = {c.get("kind") for c in (((row[0] or {}).get("ask") or {}).get("choices") or []) if isinstance(c, dict)}
            return row[1] is None and kind in kinds
        def find(conn):
            said = offered(conn)
            return (None, None) if said is None else (session_id, said)
        return self._queue_choice(tenant, sub, data["key"], kind, brief, surface, find, None, {}, by_lead=by_lead, measure=not by_lead)

    def make_item_choice(self, tenant: Tenant, sub: str, role: str | None, ref: str, data: dict, surface: str) -> tuple:
        """Accept or decline a proposal waiting in the tracker's intake, by
        its ref (docs/sessions.md, "Choices"): only an owner's, only while
        it waits there, a reason only with a decline. The choice lands in
        the item's tracker session; the tick carries it out."""
        if role != "owner":
            return 403, error("forbidden", "a choice is the owners'")
        kind, reason = data["choice"], data.get("reason")
        if kind not in ("accept", "decline") or (reason and kind != "decline"):
            return BAD_REQUEST

        def find(conn):
            row = conn.execute("SELECT session_id, record->>'intake' FROM tracker_entry WHERE tenant_id = %s AND what = 'item' AND removed_at IS NULL "
                               "AND record->>'ref' = %s ORDER BY updated_at DESC LIMIT 1", (tenant.id, ref)).fetchone()
            if row is None:
                return None, None
            return row[0], row[1] == "pending"
        return self._queue_choice(tenant, sub, data["key"], kind, reason, surface, find, ref, {"ref": ref})

    def make_job_choice(self, tenant: Tenant, sub: str, role: str | None, job_id: str, kind: str, data: dict, surface: str) -> tuple:
        """Run a scheduled job now, or pause or resume it (docs/sessions.md,
        "Choices"): only an owner's; run only an enabled job that is not
        running; pause only an enabled one, resume only a paused one. The
        choice lands in the job's standing session; the tick carries it out."""
        if role != "owner":
            return 403, error("forbidden", "a choice is the owners'")

        def find(conn):
            row = conn.execute("SELECT session_id, enabled, last_run FROM schedule WHERE tenant_id = %s AND id = %s AND removed_at IS NULL",
                               (tenant.id, job_id)).fetchone()
            if row is None:
                return None, None
            running = (row[2] or {}).get("result") == "running"
            return row[0], {"run_again": row[1] and not running, "pause_job": row[1], "resume_job": not row[1]}[kind]
        return self._queue_choice(tenant, sub, data["key"], kind, data.get("reason"), surface, find, job_id, {"schedule_id": job_id})

    def make_job_change(self, tenant: Tenant, sub: str, role: str | None, job_id: str, kind: str, data: dict, surface: str) -> tuple:
        """Change a scheduled job from the Schedules screen (docs/sessions.md,
        "Acting"): only an owner's; checked here in the engine's rules and
        plain words (schedact.check), kept as a choice with what it changes
        from and to, one at a time per job; the tick makes the change as a
        pull request to the control repository and says what came of it."""
        if role != "owner":
            return 403, error("forbidden", "Only an owner of this company changes its jobs.")
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = overview._schedule_rows(conn, tenant, role=role)
        try:
            detail = schedact.check(kind, job_id, data, rows)
        except schedact.Refused as refused:
            return refused.status, error(refused.code, refused.words)

        def find(conn):
            row = conn.execute("SELECT session_id FROM schedule WHERE tenant_id = %s AND id = %s AND removed_at IS NULL", (tenant.id, job_id)).fetchone()
            return (None, None) if row is None else (row[0], True)
        status, answer = self._queue_choice(tenant, sub, data["key"], kind, None, surface, find, job_id, {"schedule_id": job_id}, detail=detail)
        if status == 202:
            answer["change_id"] = answer["choice_id"]
        elif answer.get("error", {}).get("code") == "choice_pending":
            answer = error("choice_pending", "A change to this job is still being carried out.")
        return status, answer

    def make_job_add(self, tenant: Tenant, sub: str, role: str | None, data: dict, surface: str) -> tuple:
        """A new job from a template (docs/sessions.md, "Templates"): an
        owner's choice like a change, in the company's VECTOR session; the
        tick copies the template's file and merges it on that choice."""
        if role != "owner":
            return 403, error("forbidden", "Only an owner of this company changes its jobs.")
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = overview._schedule_rows(conn, tenant, include_removed=False, role=role)
        try:
            detail = schedact.check_add(data, rows, schedtemplates.load())
        except schedact.Refused as refused:
            return refused.status, error(refused.code, refused.words)

        def find(conn):
            now = datetime.now(timezone.utc).replace(microsecond=0)
            return self.ensure_session(conn, tenant, "assistant:vector", "assistant", "VECTOR", "vector", now), True
        status, answer = self._queue_choice(tenant, sub, data["key"], "add_job", None, surface, find, detail["new_id"],
                                            {"schedule_id": detail["new_id"]}, detail=detail)
        if status == 202:
            answer["change_id"] = answer["choice_id"]
        elif answer.get("error", {}).get("code") == "choice_pending":
            answer = error("choice_pending", "A job with that id is still being added.")
        return status, answer

    def describe_job(self, tenant: Tenant, sub: str, role: str | None, data: dict, surface: str) -> tuple:
        """Describe a job to VECTOR (docs/sessions.md, "Templates"): the
        owner's words go to the lead as his direction, marked as a job, and
        come back as a schedule draft card; a one-off becomes a job the same
        way, from the session it was asked in. The words box's reading of
        the time is answered beside it, so the screen can say it back."""
        if role != "owner":
            return 403, error("forbidden", "Only an owner of this company changes its jobs.")
        text = data.get("text")
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 500 or _CONTROL_RE.search(text):
            return 400, error("bad_request", "Say in up to 500 characters what the job should do and when.")
        when = None
        if data.get("when") is not None:
            try:
                when = schedboard.whenwords.from_structured(data["when"])
            except schedboard.whenwords.Invalid as invalid:
                return 400, error("bad_request", str(invalid)[:200])
        words = "Add a scheduled job: " + " ".join(redact(text.strip()).split())
        if data.get("from_session") is not None:
            ref = data["from_session"]
            if not (isinstance(ref, str) and ids.ID_RE.fullmatch(ref) and ref.startswith("ses_")):
                return BAD_REQUEST
            found = self.session(tenant, ref)
            if not found:
                return NOT_FOUND
            words += f" It repeats what was asked in GS-{str(found.get('short_id') or '').removeprefix('GS-')} ({found.get('title') or 'a session'})."
        parsed = when or (lambda got: got.when if isinstance(got, schedboard.whenwords.Parsed) else None)(schedboard.whenwords.parse_words(text))
        if when is not None:
            words += f" When: {schedboard.whenwords.to_file(when)}."
        status, answer = self.give_direction(tenant, sub, role, {"key": data["key"], "text": words[:MAX_DIRECTION_CHARS], "voice": False}, surface)
        if status == 202 and parsed is not None:
            tz = None
            answer.update(when=schedboard.whenwords.to_file(parsed), said=schedboard.whenwords.words(parsed, tz))
        return status, answer

    def schedule_change(self, tenant: Tenant, sub: str, change_id: str, tz: str | None) -> dict | None:
        """One change to a job, as its screen follows it."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT id, kind, state, line, detail, url, sub, created_at, updated_at, target FROM choice WHERE tenant_id = %s AND id = %s "
                               "AND kind = ANY(%s)", (tenant.id, change_id, list(schedact.KINDS) + ["pause_job", "resume_job", "run_again"])).fetchone()
        return None if row is None else {"schema": SCHEMA, **schedact.change_row(tenant.slug, row, sub, tz)}

    def _queue_choice(self, tenant: Tenant, sub: str, key: str, kind: str, words: str | None, surface: str, find, target: str | None,
                      payload: dict, by_lead: bool = False, measure: bool = False, detail: dict | None = None) -> tuple:
        """Keep one choice (the routes above): keyed (the same key twice is
        one choice), only what `find(conn)` -> (session_id, offered now)
        says is offered, one queued at a time per thing; `choice.made` in the
        session, the person's words on the row only."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            answer = self._queue_choice_in(conn, tenant, sub, key, kind, words, surface, find, target, payload, by_lead, measure, detail)
        if answer[0] == 202 and answer[1]["status"] == "queued":
            self.log(event="choice", decision="queued", tenant=tenant.slug, surface=surface, choice=kind)
            self.after_commit(tenant.id)
        return answer

    def _queue_choice_in(self, conn, tenant: Tenant, sub: str, key: str, kind: str, words: str | None, surface: str, find, target: str | None,
                         payload: dict, by_lead: bool = False, measure: bool = False, detail: dict | None = None, sign=None,
                         request_id: str | None = None) -> tuple:
        """`_queue_choice` inside the caller's transaction. `sign(seq,
        choice_id, now)` -> (record, sig): an order's signed record, kept on
        the row (raises Busy when the key cannot be read: nothing is kept)."""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        choice_id = ids.choice_id(tenant.id, sub, key)
        conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
        before = conn.execute("SELECT id, kind, coalesce(target, ''), created_at, session_id FROM choice WHERE tenant_id = %s AND sub = %s AND choice_key = %s",
                              (tenant.id, sub, key)).fetchone()
        session_id, offered = find(conn)
        if before is not None:
            if (before[1], before[2]) != (kind, target or "") or (session_id and before[4] != session_id):
                return 409, error("conflict", "this key was used for another choice")
            return 202, {"schema": SCHEMA, "status": "duplicate", "choice_id": before[0], "session_id": before[4], "at": iso(before[3])}
        if session_id is None:
            return NOT_FOUND
        if not offered:
            return 409, error("choice_not_offered", "this card does not offer that choice now")
        if conn.execute("SELECT 1 FROM choice WHERE tenant_id = %s AND session_id = %s AND coalesce(target, '') = %s AND state = 'queued'",
                        (tenant.id, session_id, target or "")).fetchone():
            return 409, error("choice_pending", "a choice on this card is still being carried out")
        if measure:
            # The lead's dry run: did it predict his choice? (docs/sessions.md,
            # "Learning"). Only his answer to the card, never an order to stop or pause.
            card_key = learning.card_key_of_session(conn, tenant.id, session_id)
            if card_key:
                learning.answered(conn, tenant.id, card_key, kind, now, None, lambda: ids.random_id("lsn"))
        seq = self._next_seq(conn, tenant, session_id)
        record, sig = sign(seq, choice_id, now) if sign else (None, None)
        actor = {"kind": "lead", "id": "vector"} if by_lead else {"kind": "person", "id": sub[:80]}
        tenant_seq = self._store_event(conn, tenant, session_id, seq, "choice.made", f"choice/{choice_id}",
                                       {"choice_id": choice_id, "choice": kind, "surface": surface, **payload}, now, actor=actor)
        conn.execute("INSERT INTO choice (tenant_id, id, sub, choice_key, session_id, kind, brief, surface, seq, tenant_seq, created_at, updated_at, "
                     "target, detail, record, sig, request_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     (tenant.id, choice_id, sub, key, session_id, kind, words, surface, seq, tenant_seq, now, now, target,
                      Jsonb(detail) if detail is not None else None, Jsonb(record) if record is not None else None, sig, request_id))
        return 202, {"schema": SCHEMA, "status": "queued", "choice_id": choice_id, "session_id": session_id, "at": iso(now)}

    # -- orders: stop, pause, resume (docs/sessions.md, "Orders") ---------------

    def order_words(self, kind: str, short: str, live: bool) -> str:
        """What the order does, in the words every screen prints as they are.
        They say what truly happens, which depends on whether a run of the
        work is working now."""
        if kind == "stop":
            return (f"Stopping {short} now: the ghost ends before its next step. What it did so far goes through the usual checks and review: "
                    f"if they pass, it is kept as a pull request; if not, nothing is pushed and a handoff note says what it did and what is left. "
                    f"It will not start again until someone starts it." if live else
                    f"{short} will not start again until someone starts it. No ghost is working on it now, so nothing is cut short.")
        if kind == "pause":
            return (f"Pausing {short}: the ghost holds before its next step until you resume it. The run's clock keeps running: if it is still "
                    f"paused when its time is up, the run ends and a handoff note says what it did." if live else
                    f"{short} is paused: no ghost starts on it until you resume it.")
        return (f"Resuming {short}: the ghost goes on from where it held." if live else
                f"{short} is resumed: a ghost picks it up when a slot is free.")

    def _paused(self, conn, tenant: Tenant, session_id: str) -> bool:
        row = conn.execute("SELECT kind FROM choice WHERE tenant_id = %s AND session_id = %s AND kind IN ('pause', 'resume') AND state <> 'refused' "
                           "ORDER BY created_at DESC, tenant_seq DESC LIMIT 1", (tenant.id, session_id)).fetchone()
        return bool(row and row[0] == "pause")

    def make_order(self, tenant: Tenant, sub: str, role: str | None, session_id: str, data: dict, surface: str) -> tuple:
        """An order on a ghost's work: stop, pause or resume. An owner's is
        refused with a plain reason when it cannot be done; else kept (as a
        choice, for the tick, with its signed record) and, when a run is
        working, handed to that run too. A member's is a request for an
        owner (`ask_order`): nothing changes until an owner says yes."""
        if role == "member":
            return self.ask_order(tenant, sub, session_id, data, surface)
        if role != "owner":
            return 403, {**error("forbidden", "orders are the owners'"), "say": "Only an owner of this company can do that."}
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            answer = self._order_in(conn, tenant, sub, role, session_id, data["order"], data["key"], data.get("reason"), surface)
        if answer[0] == 202 and answer[1]["status"] == "queued":
            self.log(event="choice", decision="queued", tenant=tenant.slug, surface=surface, choice=data["order"])
            self.after_commit(tenant.id)
        return answer

    def _order_check(self, conn, tenant: Tenant, session_id: str, kind: str, now: datetime) -> tuple:
        """(refusal, None) when this order cannot be given now, else (None,
        (short, live)). The same for an owner's order and a member's ask."""
        row = conn.execute("SELECT short_id, kind, closed_at, capabilities FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
        if row is None:
            return NOT_FOUND, None
        short = f"GS-{row[0]}"
        if row[1] != "fleet_task" or ((row[3] or {}).get("control") or {}).get("state") != "available":
            return (409, {**error("not_enabled", "orders are not turned on for this session"),
                          "say": "Stop, pause and resume aren't turned on for this ghost's work."}), None
        if row[2] is not None:
            return (409, {**error("ended", "the session has ended"), "say": f"{short} has already ended; there is nothing to {kind}."}), None
        paused = self._paused(conn, tenant, session_id)
        if kind == "pause" and paused:
            return (409, {**error("already_paused", "it is paused already"), "say": f"{short} is paused already."}), None
        if kind == "resume" and not paused:
            return (409, {**error("not_paused", "it is not paused"), "say": f"{short} isn't paused."}), None
        seen = conn.execute("SELECT last_at FROM ghost_seen WHERE tenant_id = %s AND session_id = %s", (tenant.id, session_id)).fetchone()
        return None, (short, bool(seen and seen[0] > now - timedelta(seconds=GHOST_LIVE_SECONDS)))

    def _order_in(self, conn, tenant: Tenant, sub: str, role: str, session_id: str, kind: str, key: str, reason: str | None, surface: str,
                  request_id: str | None = None, asked_by: str | None = None) -> tuple:
        """An owner's order, inside the caller's transaction (the order
        route's, or the answer's when an owner says yes to a member's ask).
        The record O is signed with the resolution key over
        "org.bromigos.sessions.order:v1\n" + canonical(O) and kept on the
        row; no key, no order (Busy). The reason is on the row only, never
        in an event or the record (its sha256 is)."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
        refused, found = self._order_check(conn, tenant, session_id, kind, now)
        if refused is not None:
            return refused
        short, live = found

        def sign(seq: int, choice_id: str, at: datetime) -> tuple:
            record = {"v": 1, "tenant": tenant.slug, "order_id": choice_id, "order": kind, "session_id": session_id, "short_session": short,
                      "given_by": sub, "role": role, "via": surface, "live": live,
                      "reason_sha256": hashlib.sha256(reason.encode("utf-8")).hexdigest() if reason else None,
                      "given_at": iso(at), "event": {"session_id": session_id, "seq": seq}}
            if request_id:
                record.update(request_id=request_id, asked_by=asked_by)
            try:
                return record, self.signer.sign(record, ORDER_DOMAIN)
            except NoKey:
                self.log(event="order", decision="unavailable", reason="no_signing_key", tenant=tenant.slug)
                raise Busy() from None

        payload = {"live": live, **({"request_id": request_id} if request_id else {})}
        answer = self._queue_choice_in(conn, tenant, sub, key, kind, reason, surface, lambda _conn: (session_id, True), None, payload,
                                       sign=sign, request_id=request_id)
        if answer[0] == 409 and answer[1]["error"]["code"] == "choice_pending":
            return 409, {**error("order_pending", "an order or choice on this work is still being carried out"),
                         "say": f"An order for {short} is still being carried out."}
        if answer[0] != 202:
            return answer
        if answer[1]["status"] == "queued":
            conn.execute("UPDATE choice SET live = %s, run_state = 'pending' WHERE tenant_id = %s AND id = %s", (live, tenant.id, answer[1]["choice_id"]))
        kept = conn.execute("SELECT live, record, sig FROM choice WHERE tenant_id = %s AND id = %s", (tenant.id, answer[1]["choice_id"])).fetchone()
        return 202, {"schema": SCHEMA, "status": answer[1]["status"], "order_id": answer[1]["choice_id"], "order": kind, "session_id": session_id,
                     "live": bool(kept[0]), "say": self.order_words(kind, short, bool(kept[0])), "record": kept[1], "sig": kept[2], "at": answer[1]["at"]}

    def ask_order(self, tenant: Tenant, sub: str, session_id: str, data: dict, surface: str) -> tuple:
        """A member's stop, pause or resume: a request only an owner may
        answer (`order_kind` on the row). It stops nothing by itself: only
        an owner's yes places the order, in that owner's name (`answer`). The
        member's reason is the request's detail: on the row, never in an
        event. One ask open per work; the same key twice is one ask."""
        from psycopg.types.json import Jsonb

        kind, key, reason = data["order"], data["key"], data.get("reason")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        request_id = ids.request_id(tenant.id, session_id, f"orders|{sub}|{key}")
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            number = conn.execute("SELECT next_request FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,)).fetchone()[0]
            before = conn.execute("SELECT order_kind, short_id, created_at, state FROM request WHERE tenant_id = %s AND id = %s",
                                  (tenant.id, request_id)).fetchone()
            if before is not None:
                if before[0] != kind:
                    return 409, error("conflict", "this key was used for another order")
                return 202, {"schema": SCHEMA, "status": "duplicate", "request_id": request_id, "short_id": f"Q-{before[1]}", "order": kind,
                             "session_id": session_id, "open": f"/c/{tenant.slug}/s/{session_id}/request/{request_id}", "state": before[3],
                             "at": iso(before[2])}
            refused, found = self._order_check(conn, tenant, session_id, kind, now)
            if refused is not None:
                return refused
            short, live = found
            waiting = conn.execute("SELECT id, short_id, order_kind, requester, created_at FROM request WHERE tenant_id = %s AND session_id = %s "
                                   "AND state = 'open' AND order_kind IS NOT NULL AND expires_at > %s ORDER BY created_at LIMIT 1",
                                   (tenant.id, session_id, now)).fetchone()
            if waiting is not None:
                # A second press (this member's or another's) is told where the
                # first one is, never refused as if it failed.
                mine = (waiting[3] or {}).get("id") == sub[:80]
                return 202, {"schema": SCHEMA, "status": "already_asked", "request_id": waiting[0], "short_id": f"Q-{waiting[1]}", "order": waiting[2],
                             "session_id": session_id, "open": f"/c/{tenant.slug}/s/{session_id}/request/{waiting[0]}", "at": iso(waiting[4]),
                             "say": (f"Already asked: {'your' if mine else 'an'} ask to {waiting[2]} {short} (Q-{waiting[1]}) waits for an owner. "
                                     f"Nothing changes until an owner says yes.")}
            if conn.execute("SELECT 1 FROM choice WHERE tenant_id = %s AND session_id = %s AND state = 'queued'",
                            (tenant.id, session_id)).fetchone():
                return 409, {**error("order_pending", "an order or choice on this work is still being carried out"),
                             "say": f"An order for {short} is still being carried out."}
            effects = {"stop": f"{short} stops, in your name: it does not start again until someone starts it.",
                       "pause": f"{short} holds, in your name, until someone resumes it.", "resume": f"{short} goes on, in your name."}
            stored = {"category": "direction", "question": f"A member asks to {kind} {short}.",
                      "scope": f"{kind.capitalize()} {short}: a member asked for it.",
                      "why": "Only an owner stops, pauses or resumes a ghost's work: nothing changes unless an owner says yes.",
                      "options": [{"id": "yes", "label": ORDER_LABELS[kind], "effect": effects[kind], "kind": "choose"},
                                  {"id": "no", "label": "Leave it", "effect": "Nothing changes; the member sees that you said no.", "kind": "decline"}],
                      "recommendation": None, "eligible": {"roles": ["owner"], "subs": []}, "expires_at": iso(now + timedelta(seconds=ORDER_ASK_SECONDS)),
                      "continue": False, "checked": "A ghost is working on it now." if live else "No ghost is working on it now.", "pick_why": None}
            seq = self._next_seq(conn, tenant, session_id)
            actor = {"kind": "person", "id": sub[:80]}
            conn.execute(
                "INSERT INTO request (tenant_id, id, short_id, session_id, requester, source_adapter, version, category, question, detail, scope, "
                "options, recommendation, why, eligible, expires_at, continue_work, opened_seq, created_at, updated_at, checked, order_kind) "
                "VALUES (%s, %s, %s, %s, %s, 'orders', 1, %s, %s, %s, %s, %s, NULL, %s, %s, %s, false, %s, %s, %s, %s, %s)",
                (tenant.id, request_id, number, session_id, Jsonb(actor), stored["category"], stored["question"], reason, stored["scope"],
                 Jsonb(stored["options"]), stored["why"], Jsonb(stored["eligible"]), now + timedelta(seconds=ORDER_ASK_SECONDS), seq, now, now,
                 stored["checked"], kind))
            self._store_event(conn, tenant, session_id, seq, "request.opened", f"orders/{request_id}",
                              {**stored, "request_id": request_id, "short_id": f"Q-{number}", "version": 1, "order": kind}, now, actor=actor)
            conn.execute("UPDATE tenant SET next_request = %s WHERE id = %s", (number + 1, tenant.id))
        self.log(event="order", decision="asked", tenant=tenant.slug, surface=surface, choice=kind)
        self.after_commit(tenant.id)
        return 202, {"schema": SCHEMA, "status": "asked", "request_id": request_id, "short_id": f"Q-{number}", "order": kind, "session_id": session_id,
                     "open": f"/c/{tenant.slug}/s/{session_id}/request/{request_id}", "live": live, "say": f"Asked: an owner decides whether to {kind} {short}. Nothing changes until an owner says yes.", "at": iso(now)}

    def order_state(self, tenant: Tenant, order_id: str) -> dict | None:
        """An order as every owner's screen follows it: the tick's outcome
        (`state`, `line`) and the run's part (`run_state`, `run_line`)."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT kind, state, line, session_id, created_at, updated_at, live, run_state, run_line, run_at, sub, surface, record, sig, "
                               "request_id FROM choice WHERE tenant_id = %s AND id = %s AND kind IN ('stop', 'pause', 'resume')", (tenant.id, order_id)).fetchone()
        if row is None:
            return None
        return {"schema": SCHEMA, "order_id": order_id, "order": row[0], "state": row[1], "line": row[2], "session_id": row[3], "at": iso(row[4]),
                "updated_at": iso(row[5]), "live": bool(row[6]), "run_state": row[7], "run_line": row[8], "run_at": iso(row[9]), "by": row[10],
                "surface": row[11], "record": row[12], "sig": row[13], "request_id": row[14]}

    def ghost_orders(self, tenant: Tenant, session_id: str) -> dict:
        """The orders a working run of this session carries out: the newest
        pending one; older pending ones are superseded by it."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT id, kind, created_at FROM choice WHERE tenant_id = %s AND session_id = %s AND run_state = 'pending' "
                                "ORDER BY created_at, tenant_seq", (tenant.id, session_id)).fetchall()
            for older in rows[:-1]:
                conn.execute("UPDATE choice SET run_state = 'superseded', run_at = %s WHERE tenant_id = %s AND id = %s", (now, tenant.id, older[0]))
        newest = rows[-1:] if rows else []
        return {"schema": SCHEMA, "orders": [{"order_id": r[0], "order": r[1], "at": iso(r[2])} for r in newest]}

    def ghost_order_done(self, tenant: Tenant, session_id: str, order_id: str, line: str, run: str | None) -> tuple:
        """The run carried out its part of an order: `run_line` says what it
        did, and the transcript shows it."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT session_id, run_state, run_line FROM choice WHERE tenant_id = %s AND id = %s AND kind IN ('stop', 'pause', 'resume') "
                               "FOR UPDATE", (tenant.id, order_id)).fetchone()
            if row is None or row[0] != session_id:
                return NOT_FOUND
            if row[1] == "done":
                return 200, {"schema": SCHEMA, "order_id": order_id, "run_state": "done", "status": "unchanged"}
            if row[1] != "pending":
                return 409, {**error("conflict", f"this order is {row[1]}"), "state": row[1]}
            conn.execute("UPDATE choice SET run_state = 'done', run_line = %s, run_at = %s, updated_at = %s WHERE tenant_id = %s AND id = %s",
                         (line, now, now, tenant.id, order_id))
            transcripts.add(conn, tenant.id, session_id, f"order/{order_id}", "order", line, now, run)
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "order_id": order_id, "run_state": "done", "status": "applied"}

    # -- the wheel (docs/sessions.md, "The wheel") ------------------------------

    WHEEL_LINE = ("This is the sandbox of the ghost working on {short}: a throwaway machine for this one ticket. What you type runs there with the "
                  "ghost's reach and nothing more (the same network rules, the same proxy, no model account), and your changes go through the same "
                  "checks and review as the ghost's.")

    def changed_by(self, tenant: Tenant, sub: str | None) -> dict | None:
        """Who changed a setting, as an answer says it (docs/sessions.md):
        `{kind: "person", person_id, name}`, their handle within the company
        and their display name from the store's own people records, read
        now; never their account id, and never an email. None: nobody."""
        if not sub:
            return None
        return {"kind": "person", "person_id": person_ref(tenant.id, sub), "name": self.display_name(tenant, sub)}

    def display_name(self, tenant: Tenant, sub: str) -> str:
        """A person's name for a surface that shows it as it is (the bromigOS
        CLI says "an owner" until a name arrives): their first name in the
        trackers that is a plain name, else what they are in the company.
        Never an email, their account id, a handle or anything shaped like an
        id."""
        for name in tenant.names_of(sub):
            if plain_name(name, sub):
                return name
        role = next((r for who, r in tenant.members if who == sub), None)
        return {"owner": "an owner", "member": "a member", "viewer": "a viewer"}.get(role, "a former member")

    def person_name(self, tenant: Tenant, sub: str | None) -> str:
        """A person of the company in words: their name in the trackers, else
        what they are ("an owner")."""
        names = tenant.names_of(sub)
        if names:
            return names[0]
        role = next((r for who, r in tenant.members if who == sub), None)
        return {"owner": "an owner", "member": "a member", "viewer": "a viewer"}.get(role, "a person")

    def _tenant_by_id(self, tenant_id: str) -> Tenant | None:
        return next((t for t in self.config.tenants.values() if t.id == tenant_id), None)

    def _wheel_record(self, conn, tenant: Tenant, wheel: wheels.Wheel, kind: str, payload: dict, line: str, now: datetime,
                      actor: dict | None = None) -> None:
        """A `wheel.*` event and the transcript's `wheel` line, in the caller's transaction."""
        self._message_event(conn, tenant, wheel.session_id, kind, f"wheel/{wheel.session_id}/{wheel.epoch}/{kind}", {"epoch": wheel.epoch, **payload},
                            now, actor=actor)
        transcripts.add(conn, tenant.id, wheel.session_id, f"wheel/{wheel.epoch}/{kind}", "wheel", line, now, wheel.run)

    def _wheel_say(self, wheel: wheels.Wheel) -> str:
        name = wheel.holder_name
        if wheel.state == "requested":
            return f"{name} is taking the wheel of {wheel.short}: waiting for the ghost to reach a safe point."
        if wheel.state == "held":
            return f"{name} has the wheel of {wheel.short} since {wheels.hhmm(wheel.held_at or wheel.taken_at)}."
        if wheel.state == "handback":
            return f"{name} is handing the wheel of {wheel.short} back: the terminal is closing."
        return f"The wheel of {wheel.short} went back to the ghost."

    def wheel_view(self, tenant: Tenant, wheel: wheels.Wheel, sub: str, role: str | None) -> dict:
        mine = wheel.holder["sub"] == sub
        out = {"schema": SCHEMA, "session_id": wheel.session_id, "state": wheel.state if wheel.state in wheels.LIVE else "ending", "epoch": wheel.epoch,
               "holder": {"name": wheel.holder_name, "you": mine}, "since": iso(wheel.taken_at), "held_at": iso(wheel.held_at),
               "until": iso(datetime.fromtimestamp(wheel.until, timezone.utc).replace(microsecond=0)), "cols": wheel.cols, "rows": wheel.rows,
               "mode": wheel.mode, "say": self._wheel_say(wheel)}
        if role in ("owner", "member"):
            now = self.wheels.clock()
            with wheel.cond:
                out["watchers"] = wheel.watcher_names(now, lambda who: self.person_name(tenant, who))
        if mine:
            out["line"] = self.WHEEL_LINE.format(short=wheel.short)
            out["out_seq"], out["in_seq"] = wheel.out_last, wheel.in_last_person
        return out

    def wheel_state(self, tenant: Tenant, sub: str, role: str | None, session_id: str) -> tuple:
        """The wheel of a session as a screen shows it: the live one, else how
        the last one ended, else none."""
        wheel = self.wheels.get(tenant.id, session_id)
        if wheel is not None and wheel.state in wheels.LIVE:
            return 200, self.wheel_view(tenant, wheel, sub, role)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT short_id FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
            if row is None:
                return NOT_FOUND
            last = conn.execute("SELECT epoch, state, reason, holder, created_at, ended_at, mode, changes FROM control_lease WHERE tenant_id = %s "
                                "AND session_id = %s ORDER BY epoch DESC LIMIT 1", (tenant.id, session_id)).fetchone()
        short = f"GS-{row[0]}"
        if last is None:
            return 200, {"schema": SCHEMA, "session_id": session_id, "state": "none", "epoch": None, "say": f"No one has taken the wheel of {short}."}
        name = self.person_name(tenant, (last[3] or {}).get("sub"))
        if last[1] == "expired":
            say = f"The wheel of {short} went back to the ghost at {wheels.hhmm(last[5])}: {wheels.EXPIRY_WORDS.get(last[2], 'it ended')}."
        elif last[1] == "finished":
            say = f"{name} finished {short} at the wheel at {wheels.hhmm(last[5])}."
        elif last[1] in wheels.LIVE:
            say = f"The wheel of {short} is closing."
        else:
            say = f"{name} handed the wheel of {short} back to the ghost at {wheels.hhmm(last[5])}."
        return 200, {"schema": SCHEMA, "session_id": session_id, "state": "none", "epoch": last[0],
                     "last": {"state": last[1], "reason": last[2], "by": name, "since": iso(last[4]), "ended_at": iso(last[5]), "mode": last[6],
                              "changes": last[7] if role in ("owner", "member") else None},
                     "say": say}

    def take_wheel(self, tenant: Tenant, sub: str, role: str | None, session_id: str, data: dict) -> tuple:
        """An owner takes the wheel: a lease in `requested`, which the run
        sees in its next orders poll. Refused with plain words when it cannot
        be had."""
        if role != "owner":
            return 403, {**error("forbidden", "the wheel is the owners'"), "say": "Only an owner of this company can take the wheel."}
        now, mono = wheels.now(), self.wheels.clock()
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))  # the tenant first, as every append
            row = conn.execute("SELECT short_id, kind, closed_at, capabilities FROM session WHERE tenant_id = %s AND id = %s FOR UPDATE",
                               (tenant.id, session_id)).fetchone()
            if row is None:
                return NOT_FOUND
            short = f"GS-{row[0]}"
            if row[1] != "fleet_task" or ((row[3] or {}).get("terminal") or {}).get("state") != "available":
                return 409, {**error("not_enabled", "the wheel is not turned on for this session"),
                             "say": "Taking the wheel isn't turned on for this ghost's work."}
            if row[2] is not None:
                return 409, {**error("not_running", "the session has ended"), "say": f"{short} has ended; there is no ghost to take the wheel from."}
            wheel = self.wheels.get(tenant.id, session_id)
            if wheel is not None:
                if wheel.holder["sub"] == sub and wheel.key == data["key"] and wheel.state in wheels.LIVE:
                    return 202, {**self.wheel_view(tenant, wheel, sub, role), "status": "duplicate", "say": self._take_words(short)}
                if wheel.state not in wheels.LIVE:
                    return 409, {**error("wheel_closing", "the last wheel is still closing"),
                                 "say": f"The last wheel of {short} is still closing; try again in a moment."}
                return 409, {**error("wheel_held", "someone has the wheel"), "holder": wheel.holder_name, "since": iso(wheel.taken_at),
                             "say": f"{wheel.holder_name} has the wheel of {short} since {wheels.hhmm(wheel.taken_at)}. You can watch."}
            live = conn.execute("SELECT epoch FROM control_lease WHERE tenant_id = %s AND session_id = %s AND state IN ('requested', 'pausing', 'held', "
                                "'private', 'handback')", (tenant.id, session_id)).fetchone()
            if live is not None:
                return 409, {**error("wheel_closing", "the last wheel is still closing"),
                             "say": f"The last wheel of {short} is still closing; try again in a moment."}
            ready = self.wheels.ready_run(tenant.id, session_id)
            if ready is None:
                seen = conn.execute("SELECT last_at FROM ghost_seen WHERE tenant_id = %s AND session_id = %s", (tenant.id, session_id)).fetchone()
                if seen and seen[0] > now - timedelta(seconds=wheels.READY_SECONDS):
                    return 409, {**error("not_enabled", "this lab does not let this company's runs hand over their terminal"),
                                 "say": "Taking the wheel isn't turned on in this lab for this company's runs."}
                return 409, {**error("not_running", "no run is working"),
                             "say": f"No ghost is working on {short} right now, so there is no terminal to take."}
            run, until = ready
            left = until - self.clock()
            if left < wheels.MIN_LEFT_SECONDS:
                return 409, {**error("too_little_time", "the run has less than 10 minutes left"),
                             "say": f"{short}'s run has less than 10 minutes left (about {wheels.words_for(max(0, left) / 60)}). "
                                    f"Wait for its next run, or send a note."}
            epoch = conn.execute("SELECT COALESCE(max(epoch), 0) + 1 FROM control_lease WHERE tenant_id = %s AND session_id = %s",
                                 (tenant.id, session_id)).fetchone()[0]
            device = data["device"]
            conn.execute("INSERT INTO control_lease (tenant_id, session_id, epoch, holder, state, heartbeat_at, lease_until, run, created_at) "
                         "VALUES (%s, %s, %s, %s, 'requested', %s, %s, %s, %s)",
                         (tenant.id, session_id, epoch, _jsonb({"sub": sub, "device": device.get("id") or "", "surface": device["surface"]}), now,
                          datetime.fromtimestamp(until, timezone.utc), run, now))
            name = self.person_name(tenant, sub)
            wheel = wheels.Wheel(tenant.id, session_id, short, epoch, {"sub": sub, "device": device.get("id") or "", "surface": device["surface"]},
                                 name, run, until, data["cols"], data["rows"], data["key"], mono, now)
            self._wheel_record(conn, tenant, wheel, "wheel.requested", {"surface": device["surface"]},
                               f"{name} took the wheel of {short} at {wheels.hhmm(now)}: the ghost holds before its next step, then their terminal opens.",
                               now, actor={"kind": "person", "id": sub})
        self.wheels.put(wheel)
        self.after_commit(tenant.id)
        return 202, {**self.wheel_view(tenant, wheel, sub, role), "status": "requested", "say": self._take_words(short)}

    @staticmethod
    def _take_words(short: str) -> str:
        return (f"Taking the wheel of {short}: the ghost holds before its next step, then your terminal opens. It goes back to the ghost after "
                f"10 minutes without typing, or a minute after your screen lets go.")

    def _holder_wheel(self, tenant: Tenant, sub: str, session_id: str, epoch) -> tuple:
        """(the wheel, None) for its holder at its epoch, or (None, the refusal)."""
        wheel = self.wheels.get(tenant.id, session_id)
        if wheel is None or wheel.state not in wheels.LIVE:
            return None, (409, {**error("not_held", "no one has the wheel"), "say": "No one has the wheel of this work now."})
        if wheel.holder["sub"] != sub:
            return None, (403, {**error("forbidden", "only the holder"), "say": "Only the person at the wheel can do that."})
        if epoch != wheel.epoch:
            return None, (409, {**error("stale_epoch", "that wheel is over"), "epoch": wheel.epoch})
        return wheel, None

    def wheel_input(self, tenant: Tenant, sub: str, session_id: str, data: dict) -> tuple:
        """The holder's keys or a resize, for the run to take. Kept in
        memory until the run takes it; never written anywhere."""
        wheel, refusal = self._holder_wheel(tenant, sub, session_id, data["epoch"])
        if refusal:
            return refusal
        mono = self.wheels.clock()
        with wheel.cond:
            wheel.last_holder = mono
            if data["seq"] <= wheel.in_last_person:
                return 200, {"schema": SCHEMA, "status": "duplicate", "seq": data["seq"]}
            if "resize" in data:
                wheel.cols, wheel.rows = data["resize"]["cols"], data["resize"]["rows"]
                if wheel.state == "held":
                    wheel.take_input({"resize": data["resize"]})
            else:
                if wheel.state != "held":
                    return 409, {**error("not_held", "the terminal is not open"),
                                 "say": "The terminal isn't open yet: the ghost is still reaching a safe point."}
                if wheel.pending_input + len(data["data"]) > wheels.MAX_PENDING_INPUT:
                    return 429, {**error("slow_down", "the sandbox has not taken the keys before these yet"), "seq": wheel.in_last_person}
                wheel.take_input({"data": data["data"]})
                wheel.last_typed = mono
                wheel.input_frames += 1
                wheel.input_bytes += len(data["data"])
            wheel.in_last_person = data["seq"]
            wheel.version += 1
            wheel.cond.notify_all()
        return 200, {"schema": SCHEMA, "status": "queued", "seq": data["seq"]}

    def wheel_handback(self, tenant: Tenant, sub: str, session_id: str, data: dict) -> tuple:
        """The holder hands the wheel back to the ghost, or finishes the work
        themselves (the run stops). The run closes the terminal and says so."""
        wheel, refusal = self._holder_wheel(tenant, sub, session_id, data["epoch"])
        if refusal:
            return refusal
        with wheel.cond:
            if wheel.state == "handback":
                return 202, {"schema": SCHEMA, "status": "duplicate", "state": "handback", "mode": wheel.mode, "say": self._handback_words(wheel)}
            wheel.state, wheel.mode, wheel.note = "handback", data["mode"], data.get("note")
            wheel.handback_mono = self.wheels.clock()
            wheel.version += 1
            wheel.cond.notify_all()
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("UPDATE control_lease SET state = 'handback', mode = %s WHERE tenant_id = %s AND session_id = %s AND epoch = %s "
                         "AND state IN ('requested', 'held')", (data["mode"], tenant.id, session_id, wheel.epoch))
        self.wheels.poke()
        return 202, {"schema": SCHEMA, "status": "handback", "state": "handback", "mode": wheel.mode, "say": self._handback_words(wheel)}

    @staticmethod
    def _handback_words(wheel: wheels.Wheel) -> str:
        if wheel.mode == "finish":
            return (f"Finishing {wheel.short} yourself: the terminal closes and the run stops. What is committed goes through the same checks and "
                    f"review as a ghost's.")
        return f"Handing {wheel.short} back: the terminal closes, and the ghost is told what you changed before its next step."

    def _flush_wheel_transcript(self, conn, tenant: Tenant, wheel: wheels.Wheel, now: datetime) -> None:
        with wheel.cond:
            lines, wheel.transcript = wheel.transcript, []
        chunk = ""
        for line in lines + [None]:
            if line is not None and len(chunk) + len(line) + 1 <= wheels.TRANSCRIPT_CHUNK:
                chunk = f"{chunk}\n{line}" if chunk else line
                continue
            if chunk:
                wheel.transcript_k += 1
                transcripts.add(conn, tenant.id, wheel.session_id, f"wheel/{wheel.epoch}/out/{wheel.transcript_k}", "output", chunk, now, wheel.run,
                                tool="terminal")
            chunk = (line or "")[:wheels.TRANSCRIPT_CHUNK]

    def flush_wheel(self, wheel: wheels.Wheel) -> None:
        tenant = self._tenant_by_id(wheel.tenant_id)
        if tenant is None or not wheel.transcript:
            return
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            self._flush_wheel_transcript(conn, tenant, wheel, wheels.now())

    def end_wheel(self, wheel: wheels.Wheel, state: str, reason: str | None, changes: str | None = None) -> bool:
        """The lease ends (`returned`, `finished` or `expired`): recorded with
        its counts and who watched, an event and a transcript line. False when
        it had ended already."""
        tenant = self._tenant_by_id(wheel.tenant_id)
        now = wheels.now()
        with wheel.cond:
            if wheel.state in wheels.ENDED:
                return False
            wheel.state, wheel.reason = state, reason
            wheel.ended_mono = self.wheels.clock()
            wheel.finish_output()
            watched = sorted(wheel.watched)
            wheel.version += 1
            wheel.cond.notify_all()
        if tenant is None:
            return False
        minutes = max(0.0, (now - (wheel.held_at or wheel.taken_at)).total_seconds() / 60)
        name = wheel.holder_name
        if state == "expired":
            line = f"The wheel of {wheel.short} went back to the ghost at {wheels.hhmm(now)}: {wheels.EXPIRY_WORDS.get(reason, 'it ended')}."
        elif state == "finished":
            line = (f"{name} finished {wheel.short} at the wheel at {wheels.hhmm(now)}: the run stops here, and what is committed goes through the "
                    f"same checks and review as a ghost's.")
        else:
            line = f"{name} handed the wheel of {wheel.short} back to the ghost at {wheels.hhmm(now)} after {wheels.words_for(minutes)}."
        if changes and state != "expired":
            line += f" Changed: {changes}"
        payload = {"reason": reason, "minutes": int(round(minutes)), "input_frames": wheel.input_frames, "watchers": len(watched),
                   "changed": bool(changes)}
        if state != "expired":
            payload["mode"] = "finish" if state == "finished" else "ghost"
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))  # the tenant first, as every append
            done = conn.execute("UPDATE control_lease SET state = %s, reason = %s, mode = COALESCE(%s, mode), ended_at = %s, input_frames = %s, "
                                "input_bytes = %s, watchers = %s, changes = %s WHERE tenant_id = %s AND session_id = %s AND epoch = %s "
                                "AND state IN ('requested', 'pausing', 'held', 'private', 'handback')",
                                (state, reason, payload.get("mode"), now, wheel.input_frames, wheel.input_bytes, _jsonb(watched),
                                 changes, tenant.id, wheel.session_id, wheel.epoch)).rowcount
            if done:
                self._flush_wheel_transcript(conn, tenant, wheel, now)
                self._wheel_record(conn, tenant, wheel, f"wheel.{state}", payload, line, now)
        self.after_commit(tenant.id)
        self.wheels.poke()
        return bool(done)

    def expire_wheel(self, wheel: wheels.Wheel, reason: str) -> bool:
        """The store gives the wheel back to the ghost. The run is told on its
        next poll and closes the terminal; a run that is gone is not waited for."""
        ended = self.end_wheel(wheel, "expired", reason)
        if reason == "run_gone":
            self.wheels.drop(wheel)
        return ended

    def expire_all_wheels(self, reason: str = "store_restart") -> int:
        """At start: every lease a store before this one left live ends now.
        Their terminals were in that store's memory; the runs are told on
        their next poll that the wheel is gone, and the ghosts go on."""
        count = 0
        now = wheels.now()
        for tenant in self.config.tenants.values():
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))  # the tenant first, as every append
                rows = conn.execute("UPDATE control_lease SET state = 'expired', reason = %s, ended_at = %s WHERE tenant_id = %s AND state IN "
                                    "('requested', 'pausing', 'held', 'private', 'handback') RETURNING session_id, epoch, run",
                                    (reason, now, tenant.id)).fetchall()
                for session_id, epoch, run in rows:
                    short = conn.execute("SELECT short_id FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()[0]
                    stub = wheels.Wheel(tenant.id, session_id, f"GS-{short}", epoch, {"sub": ""}, "", run or "0.0", 0, 80, 24, "", 0, now)
                    self._wheel_record(conn, tenant, stub, "wheel.expired", {"reason": reason},
                                       f"The wheel of GS-{short} went back to the ghost at {wheels.hhmm(now)}: {wheels.EXPIRY_WORDS[reason]}.", now)
                    count += 1
            if rows:
                self.after_commit(tenant.id)
        return count

    # The run's side, through the broker as the `ghost` writer.

    def _run_wheel(self, tenant: Tenant, session_id: str, run: str | None, epoch) -> tuple:
        wheel = self.wheels.get(tenant.id, session_id)
        if wheel is None or wheel.epoch != epoch or run is None or wheel.run != run:
            return None, (409, {**error("wheel_gone", "that wheel is over"), "state": "expired"})
        with wheel.cond:
            wheel.last_run = self.wheels.clock()
        return wheel, None

    def ghost_wheel_in(self, tenant: Tenant, session_id: str, run: str | None, epoch: int, after: int, wait: int) -> tuple:
        """The holder's input frames after `after`, waiting up to `wait`
        seconds for one, with the wheel's state (a hand-back or an expiry
        ends the wait at once)."""
        wheel, refusal = self._run_wheel(tenant, session_id, run, epoch)
        if refusal:
            return refusal
        deadline = self.wheels.clock() + wait
        with wheel.cond:
            while True:
                frames = wheel.inputs_after(after)
                left = deadline - self.wheels.clock()
                if frames or wheel.state != "held" or left <= 0:
                    break
                wheel.cond.wait(min(left, 5.0))
                wheel.last_run = self.wheels.clock()
            view = wheels.run_view(wheel)
        out = [{"seq": seq, **({"data": wheels.b64(frame["data"])} if "data" in frame else {"resize": frame["resize"]})} for seq, frame in frames]
        return 200, {"schema": SCHEMA, **view, "frames": out}

    def ghost_wheel_out(self, tenant: Tenant, session_id: str, run: str | None, data: dict) -> tuple:
        wheel, refusal = self._run_wheel(tenant, session_id, run, data["epoch"])
        if refusal:
            return refusal
        kept = 0
        with wheel.cond:
            for seq, raw in data["frames"]:
                kept += wheel.out(seq, raw)
            wheel.version += 1
            wheel.cond.notify_all()
        return 200, {"schema": SCHEMA, **wheels.run_view(wheel), "kept": kept, "out_seq": wheel.out_last}

    def ghost_wheel_state(self, tenant: Tenant, session_id: str, run: str | None, data: dict) -> tuple:
        """The run says what it did: `held` (the ghost holds and the terminal
        is open), `returned` or `finished` (closed, with what changed),
        `expired` (it could not, with why), `closed` (after the store ended it)."""
        wheel, refusal = self._run_wheel(tenant, session_id, run, data["epoch"])
        if refusal:
            return refusal
        tenant_now = wheels.now()
        state, changes = data["state"], data.get("changes")
        if state == "held":
            with wheel.cond:
                if wheel.state not in ("requested", "held"):
                    return 409, {**error("conflict", f"the wheel is {wheel.state}"), **wheels.run_view(wheel)}
                first = wheel.state == "requested"
                wheel.state, wheel.held_at = "held", wheel.held_at or tenant_now
                wheel.last_typed = wheel.last_holder = self.wheels.clock()
                wheel.version += 1
                wheel.cond.notify_all()
            if first:
                with self.pool.connection() as conn, conn.transaction():
                    as_tenant(conn, tenant.id)
                    conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))  # the tenant first, as every append
                    conn.execute("UPDATE control_lease SET state = 'held', held_at = %s WHERE tenant_id = %s AND session_id = %s AND epoch = %s "
                                 "AND state = 'requested'", (tenant_now, tenant.id, session_id, wheel.epoch))
                    self._wheel_record(conn, tenant, wheel, "wheel.held", {},
                                       f"The ghost holds at a safe point; {wheel.holder_name}'s terminal is open in its sandbox.", tenant_now)
                self.after_commit(tenant.id)
            return 200, {"schema": SCHEMA, **wheels.run_view(wheel)}
        if state == "closed":
            if wheel.state in wheels.ENDED:
                if changes:
                    self._wheel_changes(tenant, wheel, changes)
                self.wheels.drop(wheel)
                return 200, {"schema": SCHEMA, **wheels.run_view(wheel)}
            state = "returned"
        if state in ("returned", "finished"):
            if wheel.state in wheels.ENDED:
                if changes:
                    self._wheel_changes(tenant, wheel, changes)
                self.wheels.drop(wheel)
                return 200, {"schema": SCHEMA, **wheels.run_view(wheel)}
            if (state == "finished") != (wheel.mode == "finish") and (state == "finished" or wheel.state == "handback"):
                return 409, {**error("conflict", "that is not how the holder handed it back"), **wheels.run_view(wheel)}
            reason = "handback" if wheel.state == "handback" else data.get("reason") or "shell_exited"
            self.end_wheel(wheel, state, reason, changes)
        else:   # expired, with the run's reason
            self.end_wheel(wheel, "expired", data.get("reason"), changes)
        self.wheels.drop(wheel)
        return 200, {"schema": SCHEMA, **wheels.run_view(wheel)}

    def _wheel_changes(self, tenant: Tenant, wheel: wheels.Wheel, changes: str) -> None:
        """What changed, for a lease the store had already ended: kept on the
        lease, and said in the transcript once."""
        now = wheels.now()
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            done = conn.execute("UPDATE control_lease SET changes = %s WHERE tenant_id = %s AND session_id = %s AND epoch = %s AND changes IS NULL",
                                (changes, tenant.id, wheel.session_id, wheel.epoch)).rowcount
            if done:
                transcripts.add(conn, tenant.id, wheel.session_id, f"wheel/{wheel.epoch}/changes", "wheel",
                                f"While {wheel.holder_name} had the wheel of {wheel.short}, this changed: {changes}", now, wheel.run)

    def choice_state(self, tenant: Tenant, sub: str, choice_id: str) -> dict | None:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT kind, state, line, session_id, created_at, updated_at FROM choice WHERE tenant_id = %s AND id = %s AND sub = %s",
                               (tenant.id, choice_id, sub)).fetchone()
        if row is None:
            return None
        return {"schema": SCHEMA, "choice_id": choice_id, "choice": row[0], "state": row[1], "line": row[2], "session_id": row[3],
                "at": iso(row[4]), "updated_at": iso(row[5])}

    def held_keys(self, tenant: Tenant, adapter: str, keys: list) -> dict:
        """The tick's question, through the broker's relay: which of these
        ledger lines (by source key) this company's log holds already."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT source_key FROM event WHERE tenant_id = %s AND source_adapter = %s AND source_key = ANY(%s)",
                                (tenant.id, adapter, sorted(set(keys)))).fetchall()
        return {"schema": SCHEMA, "held": sorted(r[0] for r in rows)}

    def tick_choices(self, tenant: Tenant, after: int, limit: int) -> dict:
        """The tick's read, through the broker's relay: the choices still to
        carry out, after a tenant_seq, each with its session's anchor and the
        person's brief."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT c.tenant_seq, c.id, c.kind, c.brief, c.session_id, s.anchor, c.created_at, "
                                "(SELECT p.display FROM provider_ref p WHERE p.tenant_id = c.tenant_id AND p.entity_id = c.session_id AND p.provider = 'github' "
                                "AND p.native_kind = 'issue' ORDER BY p.created_at DESC LIMIT 1), c.target, c.detail FROM choice c "
                                "JOIN session s ON s.tenant_id = c.tenant_id AND s.id = c.session_id "
                                "WHERE c.tenant_id = %s AND c.tenant_seq > %s AND c.state = 'queued' ORDER BY c.tenant_seq LIMIT %s",
                                (tenant.id, after, limit)).fetchall()
        # `issue`: the session's GitHub issue as its refs name it ("org/repo#12"), the thing the tick acts on;
        # `target`: the tracker item's ref (accept, decline) or the job's id (run, pause, resume).
        # `detail`: what a change to a scheduled job changes, from and to (schedact.check).
        out = [{"tenant_seq": r[0], "choice_id": r[1], "choice": r[2], "brief": r[3], "session_id": r[4], "anchor": r[5], "at": iso(r[6]),
                "issue": r[7], "target": r[8], **({"detail": r[9]} if r[9] else {})} for r in rows]
        return {"schema": SCHEMA, "choices": out, "next": out[-1]["tenant_seq"] if out else after}

    def choice_outcome(self, tenant: Tenant, choice_id: str, data: dict) -> tuple:
        """What came of a choice, from the tick: `done` or `refused` and one
        plain line the card shows as it is. Once: an outcome is final."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("UPDATE choice SET state = %s, line = %s, url = %s, updated_at = %s WHERE tenant_id = %s AND id = %s AND state = 'queued' "
                               "RETURNING session_id", (data["state"], data["line"], data.get("url"), now, tenant.id, choice_id)).fetchone()
            if row is None:
                exists = conn.execute("SELECT state FROM choice WHERE tenant_id = %s AND id = %s", (tenant.id, choice_id)).fetchone()
                return NOT_FOUND if exists is None else (200, {"schema": SCHEMA, "status": "kept", "state": exists[0]})
            seq = self._next_seq(conn, tenant, row[0])
            self._store_event(conn, tenant, row[0], seq, "choice.outcome", f"choice/{choice_id}/outcome",
                              {"choice_id": choice_id, "state": data["state"], "line": data["line"],
                               **({"url": data["url"]} if data.get("url") else {})}, now, actor={"kind": "planner", "id": "tick"})
        self.after_commit(tenant.id)
        return 200, {"schema": SCHEMA, "status": "recorded", "state": data["state"]}

    # -- learning (docs/sessions.md, "Learning") --------------------------------

    LEAD_SUB = "lead:vector"

    def _learn_owner_answer(self, conn, tenant: Tenant, request_id: str, choice: str, note: str | None, sub: str, now: datetime) -> None:
        """Inside the answer's transaction: his answer to a learning offer
        is his switch; any other answer is measured against the lead's
        prediction, and his note, when it did not match, is a lesson."""
        offer = conn.execute("SELECT kind, min_answers, agreement_percent FROM learning_kind WHERE tenant_id = %s AND offer_request_id = %s FOR UPDATE",
                             (tenant.id, request_id)).fetchone()
        if offer is not None:
            on = choice == "yes" and learning.never_reason(offer[0]) is None and learning.qualifies(conn, tenant.id, offer[0], offer[1], offer[2])[0]
            conn.execute("UPDATE learning_kind SET state = %s, switched_by = %s, switched_at = %s WHERE tenant_id = %s AND kind = %s",
                         ("on" if on else ("off" if choice != "yes" else "learning"), sub[:128], now, tenant.id, offer[0]))
            return
        learning.answered(conn, tenant.id, f"request:{request_id}", choice, now, note, lambda: ids.random_id("lsn"))

    def learn_cards(self, tenant: Tenant, limit: int) -> dict:
        """The lead's read: the cards the owner is asked now that it has not
        predicted, each with its kind, its state and his lessons for it."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            cards = learning.open_cards(conn, tenant.id, attention, limit)
            for card in cards:
                card["state"] = learning.state_of(conn, tenant.id, card["kind"])
                card["lessons"] = learning.lessons_for(conn, tenant.id, card["kind"])
        return {"schema": SCHEMA, "cards": cards}

    def learn_predict(self, tenant: Tenant, data: dict) -> tuple:
        """The lead's prediction for one card, recorded before the owner
        answers. When the card's kind is on (his switch) and the store
        allows it, the prediction is carried out as the lead's own answer."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            card = learning.card_now(conn, tenant.id, data["card_key"], attention)
            if card is None:
                return 409, error("conflict", "this card was answered or moved on: too late to predict it")
            if data["choice"] not in card["choices"]:
                return 400, error("bad_request", "not one of the card's choices")
            status, prediction = learning.record(conn, ids, tenant.id, data["card_key"], card, data["choice"], data["why"], now)
            state = learning.state_of(conn, tenant.id, card["kind"])
        acted = None
        if status == "recorded" and state == "on" and card["never"] is None:
            acted = self._lead_acts(tenant, card, data["choice"], prediction, now)
        self.log(event="learn", decision=status, tenant=tenant.slug, kind=card["kind"], acted=bool(acted))
        return 200, {"schema": SCHEMA, "status": "acted" if acted else status, "prediction_id": prediction, "kind": card["kind"], "state": state,
                     "acted": acted}

    def _lead_acts(self, tenant: Tenant, card: dict, choice: str, prediction: str, now: datetime) -> dict | None:
        """The lead answers a card by itself, within what the store allows:
        on a stop, only try again or hand it over; on a request, only one
        that asks for no follow-up work. Anything else stays the owner's."""
        key = hashlib.sha256(prediction.encode()).hexdigest()[:32]
        if card["session_id"] and choice in learning.LEAD_STOP_CHOICES:
            status, body = self.make_choice(tenant, self.LEAD_SUB, None, card["session_id"], {"key": key, "choice": choice}, "lead", by_lead=True)
            done = status == 202 and body.get("status") == "queued"
            what = {"choice": choice, "choice_id": body.get("choice_id")} if done else None
        elif card["request_id"] and not card["continue"] and next((o.get("kind") for o in card["options"] if o.get("id") == choice), None) in learning.LEAD_OPTION_KINDS:
            status, body = self.answer(tenant, card["request_id"], self.LEAD_SUB, "lead", card["version"], choice, None, key, "lead", "lead", as_lead=True)
            done = status == 200 and body.get("status") == "applied"
            what = {"choice": choice, "request_id": card["request_id"]} if done else None
        else:
            return None
        if done:
            with self.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                learning.acted(conn, tenant.id, prediction, choice, now)
        return what

    def learn_lessons(self, tenant: Tenant, pending: bool, limit: int) -> dict:
        """The lead's read of his corrections: those it has not read yet."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute("SELECT l.id, l.card_kind, l.words, l.meaning, p.choice, p.answered_choice FROM lesson l LEFT JOIN prediction p "
                                "ON p.tenant_id = l.tenant_id AND p.id = l.prediction_id WHERE l.tenant_id = %s AND l.words <> '' "
                                + ("AND l.meaning IS NULL " if pending else "") + "ORDER BY l.created_at LIMIT %s", (tenant.id, limit)).fetchall()
        return {"schema": SCHEMA, "lessons": [{"lesson_id": r[0], "kind": r[1], "label": learning.label_of(r[1]), "words": r[2], "meaning": r[3],
                                               "predicted": r[4], "chosen": r[5]} for r in rows]}

    def learn_meaning(self, tenant: Tenant, lesson_id: str, meaning: str) -> tuple:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("UPDATE lesson SET meaning = %s, meaning_at = %s WHERE tenant_id = %s AND id = %s RETURNING card_kind",
                               (meaning, now, tenant.id, lesson_id)).fetchone()
        return (200, {"schema": SCHEMA, "status": "recorded", "kind": row[0]}) if row else NOT_FOUND

    def learn_kinds(self, tenant: Tenant, window: int = 30, percent: int = 95) -> dict:
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            return {"schema": SCHEMA, "kinds": learning.kinds(conn, tenant.id, window, percent)}

    def learn_offer(self, tenant: Tenant, writer: "Writer", data: dict) -> tuple:
        """Offer a kind to the owner, once: the store checks the bar itself
        on its own numbers, then opens one card in VECTOR's session."""
        kind, n, pct = data["kind"], data["min_answers"], data["agreement_percent"]
        if n < learning.MIN_ANSWERS_FLOOR or not learning.AGREEMENT_FLOOR <= pct <= 100:
            return 400, error("bad_request", "the bar is below the store's floor")
        if learning.never_reason(kind) is not None:
            return 409, error("forbidden", "this kind is never the lead's to answer")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = learning.kind_row(conn, tenant.id, kind)
            if row is not None and row[0] != "learning":
                return 200, {"schema": SCHEMA, "status": "kept", "state": row[0]}
            ok, agreed, of = learning.qualifies(conn, tenant.id, kind, n, pct)
            if not ok:
                return 409, {**error("conflict", "the lead's recent answers do not clear the bar"), "agreed": agreed, "of": of}
            diffs = learning.differences(conn, tenant.id, kind, n)
            offers = row[7] if row else 0
        labels = {"retry": "Try again", "retry_narrow": "Try again, narrower", "handoff": "Hand to the coordinator", "drop": "Drop it"}
        words = learning.offer_text(kind, agreed, of, diffs, labels)
        label = learning.label_of(kind)
        event = {"type": "request.opened", "session": {"anchor": "assistant:vector", "kind": "assistant", "title": "VECTOR", "origin": "vector"},
                 "occurred_at": iso(now), "actor": {"kind": "lead", "id": "lead"}, "source": {"adapter": "lead", "key": learning.offer_key(kind, offers)},
                 "class": "work", "payload": {
                     "category": "direction", "question": words["question"], "scope": f"Let VECTOR answer cards like this by itself: {label}."[:200],
                     "why": "Only you turn this on, and you can turn it off again from the same place.",
                     "options": [{"id": "yes", "label": "Yes, answer these", "effect": "VECTOR answers these cards itself and you see what it chose", "kind": "choose"},
                                 {"id": "no", "label": "Not yet", "effect": "VECTOR keeps learning quietly and does not ask again", "kind": "decline"}],
                     "recommendation": "yes", "eligible": {"roles": ["owner"], "subs": []}, "expires_at": iso(now + timedelta(days=7)), "continue": False,
                     "checked": words["checked"], "pick_why": words["pick_why"]}}
        receipt = self.append(tenant, writer, [event])[0]
        if receipt.get("status") not in ("appended", "duplicate"):
            return 409, {**error("conflict", "the offer could not be opened"), "reason": receipt.get("reason")}
        # The request's id from its key, as every writer computes it: the same for a repeat.
        receipt["request_id"] = ids.request_id(tenant.id, ids.session_id(tenant.id, "assistant:vector"), f"lead|{event['source']['key']}")
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("INSERT INTO learning_kind (tenant_id, kind, state, offer_request_id, offers, offered_at, min_answers, agreement_percent, switched_by, "
                         "switched_at) VALUES (%s, %s, 'offered', %s, 1, %s, %s, %s, 'lead', %s) ON CONFLICT (tenant_id, kind) DO UPDATE SET state = 'offered', "
                         "offer_request_id = EXCLUDED.offer_request_id, offers = learning_kind.offers + 1, offered_at = EXCLUDED.offered_at, "
                         "min_answers = EXCLUDED.min_answers, agreement_percent = EXCLUDED.agreement_percent, switched_by = 'lead', switched_at = EXCLUDED.switched_at",
                         (tenant.id, kind, receipt["request_id"], now, n, pct, now))
        self.log(event="learn", decision="offered", tenant=tenant.slug, kind=kind)
        return 200, {"schema": SCHEMA, "status": "offered", "request_id": receipt["request_id"], "short_id": receipt.get("short_id"), "agreed": agreed, "of": of}

    def learning_view(self, tenant: Tenant, role: str) -> dict:
        """`GET /v1/t/{t}/learning`: each kind's answers, agreement and state;
        his lessons (his words) for owners only."""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            kinds = learning.kinds(conn, tenant.id)
            for kind in kinds:
                lessons = learning.lessons_for(conn, tenant.id, kind["kind"])
                kind["lessons"] = lessons if role == "owner" else [{"words": None, "meaning": x["meaning"], "at": x["at"]} for x in lessons]
            recent = conn.execute("SELECT id, card_kind, choice, answered_choice, answered_at FROM prediction WHERE tenant_id = %s AND answered_by = 'lead' "
                                  "AND NOT overridden ORDER BY answered_at DESC LIMIT 20", (tenant.id,)).fetchall()
        return {"schema": SCHEMA, "kinds": kinds,
                "answered_by_lead": [{"prediction_id": r[0], "kind": r[1], "label": learning.label_of(r[1]), "choice": r[3], "at": iso(r[4])} for r in recent]}

    def learning_switch(self, tenant: Tenant, sub: str, role: str | None, kind: str, on: bool) -> tuple:
        """His switch for one kind: on only when it is not a never kind and
        still clears the bar it was offered at; off always."""
        if role != "owner":
            return 403, error("forbidden", "this is the owners'")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = learning.kind_row(conn, tenant.id, kind, lock=True)
            if on:
                if learning.never_reason(kind) is not None:
                    return 409, error("forbidden", "this kind is never the lead's to answer")
                if row is None or row[3] is None or not learning.qualifies(conn, tenant.id, kind, row[3], row[4])[0]:
                    return 409, error("conflict", "the lead's recent answers do not clear the bar for this kind")
            if row is None:
                conn.execute("INSERT INTO learning_kind (tenant_id, kind, state, switched_by, switched_at) VALUES (%s, %s, %s, %s, %s)",
                             (tenant.id, kind, "on" if on else "off", sub[:128], now))
            else:
                conn.execute("UPDATE learning_kind SET state = %s, switched_by = %s, switched_at = %s WHERE tenant_id = %s AND kind = %s",
                             ("on" if on else "off", sub[:128], now, tenant.id, kind))
        self.log(event="learn", decision="switched", tenant=tenant.slug, kind=kind, on=on)
        return 200, {"schema": SCHEMA, "status": "switched", "kind": kind, "state": "on" if on else "off"}

    def learning_lesson(self, tenant: Tenant, role: str | None, kind: str, words: str, prediction: str | None) -> tuple:
        if role != "owner":
            return 403, error("forbidden", "this is the owners'")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            if prediction is not None and not conn.execute("SELECT 1 FROM prediction WHERE tenant_id = %s AND id = %s AND card_kind = %s",
                                                           (tenant.id, prediction, kind)).fetchone():
                return NOT_FOUND
            lesson = learning.add_lesson(conn, tenant.id, ids.random_id("lsn"), kind, prediction, words, now)
        return 200, {"schema": SCHEMA, "status": "recorded", "lesson_id": lesson}

    def learning_override(self, tenant: Tenant, role: str | None, prediction: str, words: str | None) -> tuple:
        """He overrides a decision the lead made: a disagreement for its kind
        (it drops back to the dry run below the bar). Nothing is undone here:
        what the lead started he changes on the card as usual."""
        if role != "owner":
            return 403, error("forbidden", "this is the owners'")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            kind = learning.override(conn, tenant.id, prediction, now)
            if kind is None:
                return NOT_FOUND
            if words:
                learning.add_lesson(conn, tenant.id, ids.random_id("lsn"), kind, prediction, words, now)
            state = learning.state_of(conn, tenant.id, kind)
        return 200, {"schema": SCHEMA, "status": "recorded", "kind": kind, "state": state}

    # -- the purpose line (docs/sessions.md, "Purpose") ------------------------

    def purpose_due(self, tenant: Tenant, limit: int = 10) -> dict:
        """The lead's poll: sessions whose state changed since their words
        were made (the last week), newest first."""
        now = datetime.now(timezone.utc)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            rows = conn.execute(attention.DUE_SQL, (tenant.id, now - timedelta(days=7), limit)).fetchall()
        return {"schema": SCHEMA, "sessions": [attention.due_item(row) for row in rows]}

    def purpose_words(self, tenant: Tenant, data: dict) -> tuple:
        """The lead's words for one session's purpose line: taken only for
        the state they were made for, the stage capped by the facts."""
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            status, body = attention.take_words(conn, tenant.id, data, now, Jsonb)
        if status == 404:
            return NOT_FOUND
        if status != 200:
            return status, {**error(body["code"] if body["code"] != "stale" else "conflict", "the words are not for this session as it is now"),
                            **({"state_seq": body["state_seq"]} if "state_seq" in body else {})}
        return 200, {"schema": SCHEMA, **body}

    def own_session(self, tenant: Tenant, sub: str, session_id: str) -> bool:
        """Did this account register, or open from a device, this session?"""
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT s.opened_by, r.registered_by FROM session s LEFT JOIN registration r ON r.tenant_id = s.tenant_id "
                               "AND r.session_id = s.id WHERE s.tenant_id = %s AND s.id = %s", (tenant.id, session_id)).fetchone()
        return row is not None and sub in (row[0], row[1])

    def ping(self) -> int | None:
        """The schema version, if the database answers."""
        try:
            with self.pool.connection() as conn, conn.transaction():
                row = conn.execute("SELECT max(version) FROM schema_migrations").fetchone()
            return row[0]
        except Exception:  # noqa: BLE001
            return None


# ------------------------------------------------------------------ notices
#
# What a person's devices are told (docs/sessions.md, "Notices"). Built by
# the store's notifier thread from the log, each person's read place,
# presence and preferences. The lock screen only ever says LOCK_TEXT; the
# `because` line is one of the fixed templates below, with the store's own
# words for the category and the cost, never the ghost's text.

CATEGORY_WORDS = {"direction": "a direction", "clarify": "a question", "priority": "a priority", "design": "a design call", "money": "money",
                  "arming": "arming", "funds": "funds", "legal": "legal terms", "secret": "a secret", "send_as_person": "sending in your name"}
DEFAULT_PREFS = {"quiet": None, "lock_screen": "count", "completions": "notify", "critical_through_quiet": False, "digest_at": None, "outbound": None}
# When the digest comes, by default, in the person's (else the company's) time zone.
DIGEST_AT = "08:00"
_HHMM_RE = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")


def _jsonb(value):
    from psycopg.types.json import Jsonb

    return Jsonb(value) if value is not None else None


def check_prefs(value) -> dict:
    """One tenant's preferences as a person sends them: Invalid otherwise."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    if not isinstance(value, dict) or set(value) - set(DEFAULT_PREFS):
        raise Invalid("prefs_not_valid")
    out = dict(DEFAULT_PREFS)
    quiet = value.get("quiet")
    if quiet is not None:
        if (not isinstance(quiet, dict) or set(quiet) != {"from", "to", "tz"} or not all(isinstance(quiet[k], str) for k in quiet)
                or not _HHMM_RE.fullmatch(quiet["from"]) or not _HHMM_RE.fullmatch(quiet["to"]) or quiet["from"] == quiet["to"]
                or not re.fullmatch(r"[A-Za-z0-9_+./-]{1,64}", quiet["tz"])):
            raise Invalid("prefs_quiet_not_valid")
        try:
            ZoneInfo(quiet["tz"])
        except (ZoneInfoNotFoundError, ValueError):
            raise Invalid("prefs_tz_not_known") from None
        out["quiet"] = {"from": quiet["from"], "to": quiet["to"], "tz": quiet["tz"]}
    if value.get("lock_screen", "count") != "count":
        raise Invalid("prefs_lock_screen_not_valid")
    if value.get("completions", "notify") not in ("notify", "digest", "off"):
        raise Invalid("prefs_completions_not_valid")
    out["completions"] = value.get("completions", "notify")
    if not isinstance(value.get("critical_through_quiet", False), bool):
        raise Invalid("prefs_critical_not_valid")
    out["critical_through_quiet"] = value.get("critical_through_quiet", False)
    digest_at = value.get("digest_at")
    if digest_at is not None and (not isinstance(digest_at, str) or not _HHMM_RE.fullmatch(digest_at)):
        raise Invalid("prefs_digest_at_not_valid")
    out["digest_at"] = digest_at
    # Out to the company's Slack or Discord (outbound.py): off unless set.
    try:
        out["outbound"] = outbound.check(value.get("outbound"))
    except outbound.Invalid:
        raise Invalid("prefs_outbound_not_valid") from None
    return out


def load_prefs(conn, tenant: Tenant, sub: str) -> dict:
    row = conn.execute("SELECT quiet, lock_screen, completions, critical_through_quiet, digest_at, outbound FROM notify_pref WHERE tenant_id = %s AND sub = %s",
                       (tenant.id, sub)).fetchone()
    if row is None:
        return dict(DEFAULT_PREFS)
    return {"quiet": row[0], "lock_screen": row[1], "completions": row[2], "critical_through_quiet": row[3], "digest_at": row[4], "outbound": row[5]}


def _zone(prefs: dict):
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        return ZoneInfo(((prefs or {}).get("quiet") or {}).get("tz") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def _next_local(now: datetime, zone, hhmm: str) -> datetime:
    """The next moment after `now` when the clock in `zone` reads `hhmm`."""
    hour, minute = int(hhmm[:2]), int(hhmm[3:])
    local = now.astimezone(zone)
    for days in range(0, 3):
        day = local.date() + timedelta(days=days)
        candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
        if candidate > now:
            return candidate.astimezone(timezone.utc)
    return now + timedelta(days=1)


def quiet_until(prefs: dict, now: datetime) -> datetime | None:
    """When the person's quiet hours end, if `now` is inside them."""
    quiet = (prefs or {}).get("quiet")
    if not quiet:
        return None
    zone = _zone(prefs)
    local = now.astimezone(zone).strftime("%H:%M")
    start, end = quiet["from"], quiet["to"]
    inside = (start <= local < end) if start < end else (local >= start or local < end)
    return _next_local(now, zone, end) if inside else None


# What a tag was on, in the line a person reads.
TAG_WORDS = {"ticket": "a ticket", "page": "a page", "call": "a call's outcome", "research": "research results", "goal": "a goal",
             "next_step": "a next step", "session": "a piece of work"}


# The routes whose answers name the company's people (docs/sessions.md,
# "People"): a person there is their handle within the company, never their
# account id, whatever the route's own code put in.
NO_ACCOUNT_ROUTES = ("pages", "page-groups", "page-shares", "lines", "people", "notify")


def no_account_ids(answer, parts: list, config, store):
    """An answer of /v1/t/{slug}/{pages|page-groups|page-shares|lines|people}
    with every account id of the company's people put as their handle: a
    `{"kind": "person", "id": <account>}` becomes `{"kind": "person",
    "person_id": <handle>, "name": <their name>}`, and any other value that
    is an account id becomes its handle."""
    if not (isinstance(answer, tuple) and len(answer) == 2 and isinstance(answer[1], (dict, list)) and len(parts) >= 4 and parts[2] == "t"
            and parts[4:5] and parts[4] in NO_ACCOUNT_ROUTES):
        return answer
    tenant = config.tenants.get(parts[3])
    if tenant is None:
        return answer
    subs = {sub for sub, _role in tenant.members}

    def walk(value):
        if isinstance(value, dict):
            if value.get("kind") == "person" and value.get("id") in subs:
                rest = {k: walk(v) for k, v in value.items() if k != "id"}
                return {**rest, "person_id": person_ref(tenant.id, value["id"]), "name": store.person_name(tenant, value["id"])}
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, str) and value in subs:
            return person_ref(tenant.id, value)
        return value

    return answer[0], walk(answer[1])


# Shapes an id takes: a handle (`prs_...`), a UUID, a long run of digits or
# hex, or one unbroken token mixing letters and digits (an account's `sub`).
_ID_SHAPE_RE = re.compile(r"[a-z]{2,8}_[0-9a-z]{6,}|[0-9a-fA-F-]{16,}|[0-9]{6,}|(?=[^ ]*[0-9])(?=[^ ]*[A-Za-z])[A-Za-z0-9_.:|-]{12,}", re.I)


def plain_name(name, sub: str = "") -> bool:
    """A display name a surface may show: never an email, the person's own
    account id, or anything shaped like an id."""
    return (isinstance(name, str) and bool(name.strip()) and len(name) <= 80 and "@" not in name and name != sub and not _ID_SHAPE_RE.fullmatch(name.strip()))


def person_ref(tenant_id: str, sub: str) -> str:
    """A person's handle within one company: stable, never their account id,
    and different in every company (docs/sessions.md, "People")."""
    digest = int.from_bytes(hashlib.sha256(f"prs.v1|{tenant_id}|{sub}".encode("utf-8")).digest(), "big") >> (256 - 130)
    alphabet = "0123456789abcdefghjkmnpqrstvwxyz"
    return "prs_" + "".join(alphabet[(digest >> (5 * (25 - i))) & 31] for i in range(26))


def because_line(kind: str, prefs: dict, **facts) -> str:
    """The fixed templates (at most 160 characters)."""
    if kind in ("request", "request_changed"):
        cost = facts.get("cost") or {}
        money = ""
        if isinstance(cost.get("amount_minor"), int) and isinstance(cost.get("currency"), str):
            amount = cost["amount_minor"] / 100
            money = f", ${amount:,.2f}" if cost["currency"].upper() == "USD" else f", {amount:,.2f} {cost['currency'].upper()[:3]}"
        expires = facts["expires_at"].astimezone(_zone(prefs))
        verb = "needs you" if kind == "request" else "changed"
        return f"{facts['short_id']} {verb}: {CATEGORY_WORDS.get(facts['category'], 'a question')}{money} · expires {expires.strftime('%H:%M %Z')}"[:160]
    if kind == "result":
        return f"{facts['short_session']} finished: {facts['how']}"[:160]
    if kind == "tag":
        return (f"{facts['tagger']} tagged you on {facts['on']}" + (f": {facts['ref']}" if facts.get("ref") else ""))[:160]
    if kind == "lead_decided":
        return f"The lead answered {facts['short_id']} for you; you can undo it from its card"[:160]
    times = facts.get("times") or 1
    return (f"{facts['short_session']} needs you: stuck" + (f" · happened {times} times" if times > 1 else ""))[:160]


_CHANNEL_RE = outbound.CHANNEL_RE


def company_channels(conn, tenant: Tenant, now: datetime) -> list:
    """The company's own channels the broker holds an address for, as it said
    with a take within outbound.HELD_SECONDS: where must-see messages go."""
    return [r[0] for r in conn.execute("SELECT connection FROM notify_channel WHERE tenant_id = %s AND company AND held AND seen_at > %s "
                                       "ORDER BY connection", (tenant.id, now - timedelta(seconds=outbound.HELD_SECONDS))).fetchall()]


def company_kinds(conn, tenant: Tenant) -> dict:
    """Each must-see kind: on (the default, with no change on the record) or
    off, with who changed it last and when."""
    out = {kind: {"kind": kind, "on": True, "changed_by": None, "changed_at": None} for kind in outbound.MUST_SEE}
    for kind, state, by, at in conn.execute("SELECT DISTINCT ON (kind) kind, state, by_sub, at FROM notify_company_kind WHERE tenant_id = %s "
                                            "ORDER BY kind, change_id DESC", (tenant.id,)).fetchall():
        out[kind] = {"kind": kind, "on": state == "on", "changed_by": by, "changed_at": iso(at)}
    return out


def check_channel_list(value: str | None) -> list | None:
    """A take's `company=` or `held=`: channel names, comma separated, at
    most 4; [] for none; None when malformed."""
    if value is None or value == "":
        return []
    names = value.split(",")
    if len(names) > 4 or len(set(names)) != len(names) or not all(_CHANNEL_RE.fullmatch(n) for n in names):
        return None
    return names


def check_channels(value) -> dict | None:
    """A result's `channels` ({connection: {"ok": bool, "why": reason or
    null}}, at most 8), {} when absent, None when malformed."""
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 8:
        return None
    out = {}
    for name, outcome in value.items():
        if (not isinstance(name, str) or not _CHANNEL_RE.fullmatch(name) or not isinstance(outcome, dict) or set(outcome) - {"ok", "why"}
                or not isinstance(outcome.get("ok"), bool)
                or (outcome.get("why") is not None and not (isinstance(outcome["why"], str) and re.fullmatch(r"[a-z0-9_]{1,40}", outcome["why"])))):
            return None
        out[name] = {"ok": outcome["ok"], "why": None if outcome["ok"] else (outcome.get("why") or "failed")}
    return out


def outside_on(error: str | None) -> list:
    """The channels a message failed on, from the broker's error
    (http_500:slack:discord): ["Slack", "Discord"]; [] when it does not say."""
    names = {"slack": "Slack", "discord": "Discord"}
    return [names[p] for p in (error or "").split(":")[1:] if p in names]


def outside_words(on: list) -> str:
    return " and ".join(on) if on else "Slack or Discord"


def insert_notice(conn, tenant: Tenant, sub: str, collapse_key: str, session_id, request_id, action: str, priority: str, deliver: str, hold_until,
                  because: str, open_path: str, source_seq: int, outside: dict | None = None) -> None:
    conn.execute("INSERT INTO notice (tenant_id, sub, collapse_key, session_id, request_id, action, priority, deliver, hold_until, because, open_path, "
                 "lock_text, source_seq, outside) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (tenant.id, sub, collapse_key, session_id, request_id, action, priority, deliver, hold_until, because[:160], open_path, LOCK_TEXT,
                  source_seq, _jsonb(outside) if outside is not None else None))
    # Wakes a long poll of the notices on commit (the Notifier), instead of
    # it reading the table every second.
    conn.execute("SELECT pg_notify('ses_notices', %s)", (f"{tenant.id}:{Notifier.ANY}",))


def notices_live(conn, tenant: Tenant, sub: str | None = None, collapse_key: str | None = None) -> list:
    """The latest notice of each (person, collapse key) whose last word is
    not a retraction."""
    where, values = ["tenant_id = %s"], [tenant.id]
    if sub is not None:
        where.append("sub = %s")
        values.append(sub)
    if collapse_key is not None:
        where.append("collapse_key = %s")
        values.append(collapse_key)
    rows = conn.execute(f"SELECT DISTINCT ON (sub, collapse_key) sub, collapse_key, action, priority, source_seq, because, open_path, session_id, request_id, "
                        f"deliver FROM notice WHERE {' AND '.join(where)} ORDER BY sub, collapse_key, notice_seq DESC", values).fetchall()
    return [{"sub": r[0], "collapse_key": r[1], "action": r[2], "priority": r[3], "source_seq": r[4], "because": r[5], "open": r[6], "session_id": r[7],
             "request_id": r[8], "deliver": r[9]} for r in rows if r[2] != "retract"]


class NoticeMaker:
    """The notifier thread: reads each tenant's log from where it left off
    and writes the notices it calls for. Woken after every write; looks
    anyway every few seconds."""

    TYPES = ("request.opened", "request.revised", "request.answered", "request.expired", "request.withdrawn", "pr.merged", "pr.closed", "state.changed",
             keeping.TYPE, "tag.made",
             # The company's must-see notices (outbound.MUST_SEE): the accounts' usage and the broker's Connections list.
             sources.USAGE_TYPE, "connections.synced",
             # A day's allowance the system reached (the related change): an alert on the company's channel.
             keeping.NOTICE,
             # The event bus's money alerts and the alerts nothing handled in time (docs/events.md): must-see.
             sources.ACTED_TYPE)

    def __init__(self, config: Config, pool: Pool, log=log_line, clock=lambda: datetime.now(timezone.utc)):
        self.config, self.pool, self.log, self.clock = config, pool, log, clock
        # When each company's kept-only-so-long digests were last purged (`purge`).
        self.purged: dict = {}
        self.poked = threading.Event()
        self.stop = threading.Event()

    def poke(self, _tenant_id: str = "") -> None:
        self.poked.set()

    def run(self) -> None:
        while not self.stop.is_set():
            self.poked.clear()
            for tenant in self.config.tenants.values():
                try:
                    self.process(tenant)
                    self.outbox(tenant)
                    self.digests(tenant)
                    self.purge(tenant)
                except Exception as error:  # noqa: BLE001  (one tenant's trouble never stops the others)
                    self.log(event="notices", result="failed", tenant=tenant.slug, reason=type(error).__name__)
            self.poked.wait(NOTICE_POLL_SECONDS)

    # -- out to Slack or Discord (outbound.py) --------------------------------------

    def outbox(self, tenant: Tenant) -> int:
        """The new notices of the kinds each founder chose, into the outbox:
        at once (a burst folded into one message), or at the top of the
        hour; a held notice (quiet hours, the digest) only when its hold
        ends. Returns how many items it queued."""
        now = self.clock()
        queued = 0
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT last_notice_seq FROM notify_out_cursor WHERE tenant_id = %s FOR UPDATE", (tenant.id,)).fetchone()
            if row is None:
                # A company starts from now: nothing that happened before goes out.
                start = conn.execute("SELECT coalesce(max(notice_seq), 0) FROM notice WHERE tenant_id = %s", (tenant.id,)).fetchone()[0]
                conn.execute("INSERT INTO notify_out_cursor (tenant_id, last_notice_seq) VALUES (%s, %s) ON CONFLICT DO NOTHING", (tenant.id, start))
                return 0
            rows = conn.execute("SELECT notice_seq, sub, action, priority, deliver, hold_until, because, open_path, request_id, outside FROM notice "
                                "WHERE tenant_id = %s AND notice_seq > %s ORDER BY notice_seq LIMIT 500", (tenant.id, row[0])).fetchall()
            prefs: dict = {}
            for seq, sub, action, priority, deliver, hold_until, because, open_path, request_id, outside in rows:
                # A held notice goes out when the clock releases it: the release
                # is a notice of its own (`update`), so the held one is never
                # also sent (found in the lab on 2026-12-01: a tag held by quiet
                # hours went out twice in one message). One retracted or
                # replaced while held is never released, so never sent.
                # And a card's own word on what became of its message outside
                # (`outside`) is never itself sent outside.
                if action == "retract" or deliver == "held" or outside is not None:
                    continue
                if sub not in prefs:
                    prefs[sub] = load_prefs(conn, tenant, sub).get("outbound")
                chosen = prefs[sub]
                if not chosen or chosen["cadence"] == "digest":
                    continue
                reserved = False
                if priority == "request" and request_id:
                    category = conn.execute("SELECT category FROM request WHERE tenant_id = %s AND id = %s", (tenant.id, request_id)).fetchone()
                    reserved = bool(category) and category[0] in RESERVED
                kind = outbound.kind_of(priority, reserved)
                if kind is None or kind not in chosen["what"]:
                    continue
                base = now
                one = outbound.item(kind, because, open_path)
                when = outbound.due(chosen["cadence"], base)
                open_row = conn.execute("SELECT out_id FROM notify_out WHERE tenant_id = %s AND sub = %s AND state = 'queued' AND kind = %s AND slot IS NULL "
                                        "AND due_at >= %s AND due_at <= %s ORDER BY due_at LIMIT 1 FOR UPDATE",
                                        (tenant.id, sub, chosen["cadence"], base, when)).fetchone()
                if open_row is not None:
                    conn.execute("UPDATE notify_out SET items = items || %s WHERE tenant_id = %s AND out_id = %s", (_jsonb([one]), tenant.id, open_row[0]))
                else:
                    conn.execute("INSERT INTO notify_out (tenant_id, sub, kind, due_at, items) VALUES (%s, %s, %s, %s, %s)",
                                 (tenant.id, sub, chosen["cadence"], when, _jsonb([one])))
                queued += 1
            if rows:
                conn.execute("UPDATE notify_out_cursor SET last_notice_seq = %s WHERE tenant_id = %s", (rows[-1][0], tenant.id))
        return queued

    PURGE_EVERY = timedelta(hours=1)

    def purge(self, tenant: Tenant) -> int:
        """The digests of jobs that keep them only so long, past their
        `keep_until` (docs/schedules.md, "Kept only so long"), removed at most
        once an hour per company, through the owner's function
        (migrations/047): the request role itself never deletes. The log has
        the count, never a word of them."""
        now = self.clock()
        last = self.purged.get(tenant.id)
        if last is not None and now - last < self.PURGE_EVERY:
            return 0
        self.purged[tenant.id] = now
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            gone = conn.execute("SELECT purge_schedule_digests(%s, %s)", (tenant.id, now)).fetchone()[0]
        if gone:
            self.log(event="schedule_digests", result="removed", tenant=tenant.slug, count=gone)
        return gone

    def digests(self, tenant: Tenant) -> int:
        """The morning and evening digests (outbound.DIGEST_TIMES, in each
        founder's own time zone): what waits on them now, as the store's
        lines and links. One per founder per slot; none when nothing waits."""
        now = self.clock()
        made = 0
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT last_digest_at FROM notify_out_cursor WHERE tenant_id = %s FOR UPDATE", (tenant.id,)).fetchone()
            if row is None:
                return 0
            for sub, role in tenant.members:
                if role not in ("owner", "member"):
                    continue
                prefs = load_prefs(conn, tenant, sub)
                chosen = prefs.get("outbound")
                if not chosen or "digest" not in chosen["what"]:
                    continue
                for slot in outbound.digest_slots(now, self._digest_zone(conn, tenant, prefs), row[0]):
                    live = [n for n in notices_live(conn, tenant, sub) if n["priority"] != "digest" or n["deliver"] != "held"]
                    if not live:
                        continue
                    items = [outbound.item("needs_you" if n["priority"] not in ("tag", "lead_decided") else ("tags" if n["priority"] == "tag" else "lead_decided"),
                                           n["because"], n["open"]) for n in live]
                    made += conn.execute("INSERT INTO notify_out (tenant_id, sub, kind, due_at, items, slot) VALUES (%s, %s, 'digest', %s, %s, %s) "
                                         "ON CONFLICT (tenant_id, sub, slot) DO NOTHING", (tenant.id, sub, slot, _jsonb(items), slot)).rowcount
            conn.execute("UPDATE notify_out_cursor SET last_digest_at = %s WHERE tenant_id = %s", (now, tenant.id))
        return made

    def process(self, tenant: Tenant) -> int:
        """One pass over a tenant's new events. Returns how many it read."""
        now = self.clock()
        with self.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            row = conn.execute("SELECT last_tenant_seq FROM notice_cursor WHERE tenant_id = %s FOR UPDATE", (tenant.id,)).fetchone()
            if row is None:
                start = conn.execute("SELECT last_tenant_seq FROM tenant WHERE id = %s", (tenant.id,)).fetchone()
                conn.execute("INSERT INTO notice_cursor (tenant_id, last_tenant_seq) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                             (tenant.id, start[0] if start else 0))
                return 0
            events = conn.execute("SELECT tenant_seq, seq, type, session_id, payload, actor FROM event WHERE tenant_id = %s AND tenant_seq > %s "
                                  "ORDER BY tenant_seq LIMIT 500", (tenant.id, row[0])).fetchall()
            for tenant_seq, seq, kind, session_id, payload, actor in events:
                if kind in self.TYPES:
                    self._one(conn, tenant, now, tenant_seq, seq, kind, session_id, payload or {}, actor or {})
            if events:
                conn.execute("UPDATE notice_cursor SET last_tenant_seq = %s WHERE tenant_id = %s", (events[-1][0], tenant.id))
        return len(events)

    def _deliver(self, conn, tenant: Tenant, sub: str, priority: str, now: datetime) -> tuple:
        """(deliver, hold_until) for one person now: held in quiet hours (a
        request too, unless they asked for critical ones through quiet
        hours), a card while they look at a screen, else a banner."""
        prefs = load_prefs(conn, tenant, sub)
        until = quiet_until(prefs, now)
        if until is not None and not (priority == "request" and prefs.get("critical_through_quiet")):
            return "held", until, prefs
        active = conn.execute("SELECT 1 FROM presence WHERE tenant_id = %s AND sub = %s AND active_until > %s LIMIT 1", (tenant.id, sub, now)).fetchone()
        return ("card" if active else "banner"), None, prefs

    def _seen(self, conn, tenant: Tenant, sub: str, session_id: str) -> int:
        row = conn.execute("SELECT seen_seq FROM reader_cursor WHERE tenant_id = %s AND sub = %s AND session_id = %s", (tenant.id, sub, session_id)).fetchone()
        return row[0] if row else 0

    def _one(self, conn, tenant: Tenant, now: datetime, tenant_seq: int, seq: int, kind: str, session_id: str, payload: dict, actor: dict | None = None) -> None:
        """One event's notices (docs/sessions.md, "Notices"). One live card
        per session for each person: a newer state of the session replaces
        the older card in place (`update`), never a second card. Only a
        question, a failure that needs a person and a finished session make
        one; a result that needs no answer waits for the digest. A reserved
        request (money, secrets, legal terms, sending in his name) keeps a
        card of its own and is never quieted by any of this."""
        session_key = f"{tenant.slug}/{session_id}"
        # An owners-only job's session tells owners alone (docs/schedules.md, "Owners only").
        owners_only = (conn.execute("SELECT audience FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
                       or ("members",))[0] == "owners"
        if kind == "tag.made":
            self._tag(conn, tenant, now, tenant_seq, session_id, payload, actor or {}, owners_only)
            return
        if kind == sources.USAGE_TYPE:
            self._money_accounts(conn, tenant, now, seq, session_id, payload)
            return
        if kind == "connections.synced":
            self._connections_changed(conn, tenant, now, seq, session_id, payload)
            return
        if kind == sources.ACTED_TYPE:
            # The event bus (docs/events.md): a money alert, never acted on, and
            # an alert nothing handled in time reach the founders' channel, once each.
            line = outbound.event_money(payload) if payload.get("act") == "money" else \
                outbound.event_unhandled(payload) if payload.get("act") == "escalated" else None
            if line:
                which = "money" if payload.get("act") == "money" else "alert"
                self._must_see(conn, tenant, now, which, outbound.item(which, line, f"/c/{tenant.slug}/s/{session_id}",
                                                                       key=f"{which}:event:{payload.get('source')}:{payload.get('delivery')}"),
                               now + timedelta(seconds=outbound.FOLD_SECONDS))
            return
        if kind == keeping.NOTICE:
            # A day's allowance reached (the related change): the founders' channel hears it, once a kind a day.
            self._must_see(conn, tenant, now, "alert", outbound.item("alert", str(payload.get("line") or "")[:160], f"/c/{tenant.slug}/s/{session_id}",
                                                                     key=f"alert:{payload.get('kind')}:{payload.get('date')}"), now)
            return
        if kind == "request.answered" and payload.get("via") == "lead":
            self._lead_decided(conn, tenant, tenant_seq, session_id, payload)
        if kind.startswith("request."):
            request_id = payload.get("request_id")
            row = conn.execute("SELECT short_id, category, cost, expires_at, eligible, state FROM request WHERE tenant_id = %s AND id = %s",
                               (tenant.id, request_id)).fetchone()
            own_key = f"{tenant.slug}/{session_id}/{request_id}"
            key = own_key if row is not None and row[1] in RESERVED else session_key
            if kind in ("request.answered", "request.expired", "request.withdrawn"):
                # An answer (or the end of the request) retracts its card for
                # everyone; a card a newer state of the session replaced stays.
                for where in dict.fromkeys((key, own_key)):
                    for live in notices_live(conn, tenant, collapse_key=where):
                        if live["request_id"] == request_id:
                            insert_notice(conn, tenant, live["sub"], where, session_id, request_id, "retract", "request", "banner", None, live["because"],
                                          live["open"], tenant_seq)
                return
            if row is None or row[5] != "open":
                return
            live = {n["sub"]: n for n in notices_live(conn, tenant, collapse_key=key)}
            route = f"/c/{tenant.slug}/s/{session_id}/request/{request_id}"
            for sub, role in tenant.members:
                if not Store.eligible_me(row[4], sub, role) or (owners_only and role != "owner"):
                    if sub in live and live[sub]["request_id"] == request_id:
                        # Every notice carries its route and its words, a
                        # retraction too (the client finds what it withdraws).
                        insert_notice(conn, tenant, sub, key, session_id, request_id, "retract", "request", "banner", None, live[sub]["because"],
                                      route, tenant_seq)
                    continue
                if self._seen(conn, tenant, sub, session_id) >= seq:
                    continue
                deliver, hold, prefs = self._deliver(conn, tenant, sub, "request", now)
                again = sub in live and live[sub]["request_id"] == request_id
                because = because_line("request_changed" if again else "request", prefs, short_id=f"Q-{row[0]}", category=row[1], cost=row[2],
                                       expires_at=row[3])
                insert_notice(conn, tenant, sub, key, session_id, request_id, "update" if sub in live else "show", "request", deliver, hold, because,
                              route, tenant_seq)
            return
        session = conn.execute("SELECT s.short_id, w.origin FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                               "WHERE s.tenant_id = %s AND s.id = %s", (tenant.id, session_id)).fetchone()
        if session is None:
            return
        route = f"/c/{tenant.slug}/s/{session_id}"
        if kind == keeping.TYPE:
            self._keeper_digest(conn, tenant, now, seq, session_id, payload, route)
            return
        if kind in ("pr.merged", "pr.closed"):
            self._retract_failure(conn, tenant, session_id, seq)
            self._drop_stuck(conn, tenant, route)
            # A finished session someone asked for (their own issue, or the
            # lead's intake of their words): it needs no answer, so it waits
            # for the digest, never a banner of its own.
            if session[1] not in ("owner", "lead"):
                return
            for sub, role in tenant.members:
                if role != "owner" or self._seen(conn, tenant, sub, session_id) >= seq:
                    continue
                prefs = load_prefs(conn, tenant, sub)
                if prefs.get("completions") == "off":
                    continue
                hold = _next_local(now, self._digest_zone(conn, tenant, prefs), prefs.get("digest_at") or DIGEST_AT)
                because = because_line("result", prefs, short_session=f"GS-{session[0]}", how="merged" if kind == "pr.merged" else "closed")
                live = notices_live(conn, tenant, sub, session_key)
                insert_notice(conn, tenant, sub, session_key, session_id, None, "update" if live else "show", "digest", "held", hold, because, route, seq)
            return
        if kind != "state.changed":
            return
        stopped = attention.asks_a_person(payload) and not attention.waits_on_own_child(conn, tenant.id, session_id)
        if stopped and not owners_only:
            # The company's channel hears of it too (`stuck`), the owner's
            # stop and the coordinator's alike, once nothing else moved it.
            self._stuck(conn, tenant, now, seq, session_id, payload, session[0], route)
        elif not stopped:
            self._drop_stuck(conn, tenant, route)
        if not stopped or payload.get("owner_level") is False:
            # Started, queued, working, waiting for the reviewer or its own
            # child, or the coordinator's: nobody is told. A card that asked
            # before is taken back, since it asks nothing now.
            self._retract_failure(conn, tenant, session_id, seq)
            return
        times = attention.times_seen(conn, tenant.id, session_id, seq, attention.fingerprint(payload))
        for sub, role in tenant.members:
            if role != "owner" or self._seen(conn, tenant, sub, session_id) >= seq:
                continue
            if times > 1:
                # The same failure again: the one card says how many times,
                # quietly; it notified the first time.
                deliver, hold, prefs = "card", None, load_prefs(conn, tenant, sub)
            else:
                deliver, hold, prefs = self._deliver(conn, tenant, sub, "failure", now)
            because = because_line("failure", prefs, short_session=f"GS-{session[0]}", times=times)
            live = notices_live(conn, tenant, sub, session_key)
            insert_notice(conn, tenant, sub, session_key, session_id, None, "update" if live else "show", "failure", deliver, hold, because, route, seq)

    def _tag(self, conn, tenant: Tenant, now: datetime, tenant_seq: int, session_id: str, payload: dict, actor: dict, owners_only: bool = False) -> None:
        """An agent tagged a person (`tag.made`): a card for each person it
        names (a member's sub or one of their tracker names, or every owner),
        in the store's own words: who tagged them, on what kind of thing,
        and its reference. Never the tagger's `why` or the thing's title:
        those open in the app (outbound.py sends these lines out)."""
        whom, on = payload.get("whom") or {}, payload.get("on") or {}
        if whom.get("kind") not in ("person", "owners"):
            return
        names = {sub: {n.lower() for n in tenant.names_of(sub)} for sub, _role in tenant.members}
        wanted = str(whom.get("id") or "")
        targets = [sub for sub, role in tenant.members if role in (("owner",) if owners_only else ("owner", "member"))
                   and ((whom["kind"] == "owners" and role == "owner") or (whom["kind"] == "person" and (sub == wanted or wanted.lower() in names[sub])))]
        if not targets:
            return
        session = conn.execute("SELECT short_id, ghost->>'id' FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
        ref = on.get("ref") if isinstance(on.get("ref"), str) and _TAG_REF_RE.fullmatch(on["ref"]) else (f"GS-{session[0]}" if session else "")
        # The ghost's name: the session's ghost (a run's actor is its run), else the actor's id when it is a roster id.
        who = (session[1] if session and session[1] else "") if actor.get("kind") == "ghost" else ""
        who = who or str(actor.get("id") or "")
        if actor.get("kind") == "ghost" and re.fullmatch(r"[a-z0-9_]{1,40}", who):
            tagger = who.upper().replace("_", " ")
        else:
            tagger = {"lead": "The lead", "vector": "VECTOR"}.get(str(actor.get("kind")), "An agent")
        route = f"/c/{tenant.slug}/s/{session_id}"
        for sub in targets:
            deliver, hold, prefs = self._deliver(conn, tenant, sub, "tag", now)
            because = because_line("tag", prefs, tagger=tagger, on=TAG_WORDS.get(on.get("kind"), "something"), ref=ref)
            insert_notice(conn, tenant, sub, f"{tenant.slug}/{session_id}/tag/{tenant_seq}", session_id, None, "show", "tag", deliver, hold, because,
                          route, tenant_seq)

    def _lead_decided(self, conn, tenant: Tenant, tenant_seq: int, session_id: str, payload: dict) -> None:
        """The lead answered a card for its owners (docs/sessions.md,
        "Learning"): each owner hears it once, with the way to undo it (the
        card's own route, where the override is)."""
        row = conn.execute("SELECT short_id FROM request WHERE tenant_id = %s AND id = %s", (tenant.id, payload.get("request_id"))).fetchone()
        if row is None:
            return
        route = f"/c/{tenant.slug}/s/{session_id}/request/{payload.get('request_id')}"
        for sub, role in tenant.members:
            if role != "owner":
                continue
            prefs = load_prefs(conn, tenant, sub)
            because = because_line("lead_decided", prefs, short_id=f"Q-{row[0]}")
            insert_notice(conn, tenant, sub, f"{tenant.slug}/{session_id}/lead/{payload.get('request_id')}", session_id, payload.get("request_id"),
                          "show", "lead_decided", "card", None, because, route, tenant_seq)

    def _keeper_digest(self, conn, tenant: Tenant, now: datetime, seq: int, session_id: str, payload: dict, route: str) -> None:
        """One digest line a day for each owner (docs/sessions.md, "The card
        keeper"): "N cards cleared for you: ...", the cards the keeper
        settled or handed on since the last digest. Held for the digest
        time, one card per day that each newer verdict updates in place;
        never a banner of its own."""
        if payload.get("verdict") not in ("done", "agent"):
            return
        for sub, role in tenant.members:
            if role != "owner":
                continue
            prefs = load_prefs(conn, tenant, sub)
            if prefs.get("completions") == "off":
                continue
            hold = _next_local(now, self._digest_zone(conn, tenant, prefs), prefs.get("digest_at") or DIGEST_AT)
            because = keeping.digest_line(keeping.cleared(conn, tenant.id, hold - timedelta(days=1), hold))
            if not because:
                continue
            key = f"{tenant.slug}/keeper/{hold.date().isoformat()}"
            live = notices_live(conn, tenant, sub, key)
            insert_notice(conn, tenant, sub, key, session_id, None, "update" if live else "show", "digest", "held", hold, because, route, seq)

    def _retract_failure(self, conn, tenant: Tenant, session_id: str, seq: int) -> None:
        """The session moved on: its failure card, if one is live, goes. A
        question's card stays until it is answered."""
        for live in notices_live(conn, tenant, collapse_key=f"{tenant.slug}/{session_id}"):
            if live["priority"] == "failure":
                insert_notice(conn, tenant, live["sub"], live["collapse_key"], session_id, None, "retract", "failure", "banner", None, live["because"],
                              live["open"], seq)

    # -- the company's must-see notices (outbound.MUST_SEE) -------------------------

    def _must_see(self, conn, tenant: Tenant, now: datetime, kind: str, one: dict, due: datetime) -> bool:
        """One must-see item into the company's outbox (a row with no
        founder): only while the company has a channel connected and the
        kind is on (no owner turned it off); told once (its key); folded with
        what else goes within FOLD_SECONDS of it. True when queued."""
        if not company_channels(conn, tenant, now) or not company_kinds(conn, tenant)[kind]["on"]:
            return False
        key = one.get("key")
        if key and conn.execute("SELECT 1 FROM notify_out WHERE tenant_id = %s AND sub IS NULL AND kind = 'must_see' AND state <> 'dropped' "
                                "AND items @> %s LIMIT 1", (tenant.id, _jsonb([{"key": key}]))).fetchone():
            return False
        open_row = conn.execute("SELECT out_id FROM notify_out WHERE tenant_id = %s AND sub IS NULL AND kind = 'must_see' AND state = 'queued' "
                                "AND due_at BETWEEN %s AND %s ORDER BY due_at LIMIT 1 FOR UPDATE",
                                (tenant.id, due - timedelta(seconds=outbound.FOLD_SECONDS), due)).fetchone()
        if open_row is not None:
            conn.execute("UPDATE notify_out SET items = items || %s WHERE tenant_id = %s AND out_id = %s", (_jsonb([one]), tenant.id, open_row[0]))
        else:
            conn.execute("INSERT INTO notify_out (tenant_id, sub, kind, due_at, items) VALUES (%s, NULL, 'must_see', %s, %s)", (tenant.id, due, _jsonb([one])))
        self.log(event="must_see", decision="queued", tenant=tenant.slug, kind=kind)
        return True

    @staticmethod
    def _drop_stuck(conn, tenant: Tenant, route: str) -> None:
        """The work moved on before its stuck item went out: the item comes
        out of its message, and a message left with nothing is dropped."""
        for out_id, items in conn.execute("SELECT out_id, items FROM notify_out WHERE tenant_id = %s AND sub IS NULL AND kind = 'must_see' "
                                          "AND state = 'queued' AND items @> %s FOR UPDATE",
                                          (tenant.id, _jsonb([{"kind": "stuck", "open": route}]))).fetchall():
            kept = [i for i in items or [] if not (i.get("kind") == "stuck" and i.get("open") == route)]
            conn.execute("UPDATE notify_out SET items = %s, state = %s WHERE tenant_id = %s AND out_id = %s",
                         (_jsonb(kept), "queued" if kept else "dropped", tenant.id, out_id))

    def _stuck(self, conn, tenant: Tenant, now: datetime, seq: int, session_id: str, payload: dict, short: int, route: str) -> None:
        """Work that stopped for a person (the owner's or the coordinator's)
        after the engine's own retries: to the company's channel once nothing
        else, the lead included, moved it in STUCK_GRACE_MINUTES (anything
        that moves it takes the item out, `_drop_stuck`). What was tried, in
        fixed words from counts: the engine's tries, the lead's part, the rule
        that made it a person's. Told once per session and reason."""
        reason = attention.fingerprint(payload)
        key = f"stuck:{session_id}:{hashlib.sha256(reason.encode('utf-8')).hexdigest()[:16]}"
        kind = learning.stop_kind(payload.get("plain"))
        owner_lane = payload.get("triage_lane") == "owner"
        lead = {
            "choices": conn.execute("SELECT count(*) FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'choice.made' AND actor->>'kind' = 'lead'",
                                    (tenant.id, session_id)).fetchone()[0],
            "read": conn.execute("SELECT 1 FROM event WHERE tenant_id = %s AND session_id = %s AND type = %s AND payload->>'verdict' = 'owner' "
                                 "AND payload->>'by' = 'lead' LIMIT 1", (tenant.id, session_id, keeping.TYPE)).fetchone() is not None,
            "never": learning.never_reason(kind, owner_lane) is not None,
            "state": learning.state_of(conn, tenant.id, kind),
        }
        owner_level = payload.get("owner_level")
        row = conn.execute("SELECT w.title, s.kind FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                           "WHERE s.tenant_id = %s AND s.id = %s", (tenant.id, session_id)).fetchone()
        name = outbound.title_words(redact(row[0] or "") if row else "") or overview.untitled(row[1] if row else "", short)
        rule = outbound.STUCK_RULES["owner_lane" if owner_lane else "coordinator" if owner_level is False else "owner" if owner_level else "nobody"]
        line, steps = outbound.stuck(name, "coordinator" if owner_level is False else "owner", learning.label_of(kind),
                                     attention.facts_of(conn, tenant.id, session_id), lead, rule)
        self._must_see(conn, tenant, now, "stuck", outbound.item("stuck", line, route, steps, key), now + timedelta(minutes=outbound.STUCK_GRACE_MINUTES))

    def _money_accounts(self, conn, tenant: Tenant, now: datetime, seq: int, session_id: str, payload: dict) -> None:
        """Every model account of an engine resting, so its work waits: told
        once, when the last working one goes. One account resting while
        others work is ordinary (one of ours rests for days every week): it
        is never a must-see."""
        engine = payload.get("engine")
        if payload.get("state") != "resting":
            return
        latest = "SELECT DISTINCT ON (payload->>'account') payload->>'state', payload->>'until' FROM event WHERE tenant_id = %s " \
                 "AND session_id = %s AND type = %s AND seq {} %s ORDER BY payload->>'account', seq DESC"
        now_out = conn.execute(latest.format("<="), (tenant.id, session_id, sources.USAGE_TYPE, seq)).fetchall()
        if not now_out or not all(state == "resting" for state, _until in now_out):
            return
        before = conn.execute(latest.format("<"), (tenant.id, session_id, sources.USAGE_TYPE, seq)).fetchall()
        if before and all(state == "resting" for state, _until in before):
            return           # already all out before this reading: told then
        zone = _zone({"quiet": {"tz": stats.company_zone(conn, tenant)[0]}})
        returns = [m for m in (outbound._moment(until) for _state, until in now_out) if m is not None]
        line = outbound.money_all_out(engine, len(now_out), min(returns) if returns else None, zone)
        self._must_see(conn, tenant, now, "money", outbound.item("money", line, f"/c/{tenant.slug}/s/{session_id}", key=f"money:all_out:{engine}:{seq}"),
                       now + timedelta(seconds=outbound.FOLD_SECONDS))

    def _connections_changed(self, conn, tenant: Tenant, now: datetime, seq: int, session_id: str, payload: dict) -> None:
        """The broker's Connections list changed: a budget that is now spent
        (money), and a connection its service now refuses or that now
        expires soon (an alert: the lab cannot sign in again by itself)."""
        prev = conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'connections.synced' AND seq < %s "
                            "ORDER BY seq DESC LIMIT 1", (tenant.id, session_id, seq)).fetchone()
        before = {e.get("id"): e for e in ((prev[0] or {}).get("entries") or []) if isinstance(e, dict)} if prev else {}
        route, due = f"/c/{tenant.slug}/s/{session_id}", now + timedelta(seconds=outbound.FOLD_SECONDS)
        for entry in payload.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            old = before.get(entry.get("id")) or {}
            spent = outbound.budget_spent(entry)
            if spent and not outbound.budget_spent(old):
                self._must_see(conn, tenant, now, "money", outbound.item("money", spent, route, key=f"money:{entry['id']}:{seq}"), due)
            alert = outbound.credential_alert(entry)
            if alert and old.get("state") != entry.get("state"):
                self._must_see(conn, tenant, now, "alert", outbound.item("alert", alert, route, key=f"alert:{entry['id']}:{seq}"), due)

    @staticmethod
    def _digest_zone(conn, tenant: Tenant, prefs: dict):
        """The person's own time zone (their quiet hours'), else the
        company's, for when the digest is."""
        if ((prefs or {}).get("quiet") or {}).get("tz"):
            return _zone(prefs)
        name = stats.company_zone(conn, tenant)[0]
        return _zone({"quiet": {"tz": name}})


class Clock:
    """The store's clock (every CLOCK_SECONDS, under an advisory lock, so
    two stores never both act): a request whose time ran out is expired (it
    only ever holds; no timer approves anything), a held notice whose hold
    ended is delivered, a request's sensitive detail is cleared after the
    tenant's sensitive_days, and notices older than NOTICE_DAYS and presence
    that ran out are removed (as the owner: sessions_app may not delete)."""

    def __init__(self, store: Store, connect, log=log_line, clock=lambda: datetime.now(timezone.utc)):
        self.store, self.connect, self.log, self.clock = store, connect, log, clock
        self.stop = threading.Event()

    def run(self) -> None:
        while not self.stop.wait(CLOCK_SECONDS):
            try:
                self.tick()
            except Exception as error:  # noqa: BLE001
                self.log(event="clock", result="failed", reason=type(error).__name__)

    def tick(self) -> dict:
        done = {"expired": 0, "released": 0, "messages": 0, "withdrawn": 0}
        owner = self.connect()
        try:
            if not owner.execute("SELECT pg_try_advisory_lock(7461522)").fetchone()[0]:
                return done
            try:
                now = self.clock()
                for tenant in self.store.config.tenants.values():
                    done["expired"] += self._expire(tenant, now)
                    done["released"] += self._release(tenant, now)
                    done["messages"] += self._expire_messages(tenant, now)
                    done["withdrawn"] += self._withdraw_done(tenant, now)
                # A deleted page past its restore window, for good (docs/pages.md, "Life of a page").
                pages.purge(owner, now, self.log)
                # Where a company opted in (`pages_days`), a page nobody opened for that long becomes a tombstone.
                for tenant in self.store.config.tenants.values():
                    if tenant.retention.get("pages_days"):
                        retired = pages.retire_unseen(self.store, tenant, tenant.retention["pages_days"], now)
                        if retired:
                            self.log(event="pages", result="retired_unseen", tenant=tenant.slug, pages=len(retired))
                # A link shared outside, unopened past its lapse date, starts to be removed; its sharer is told first.
                for tenant in self.store.config.tenants.values():
                    shared = pages.share_tick(self.store, tenant, now, lambda conn, sub, share, t=tenant: self._share_notice(conn, t, sub, share, now))
                    if shared["lapsing"] or shared["warned"]:
                        self.log(event="pages", result="shares", tenant=tenant.slug, **shared)
                with owner.transaction():
                    owner.execute("DELETE FROM notice WHERE created_at < %s", (now - timedelta(days=NOTICE_DAYS),))
                    owner.execute("DELETE FROM presence WHERE active_until < %s", (now - timedelta(days=1),))
            finally:
                owner.execute("SELECT pg_advisory_unlock(7461522)")
        finally:
            owner.close()
        if done["expired"] or done["released"] or done["messages"]:
            self.log(event="clock", **done)
        return done

    def _share_notice(self, conn, tenant: Tenant, sub: str | None, share: dict, now: datetime) -> None:
        """The owner who shared a page outside, told before its link lapses (a digest notice: no new priority)."""
        if not sub:
            return
        day = share["lapses_at"].strftime("%Y-%m-%d")
        insert_notice(conn, tenant, sub, f"page-share:{share['share_id']}", None, None, "show", "digest", "card", None,
                      f"The link to \"{share['title']}\" shared outside lapses {day} unless someone opens it or you keep it"[:160],
                      f"/pages/{share['page_id']}", 0)

    def _expire_messages(self, tenant: Tenant, now: datetime) -> int:
        """A queued or held message past its time is expired (slice 2b), and
        a message's text is emptied after the tenant's sensitive_days."""
        store = self.store
        with store.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            rows = conn.execute("UPDATE message SET state = 'expired', reason = NULL, updated_at = %s WHERE tenant_id = %s AND state IN ('queued', 'held') "
                                "AND expires_at <= %s RETURNING id, to_session", (now, tenant.id, now)).fetchall()
            for message_id, to_session in rows:
                store._message_event(conn, tenant, to_session, "message.state", f"message/{message_id}/expired",
                                     {"message_id": message_id, "state": "expired", "reason": None, "by": "store"}, now)
            days = {**DEFAULT_RETENTION, **(conn.execute("SELECT retention FROM tenant WHERE id = %s", (tenant.id,)).fetchone()[0] or {})}["sensitive_days"]
            conn.execute("UPDATE message SET text = '', reply = NULL WHERE tenant_id = %s AND (text <> '' OR reply IS NOT NULL) AND created_at < %s",
                         (tenant.id, now - timedelta(days=days)))
            # The owner's feedback comments and directions: his words, kept
            # as long as other sensitive text.
            conn.execute("UPDATE feedback SET comment = NULL WHERE tenant_id = %s AND comment IS NOT NULL AND created_at < %s",
                         (tenant.id, now - timedelta(days=days)))
            conn.execute("UPDATE direction SET text = NULL, links = NULL WHERE tenant_id = %s AND (text IS NOT NULL OR links IS NOT NULL) AND created_at < %s",
                         (tenant.id, now - timedelta(days=days)))
            # The words in a channel: answers and posts, likewise (docs/sessions.md, "Messages in a channel").
            conn.execute("UPDATE direction_answer SET text = NULL WHERE tenant_id = %s AND text IS NOT NULL AND created_at < %s",
                         (tenant.id, now - timedelta(days=days)))
            conn.execute("UPDATE line_post SET text = NULL WHERE tenant_id = %s AND text IS NOT NULL AND created_at < %s",
                         (tenant.id, now - timedelta(days=days)))
            # A transcript's words, after the tenant's transcript_days.
            transcripts.expire(conn, tenant.id, now, store._transcript_days(conn, tenant))
            # His words in a lesson, likewise; the lead's reading of them stays.
            conn.execute("UPDATE lesson SET words = '' WHERE tenant_id = %s AND words <> '' AND created_at < %s", (tenant.id, now - timedelta(days=days)))
        if rows:
            store.after_commit(tenant.id)
        return len(rows)

    WITHDRAWN_WHY = "The work is off the ghosts or done: nothing waits on this question."

    def _withdraw_done(self, tenant: Tenant, now: datetime) -> int:
        """A ghost's open question whose work is now `done` (taken off the
        ghosts, its repository out of scope, or finished: the session's
        current state, docs/sessions.md "Taken off the ghosts") is withdrawn:
        nobody would read its answer, and no card should wait on it
        (the related change). Each by a `request.withdrawn` the store writes, saying
        why. Checked every pass, so work released before this rule is
        cleared too. A person's request or order is never touched."""
        store = self.store
        with store.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            rows = conn.execute(
                "SELECT r.id, r.short_id, r.session_id FROM request r JOIN session s ON s.tenant_id = r.tenant_id AND s.id = r.session_id "
                "WHERE r.tenant_id = %s AND r.state = 'open' AND r.requester->>'kind' = 'ghost' AND r.order_kind IS NULL "
                "AND s.snapshot->>'lane' = 'done' ORDER BY r.short_id FOR UPDATE OF r", (tenant.id,)).fetchall()
            for request_id, short, session_id in rows:
                conn.execute("UPDATE request SET state = 'withdrawn', updated_at = %s WHERE tenant_id = %s AND id = %s", (now, tenant.id, request_id))
                seq = store._next_seq(conn, tenant, session_id)
                store._store_event(conn, tenant, session_id, seq, "request.withdrawn", f"withdraw-done/{request_id}",
                                   {"request_id": request_id, "short_id": f"Q-{short}", "why": self.WITHDRAWN_WHY}, now)
        if rows:
            self.log(event="clock", result="withdrawn", tenant=tenant.slug, requests=len(rows))
        return len(rows)

    def _expire(self, tenant: Tenant, now: datetime) -> int:
        store = self.store
        with store.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
            rows = conn.execute("SELECT id, short_id, session_id, version FROM request WHERE tenant_id = %s AND state = 'open' AND expires_at <= %s "
                                "ORDER BY short_id FOR UPDATE", (tenant.id, now)).fetchall()
            for request_id, short, session_id, version in rows:
                conn.execute("UPDATE request SET state = 'expired', updated_at = %s WHERE tenant_id = %s AND id = %s", (now, tenant.id, request_id))
                # An offer the owner let expire: offered once, so it stays off (he can turn it on from the list).
                conn.execute("UPDATE learning_kind SET state = 'off', switched_by = 'store', switched_at = %s WHERE tenant_id = %s AND offer_request_id = %s "
                             "AND state = 'offered'", (now, tenant.id, request_id))
                seq = store._next_seq(conn, tenant, session_id)
                store._store_event(conn, tenant, session_id, seq, "request.expired", f"expire/{request_id}",
                                   {"request_id": request_id, "short_id": f"Q-{short}", "version": version}, now)
            days = {**DEFAULT_RETENTION, **(conn.execute("SELECT retention FROM tenant WHERE id = %s", (tenant.id,)).fetchone()[0] or {})}["sensitive_days"]
            conn.execute("UPDATE request SET detail = NULL WHERE tenant_id = %s AND detail IS NOT NULL AND created_at < %s",
                         (tenant.id, now - timedelta(days=days)))
            # The tickets ghosts were given: class sensitive, the hash and the run kept.
            conn.execute("UPDATE ticket_text SET title = NULL, body = NULL, contract = NULL WHERE tenant_id = %s AND body IS NOT NULL AND created_at < %s",
                         (tenant.id, now - timedelta(days=days)))
        if rows:
            store.after_commit(tenant.id)
        return len(rows)

    def _release(self, tenant: Tenant, now: datetime) -> int:
        count = 0
        with self.store.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            held = conn.execute("SELECT notice_seq, sub, collapse_key, session_id, request_id, priority, because, open_path, source_seq FROM notice "
                                "WHERE tenant_id = %s AND deliver = 'held' AND NOT released AND hold_until <= %s ORDER BY notice_seq",
                                (tenant.id, now)).fetchall()
            for notice_seq, sub, key, session_id, request_id, priority, because, open_path, source_seq in held:
                conn.execute("UPDATE notice SET released = true WHERE tenant_id = %s AND notice_seq = %s", (tenant.id, notice_seq))
                latest = notices_live(conn, tenant, sub, key)
                if not latest or latest[0]["source_seq"] != source_seq:
                    continue   # retracted or replaced while it was held
                active = conn.execute("SELECT 1 FROM presence WHERE tenant_id = %s AND sub = %s AND active_until > %s LIMIT 1",
                                      (tenant.id, sub, now)).fetchone()
                # A digest's results come as cards, never a banner each: they need no answer.
                deliver = "card" if active or priority == "digest" else "banner"
                insert_notice(conn, tenant, sub, key, session_id, request_id, "update", priority, deliver, None, because, open_path, source_seq)
                count += 1
        return count


# --------------------------------------------------------------------- HTTP

class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class _Gone(Exception):
    pass


_REASONS = {200: "OK", 206: "Partial Content", 304: "Not Modified", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
            408: "Request Timeout", 409: "Conflict", 410: "Gone", 413: "Content Too Large", 431: "Request Header Fields Too Large", 500: "Internal Server Error", 503: "Service Unavailable"}

def error(code: str, message: str) -> dict:
    """Every error answer: {"error": {"code", "message"}}, fixed words."""
    return {"error": {"code": code, "message": message}}


BAD_REQUEST = (400, error("bad_request", "bad request"))
UNAUTHORIZED = (401, error("unauthorized", "a Bromigos access token with lab:read is needed"), {"WWW-Authenticate": 'Bearer realm="sessions"'})
FORBIDDEN = (403, error("forbidden", "forbidden"))
NOT_FOUND = (404, error("not_found", "not found"))
NOT_ALLOWED = (405, error("method_not_allowed", "method not allowed"))
TOO_LARGE = (413, error("too_large", "body too large"))
UNAVAILABLE = (503, error("unavailable", "unavailable, try again shortly"), {"Retry-After": "5"})


def _receive(sock, deadline: float, idle: float) -> bytes:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise HttpError(408, "too slow")
    sock.settimeout(min(remaining, idle))
    try:
        chunk = sock.recv(65536)
    except socket.timeout:
        raise HttpError(408, "too slow") from None
    if not chunk:
        raise _Gone()
    return chunk


def read_request(sock, deadline: float, idle: float, body_limit) -> tuple:
    """(method, target, headers, body), within the deadline and the limits.
    The broker's reader: header names lower-cased, a header twice refused,
    no chunked bodies, a body over the route's limit refused by its
    announced length before any of it is read."""
    buffer = bytearray()
    while True:
        end = buffer.find(b"\r\n\r\n")
        if end >= 0:
            break
        if len(buffer) > MAX_HEADER_BYTES:
            raise HttpError(431, "headers too large")
        buffer += _receive(sock, deadline, idle)
    if end > MAX_HEADER_BYTES:
        raise HttpError(431, "headers too large")
    try:
        lines = bytes(buffer[:end]).decode("ascii").split("\r\n")
    except UnicodeDecodeError:
        raise HttpError(400, "bad request") from None
    if len(lines) - 1 > MAX_HEADER_LINES:
        raise HttpError(431, "headers too large")
    request_line = _REQUEST_LINE_RE.fullmatch(lines[0])
    if request_line is None:
        raise HttpError(400, "bad request")
    headers = {}
    for line in lines[1:]:
        header = _HEADER_RE.fullmatch(line)
        if header is None:
            raise HttpError(400, "bad request")
        name = header.group(1).lower()
        if name in headers:
            raise HttpError(400, "bad request")
        headers[name] = header.group(2).rstrip(" \t")
    if "transfer-encoding" in headers:
        raise HttpError(400, "bad request")
    length = headers.get("content-length", "0")
    if not re.fullmatch(r"[0-9]{1,9}", length):
        raise HttpError(400, "bad request")
    if int(length) > body_limit(request_line.group(1), request_line.group(2)):
        raise HttpError(413, "body too large")
    body = bytearray(buffer[end + 4:])
    if len(body) > int(length):
        raise HttpError(400, "bad request")
    while len(body) < int(length):
        body += _receive(sock, deadline, idle)
        if len(body) > int(length):
            raise HttpError(400, "bad request")
    return request_line.group(1), request_line.group(2), headers, bytes(body)


def write_response(sock, status: int, body, headers: dict | None = None) -> None:
    payload = body if isinstance(body, bytes) else dumps(body)
    lines = {"Content-Type": "application/json", "Content-Length": str(len(payload)), "Cache-Control": "no-store", "Connection": "close",
             "X-Content-Type-Options": "nosniff"}
    lines.update(headers or {})
    head = f"HTTP/1.1 {status} {_REASONS.get(status, 'Error')}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in lines.items()) + "\r\n"
    sock.settimeout(RESPONSE_SECONDS)
    sock.sendall(head.encode("ascii") + payload)


class Stream:
    """An answer that is a stream of server-sent events: `chunks` yields
    bytes until the stream ends; `close` is called whatever happens."""

    def __init__(self, chunks, close, stop=None):
        self.chunks, self.close = chunks, close
        # Ends the stream from another thread, with `event: end {reason}`
        # (a writer's stream another of its own replaced).
        self.stop = stop or (lambda reason: None)


class WriterStreams:
    """The writers' port's change streams (docs/sessions.md, "Change
    streams"): at most `cap` at once over every writer. When all are held, a
    new stream from a writer that already holds one takes the place of that
    writer's oldest, for the same company first: a service that restarts
    (the broker's pod rolls) gets its streams back at once, while the dead
    pod's still wait for their socket to time out. Never another writer's:
    against them the cap holds, and no writer ever holds more than it."""

    class Slot:
        def __init__(self, owner: "WriterStreams", writer: str, tenant: str):
            self.owner, self.writer, self.tenant = owner, writer, tenant
            self.stop = None
            self.replaced = False

        def attach(self, stop) -> None:
            """The stream's own stop; at once if it was replaced meanwhile."""
            with self.owner.lock:
                self.stop = stop
                replaced = self.replaced
            if replaced:
                stop("replaced")

        def release(self) -> None:
            """Its place back. A slot replaced already gave its place away."""
            with self.owner.lock:
                if self in self.owner.held:
                    self.owner.held.remove(self)

    def __init__(self, cap: int):
        self.cap = cap
        self.lock = threading.Lock()
        self.held: list = []

    def take(self, writer: str, tenant: str) -> tuple:
        """(the new slot, the slot it replaced or None); (None, None) when
        every place is held and none of them is this writer's."""
        with self.lock:
            old = None
            if len(self.held) >= self.cap:
                mine = [slot for slot in self.held if slot.writer == writer]
                old = next((slot for slot in mine if slot.tenant == tenant), mine[0] if mine else None)
                if old is None:
                    return None, None
                self.held.remove(old)
                old.replaced = True
            slot = WriterStreams.Slot(self, writer, tenant)
            self.held.append(slot)
            stop = old.stop if old is not None else None
        if stop is not None:
            stop("replaced")
        return slot, old


class Download:
    """An answer that is a file (an edition's item, slice 2b), streamed with
    its own headers: `chunks` yields bytes; `close` is called whatever
    happens."""

    def __init__(self, status: int, headers: dict, chunks, close):
        self.status, self.headers, self.chunks, self.close = status, headers, chunks, close


_ID_SEGMENT = re.compile(r"(?:ses|req|cho|dir|msg|edn|art|wrk|att|evt|tnt|fbk|lsn)_[0-9a-hjkmnp-tv-z]{26}|Q-[0-9]+|GS-[0-9]+")


def route_of(target: str) -> str:
    """A request's route for a log line: the path without its query, every
    id masked, and the company and anything after a resource's name (a job's
    id, a ref) as `{…}`: where it failed, never whose."""
    parts = (target or "").partition("?")[0].split("/")[:12]
    out = []
    for n, part in enumerate(parts):
        before = parts[n - 1] if n else ""
        if _ID_SEGMENT.fullmatch(part):
            out.append("{id}")
        elif before == "t" and n == 3:
            out.append("{t}")
        elif before in ("schedules", "intake", "editions", "messages", "requests", "choices", "directions", "schedule-changes") and n >= 4 \
                and part not in ("board", "runs", "preview", "parse", "add", "describe"):
            out.append("{ref}")
        else:
            out.append(part[:40])
    return "/".join(out)[:200]


# A job the Schedules screen could not read is a log line of its own (and
# that job alone shown as "not known", schedboard._guarded).
schedboard.LOG = lambda **fields: log_line(**fields)


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        sock, server = self.request, self.server
        try:
            method, target, headers, body = read_request(sock, time.monotonic() + server.request_seconds, server.idle_seconds, server.app.body_limit)
        except HttpError as error:
            answer = (error.status, {"error": {"code": error.message.replace(" ", "_"), "message": error.message}})
        except (_Gone, OSError):
            return
        else:
            try:
                answer = server.app.handle(method, target, headers, self.client_address[0], body)
            except Exception as error:  # noqa: BLE001  (never a traceback with a request in it)
                # Where, never what: the type, the store's own file and line,
                # the route with every id and name masked; never the
                # exception's text, the query or the body.
                log_line(event="error", reason=type(error).__name__, where=schedboard.where_of(error), route=route_of(target), method=method,
                         port=server.server_address[1])
                answer = (500, {"error": {"code": "internal", "message": "internal error"}})
        if isinstance(answer, Stream):
            self._stream(sock, answer)
            return
        if isinstance(answer, Download):
            self._download(sock, answer)
            return
        status, payload, *rest = answer
        with contextlib.suppress(OSError):
            write_response(sock, status, payload, rest[0] if rest else None)

    @staticmethod
    def _download(sock, download: Download) -> None:
        try:
            lines = {"Cache-Control": "private, no-store", "Connection": "close", "X-Content-Type-Options": "nosniff",
                     "Content-Security-Policy": "default-src 'none'; sandbox", **download.headers}
            head = f"HTTP/1.1 {download.status} {_REASONS.get(download.status, 'OK')}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in lines.items()) + "\r\n"
            sock.settimeout(RESPONSE_SECONDS * 6)
            sock.sendall(head.encode("ascii"))
            for chunk in download.chunks:
                sock.sendall(chunk)
        except OSError:
            pass
        finally:
            download.close()

    @staticmethod
    def _stream(sock, stream: Stream) -> None:
        try:
            head = ("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nConnection: close\r\n"
                    "X-Accel-Buffering: no\r\nX-Content-Type-Options: nosniff\r\n\r\n")
            sock.settimeout(RESPONSE_SECONDS)
            sock.sendall(head.encode("ascii"))
            for chunk in stream.chunks:
                sock.sendall(chunk)
        except OSError:
            pass
        finally:
            stream.close()


class Server(socketserver.ThreadingTCPServer):
    """One thread per connection, one request per connection, never more
    than `max_connections` at once nor `max_per_source` from one address
    (the broker's listener)."""

    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, address, app, request_seconds: float, idle_seconds: float, max_connections: int, max_per_source: int):
        super().__init__(address, Handler)
        self.app, self.request_seconds, self.idle_seconds = app, request_seconds, idle_seconds
        self._max, self._max_per_source = max_connections, max_per_source
        self._count_lock = threading.Lock()
        self._open = 0
        self._by_source: dict = {}

    def process_request(self, request, client_address):
        source = client_address[0]
        with self._count_lock:
            if self._open >= self._max or self._by_source.get(source, 0) >= self._max_per_source:
                admitted = False
            else:
                admitted = True
                self._open += 1
                self._by_source[source] = self._by_source.get(source, 0) + 1
        if not admitted:
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._leave(source)
            raise

    def _leave(self, source: str) -> None:
        with self._count_lock:
            self._open -= 1
            left = self._by_source.get(source, 1) - 1
            if left > 0:
                self._by_source[source] = left
            else:
                self._by_source.pop(source, None)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._leave(client_address[0])

    def handle_error(self, request, client_address):
        log_line(event="error", reason=type(sys.exc_info()[1]).__name__)


def page_compute(store, cache, tenant, role, sub, requests_of):
    """`compute(route, params)` for pages.store_answer: the overview's own
    code for one company, under its row-level security."""
    def compute(route: str, params: dict) -> dict:
        now = datetime.now(timezone.utc)
        tenants = [(tenant, role)]
        if route == "stats":
            key = ("page", tenant.slug, role, sub, params["days"])
            answer = cache.get(key)
            if answer is None:
                answer = stats.stats(store.pool, tenants, sub, now, params["days"], "day", requests_of)
                cache.put(key, answer)
            return answer
        if route == "tracker":
            return overview.tracker_view(store.pool, tenants, sub, None, params["open"] is not False)
        if route == "prs":
            return pages.prs_answer(store.pool, tenant, params["days"], now)
        if route == "plans":
            return plans.plans(store.pool, tenants, now)
        if route == "mail":
            return store.mail_view(tenant)
        if route == "activity":
            with store.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                zone = stats.company_zone(conn, tenant)[0]
            return pages.activity_answer(store.pool, tenant, params["days"], now, zone)
        if route == "flow":
            return pages.flow_answer(store.pool, tenant, params["days"], now)
        return overview.command(store.pool, tenants, sub, now, params["days"], 30, requests_of, STALE_AFTER_SECONDS)
    return compute


@dataclass
class WriterPort:
    """8091: POST /v1/append for every writer but the bridge; GET
    /v1/ghost/inbox for a ghost's grant (through the account broker); GET
    /v1/resolutions for a lead; POST /v1/relay/answer for the BRODEC bridge."""
    store: Store
    config: Config
    log: object = log_line
    sleep: object = time.sleep
    # GET /v1/changes/stream (docs/sessions.md, "Change streams"): the lab's
    # own services follow their company's changes, metadata only.
    notifier: "Notifier | None" = None
    clock: object = time.time
    streams: WriterStreams = field(default_factory=lambda: WriterStreams(LIVE_WRITER_STREAMS))
    # The desk's page reads of the store's own statistics, a minute each.
    stats_cache: stats.Cache = field(default_factory=stats.Cache)

    def body_limit(self, method: str, target: str) -> int:
        """The most a request may carry: every POST route's own figure
        (WRITER_BODY_LIMITS, one per route, the related change); anything else 1 KiB."""
        if method != "POST":
            return MAX_BODY_BYTES
        return WRITER_BODY_LIMITS.get(writer_route(target.partition("?")[0]), MAX_BODY_BYTES)

    def _pages(self, writer: Writer, tenant: Tenant, anchor: str | None, path: str, body: bytes, run: str | None = None, as_: str = "vector"):
        """Pages on the writers' port (docs/pages.md). The desk, through its
        session grant: make or update a page (`/v1/ghost/page`, the broker
        names `by`), read one live, list the company's pages and sources.
        The broker as the relay: which of its sources pages want now, and
        what it read."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        try:
            data = json_object(body or b"{}", depth=12)
        except ValueError:
            return BAD_REQUEST
        # A ghost may find, open, read, comment and edit within the page's rights; groups, links, items and hand-overs are the desk's.
        if as_ == "ghost" and path not in ("/v1/ghost/page", "/v1/ghost/page/live", "/v1/ghost/pages", "/v1/ghost/page/get", "/v1/ghost/page/comment",
                                           "/v1/ghost/page/comments", "/v1/ghost/page/shown"):
            return FORBIDDEN
        actor = {"kind": as_, "id": f"{as_}:{anchor}:{run}"[:80] if as_ == "ghost" and run else f"{as_}:{anchor}"[:80], "role": "member"}
        reader = "ghost" if as_ == "ghost" else "member"
        try:
            if path == "/v1/ghost/page":
                clean = pages.cleaner(self.store, tenant, redact, self.config.ghost_ids)
                save = pages.check_save(data, clean, writer=True)
                # One run of VECTOR's desk is one checkpoint: undone as a unit.
                save["checkpoint"] = f"run:{run}" if run else None
                if save["by"] != as_:
                    # Who saves is the broker's to say (`Session-As`), and the body must agree.
                    return FORBIDDEN
                answer = pages.save(self.store, tenant, {"kind": save["by"], "id": actor["id"] if save["by"] == as_ else f"{save['by']}:{anchor}"[:80]},
                                    save, now, grant_session=ids.session_id(tenant.id, anchor))
                self.log(event="page", decision="saved" if answer[0] == 200 else "refused", writer=writer.name, tenant=tenant.slug, status=answer[0],
                         screened=len(clean.taken))
                return pages.screened(answer, clean, False)
            if path == "/v1/ghost/page/link":
                # An ask the desk handed over, or an item it heard, belongs to a
                # page: the broker names the item from the grant's own run.
                identity = data.get("identity")
                if (set(data) != {"page", "identity"} or not isinstance(data["page"], str) or not pages.PAGE_ID_RE.fullmatch(data["page"])
                        or not isinstance(identity, str) or not re.fullmatch(r"(desk|live)/[0-9]{1,15}\.[0-9]{1,4}/[1-9][0-9]{0,3}", identity)
                        or run is None or identity.split("/")[1] != run):
                    return BAD_REQUEST
                return pages.link(self.store, tenant, {"kind": "vector", "id": f"vector:{anchor}"[:80]}, data["page"], identity, now)
            if path == "/v1/ghost/page/live":
                keep = data.get("keep")
                if (set(data) - {"page", "keep"} or not isinstance(data.get("page"), str) or not pages.PAGE_ID_RE.fullmatch(data["page"])
                        or (keep is not None and (not isinstance(keep, dict) or set(keep) - {"occasion", "label"}
                                                  or keep.get("occasion") not in ("call", "screen")))):
                    return BAD_REQUEST
                if keep is not None and as_ == "ghost":
                    return FORBIDDEN
                # A run reads back its own page; an owners-only job's page as its owners would (docs/pages.md, "A job's own page").
                role = pages.ghost_role(self.store, tenant, data["page"], ids.session_id(tenant.id, anchor) if anchor else None) \
                    if as_ == "ghost" else "member"
                # VECTOR's desk or a ghost reading a page is not a person looking at it.
                answer = pages.live(self.store, tenant, role, data["page"], page_compute(self.store, self.stats_cache, tenant, "member", None,
                                                                                         lambda _t, _r: []), now, seen=False)
                if keep is None or answer[0] != 200:
                    return answer
                # The page as it was shown (docs/pages.md, "As shown"): when the call
                # ends, or when it goes on the shared screen; once a run and version.
                try:
                    label = pages._line(keep.get("label"), 120, "label", pages.cleaner(self.store, tenant, redact, self.config.ghost_ids))
                except pages.Invalid:
                    return BAD_REQUEST
                version = answer[1]["page"]["version"]
                key = f"{keep['occasion']}:{run or anchor}:v{version}"[:120]
                call = answer[1]["page"].get("call")
                return pages.keep_shown(self.store, tenant, {"kind": "vector", "id": f"vector:{anchor}"[:80]}, answer[1], keep["occasion"],
                                        call if keep["occasion"] == "call" else None, label, key, now)
            if path in ("/v1/ghost/page/item", "/v1/ghost/page/owner"):
                # VECTOR writes a task on a page, or gives one to a person or a line of
                # work. A ghost is never given one this way: a ticket (`ticket`) is.
                vector = {"kind": "vector", "id": f"vector:{anchor}"[:80], "role": "member"}
                if not isinstance(data.get("page"), str) or not pages.PAGE_ID_RE.fullmatch(data["page"]):
                    return BAD_REQUEST
                clean = pages.cleaner(self.store, tenant, redact, self.config.ghost_ids)
                if path.endswith("/item"):
                    if set(data) != {"page", "title"}:
                        return BAD_REQUEST
                    return pages.screened(pages.add_item(self.store, tenant, vector, data["page"], pages._line(data["title"], 200, "title", clean, required=True),
                                                         now), clean, False)
                position = data.get("position")
                if set(data) - {"page", "position", "owner", "note"} or not _whole(position) or not 1 <= position <= pages.MAX_ITEMS_A_PAGE:
                    return BAD_REQUEST
                owner = pages.check_owner(data, self.config.ghost_ids, clean)
                return pages.screened(pages.set_owner(self.store, tenant, vector, data["page"], position, owner, now), clean, False)
            if path == "/v1/ghost/page/group":
                # VECTOR groups pages (docs/pages.md, "Groups"): a group by its name, with pages it names.
                clean = pages.cleaner(self.store, tenant, redact, self.config.ghost_ids)
                group = pages.check_group(data, clean, writer=True)
                return pages.screened(pages.save_group(self.store, tenant, {"kind": "vector", "id": f"vector:{anchor}"[:80], "role": "member"}, group, now),
                                      clean, False)
            if path == "/v1/ghost/page/get":
                # A page's declaration to change it as its next version (docs/pages.md, "Recall and edit").
                number = data.get("version")
                if (set(data) - {"page", "version"} or not isinstance(data.get("page"), str) or not pages.PAGE_ID_RE.fullmatch(data["page"])
                        or (number is not None and (not _whole(number) or not 1 <= number <= pages.MAX_VERSIONS))):
                    return BAD_REQUEST
                role = pages.ghost_role(self.store, tenant, data["page"]) if as_ == "ghost" else "member"
                answer = pages.one(self.store, tenant, role, data["page"], number)
                if answer[0] == 200:
                    # What people asked of VECTOR on this page, still open (docs/pages.md, "Comments").
                    asked = pages.comments(self.store, tenant, role, data["page"], only_open_to_vector=True)
                    answer = (200, {**answer[1], "comments": asked[1]["comments"][:30] if asked[0] == 200 else []})
                return answer
            if path in ("/v1/ghost/page/comments", "/v1/ghost/page/shown"):
                # A page's comments, or its copies as shown, for the desk or a ghost (docs/pages.md, "Ghosts and pages").
                number = data.get("number")
                if (set(data) - {"page", "number"} or not isinstance(data.get("page"), str) or not pages.PAGE_ID_RE.fullmatch(data["page"])
                        or (number is not None and (path.endswith("/comments") or not _whole(number) or not 1 <= number <= pages.MAX_SHOWN_A_PAGE))):
                    return BAD_REQUEST
                role = pages.ghost_role(self.store, tenant, data["page"]) if as_ == "ghost" else "member"
                if path.endswith("/comments"):
                    return pages.comments(self.store, tenant, role, data["page"])
                return pages.shown_one(self.store, tenant, role, data["page"], number) if number else pages.shown_list(self.store, tenant, role, data["page"])
            if path == "/v1/ghost/page/comment":
                # VECTOR answers in a thread, or comments on a widget it changed, or
                # resolves what was asked of it (docs/pages.md, "Comments"). A ghost comments; it resolves nothing.
                vector = {"kind": as_, "id": actor["id"]}
                if not isinstance(data.get("page"), str) or not pages.PAGE_ID_RE.fullmatch(data["page"]):
                    return BAD_REQUEST
                if "resolve" in data and as_ == "ghost":
                    return FORBIDDEN
                if "resolve" in data:
                    if set(data) != {"page", "resolve"} or not _whole(data["resolve"]) or not 1 <= data["resolve"] <= pages.MAX_COMMENTS_A_PAGE:
                        return BAD_REQUEST
                    return pages.comment_state(self.store, tenant, vector, data["page"], data["resolve"], "resolved", now)
                clean = pages.cleaner(self.store, tenant, redact, self.config.ghost_ids)
                comment = pages.check_comment({k: v for k, v in data.items() if k != "page"}, clean, writer=True)
                return pages.screened(pages.add_comment(self.store, tenant, vector, data["page"], comment, now), clean, False)
            if path == "/v1/ghost/pages" and data.get("templates") is True:
                # The company's page templates (docs/pages.md, "Templates"), for a ghost or VECTOR to make a page from one (a fork).
                if set(data) - {"templates", "line", "series"}:
                    return BAD_REQUEST
                try:
                    wanted = pages.check_template_for({k: data[k] for k in ("line", "series") if data.get(k)} or None)
                except pages.Invalid:
                    return BAD_REQUEST
                return 200, pages.templates(self.store, tenant, reader, (wanted or {}).get("line"), (wanted or {}).get("series"))
            if path == "/v1/ghost/pages" and data.get("contents") is True:
                # What pages say, searched (docs/pages.md, "Searching what pages say"; the related change), with the reader's own access.
                if set(data) - {"q", "contents"} or not isinstance(data.get("q"), str) or not 1 <= len(data["q"].strip()) <= 80:
                    return BAD_REQUEST
                return 200, pages.search(self.store, tenant, reader, data["q"], 20)
            if path == "/v1/ghost/pages":
                if set(data) - {"q", "call", "since", "until"} or (data.get("q") is not None and not (isinstance(data["q"], str) and len(data["q"]) <= 80)) \
                        or any(data.get(k) is not None and not (isinstance(data[k], str) and pages.CALL_DATE_RE.fullmatch(data[k])) for k in ("call", "since", "until")):
                    return BAD_REQUEST
                listed = pages.listing(self.store, tenant, reader, data.get("q") or None, data.get("call"), None, 50, data.get("since"), data.get("until"))
                return 200, {**listed, "sources": pages.sources(self.store, tenant)["sources"]}
            if path == "/v1/pages/wanted":
                if data:
                    return BAD_REQUEST
                return 200, pages.wanted(self.store, tenant, now)
            if path == "/v1/pages/linked":
                return pages.tracker_linked(self.store, tenant, data, now)
            if path == "/v1/pages/readings":
                answer = pages.take_readings(self.store, tenant, pages.check_readings(data), now)
                try:
                    told = self.store.tell_broken_bindings(tenant, now)
                except Exception as failure:  # noqa: BLE001 - a notice that cannot be made never fails the readings
                    told = None
                    self.log(event="page_bindings", decision="failed", tenant=tenant.slug, reason=type(failure).__name__)
                if told:
                    self.log(event="page_bindings", decision="told", tenant=tenant.slug, **told)
                self.log(event="page_readings", decision="taken", writer=writer.name, tenant=tenant.slug, readings=len(answer["results"]))
                return 200, answer
        except pages.Invalid as invalid:
            return 400, error("bad_request", invalid.reason)
        return NOT_FOUND

    def whose(self, authorization: str | None) -> Writer | None:
        match = _BEARER_WRITER_RE.fullmatch(authorization or "")
        if match is None:
            return None
        offered, found = match.group(1).encode("ascii"), None
        for writer in self.config.writers:
            held = read_token(writer.token_file)
            if held is not None and hmac.compare_digest(held, offered) and found is None:
                found = writer
        return found

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b""):
        path, _, query = target.partition("?")
        routes = dict(WRITER_ROUTES)
        order_done = re.fullmatch(r"/v1/ghost/orders/(cho_[0-9a-hjkmnp-tv-z]{26})/done", path)
        note = re.fullmatch(r"/v1/ghost/notes/(msg_[0-9a-hjkmnp-tv-z]{26})/(delivered|read|reply)", path)
        said = re.fullmatch(r"/v1/directions/(dir_[0-9a-hjkmnp-tv-z]{26})/outcome", path)
        chose = re.fullmatch(r"/v1/choices/(cho_[0-9a-hjkmnp-tv-z]{26})/outcome", path)
        posted = re.fullmatch(r"/v1/notify/out/([1-9][0-9]{0,18})/result", path)
        undone = re.fullmatch(r"/v1/mail/undo/(mud_[0-9a-f]{24})/done", path)
        desk_said = re.fullmatch(r"/v1/desk/requests/(dsr_[0-9a-f]{24})/state", path)
        decided = re.fullmatch(r"/v1/mail/decisions/(mpr_[0-9a-f]{24})/done", path)
        tested = re.fullmatch(r"/v1/notify/test/([1-9][0-9]{0,18})", path)
        meant = re.fullmatch(r"/v1/learn/lessons/(lsn_[0-9a-hjkmnp-tv-z]{26})/meaning", path)
        # An answer to a message in a channel: the lead's, or the named ghost's through its grant.
        answered = re.fullmatch(r"/v1/(ghost/)?directions/(dir_[0-9a-hjkmnp-tv-z]{26})/answer", path)
        route = (f"/v1/ghost/notes/{{id}}/{note.group(2)}" if note else "/v1/directions/{id}/outcome" if said else "/v1/choices/{id}/outcome" if chose
                 else "/v1/learn/lessons/{id}/meaning" if meant else path)
        if answered:
            route = "/v1/ghost/directions/{id}/answer" if answered.group(1) else "/v1/directions/{id}/answer"
            routes[route] = "POST"
        if order_done:
            route = "/v1/ghost/orders/{id}/done"
        if posted:
            route = "/v1/notify/out/{id}/result"
        if undone:
            route = "/v1/mail/undo/{id}/done"
            routes[route] = "POST"
        if desk_said:
            route = "/v1/desk/requests/{id}/state"
            routes[route] = "POST"
        if decided:
            route = "/v1/mail/decisions/{id}/done"
            routes[route] = "POST"
        if tested:
            route = "/v1/notify/test/{id}"
            routes[route] = "GET"
        if note or said or chose or order_done or meant or posted:
            routes[route] = "POST"
        if route not in routes:
            return NOT_FOUND
        if method != routes[route]:
            return NOT_ALLOWED
        writer = self.whose(headers.get("authorization"))
        if writer is None:
            self.log(event="append", decision="refused", reason="unknown_writer", remote=remote, bytes=len(body), route=route)
            return FORBIDDEN
        wanted = {"/v1/append": ("relay", "lead", "ghost", "connect"), "/v1/ghost/inbox": ("ghost",), "/v1/resolutions": ("lead",),
                  # The lead answers a ghost's question (docs/sessions.md, "The lead answers").
                  "/v1/questions": ("lead",), "/v1/questions/answer": ("lead",), "/v1/coordinate": ("lead",),
                  # The tick, through the broker's relay: which parked runs' questions are settled (docs/how-it-works.md, "A parked run").
                  "/v1/questions/state": ("relay",), "/v1/relay/answer": ("bridge",),
                  "/v1/ghost/send": ("ghost",), "/v1/ghost/notes/{id}/delivered": ("ghost",), "/v1/ghost/transcript": ("ghost",),
                  "/v1/ghost/notes/{id}/read": ("ghost",), "/v1/ghost/notes/{id}/reply": ("ghost",),
                  "/v1/ghost/orders": ("ghost",), "/v1/ghost/orders/{id}/done": ("ghost",),
                  "/v1/ghost/wheel/in": ("ghost",), "/v1/ghost/wheel/out": ("ghost",), "/v1/ghost/wheel/state": ("ghost",),
                  "/v1/publish/queue": ("publisher",), "/v1/publish/page": ("publisher",), "/v1/publish/opened": ("publisher",),
                  "/v1/publish/done": ("publisher",), "/v1/publish/removed": ("publisher",), "/v1/feedback": ("lead",), "/v1/directions": ("lead",),
                  "/v1/directions/{id}/outcome": ("lead",),
                  # Messages in a channel (docs/sessions.md, "Messages in a channel"): the lead's posts and answers,
                  # and a ghost's or a job's through its session grant.
                  "/v1/posts": ("lead",), "/v1/directions/{id}/answer": ("lead",), "/v1/reactions": ("lead",),
                  "/v1/ghost/post": ("ghost",), "/v1/ghost/directions/{id}/answer": ("ghost",), "/v1/ghost/reaction": ("ghost",),
                  # The tick, through the broker's relay: what each scheduled run did, in the jobs channel (docs/sessions.md, "The jobs channel").
                  "/v1/job-posts": ("relay",),
                  # A code-carrying step's diff, from the tick through the broker's relay (docs/sessions.md, "A step's diff").
                  "/v1/diffs": ("relay",),
                  # The tick, through the broker's relay: the ghosts' work in the line channels, and the cards' edges
                  # (docs/sessions.md, "Work in the channels", "Card edges"); a ghost's own edge and its card's edges through its grant.
                  "/v1/work-posts": ("relay",), "/v1/edges": ("relay",), "/v1/ghost/edge": ("ghost",), "/v1/ghost/edges": ("ghost",),
                  # The link graph (docs/sessions.md, "Links"; the related change): the tick's links through the broker's relay, and VECTOR's.
                  "/v1/links": ("relay", "lead"),
                  # The engine's ledgers, from the session store's run through the broker's relay, and read back by it and the
                  # tick (docs/sessions.md, "The ledgers in the store"; the related change).
                  "/v1/ledger/lines": ("relay",), "/v1/ledger/read": ("relay",),
                  # The control repository's completed runs and their jobs, kept once (docs/sessions.md, "Runs kept once").
                  "/v1/runs/keep": ("relay",), "/v1/runs/read": ("relay",),
                  # A person's choices on cards, for the tick through the broker's relay (docs/sessions.md, "Choices").
                  "/v1/choices": ("relay",), "/v1/choices/{id}/outcome": ("relay",),
                  # An allowed actor's comment on a ticket, as a steer to its work (docs/sessions.md, "Comments that steer").
                  "/v1/steers": ("relay",),
                  # The purpose lines' words, for the lead (docs/sessions.md, "Purpose").
                  "/v1/purpose/due": ("lead",), "/v1/purpose": ("lead",), "/v1/lines": ("lead",), "/v1/lines/change": ("lead",),
                  # The lead's learning of the owner's answers (docs/sessions.md, "Learning").
                  "/v1/learn/cards": ("lead",), "/v1/learn/predictions": ("lead",), "/v1/learn/lessons": ("lead",),
                  "/v1/learn/lessons/{id}/meaning": ("lead",), "/v1/learn/kinds": ("lead",), "/v1/learn/offer": ("lead",),
                  # What changed in the company, metadata only: the broker rings the tick's bell from it, the lead wakes on it.
                  "/v1/changes/stream": ("relay", "lead"),
                  # Pages (docs/pages.md): the desk makes and reads them through its
                  # session grant; the broker reads the sources pages want.
                  "/v1/ghost/page": ("ghost",), "/v1/ghost/page/live": ("ghost",), "/v1/ghost/pages": ("ghost",), "/v1/ghost/page/link": ("ghost",),
                  "/v1/ghost/page/get": ("ghost",), "/v1/ghost/page/group": ("ghost",), "/v1/ghost/page/item": ("ghost",),
                  "/v1/ghost/page/owner": ("ghost",), "/v1/ghost/page/comment": ("ghost",), "/v1/ghost/page/comments": ("ghost",),
                  "/v1/ghost/page/shown": ("ghost",),
                  # VECTOR's desk sets the company's icon from the asset library, through the broker (docs/sessions.md, "The company's icon").
                  "/v1/ghost/icon": ("ghost",),
                  # The highlights schedule, through its grant: the pieces that moved, and its words for them (docs/sessions.md, "Progress").
                  "/v1/ghost/progress": ("ghost",),
                  "/v1/pages/wanted": ("relay",), "/v1/pages/readings": ("relay",), "/v1/pages/linked": ("relay",),
                  # Which ledger lines it holds already, so the tick sends only new ones (docs/sessions.md, "Held lines").
                  "/v1/held": ("relay",),
                  # An owners-only job's digest, from its own run through the broker (docs/schedules.md, "Owners only").
                  "/v1/schedule/digest": ("relay",),
                  # A scheduled job's window of the owners' feedback, through the broker (docs/schedules.md, "The roadmap planner").
                  "/v1/schedule/feedback": ("relay",),
                  # The founders' notices out to Slack or Discord: the broker takes them and says what it made of each.
                  "/v1/notify/out": ("relay",), "/v1/notify/out/{id}/result": ("relay",),
                  # A founder's test message on a named channel, through the connections receiver (docs/connections.md, "A test message").
                  "/v1/notify/test": ("connect",), "/v1/notify/test/{id}": ("connect",),
                  # An owner's Undo of a mail act, for the broker to run, and how it went (docs/sessions.md, "The mailbox").
                  "/v1/mail/undo": ("relay",), "/v1/mail/undo/{id}/done": ("relay",),
                  # An owner's start or stop of VECTOR's desk, for the broker to carry out, and how it went (docs/desk.md,
                  # "Start and stop from the app").
                  "/v1/desk/requests": ("relay",), "/v1/desk/requests/{id}/state": ("relay",),
                  # An owner's answer to the mail keeper's filter proposal, for the broker to take, and how it went.
                  "/v1/mail/decisions": ("relay",), "/v1/mail/decisions/{id}/done": ("relay",)}
        if writer.profile not in wanted[route]:
            self.log(event="append", decision="refused", reason="route_not_for_this_writer", writer=writer.name, remote=remote, route=route)
            return FORBIDDEN
        if writer.profile == "bridge":
            return self._relay(writer, remote, body)
        if writer.profile == "publisher":
            return self._publisher(writer, route, body)
        if writer.profile in ("relay", "ghost", "connect"):
            # The connections receiver serves every company it is configured
            # for, each founder's change for that founder's company.
            slug = headers.get("session-tenant", "")
            if slug not in writer.tenants:
                self.log(event="append", decision="refused", reason="tenant_not_for_this_writer", writer=writer.name, remote=remote)
                return FORBIDDEN
        else:
            if "session-tenant" in headers and headers["session-tenant"] != writer.tenants[0]:
                self.log(event="append", decision="refused", reason="tenant_not_for_this_writer", writer=writer.name, remote=remote)
                return FORBIDDEN
            slug = writer.tenants[0]
        tenant = self.config.tenants[slug]
        if path == "/v1/coordinate":
            import coordination
            return BAD_REQUEST if query else coordination.handle(self, writer, tenant, body)
        if path == "/v1/changes/stream":
            return self._changes_stream(writer, tenant, query, headers, remote)
        if path == "/v1/desk/requests":
            if query:
                return BAD_REQUEST
            answer = self.store.desk_pending(tenant)
            if answer["requests"]:
                self.log(event="desk_request", decision="listed", writer=writer.name, tenant=tenant.slug, pending=len(answer["requests"]))
            return 200, answer
        if desk_said:
            try:
                data = json_object(body, depth=3)
            except ValueError:
                return BAD_REQUEST
            answer = self.store.desk_request_state(tenant, desk_said.group(1), data)
            self.log(event="desk_request", decision=(data.get("state") if answer[0] == 200 else "refused"), writer=writer.name, tenant=tenant.slug)
            return answer
        if path == "/v1/mail/undo":
            if query:
                return BAD_REQUEST
            answer = self.store.mail_pending(tenant)
            self.log(event="mail_undo", decision="listed", writer=writer.name, tenant=tenant.slug, pending=len(answer["undo"]))
            return 200, answer
        if undone:
            try:
                data = json_object(body, depth=3)
            except ValueError:
                return BAD_REQUEST
            answer = self.store.mail_done(tenant, undone.group(1), data)
            self.log(event="mail_undo", decision="done" if answer[0] == 200 else "refused", writer=writer.name, tenant=tenant.slug)
            return answer
        if path == "/v1/mail/decisions":
            if query:
                return BAD_REQUEST
            answer = self.store.mail_decisions(tenant)
            self.log(event="mail_decision", decision="listed", writer=writer.name, tenant=tenant.slug, pending=len(answer["decisions"]))
            return 200, answer
        if decided:
            try:
                data = json_object(body, depth=3)
            except ValueError:
                return BAD_REQUEST
            answer = self.store.mail_decision_done(tenant, decided.group(1), data)
            self.log(event="mail_decision", decision="done" if answer[0] == 200 else "refused", writer=writer.name, tenant=tenant.slug)
            return answer
        if path == "/v1/notify/out":
            q = _query(query, {"wait", "company", "held"})
            wait = _number((q or {}).get("wait"), 0, MAX_WAIT_SECONDS, 0)
            if q is None or wait is None:
                return BAD_REQUEST
            # The broker's word (a broker from before it says nothing): the
            # company's channels, and which of them it holds an address for.
            company, held = check_channel_list(q.get("company")), check_channel_list(q.get("held"))
            if company is None or held is None or set(held) - set(company):
                return BAD_REQUEST
            if "company" in q:
                self.store.notify_held(tenant, company, held)
            deadline = time.monotonic() + wait
            while True:
                messages = self.store.notify_take(tenant)
                if messages or time.monotonic() >= deadline:
                    self.log(event="notify", decision="taken", writer=writer.name, tenant=tenant.slug, messages=len(messages))
                    # `channels`: each channel's health as the store keeps it.
                    return 200, {"schema": SCHEMA, "messages": messages, "channels": self.store.notify_channels(tenant)}
                self.sleep(2.0)
        if posted:
            try:
                data = json_object(body, depth=3)
            except ValueError:
                return BAD_REQUEST
            if (set(data) - {"state", "error", "channels"} or data.get("state") not in ("sent", "failed")
                    or (data.get("error") is not None and not (isinstance(data["error"], str) and re.fullmatch(r"[a-z0-9_:]{1,60}", data["error"])))):
                return BAD_REQUEST
            channels = check_channels(data.get("channels"))
            if channels is None:
                return BAD_REQUEST
            answer = self.store.notify_result(tenant, int(posted.group(1)), data["state"], data.get("error"), channels)
            if answer[0] == 200 and channels and answer[1].get("status") != "kept":
                self.store.notify_channel_result(tenant, channels)
            self.log(event="notify", decision="result", writer=writer.name, tenant=tenant.slug, out=int(posted.group(1)), state=data["state"],
                     error=data.get("error"))
            return answer
        if path == "/v1/links":
            # Links into the company's graph (docs/sessions.md, "Links"): the tick's or VECTOR's (`lead`).
            try:
                found = links_mod.check_links(json_object(body, depth=5))
            except (ValueError, links_mod.Invalid) as problem:
                return 400, error("bad_request", getattr(problem, "reason", "bad_request"))
            by_kind, by_id = ("lead", "vector") if writer.profile == "lead" else ("tick", None)
            answer = self.store.add_links(tenant, found, by_kind, by_id)
            self.log(event="links", decision="taken", writer=writer.name, tenant=tenant.slug, links=len(found),
                     linked=sum(1 for r in answer["results"] if r["result"] == "linked"))
            return 200, answer
        if path == "/v1/diffs":
            # Each step's diff, after its event (docs/sessions.md, "A step's diff"; the related change).
            try:
                data = json_object(body, depth=10)
            except ValueError:
                return BAD_REQUEST
            diffs = check_diffs(data)
            if diffs is None:
                return BAD_REQUEST
            answer = self.store.store_diffs(tenant, diffs)
            self.log(event="diffs", decision="taken", writer=writer.name, tenant=tenant.slug, diffs=len(diffs),
                     kept=sum(1 for r in answer["results"] if r["result"] == "kept"))
            return 200, answer
        if path in ("/v1/work-posts", "/v1/edges"):
            # The ghosts' work in the line channels and the cards' edges, from the tick
            # (docs/sessions.md, "Work in the channels", "Card edges").
            try:
                data = json_object(body, depth=6)
            except ValueError:
                return BAD_REQUEST
            if path == "/v1/work-posts":
                posts = channelwork.check_work_posts(data, self.config.ghost_ids, _words)
                if posts is None:
                    return BAD_REQUEST
                return 200, self.store.work_posts(tenant, posts)
            edges = channelwork.check_edges(data, _words)
            if edges is None:
                return BAD_REQUEST
            return 200, self.store.put_edges(tenant, edges)
        if path == "/v1/ledger/lines":
            # The engine's ledgers' lines (docs/sessions.md, "The ledgers in the store"; the related change).
            try:
                data = json_object(body, depth=4)
            except ValueError:
                return BAD_REQUEST
            batch = check_ledger_lines(data)
            if batch is None:
                return BAD_REQUEST
            answer = self.store.keep_ledger_lines(tenant, batch)
            counts: dict = {}
            for result in answer["results"]:
                counts[result["result"]] = counts.get(result["result"], 0) + 1
            self.log(event="ledger", decision="taken", writer=writer.name, tenant=tenant.slug, ledger=batch["ledger"], lines=len(batch["lines"]),
                     checked=batch["check"] is not None, **counts)
            return 200, answer
        if path in ("/v1/runs/keep", "/v1/runs/read"):
            # The control repository's completed runs and their jobs (docs/sessions.md, "Runs kept once").
            try:
                data = json_object(body or b"{}", depth=7)
            except ValueError:
                return BAD_REQUEST
            if path == "/v1/runs/keep":
                batch = check_runs_keep(data)
                if batch is None:
                    return BAD_REQUEST
                answer = self.store.keep_runs(tenant, batch)
            else:
                ask = check_runs_read(data)
                if ask is None or query:
                    return BAD_REQUEST
                answer = self.store.read_runs(tenant, ask)
            self.log(event="runs", decision=path.rsplit("/", 1)[1], writer=writer.name, tenant=tenant.slug,
                     count=len(answer.get("results") or answer.get("runs") or []))
            return 200, answer
        if path == "/v1/ledger/read":
            try:
                data = json_object(body or b"{}", depth=2)
            except ValueError:
                return BAD_REQUEST
            ask = check_ledger_read(data)
            if ask is None or query:
                return BAD_REQUEST
            answer = self.store.read_ledger(tenant, ask)
            self.log(event="ledger", decision="read", writer=writer.name, tenant=tenant.slug, ledger=ask["ledger"], lines=len(answer["lines"]),
                     keys_only=ask["keys_only"])
            return 200, answer
        if path == "/v1/job-posts":
            # What each scheduled run did, from the tick (docs/sessions.md, "The jobs channel").
            try:
                data = json_object(body, depth=5)
            except ValueError:
                return BAD_REQUEST
            posts = check_job_posts(data)
            if posts is None:
                return BAD_REQUEST
            answer = self.store.job_posts(tenant, posts)
            self.log(event="job_posts", decision="taken", writer=writer.name, tenant=tenant.slug, posts=len(posts),
                     posted=sum(1 for r in answer["results"] if r["result"] == "posted"))
            return 200, answer
        if path == "/v1/notify/test":
            try:
                data = json_object(body, depth=2)
            except ValueError:
                return BAD_REQUEST
            if (set(data) - {"schema", "channel", "by"} or not (isinstance(data.get("channel"), str) and _CHANNEL_RE.fullmatch(data["channel"]))
                    or not (isinstance(data.get("by"), str) and _SUB_RE.fullmatch(data["by"]))):
                return BAD_REQUEST
            if dict(tenant.members).get(data["by"]) != "owner":
                return 403, error("forbidden", "only an owner of the company asks for a test")
            return self.store.notify_test(tenant, data["channel"], data["by"])
        if tested:
            if query:
                return BAD_REQUEST
            return self.store.notify_test_result(tenant, int(tested.group(1)), datetime.now(timezone.utc))
        anchor = None
        if writer.profile == "ghost":
            # The one session this grant may touch, as the broker bound it.
            anchor = headers.get("session-anchor", "")
            if not ids.valid_anchor(anchor) or anchor.split(":", 1)[0] not in PROFILES["ghost"]["anchors"]:
                self.log(event="append", decision="refused", reason="no_session_anchor", writer=writer.name, remote=remote)
                return FORBIDDEN
        # The run and attempt the broker's grant names (`Session-Run`), when
        # the broker sends it: notes go to one run, and a run that calls in
        # is working now (docs/sessions.md, "A note to a running ghost").
        run = headers.get("session-run") if writer.profile == "ghost" else None
        if run is not None and not _RUN_RE.fullmatch(run):
            return BAD_REQUEST
        try:
            if run is not None:
                self.store.ghost_seen(tenant, ids.session_id(tenant.id, anchor), run)
            if path == "/v1/ghost/reaction":
                as_ = headers.get("session-as", "ghost")
                if as_ not in ("ghost", "job"):
                    return BAD_REQUEST
                try:
                    checked = check_reaction(json_object(body, depth=3), agent=True)
                except ValueError:
                    checked = None
                if checked is None:
                    return BAD_REQUEST
                ghost = self.store.session_ghost(tenant, ids.session_id(tenant.id, anchor)) if as_ == "ghost" else None
                if as_ == "ghost" and not ghost:
                    return 403, error("forbidden", "this run's session has no ghost on it")
                return self.store.react(tenant, {"kind": as_, "id": ghost if as_ == "ghost" else anchor}, checked)
            if path in ("/v1/ghost/edge", "/v1/ghost/edges"):
                # A dependency a ghost found on its own card, and its card's edges for its brief (docs/sessions.md, "Card edges").
                if headers.get("session-as", "ghost") != "ghost":
                    return 403, error("forbidden", "a scheduled job has no card")
                ghost = self.store.session_ghost(tenant, ids.session_id(tenant.id, anchor))
                if not ghost:
                    return 403, error("forbidden", "this run's session has no ghost on it")
                try:
                    data = json_object(body or b"{}", depth=4)
                except ValueError:
                    return BAD_REQUEST
                if path == "/v1/ghost/edges":
                    if set(data) - {"schema"}:
                        return BAD_REQUEST
                    session_id = ids.session_id(tenant.id, anchor)
                    return 200, {"schema": SCHEMA, "edges": self.store.card_edges(tenant, [session_id]).get(session_id, [])}
                checked = channelwork.check_ghost_edge(data, _words)
                if checked is None:
                    return BAD_REQUEST
                return self.store.ghost_edge(tenant, anchor, ghost, checked)
            if path == "/v1/ghost/post" or (answered and answered.group(1)):
                # A ghost at work, or a scheduled job's run (the broker says which: `Session-As`), through its grant.
                as_ = headers.get("session-as", "ghost")
                if as_ not in ("ghost", "job") or (answered and as_ != "ghost"):
                    return BAD_REQUEST
                try:
                    data = json_object(body, depth=4)
                except ValueError:
                    return BAD_REQUEST
                # Which ghost: the one the store has on this run's session (`ghost.assigned`), never the body's word.
                ghost = self.store.session_ghost(tenant, ids.session_id(tenant.id, anchor)) if as_ == "ghost" else None
                if as_ == "ghost" and not ghost:
                    return 403, error("forbidden", "this run's session has no ghost on it")
                checked = check_post(data) if path == "/v1/ghost/post" else check_answer(data)
                if checked is None:
                    return BAD_REQUEST
                by = {"kind": as_, "id": ghost if as_ == "ghost" else anchor, "ghost": ghost}
                return (self.store.post_to_channel(tenant, by, checked) if path == "/v1/ghost/post"
                        else self.store.answer_direction(tenant, by, answered.group(2), checked))
            if path == "/v1/ghost/progress":
                # A scheduled job's run only (the broker says so: `Session-As: job`), never a ghost at work.
                if headers.get("session-as") != "job":
                    return 403, error("forbidden", "the highlights are a scheduled job's")
                try:
                    data = json_object(body or b"{}", depth=6)
                except ValueError:
                    return BAD_REQUEST
                now = datetime.now(timezone.utc)
                if not data or set(data) <= {"schema"}:
                    return 200, progress_mod.moved(self.store.pool, tenant, now)
                status, answer = progress_mod.save_highlights(self.store.pool, tenant, data, f"job:{anchor}", now)
                self.log(event="progress_highlights", decision="saved" if status == 200 else "refused", writer=writer.name, tenant=tenant.slug,
                         saved=len(answer.get("saved") or []), refused=len(answer.get("refused") or []))
                return status, answer
            if path == "/v1/ghost/icon":
                # The company's icon, set by VECTOR's desk only (never a ghost at work): the first fill from the asset library.
                if headers.get("session-as", "vector") != "vector":
                    return 403, error("forbidden", "VECTOR's desk sets the company's icon; a ghost at work does not")
                try:
                    data = json_object(body, depth=3)
                except ValueError:
                    return BAD_REQUEST
                return self.store.set_icon(tenant, {"kind": "vector", "id": anchor}, data)
            if path.startswith("/v1/ghost/page") or path.startswith("/v1/pages/"):
                # Who calls through the grant, as the broker says: VECTOR's desk, or a ghost at work (docs/pages.md, "Ghosts and pages").
                as_ = headers.get("session-as", "vector") if writer.profile == "ghost" else "vector"
                if as_ not in ("vector", "ghost"):
                    return BAD_REQUEST
                return self._pages(writer, tenant, anchor, path, body, run, as_)
            if path == "/v1/ghost/inbox":
                return self._ghost_inbox(tenant, anchor, query, run)
            if path == "/v1/ghost/send":
                return self._ghost_send(writer, tenant, anchor, body)
            if path == "/v1/ghost/transcript":
                return self._ghost_transcript(writer, tenant, anchor, body)
            if path == "/v1/ghost/orders":
                q = _query(query, {"wait", "wheel"})
                wait = _number((q or {}).get("wait"), 0, MAX_WAIT_SECONDS, 0)
                until = _number((q or {}).get("wheel"), 1, 2 ** 40, None) if (q or {}).get("wheel") else None
                if q is None or wait is None or (q.get("wheel") and (until is None or run is None)):
                    return BAD_REQUEST
                session_id = ids.session_id(tenant.id, anchor)
                if until is not None:
                    # The broker passes `wheel` only for a business its own
                    # switch lists: this run can hand over its terminal, until then.
                    self.store.wheels.mark_ready(tenant.id, session_id, run, float(until))
                deadline = time.monotonic() + wait
                while True:
                    page = self.store.ghost_orders(tenant, session_id)
                    wheel = self.store.wheels.for_run(tenant.id, session_id, run) if until is not None else None
                    if wheel is not None:
                        page["wheel"] = wheel
                    if (page["orders"] or (wheel is not None and wheel["act"] and self.store.wheels.first_telling(tenant.id, session_id, wheel["epoch"],
                                                                                                     wheel["state"]))
                            or time.monotonic() >= deadline):
                        return 200, page
                    self.sleep(1.0)
            if path.startswith("/v1/ghost/wheel/"):
                return self._ghost_wheel(tenant, ids.session_id(tenant.id, anchor), path, query, body, run)
            if order_done:
                try:
                    data = json_object(body, depth=1)
                except ValueError:
                    return BAD_REQUEST
                if set(data) != {"line"} or not isinstance(data["line"], str) or not data["line"].strip() or len(data["line"]) > 300:
                    return BAD_REQUEST
                return self.store.ghost_order_done(tenant, ids.session_id(tenant.id, anchor), order_done.group(1),
                                                   _clean_line(redact(data["line"]), 300, "line"), run)
            if note:
                session_id = ids.session_id(tenant.id, anchor)
                if note.group(2) == "delivered":
                    answer = self.store.ghost_delivered(tenant, session_id, note.group(1), run)
                elif note.group(2) == "read":
                    answer = self.store.ghost_read(tenant, session_id, note.group(1), run)
                else:
                    data = check_reply(body)
                    if data is None:
                        return BAD_REQUEST
                    answer = self.store.ghost_reply(tenant, session_id, note.group(1), data, run)
                self.log(event="message", decision=note.group(2) if answer[0] == 200 else "refused", writer=writer.name, tenant=slug)
                return answer
            if path == "/v1/steers":
                return self._steers(writer, tenant, body)
            if path == "/v1/schedule/digest":
                return self._schedule_digest(writer, tenant, query, body)
            if path == "/v1/schedule/feedback":
                return self._schedule_feedback(writer, tenant, query, body)
            if path == "/v1/held":
                # {"adapter": "gh-ledger", "keys": [...]}: which of these ledger
                # lines the store holds already. A ledger line's key is its
                # comment's own id, so a held line never needs sending again.
                try:
                    data = json_object(body or b"{}", depth=2)
                except ValueError:
                    return BAD_REQUEST
                keys = data.get("keys")
                if (query or set(data) != {"adapter", "keys"} or data.get("adapter") not in HELD_ADAPTERS or not isinstance(keys, list)
                        or len(keys) > MAX_HELD_KEYS or not all(isinstance(k, str) and 0 < len(k) <= 200 for k in keys)):
                    return BAD_REQUEST
                return 200, self.store.held_keys(tenant, data["adapter"], keys)
            if path == "/v1/choices":
                # A POST with {after, limit}: the broker's relay sends only POSTs.
                try:
                    data = json_object(body or b"{}", depth=1)
                except ValueError:
                    return BAD_REQUEST
                after, limit = data.get("after", 0), data.get("limit", 50)
                if (query or set(data) - {"after", "limit"} or not _whole(after) or not _whole(limit) or not 0 <= after < 2 ** 62
                        or not 1 <= limit <= 100):
                    return BAD_REQUEST
                return 200, self.store.tick_choices(tenant, after, limit)
            if chose:
                try:
                    data = json_object(body, depth=2)
                except ValueError:
                    return BAD_REQUEST
                # `url`: the pull request a change to a scheduled job was made in.
                if (set(data) - {"url"} != {"state", "line"} or data.get("state") not in ("done", "refused") or not isinstance(data.get("line"), str)
                        or not data["line"].strip() or len(data["line"]) > 200
                        or (data.get("url") is not None and not (isinstance(data["url"], str)
                                                                 and re.fullmatch(r"https://[!-~]{1,600}", data["url"])))):
                    return BAD_REQUEST
                data["line"] = _clean_line(redact(data["line"]), 200, "line")
                return self.store.choice_outcome(tenant, chose.group(1), data)
            if path in ("/v1/learn/cards", "/v1/learn/lessons", "/v1/learn/kinds"):
                q = _query(query, {"limit", "pending", "window", "percent"})
                if q is None:
                    return BAD_REQUEST
                limit = _number(q.get("limit"), 1, 50, 10)
                window, percent = _number(q.get("window"), 10, 500, 30), _number(q.get("percent"), 80, 100, 95)
                if limit is None or window is None or percent is None or q.get("pending", "true") not in ("true", "false"):
                    return BAD_REQUEST
                if path == "/v1/learn/cards":
                    return 200, self.store.learn_cards(tenant, limit)
                if path == "/v1/learn/lessons":
                    return 200, self.store.learn_lessons(tenant, q.get("pending", "true") == "true", limit)
                return 200, self.store.learn_kinds(tenant, window, percent)
            if path in ("/v1/learn/predictions", "/v1/learn/offer") or meant:
                try:
                    data = json_object(body, depth=1)
                except ValueError:
                    return BAD_REQUEST
                if meant:
                    if set(data) != {"meaning"} or not isinstance(data["meaning"], str) or not data["meaning"].strip():
                        return BAD_REQUEST
                    try:
                        return self.store.learn_meaning(tenant, meant.group(1), _clean_line(redact(data["meaning"]), 200, "meaning"))
                    except Invalid:
                        return BAD_REQUEST
                if path == "/v1/learn/predictions":
                    if (set(data) != {"card_key", "choice", "why"} or not isinstance(data["card_key"], str) or not _CARD_KEY_RE.fullmatch(data["card_key"])
                            or not isinstance(data["choice"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,23}", data["choice"])
                            or not isinstance(data["why"], str) or not data["why"].strip()):
                        return BAD_REQUEST
                    try:
                        data["why"] = _clean_line(redact(data["why"]), 300, "why")
                    except Invalid:
                        return BAD_REQUEST
                    return self.store.learn_predict(tenant, data)
                if (set(data) != {"kind", "min_answers", "agreement_percent"} or not isinstance(data["kind"], str) or not _KIND_RE.fullmatch(data["kind"])
                        or not _whole(data["min_answers"]) or not _whole(data["agreement_percent"]) or not 10 <= data["min_answers"] <= 500):
                    return BAD_REQUEST
                return self.store.learn_offer(tenant, writer, data)
            if path == "/v1/lines":
                # The steward's view: every line with its people and who has work on it (docs/sessions.md, "Lines of work").
                if query:
                    return BAD_REQUEST
                return 200, {"schema": SCHEMA, **lines.steward_view(self.store, tenant, datetime.now(timezone.utc))}
            if path == "/v1/lines/change":
                # The lead agent as the line's steward: it acts by default, says why, and a person can Undo it.
                try:
                    data = json_object(body, depth=2)
                except ValueError:
                    return BAD_REQUEST
                if (set(data) != {"line", "person", "action", "why", "rule"} or data["action"] not in ("add", "remove", "flag", "unflag")
                        or not isinstance(data["person"], str) or not isinstance(data["line"], str) or not lines.LINE_RE.fullmatch(data["line"])
                        or not isinstance(data["why"], str) or not isinstance(data["rule"], str)):
                    return BAD_REQUEST
                by_name = {n.lower(): s for s, own in (tenant.tracker_names or ()) for n in own}
                ghost = data["person"].removeprefix("ghost:")
                sub = (by_name.get(data["person"].lower()) or self.store.sub_of_ref(tenant, data["person"])
                       or (f"ghost:{ghost}" if ghost in self.config.ghost_ids else None))
                if sub is None:
                    return 400, error("bad_request", "not one of the company's people (a tracker name or a person_id)")
                answer = self.store.line_change(tenant, {"kind": "steward", "id": f"lead:{writer.name}"}, data["line"], data["action"],
                                                {"sub": sub, "why": data["why"], "rule": data["rule"]})
                self.log(event="line", decision="changed" if answer[0] == 200 else "refused", writer=writer.name, tenant=tenant.slug, status=answer[0])
                return answer
            if path == "/v1/purpose/due":
                q = _query(query, {"limit"})
                limit = _number((q or {}).get("limit"), 1, 50, 10)
                if q is None or limit is None:
                    return BAD_REQUEST
                return 200, self.store.purpose_due(tenant, limit)
            if path == "/v1/purpose":
                try:
                    data = json_object(body, depth=1)
                except ValueError:
                    return BAD_REQUEST
                if (set(data) != {"session_id", "source_seq", "goal", "state", "stage"} or not isinstance(data["session_id"], str)
                        or not _SES_RE.fullmatch(data["session_id"]) or not _whole(data["source_seq"]) or not _whole(data["stage"])
                        or not isinstance(data["goal"], str) or not isinstance(data["state"], str)):
                    return BAD_REQUEST
                try:
                    data["goal"], data["state"] = _clean_line(data["goal"], 200, "goal"), _clean_line(data["state"], 200, "state")
                except Invalid:
                    return BAD_REQUEST
                return self.store.purpose_words(tenant, data)
            if path == "/v1/questions":
                q = _query(query, {"limit", "rules"})
                limit = _number((q or {}).get("limit"), 1, 50, 20)
                rules = _number((q or {}).get("rules"), 0, 1000, 0)
                if q is None or limit is None or rules is None:
                    return BAD_REQUEST
                return 200, self.store.lead_questions(tenant, limit, rules)
            if path == "/v1/questions/state":
                try:
                    data = json_object(body or b"{}", depth=2)
                except ValueError:
                    return BAD_REQUEST
                days = data.get("days")
                if query or set(data) != {"days"} or not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= SETTLED_DAYS:
                    return BAD_REQUEST
                return 200, self.store.question_states(tenant, days)
            if path == "/v1/questions/answer":
                try:
                    data = json_object(body or b"{}", depth=4)
                except ValueError:
                    return BAD_REQUEST
                answer = self.store.lead_answer(tenant, data)
                self.log(event="lead_answer", decision=str(answer[0]), writer=writer.name, tenant=tenant.slug,
                         note=(answer[1] or {}).get("status") if isinstance(answer[1], dict) else None)
                return answer
            if path in ("/v1/resolutions", "/v1/feedback", "/v1/directions"):
                q = _query(query, {"after", "limit"})
                after, limit = _number((q or {}).get("after"), 0, 2 ** 62, 0), _number((q or {}).get("limit"), 1, 500, 100)
                if q is None or after is None or limit is None:
                    return BAD_REQUEST
                read = {"/v1/resolutions": self.store.resolutions, "/v1/feedback": self.store.lead_feedback,
                        "/v1/directions": self.store.lead_directions}[path]
                return 200, read(tenant, after, limit)
            if said:
                try:
                    data = json_object(body, depth=3)
                except ValueError:
                    return BAD_REQUEST
                if (set(data) - {"state", "outcome", "line", "request_id"} or data.get("state") not in ("read", "answered")
                        or (data.get("outcome") is not None and not (isinstance(data["outcome"], str) and re.fullmatch(r"[a-z]{1,20}", data["outcome"])))
                        or (data.get("line") is not None and not (isinstance(data["line"], str) and len(data["line"]) <= 600))
                        or (data.get("request_id") is not None and not (isinstance(data["request_id"], str)
                                                                        and re.fullmatch(r"[0-9a-f]{32}", data["request_id"])))):
                    return BAD_REQUEST
                if data.get("line") is not None:
                    data["line"] = _clean_line(redact(data["line"]), 600, "line") if data["line"].strip() else None
                return self.store.direction_outcome(tenant, said.group(1), data)
            if path == "/v1/reactions":
                try:
                    checked = check_reaction(json_object(body, depth=3), agent=True)
                except ValueError:
                    checked = None
                return BAD_REQUEST if checked is None else self.store.react(tenant, {"kind": "vector", "id": "vector"}, checked)
            if path == "/v1/posts" or (answered and not answered.group(1)):
                try:
                    data = json_object(body, depth=4)
                except ValueError:
                    return BAD_REQUEST
                checked = check_post(data) if path == "/v1/posts" else check_answer(data)
                if checked is None:
                    return BAD_REQUEST
                vector = {"kind": "vector", "id": "vector"}
                return (self.store.post_to_channel(tenant, vector, checked) if path == "/v1/posts"
                        else self.store.answer_direction(tenant, vector, answered.group(2), checked))
        except Busy:
            return UNAVAILABLE
        if len(body) > MAX_APPEND_BYTES:
            return TOO_LARGE
        try:
            data = json_object(body)
        except ValueError:
            self.log(event="append", decision="refused", reason="not_json", writer=writer.name, tenant=slug, bytes=len(body))
            return BAD_REQUEST
        events = data.get("events")
        if set(data) != {"schema", "events"} or data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool) or not isinstance(events, list) \
                or not 1 <= len(events) <= MAX_BATCH:
            self.log(event="append", decision="refused", reason="not_a_batch", writer=writer.name, tenant=slug, bytes=len(body))
            return BAD_REQUEST
        try:
            receipts = self.store.append(tenant, writer, events, anchor=anchor)
        except Busy:
            self.log(event="append", decision="unavailable", reason="database", writer=writer.name, tenant=slug)
            return UNAVAILABLE
        counts = {}
        for receipt in receipts:
            counts[receipt["status"]] = counts.get(receipt["status"], 0) + 1
        self.log(event="append", decision="done", writer=writer.name, tenant=slug, remote=remote, bytes=len(body), **counts)
        status = 409 if counts.get("conflict") else 200
        return status, {"schema": SCHEMA, "receipts": receipts}

    def _ghost_wheel(self, tenant: Tenant, session_id: str, path: str, query: str, body: bytes, run: str | None):
        """The run's side of the wheel (docs/sessions.md, "The wheel"): input
        frames out (`in`, a long poll), output frames in (`out`), and what it
        did (`state`). Always the grant's own session and the run the broker
        names; another run's wheel is `409 wheel_gone`."""
        if run is None:
            return BAD_REQUEST
        if path == "/v1/ghost/wheel/in":
            q = _query(query, {"epoch", "after", "wait"})
            epoch = _number((q or {}).get("epoch"), 1, 2 ** 62, None)
            after = _number((q or {}).get("after"), 0, 2 ** 62, 0)
            wait = _number((q or {}).get("wait"), 0, MAX_WAIT_SECONDS, 0)
            if q is None or epoch is None or after is None or wait is None:
                return BAD_REQUEST
            return self.store.ghost_wheel_in(tenant, session_id, run, epoch, after, wait)
        if query:
            return BAD_REQUEST
        try:
            data = json_object(body, depth=4)
        except ValueError:
            return BAD_REQUEST
        if path == "/v1/ghost/wheel/out":
            frames = data.get("frames")
            if set(data) != {"epoch", "frames"} or not _whole(data["epoch"]) or not isinstance(frames, list) or not 1 <= len(frames) <= wheels.MAX_OUTPUT_FRAMES:
                return BAD_REQUEST
            out = []
            for frame in frames:
                raw = wheels.unb64(frame.get("data"), wheels.MAX_OUTPUT_FRAME) if isinstance(frame, dict) and set(frame) == {"seq", "data"} else None
                if raw is None or not _whole(frame["seq"]) or not 1 <= frame["seq"] < 2 ** 62:
                    return BAD_REQUEST
                out.append((frame["seq"], raw))
            return self.store.ghost_wheel_out(tenant, session_id, run, {"epoch": data["epoch"], "frames": out})
        if path == "/v1/ghost/wheel/state":
            if (set(data) - {"epoch", "state", "reason", "changes"} or not _whole(data.get("epoch"))
                    or data.get("state") not in ("held", "returned", "finished", "expired", "closed")
                    or (data.get("state") == "expired" and data.get("reason") not in wheels.RUN_REASONS)
                    or (data.get("reason") is not None and data.get("reason") not in wheels.RUN_REASONS)
                    or (data.get("changes") is not None and not (isinstance(data["changes"], str) and len(data["changes"]) <= 1000))):
                return BAD_REQUEST
            if data.get("changes") is not None:
                data["changes"] = _clean_line(redact(scrub.clean(data["changes"])), 1000, "changes") if data["changes"].strip() else None
            return self.store.ghost_wheel_state(tenant, session_id, run, data)
        return NOT_FOUND

    def _schedule_digest(self, writer: Writer, tenant: Tenant, query: str, body: bytes):
        """An owners-only job's digest, from its run's own job through the
        account broker: {"schema": 1, "schedule", "run_id", "run_attempt",
        "title", "body", "digest_url"}. Kept for the company's owners alone;
        refused for a job that is not owners-only. The log has sizes only."""
        try:
            data = json_object(body or b"{}", depth=1)
        except ValueError:
            return BAD_REQUEST
        if query or not check_schedule_digest(data):
            self.log(event="schedule_digest", decision="refused", reason="not_a_digest", writer=writer.name, tenant=tenant.slug)
            return BAD_REQUEST
        status, answer = self.store.schedule_digest(tenant, data)
        self.log(event="schedule_digest", decision=answer.get("status") or answer.get("error", {}).get("code"), writer=writer.name, tenant=tenant.slug,
                 schedule=data["schedule"], run_id=data["run_id"], chars=len(data["body"]))
        return status, answer

    def _schedule_feedback(self, writer: Writer, tenant: Tenant, query: str, body: bytes):
        """A scheduled job's window of the owners' feedback, from its observe
        job through the account broker: {"schema": 1, "days": 1-30,
        "comments": bool}. Counts per target always; the owners' words only
        with `comments` (the broker sends it for an owners-only job alone).
        The log has counts only."""
        try:
            data = json_object(body or b"{}", depth=1)
        except ValueError:
            return BAD_REQUEST
        days = data.get("days")
        if (query or set(data) != {"schema", "days", "comments"} or data.get("schema") != 1 or not _whole(days) or not 1 <= days <= MAX_FEEDBACK_DAYS
                or not isinstance(data.get("comments"), bool)):
            self.log(event="schedule_feedback", decision="refused", reason="not_a_request", writer=writer.name, tenant=tenant.slug)
            return BAD_REQUEST
        answer = self.store.schedule_feedback(tenant, days, data["comments"])
        self.log(event="schedule_feedback", decision="served", writer=writer.name, tenant=tenant.slug, days=days, targets=len(answer["targets"]),
                 comments=data["comments"])
        return 200, answer

    def _steers(self, writer: Writer, tenant: Tenant, body: bytes):
        """An allowed actor's comment on a ticket a ghost works, from the
        tick through the broker's relay (docs/sessions.md, "Comments that
        steer"): into the work's mailbox as a message from that person, a
        `steer` where the session's `steer` capability is available, else a
        `note`. The tick decided who counts (business.yml `allowed_actors`);
        each comment's key once, so the tick sends the same ones every tick.

            {"steers": [{"key": "gh/<repo id>/<comment id>/<12 hex>", "anchor", "author": "<GitHub login>", "text"}]}
        """
        try:
            data = json_object(body, depth=3)
        except ValueError:
            return BAD_REQUEST
        steers = data.get("steers")
        if set(data) != {"steers"} or not isinstance(steers, list) or not 1 <= len(steers) <= MAX_STEERS:
            return BAD_REQUEST
        results = []
        for steer in steers:
            if (not isinstance(steer, dict) or set(steer) != {"key", "anchor", "author", "text"} or not isinstance(steer["key"], str)
                    or not _STEER_KEY_RE.fullmatch(steer["key"]) or not isinstance(steer["anchor"], str) or not ids.valid_anchor(steer["anchor"])
                    or steer["anchor"].split(":", 1)[0] not in ("lead", "plane", "github") or not isinstance(steer["author"], str)
                    or not _LOGIN_RE.fullmatch(steer["author"]) or not isinstance(steer["text"], str) or not steer["text"].strip()
                    or len(steer["text"]) > MAX_STEER_TEXT):
                return BAD_REQUEST
        for steer in steers:
            session_id = ids.session_id(tenant.id, steer["anchor"])
            with self.store.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                row = conn.execute("SELECT kind, capabilities FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
            if row is None or row[0] != "fleet_task":
                results.append({"key": steer["key"], "result": "failed", "why": "no_session"})
                continue
            kind = "steer" if ((row[1] or {}).get("steer") or {}).get("state") == "available" else "note"
            who = f"github:{steer['author']}"
            text = redact(_CONTROL_RE.sub("", steer["text"].replace("\r\n", "\n"))).strip()[:MAX_STEER_TEXT]
            status, answer = self.store.send_message(tenant, {"party": who, "session_id": None, "actor": {"kind": "person", "id": who}, "kind": "person"},
                                                     session_id, {"key": steer["key"], "kind": kind, "text": text, "reply_to": None, "refs": [],
                                                                  "expires_in": None})
            if status == 200:
                results.append({"key": steer["key"], "result": "present" if answer.get("status") == "duplicate" else "sent", "kind": kind,
                                "state": answer.get("state"), "message_id": answer.get("message_id")})
            else:
                results.append({"key": steer["key"], "result": "failed", "why": (answer.get("error") or {}).get("code", f"status_{status}")})
        self.log(event="steers", decision="done", writer=writer.name, tenant=tenant.slug,
                 **{word: sum(1 for r in results if r["result"] == word) for word in ("sent", "present", "failed")})
        return 200, {"schema": SCHEMA, "results": results}

    def _changes_stream(self, writer: Writer, tenant: Tenant, query: str, headers: dict, remote: str):
        """GET /v1/changes/stream: the company's changes for a lab service
        (the broker, the lead), metadata only, for an hour at most; it comes
        back with Last-Event-ID (its token is read again then)."""
        if self.notifier is None:
            return NOT_FOUND
        q = _query(query, {"after", "types"})
        if q is None:
            return BAD_REQUEST
        kinds = _live_kinds(q.get("types"))
        last = headers.get("last-event-id")
        after = _number(last if last is not None else q.get("after"), 0, 2 ** 62, None)
        if kinds is None or (last is not None and after is None) or (q.get("after") and after is None):
            return BAD_REQUEST
        slot, replaced = self.streams.take(writer.name, tenant.slug)
        if slot is None:
            self.log(event="stream", decision="refused", reason="too_many_streams", writer=writer.name, remote=remote)
            return UNAVAILABLE
        if replaced is not None:
            # The same writer's oldest stream (a pod that restarted left it): closed, its place this one's.
            self.log(event="stream", decision="replaced", reason="same_writer", writer=writer.name, tenant=replaced.tenant, remote=remote)
        self.log(event="stream", decision="streaming", reason="ok", writer=writer.name, tenant=tenant.slug, after=after, remote=remote)
        stream = live_stream(self.store, self.notifier, self.clock, [_LiveSource(tenant, after, False)], kinds, None, self.clock() + LIVE_WRITER_SECONDS,
                             True, slot.release, resumed=after is not None)
        slot.attach(stream.stop)
        return stream

    def _ghost_inbox(self, tenant: Tenant, anchor: str, query: str, run: str | None = None):
        """The answers to the anchor's own requests, after a tenant_seq;
        with `wait` (up to 25 s), held open until there is one."""
        q = _query(query, {"after", "wait"})
        after, wait = _number((q or {}).get("after"), 0, 2 ** 62, 0), _number((q or {}).get("wait"), 0, MAX_WAIT_SECONDS, 0)
        if q is None or after is None or wait is None:
            return BAD_REQUEST
        session_id = ids.session_id(tenant.id, anchor)
        deadline = time.monotonic() + wait
        while True:
            page = self.store.ghost_inbox(tenant, session_id, after, run=run)
            if page["resolutions"] or page["notes"] or time.monotonic() >= deadline:
                return 200, page
            self.sleep(1.0)

    def _ghost_send(self, writer: Writer, tenant: Tenant, anchor: str, body: bytes):
        """A ghost's note or ask to another session of its company, from its
        own session (the broker's session grant: POST /v1/session/send)."""
        try:
            data = json_object(body, depth=4)
        except ValueError:
            return BAD_REQUEST
        to = data.get("to")
        message = check_message({k: v for k, v in data.items() if k != "to"}, SOURCE_KEYS["ghost"])
        if message is None or not isinstance(to, str):
            return BAD_REQUEST
        session_id = ids.session_id(tenant.id, anchor)
        run = message["key"].split("/")[1]
        sender = {"party": session_id, "session_id": session_id, "actor": {"kind": "ghost", "id": f"run-{run}"}, "kind": "ghost"}
        answer = self.store.send_message(tenant, sender, to, message)
        self.log(event="message", decision="sent" if answer[0] == 200 else "refused", writer=writer.name, tenant=tenant.slug, status=answer[0])
        return answer

    def _ghost_transcript(self, writer: Writer, tenant: Tenant, anchor: str, body: bytes):
        """A batch of a ghost's run's transcript lines (docs/sessions.md,
        "Transcripts"), for the grant's own session only: `{"run", "lines"}`.
        The broker sets the run from the grant; each line is kept once by
        its key, scrubbed again here."""
        if len(body) > MAX_TRANSCRIPT_BODY_BYTES:
            return TOO_LARGE
        try:
            checked = transcripts.check_batch(json_object(body, depth=4))
        except ValueError:
            checked = None
        if checked is None:
            self.log(event="transcript", decision="refused", reason="not_a_batch", writer=writer.name, tenant=tenant.slug, bytes=len(body))
            return BAD_REQUEST
        run, lines = checked
        answer = self.store.transcript_append(tenant, ids.session_id(tenant.id, anchor), run, lines)
        self.log(event="transcript", decision=str(answer[0]), writer=writer.name, tenant=tenant.slug, lines=len(lines),
                 kept=answer[1].get("kept") if answer[0] == 200 else None)
        return answer

    def _publisher(self, writer: Writer, route: str, body: bytes):
        """The edition publisher: what to copy off the lab and what to
        remove, for its tenants; and what it did."""
        try:
            if route == "/v1/publish/queue":
                return 200, self.store.publish_queue([self.config.tenants[slug] for slug in writer.tenants])
            try:
                data = json_object(body, depth=4)
            except ValueError:
                return BAD_REQUEST
            if route == "/v1/publish/page":
                # A page shared outside is up, or gone (docs/pages.md, "Shared outside").
                if (set(data) != {"tenant", "share_id", "path", "done"} or data["tenant"] not in writer.tenants or data["done"] not in ("live", "removed")
                        or not isinstance(data["share_id"], str) or not re.fullmatch(r"shr_[0-9a-hjkmnp-tv-z]{26}", data["share_id"])
                        or not isinstance(data["path"], str) or not re.fullmatch(r"[0-9a-f]{32}", data["path"])):
                    return BAD_REQUEST
                answer = self.store.page_share_report(self.config.tenants[data["tenant"]], data["share_id"], data["path"], data["done"])
                self.log(event="publish", decision="page_" + data["done"], writer=writer.name, tenant=data["tenant"], status=answer[0])
                return answer
            if route == "/v1/publish/opened" and set(data) == {"counting"}:
                # Whether openings are counted at all, each run (the owners' card says how links lapse).
                if not isinstance(data["counting"], bool):
                    return BAD_REQUEST
                self.store.note_counting(data["counting"])
                return 200, {"schema": SCHEMA, "lapse_by": self.store.lapse_by()}
            if route == "/v1/publish/opened":
                opened = data.get("opened")
                if (set(data) != {"tenant", "opened"} or data["tenant"] not in writer.tenants or not isinstance(opened, list) or len(opened) > 500
                        or not all(isinstance(o, dict) and set(o) == {"path", "at"} and isinstance(o["path"], str) and re.fullmatch(r"[0-9a-f]{32}", o["path"])
                                   and isinstance(o["at"], str) and parse_time(o["at"]) is not None for o in opened)):
                    return BAD_REQUEST
                return self.store.page_share_opened(self.config.tenants[data["tenant"]], opened)
            if (set(data) != {"tenant", "edition_id", "path"} or data["tenant"] not in writer.tenants or not isinstance(data["edition_id"], str)
                    or not isinstance(data["path"], str) or not re.fullmatch(r"[0-9a-f]{32}", data["path"])):
                return BAD_REQUEST
            answer = self.store.publish_report(self.config.tenants[data["tenant"]], data["edition_id"], data["path"],
                                               "live" if route == "/v1/publish/done" else "removed")
            self.log(event="publish", decision=route.rsplit("/", 1)[1], writer=writer.name, tenant=data["tenant"], status=answer[0])
            return answer
        except Busy:
            return UNAVAILABLE

    def _relay(self, writer: Writer, remote: str, body: bytes):
        """The BRODEC bridge relays an answer the owner gave on the watch or
        the phone: only for the accounts it is configured for, and only
        where that account may answer. Then it is an answer like any other
        (Store.answer), with `via` and the bridge's evidence recorded."""
        try:
            data = json_object(body)
        except ValueError:
            return BAD_REQUEST
        allowed = {"schema", "tenant", "on_behalf_of", "request_id", "version", "choice", "answer_key", "via", "device", "evidence", "note"}
        if (set(data) - allowed or data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool) or data.get("via") not in ("watch", "phone")
                or not isinstance(data.get("request_id"), str) or not isinstance(data.get("on_behalf_of"), str)):
            return BAD_REQUEST
        sub = data["on_behalf_of"]
        if sub not in writer.subs:
            self.log(event="relay", decision="refused", reason="sub_not_for_this_bridge", writer=writer.name, remote=remote)
            return 403, error("forbidden", "this bridge does not answer for that account")
        evidence = data.get("evidence")
        if evidence is not None and (not isinstance(evidence, dict) or set(evidence) - {"room", "event_id"}
                                     or not all(isinstance(v, str) and re.fullmatch(r"[!-~]{1,255}", v) for v in evidence.values())):
            return BAD_REQUEST
        answer = _answer_fields(data)
        if answer is None:
            return BAD_REQUEST
        slugs = [data["tenant"]] if isinstance(data.get("tenant"), str) else list(writer.tenants)
        try:
            for slug in slugs:
                tenant = self.config.tenants.get(slug) if slug in writer.tenants else None
                if tenant is None:
                    continue
                role = self.store.member_role(tenant, sub)
                if role is None:
                    continue
                status, out, *rest = self.store.answer(tenant, data["request_id"], sub, role, *answer, via=data["via"], relayed_by=writer.name,
                                                       evidence=evidence)
                if status != 404:
                    self.log(event="relay", decision=str(status), writer=writer.name, tenant=slug, remote=remote)
                    return (status, out, *rest)
        except Busy:
            return UNAVAILABLE
        return NOT_FOUND


_MSG_ID_RE = re.compile(r"msg_[0-9a-hjkmnp-tv-z]{26}")
_ART_ID_RE = re.compile(r"art_[0-9a-hjkmnp-tv-z]{26}")


def check_message(data, key_re, extra: set = frozenset(), kinds=("note", "ask"), max_seconds: int = MAX_MESSAGE_SECONDS) -> dict | None:
    """A message as a sender sends it (slice 2b), cleaned; None when it is
    not one. `key_re`: the sender's key shape (a person's 32 hex, or the
    broker's `run/<run>.<attempt>/<key>`). A person may also send a `steer`
    and a note that waits up to a week (`kinds`, `max_seconds`); without
    `expires_in` the store picks the default for the recipient
    (`expires_in: None`)."""
    allowed = {"key", "kind", "text", "reply_to", "refs", "expires_in"} | set(extra)
    if not isinstance(data, dict) or set(data) - allowed:
        return None
    key, kind, text, reply_to, refs = data.get("key"), data.get("kind", "note"), data.get("text"), data.get("reply_to"), data.get("refs") or []
    default = None if max_seconds > MAX_MESSAGE_SECONDS else DEFAULT_MESSAGE_SECONDS
    expires_in = data.get("expires_in", default)
    if (not isinstance(key, str) or not key_re.fullmatch(key) or kind not in kinds or not isinstance(text, str)
            or (reply_to is not None and not (isinstance(reply_to, str) and _MSG_ID_RE.fullmatch(reply_to)))
            or (expires_in is not None and (not _whole(expires_in) or not 60 <= expires_in <= max_seconds))):
        return None
    try:
        text = _clean_text(text, 2000, "text")
        refs = _value(("list", 10, {"kind": ("one", ("event", "artifact")), "ref": _L(200)}), refs, "refs")
    except Invalid:
        return None
    if not text or any(not r.get("kind") or not r.get("ref") for r in refs):
        return None
    return {"key": key, "kind": kind, "text": text, "reply_to": reply_to, "refs": refs, "expires_in": expires_in}


def check_reply(body: bytes) -> dict | None:
    """A ghost's answer to a note sent to its session: `text` (its words,
    at most 2000), and for a steer `changes` (what it changes in its plan,
    at most 600) and `conflicts` (true when the steer goes against the
    ticket's acceptance). Cleaned; None when it is not one."""
    try:
        data = json_object(body or b"{}", depth=2)
    except ValueError:
        return None
    if set(data) - {"text", "changes", "conflicts"} or (data.get("conflicts") is not None and not isinstance(data["conflicts"], bool)):
        return None
    out = {"conflicts": data.get("conflicts")}
    try:
        out["text"] = _clean_text(redact(data["text"]), 2000, "text") or None if isinstance(data.get("text"), str) else None
        out["changes"] = _clean_text(redact(data["changes"]), 600, "changes") or None if isinstance(data.get("changes"), str) else None
    except Invalid:
        return None
    if (data.get("text") is not None and not isinstance(data["text"], str)) or (data.get("changes") is not None and not isinstance(data["changes"], str)):
        return None
    if out["text"] is None and out["changes"] is None:
        return None
    return out


def check_edition(data, now: datetime) -> dict | None:
    """A new edition as a person sends it (slice 2b), cleaned; or None."""
    if not isinstance(data, dict) or set(data) - {"schema", "key", "items", "audience", "expires_at", "note"} or data.get("schema", SCHEMA) != SCHEMA:
        return None
    key, items, audience = data.get("key"), data.get("items"), data.get("audience")
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}", key):
        return None
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_EDITION_ITEMS:
        return None
    out_items = []
    for item in items:
        if not isinstance(item, dict) or set(item) - {"artifact_id", "clip", "hunk"} or not isinstance(item.get("artifact_id"), str) \
                or not _ART_ID_RE.fullmatch(item["artifact_id"]):
            return None
        entry = {"artifact_id": item["artifact_id"]}
        clip, hunk = item.get("clip"), item.get("hunk")
        if clip is not None:
            if (not isinstance(clip, dict) or set(clip) != {"from_ms", "to_ms"} or not all(_whole(clip[k]) for k in clip)
                    or not 0 <= clip["from_ms"] < clip["to_ms"] <= 86400000):
                return None
            entry["clip"] = {"from_ms": clip["from_ms"], "to_ms": clip["to_ms"]}
        if hunk is not None:
            if (not isinstance(hunk, dict) or set(hunk) != {"file", "from", "to"} or not isinstance(hunk["file"], str)
                    or not re.fullmatch(r"[A-Za-z0-9._/@+-]{1,300}", hunk["file"]) or not _whole(hunk["from"]) or not _whole(hunk["to"])
                    or not 1 <= hunk["from"] <= hunk["to"] <= 10 ** 7):
                return None
            entry["hunk"] = {"file": hunk["file"], "from": hunk["from"], "to": hunk["to"]}
        out_items.append(entry)
    try:
        audience = _record({"subs": ("subs", MAX_EDITION_AUDIENCE), "roles": ("words", 2, ("owner", "member"))}, audience, "audience")
    except Invalid:
        return None
    audience = {"subs": sorted(audience.get("subs") or []), "roles": [r for r in ("owner", "member") if r in (audience.get("roles") or [])]}
    if not audience["subs"] and not audience["roles"]:
        return None
    expires = parse_time(data["expires_at"]) if data.get("expires_at") is not None else now + timedelta(days=30)
    if expires is None or not now < expires <= now + timedelta(seconds=MAX_EDITION_SECONDS):
        return None
    note = data.get("note")
    if note is not None:
        if not isinstance(note, str):
            return None
        try:
            note = _clean_line(note, 300, "note") or None
        except Invalid:
            return None
    return {"key": key, "items": out_items, "audience": audience, "expires_at": iso(expires.replace(microsecond=0)), "note": note}


def _answer_fields(data: dict) -> tuple | None:
    """(version, choice, note, answer_key, device id) from an answer's body,
    or None when it is not one."""
    version, choice, key, note = data.get("version"), data.get("choice"), data.get("answer_key"), data.get("note")
    device = data.get("device")
    if isinstance(device, dict):
        device = device.get("id")
    if (not _whole(version) or version < 1 or not isinstance(choice, str) or not _OPTION_ID_RE.fullmatch(choice)
            or not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}", key)
            or (device is not None and (not isinstance(device, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", device)))):
        return None
    if note is not None:
        if not isinstance(note, str):
            return None
        try:
            note = _clean_line(note, 300, "note") or None
        except Invalid:
            return None
    return version, choice, note, key, device


def _query(text: str, allowed: set) -> dict | None:
    """The query string as {name: value}: known names only, each once."""
    if not text:
        return {}
    try:
        pairs = urllib.parse.parse_qsl(text, keep_blank_values=True, strict_parsing=True, max_num_fields=10)
    except ValueError:
        return None
    out = {}
    for name, value in pairs:
        if name not in allowed or name in out or len(value) > 300 or _CONTROL_RE.search(value):
            return None
        out[name] = value
    return out


def check_schedule_digest(data) -> bool:
    """An owners-only job's digest as the broker relays it: its job's id, the
    run and attempt, a title of one line and the digest's text."""
    if not isinstance(data, dict) or set(data) - {"schema", "schedule", "run_id", "run_attempt", "title", "body", "digest_url"} or data.get("schema") != 1:
        return False
    if not isinstance(data.get("schedule"), str) or not overview.ID_RE.fullmatch(data["schedule"]):
        return False
    for key, most in (("run_id", 10 ** 15), ("run_attempt", 100)):
        if isinstance(data.get(key), bool) or not isinstance(data.get(key), int) or not 1 <= data[key] <= most:
            return False
    title, text, url = data.get("title"), data.get("body"), data.get("digest_url")
    if not isinstance(title, str) or not 1 <= len(title) <= 200 or re.search(r"[\x00-\x1f\x7f]", title):
        return False
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_SCHEDULE_DIGEST or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        return False
    return url is None or (isinstance(url, str) and len(url) <= 600 and re.fullmatch(r"https://[A-Za-z0-9.-]{1,200}/[!-~]{0,390}", url) is not None)


@dataclass
class _LiveSource:
    """One tenant of a change stream: where it stands, whether the reader
    gets whole events (True) or metadata only, and whether the reader is
    an owner (the events of pages for owners reach owners alone)."""
    tenant: Tenant
    cursor: int | None
    full: bool
    owner: bool = False


def _live_kinds(value: str | None) -> tuple | None:
    """`types=` of a change stream: exact types and `prefix.*`, at most
    LIVE_MAX_TYPES. () for none, None for a bad list."""
    if not value:
        return ()
    kinds = value.split(",")
    if len(kinds) > LIVE_MAX_TYPES or not all(_LIVE_TYPE_RE.fullmatch(kind) for kind in kinds):
        return None
    return tuple(dict.fromkeys(kinds))


def _live_vector(value: str) -> dict | None:
    """A person stream's cursor, `<slug>:<n>,…`, as {slug: n}; None when it
    is not one."""
    out = {}
    parts = value.split(",")
    if len(parts) > 20:
        return None
    for part in parts:
        slug, _, number = part.partition(":")
        if not _NAME_RE.fullmatch(slug) or slug in out or not re.fullmatch(r"0|[1-9][0-9]{0,18}", number) or int(number) > 2 ** 62:
            return None
        out[slug] = int(number)
    return out


def live_stream(store, notifier, clock, sources: list, kinds: tuple, session_id: str | None, expires: float, single: bool, release, role_of=None,
                resumed: bool = False, owner_of=None) -> Stream:
    """A change stream (docs/sessions.md, "Change streams") over one or
    more tenants: `ready` first, then every event after each source's
    cursor, oldest first per tenant, then live. `id:` is the cursor: a
    tenant's `tenant_seq` (`single`), else `<slug>:<n>,…` for each.
    `role_of(tenant)` is asked before each page: True for the whole
    event, False for metadata only, None when the reader is no longer a
    member (that tenant leaves the stream)."""
    flag = threading.Event()
    watched = [src.tenant.id for src in sources]
    for tenant_id in watched:
        notifier.subscribe(tenant_id, Notifier.ANY, "ses_events", flag)
    stopped = threading.Event()
    ended: list = []

    def cursor() -> str:
        if single:
            return str(sources[0].cursor) if sources else "0"
        return ",".join(f"{src.tenant.slug}:{src.cursor}" for src in sources)

    def message(kind: str, data: dict) -> bytes:
        return f"id: {cursor()}\nevent: {kind}\ndata: ".encode("ascii") + dumps(data) + b"\n\n"

    def chunks():
        yield b"retry: 5000\n\n"
        reset = []
        try:
            for src in sources:
                head = store.live_head(src.tenant)
                if src.cursor is None:
                    if resumed:
                        # A company the client's cursor did not name: it has no snapshot of it.
                        reset.append(src.tenant.slug)
                    src.cursor = head
                elif src.cursor > head or head - src.cursor > LIVE_REPLAY_MAX:
                    reset.append(src.tenant.slug)
                    src.cursor = head
        except Busy:
            return
        if reset:
            yield message("reset", {"schema": SCHEMA, "cursor": cursor(), "companies": reset})
        yield message("ready", {"schema": SCHEMA, "cursor": cursor(), "companies": [src.tenant.slug for src in sources]})
        while not stopped.is_set():
            if clock() >= expires:
                yield b"event: token-expired\ndata: {}\n\n"
                return
            flag.clear()
            more = moved = False
            for src in list(sources):
                try:
                    if role_of is not None:
                        full = role_of(src.tenant)
                        if full is None:
                            sources.remove(src)
                            moved = True
                            continue
                        src.full = full
                    if owner_of is not None:
                        src.owner = owner_of(src.tenant)
                    events, reached = store.live_page(src.tenant, src.cursor, kinds, session_id)
                except Busy:
                    continue
                owners_only = ids.session_id(src.tenant.id, pages.OWNERS_ANCHOR)
                # An owners-only job's session (docs/schedules.md, "Owners only"), read
                # again with each page so a job made owners-only stops at once.
                hidden = store.hidden_sessions(src.tenant, "owner" if src.owner else None) if events else frozenset()
                for event in events:
                    src.cursor = event["tenant_seq"]
                    if (event.get("session_id") == owners_only or event.get("session_id") in hidden) and not src.owner:
                        # A page for owners: its events reach owners' own streams alone.
                        moved = True
                        continue
                    shown = event if src.full else store.live_meta(event)
                    yield message(event["type"], {"tenant": src.tenant.slug, **shown})
                if reached > src.cursor:
                    src.cursor = reached
                    moved = True
                more = more or len(events) == LIVE_PAGE
            if not sources:
                yield b"event: end\ndata: " + dumps({"schema": SCHEMA, "reason": "no_company"}) + b"\n\n"
                return
            if moved:
                # The cursor passed events the filter skipped: an `id:`
                # alone moves Last-Event-ID without an event.
                yield f"id: {cursor()}\n\n".encode("ascii")
            if more:
                continue
            if not flag.wait(HEARTBEAT_SECONDS):
                yield b": keep-alive\n\n"
        if ended:
            yield b"event: end\ndata: " + dumps({"schema": SCHEMA, "reason": ended[0]}) + b"\n\n"

    def stop(reason: str):
        ended.append(reason)
        stopped.set()
        flag.set()

    def close():
        stopped.set()
        for tenant_id in watched:
            notifier.unsubscribe(tenant_id, Notifier.ANY, flag)
        release()

    return Stream(chunks(), close, stop)



def _number(value, low: int, high: int, default: int) -> int | None:
    if value is None or value == "":
        return default
    # Up to 19 digits: `after` goes up to 2 ** 62 (the ghosts' notes hook asks with exactly that, to
    # read notes and no answers), and `high` bounds the value itself.
    if not re.fullmatch(r"0|[1-9][0-9]{0,18}", value):
        return None
    number = int(value)
    return number if low <= number <= high else None


# The overview across every company the caller may read (docs/sessions.md,
# "Command Center"): /v1/command, /v1/schedules, /v1/calendar, /v1/crew,
# /v1/tracker and /v1/stats on the people's port, and the same under /v1/svc/
# on the service port.
OVERVIEW_ROUTES = (["command"], ["schedules"], ["calendar"], ["crew"], ["tracker"], ["stats"], ["connections"], ["schedules", "board"],
                   ["schedules", "runs"], ["schedule-templates"], ["wakes"], ["plans"], ["progress"])
OVERVIEW_QUERY = {
    # The Schedules screen (docs/sessions.md, "The Schedules screen").
    "schedules/board": {"companies", "tz"},
    "schedules/runs": {"companies", "from", "to", "tz"},
    "schedule-templates": {"companies", "tz"},
    "command": {"companies", "days", "done_limit", "view"},
    "schedules": {"companies", "include_removed"},
    "calendar": {"companies", "from", "to"},
    "crew": {"companies", "days"},
    "tracker": {"companies", "assignee", "open"},
    "stats": {"companies", "days", "bucket"},
    "progress": {"companies", "days"},
    "connections": {"companies"},
    "wakes": {"companies"},
    "plans": {"companies"},
}


# Which method each route takes, by the shape of its path. Asked before a
# token is looked at, so a wrong method is 405 for everyone.
def _route_method(parts: list) -> str | None:
    if parts in (["me"], ["keys"]) or parts in OVERVIEW_ROUTES:
        return "GET"
    if parts in (["schedules", "preview"], ["schedules", "parse"]):
        return "POST"
    if parts == ["me", "presence"]:
        return "POST"
    if parts == ["me", "page-items"]:
        return "GET"
    if parts == ["documents"]:
        return "GET"
    if parts == ["me", "notify"]:
        return "GET|PUT"
    if parts in (["me", "notices"], ["svc", "notices"], ["me", "stream"], ["svc", "stream"]):
        return "GET"
    if len(parts) >= 3 and parts[0] == "t":
        rest = parts[2:]
        if len(rest) == 3 and rest[0] == "sessions":
            return {"seen": "PUT", "messages": "GET|POST", "mailbox": "GET|PUT", "editions": "GET|POST", "decide": "POST", "orders": "POST",
                    "wheel": "GET|POST"}.get(rest[2], "GET")
        if len(rest) == 4 and rest[0] == "sessions" and rest[2] == "wheel":
            return {"out": "GET", "in": "POST", "handback": "POST"}.get(rest[3])
        if len(rest) == 4 and rest[0] == "sessions" and rest[2] == "diffs":
            return "GET"
        if len(rest) == 3 and rest[0] == "requests" and rest[2] == "answer":
            return "POST"
        if len(rest) == 3 and rest[0] == "messages" and rest[2] in ("state", "release", "drop"):
            return "POST"
        if len(rest) == 3 and rest[0] == "editions" and rest[2] in ("seal", "revoke", "publish"):
            return "POST"
        if rest == ["own", "append"]:
            return "POST"
        if rest == ["feedback"]:
            return "GET|POST"
        if rest == ["pages"]:
            return "GET|POST"
        if rest == ["links"]:
            return "POST"
        if rest == ["links", "remove"]:
            return "POST"
        if rest == ["pages", "names"]:
            return "GET|POST"
        if rest == ["pages", "search"]:
            return "GET"
        if rest == ["icon"]:
            return "GET|POST"
        if rest == ["desk", "grant"]:
            return "POST"
        if rest == ["desk", "requests"]:
            return "POST"
        if len(rest) == 3 and rest[:2] == ["desk", "requests"]:
            return "GET"
        if rest == ["mail", "undo"]:
            return "POST"
        if rest == ["mail", "decide"]:
            return "POST"
        if rest == ["pages", "templates"]:
            return "GET"
        if rest == ["people", "policy"]:
            return "GET|POST"
        if rest == ["notify", "outside"]:
            return "GET"
        if rest == ["notify", "company"]:
            return "POST"
        if len(rest) == 3 and rest[0] == "lines" and rest[2] == "shared":
            return "GET"
        if len(rest) == 3 and rest[0] == "lines" and rest[2] == "status":
            return "GET"
        if len(rest) == 3 and rest[0] == "lines" and rest[2] in ("members", "lead", "audience"):
            return "POST"
        if len(rest) == 5 and rest[0] == "lines" and rest[2] == "changes" and rest[4] == "undo":
            return "POST"
        if len(rest) == 3 and rest[0] == "pages" and rest[2] in ("items", "undo"):
            return "POST"
        if len(rest) == 3 and rest[0] == "pages" and rest[2] == "shown":
            return "GET|POST"
        if len(rest) == 3 and rest[0] == "pages" and rest[2] == "comments":
            return "GET|POST"
        if len(rest) == 3 and rest[0] == "pages" and rest[2] in ("delete", "restore", "review", "rights"):
            return "POST"
        if len(rest) == 3 and rest[0] == "pages" and rest[2] in ("share", "shares"):
            return "POST" if rest[2] == "share" else "GET"
        if rest in (["page-shares"], ["pages", "shared-with-me"]):
            return "GET"
        if rest == ["page-shares", "policy"]:
            return "GET|POST"
        if len(rest) == 3 and rest[0] == "page-shares" and rest[2] in ("invite", "keep", "revoke"):
            return "POST"
        if len(rest) == 5 and rest[0] == "pages" and rest[2] == "widgets" and rest[4] == "lease":
            return "POST"
        if len(rest) == 5 and rest[0] == "pages" and rest[2] == "comments" and rest[4] == "state":
            return "POST"
        if len(rest) == 5 and rest[0] == "pages" and rest[2] == "items" and rest[4] == "owner":
            return "POST"
        if rest == ["page-groups"]:
            return "GET|POST"
        if len(rest) == 3 and rest[0] == "page-groups" and rest[2] == "pages":
            return "POST"
        if rest in (["direction"], ["reactions"], ["emoji-packs"]):
            return "POST"
        if rest == ["emoji"]:
            return "GET|POST"
        if len(rest) == 3 and rest[0] == "emoji" and rest[2] == "remove":
            return "POST"
        if len(rest) == 3 and rest[0] == "sessions" and rest[2] == "decide":
            return "POST"
        if len(rest) == 3 and ((rest[0] == "intake" and rest[2] == "decide") or (rest[0] == "schedules" and rest[2] in ("run", "pause"))):
            return "POST"
        if len(rest) == 2 and rest[0] == "learning":
            return "POST" if rest[1] in ("lessons", "override") else "PUT"
        if len(rest) == 3 and rest[0] == "schedules" and rest[2] in schedact.ROUTES:
            return "POST"
        if rest in (["schedules", "add"], ["schedules", "describe"]):
            return "POST"
        return "GET"
    return None


# Messages in a channel (docs/sessions.md, "Messages in a channel").
MAX_LINKS = 10
MAX_ATTACHMENTS = 3
MAX_POST_CHARS = 2000
MAX_ANSWER_CHARS = 4000
_LINK_RE = re.compile(r"https://[^\s<>\"']{3,500}")
_GOAL_RE = re.compile(r"O[1-9][0-9]{0,2}")
# The desktop's line keys beside a module's id (brodec chat.rs `line_of`): a tracker project's line and a
# repository's line, `project:<key>` and `repo:<name>`; `module:<id>` is the module's own line.
_PREFIXED_LINE_RE = re.compile(r"(project|repo):[A-Za-z0-9][A-Za-z0-9._-]{0,55}")
_POST_KEY_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
DID_KINDS = ("ticket", "page", "steer", "answer")
# A company's own channels beside its lines: General, and #jobs where the tick says what each scheduled run did.
COMPANY_CHANNELS = {"general": "General", "jobs": "Jobs"}
_APP_LINK_RE = re.compile(r"/c/[A-Za-z0-9._~/-]{1,300}")
# Reactions (docs/sessions.md, "Reactions"): a fixed, safe set to start, by
# code point (several joined by `-`: `2764-fe0f`); the product's own marks
# later as `mark:<name>`, never an uploaded image.
REACTIONS = {"1f44d": "\U0001f44d", "1f44e": "\U0001f44e", "1f440": "\U0001f440", "2705": "\u2705", "2753": "\u2753",
             "1f389": "\U0001f389", "1f64f": "\U0001f64f", "1f525": "\U0001f525", "1f680": "\U0001f680", "1f604": "\U0001f604",
             "2764-fe0f": "\u2764\ufe0f", "26a0-fe0f": "\u26a0\ufe0f", "1f4a1": "\U0001f4a1", "1f6a7": "\U0001f6a7"}
# What an agent's reaction may say: a signal, never chatter (seen, done, a
# question, agreed). One per item per agent, and never on a reaction.
AGENT_REACTIONS = ("1f440", "2705", "2753", "1f44d")
REACTION_ITEMS = ("message", "post", "answer", "thread")
_REACTION_ITEM_RE = {"message": re.compile(r"dir_[0-9a-hjkmnp-tv-z]{26}"), "post": re.compile(r"pst_[0-9a-hjkmnp-tv-z]{26}"),
                     "answer": re.compile(r"dir_[0-9a-hjkmnp-tv-z]{26}/[a-z0-9][a-z0-9._-]{0,63}"), "thread": re.compile(r"msg_[0-9a-hjkmnp-tv-z]{26}")}


def check_reaction(data, agent: bool) -> dict | None:
    """A reaction's body: the item ({kind, id}), the emoji's code, and `on`
    (false takes it back). An agent's emoji is one of its signals."""
    if not isinstance(data, dict) or set(data) - {"schema", "item", "emoji", "on", "device"}:
        return None
    item, emoji, on = data.get("item"), data.get("emoji"), data.get("on", True)
    # A person may also react with one of the company's own emoji, `mark:<name>` (docs/sessions.md, "Custom emoji"); an agent only signals.
    custom = (not agent and isinstance(emoji, str) and emoji.startswith("mark:") and emoji_mod.NAME_RE.fullmatch(emoji[5:]) is not None)
    if (not isinstance(item, dict) or set(item) != {"kind", "id"} or item["kind"] not in REACTION_ITEMS or not isinstance(item["id"], str)
            or not _REACTION_ITEM_RE[item["kind"]].fullmatch(item["id"]) or (emoji not in (AGENT_REACTIONS if agent else REACTIONS) and not custom)
            or not isinstance(on, bool)):
        return None
    return {"item": {"kind": item["kind"], "id": item["id"]}, "emoji": emoji, "on": on}


def check_target(raw, goals: bool = True) -> dict | None:
    """Where a message or a post goes, as {kind, ref}: a line by its key
    (`{kind: line, line}`), the company's General channel (`{kind: company}`),
    or a goal (`{kind: goal, goal: O3}`, a person's message only). None when
    it is not one of those."""
    if not isinstance(raw, dict):
        return None
    if raw.get("kind") == "line" and set(raw) == {"kind", "line"} and isinstance(raw["line"], str):
        line = raw["line"].removeprefix("module:")
        if lines.LINE_RE.fullmatch(line) or _PREFIXED_LINE_RE.fullmatch(line):
            return {"kind": "line", "ref": line}
    if raw.get("kind") == "company" and set(raw) == {"kind"}:
        return {"kind": "company", "ref": "general"}
    # The company's jobs channel (docs/sessions.md, "The jobs channel"): what its scheduled jobs did, posted by the tick.
    if raw.get("kind") == "company" and set(raw) == {"kind", "channel"} and raw["channel"] in COMPANY_CHANNELS:
        return {"kind": "company", "ref": raw["channel"]}
    if goals and raw.get("kind") == "goal" and set(raw) == {"kind", "goal"} and isinstance(raw["goal"], str) and _GOAL_RE.fullmatch(raw["goal"]):
        return {"kind": "goal", "ref": raw["goal"]}
    return None


def check_links(raw) -> list | None:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_LINKS or not all(isinstance(u, str) and _LINK_RE.fullmatch(u) for u in raw):
        return None
    return list(dict.fromkeys(raw))


def _words(raw, most: int) -> str | None:
    if not isinstance(raw, str):
        return None
    text = redact(raw.strip())
    if not text or len(text) > most or _CONTROL_RE.search(text):
        return None
    return text


def check_post(data) -> dict | None:
    """A post's body: key, target (a line or General), text, up to three
    pages, and what it follows (`reply_to`)."""
    if not isinstance(data, dict) or set(data) - {"schema", "key", "target", "text", "attachments", "reply_to", "unless_same"}:
        return None
    key, target, text = data.get("key"), check_target(data.get("target"), goals=False), _words(data.get("text"), MAX_POST_CHARS)
    attachments = data.get("attachments") or []
    if (not isinstance(key, str) or not _POST_KEY_RE.fullmatch(key) or target is None or text is None or not isinstance(attachments, list)
            or len(attachments) > MAX_ATTACHMENTS
            or not all(isinstance(a, dict) and set(a) == {"kind", "page"} and a["kind"] == "page" and isinstance(a["page"], str)
                       and pages.PAGE_ID_RE.fullmatch(a["page"]) for a in attachments)
            or (data.get("reply_to") is not None and not (isinstance(data["reply_to"], str)
                                                          and re.fullmatch(r"(?:dir|pst)_[0-9a-hjkmnp-tv-z]{26}", data["reply_to"])))):
        return None
    if data.get("unless_same") is not None and not isinstance(data["unless_same"], bool):
        return None
    return {"key": key, "target": target, "text": text, "attachments": [{"kind": "page", "page": a["page"]} for a in attachments],
            "reply_to": data.get("reply_to"), "unless_same": data.get("unless_same") is True}


MAX_JOB_POSTS = 60
# A whole tick's job posts in one body: up to MAX_JOB_POSTS posts of
# MAX_POST_CHARS (JSON may escape each character into up to 6 bytes) with
# their links. The broker's relay holds them to the same figure
# (broker.py MAX_JOB_POSTS_BYTES); without its own line here the writers'
# port held them to MAX_BODY_BYTES (1 KiB), and the first tick's posts were
# refused with 413 (2026-12-02).
MAX_JOB_POSTS_BYTES = 160 * 1024
# A tick's diffs of code-carrying steps in one body (check_diffs: at most MAX_DIFFS, each up to MAX_DIFF_RECORD_BYTES kept).
MAX_DIFFS_BODY_BYTES = 4 * 1024 * 1024
# A batch of the engine's ledgers' lines in one body (check_ledger_lines: at most MAX_LEDGER_LINES, each up to MAX_LEDGER_LINE_BYTES).
MAX_LEDGER_BODY_BYTES = 4 * 1024 * 1024
# A batch of completed runs and their jobs in one body (check_runs_keep).
MAX_RUNS_BODY_BYTES = 4 * 1024 * 1024


# The writers' port's routes (WriterPort.handle): each fixed route and its
# method; the routes with an id in them are WRITER_TEMPLATES, by template.
WRITER_ROUTES = {"/v1/append": "POST", "/v1/mail/undo": "GET", "/v1/mail/decisions": "GET", "/v1/desk/requests": "GET", "/v1/ghost/inbox": "GET", "/v1/resolutions": "GET", "/v1/questions": "GET", "/v1/questions/answer": "POST",
          "/v1/questions/state": "POST", "/v1/relay/answer": "POST", "/v1/ghost/send": "POST", "/v1/coordinate": "POST",
          "/v1/publish/queue": "GET", "/v1/publish/done": "POST", "/v1/publish/removed": "POST", "/v1/publish/page": "POST", "/v1/publish/opened": "POST", "/v1/feedback": "GET", "/v1/directions": "GET",
          "/v1/choices": "POST", "/v1/ghost/transcript": "POST", "/v1/purpose/due": "GET", "/v1/purpose": "POST", "/v1/lines": "GET", "/v1/lines/change": "POST", "/v1/ghost/orders": "GET", "/v1/steers": "POST",
          "/v1/learn/cards": "GET", "/v1/learn/predictions": "POST", "/v1/learn/lessons": "GET", "/v1/learn/kinds": "GET", "/v1/learn/offer": "POST",
          "/v1/ghost/wheel/in": "GET", "/v1/ghost/wheel/out": "POST", "/v1/ghost/wheel/state": "POST",
          "/v1/changes/stream": "GET",
          "/v1/ghost/page": "POST", "/v1/ghost/page/live": "POST", "/v1/ghost/pages": "POST", "/v1/ghost/page/link": "POST",
          "/v1/ghost/page/get": "POST", "/v1/ghost/page/group": "POST", "/v1/ghost/page/item": "POST", "/v1/ghost/page/owner": "POST",
          "/v1/ghost/page/comment": "POST", "/v1/ghost/page/comments": "POST", "/v1/ghost/page/shown": "POST", "/v1/ghost/icon": "POST", "/v1/ghost/progress": "POST",
          "/v1/pages/wanted": "POST", "/v1/pages/readings": "POST", "/v1/pages/linked": "POST", "/v1/held": "POST", "/v1/notify/out": "GET", "/v1/notify/test": "POST",
          "/v1/schedule/digest": "POST", "/v1/schedule/feedback": "POST", "/v1/posts": "POST", "/v1/ghost/post": "POST",
          "/v1/reactions": "POST", "/v1/ghost/reaction": "POST", "/v1/job-posts": "POST", "/v1/diffs": "POST",
          "/v1/work-posts": "POST", "/v1/edges": "POST", "/v1/ghost/edge": "POST", "/v1/ghost/edges": "POST", "/v1/links": "POST",
          "/v1/ledger/lines": "POST", "/v1/ledger/read": "POST", "/v1/runs/keep": "POST", "/v1/runs/read": "POST"}
WRITER_TEMPLATES = {"/v1/ghost/orders/{id}/done": "POST", "/v1/ghost/notes/{id}/delivered": "POST", "/v1/ghost/notes/{id}/read": "POST",
                    "/v1/ghost/notes/{id}/reply": "POST", "/v1/directions/{id}/outcome": "POST", "/v1/choices/{id}/outcome": "POST",
                    "/v1/learn/lessons/{id}/meaning": "POST", "/v1/notify/out/{id}/result": "POST", "/v1/notify/test/{id}": "GET",
                    "/v1/directions/{id}/answer": "POST", "/v1/ghost/directions/{id}/answer": "POST"}
_WRITER_TEMPLATE_RES = (
    (re.compile(r"/v1/ghost/orders/cho_[0-9a-hjkmnp-tv-z]{26}/done"), "/v1/ghost/orders/{id}/done"),
    (re.compile(r"/v1/ghost/notes/msg_[0-9a-hjkmnp-tv-z]{26}/(delivered|read|reply)"), "/v1/ghost/notes/{id}/"),
    (re.compile(r"/v1/directions/dir_[0-9a-hjkmnp-tv-z]{26}/outcome"), "/v1/directions/{id}/outcome"),
    (re.compile(r"/v1/choices/cho_[0-9a-hjkmnp-tv-z]{26}/outcome"), "/v1/choices/{id}/outcome"),
    (re.compile(r"/v1/learn/lessons/lsn_[0-9a-hjkmnp-tv-z]{26}/meaning"), "/v1/learn/lessons/{id}/meaning"),
    (re.compile(r"/v1/notify/out/[1-9][0-9]{0,18}/result"), "/v1/notify/out/{id}/result"),
    (re.compile(r"/v1/notify/test/[1-9][0-9]{0,18}"), "/v1/notify/test/{id}"),
    (re.compile(r"/v1/directions/dir_[0-9a-hjkmnp-tv-z]{26}/answer"), "/v1/directions/{id}/answer"),
    (re.compile(r"/v1/ghost/directions/dir_[0-9a-hjkmnp-tv-z]{26}/answer"), "/v1/ghost/directions/{id}/answer"),
)


def writer_route(path: str) -> str:
    """A writers' port path as its route: the template for one with an id
    in it (WRITER_TEMPLATES), else the path itself."""
    for pattern, template in _WRITER_TEMPLATE_RES:
        match = pattern.fullmatch(path)
        if match:
            return template + match.group(1) if template.endswith("/") else template
    return path


# JSON as the broker and the lead send it (ensure_ascii) writes a character
# outside the Basic Multilingual Plane, an emoji, as a surrogate pair:
# twelve bytes for one character the store counts.
JSON_BYTES_A_CHAR = 12
# Short text fields (a line, a goal, a note, a why: at most a few hundred
# characters each) with their ids.
MAX_SHORT_TEXT_BODY_BYTES = 16 * 1024
# A post: MAX_POST_CHARS of text, three pages, its key, target and reply.
MAX_POST_BODY_BYTES = JSON_BYTES_A_CHAR * MAX_POST_CHARS + 8192
# An answer: MAX_ANSWER_CHARS of text, and what it did (a title of 200).
MAX_ANSWER_BODY_BYTES = JSON_BYTES_A_CHAR * (MAX_ANSWER_CHARS + 200) + 8192
# A comment on a page: pages.MAX_COMMENT of text, its page and its place.
MAX_COMMENT_BODY_BYTES = JSON_BYTES_A_CHAR * pages.MAX_COMMENT + 8192

# The most each POST route of the writers' port takes (the related change). One line
# per route, never a default: a route left out here is refused at 1 KiB, and
# tests/test_body_limits.py fails until it has its own line. Each figure is
# the route's largest valid body by its own checks, or the sender's figure
# when a relay passes the body on as it came (job posts, steers, events).
WRITER_BODY_LIMITS = {
    "/v1/append": MAX_APPEND_BYTES,
    "/v1/questions/answer": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/questions/state": MAX_BODY_BYTES,
    "/v1/relay/answer": 4096,
    "/v1/ghost/send": 16384,
    "/v1/ghost/notes/{id}/delivered": MAX_BODY_BYTES,
    "/v1/ghost/notes/{id}/read": MAX_BODY_BYTES,
    "/v1/ghost/notes/{id}/reply": 8192,
    "/v1/ghost/orders/{id}/done": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/ghost/transcript": MAX_TRANSCRIPT_BODY_BYTES,
    "/v1/ghost/wheel/out": MAX_WHEEL_OUT_BYTES,
    "/v1/ghost/wheel/state": MAX_WHEEL_OUT_BYTES,
    "/v1/publish/done": 4096,
    "/v1/publish/removed": 4096,
    "/v1/publish/page": MAX_BODY_BYTES,
    "/v1/publish/opened": MAX_BODY_BYTES,
    "/v1/directions/{id}/outcome": 4096,
    "/v1/directions/{id}/answer": MAX_ANSWER_BODY_BYTES,
    "/v1/ghost/directions/{id}/answer": MAX_ANSWER_BODY_BYTES,
    "/v1/posts": MAX_POST_BODY_BYTES,
    "/v1/ghost/post": MAX_POST_BODY_BYTES,
    "/v1/reactions": MAX_BODY_BYTES,
    "/v1/ghost/reaction": MAX_BODY_BYTES,
    "/v1/job-posts": MAX_JOB_POSTS_BYTES,
    "/v1/diffs": MAX_DIFFS_BODY_BYTES,
    "/v1/work-posts": channelwork.MAX_POSTS_BYTES,
    "/v1/edges": channelwork.MAX_EDGES_BYTES,
    "/v1/ghost/edge": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/ghost/edges": MAX_BODY_BYTES,
    "/v1/links": 64 * 1024,
    "/v1/ledger/lines": MAX_LEDGER_BODY_BYTES,
    "/v1/ledger/read": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/runs/keep": MAX_RUNS_BODY_BYTES,
    "/v1/runs/read": MAX_SHORT_TEXT_BODY_BYTES * 4,
    "/v1/choices": MAX_BODY_BYTES,
    "/v1/choices/{id}/outcome": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/steers": MAX_STEERS_BYTES,
    "/v1/coordinate": 32 * 1024,
    "/v1/purpose": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/lines/change": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/learn/predictions": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/learn/lessons/{id}/meaning": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/learn/offer": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/ghost/page": pages.MAX_DECLARATION_BYTES + 16384,
    "/v1/ghost/page/live": 4096,
    "/v1/ghost/pages": 4096,
    "/v1/ghost/page/link": MAX_BODY_BYTES,
    "/v1/ghost/page/get": MAX_BODY_BYTES,
    "/v1/ghost/page/group": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/ghost/page/item": 4096,
    "/v1/ghost/page/owner": MAX_SHORT_TEXT_BODY_BYTES,
    "/v1/ghost/page/comment": MAX_COMMENT_BODY_BYTES,
    "/v1/ghost/page/comments": MAX_BODY_BYTES,
    "/v1/ghost/page/shown": MAX_BODY_BYTES,
    "/v1/ghost/icon": 400 * 1024,
    "/v1/ghost/progress": 64 * 1024,
    "/v1/pages/wanted": MAX_BODY_BYTES,
    "/v1/pages/readings": 4 * 1024 * 1024,
    "/v1/pages/linked": MAX_BODY_BYTES,
    "/v1/held": MAX_HELD_KEYS * 210 + 1024,
    "/v1/schedule/digest": MAX_SCHEDULE_DIGEST_BYTES,
    "/v1/schedule/feedback": 256,
    "/v1/notify/out/{id}/result": MAX_BODY_BYTES,
    "/v1/notify/test": MAX_BODY_BYTES,
}


# A step's diff (docs/sessions.md, "A step's diff"; the related change; the desktop's
# record shape, company-faction diff/RECORD-SHAPE.md). Kept whole up to these
# caps; read with DIFF_FILE_LINES a file and DIFF_ANSWER_LINES an answer.
DIFF_STEP_TYPES = ("pr.opened", "attempt.finished", "review.verdict")
MAX_DIFFS = 20
MAX_DIFF_FILES = 300
MAX_DIFF_HUNKS = 400
MAX_DIFF_LINE = 2000
MAX_DIFF_KEPT_LINES = 20000
MAX_DIFF_RECORD_BYTES = 1024 * 1024
DIFF_FILE_LINES, DIFF_ANSWER_LINES = 300, 2000
_DIFF_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_DIFF_GITHUB_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}/(pull/[0-9]{1,9}(/files(#diff-[0-9a-f]{1,64})?)?|commit/[0-9a-f]{7,40}(#diff-[0-9a-f]{1,64})?)$")
_DIFF_MEDIA_RE = re.compile(r"^md_[0-9a-hjkmnp-tv-z]{26}$")
_DIFF_LANGUAGE_RE = re.compile(r"^[a-z0-9+#-]{1,20}$")
_DIFF_SOURCE_RE = re.compile(r"^[a-z0-9-]{1,30}$")


def _whole_at_least(value, least: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and least <= value < 2 ** 31


def _diff_text(raw, most: int) -> str | None:
    """A line of the repository's text, screened like any store text: every
    credential shape taken out as a marker."""
    if not isinstance(raw, str) or len(raw) > most:
        return None
    return redact(scrub.clean(raw.replace("\r", "")))


def check_diff_record(record) -> dict | None:
    """A step's diff in the record shape, every field checked, every text
    screened; None when anything is off or it is over the caps."""
    if not isinstance(record, dict) or set(record) - {"schema", "repo", "base", "head", "pr", "commit", "totals", "truncated", "files"}:
        return None
    if record.get("schema") != 1 or not isinstance(record.get("repo"), str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", record["repo"]):
        return None
    if any(record.get(k) is not None and not (isinstance(record[k], str) and _DIFF_SHA_RE.fullmatch(record[k])) for k in ("base", "head", "commit")):
        return None
    pr = record.get("pr")
    if pr is not None and (not isinstance(pr, dict) or set(pr) != {"number", "url"} or not _whole_at_least(pr["number"], 1)
                           or not isinstance(pr["url"], str) or not _DIFF_GITHUB_RE.fullmatch(pr["url"])):
        return None
    totals = record.get("totals")
    if not isinstance(totals, dict) or set(totals) != {"files", "added", "removed"} or not all(_whole_at_least(totals[k]) for k in totals):
        return None
    files = record.get("files")
    if not isinstance(record.get("truncated"), bool) or not isinstance(files, list) or len(files) > MAX_DIFF_FILES:
        return None
    out_files, lines_kept, hunks_kept = [], 0, 0
    for item in files:
        if not isinstance(item, dict) or set(item) - {"path", "old_path", "status", "language", "added", "removed", "binary", "url", "hunks",
                                                       "hunks_omitted", "images"}:
            return None
        path, old = _diff_text(item.get("path"), 300), item.get("old_path")
        if not path or (old is not None and not _diff_text(old, 300)) or item.get("status") not in DIFF_STATUSES:
            return None
        if item.get("language") is not None and not (isinstance(item["language"], str) and _DIFF_LANGUAGE_RE.fullmatch(item["language"])):
            return None
        if not _whole_at_least(item.get("added")) or not _whole_at_least(item.get("removed")) or not isinstance(item.get("binary", False), bool):
            return None
        if item.get("url") is not None and not (isinstance(item["url"], str) and _DIFF_GITHUB_RE.fullmatch(item["url"])):
            return None
        if not _whole_at_least(item.get("hunks_omitted", 0)):
            return None
        images = item.get("images")
        if images is not None and (not isinstance(images, dict) or set(images) - {"before", "after", "w", "h"}
                                   or any(images.get(k) is not None and not (isinstance(images[k], str) and _DIFF_MEDIA_RE.fullmatch(images[k]))
                                          for k in ("before", "after"))
                                   or any(images.get(k) is not None and not _whole_at_least(images[k], 1) for k in ("w", "h"))):
            return None
        hunks = item.get("hunks") or []
        if not isinstance(hunks, list):
            return None
        out_hunks = []
        for hunk in hunks:
            if (not isinstance(hunk, dict) or set(hunk) - {"old_start", "old_lines", "new_start", "new_lines", "header", "lines"}
                    or not all(_whole_at_least(hunk.get(k)) for k in ("old_start", "old_lines", "new_start", "new_lines"))
                    or not isinstance(hunk.get("lines"), list)):
                return None
            header = _diff_text(hunk.get("header") or "", 200)
            if header is None:
                return None
            lines = []
            for line in hunk["lines"]:
                if not isinstance(line, dict) or set(line) != {"t", "s"} or line["t"] not in (" ", "-", "+"):
                    return None
                text = _diff_text(line["s"], MAX_DIFF_LINE)
                if text is None:
                    return None
                lines.append({"t": line["t"], "s": text})
            lines_kept += len(lines)
            hunks_kept += 1
            out_hunks.append({"old_start": hunk["old_start"], "old_lines": hunk["old_lines"], "new_start": hunk["new_start"],
                              "new_lines": hunk["new_lines"], "header": header, "lines": lines})
        out = {"path": path, "old_path": _diff_text(old, 300) if old is not None else None, "status": item["status"], "language": item.get("language"),
               "added": item["added"], "removed": item["removed"], "binary": bool(item.get("binary", False)), "url": item.get("url"),
               "hunks": out_hunks, "hunks_omitted": item.get("hunks_omitted", 0)}
        if images is not None:
            out["images"] = images
        out_files.append(out)
    if lines_kept > MAX_DIFF_KEPT_LINES or hunks_kept > MAX_DIFF_HUNKS * 10:
        return None
    clean = {"schema": 1, "repo": record["repo"], "base": record.get("base"), "head": record.get("head"), "pr": pr, "totals": dict(totals),
             "truncated": record["truncated"], "files": out_files}
    if record.get("commit"):
        clean["commit"] = record["commit"]
    if len(dumps(clean)) > MAX_DIFF_RECORD_BYTES:
        return None
    return clean


def check_diffs(data) -> list | None:
    """The body of POST /v1/diffs: {"schema": 1, "diffs": [{"source":
    {"adapter", "key"}, "record"}]}, each record checked and screened."""
    if not isinstance(data, dict) or set(data) - {"schema", "diffs"} or data.get("schema", 1) != 1:
        return None
    diffs = data.get("diffs")
    if not isinstance(diffs, list) or not 1 <= len(diffs) <= MAX_DIFFS:
        return None
    out = []
    for item in diffs:
        if not isinstance(item, dict) or set(item) != {"source", "record"}:
            return None
        source = item["source"]
        if (not isinstance(source, dict) or set(source) != {"adapter", "key"} or not isinstance(source["adapter"], str)
                or not _DIFF_SOURCE_RE.fullmatch(source["adapter"]) or not isinstance(source["key"], str) or not 1 <= len(source["key"]) <= 200):
            return None
        record = check_diff_record(item["record"])
        if record is None:
            return None
        out.append({"source": {"adapter": source["adapter"], "key": source["key"]}, "record": record})
    return out


# The engine's ledgers in the store (docs/sessions.md, "The ledgers in the
# store"; the related change, migrations 066 and 069). `runs`, then `reviews` and
# `accounts`. A line is kept as its mirror's comment has it, whole; its
# marker's fields beside it (an Accounts line has no marker: none, and {}).
# Every ledger by its name, as migration 074 holds it: the mirror's title in lower case, `_` for a space.
LEDGER_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
LEDGERS = ("runs", "reviews", "accounts")   # the first slices' ledgers; any name LEDGER_NAME_RE takes is one
LEDGER_WRITERS = ("tick.yml", "sessions-tick.yml")
MAX_LEDGER_LINES = 500
MAX_LEDGER_LINE_BYTES = 65536
MAX_LEDGER_READ = 2000
MAX_LEDGER_FIELDS = 40
_LEDGER_KEY_RE = re.compile(r"gh-[1-9][0-9]{0,19}")
_LEDGER_MONTH_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])")
_LEDGER_AUTHOR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?")
# The hidden first line of every ledger line: `<!-- agent-<marker> key=value ... -->`.
_LEDGER_MARKER_RE = re.compile(r"\A<!-- (agent-[a-z][a-z-]{0,38})(?= )")
_LEDGER_FIELDS_RE = re.compile(r"\A<!-- agent-[a-z][a-z-]{0,38}((?: [a-z]{1,20}=[!-~]{1,200})*) -->")
_LEDGER_CHECK_COUNTS = ("mirror", "held", "missing", "sent", "failed", "extra", "differs")


def ledger_fields(body: str) -> tuple[str, dict] | None:
    """A ledger line's marker and its `key=value` fields, as the line wrote
    them; ({}) when the marker's first line is not plain pairs (a reader of
    that line parses the body, as it does the mirror's). None when the line
    is not a ledger line at all."""
    marker = _LEDGER_MARKER_RE.match(body or "")
    if not marker:
        return None
    found = _LEDGER_FIELDS_RE.match(body)
    fields: dict = {}
    if found:
        pairs = found.group(1).split()
        if len(pairs) <= MAX_LEDGER_FIELDS:
            for pair in pairs:
                key, _, value = pair.partition("=")
                fields.setdefault(key, value)
    return marker.group(1), fields


def check_ledger_lines(data) -> dict | None:
    """The body of POST /v1/ledger/lines, as the broker's relay sends it:
    {"schema": 1, "ledger", "writer": {"workflow", "run"} (the broker's,
    from the identity token), "lines": [{key, comment_id, mirror_issue,
    month, body, author, at}], "check": {...} (optional: the comparison with
    the mirror this run made)}. Every field checked; None when anything is
    off. A body the store's screen would change is no ledger line (none of
    today's carries a credential): refused whole, never kept altered."""
    if not isinstance(data, dict) or set(data) - {"schema", "ledger", "writer", "lines", "check"} or data.get("schema") != 1:
        return None
    if not isinstance(data.get("ledger"), str) or not LEDGER_NAME_RE.fullmatch(data["ledger"]):
        return None
    writer = data.get("writer")
    if (not isinstance(writer, dict) or set(writer) != {"workflow", "run"} or writer["workflow"] not in LEDGER_WRITERS
            or not _whole(writer["run"]) or not 1 <= writer["run"] < 10 ** 18):
        return None
    lines = data.get("lines")
    if not isinstance(lines, list) or len(lines) > MAX_LEDGER_LINES or (not lines and data.get("check") is None):
        return None
    out = []
    for line in lines:
        # The line's key first: without one no answer can name it, and the
        # batch is refused whole. Anything else wrong with a line refuses
        # that line only, said in its result.
        if not isinstance(line, dict) or set(line) - {"key", "comment_id", "mirror_issue", "month", "body", "author", "at"}:
            return None
        key, comment, issue, body = line.get("key"), line.get("comment_id"), line.get("mirror_issue"), line.get("body")
        if not isinstance(key, str) or not _LEDGER_KEY_RE.fullmatch(key) or not _whole(comment) or key != f"gh-{comment}":
            return None
        why = ""
        at = parse_time(line.get("at"))
        if issue is not None and not (_whole(issue) and 1 <= issue <= 999999999):
            why = "bad_mirror_issue"
        elif not isinstance(line.get("month"), str) or not _LEDGER_MONTH_RE.fullmatch(line["month"]):
            why = "bad_month"
        elif not isinstance(line.get("author"), str) or not _LEDGER_AUTHOR_RE.fullmatch(line["author"]):
            why = "bad_author"
        elif at is None:
            why = "bad_time"
        elif not isinstance(body, str) or not 0 < len(body.encode("utf-8")) <= MAX_LEDGER_LINE_BYTES or "\x00" in body:
            why = "bad_body"
        elif redact(body) != body:
            why = "screened"
        if why:
            out.append({"key": key, "error": why})
            continue
        # A line without a hidden marker (an Accounts line: `account 1 usage ...`): no marker, no fields.
        marker, fields = ledger_fields(body) or (None, {})
        out.append({"key": key, "comment_id": comment, "mirror_issue": issue, "month": line["month"], "body": body, "author": line["author"],
                    "at": at, "marker": marker, "fields": fields})
    check = data.get("check")
    if check is not None:
        if (not isinstance(check, dict) or set(check) != {"months", "watermark", *_LEDGER_CHECK_COUNTS} or not isinstance(check["months"], list)
                or not _whole(check["watermark"]) or not 0 <= check["watermark"] < 2 ** 62
                or not 1 <= len(check["months"]) <= 12 or not all(isinstance(m, str) and _LEDGER_MONTH_RE.fullmatch(m) for m in check["months"])
                or not all(_whole(check[k]) and 0 <= check[k] < 2 ** 31 for k in _LEDGER_CHECK_COUNTS)):
            return None
    return {"ledger": data["ledger"], "writer": dict(writer), "lines": out, "check": check}


def ledger_check_summary(rows: list) -> dict:
    """The comparisons with the mirror, newest first (checked_at, months,
    then the counts of _LEDGER_CHECK_COUNTS), as a reader takes them: the
    newest, and since when every one has matched (no line failed to reach
    the store, none is here without its mirror, none differs from it), with
    how many that is. `matched_since` is None when the newest did not match."""
    def entry(row) -> dict:
        return {"at": iso(row[0]), "months": list(row[1]), **dict(zip(_LEDGER_CHECK_COUNTS, row[2:9])), "watermark": row[9]}

    def matched(row) -> bool:
        counts = dict(zip(_LEDGER_CHECK_COUNTS, row[2:9]))
        return not counts["failed"] and not counts["extra"] and not counts["differs"]

    run = 0
    for row in rows:
        if not matched(row):
            break
        run += 1
    # The last complete copy: the newest comparison after which no line the
    # mirror had was missing from the store (none failed). A reader takes the
    # store's lines up to its watermark and the mirror's tail after it.
    complete = next((row for row in rows if not dict(zip(_LEDGER_CHECK_COUNTS, row[2:9]))["failed"]), None)
    return {"latest": entry(rows[0]) if rows else None, "matched_since": iso(rows[run - 1][0]) if run else None, "matching": run,
            "complete": {"at": iso(complete[0]), "watermark": complete[9], "months": list(complete[1])} if complete else None}


def check_ledger_read(data) -> dict | None:
    """The body of POST /v1/ledger/read: {"schema": 1, "ledger", "months":
    [1-12 months], "after": a line's seq (0 to start), "limit": 1 to
    MAX_LEDGER_READ, "keys_only": bool}."""
    if not isinstance(data, dict) or set(data) - {"schema", "ledger", "months", "after", "limit", "keys_only", "since"} or data.get("schema") != 1:
        return None
    # A window by when each line was written (the Accounts ledger's last days).
    since = parse_time(data["since"]) if "since" in data else None
    if "since" in data and since is None:
        return None
    months, after, limit, keys_only = data.get("months"), data.get("after", 0), data.get("limit", 1000), data.get("keys_only", False)
    if not isinstance(data.get("ledger"), str) or not LEDGER_NAME_RE.fullmatch(data["ledger"]) or not isinstance(months, list) or not 1 <= len(months) <= 12:
        return None
    if not all(isinstance(m, str) and _LEDGER_MONTH_RE.fullmatch(m) for m in months) or len(set(months)) != len(months):
        return None
    if not _whole(after) or not 0 <= after < 2 ** 62 or not _whole(limit) or not 1 <= limit <= MAX_LEDGER_READ or not isinstance(keys_only, bool):
        return None
    return {"ledger": data["ledger"], "months": sorted(months), "after": after, "limit": limit, "keys_only": keys_only, "since": since}


# The control repository's completed runs and their jobs, kept once
# (docs/sessions.md, "Runs kept once"; migration 077).
MAX_RUN_RECORDS = 500
MAX_RUNS_READ = 2000
MAX_RUN_IDS = 2000
MAX_RUN_JOBS = 100
_RUN_PATH_RE = re.compile(r"[A-Za-z0-9._/@-]{1,200}")
_RUN_WORD_RE = re.compile(r"[a-z_]{1,40}")
_RUN_SHA_RE = re.compile(r"[0-9a-f]{40}")
_RUN_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")


def _run_text(value, most: int) -> str | None:
    """A run's name or a job's: plain text up to `most`, refused when the store's screen would change it."""
    if not isinstance(value, str) or len(value) > most or redact(value) != value or "\x00" in value:
        return None
    return value


def check_run_record(run) -> dict | None:
    """One completed run as the run check reads it, every field checked; None when anything is off."""
    if not isinstance(run, dict) or run.get("status") != "completed":
        return None
    if not _whole(run.get("id")) or not 0 < run["id"] < 2 ** 62:
        return None
    out = {"id": run["id"], "status": "completed"}
    for key, most in (("name", 120), ("display_title", 300)):
        if run.get(key) is not None:
            text = _run_text(run[key], most)
            if text is None:
                return None
            out[key] = text
    for key, pattern in (("path", _RUN_PATH_RE), ("head_branch", _RUN_PATH_RE), ("event", _RUN_WORD_RE), ("conclusion", _RUN_WORD_RE), ("head_sha", _RUN_SHA_RE)):
        value = run.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not pattern.fullmatch(value):
            return None
        out[key] = value
    for key in ("created_at", "updated_at", "run_started_at"):
        if run.get(key) is None:
            continue
        if parse_time(run[key]) is None:
            return None
        out[key] = run[key]
    # Its attempt and when that attempt ended: a re-run is a new row (migration 077).
    if "created_at" not in out or "path" not in out or "updated_at" not in out:
        return None
    if not _whole(run.get("run_attempt")) or not 1 <= run["run_attempt"] < 2 ** 31:
        return None
    for key in ("run_attempt", "workflow_id"):
        if run.get(key) is not None:
            if not _whole(run[key]) or not 0 <= run[key] < 2 ** 62:
                return None
            out[key] = run[key]
    return out


def check_run_jobs(jobs) -> list | None:
    """A completed run's jobs as the doctor reads them; None when anything is off."""
    if not isinstance(jobs, list) or len(jobs) > MAX_RUN_JOBS:
        return None
    out = []
    for job in jobs:
        if not isinstance(job, dict) or not _whole(job.get("id")):
            return None
        item = {"id": job["id"]}
        for key, most in (("name", 200), ("runner_name", 100)):
            if job.get(key) is not None:
                text = _run_text(job[key], most)
                if text is None:
                    return None
                item[key] = text
        for key in ("status", "conclusion"):
            if job.get(key) is not None:
                if not isinstance(job[key], str) or not _RUN_WORD_RE.fullmatch(job[key]):
                    return None
                item[key] = job[key]
        for key in ("created_at", "started_at", "completed_at"):
            if job.get(key) is not None:
                if parse_time(job[key]) is None:
                    return None
                item[key] = job[key]
        labels = job.get("labels") or []
        if not isinstance(labels, list) or len(labels) > 20 or any(_run_text(label, 100) is None for label in labels):
            return None
        item["labels"] = list(labels)
        out.append(item)
    return out


def check_runs_keep(data) -> dict | None:
    """The body of POST /v1/runs/keep: {"schema": 1, "repo", "runs": [run],
    "jobs": [{"run_id", "jobs"}]}. A run or jobs entry that is off is refused
    alone, said in its result; the envelope off, the whole body."""
    if not isinstance(data, dict) or set(data) - {"schema", "repo", "runs", "jobs"} or data.get("schema") != 1:
        return None
    if not isinstance(data.get("repo"), str) or not _RUN_REPO_RE.fullmatch(data["repo"]):
        return None
    runs, jobs = data.get("runs", []), data.get("jobs", [])
    if not isinstance(runs, list) or not isinstance(jobs, list) or len(runs) + len(jobs) > MAX_RUN_RECORDS or not runs + jobs:
        return None
    checked_runs = []
    for run in runs:
        record = check_run_record(run)
        checked_runs.append(record if record is not None else {"error": "bad_run", "id": run.get("id") if isinstance(run, dict) and _whole(run.get("id")) else None})
    checked_jobs = []
    for entry in jobs:
        run_id = entry.get("run_id") if isinstance(entry, dict) else None
        attempt = entry.get("run_attempt") if isinstance(entry, dict) else None
        found = check_run_jobs(entry.get("jobs")) if isinstance(entry, dict) else None
        if not _whole(run_id) or not 0 < run_id < 2 ** 62 or not _whole(attempt) or not 1 <= attempt < 2 ** 31 or found is None:
            checked_jobs.append({"error": "bad_jobs", "run_id": run_id if _whole(run_id) else None})
        else:
            checked_jobs.append({"run_id": run_id, "run_attempt": attempt, "jobs": found})
    return {"repo": data["repo"], "runs": checked_runs, "jobs": checked_jobs}


def check_runs_read(data) -> dict | None:
    """The body of POST /v1/runs/read: {"schema": 1, "repo", "ids": [run ids]}
    for those runs, or {"schema": 1, "repo", "after", "limit"} for every one
    by seq; with "jobs": true, each run's jobs too."""
    if not isinstance(data, dict) or set(data) - {"schema", "repo", "ids", "after", "limit", "jobs", "since"} or data.get("schema") != 1:
        return None
    since = parse_time(data["since"]) if "since" in data else None
    if "since" in data and since is None:
        return None
    if not isinstance(data.get("repo"), str) or not _RUN_REPO_RE.fullmatch(data["repo"]):
        return None
    ids = data.get("ids")
    if ids is not None and (not isinstance(ids, list) or len(ids) > MAX_RUN_IDS or not all(_whole(i) and 0 < i < 2 ** 62 for i in ids)):
        return None
    after, limit = data.get("after", 0), data.get("limit", 1000)
    if not _whole(after) or not 0 <= after < 2 ** 62 or not _whole(limit) or not 1 <= limit <= MAX_RUNS_READ or not isinstance(data.get("jobs", False), bool):
        return None
    return {"repo": data["repo"], "ids": sorted(set(ids)) if ids is not None else None, "after": after, "limit": limit, "jobs": data.get("jobs", False),
            "since": since}


def cap_diff(record: dict) -> dict:
    """The record as one answer gives it: at most DIFF_FILE_LINES lines a
    file and DIFF_ANSWER_LINES in all; a file's hunks left out are counted in
    its `hunks_omitted`, and `truncated` says the answer is not whole."""
    left, truncated, files = DIFF_ANSWER_LINES, bool(record.get("truncated")), []
    for item in record.get("files") or []:
        room, kept, omitted = min(DIFF_FILE_LINES, left), [], int(item.get("hunks_omitted") or 0)
        for hunk in item.get("hunks") or []:
            if len(hunk["lines"]) <= room:
                kept.append(hunk)
                room -= len(hunk["lines"])
                left -= len(hunk["lines"])
            else:
                omitted += 1
                truncated = True
        files.append({**item, "hunks": kept, "hunks_omitted": omitted})
    return {**record, "files": files, "truncated": truncated}


def check_job_posts(data) -> list | None:
    """The tick's job posts: [{key, schedule, text, page?, links?: [{href: /c/…, title}]}]."""
    if not isinstance(data, dict) or set(data) - {"schema", "posts"} or data.get("schema") != 1:
        return None
    posts = data.get("posts")
    if not isinstance(posts, list) or len(posts) > MAX_JOB_POSTS:
        return None
    out = []
    for post in posts:
        if not isinstance(post, dict) or set(post) - {"key", "schedule", "text", "page", "links"}:
            return None
        key, schedule_id, text = post.get("key"), post.get("schedule"), _words(post.get("text"), MAX_POST_CHARS)
        links = post.get("links") or []
        if (not isinstance(key, str) or not _POST_KEY_RE.fullmatch(key) or not isinstance(schedule_id, str) or not overview.ID_RE.fullmatch(schedule_id)
                or text is None or not isinstance(post.get("page", False), bool) or not isinstance(links, list) or len(links) > 4
                or not all(isinstance(l, dict) and set(l) <= {"href", "title"} and isinstance(l.get("href"), str) and _APP_LINK_RE.fullmatch(l["href"])
                           and (l.get("title") is None or _words(l["title"], 80) is not None) for l in links)):
            return None
        out.append({"key": key, "schedule": schedule_id, "text": text, "page": post.get("page") is True, "links": links})
    return out


def check_answer(data) -> dict | None:
    """An answer's body: key, text, and what it did (`did`: a ticket, a page, a steer or words)."""
    if not isinstance(data, dict) or set(data) - {"schema", "key", "text", "did"}:
        return None
    key, text, did = data.get("key"), _words(data.get("text"), MAX_ANSWER_CHARS), data.get("did")
    if not isinstance(key, str) or not _POST_KEY_RE.fullmatch(key) or text is None:
        return None
    if did is not None:
        if (not isinstance(did, dict) or set(did) - {"kind", "ref", "title"} or did.get("kind") not in DID_KINDS
                or (did.get("ref") is not None and not (isinstance(did["ref"], str) and re.fullmatch(r"[A-Za-z0-9._#/:-]{1,120}", did["ref"])))
                or (did.get("title") is not None and _words(did["title"], 200) is None)):
            return None
        did = {k: (_words(v, 200) if k == "title" else v) for k, v in did.items() if v is not None}
    return {"key": key, "text": text, "did": did}


# The public roster's callsigns (ghosts/public-index.json, copied into the
# image beside this file as ghosts-index.json): how a ghost is named on every
# screen ("DYNAMO", "Revolver Lynx"). Read once; never required.
GHOST_INDEX_FILES = (os.path.join(_HERE, "ghosts-index.json"), os.path.join(os.path.dirname(_HERE), "ghosts", "public-index.json"))
_CALLSIGNS: dict | None = None


def callsigns() -> dict:
    global _CALLSIGNS
    if _CALLSIGNS is None:
        _CALLSIGNS = {}
        for path in GHOST_INDEX_FILES:
            try:
                with open(path, encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                continue
            for entry in data.get("ghosts") or [] if isinstance(data, dict) else []:
                if isinstance(entry, dict) and isinstance(entry.get("id"), str) and isinstance(entry.get("callsign"), str):
                    _CALLSIGNS[entry["id"]] = entry["callsign"][:60]
            break
    return _CALLSIGNS


def ghost_name(ghost_id: str | None) -> str:
    """A ghost in words: its callsign from the public roster ("DYNAMO"), else
    its roster id in words (`master_flint`: "Master Flint")."""
    found = callsigns().get(ghost_id or "")
    if found:
        return found
    return " ".join(w.capitalize() for w in (ghost_id or "a ghost").split("_"))


def job_name(job: str | None) -> str:
    """A scheduled job in words, from its id (`founders-brief`: "Founders brief")."""
    words = (job or "a job").split(":")[-1].replace("-", " ")
    return words[:1].upper() + words[1:]


def _scope_of(config: Config, method: str, parts: list) -> str:
    """The one scope a people's route needs (docs/sessions.md, "Reading")."""
    if parts in (["me", "presence"],) or (parts == ["me", "notify"] and method == "PUT"):
        return config.answer_scope
    if len(parts) >= 3 and parts[0] == "t":
        rest = parts[2:]
        if rest == ["own", "append"]:
            return config.send_scope
        # Making or changing a page: a member's ghosts:send, as a note is.
        if ((rest in (["pages"], ["page-groups"]) and method == "POST") or (len(rest) == 3 and rest[0] == "pages" and rest[2] in ("items", "undo"))
                or (len(rest) == 3 and rest[0] == "pages" and rest[2] in ("shown", "comments", "delete", "restore", "review", "share") and method == "POST")
                or (len(rest) == 3 and rest[0] == "page-shares" and rest[2] in ("keep", "revoke"))
                or (len(rest) == 5 and rest[0] == "pages" and rest[2] == "widgets" and rest[4] == "lease")
                or (len(rest) == 3 and rest[0] == "lines" and rest[2] == "members")
                or (len(rest) == 5 and rest[0] == "lines" and rest[2] == "changes" and rest[4] == "undo")
                or (len(rest) == 5 and rest[0] == "pages" and rest[2] == "comments" and rest[4] == "state")
                or (len(rest) == 5 and rest[0] == "pages" and rest[2] == "items" and rest[4] == "owner")
                or (len(rest) == 3 and rest[0] == "page-groups" and rest[2] == "pages")
                # A reaction in a channel or a work thread (docs/sessions.md, "Reactions"): as a note is.
                or (rest == ["reactions"] and method == "POST")
                # A company's own emoji and packs (docs/sessions.md, "Custom emoji"): as a note is.
                or (rest in (["emoji"], ["emoji-packs"]) and method == "POST") or (len(rest) == 3 and rest[0] == "emoji" and rest[2] == "remove")
                # A link in the company's graph (docs/sessions.md, "Links"): as a note is.
                or (rest in (["links"], ["links", "remove"]) and method == "POST")):
            return config.send_scope
        # The owner's feedback and direction (and which names are the company's
        # own, and who may do what to a page): an interactive sign-in's
        # ghosts:answer, which a personal access token never carries.
        if ((rest == ["pages", "names"] and method == "POST") or (rest == ["people", "policy"] and method == "POST") or rest == ["notify", "company"]
                or (rest == ["icon"] and method == "POST") or rest == ["mail", "undo"] or rest == ["desk", "requests"]
                or (len(rest) == 3 and rest[0] == "lines" and rest[2] in ("lead", "audience"))
                or (len(rest) == 3 and rest[0] == "pages" and rest[2] == "rights")
                or (rest == ["page-shares", "policy"] and method == "POST") or (len(rest) == 3 and rest[0] == "page-shares" and rest[2] == "invite")) \
                or (rest == ["direction"] or (rest == ["feedback"] and method == "POST") or (len(rest) == 3 and rest[0] == "sessions" and rest[2] in ("decide", "orders"))
                or (len(rest) == 3 and ((rest[0] == "intake" and rest[2] == "decide") or (rest[0] == "schedules" and rest[2] in ("run", "pause"))))
                or (len(rest) == 3 and rest[0] == "schedules" and rest[2] in schedact.ROUTES) or rest in (["schedules", "add"], ["schedules", "describe"])):
            return config.answer_scope
        if len(rest) == 2 and rest[0] == "learning":
            return config.answer_scope
        # The wheel: taking, typing and handing back are an interactive
        # sign-in's (ghosts:answer); watching is a read.
        if len(rest) in (3, 4) and rest[0] == "sessions" and rest[2] == "wheel" and method == "POST":
            return config.answer_scope
        if len(rest) == 3 and rest[0] == "sessions":
            if rest[2] == "seen":
                return config.answer_scope
            if rest[2] == "mailbox" or (rest[2] == "messages" and method == "POST"):
                return config.send_scope
            if rest[2] == "editions" and method == "POST":
                return config.share_scope
        if len(rest) == 3 and rest[0] == "requests" and rest[2] == "answer":
            return config.answer_scope
        if len(rest) == 3 and rest[0] == "messages":
            return config.send_scope if rest[2] == "state" else config.answer_scope
        if len(rest) == 3 and rest[0] == "editions" and rest[2] in ("seal", "revoke", "publish"):
            return config.share_scope
    return config.scope


class _Reads:
    """The read routes the people's port (8092) and the service readers'
    port (8094) share. `who` is {kind: person, sub, role} or {kind:
    service, reader}; a service never has a person's place, never answers,
    and never sees a request's detail."""

    def _tenant_reads(self, who: dict, tenant: Tenant, rest: list, query: str, headers: dict, remote: str, path: str, expires: float):
        sub = who.get("sub")
        role = who.get("role")
        if rest[:1] in (["pages"], ["page-groups"], ["page-shares"]):
            return self._page_reads(who, tenant, rest, query, remote, path)
        if rest == ["icon"]:
            # The company's icon, for screens to draw where the company shows (docs/sessions.md, "The company's icon"): members.
            if query:
                return BAD_REQUEST
            if role not in ("owner", "member"):
                return NOT_FOUND
            found = self.store.icon(tenant)
            if found is None:
                return 404, error("not_found", "this company has no icon: draw its letter")
            heads = {"ETag": f'"{found["etag"]}"', "Cache-Control": "private, no-cache"}
            if (headers.get("if-none-match") or "").strip('"') == found["etag"]:
                return 304, b"", heads
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug)
            return 200, found, heads
        if rest == ["people"]:
            # The company's people, for anyone in it (docs/sessions.md, "People").
            if query:
                return BAD_REQUEST
            return 200, self.store.people(tenant, sub, datetime.now(timezone.utc))
        if rest[:1] == ["lines"] and len(rest) == 3 and rest[2] == "shared":
            # What was shared in a line's channel, for its Files tab (docs/sessions.md, "A channel's shared items").
            q = _query(query, {"kind", "limit"})
            limit = _number((q or {}).get("limit"), 1, 200, 100)
            target = check_target({"kind": "line", "line": urllib.parse.unquote(rest[1])}, goals=False)
            if q is None or limit is None or target is None or (q.get("kind") and q["kind"] not in Store.SHARED_KINDS):
                return BAD_REQUEST
            answer = self.store.line_shared(tenant, role, target["ref"], q.get("kind") or None, limit)
            self._audit(remote, path, "served" if answer[0] == 200 else "refused", str(answer[0]), who=self._who(who), tenant=tenant.slug)
            return answer
        if rest[:1] == ["lines"] and len(rest) == 3 and rest[2] == "status":
            # A line of work's Status (docs/sessions.md, "A line's Status"): a repository's line, `repo:<name>`.
            repo = linestatus.repo_of_key(urllib.parse.unquote(rest[1]))
            if query or repo is None:
                return BAD_REQUEST if query else NOT_FOUND
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug)
            return 200, self.store.line_status(tenant, repo, role)
        if rest[:1] == ["lines"] and len(rest) <= 2:
            # Lines of work and their people (docs/sessions.md, "Lines of work"); a line for owners, owners alone.
            if query:
                return BAD_REQUEST
            if len(rest) == 1:
                # The company's goals beside its lines, so a channel can stand for a goal and show its words (docs/sessions.md, "Goals").
                return 200, {"schema": SCHEMA, "lines": lines.lines(self.store, tenant, role, sub), "goals": self.store.goals(tenant)}
            found = lines.one(self.store, tenant, role, sub, urllib.parse.unquote(rest[1]))
            return (200, {"schema": SCHEMA, **found}) if found else NOT_FOUND
        if rest == ["people", "policy"]:
            if query:
                return BAD_REQUEST
            return 200, {k: v for k, v in self.store.people(tenant, sub, datetime.now(timezone.utc)).items() if k in ("schema", "show_times")}
        if rest == ["notify", "outside"]:
            # What will and will not reach the company's Slack or Discord (docs/sessions.md, "What will be sent"): a founder's read.
            if query:
                return BAD_REQUEST
            if who.get("kind") != "person" or role not in ("owner", "member"):
                return VIEWER if role == "viewer" else NOT_FOUND
            return 200, self.store.notify_outside(tenant, sub, role, datetime.now(timezone.utc))
        if len(rest) >= 2 and rest[0] == "sessions" and rest[1] == ids.session_id(tenant.id, pages.OWNERS_ANCHOR) and role != "owner":
            # The events of pages for owners are read by owners alone.
            return NOT_FOUND
        if len(rest) >= 2 and rest[0] == "sessions" and not overview.owner_sees(role) and rest[1] in self.store.hidden_sessions(tenant, role):
            # An owners-only job's session, its events, stream and transcript: owners alone,
            # and for anyone else as for a stranger (docs/schedules.md, "Owners only").
            return NOT_FOUND
        if len(rest) == 2 and rest[0] == "progress":
            # One larger piece of work's page (docs/sessions.md, "Progress"): owners and members.
            q = _query(query, {"days"})
            days = _number((q or {}).get("days"), progress_mod.MIN_DAYS, progress_mod.MAX_DAYS, progress_mod.DEFAULT_DAYS)
            piece_id = urllib.parse.unquote(rest[1])
            if q is None or days is None or not progress_mod.PIECE_RE.fullmatch(piece_id):
                return BAD_REQUEST if q is None or days is None else NOT_FOUND
            if who.get("kind") != "person" or role not in ("owner", "member"):
                return NOT_FOUND
            answer = progress_mod.piece(self.store.pool, tenant, role, piece_id, datetime.now(timezone.utc), days)
            self._audit(remote, path, "served" if answer else "not_found", "ok", who=self._who(who), tenant=tenant.slug)
            return (200, answer) if answer else NOT_FOUND
        if rest == ["graph"] and query:
            # One node's links both ways (docs/sessions.md, "Links"): owners and members.
            q = _query(query, {"node"})
            try:
                node = links_mod.check_node((q or {}).get("node"))
            except links_mod.Invalid:
                return BAD_REQUEST
            if who.get("kind") != "person" or role not in ("owner", "member"):
                return NOT_FOUND
            answer = self.store.links_of(tenant, node)
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug, rows=len(answer["out"]) + len(answer["in"]))
            return 200, answer
        if rest == ["graph"]:
            # The cards' edges, the company's whole map (docs/sessions.md, "Card edges").
            answer = self.store.graph(tenant)
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug, rows=len(answer["edges"]))
            return 200, answer
        if len(rest) == 2 and rest[0] == "renders":
            # A run's picture on a work post (docs/sessions.md, "Work in the channels"): owners and members.
            if query or not channelwork.ART_RE.fullmatch(rest[1]):
                return BAD_REQUEST
            if who.get("kind") != "person" or role not in ("owner", "member") or not hasattr(self, "_download"):
                return NOT_FOUND
            answer = self.store.render_file(tenant, rest[1])
            self._audit(remote, path, "served" if answer[0] == 200 else "not_found", str(answer[0]), who=self._who(who), tenant=tenant.slug)
            return self._download(answer[1], headers.get("range")) if answer[0] == 200 else answer
        if rest == ["sessions"]:
            q = _query(query, {"lane", "kind", "q", "updated_after", "limit", "cursor"})
            if q is None:
                return BAD_REQUEST
            limit = _number(q.get("limit"), 1, 200, 50)
            updated_after = parse_time(q["updated_after"]) if q.get("updated_after") else None
            if limit is None or (q.get("updated_after") and updated_after is None) or (q.get("kind") and q["kind"] not in SESSION_KINDS):
                return BAD_REQUEST
            if q.get("lane") and not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", q["lane"]):
                return BAD_REQUEST
            cursor = None
            if q.get("cursor"):
                try:
                    stamp, session_id = json.loads(base64.urlsafe_b64decode(q["cursor"] + "=" * (-len(q["cursor"]) % 4)))
                    cursor = (datetime.fromisoformat(stamp), session_id)
                    if not ids.ID_RE.fullmatch(session_id):
                        raise ValueError
                except (ValueError, TypeError, binascii.Error):
                    return BAD_REQUEST
            answer = self.store.sessions(tenant, q.get("lane"), q.get("kind"), q.get("q"), updated_after, limit, cursor, role)
            counts, cursors = self.store.people_extras(tenant, [r["session_id"] for r in answer["sessions"]], sub)
            # Each card's edges (docs/sessions.md, "Card edges"): what it waits on, blocks, is part of, came from.
            edges = self.store.card_edges(tenant, [r["session_id"] for r in answer["sessions"]])
            for row in answer["sessions"]:
                row["edges"] = edges.get(row["session_id"], [])
                row["open_requests"] = counts.get(row["session_id"], 0)
                row["seen_seq"] = cursors.get(row["session_id"], 0) if sub else None
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug, rows=len(answer["sessions"]))
            return 200, answer
        if len(rest) == 2 and rest[0] == "calls":
            # What came out of one founders' call (docs/sessions.md, "Where
            # work came from"): its tracker items and the work they became.
            if query or not CALL_DATE_RE.fullmatch(rest[1]):
                return BAD_REQUEST
            answer = self.store.call(tenant, rest[1])
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug, rows=len(answer["work"]))
            return 200, answer
        if rest == ["resolve"]:
            q = _query(query, {"ref"})
            if not q or not q.get("ref"):
                return BAD_REQUEST
            if re.fullmatch(r"Q-[1-9][0-9]{0,15}", q["ref"]):
                found = self.store.request(tenant, q["ref"], detail=False)
                self._audit(remote, path, "served" if found else "not_found", "ok", who=self._who(who), tenant=tenant.slug)
                return (200, {"schema": SCHEMA, "session_id": found["session_id"], "request_id": found["request_id"]}) if found else NOT_FOUND
            found = self.store.resolve(tenant, q["ref"])
            self._audit(remote, path, "served" if found else "not_found", "ok", who=self._who(who), tenant=tenant.slug)
            return (200, {"schema": SCHEMA, "session_id": found}) if found else NOT_FOUND
        if rest == ["changes"]:
            q = _query(query, {"after", "limit"})
            after = _number((q or {}).get("after"), 0, 2 ** 62, 0)
            limit = _number((q or {}).get("limit"), 1, 500, 500)
            if q is None or after is None or limit is None:
                return BAD_REQUEST
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug)
            return 200, self.store.changes(tenant, after, limit, role)
        if rest == ["changes", "stream"]:
            return self._live_tenant(who, tenant, query, headers, remote, path, expires)
        if rest == ["requests"]:
            q = _query(query, {"state", "session", "limit", "cursor"})
            if q is None:
                return BAD_REQUEST
            state = q.get("state") or "open"
            limit = _number(q.get("limit"), 1, 200, 50)
            cursor = _number(q.get("cursor"), 1, 2 ** 62, None) if q.get("cursor") else None
            if (state not in ("open", "answered", "expired", "withdrawn", "all") or limit is None or (q.get("cursor") and cursor is None)
                    or (q.get("session") and not (ids.ID_RE.fullmatch(q["session"]) and q["session"].startswith("ses_")))):
                return BAD_REQUEST
            answer = self.store.requests(tenant, state, q.get("session"), limit, cursor, sub, role)
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug, rows=len(answer["requests"]))
            return 200, answer
        if len(rest) == 2 and rest[0] == "requests":
            if query or not re.fullmatch(r"req_[0-9a-hjkmnp-tv-z]{26}|Q-[1-9][0-9]{0,15}", rest[1]):
                return BAD_REQUEST
            found = self.store.request(tenant, rest[1], sub, role, detail=who["kind"] == "person")
            self._audit(remote, path, "served" if found else "not_found", "ok", who=self._who(who), tenant=tenant.slug)
            return (200, found) if found else NOT_FOUND
        if len(rest) == 2 and rest[0] == "schedules":
            # One job's page on the Schedules screen.
            q = _query(query, {"tz"})
            viewer_tz = schedboard.check_tz(q["tz"]) if (q or {}).get("tz") else None
            if q is None or not overview.ID_RE.fullmatch(rest[1]) or (q.get("tz") and viewer_tz is None):
                return BAD_REQUEST
            found = schedboard.job_page(self.store.pool, tenant, role, rest[1], datetime.now(timezone.utc), viewer_tz, sub)
            self._audit(remote, path, "served" if found else "not_found", "ok", who=self._who(who), tenant=tenant.slug)
            return (200, found) if found else NOT_FOUND
        if len(rest) >= 2 and rest[0] == "sessions":
            session_id = rest[1]
            if not ids.ID_RE.fullmatch(session_id) or not session_id.startswith("ses_"):
                return BAD_REQUEST
            if len(rest) == 2:
                if query:
                    return BAD_REQUEST
                found = self.store.session(tenant, session_id)
                if found:
                    found["edges"] = self.store.card_edges(tenant, [session_id]).get(session_id, [])
                    counts, cursors = self.store.people_extras(tenant, [session_id], sub)
                    found["open_requests"] = counts.get(session_id, 0)
                    found["seen_seq"] = cursors.get(session_id, 0) if sub else None
                self._audit(remote, path, "served" if found else "not_found", "ok", who=self._who(who), tenant=tenant.slug)
                return (200, found) if found else NOT_FOUND
            if rest[2:] == ["events"]:
                q = _query(query, {"after", "limit"})
                after = _number((q or {}).get("after"), 0, 2 ** 62, 0)
                limit = _number((q or {}).get("limit"), 1, 500, 200)
                if q is None or after is None or limit is None:
                    return BAD_REQUEST
                page = self.store.events(tenant, session_id, after, limit)
                self._audit(remote, path, "served" if page else "not_found", "ok", who=self._who(who), tenant=tenant.slug)
                return (200, page) if page is not None else NOT_FOUND
            if rest[2:] == ["ticket"]:
                # The ticket the ghost was given (docs/sessions.md): the company's owners and members only.
                if query or who["kind"] != "person" or who.get("role") not in ("owner", "member"):
                    self._audit(remote, path, "refused", "ticket_owners_and_members", who=self._who(who), tenant=tenant.slug)
                    return NOT_FOUND if who["kind"] != "person" or who.get("role") not in ("owner", "member") else BAD_REQUEST
                found = self.store.ticket_given(tenant, session_id)
                self._audit(remote, path, "served" if found else "not_found", "ok", who=self._who(who), tenant=tenant.slug)
                return (200, found) if found else NOT_FOUND
            if rest[2:3] == ["diffs"] and len(rest) == 4:
                # A code-carrying step's diff (docs/sessions.md, "A step's diff"): capped, or whole with ?all=1.
                q = _query(query, {"all"})
                seq = _number(rest[3], 1, 2 ** 62, None)
                if q is None or seq is None or (q.get("all") not in (None, "1")):
                    return BAD_REQUEST
                found = self.store.step_diff(tenant, session_id, seq, every=q.get("all") == "1")
                self._audit(remote, path, "served" if found else "not_found", "ok", who=self._who(who), tenant=tenant.slug)
                return (200, found) if found else NOT_FOUND
            if rest[2:3] == ["transcript"] and rest[3:] in ([], ["stream"]):
                return self._transcript(who, tenant, session_id, rest[3:] == ["stream"], query, headers, remote, path, expires)
            if rest[2:] == ["stream"]:
                q = _query(query, {"after"})
                after = _number((q or {}).get("after"), 0, 2 ** 62, 0)
                last = headers.get("last-event-id")
                if last is not None:
                    after = _number(last, 0, 2 ** 62, 0)
                if q is None or after is None:
                    return BAD_REQUEST
                if self.store.events(tenant, session_id, 0, 1) is None:
                    return NOT_FOUND
                if not self.streams.acquire(blocking=False):
                    self._audit(remote, path, "refused", "too_many_streams", who=self._who(who), tenant=tenant.slug)
                    return UNAVAILABLE
                self._audit(remote, path, "streaming", "ok", who=self._who(who), tenant=tenant.slug, after=after)
                return self._stream(tenant, session_id, after, expires)
        return NOT_FOUND

    def _overview(self, route: str, query: str, tenants: list, sub: str | None, remote: str, path: str, who: str):
        """/v1/command, /schedules, /calendar, /crew, /tracker, /stats: each company the caller
        may read, one at a time under its own row-level security, side by
        side. `companies` narrows; a company that is not the caller's is
        simply absent, never an error (no oracle)."""
        q = _query(query, OVERVIEW_QUERY[route])
        if q is None:
            return BAD_REQUEST
        if q.get("companies"):
            wanted = q["companies"].split(",")
            if len(wanted) > 20 or not all(_NAME_RE.fullmatch(w) for w in wanted):
                return BAD_REQUEST
            tenants = [(t, role) for t, role in tenants if t.slug in wanted]
        now = datetime.now(timezone.utc)
        if route.startswith("schedules/") or route == "schedule-templates":
            # The Schedules screen: the viewer's clock (`tz`, an IANA zone),
            # else each job's own.
            viewer_tz = schedboard.check_tz(q["tz"]) if q.get("tz") else None
            if q.get("tz") and viewer_tz is None:
                return BAD_REQUEST
            if route == "schedules/board":
                answer = schedboard.board(self.store.pool, tenants, now, viewer_tz, sub)
            elif route == "schedule-templates":
                answer = schedtemplates.listing(self.store.pool, tenants, now, viewer_tz)
            else:
                start, end = parse_time(q.get("from")), parse_time(q.get("to"))
                if start is None or end is None or not start < end <= start + timedelta(days=schedboard.MAX_RUN_DAYS):
                    return BAD_REQUEST
                answer = schedboard.runs(self.store.pool, tenants, start, end, now, viewer_tz, sub)
            self._audit(remote, path, "served", "ok", who=who, companies=len(tenants))
            return 200, answer
        if route == "connections":
            answer = connection_feed.view(self.store.pool, tenants, now, overview.as_tenant, self.config.tenants.get)
        elif route == "schedules":
            if q.get("include_removed") not in (None, "", "true", "false"):
                return BAD_REQUEST
            answer = overview.schedules(self.store.pool, tenants, now, q.get("include_removed") == "true")
        elif route == "calendar":
            start, end = parse_time(q.get("from")), parse_time(q.get("to"))
            if start is None or end is None or not start < end <= start + timedelta(days=overview.MAX_CALENDAR_DAYS):
                return BAD_REQUEST
            answer = overview.calendar(self.store.pool, tenants, start, end, now, sub=sub)
        elif route == "crew":
            days = _number(q.get("days"), 1, 30, 7)
            if days is None:
                return BAD_REQUEST
            answer = overview.crew(self.store.pool, tenants, now, days)
        elif route == "tracker":
            assignee, shown = q.get("assignee") or None, q.get("open")
            if shown not in (None, "", "true", "false") or (assignee is not None and not re.fullmatch(r"me|ghost:[a-z0-9_]{1,40}|[^\x00-\x1f\x7f]{1,80}",
                                                                                                         assignee)):
                return BAD_REQUEST
            if assignee == "me" and not sub:
                return BAD_REQUEST
            answer = overview.tracker_view(self.store.pool, tenants, sub, assignee, shown != "false")
        elif route == "wakes":
            answer = wakes.wakes(self.store.pool, tenants, now)
        elif route == "plans":
            answer = plans.plans(self.store.pool, tenants, now)
        elif route == "progress":
            # Larger pieces of work (docs/sessions.md, "Progress"): owners and members only, kept a minute like the statistics.
            days = _number(q.get("days"), progress_mod.MIN_DAYS, progress_mod.MAX_DAYS, progress_mod.DEFAULT_DAYS)
            if days is None:
                return BAD_REQUEST
            key = ("progress", who, tuple((t.slug, role) for t, role in tenants), days)
            answer = self.stats_cache.get(key)
            if answer is None:
                answer = progress_mod.progress(self.store.pool, tenants, now, days)
                self.stats_cache.put(key, answer)
        elif route == "stats":
            days = _number(q.get("days"), stats.MIN_DAYS, stats.MAX_DAYS, stats.DEFAULT_DAYS)
            bucket = q.get("bucket") or "day"
            if days is None or bucket not in stats.BUCKETS:
                return BAD_REQUEST
            # Cheap enough to poll: the same reader, companies and window
            # within a minute get the same answer.
            key = (who, tuple((t.slug, role) for t, role in tenants), days, bucket)
            answer = self.stats_cache.get(key)
            if answer is None:
                answer = stats.stats(self.store.pool, tenants, sub, now, days, bucket, self._requests_of(sub))
                self.stats_cache.put(key, answer)
        else:
            days, done_limit = _number(q.get("days"), 1, 31, 7), _number(q.get("done_limit"), 1, 100, 30)
            if days is None or done_limit is None or q.get("view") not in (None, "", "full", "counts"):
                return BAD_REQUEST
            if q.get("view") == "counts":
                # The bar and Peek, every half minute: the counts, each
                # company's, and the one item at the top; no lists.
                days, done_limit = 1, 100

            answer = overview.command(self.store.pool, tenants, sub, now, days, done_limit, self._requests_of(sub), STALE_AFTER_SECONDS)
            if q.get("view") == "counts":
                answer = overview.counts_only(answer)
        self._audit(remote, path, "served", "ok", who=who, companies=len(tenants))
        return 200, answer

    def _page_reads(self, who: dict, tenant: Tenant, rest: list, query: str, remote: str, path: str):
        """A company's pages (docs/pages.md): the list, the sources a page
        can show, one page with its versions, one version, and the live
        page with every widget's reading. A service reader reads the pages
        for members, never one for owners."""
        role = who.get("role") if who["kind"] == "person" else "service"
        now = datetime.now(timezone.utc).replace(microsecond=0)
        if rest[:1] == ["page-groups"]:
            # Groups of pages (docs/pages.md, "Groups"): the list, and one with its pages.
            if query:
                return BAD_REQUEST
            if rest == ["page-groups"]:
                return 200, pages.groups(self.store, tenant, role)
            if len(rest) == 2 and pages.GROUP_ID_RE.fullmatch(rest[1]):
                return pages.group(self.store, tenant, role, rest[1])
            return NOT_FOUND
        if rest == ["pages", "names"]:
            # The names an owner marked as the company's own: owners only.
            if query:
                return BAD_REQUEST
            if role != "owner":
                return NOT_FOUND
            return 200, {"schema": 1, "names": pages.allowed_list(self.store, tenant)}
        if rest == ["pages", "templates"]:
            # The company's page templates, per line of work or call series (docs/pages.md, "Templates").
            q = _query(query, {"line", "series"})
            if q is None or (q.get("line") and not pages.TEMPLATE_LINE_RE.fullmatch(q["line"])) or (q.get("series") and not pages.TEMPLATE_SERIES_RE.fullmatch(q["series"])):
                return BAD_REQUEST
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug)
            return 200, pages.templates(self.store, tenant, role, q.get("line") or None, q.get("series") or None)
        if rest == ["pages", "search"]:
            # What pages say, searched (docs/pages.md, "Searching what pages say"; the related change): the reader's own access.
            q = _query(query, {"q", "limit"})
            limit = _number((q or {}).get("limit"), 1, 50, 20)
            if q is None or limit is None or not 1 <= len((q.get("q") or "").strip()) <= 80:
                return BAD_REQUEST
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug)
            return 200, pages.search(self.store, tenant, role, q["q"], limit)
        if rest == ["pages"]:
            q = _query(query, {"q", "call", "pinned", "limit", "since", "until"})
            limit = _number((q or {}).get("limit"), 1, 200, 50)
            if (q is None or limit is None or (q.get("call") and not pages.CALL_DATE_RE.fullmatch(q["call"]))
                    or any(q.get(k) and not pages.CALL_DATE_RE.fullmatch(q[k]) for k in ("since", "until"))
                    or q.get("pinned") not in (None, "", "true", "false") or len(q.get("q") or "") > 80):
                return BAD_REQUEST
            pinned = None if not q.get("pinned") else q["pinned"] == "true"
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug)
            return 200, pages.listing(self.store, tenant, role, q.get("q") or None, q.get("call") or None, pinned, limit, q.get("since") or None,
                                      q.get("until") or None)
        if rest == ["pages", "sources"]:
            if query or role == "viewer":
                return BAD_REQUEST if query else NOT_FOUND
            return 200, pages.sources(self.store, tenant)
        if rest[:1] == ["page-shares"]:
            # Shares (docs/pages.md, "Sharing"): an owner sees every one, a member their own.
            if query or role not in ("owner", "member"):
                return BAD_REQUEST if query else NOT_FOUND
            if rest == ["page-shares", "policy"]:
                return 200, {"schema": 1, **pages.share_policy(self.store, tenant), "lapse_by": self.store.lapse_by()}
            if rest == ["page-shares"]:
                return pages.shares(self.store, tenant, {"kind": "person", "id": who.get("sub"), "role": role})
            return NOT_FOUND
        if rest == ["pages", "shared-with-me"]:
            if query or role not in ("owner", "member"):
                return BAD_REQUEST if query else NOT_FOUND
            return 200, {"schema": 1, "pages": pages.shared_with(self.store, tenant, who.get("sub"), role)}
        if rest == ["pages", "deleted"]:
            # Pages deleted and still restorable (docs/pages.md, "Life of a page").
            if query:
                return BAD_REQUEST
            return 200, pages.deleted(self.store, tenant, role)
        if len(rest) == 5 and rest[2] == "widgets" and rest[4] == "diagram" and pages.PAGE_ID_RE.fullmatch(rest[1]) and role != "viewer" \
                and pages.WIDGET_ID_RE.fullmatch(rest[3]):
            # A diagram widget drawn in one look and theme (docs/pages.md, "Diagrams").
            q = dict(urllib.parse.parse_qsl(query)) if query else {}
            if set(q) - {"look", "theme", "version", "detail"} or (q.get("version") and not (q["version"].isdigit() and 1 <= int(q["version"]) <= pages.MAX_VERSIONS)):
                return BAD_REQUEST
            return pages.diagram_drawing(self.store, tenant, role, rest[1], rest[3], q.get("look", pages.diagram.DEFAULT_LOOK), q.get("theme", "dark"),
                                         int(q["version"]) if q.get("version") else None, q.get("detail", "route"))
        if len(rest) < 2 or not pages.PAGE_ID_RE.fullmatch(rest[1]) or query or role == "viewer":
            return NOT_FOUND if role == "viewer" else BAD_REQUEST
        if len(rest) == 2:
            return self._or_tombstone(pages.one(self.store, tenant, role, rest[1]), tenant, role, rest[1])
        if rest[2:] == ["card"]:
            # A page as a reference anywhere (forwarding): the reader's own access decides;
            # a deleted one answers its tombstone, so a referrer draws it.
            return self._or_tombstone(pages.card(self.store, tenant, role, rest[1]), tenant, role, rest[1])
        if rest[2:] == ["shown"]:
            return pages.shown_list(self.store, tenant, role, rest[1])
        if rest[2:] == ["shares"]:
            return pages.shares(self.store, tenant, {"kind": "person", "id": who.get("sub"), "role": role}, rest[1])
        if rest[2:] == ["comments"]:
            answer = pages.comments(self.store, tenant, role, rest[1])
            if answer[0] == 200:
                # Who wrote each, in words (their name in the trackers, else "a member"), never their account id.
                for thread in answer[1]["comments"]:
                    for item in [thread] + thread["replies"]:
                        if item["by"].get("kind") == "person":
                            item["by"] = {"kind": "person", "name": self.store.person_name(tenant, item["by"].pop("id", None))}
            return answer
        if len(rest) == 4 and rest[2] == "shown" and rest[3].isdigit() and 1 <= int(rest[3]) <= pages.MAX_SHOWN_A_PAGE:
            # A copy as shown: drawn from what was kept, never read again.
            return pages.shown_one(self.store, tenant, role, rest[1], int(rest[3]))
        if rest[2:] == ["live"]:
            answer = self._or_tombstone(pages.live(self.store, tenant, role, rest[1], self._page_compute(tenant, role, who.get("sub")), now),
                                        tenant, role, rest[1])
            self._audit(remote, path, "served" if answer[0] == 200 else "not_found", "ok", who=self._who(who), tenant=tenant.slug)
            return answer
        if len(rest) == 4 and rest[2] == "versions" and rest[3].isdigit() and 1 <= int(rest[3]) <= pages.MAX_VERSIONS:
            return pages.one(self.store, tenant, role, rest[1], int(rest[3]))
        return NOT_FOUND

    def _share_told(self, conn, tenant: Tenant, by_sub: str, to_sub: str, share: dict) -> None:
        """Someone shared a page with this person inside the company: a notice (a card)."""
        who_ = self.store.person_name(tenant, by_sub)
        insert_notice(conn, tenant, to_sub, f"page-shared:{share['share_id']}", None, None, "show", "digest", "card", None,
                      f"{who_} shared \"{share['title']}\" with you"[:160], f"/pages/{share['page_id']}", 0)

    def _share_owners_told(self, conn, tenant: Tenant, by_sub: str, share: dict) -> None:
        """A member shared a page outside the company: each owner is told (never the label)."""
        who_ = self.store.person_name(tenant, by_sub)
        for owner, role in tenant.members:
            if role == "owner":
                insert_notice(conn, tenant, owner, f"page-shared-outside:{share['page_id']}:{secrets.token_hex(4)}", None, None, "show", "digest", "card", None,
                              f"{who_} shared \"{share['title']}\" outside the company ({share['links']} link{'s' if share['links'] > 1 else ''})"[:160],
                              f"/pages/{share['page_id']}", 0)

    def _or_tombstone(self, answer: tuple, tenant: Tenant, role: str, pid: str) -> tuple:
        """A page's read, or, for a page deleted and still restorable, its tombstone (410)."""
        if answer[0] != 404 or role == "service":
            return answer
        found = pages.tombstone(self.store, tenant, role, pid)
        return found if found[0] == 410 else answer

    def _page_compute(self, tenant: Tenant, role: str, sub: str | None):
        """The store's own page sources, read for one company with the
        overview's code (and the statistics' minute cache)."""
        return page_compute(self.store, self.stats_cache, tenant, None if role == "service" else role, sub,
                            self._requests_of(sub) if role != "service" else (lambda _t, _r: []))

    def _requests_of(self, sub: str | None):
        """The open requests a person may answer, per company (none for a
        service, a viewer or a stranger): the Command Center's and the
        statistics' "needs you" alike."""
        def requests_of(tenant: Tenant, role: str | None) -> list:
            if not sub or role not in ("owner", "member"):
                return []
            return self.store.open_requests_for(tenant, sub, role)

        return requests_of

    @staticmethod
    def _who(who: dict) -> str:
        return who.get("sub") or f"reader:{who['reader'].name}"

    def _stream(self, tenant: Tenant, session_id: str, after: int, expires: float) -> Stream:
        flag = self.notifier.subscribe(tenant.id, session_id)
        stopped = threading.Event()

        def chunks():
            yield b"retry: 5000\n\n"
            last = after
            while not stopped.is_set():
                # A token is good for a short time; the stream ends with it
                # and the client comes back with a new one and Last-Event-ID.
                if self.clock() >= expires:
                    yield b"event: token-expired\ndata: {}\n\n"
                    return
                flag.clear()
                try:
                    page = self.store.events(tenant, session_id, last, 200)
                except Busy:
                    page = {"events": []}
                if page is None:
                    return
                for event in page["events"]:
                    last = event["seq"]
                    yield f"id: {event['seq']}\nevent: {event['type']}\ndata: ".encode("ascii") + dumps(event) + b"\n\n"
                if len(page["events"]) == 200:
                    continue
                if not flag.wait(HEARTBEAT_SECONDS):
                    yield b": keep-alive\n\n"

        def close():
            stopped.set()
            self.notifier.unsubscribe(tenant.id, session_id, flag)
            self.streams.release()

        return Stream(chunks(), close)

    def _live(self, sources: list, kinds: tuple, session_id: str | None, expires: float, single: bool, release, role_of=None, owner_of=None,
              resumed: bool = False) -> Stream:
        return live_stream(self.store, self.notifier, self.clock, sources, kinds, session_id, expires, single, release, role_of, resumed, owner_of)

    def _live_tenant(self, who: dict, tenant: Tenant, query: str, headers: dict, remote: str, path: str, expires: float):
        """GET /v1/t/{t}/changes/stream: one company's changes."""
        q = _query(query, {"after", "types", "session"})
        if q is None:
            return BAD_REQUEST
        kinds = _live_kinds(q.get("types"))
        last = headers.get("last-event-id")
        after = _number(last if last is not None else q.get("after"), 0, 2 ** 62, None)
        if (kinds is None or (last is not None and after is None) or (q.get("after") and after is None)
                or (q.get("session") and not (ids.ID_RE.fullmatch(q["session"]) and q["session"].startswith("ses_")))):
            return BAD_REQUEST
        role_of = None
        if who["kind"] == "person":
            sub = who["sub"]

            def role_of(t, sub=sub):
                role = self.store.member_role(t, sub)
                return None if role is None else role in ("owner", "member")
        owner_of = (lambda t, sub=who.get("sub"): self.store.member_role(t, sub) == "owner") if who["kind"] == "person" else None
        if not self.streams.acquire(blocking=False):
            self._audit(remote, path, "refused", "too_many_streams", who=self._who(who), tenant=tenant.slug)
            return UNAVAILABLE
        self._audit(remote, path, "streaming", "ok", who=self._who(who), tenant=tenant.slug, after=after)
        full = who["kind"] == "service" or who.get("role") in ("owner", "member")
        return self._live([_LiveSource(tenant, after, full)], kinds, q.get("session"), expires, True, self.streams.release, role_of,
                          owner_of=owner_of, resumed=after is not None)

    def _transcript(self, who: dict, tenant: Tenant, session_id: str, follow: bool, query: str, headers: dict, remote: str, path: str,
                    expires: float):
        """A session's transcript (docs/sessions.md, "Transcripts"): a page,
        or followed live. People of the company only: a service reader (the
        board, the bridge) gets none; a viewer gets the lines without their
        words."""
        if who["kind"] != "person":
            self._audit(remote, path, "refused", "transcript_people_only", who=self._who(who), tenant=tenant.slug)
            return NOT_FOUND
        body = who.get("role") in ("owner", "member")
        q = _query(query, {"after"} if follow else {"after", "limit"})
        after = _number((q or {}).get("after"), 0, 2 ** 62, 0)
        limit = _number((q or {}).get("limit"), 1, 500, 200)
        if follow and headers.get("last-event-id") is not None:
            after = _number(headers["last-event-id"], 0, 2 ** 62, 0)
        if q is None or after is None or limit is None:
            return BAD_REQUEST
        first = self.store.transcript(tenant, session_id, after, 1 if follow else limit, body)
        if first is None:
            self._audit(remote, path, "not_found", "ok", who=self._who(who), tenant=tenant.slug)
            return NOT_FOUND
        if not follow:
            self._audit(remote, path, "served", "ok", who=self._who(who), tenant=tenant.slug, rows=len(first["lines"]))
            return 200, first
        if not self.streams.acquire(blocking=False):
            self._audit(remote, path, "refused", "too_many_streams", who=self._who(who), tenant=tenant.slug)
            return UNAVAILABLE
        self._audit(remote, path, "streaming", "ok", who=self._who(who), tenant=tenant.slug, after=after)
        flag = self.notifier.subscribe(tenant.id, session_id, transcripts.NOTIFY_CHANNEL)
        stopped = threading.Event()

        def chunks():
            yield b"retry: 5000\n\n"
            last, said = after, None
            while not stopped.is_set():
                if self.clock() >= expires:
                    yield b"event: token-expired\ndata: {}\n\n"
                    return
                flag.clear()
                try:
                    page = self.store.transcript(tenant, session_id, last, 200, body)
                except Busy:
                    page = {"lines": [], "state": said}
                if page is None:
                    return
                for line in page["lines"]:
                    last = line["n"]
                    yield f"id: {line['n']}\nevent: line\ndata: ".encode("ascii") + dumps(line) + b"\n\n"
                state = page.get("state")
                if state is not None and (said is None or {k: state[k] for k in ("live", "trimmed", "say")} != {k: said[k] for k in ("live", "trimmed", "say")}):
                    said = state
                    yield b"event: state\ndata: " + dumps(state) + b"\n\n"
                if len(page["lines"]) == 200:
                    continue
                if not flag.wait(HEARTBEAT_SECONDS):
                    yield b": keep-alive\n\n"

        def close():
            stopped.set()
            self.notifier.unsubscribe(tenant.id, session_id, flag, transcripts.NOTIFY_CHANNEL)
            self.streams.release()

        return Stream(chunks(), close)

    def _wait_notices(self, tenants: list, subs: set, after: int, wait: int) -> dict:
        """A long poll of the notices: woken when a notice of one of these
        tenants is written (`ses_notices`), and looking again at least every
        NOTICE_WAIT_RECHECK_SECONDS whatever happens."""
        deadline = time.monotonic() + wait
        flag = threading.Event()
        for tenant in tenants:
            self.notifier.subscribe(tenant.id, Notifier.ANY, "ses_notices", flag)
        try:
            while True:
                flag.clear()
                page = self.store.notices(tenants, subs, after)
                left = deadline - time.monotonic()
                if page["notices"] or left <= 0:
                    return page
                flag.wait(min(left, NOTICE_WAIT_RECHECK_SECONDS))
        finally:
            for tenant in tenants:
                self.notifier.unsubscribe(tenant.id, Notifier.ANY, flag, "ses_notices")

    def _audit(self, remote: str, path: str, decision: str, reason: str, **more) -> None:
        """One line per request: never a token, never an event."""
        route = re.sub(r"(ses|req)_[0-9a-hjkmnp-tv-z]{26}", "{id}", path)[:200]
        self.log(event="read", route=route, decision=decision, reason=reason, remote=remote, port=self.port_name, **more)


SCOPE_MISSING = (403, error("scope_missing", "this needs a scope the token does not carry"))
VIEWER = (403, error("forbidden", "a viewer reads only"))


@dataclass
class ReaderPort(_Reads):
    """8092: the people's API, for members of a tenant with a Bromigos
    access token: `lab:read` to read, `ghosts:answer` to answer, keep a read
    place, presence and preferences. Unknown tenant, not a member, unknown
    session or request: all 404. GET /v1/keys needs no token."""
    store: Store
    config: Config
    jwks: Jwks
    notifier: Notifier
    log: object = log_line
    clock: object = time.time
    streams: threading.BoundedSemaphore = field(default_factory=lambda: threading.BoundedSemaphore(MAX_STREAMS))
    sleep: object = time.sleep
    port_name: str = "people"
    # Slice 2b: personal access tokens, through the account system.
    introspector: Introspector | None = None
    # /v1/stats: each answer kept a minute per person and company set.
    stats_cache: stats.Cache = field(default_factory=stats.Cache)

    def body_limit(self, method: str, target: str) -> int:
        if method not in ("POST", "PUT"):
            return 0
        path = target.partition("?")[0]
        if path.endswith("/own/append"):
            return 65536
        if path.endswith("/pages"):
            return pages.MAX_DECLARATION_BYTES + 16384
        if path.endswith("/messages") or path.endswith("/editions") or path.endswith("/direction"):
            return 16384
        # A company's own emoji: one image, or a pack's images, sent as base64 (docs/sessions.md, "Custom emoji").
        if path.endswith("/emoji"):
            return (emoji_mod.MAX_BYTES * 4) // 3 + 4096
        if path.endswith("/emoji-packs"):
            return emoji_mod.MAX_PACK_IMAGES * ((emoji_mod.MAX_BYTES * 4) // 3 + 512) + 8192
        return 4096

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b""):
        path, _, query = target.partition("?")
        parts = path.split("/")
        if parts[:2] != ["", "v1"] or len(parts) < 3 or parts[2] not in ("me", "t", "keys", "command", "schedules", "calendar", "crew", "tracker",
                                                                            "stats", "connections", "schedule-templates", "wakes", "plans", "documents", "progress"):
            return NOT_FOUND
        wanted = _route_method(parts[2:])
        if wanted is None:
            return NOT_FOUND
        if method not in wanted.split("|"):
            return NOT_ALLOWED
        if parts[2:] == ["keys"]:
            if query:
                return BAD_REQUEST
            try:
                return 200, {"schema": SCHEMA, "resolution": self.store.signer.public_keys()}
            except NoKey:
                return UNAVAILABLE
        authorization = headers.get("authorization") or ""
        match = _BEARER_JWT_RE.fullmatch(authorization)
        pat = _BEARER_PAT_RE.fullmatch(authorization) if match is None else None
        if match is None and pat is None:
            self._audit(remote, path, "refused", "no_bearer_token")
            return UNAUTHORIZED
        try:
            if pat is not None:
                if self.introspector is None:
                    raise Refused("pats_off")
                claims = self.introspector.check(pat.group(1))
            else:
                claims = verify_reader(match.group(1), self.jwks, self.config, self.clock())
        except Refused as refused:
            self._audit(remote, path, "refused", refused.reason)
            return UNAUTHORIZED
        except Unavailable:
            self._audit(remote, path, "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        sub = claims["sub"]
        try:
            return no_account_ids(self._route(method, parts[2:], query, headers, sub, claims, remote, path, body), parts, self.config, self.store)
        except Busy:
            self._audit(remote, path, "unavailable", "database", sub=sub)
            return UNAVAILABLE

    def _body(self, body: bytes) -> dict | None:
        try:
            return json_object(body, depth=5)
        except ValueError:
            return None

    def _wheel(self, method: str, tenant: Tenant, rest: list, query: str, headers: dict, sub: str, role: str, claims: dict, remote: str,
               path: str, body: bytes):
        """The wheel (docs/sessions.md, "The wheel"): take it and read its
        state (`…/wheel`), watch or hold it (`…/wheel/out`, server-sent
        events), type (`…/wheel/in`) and hand it back (`…/wheel/handback`).
        Taking, typing and handing back need ghosts:answer, which no script's
        token carries; watching is for owners and members."""
        session_id = rest[1]
        if not ids.ID_RE.fullmatch(session_id) or not session_id.startswith("ses_"):
            return BAD_REQUEST
        what = rest[3] if len(rest) == 4 else ""
        if what == "" and method == "GET":
            if query:
                return BAD_REQUEST
            answer = self.store.wheel_state(tenant, sub, role, session_id)
            self._audit(remote, path, "served" if answer[0] == 200 else "not_found", "ok", sub=sub, tenant=tenant.slug)
            return answer
        if what == "out":
            return self._wheel_out(tenant, session_id, query, headers, sub, role, claims, remote, path)
        data = self._body(body)
        if data is None or data.get("schema", SCHEMA) != SCHEMA or isinstance(data.get("schema"), bool):
            return BAD_REQUEST
        if what == "":
            device = data.get("device")
            if (set(data) - {"schema", "key", "device", "cols", "rows"} or not (isinstance(data.get("key"), str) and re.fullmatch(r"[0-9a-f]{32}", data["key"]))
                    or not isinstance(device, dict) or set(device) - {"id", "surface"} or device.get("surface") not in SURFACES
                    or (device.get("id") is not None and not (isinstance(device["id"], str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", device["id"])))):
                return BAD_REQUEST
            cols, rows = data.get("cols", 120), data.get("rows", 40)
            if not _whole(cols) or not _whole(rows) or not 20 <= cols <= 500 or not 5 <= rows <= 200:
                return BAD_REQUEST
            answer = self.store.take_wheel(tenant, sub, role, session_id, {"key": data["key"], "device": device, "cols": cols, "rows": rows})
            self._audit(remote, path, "requested" if answer[0] == 202 else "refused", str(answer[0]), sub=sub, tenant=tenant.slug)
            return answer
        if what == "in":
            resize = data.get("resize")
            if (set(data) - {"schema", "epoch", "seq", "data", "resize"} or not _whole(data.get("epoch")) or not _whole(data.get("seq"))
                    or not 1 <= data["seq"] < 2 ** 62 or ("data" in data) == ("resize" in data)):
                return BAD_REQUEST
            if resize is not None:
                if (not isinstance(resize, dict) or set(resize) != {"cols", "rows"} or not _whole(resize["cols"]) or not _whole(resize["rows"])
                        or not 20 <= resize["cols"] <= 500 or not 5 <= resize["rows"] <= 200):
                    return BAD_REQUEST
                frame = {"epoch": data["epoch"], "seq": data["seq"], "resize": {"cols": resize["cols"], "rows": resize["rows"]}}
            else:
                raw = wheels.unb64(data.get("data"), wheels.MAX_INPUT_FRAME)
                if not raw:
                    return BAD_REQUEST
                frame = {"epoch": data["epoch"], "seq": data["seq"], "data": raw}
            # Counts only in the log: never what was typed.
            return self.store.wheel_input(tenant, sub, session_id, frame)
        if what == "handback":
            if (set(data) - {"schema", "epoch", "mode", "note"} or not _whole(data.get("epoch")) or data.get("mode") not in ("ghost", "finish")
                    or (data.get("note") is not None and not (isinstance(data["note"], str) and len(data["note"]) <= 300))):
                return BAD_REQUEST
            note = _clean_line(redact(scrub.clean(data["note"])), 300, "note") if data.get("note") and data["note"].strip() else None
            answer = self.store.wheel_handback(tenant, sub, session_id, {"epoch": data["epoch"], "mode": data["mode"], "note": note})
            self._audit(remote, path, "handback" if answer[0] == 202 else "refused", str(answer[0]), sub=sub, tenant=tenant.slug)
            return answer
        return NOT_FOUND

    def _wheel_out(self, tenant: Tenant, session_id: str, query: str, headers: dict, sub: str, role: str, claims: dict, remote: str, path: str):
        """The terminal's output as server-sent events: `event: frame` with
        `{epoch, seq, data}` (base64), `event: state` when the wheel's state
        or its watchers change, `event: gap` when frames fell out of the ring,
        `event: end` when the wheel is over. The holder (with ghosts:answer)
        gets the raw terminal and keeps the wheel alive by being connected;
        every other owner or member gets whole lines, scrubbed, and is
        counted as watching. A viewer watches nothing."""
        if role not in ("owner", "member"):
            return 403, {**error("forbidden", "a viewer does not watch the wheel"), "say": "Only owners and members of this company can watch the wheel."}
        q = _query(query, {"after"})
        after = _number((q or {}).get("after"), 0, 2 ** 62, 0)
        if headers.get("last-event-id") is not None:
            after = _number(headers["last-event-id"], 0, 2 ** 62, 0)
        if q is None or after is None:
            return BAD_REQUEST
        wheel = self.store.wheels.get(tenant.id, session_id)
        if wheel is None or wheel.state not in wheels.LIVE:
            if self.store.events(tenant, session_id, 0, 1) is None:
                return NOT_FOUND
            return 409, {**error("not_held", "no one has the wheel"), "say": "No one has the wheel of this work now."}
        holder = wheel.holder["sub"] == sub and self.config.answer_scope in scopes_of(claims)
        if not self.streams.acquire(blocking=False):
            self._audit(remote, path, "refused", "too_many_streams", sub=sub, tenant=tenant.slug)
            return UNAVAILABLE
        expires = float(claims["exp"])
        self._audit(remote, path, "streaming", "holder" if holder else "watcher", sub=sub, tenant=tenant.slug)
        stopped = threading.Event()
        clock = self.store.wheels.clock

        def view() -> dict:
            return self.store.wheel_view(tenant, wheel, sub, role)

        def chunks():
            yield b"retry: 2000\n\n"
            last, seen_version, said = after, -1, None
            while not stopped.is_set():
                if self.clock() >= expires:
                    yield b"event: token-expired\ndata: {}\n\n"
                    return
                with wheel.cond:
                    now = clock()
                    if holder:
                        wheel.last_holder = now
                    else:
                        wheel.watchers[sub] = now
                        wheel.watched.add(sub)
                    quiet = wheel.version == seen_version and not wheel.cond.wait(HEARTBEAT_SECONDS)
                    seen_version = wheel.version
                    frames, lost = wheel.frames_after(last, holder)
                    state = wheel.state
                if lost:
                    yield b"event: gap\ndata: {}\n\n"
                for seq, data in frames:
                    last = seq
                    yield f"id: {seq}\nevent: frame\ndata: ".encode("ascii") + dumps({"epoch": wheel.epoch, "seq": seq, "data": wheels.b64(data)}) + b"\n\n"
                current = view()
                shown = {k: current.get(k) for k in ("state", "watchers", "mode", "held_at")}
                if shown != said:
                    said = shown
                    yield b"event: state\ndata: " + dumps(current) + b"\n\n"
                if state not in wheels.LIVE:
                    yield b"event: end\ndata: " + dumps({"epoch": wheel.epoch, "state": state, "reason": wheel.reason}) + b"\n\n"
                    return
                if quiet:
                    yield b": keep-alive\n\n"

        def close():
            stopped.set()
            with wheel.cond:
                if not holder:
                    wheel.watchers.pop(sub, None)
                wheel.version += 1
                wheel.cond.notify_all()
            self.streams.release()

        return Stream(chunks(), close)

    def _live_person(self, query: str, headers: dict, sub: str, claims: dict, remote: str, path: str):
        """GET /v1/me/stream: the changes of every company the person
        belongs to (or those `companies` names), one stream, one cursor."""
        q = _query(query, {"after", "types", "companies"})
        if q is None:
            return BAD_REQUEST
        kinds = _live_kinds(q.get("types"))
        raw = headers.get("last-event-id") if headers.get("last-event-id") is not None else q.get("after")
        vector = _live_vector(raw) if raw else None
        wanted = q["companies"].split(",") if q.get("companies") else None
        if kinds is None or (raw and vector is None) or (wanted and (len(wanted) > 20 or not all(_NAME_RE.fullmatch(w) for w in wanted))):
            return BAD_REQUEST
        mine = {t["slug"]: t["role"] for t in self.store.tenants_of(sub)}
        sources = [_LiveSource(tenant, (vector or {}).get(slug), mine[slug] in ("owner", "member")) for slug, tenant in self.config.tenants.items()
                   if slug in mine and (wanted is None or slug in wanted)]
        if not sources:
            self._audit(remote, path, "refused", "no_company", sub=sub)
            return NOT_FOUND
        if not self.streams.acquire(blocking=False):
            self._audit(remote, path, "refused", "too_many_streams", sub=sub)
            return UNAVAILABLE
        self._audit(remote, path, "streaming", "ok", sub=sub, companies=len(sources))

        def role_of(tenant):
            role = self.store.member_role(tenant, sub)
            return None if role is None else role in ("owner", "member")

        def owner_of(tenant):
            return self.store.member_role(tenant, sub) == "owner"
        return self._live(sources, kinds, None, float(claims["exp"]), False, self.streams.release, role_of, owner_of=owner_of, resumed=vector is not None)

    def _route(self, method: str, parts: list, query: str, headers: dict, sub: str, claims: dict, remote: str, path: str, body: bytes):
        if _scope_of(self.config, method, parts) not in scopes_of(claims):
            self._audit(remote, path, "refused", "scope_missing", sub=sub)
            return SCOPE_MISSING
        if parts == ["me"]:
            if query:
                return BAD_REQUEST
            tenants = self.store.tenants_of(sub)
            self._audit(remote, path, "served", "ok", sub=sub)
            return 200, {"schema": SCHEMA, "sub": sub, "tenants": tenants}
        if parts in OVERVIEW_ROUTES:
            mine = {t["slug"]: t["role"] for t in self.store.tenants_of(sub)}
            tenants = [(tenant, mine[slug]) for slug, tenant in self.config.tenants.items() if slug in mine]
            return self._overview("/".join(parts), query, tenants, sub, remote, path, sub)
        if parts in (["schedules", "preview"], ["schedules", "parse"]):
            return self._schedule_words(parts[1], query, sub, remote, path, body)
        if parts == ["documents"]:
            # Every company document (docs/sessions.md, "Documents"): a person's, across their companies.
            # No service reader's route: a founder's named account is for owners, and a reader is no one.
            q = _query(query, {"companies", "q", "account", "limit"})
            wanted = documents_mod.check_query(q) if q is not None else None
            if wanted is None:
                return BAD_REQUEST
            mine = {t["slug"]: t["role"] for t in self.store.tenants_of(sub)}
            tenants = [(tenant, mine[slug]) for slug, tenant in self.config.tenants.items() if slug in mine]
            if q.get("companies"):
                named = q["companies"].split(",")
                if len(named) > 20 or not all(_NAME_RE.fullmatch(w) for w in named):
                    return BAD_REQUEST
                tenants = [(t, role) for t, role in tenants if t.slug in named]
            answer = documents_mod.view(self.store.pool, tenants, wanted, datetime.now(timezone.utc), as_tenant)
            self._audit(remote, path, "served", "ok", sub=sub, companies=len(tenants), documents=answer["shown"])
            return 200, answer
        if parts == ["me", "page-items"]:
            # A person's page items across their companies (docs/pages.md, "Assignment and hand-overs").
            if query:
                return BAD_REQUEST
            out = []
            for row in self.store.tenants_of(sub):
                tenant = self.config.tenants.get(row["slug"])
                if tenant is not None and row["role"] in ("owner", "member"):
                    out += pages.my_items(self.store, tenant, tenant.names_of(sub), sub)
            return 200, {"schema": SCHEMA, "items": out}
        if parts == ["me", "presence"]:
            data = self._body(body)
            if (data is None or set(data) - {"device", "surface", "active"} or not isinstance(data.get("device"), str)
                    or not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", data["device"]) or data.get("surface") not in SURFACES
                    or not isinstance(data.get("active", True), bool)):
                return BAD_REQUEST
            until = self.store.presence(sub, data["device"], data["surface"], data.get("active", True))
            if until is None:
                return VIEWER
            return 200, {"schema": SCHEMA, "active_until": iso(until.replace(microsecond=0))}
        if parts == ["me", "notify"]:
            if method == "GET":
                return 200, self.store.prefs(sub)
            data = self._body(body)
            # GET's answer goes back whole: its `schema` is taken too.
            if (data is None or set(data) - {"schema"} != {"tenants"} or data.get("schema", SCHEMA) != SCHEMA or not isinstance(data["tenants"], dict)
                    or not data["tenants"]):
                return BAD_REQUEST
            try:
                wanted = {slug: check_prefs(prefs) for slug, prefs in data["tenants"].items()}
            except Invalid:
                return BAD_REQUEST
            self._audit(remote, path, "served", "ok", sub=sub)
            return self.store.put_prefs(sub, wanted)
        if parts == ["me", "stream"]:
            return self._live_person(query, headers, sub, claims, remote, path)
        if parts == ["me", "notices"]:
            q = _query(query, {"after", "wait"})
            after, wait = _number((q or {}).get("after"), 0, 2 ** 62, 0), _number((q or {}).get("wait"), 0, MAX_WAIT_SECONDS, 0)
            if q is None or after is None or wait is None:
                return BAD_REQUEST
            tenants = [self.config.tenants[t["slug"]] for t in self.store.tenants_of(sub) if t["slug"] in self.config.tenants]
            page = self._wait_notices(tenants, {sub}, after, wait)
            for notice in page["notices"]:
                notice.pop("sub", None)
            return 200, page
        if len(parts) < 3 or parts[0] != "t":
            return NOT_FOUND
        slug, rest = parts[1], parts[2:]
        tenant = self.config.tenants.get(slug) if _NAME_RE.fullmatch(slug) else None
        role = self.store.member_role(tenant, sub) if tenant is not None else None
        if tenant is not None and rest[:1] == ["editions"]:
            # An edition's audience may name an account that is not a
            # member: it gets that edition's routes and nothing else.
            return self._editions(method, tenant, rest, query, headers, sub, role, remote, path, body)
        if role is None:
            self._audit(remote, path, "refused", "not_a_member_or_unknown", sub=sub)
            return NOT_FOUND
        who = {"kind": "person", "sub": sub, "role": role}
        if len(rest) >= 2 and rest[0] == "sessions" and not overview.owner_sees(role) and rest[1] in self.store.hidden_sessions(tenant, role):
            # An owners-only job's session: nothing of it, read or written, for anyone but an owner (docs/schedules.md, "Owners only").
            self._audit(remote, path, "refused", "owners_only", sub=sub, tenant=slug)
            return NOT_FOUND
        if rest[:1] in (["own"], ["messages"]) or (len(rest) == 3 and rest[0] == "sessions" and rest[2] in ("messages", "mailbox", "editions")):
            return self._slice2b(method, tenant, rest, query, sub, role, remote, path, body)
        if rest == ["inbox"]:
            if query:
                return BAD_REQUEST
            self._audit(remote, path, "served", "ok", sub=sub, tenant=slug)
            return 200, self.store.inbox(tenant, sub, role)
        if len(rest) == 3 and rest[0] == "pages" and rest[2] == "undo":
            # Undo one run of VECTOR's, or one person's edit, as a unit (docs/pages.md, "Recall and edit").
            data = self._body(body)
            if (data is None or set(data) - {"schema", "key", "checkpoint"} or not pages.PAGE_ID_RE.fullmatch(rest[1])
                    or not (isinstance(data.get("key"), str) and re.fullmatch(r"[0-9a-f]{32}", data["key"]))
                    or not (isinstance(data.get("checkpoint"), str) and re.fullmatch(r"(run:[0-9]{1,15}\.[0-9]{1,4}|edit:[0-9a-f]{32})", data["checkpoint"]))):
                return BAD_REQUEST
            if role not in ("owner", "member"):
                return VIEWER
            return pages.undo(self.store, tenant, {"kind": "person", "id": sub, "role": role}, rest[1], data["checkpoint"], data["key"],
                              datetime.now(timezone.utc).replace(microsecond=0))
        if len(rest) == 5 and rest[0] == "pages" and rest[2] == "items" and rest[4] == "owner":
            # Who has a page's item: a ghost (the owner's direction to the lead), a person, a line of work, or no one.
            data = self._body(body)
            if (data is None or set(data) - {"schema", "key", "owner", "note"} or not pages.PAGE_ID_RE.fullmatch(rest[1]) or not rest[3].isdigit()
                    or not 1 <= int(rest[3]) <= pages.MAX_ITEMS_A_PAGE or not (isinstance(data.get("key"), str) and re.fullmatch(r"[0-9a-f]{32}", data["key"]))):
                return BAD_REQUEST
            if role not in ("owner", "member"):
                return VIEWER
            clean = pages.cleaner(self.store, tenant, redact, self.config.ghost_ids)
            try:
                owner = pages.check_owner(data, self.config.ghost_ids, clean)
            except pages.Invalid as invalid:
                return 400, error("bad_request", invalid.reason)
            if owner["kind"] == "ghost" and self.config.answer_scope not in scopes_of(claims):
                return SCOPE_MISSING

            def direction(text: str) -> str | None:
                status, answer = self.store.give_direction(tenant, sub, role, {"key": data["key"], "text": text, "voice": False}, "board")
                return answer.get("direction_id") if status == 202 else None

            answer = pages.set_owner(self.store, tenant, {"kind": "person", "id": sub, "role": role}, rest[1], int(rest[3]), owner,
                                     datetime.now(timezone.utc).replace(microsecond=0), direction)
            self._audit(remote, path, answer[1].get("status", "refused") if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return pages.screened(answer, clean, True)
        if rest == ["page-groups"] and method == "POST":
            # Make or change a group of pages (docs/pages.md, "Groups").
            clean = pages.cleaner(self.store, tenant, redact, self.config.ghost_ids)
            try:
                data = pages.check_group(json_object(body, depth=6), clean)
            except ValueError:
                return BAD_REQUEST
            except pages.Invalid as invalid:
                return 400, error("bad_request", invalid.reason)
            answer = pages.save_group(self.store, tenant, {"kind": "person", "id": sub, "role": role}, data, datetime.now(timezone.utc).replace(microsecond=0))
            self._audit(remote, path, "grouped" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return pages.screened(answer, clean, True)
        if len(rest) == 3 and rest[0] == "page-groups" and rest[2] == "pages":
            data = self._body(body)
            if (data is None or set(data) - {"schema", "page", "remove"} or not pages.GROUP_ID_RE.fullmatch(rest[1])
                    or not isinstance(data.get("page"), str) or not pages.PAGE_ID_RE.fullmatch(data["page"])
                    or not isinstance(data.get("remove", False), bool)):
                return BAD_REQUEST
            if role not in ("owner", "member"):
                return VIEWER
            return pages.member(self.store, tenant, {"kind": "person", "id": sub, "role": role}, rest[1], data["page"], data.get("remove", False),
                                datetime.now(timezone.utc).replace(microsecond=0))
        if len(rest) == 3 and rest[0] == "pages" and rest[2] == "items":
            # A call's item belongs to this page (docs/pages.md, "Links").
            data = self._body(body)
            if (data is None or set(data) - {"schema", "identity", "title"} or data.get("schema", SCHEMA) != SCHEMA or not pages.PAGE_ID_RE.fullmatch(rest[1])
                    or (("identity" in data) == ("title" in data)) or not isinstance(data.get("identity", data.get("title")), str)):
                return BAD_REQUEST
            if role not in ("owner", "member"):
                return VIEWER
            when = datetime.now(timezone.utc).replace(microsecond=0)
            if "title" in data:
                # An item written on the page itself (docs/pages.md, "Assignment and hand-overs").
                clean = pages.cleaner(self.store, tenant, redact, self.config.ghost_ids)
                try:
                    title = pages._line(data["title"], 200, "title", clean, required=True)
                except pages.Invalid as invalid:
                    return 400, error("bad_request", invalid.reason)
                return pages.screened(pages.add_item(self.store, tenant, {"kind": "person", "id": sub, "role": role}, rest[1], title, when), clean, True)
            answer = pages.link(self.store, tenant, {"kind": "person", "id": sub, "role": role}, rest[1], data["identity"], when)
            self._audit(remote, path, "linked" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest == ["pages"] and method == "POST":
            # Make a page, or its next version (docs/pages.md).
            clean = pages.cleaner(self.store, tenant, redact, self.config.ghost_ids)
            try:
                data = pages.check_save(json_object(body, depth=12), clean)
            except ValueError:
                return BAD_REQUEST
            except pages.Invalid as invalid:
                return 400, error("bad_request", invalid.reason)
            answer = pages.save(self.store, tenant, {"kind": "person", "id": sub, "role": role}, data, datetime.now(timezone.utc).replace(microsecond=0))
            self._audit(remote, path, "saved" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return pages.screened(answer, clean, True)
        if len(rest) == 3 and rest[0] == "pages" and rest[2] == "share":
            # Share a page (docs/pages.md, "Sharing"): inside the company (everyone, a line of
            # work, named people) or, from an interactive sign-in, outside with named invitees,
            # after a preview of the exact copy.
            data = self._body(body)
            if data is None or set(data) - {"schema", "with", "line", "people"} or not pages.PAGE_ID_RE.fullmatch(rest[1]):
                return BAD_REQUEST
            if role not in ("owner", "member"):
                return VIEWER
            now = datetime.now(timezone.utc).replace(microsecond=0)
            person = {"kind": "person", "id": sub, "role": role}
            if data.get("with") != "outside":
                answer = pages.share_inside(self.store, tenant, person, rest[1], data, lambda conn, to, share: self._share_told(conn, tenant, sub, to, share), now)
            else:
                if self.config.answer_scope not in scopes_of(claims):
                    return SCOPE_MISSING
                live = pages.live(self.store, tenant, role, rest[1], self._page_compute(tenant, role, sub), now)
                if live[0] != 200:
                    return live
                if not pages.share_policy(self.store, tenant)["enabled"]:
                    return 409, error("not_enabled", "sharing pages outside the company is off: an owner turns it on in the company's settings")
                kept = pages.keep_shown(self.store, tenant, person, live[1], "kept", None, "Shared outside", secrets.token_hex(16), now)
                if kept[0] != 200:
                    return kept
                copy = pages.shown_one(self.store, tenant, role, rest[1], kept[1]["number"])
                if copy[0] != 200:
                    return copy
                answer = pages.share_preview(self.store, tenant, person, rest[1], copy[1],
                                             lambda c: sealed.render(c, tenant.name or tenant.slug, pages._iso(now)), now)
            self._audit(remote, path, answer[1].get("status", "refused") if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest == ["page-shares", "policy"] and method == "POST":
            data = self._body(body)
            if data is None:
                return BAD_REQUEST
            answer = pages.set_share_policy(self.store, tenant, {"kind": "person", "id": sub, "role": role}, {k: v for k, v in data.items() if k != "schema"},
                                            datetime.now(timezone.utc).replace(microsecond=0))
            self._audit(remote, path, "policy" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if len(rest) == 3 and rest[0] == "page-shares" and rest[2] in ("invite", "keep", "revoke"):
            data = self._body(body)
            if data is None or not re.fullmatch(r"shr_[0-9a-hjkmnp-tv-z]{26}", rest[1]) or (rest[2] != "invite" and set(data) - {"schema"}):
                return BAD_REQUEST
            now = datetime.now(timezone.utc).replace(microsecond=0)
            person = {"kind": "person", "id": sub, "role": role}
            if rest[2] == "invite":
                if set(data) - {"schema", "sha256", "invitees"}:
                    return BAD_REQUEST
                answer = pages.share_invite(self.store, tenant, person, rest[1], data, lambda conn, share: self._share_owners_told(conn, tenant, sub, share), now)
            else:
                answer = pages.share_act(self.store, tenant, person, rest[1], rest[2], now)
            self._audit(remote, path, rest[2] if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if len(rest) == 5 and rest[0] == "pages" and rest[2] == "widgets" and rest[4] == "lease":
            # One editor at a time on a note (docs/pages.md): take or renew the lease while typing, or let it go.
            data = self._body(body)
            if (data is None or set(data) - {"schema", "release"} or not pages.PAGE_ID_RE.fullmatch(rest[1]) or not pages.WIDGET_ID_RE.fullmatch(rest[3])
                    or not isinstance(data.get("release", False), bool)):
                return BAD_REQUEST
            return pages.lease(self.store, tenant, {"kind": "person", "id": sub, "role": role}, rest[1], rest[3], self.store.person_name(tenant, sub),
                               data.get("release", False), datetime.now(timezone.utc).replace(microsecond=0))
        if len(rest) == 3 and rest[0] == "pages" and rest[2] == "rights":
            # Who may edit, delete, and change who may open a page (docs/pages.md, "Who may edit"): an owner's.
            data = self._body(body)
            if data is None or not pages.PAGE_ID_RE.fullmatch(rest[1]):
                return BAD_REQUEST
            answer = pages.set_rights(self.store, tenant, {"kind": "person", "id": sub, "role": role}, rest[1],
                                      {k: v for k, v in data.items() if k != "schema"}, datetime.now(timezone.utc).replace(microsecond=0))
            self._audit(remote, path, "rights" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if len(rest) == 3 and rest[0] == "pages" and rest[2] in ("delete", "restore", "review"):
            # A page's life (docs/pages.md, "Life of a page"): deleted as a tombstone, restored, reviewed by a date.
            data = self._body(body)
            if data is None or not pages.PAGE_ID_RE.fullmatch(rest[1]) or set(data) - {"schema", "by", "owner"} or (rest[2] != "review" and set(data) - {"schema"}):
                return BAD_REQUEST
            when = datetime.now(timezone.utc).replace(microsecond=0)
            person = {"kind": "person", "id": sub, "role": role}
            if rest[2] == "delete":
                answer = pages.delete_page(self.store, tenant, person, rest[1], when)
            elif rest[2] == "restore":
                answer = pages.restore_page(self.store, tenant, person, rest[1], when)
            else:
                clean = pages.cleaner(self.store, tenant, redact, self.config.ghost_ids)
                answer = pages.set_review(self.store, tenant, person, rest[1], data.get("by"), data.get("owner"), clean, when)
            self._audit(remote, path, answer[1].get("status", "refused") if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if len(rest) == 3 and rest[0] == "pages" and rest[2] == "comments" and method == "POST":
            # A comment on a page, on one of its widgets, or a reply (docs/pages.md, "Comments").
            if not pages.PAGE_ID_RE.fullmatch(rest[1]):
                return BAD_REQUEST
            clean = pages.cleaner(self.store, tenant, redact, self.config.ghost_ids)
            try:
                comment = pages.check_comment(json_object(body, depth=4), clean)
            except ValueError:
                return BAD_REQUEST
            except pages.Invalid as invalid:
                return 400, error("bad_request", invalid.reason)
            direction = None
            if comment["to_vector"] and role == "owner" and self.config.answer_scope in scopes_of(claims):
                # An owner's word to VECTOR on the page is their direction, from their own sign-in.
                def direction(text: str) -> str | None:
                    status, answer = self.store.give_direction(tenant, sub, role, {"key": comment["key"], "text": text, "voice": False}, "board")
                    return answer.get("direction_id") if status == 202 else None
            answer = pages.add_comment(self.store, tenant, {"kind": "person", "id": sub, "role": role}, rest[1], comment,
                                       datetime.now(timezone.utc).replace(microsecond=0), direction)
            self._audit(remote, path, answer[1].get("status", "refused") if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return pages.screened(answer, clean, True)
        if len(rest) == 5 and rest[0] == "pages" and rest[2] == "comments" and rest[4] == "state":
            data = self._body(body)
            if (data is None or set(data) - {"schema", "state"} or not pages.PAGE_ID_RE.fullmatch(rest[1]) or not rest[3].isdigit()
                    or not 1 <= int(rest[3]) <= pages.MAX_COMMENTS_A_PAGE):
                return BAD_REQUEST
            return pages.comment_state(self.store, tenant, {"kind": "person", "id": sub, "role": role}, rest[1], int(rest[3]), data.get("state"),
                                       datetime.now(timezone.utc).replace(microsecond=0))
        if len(rest) == 3 and rest[0] == "pages" and rest[2] == "shown" and method == "POST":
            # Keep the page as shown now (docs/pages.md, "As shown"): its version and every reading.
            data = self._body(body)
            if (data is None or set(data) - {"schema", "key", "label"} or not pages.PAGE_ID_RE.fullmatch(rest[1])
                    or not (isinstance(data.get("key"), str) and re.fullmatch(r"[0-9a-f]{32}", data["key"]))):
                return BAD_REQUEST
            if role not in ("owner", "member"):
                return VIEWER
            try:
                label = pages._line(data.get("label"), 120, "label", pages.cleaner(self.store, tenant, redact, self.config.ghost_ids))
            except pages.Invalid as invalid:
                return 400, error("bad_request", invalid.reason)
            now = datetime.now(timezone.utc).replace(microsecond=0)
            answer = pages.live(self.store, tenant, role, rest[1], self._page_compute(tenant, role, sub), now)
            if answer[0] != 200:
                return answer
            answer = pages.keep_shown(self.store, tenant, {"kind": "person", "id": sub, "role": role}, answer[1], "kept", None, label, data["key"], now)
            self._audit(remote, path, answer[1].get("status", "refused") if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest[:1] == ["lines"] and method == "POST" and len(rest) in (3, 5):
            data = self._body(body)
            line = urllib.parse.unquote(rest[1])
            if data is None or not lines.LINE_RE.fullmatch(line):
                return BAD_REQUEST
            person = {"kind": "person", "id": sub, "role": role}
            if len(rest) == 5:
                if set(data) - {"schema"} or not re.fullmatch(r"lnc_[0-9a-hjkmnp-tv-z]{26}", rest[3]):
                    return BAD_REQUEST
                answer = self.store.line_change(tenant, person, line, "undo", {"change_id": rest[3]})
            elif rest[2] == "members":
                if set(data) - {"schema", "person_id", "action", "why"} or data.get("action") not in ("add", "remove"):
                    return BAD_REQUEST
                answer = self.store.line_change(tenant, person, line, data["action"], data)
            elif rest[2] == "lead":
                if set(data) - {"schema", "person_id"}:
                    return BAD_REQUEST
                answer = self.store.line_change(tenant, person, line, "lead", data)
            else:
                if set(data) - {"schema", "audience"}:
                    return BAD_REQUEST
                answer = self.store.line_change(tenant, person, line, "audience", data)
            self._audit(remote, path, "line" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest == ["desk", "grant"]:
            # VECTOR's desk in the app (docs/sessions.md, "VECTOR's desk in the app"): a 5-minute grant for the desk viewer,
            # signed under its own context, so the app's sign-in never reaches the viewer. `view` for members; `wheel` (the
            # keyboard and mouse, a separate grant asked for each time) for owners.
            data = self._body(body)
            if query or data is None or set(data) != {"kind"} or data["kind"] not in DESK_GRANT_KINDS:
                return BAD_REQUEST
            if role not in ("owner", "member") or (data["kind"] == "wheel" and role != "owner"):
                self._audit(remote, path, "refused", "not_allowed", sub=sub, tenant=slug, kind=data["kind"])
                return NOT_FOUND if role not in ("owner", "member") else (403, error("owner_only", "the desk's keyboard and mouse are an owner's"))
            try:
                minted = desk_grant(self.store.signer, slug, data["kind"], sub, role, int(time.time()))
            except NoKey:
                return UNAVAILABLE
            self._audit(remote, path, "served", "granted", sub=sub, tenant=slug, kind=data["kind"])
            # Where to open it: the company's own view (`desk_view`), so the app needs no address of its own.
            view = tenant.desk_view
            return 200, {"schema": SCHEMA, **minted, **({"view": view} if view else {})}
        if rest == ["desk", "requests"] and method == "POST":
            # VECTOR's desk started or stopped from the app (docs/desk.md, "Start and stop from the app"): an owner's
            # request, signed, for the broker to carry out. A member is told it is an owner's; others get 404 as ever.
            data = self._body(body)
            if data is None or deskrequests.check_ask(data) is not None:
                return BAD_REQUEST
            if role not in ("owner", "member"):
                return NOT_FOUND
            answer = self.store.desk_ask(tenant, sub, role, data)
            self._audit(remote, path, answer[1].get("status", "refused") if answer[0] == 202 else "refused", str(answer[0]), sub=sub, tenant=slug,
                        kind=data["action"])
            return answer
        if len(rest) == 3 and rest[:2] == ["desk", "requests"] and method == "GET":
            if query or not deskrequests.REQUEST_RE.fullmatch(rest[2]) or role not in ("owner", "member"):
                return NOT_FOUND if role not in ("owner", "member") else BAD_REQUEST
            found = self.store.desk_request(tenant, rest[2])
            return (200, found) if found else NOT_FOUND
        if rest == ["mail", "undo"] and method == "POST":
            # An owner's Undo of one of the mail keeper's acts (docs/sessions.md, "The mailbox"): owners alone, as the mailbox is theirs.
            if role != "owner":
                self._audit(remote, path, "refused", "owners_only", sub=sub, tenant=slug)
                return 403, error("forbidden", "an owner undoes what the mail keeper did")
            answer = self.store.mail_undo(tenant, sub, self._body(body))
            self._audit(remote, path, "mail_undo" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest == ["mail", "decide"] and method == "POST":
            # An owner's answer to the mail keeper's "Make this a filter?" (docs/sessions.md, "The mailbox"): owners alone.
            if role != "owner":
                self._audit(remote, path, "refused", "owners_only", sub=sub, tenant=slug)
                return 403, error("forbidden", "an owner answers the mail keeper's proposals")
            answer = self.store.mail_decide(tenant, sub, self._body(body))
            self._audit(remote, path, "mail_decide" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest == ["icon"] and method == "POST":
            # An owner sets the company's icon, or takes it off (docs/sessions.md, "The company's icon").
            if role != "owner":
                self._audit(remote, path, "refused", "owners_only", sub=sub, tenant=slug)
                return 403, error("forbidden", "an owner sets the company's icon")
            answer = self.store.set_icon(tenant, {"kind": "person", "id": sub}, self._body(body))
            self._audit(remote, path, "icon" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest == ["people", "policy"] and method == "POST":
            answer = self.store.set_people_policy(tenant, sub, role, self._body(body))
            self._audit(remote, path, "people_policy" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest == ["notify", "company"] and method == "POST":
            # An owner turns one of the company's must-see kinds off or back on, on the record.
            answer = self.store.set_company_kind(tenant, sub, role, self._body(body))
            self._audit(remote, path, "must_see_kind" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest == ["pages", "names"] and method == "POST":
            # An owner marks a name as one of the company's own (docs/pages.md, "Names are not kept").
            data = self._body(body)
            if data is None or set(data) - {"schema", "name", "allow"}:
                return BAD_REQUEST
            answer = pages.allow_name(self.store, tenant, {"kind": "person", "id": sub, "role": role}, data.get("name"), data.get("allow"),
                                      datetime.now(timezone.utc).replace(microsecond=0))
            self._audit(remote, path, "allowed" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest[:1] in (["emoji"], ["emoji-packs"]):
            return self._emoji(method, tenant, rest, query, sub, role, remote, path, body)
        if rest in (["directions"], ["reactions"]) or (rest == ["direction"] and method == "POST" and b'"target"' in (body or b"")):
            # Messages in a channel (docs/sessions.md, "Messages in a channel"): owners and members.
            return self._channel_input(method, tenant, rest, query, sub, role, remote, path, body)
        if rest in (["feedback"], ["direction"]) or (len(rest) == 2 and rest[0] in ("directions", "choices")):
            return self._owner_input(method, tenant, rest, query, sub, role, remote, path, body)
        if len(rest) in (3, 4) and rest[0] == "sessions" and rest[2] == "wheel":
            return self._wheel(method, tenant, rest, query, headers, sub, role, claims, remote, path, body)
        if len(rest) == 3 and rest[0] == "sessions" and rest[2] == "orders":
            # Stop, pause, resume (docs/sessions.md, "Orders"): an owner's is the
            # order; a member's is an ask that only an owner's yes carries out.
            data = self._body(body)
            device = (data or {}).get("device")
            if (data is None or set(data) - {"schema", "key", "order", "reason", "device"} or data.get("schema") != SCHEMA
                    or isinstance(data.get("schema"), bool) or not (isinstance(data.get("key"), str) and re.fullmatch(r"[0-9a-f]{32}", data["key"]))
                    or data.get("order") not in ORDER_KINDS or not ids.ID_RE.fullmatch(rest[1]) or not rest[1].startswith("ses_")
                    or (data.get("reason") is not None and not (isinstance(data["reason"], str) and len(data["reason"]) <= 300))
                    or not isinstance(device, dict) or set(device) - {"id", "surface"} or device.get("surface") not in SURFACES):
                return BAD_REQUEST
            if data.get("reason") is not None:
                data["reason"] = _clean_line(redact(data["reason"]), 300, "reason") if data["reason"].strip() else None
            answer = self.store.make_order(tenant, sub, role, rest[1], data, device["surface"])
            self._audit(remote, path, answer[1]["status"] if answer[0] == 202 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if len(rest) == 2 and rest[0] == "orders":
            if query or not re.fullmatch(r"cho_[0-9a-hjkmnp-tv-z]{26}", rest[1]) or role not in ("owner", "member"):
                return NOT_FOUND if role not in ("owner", "member") else BAD_REQUEST
            found = self.store.order_state(tenant, rest[1])
            return (200, found) if found else NOT_FOUND
        if rest[:1] == ["learning"]:
            return self._learning(method, tenant, rest, query, sub, role, remote, path, body)
        if len(rest) == 3 and rest[0] == "sessions" and rest[2] == "decide":
            # One route for every surface (the phone, the desktop, the board).
            data = self._body(body)
            device = (data or {}).get("device")
            if (data is None or set(data) - {"schema", "key", "choice", "brief", "confirm", "device"} or data.get("schema") != SCHEMA
                    or isinstance(data.get("schema"), bool) or not (isinstance(data.get("key"), str) and re.fullmatch(r"[0-9a-f]{32}", data["key"]))
                    or data.get("choice") not in SESSION_CHOICE_KINDS or not ids.ID_RE.fullmatch(rest[1]) or not rest[1].startswith("ses_")
                    or (data.get("confirm") is not None and not isinstance(data["confirm"], bool))
                    or (data.get("brief") is not None and not (isinstance(data["brief"], str) and len(data["brief"]) <= 300))
                    or not isinstance(device, dict) or set(device) - {"id", "surface"} or device.get("surface") not in SURFACES):
                return BAD_REQUEST
            if data.get("brief") is not None:
                data["brief"] = _clean_line(redact(data["brief"]), 300, "brief") if data["brief"].strip() else None
            answer = self.store.make_choice(tenant, sub, role, rest[1], data, device["surface"])
            self._audit(remote, path, "queued" if answer[0] == 202 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if len(rest) == 3 and rest[0] == "schedules" and rest[2] in schedact.ROUTES:
            # A change to a scheduled job from the Schedules screen.
            data = self._body(body)
            device = (data or {}).get("device")
            allowed = {"edit": {"set", "confirm"}, "duplicate": {"new_id", "name", "when"}, "remove": {"confirm"}}[rest[2]] | {"schema", "key", "device"}
            if (data is None or set(data) - allowed or data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool)
                    or not (isinstance(data.get("key"), str) and re.fullmatch(r"[0-9a-f]{32}", data["key"])) or not overview.ID_RE.fullmatch(rest[1])
                    or not isinstance(device, dict) or set(device) - {"id", "surface"} or device.get("surface") not in SURFACES):
                return BAD_REQUEST
            answer = self.store.make_job_change(tenant, sub, role, rest[1], schedact.ROUTES[rest[2]], data, device["surface"])
            self._audit(remote, path, "queued" if answer[0] == 202 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest in (["schedules", "add"], ["schedules", "describe"]):
            # A new job: from a template, or described to VECTOR.
            data = self._body(body)
            device = (data or {}).get("device")
            allowed = ({"from_template", "new_id", "name", "when", "model"} if rest[1] == "add" else {"text", "from_session", "when"}) | {"schema", "key", "device"}
            if (data is None or set(data) - allowed or data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool)
                    or not (isinstance(data.get("key"), str) and re.fullmatch(r"[0-9a-f]{32}", data["key"]))
                    or not isinstance(device, dict) or set(device) - {"id", "surface"} or device.get("surface") not in SURFACES):
                return BAD_REQUEST
            if rest[1] == "add":
                answer = self.store.make_job_add(tenant, sub, role, data, device["surface"])
            else:
                answer = self.store.describe_job(tenant, sub, role, data, device["surface"])
            self._audit(remote, path, "queued" if answer[0] == 202 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if len(rest) == 2 and rest[0] == "schedule-changes":
            q = _query(query, {"tz"})
            if q is None or not (ids.ID_RE.fullmatch(rest[1]) and rest[1].startswith("cho_")) or (q.get("tz") and schedboard.check_tz(q["tz"]) is None):
                return BAD_REQUEST
            found = self.store.schedule_change(tenant, sub, rest[1], q.get("tz"))
            self._audit(remote, path, "served" if found else "not_found", "ok", sub=sub, tenant=slug)
            return (200, found) if found else NOT_FOUND
        if len(rest) == 3 and ((rest[0] == "intake" and rest[2] == "decide") or (rest[0] == "schedules" and rest[2] in ("run", "pause"))):
            # The same rules for a proposal in intake and for a scheduled job.
            data = self._body(body)
            device = (data or {}).get("device")
            allowed = {"decide": {"schema", "key", "choice", "reason", "device"}, "run": {"schema", "key", "device"},
                       "pause": {"schema", "key", "paused", "reason", "device"}}[rest[2]]
            if (data is None or set(data) - allowed or data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool)
                    or not (isinstance(data.get("key"), str) and re.fullmatch(r"[0-9a-f]{32}", data["key"]))
                    or (data.get("reason") is not None and not (isinstance(data["reason"], str) and len(data["reason"]) <= 300))
                    or not isinstance(device, dict) or set(device) - {"id", "surface"} or device.get("surface") not in SURFACES):
                return BAD_REQUEST
            if data.get("reason") is not None:
                data["reason"] = _clean_line(redact(data["reason"]), 300, "reason") if data["reason"].strip() else None
            if rest[0] == "intake":
                if not re.fullmatch(r"[A-Za-z]{1,8}-[0-9]{1,9}", rest[1]) or data.get("choice") not in ITEM_CHOICE_KINDS:
                    return BAD_REQUEST
                answer = self.store.make_item_choice(tenant, sub, role, rest[1], data, device["surface"])
            else:
                if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", rest[1]) or (rest[2] == "pause" and not isinstance(data.get("paused"), bool)):
                    return BAD_REQUEST
                kind = "run_again" if rest[2] == "run" else ("pause_job" if data["paused"] else "resume_job")
                answer = self.store.make_job_choice(tenant, sub, role, rest[1], kind, data, device["surface"])
            self._audit(remote, path, "queued" if answer[0] == 202 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if len(rest) == 3 and rest[0] == "sessions" and rest[2] == "seen":
            if role == "viewer":
                return VIEWER
            data = self._body(body)
            if (data is None or set(data) - {"seq", "device"} or not _whole(data.get("seq")) or data["seq"] < 0 or not ids.ID_RE.fullmatch(rest[1])
                    or not rest[1].startswith("ses_")
                    or (data.get("device") is not None and not (isinstance(data["device"], str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", data["device"])))):
                return BAD_REQUEST
            seen = self.store.seen(tenant, sub, rest[1], data["seq"], data.get("device"))
            self._audit(remote, path, "served" if seen is not None else "not_found", "ok", sub=sub, tenant=slug)
            return (200, {"schema": SCHEMA, "seen_seq": seen}) if seen is not None else NOT_FOUND
        if len(rest) == 3 and rest[0] == "requests" and rest[2] == "answer":
            data = self._body(body)
            device = (data or {}).get("device")
            if (data is None or set(data) - {"schema", "version", "choice", "note", "answer_key", "device"} or data.get("schema") != SCHEMA
                    or isinstance(data.get("schema"), bool) or not isinstance(device, dict) or set(device) - {"id", "surface"}
                    or device.get("surface") not in SURFACES):
                return BAD_REQUEST
            fields = _answer_fields(data)
            if fields is None:
                return BAD_REQUEST
            answer = self.store.answer(tenant, rest[1], sub, role, *fields, via=device["surface"])
            self._audit(remote, path, "answered" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest[:1] == ["links"]:
            return self._links(method, tenant, rest, query, sub, role, remote, path, body)
        return self._tenant_reads(who, tenant, rest, query, headers, remote, path, float(claims["exp"]))

    def _links(self, method: str, tenant: Tenant, rest: list, query: str, sub: str, role: str, remote: str, path: str, body: bytes):
        """A person's own links in the company's graph (docs/sessions.md,
        "Links"; the related change), made and taken back: the company's owners and
        members. Read through `GET /graph?node=`."""
        slug = tenant.slug
        if role not in ("owner", "member"):
            self._audit(remote, path, "refused", "owners_and_members", sub=sub, tenant=slug)
            return NOT_FOUND
        try:
            data = json_object(body, depth=5)
            if rest == ["links"]:
                if set(data) - {"schema", "links"} or data.get("schema", SCHEMA) != SCHEMA:
                    return BAD_REQUEST
                found = links_mod.check_links(data, most=20)
                answer = self.store.add_links(tenant, found, "person", sub)
                self._audit(remote, path, "linked", "ok", sub=sub, tenant=slug, links=len(found))
                return 200, answer
            if set(data) - {"schema", "from", "to", "kind"}:
                return BAD_REQUEST
            (link,) = links_mod.check_links({"links": [{k: data.get(k) for k in ("from", "to", "kind")}]}, most=1)
        except (ValueError, links_mod.Invalid) as problem:
            return 400, error("bad_request", getattr(problem, "reason", "bad_request"))
        result = self.store.remove_link(tenant, link, sub)
        self._audit(remote, path, result, "ok", sub=sub, tenant=slug)
        return (200, {"schema": SCHEMA, **link, "result": result}) if result == "removed" else NOT_FOUND

    def _learning(self, method: str, tenant: Tenant, rest: list, query: str, sub: str, role: str, remote: str, path: str, body: bytes):
        """The lead's learning, as the owner sees and switches it
        (docs/sessions.md, "Learning"): the list for members, the switch,
        a lesson in his words and an override for owners."""
        if rest == ["learning"]:
            if query:
                return BAD_REQUEST
            self._audit(remote, path, "served", "ok", sub=sub, tenant=tenant.slug)
            return 200, self.store.learning_view(tenant, role)
        data = self._body(body)
        device = (data or {}).get("device")
        if (data is None or data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool) or not isinstance(device, dict)
                or set(device) - {"id", "surface"} or device.get("surface") not in SURFACES):
            return BAD_REQUEST
        words = data.get("words")
        if words is not None:
            if not isinstance(words, str) or not words.strip() or len(words) > 500 or _CONTROL_RE.search(words):
                return BAD_REQUEST
            words = redact(" ".join(words.split()))
        prediction = data.get("prediction_id")
        if prediction is not None and not (isinstance(prediction, str) and ids.ID_RE.fullmatch(prediction) and prediction.startswith("prd_")):
            return BAD_REQUEST
        if rest[1] == "override":
            if set(data) - {"schema", "prediction_id", "words", "device"} or prediction is None:
                return BAD_REQUEST
            answer = self.store.learning_override(tenant, role, prediction, words)
        elif rest[1] == "lessons":
            if set(data) - {"schema", "kind", "words", "prediction_id", "device"} or words is None or not (isinstance(data.get("kind"), str)
                                                                                                         and _KIND_RE.fullmatch(data["kind"])):
                return BAD_REQUEST
            answer = self.store.learning_lesson(tenant, role, data["kind"], words, prediction)
        else:
            if set(data) - {"schema", "on", "device"} or not isinstance(data.get("on"), bool) or not _KIND_RE.fullmatch(rest[1]):
                return BAD_REQUEST
            answer = self.store.learning_switch(tenant, sub, role, rest[1], data["on"])
        self._audit(remote, path, "recorded" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=tenant.slug)
        return answer

    def _schedule_words(self, what: str, query: str, sub: str, remote: str, path: str, body: bytes):
        """The Schedules screen's preview and words box (docs/sessions.md):
        reads for any member of the company; nothing is changed."""
        data = self._body(body)
        allowed = {"schema", "company", "job", "when", "tz"} if what == "preview" else {"schema", "company", "text", "tz"}
        if (query or data is None or set(data) - allowed or data.get("schema", SCHEMA) != SCHEMA or not isinstance(data.get("company"), str)
                or not _NAME_RE.fullmatch(data["company"]) or (data.get("job") is not None and not (isinstance(data["job"], str)
                                                                                                  and overview.ID_RE.fullmatch(data["job"])))):
            return BAD_REQUEST
        viewer_tz = schedboard.check_tz(data["tz"]) if data.get("tz") is not None else None
        if data.get("tz") is not None and viewer_tz is None:
            return BAD_REQUEST
        tenant = self.config.tenants.get(data["company"])
        if tenant is None or self.store.member_role(tenant, sub) is None:
            self._audit(remote, path, "refused", "not_a_member_or_unknown", sub=sub)
            return NOT_FOUND
        now = datetime.now(timezone.utc)
        if what == "preview":
            try:
                when = schedboard.whenwords.from_structured(data.get("when"))
            except schedboard.whenwords.Invalid as invalid:
                return 400, error("bad_request", str(invalid)[:200])
            answer = schedpreview.preview(self.store.pool, tenant, when, data.get("job"), viewer_tz, now)
        else:
            if not isinstance(data.get("text"), str) or not 1 <= len(data["text"].strip()) <= 300 or _CONTROL_RE.search(data["text"]):
                return BAD_REQUEST
            answer = schedpreview.parse(self.store.pool, tenant, data["text"], viewer_tz, now, self.config.parse_model, read_token)
        self._audit(remote, path, "served", "ok", sub=sub, tenant=tenant.slug)
        return 200, answer

    def _emoji(self, method: str, tenant: Tenant, rest: list, query: str, sub: str, role: str, remote: str, path: str, body: bytes):
        """A company's own emoji and packs (docs/sessions.md, "Custom emoji"):
        every member of the company reads the picker and the images; owners
        and members add and install; the one who added an emoji, or an owner,
        removes it."""
        slug, now = tenant.slug, datetime.now(timezone.utc).replace(microsecond=0)
        if query:
            return BAD_REQUEST
        if role not in ("owner", "member", "viewer"):
            return NOT_FOUND
        who = {"kind": "person", "id": sub}
        try:
            if rest == ["emoji"] and method == "GET":
                return 200, emoji_mod.picker(self.store, tenant, lambda by: self.store._author(tenant, by.get("kind", "person"), by.get("id") or ""))
            if len(rest) == 3 and rest[0] == "emoji" and rest[2] == "image" and method == "GET":
                found = emoji_mod.image(self.store, tenant, rest[1])
                if found is None:
                    return NOT_FOUND
                mime, data, digest = found
                return 200, data, {"Content-Type": mime, "ETag": f'"{digest}"', "Cache-Control": "private, max-age=86400",
                                   "Content-Disposition": f'inline; filename="{rest[1]}"'}
            if len(rest) == 3 and rest[0] == "emoji-packs" and rest[2] == "export" and method == "GET":
                found = emoji_mod.export(self.store, tenant, rest[1])
                return (200, {"schema": SCHEMA, **found}) if found else NOT_FOUND
            if role not in ("owner", "member"):
                return 403, error("forbidden", "a viewer adds no emoji")
            data = self._body(body)
            if data is None or data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool):
                return BAD_REQUEST
            if rest == ["emoji"]:
                if set(data) - {"schema", "name", "image", "device"}:
                    return BAD_REQUEST
                answer = emoji_mod.add(self.store, tenant, who, data.get("name"), emoji_mod.decode(data.get("image")), now, tenant.emoji_max)
            elif len(rest) == 3 and rest[2] == "remove":
                answer = emoji_mod.remove(self.store, tenant, who, role, rest[1], now)
            elif rest == ["emoji-packs"]:
                answer = emoji_mod.install(self.store, tenant, who, data, now, tenant.emoji_max)
            else:
                return NOT_FOUND
        except emoji_mod.Refused as refused:
            self._audit(remote, path, "refused", refused.code, sub=sub, tenant=slug)
            return refused.status, error(refused.code, refused.message)
        self.store.after_commit(tenant.id)
        self._audit(remote, path, answer["status"], "ok", sub=sub, tenant=slug)
        return 200, {"schema": SCHEMA, **answer}

    def _channel_input(self, method: str, tenant: Tenant, rest: list, query: str, sub: str, role: str, remote: str, path: str, body: bytes):
        """A founder's message to a line's channel, General or a goal, and a
        channel's read (docs/sessions.md, "Messages in a channel"): owners and
        members; a viewer neither sends nor reads."""
        slug = tenant.slug
        if role not in ("owner", "member"):
            self._audit(remote, path, "refused", "not_a_member", sub=sub, tenant=slug)
            return 403, error("forbidden", "a channel is its company's owners' and members'")
        if rest == ["reactions"]:
            checked = check_reaction(self._body(body), agent=False)
            if checked is None:
                return BAD_REQUEST
            answer = self.store.react(tenant, {"kind": "person", "id": sub}, checked, role)
            self._audit(remote, path, answer[1].get("status", "refused") if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest == ["directions"]:
            if method != "GET":
                return NOT_ALLOWED
            q = _query(query, {"line", "company", "goal", "before"})
            if q is None or len([k for k in ("line", "company", "goal") if q.get(k)]) != 1:
                return BAD_REQUEST
            raw = ({"kind": "line", "line": q["line"]} if q.get("line") else {"kind": "company"} if q.get("company") == "general"
                   else {"kind": "company", "channel": q["company"]} if q.get("company") in COMPANY_CHANNELS
                   else {"kind": "goal", "goal": q.get("goal")} if q.get("goal") else None)
            target = check_target(raw)
            before = q.get("before")
            if target is None or (before and not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", before)):
                return BAD_REQUEST
            answer = self.store.channel_items(tenant, role, target, before, viewer=sub)
            self._audit(remote, path, "served" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        data = self._body(body)
        device = (data or {}).get("device")
        if (data is None or set(data) - {"schema", "key", "text", "voice", "device", "target", "to", "links"} or data.get("schema") != SCHEMA
                or isinstance(data.get("schema"), bool) or not isinstance(data.get("key"), str) or not re.fullmatch(r"[0-9a-f]{32}", data["key"])
                or not isinstance(device, dict) or set(device) - {"id", "surface"} or device.get("surface") not in SURFACES
                or not isinstance(data.get("voice", False), bool)):
            return BAD_REQUEST
        target, links, text = check_target(data.get("target")), check_links(data.get("links")), _words(data.get("text"), MAX_DIRECTION_CHARS)
        to = data.get("to")
        if target is None or links is None or text is None or (to is not None and to not in self.config.ghost_ids):
            return BAD_REQUEST
        answer = self.store.give_direction(tenant, sub, role, {**data, "text": text, "target": target, "links": links, "to": to,
                                                               "screened": secrets_in(data.get("text"))}, device["surface"])
        self._audit(remote, path, "queued" if answer[0] == 202 else "refused", str(answer[0]), sub=sub, tenant=slug)
        return answer

    def _owner_input(self, method: str, tenant: Tenant, rest: list, query: str, sub: str, role: str, remote: str, path: str, body: bytes):
        """The owner's feedback (on a session, a job or a ghost) and his
        direction for VECTOR. Owners only; both are information, never
        approval (docs/sessions.md, "Feedback" and "Direction")."""
        slug = tenant.slug
        if role != "owner":
            self._audit(remote, path, "refused", "not_an_owner", sub=sub, tenant=slug)
            return 403, error("forbidden", "this is the owners'")
        if rest == ["feedback"] and method == "GET":
            q = _query(query, {"target_kind", "target", "limit", "cursor"})
            if q is None:
                return BAD_REQUEST
            limit = _number(q.get("limit"), 1, 200, 50)
            cursor = _number(q.get("cursor"), 1, 2 ** 62, None) if q.get("cursor") else None
            if (limit is None or (q.get("cursor") and cursor is None) or (q.get("target_kind") and q["target_kind"] not in FEEDBACK_TARGETS)
                    or (q.get("target") and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", q["target"]))):
                return BAD_REQUEST
            self._audit(remote, path, "served", "ok", sub=sub, tenant=slug)
            return 200, self.store.feedback_list(tenant, q.get("target_kind"), q.get("target"), limit, cursor)
        if len(rest) == 2 and rest[0] == "choices":
            if query or not (ids.ID_RE.fullmatch(rest[1]) and rest[1].startswith("cho_")):
                return BAD_REQUEST
            found = self.store.choice_state(tenant, sub, rest[1])
            return (200, found) if found else NOT_FOUND
        if len(rest) == 2:
            if query or not (ids.ID_RE.fullmatch(rest[1]) and rest[1].startswith("dir_")):
                return BAD_REQUEST
            found = self.store.direction_state(tenant, sub, rest[1])
            return (200, found) if found else NOT_FOUND
        data = self._body(body)
        device = (data or {}).get("device")
        if (data is None or data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool) or not isinstance(data.get("key"), str)
                or not re.fullmatch(r"[0-9a-f]{32}", data["key"]) or not isinstance(device, dict) or set(device) - {"id", "surface"}
                or device.get("surface") not in SURFACES):
            return BAD_REQUEST
        if rest == ["feedback"]:
            target, rating, comment = data.get("target"), data.get("rating"), data.get("comment")
            if (set(data) - {"schema", "key", "target", "rating", "comment", "device"} or not isinstance(target, dict) or set(target) != {"kind", "ref"}
                    or target["kind"] not in FEEDBACK_TARGETS or not isinstance(target["ref"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", target["ref"])
                    or rating not in (None, "up", "down") or (comment is not None and not isinstance(comment, str))):
                return BAD_REQUEST
            if comment is not None:
                comment = redact(comment.strip())
                if not comment or len(comment) > MAX_FEEDBACK_CHARS or _CONTROL_RE.search(comment):
                    return BAD_REQUEST
            if rating is None and comment is None:
                return BAD_REQUEST
            answer = self.store.give_feedback(tenant, sub, role, {**data, "comment": comment}, device["surface"])
            self._audit(remote, path, "recorded" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        text = data.get("text")
        if set(data) - {"schema", "key", "text", "voice", "device"} or not isinstance(text, str) or not isinstance(data.get("voice", False), bool):
            return BAD_REQUEST
        screened = secrets_in(text)
        text = redact(text.strip())
        if not text or len(text) > MAX_DIRECTION_CHARS or _CONTROL_RE.search(text):
            return BAD_REQUEST
        answer = self.store.give_direction(tenant, sub, role, {**data, "text": text, "screened": screened}, device["surface"])
        self._audit(remote, path, "queued" if answer[0] == 202 else "refused", str(answer[0]), sub=sub, tenant=slug)
        return answer

    def _slice2b(self, method: str, tenant: Tenant, rest: list, query: str, sub: str, role: str, remote: str, path: str, body: bytes):
        """Own sessions, messages, mailboxes and a session's editions
        (slice 2b). A viewer reads only."""
        slug = tenant.slug
        if method in ("POST", "PUT") and role == "viewer":
            return VIEWER
        if rest == ["own", "append"]:
            # A person's own device: profile `device`, this tenant (a member
            # or owner), the anchors it opened first.
            try:
                data = json_object(body)
            except ValueError:
                return BAD_REQUEST
            events = data.get("events")
            if set(data) != {"schema", "events"} or data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool) or not isinstance(events, list) \
                    or not 1 <= len(events) <= MAX_DEVICE_BATCH:
                return BAD_REQUEST
            writer = Writer(f"device:{sub[:40]}", "device", "", (slug,))
            receipts = self.store.append(tenant, writer, events, opener=sub)
            counts = {}
            for receipt in receipts:
                counts[receipt["status"]] = counts.get(receipt["status"], 0) + 1
            self._audit(remote, path, "appended", "ok", sub=sub, tenant=slug, **counts)
            return (409 if counts.get("conflict") else 200), {"schema": SCHEMA, "receipts": receipts}
        if len(rest) == 3 and rest[0] == "messages":
            if not _MSG_ID_RE.fullmatch(rest[1]) or query:
                return BAD_REQUEST
            data = self._body(body) if body else {}
            if rest[2] == "state":
                if (data is None or set(data) != {"state", "generation"} or data["state"] not in ("delivered", "read", "declined")
                        or not _whole(data["generation"]) or data["generation"] < 1):
                    return BAD_REQUEST
                answer = self.store.message_state(tenant, sub, rest[1], data["state"], data["generation"])
            else:
                if data is None or data:
                    return BAD_REQUEST
                answer = self.store.release(tenant, role, rest[1], drop=rest[2] == "drop")
            self._audit(remote, path, "served", str(answer[0]), sub=sub, tenant=slug)
            return answer
        session_id = rest[1]
        if not ids.ID_RE.fullmatch(session_id) or not session_id.startswith("ses_"):
            return BAD_REQUEST
        if rest[2] == "messages" and method == "GET":
            q = _query(query, {"after"})
            after = _number((q or {}).get("after"), 0, 2 ** 62, 0)
            if q is None or after is None:
                return BAD_REQUEST
            page = self.store.messages(tenant, session_id, after, body=role in ("owner", "member"))
            self._audit(remote, path, "served" if page else "not_found", "ok", sub=sub, tenant=slug)
            return (200, page) if page is not None else NOT_FOUND
        if rest[2] == "messages":
            data = self._body(body)
            if data is None or data.get("schema") != SCHEMA or isinstance(data.get("schema"), bool):
                return BAD_REQUEST
            from_session = data.get("from_session")
            message = check_message({k: v for k, v in data.items() if k not in ("schema", "from_session")}, re.compile(r"[0-9a-f]{32}"),
                                    kinds=("note", "ask", "steer"), max_seconds=MAX_WAITING_NOTE_SECONDS)
            if message is None or (from_session is not None and not (isinstance(from_session, str) and ids.ID_RE.fullmatch(from_session)
                                                                     and from_session.startswith("ses_"))):
                return BAD_REQUEST
            sender = {"party": f"person:{sub}", "session_id": None, "actor": {"kind": "person", "id": sub}, "kind": "person"}
            if from_session is not None:
                # From one's own registered (or opened) session: it is that
                # session's message, and the caps count it as that session's.
                mine = self.store.own_session(tenant, sub, from_session)
                if not mine:
                    return 403, error("forbidden", "from_session is not a session of yours")
                sender.update(party=from_session, session_id=from_session)
            answer = self.store.send_message(tenant, sender, session_id, message, screened=secrets_in(data.get("text")))
            self._audit(remote, path, "sent" if answer[0] == 200 else "refused", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest[2] == "mailbox" and method == "GET":
            q = _query(query, {"generation", "engine_session"})
            generation = _number((q or {}).get("generation"), 1, 2 ** 62, None)
            if q is None or generation is None or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", q.get("engine_session") or ""):
                return BAD_REQUEST
            answer = self.store.mailbox(tenant, sub, session_id, generation, q["engine_session"])
            self._audit(remote, path, "served", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest[2] == "mailbox":
            data = self._body(body)
            if (data is None or set(data) - {"accept", "from"} or data.get("accept") not in MAILBOX_ACCEPT
                    or not isinstance(data.get("from", list(SENDER_KINDS)), list) or any(k not in SENDER_KINDS for k in data.get("from", []))):
                return BAD_REQUEST
            from_kinds = [k for k in SENDER_KINDS if k in data.get("from", list(SENDER_KINDS))]
            answer = self.store.set_mailbox(tenant, sub, role, session_id, data["accept"], from_kinds)
            self._audit(remote, path, "served", str(answer[0]), sub=sub, tenant=slug)
            return answer
        if rest[2] == "editions" and method == "GET":
            if query:
                return BAD_REQUEST
            page = self.store.editions_of(tenant, session_id, sub, role)
            return (200, page) if page is not None else NOT_FOUND
        data = self._body(body) if len(body) <= 16384 else None
        edition = check_edition(data, datetime.now(timezone.utc)) if data is not None else None
        if edition is None:
            return BAD_REQUEST
        answer = self.store.create_edition(tenant, sub, role, session_id, edition)
        self._audit(remote, path, "served", str(answer[0]), sub=sub, tenant=slug)
        return answer

    def _editions(self, method: str, tenant: Tenant, rest: list, query: str, headers: dict, sub: str, role: str | None, remote: str, path: str,
                  body: bytes):
        """An edition's routes: its audience reads it and streams its items;
        who cut it (or an owner) previews, seals, revokes and publishes.
        Anyone else, member or not: 404. These routes serve items and
        nothing else: a link never grants control of anything."""
        if len(rest) < 2 or not re.fullmatch(r"edn_[0-9a-hjkmnp-tv-z]{26}", rest[1]):
            return NOT_FOUND
        edition_id = rest[1]
        if method == "GET":
            if len(rest) == 2:
                if query:
                    return BAD_REQUEST
                answer = self.store.edition(tenant, edition_id, sub, role)
            elif rest[2:] == ["preview"]:
                q = _query(query, {"as"})
                if not q or not q.get("as") or not (q["as"] in ("owner", "member") or _SUB_RE.fullmatch(q["as"])):
                    return BAD_REQUEST
                answer = self.store.preview_edition(tenant, edition_id, sub, role, q["as"])
            elif len(rest) == 4 and rest[2] == "items" and re.fullmatch(r"[1-9][0-9]{0,2}", rest[3]):
                if query:
                    return BAD_REQUEST
                answer = self.store.edition_item(tenant, edition_id, int(rest[3]), sub, role)
                if answer[0] == 200:
                    answer = self._download(answer[1], headers.get("range"))
            else:
                return NOT_FOUND
            self._audit(remote, path, "served", str(answer[0] if isinstance(answer, tuple) else 200), sub=sub, tenant=tenant.slug)
            return answer
        if len(rest) != 3:
            return NOT_FOUND
        data = self._body(body) if body else {}
        if rest[2] == "publish":
            expires = parse_time((data or {}).get("expires_at")) if isinstance(data, dict) and set(data) == {"expires_at"} else None
            if expires is None:
                return BAD_REQUEST
            answer = self.store.publish_edition(tenant, edition_id, sub, role, expires)
        else:
            if data is None or data:
                return BAD_REQUEST
            answer = (self.store.seal_edition if rest[2] == "seal" else self.store.revoke_edition)(tenant, edition_id, sub, role)
        self._audit(remote, path, "served", str(answer[0]), sub=sub, tenant=tenant.slug)
        return answer

    def _download(self, item: dict, byte_range: str | None):
        """Stream one stored file from the agent-media bucket (the store's
        read-only user), passing one byte range on for seeking."""
        media = self.config.media
        if media is None:
            return 503, error("unavailable", "company storage is not set up for this lab"), {"Retry-After": "60"}
        if byte_range is not None and not re.fullmatch(r"bytes=[0-9]{1,12}-[0-9]{0,12}", byte_range):
            byte_range = None
        try:
            connection, response = media.get(item["key"], byte_range)
        except objstore.StorageError as failure:
            self.log(event="item", result="unavailable", reason=str(failure)[:40])
            return UNAVAILABLE
        if response.status not in (200, 206):
            with contextlib.suppress(Exception):
                response.read(4096)
            connection.close()
            self.log(event="item", result="unavailable", reason=f"storage_{response.status}")
            return NOT_FOUND if response.status == 404 else UNAVAILABLE
        name = item["name"]
        heads = {"Content-Type": CONTENT_TYPES.get(name.rsplit(".", 1)[-1], "application/octet-stream"),
                 "Content-Disposition": f'inline; filename="{name}"', "Accept-Ranges": "bytes"}
        for header in ("Content-Length", "Content-Range"):
            value = response.getheader(header)
            if value and re.fullmatch(r"[0-9a-z /*-]{1,80}", value):
                heads[header] = value

        def chunks():
            while True:
                chunk = response.read(65536)
                if not chunk:
                    return
                yield chunk

        return Download(response.status, heads, chunks(), connection.close)


# What an edition's items are served as: the media kit's own types.
CONTENT_TYPES = {
    "mp4": "video/mp4", "webm": "video/webm", "gif": "image/gif", "webp": "image/webp", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "wav": "audio/wav", "srt": "application/x-subrip", "vtt": "text/vtt", "txt": "text/plain; charset=utf-8", "json": "application/json",
}


@dataclass
class ServicePort(_Reads):
    """8094: the service readers (docs/sessions.md, "Service readers"): the
    Lab board and the BRODEC bridge, by a token that does not expire,
    reachable only from their pods (the lab's network policy), never
    through Traefik. Read only. The board reads sessions, events, streams,
    changes and requests without their detail; the bridge, that and the
    notices of the accounts it is configured for."""
    store: Store
    config: Config
    notifier: Notifier
    log: object = log_line
    clock: object = time.time
    streams: threading.BoundedSemaphore = field(default_factory=lambda: threading.BoundedSemaphore(16))
    sleep: object = time.sleep
    port_name: str = "service"
    # /v1/svc/stats: each answer kept a minute per reader and company set.
    stats_cache: stats.Cache = field(default_factory=stats.Cache)

    def body_limit(self, method: str, target: str) -> int:
        return 0

    def whose(self, authorization: str | None) -> Reader | None:
        match = _BEARER_WRITER_RE.fullmatch(authorization or "")
        if match is None:
            return None
        offered, found = match.group(1).encode("ascii"), None
        for reader in self.config.readers:
            held = read_token(reader.token_file)
            if held is not None and hmac.compare_digest(held, offered) and found is None:
                found = reader
        return found

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b""):
        path, _, query = target.partition("?")
        parts = path.split("/")
        if parts[:2] != ["", "v1"] or len(parts) < 3 or parts[2] not in ("t", "svc"):
            return NOT_FOUND
        if method != "GET":
            return NOT_ALLOWED
        reader = self.whose(headers.get("authorization"))
        if reader is None:
            self._audit(remote, path, "refused", "unknown_reader")
            return 401, error("unauthorized", "a service reader's token is needed"), {"WWW-Authenticate": 'Bearer realm="sessions-service"'}
        try:
            if parts[2] == "svc" and parts[3:] in OVERVIEW_ROUTES and parts[3:] != ["progress"]:
                # The overview over the reader's companies, with no person:
                # no read place, nothing to answer, no feedback.
                tenants = [(self.config.tenants[slug], None) for slug in self.config.tenants if slug in reader.tenants]
                return self._overview("/".join(parts[3:]), query, tenants, None, remote, path, f"reader:{reader.name}")
            if parts[2:] == ["svc", "notices"]:
                if reader.profile != "bridge":
                    return NOT_FOUND
                q = _query(query, {"after", "wait"})
                after, wait = _number((q or {}).get("after"), 0, 2 ** 62, 0), _number((q or {}).get("wait"), 0, MAX_WAIT_SECONDS, 0)
                if q is None or after is None or wait is None:
                    return BAD_REQUEST
                self._audit(remote, path, "served", "ok", who=f"reader:{reader.name}")
                return 200, self._wait_notices([self.config.tenants[slug] for slug in reader.tenants], set(reader.subs), after, wait)
            if parts[2:] == ["svc", "stream"]:
                # Every company the reader serves, one stream (the bridge's
                # forward to the owner's phone; the board's follower).
                q = _query(query, {"after", "types", "companies"})
                if q is None:
                    return BAD_REQUEST
                kinds = _live_kinds(q.get("types"))
                raw = headers.get("last-event-id") if headers.get("last-event-id") is not None else q.get("after")
                vector = _live_vector(raw) if raw else None
                wanted = q["companies"].split(",") if q.get("companies") else None
                if kinds is None or (raw and vector is None) or (wanted and (len(wanted) > 20 or not all(_NAME_RE.fullmatch(w) for w in wanted))):
                    return BAD_REQUEST
                sources = [_LiveSource(tenant, (vector or {}).get(slug), True) for slug, tenant in self.config.tenants.items()
                           if slug in reader.tenants and (wanted is None or slug in wanted)]
                if not sources:
                    return NOT_FOUND
                if not self.streams.acquire(blocking=False):
                    self._audit(remote, path, "refused", "too_many_streams", who=f"reader:{reader.name}")
                    return UNAVAILABLE
                self._audit(remote, path, "streaming", "ok", who=f"reader:{reader.name}", companies=len(sources))
                return self._live(sources, kinds, None, self.clock() + 86400, False, self.streams.release, resumed=vector is not None)
            if len(parts) < 5 or parts[2] != "t":
                return NOT_FOUND
            slug, rest = parts[3], parts[4:]
            if slug not in reader.tenants:
                self._audit(remote, path, "refused", "tenant_not_for_this_reader", who=f"reader:{reader.name}")
                return NOT_FOUND
            if rest in (["resolve"], ["inbox"]) or rest[:1] in (["editions"], ["messages"], ["own"]):
                return NOT_FOUND
            if len(rest) == 3 and rest[0] == "sessions" and rest[2] in ("messages", "mailbox"):
                return NOT_FOUND
            if len(rest) == 3 and rest[0] == "sessions" and rest[2] == "editions":
                # The board's proof shelf: sealed editions' metadata, never an
                # item, an audience or a link.
                if query or not ids.ID_RE.fullmatch(rest[1]) or not rest[1].startswith("ses_"):
                    return BAD_REQUEST
                page = self.store.editions_of(self.config.tenants[slug], rest[1], None, None, service=True)
                return (200, page) if page is not None else NOT_FOUND
            # A day at most per stream; the reader comes back with Last-Event-ID.
            return no_account_ids(self._tenant_reads({"kind": "service", "reader": reader}, self.config.tenants[slug], rest, query, headers, remote, path,
                                      self.clock() + 86400), parts, self.config, self.store)
        except Busy:
            return UNAVAILABLE


@dataclass
class HealthPort:
    """8093: /healthz (the process: every listener alive) and /readyz (the
    database answers). Nothing else."""
    alive: object
    store: Store

    def body_limit(self, method: str, target: str) -> int:
        return 0

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b""):
        if target not in ("/healthz", "/readyz"):
            return NOT_FOUND
        if method != "GET":
            return NOT_ALLOWED
        schema = self.store.ping()
        if target == "/healthz":
            if not self.alive():
                return 503, {"status": "a listener has stopped"}
            return 200, {"status": "ok", "database": "ok" if schema is not None else "down", "schema": schema}
        return (200, {"status": "ok", "schema": schema}) if schema is not None else (503, {"status": "the database does not answer"})


# --------------------------------------------------------------------- main

def _port(name: str, default: str) -> int | None:
    value = os.environ.get(name, default)
    return int(value) if re.fullmatch(r"[0-9]{4,5}", value) and 1024 < int(value) <= 65535 else None


def conninfo_from_env() -> str:
    from psycopg.conninfo import make_conninfo

    path = os.environ.get("SESSIONS_DB_PASSWORD_FILE", "/db/password")
    with open(path, encoding="ascii") as handle:
        password = handle.read().strip()
    return make_conninfo(host=os.environ.get("SESSIONS_DB_HOST", "session-store-db"), port=os.environ.get("SESSIONS_DB_PORT", "5432"),
                         dbname=os.environ.get("SESSIONS_DB_NAME", "sessions"), user=os.environ.get("SESSIONS_DB_USER", "sessions"), password=password)


def main() -> int:
    bind = os.environ.get("SESSIONS_BIND", "0.0.0.0")
    ports = (_port("SESSIONS_WRITER_PORT", "8091"), _port("SESSIONS_READER_PORT", "8092"), _port("SESSIONS_HEALTH_PORT", "8093"),
             _port("SESSIONS_SERVICE_PORT", "8094"))
    if None in ports or len(set(ports)) != 4:
        log_line(event="start", result="failed", reason="SESSIONS_WRITER_PORT, SESSIONS_READER_PORT, SESSIONS_HEALTH_PORT and SESSIONS_SERVICE_PORT "
                                                         "must be four ports above 1024")
        return 2
    try:
        with open(os.environ.get("SESSIONS_CONFIG", "/config/config.json"), encoding="utf-8") as handle:
            config = parse_config(handle.read())
        conninfo = conninfo_from_env()
    except (OSError, ConfigError) as error:
        log_line(event="start", result="failed", reason=str(error)[:300])
        return 2
    connect = connect_factory(conninfo)
    # The database may still be starting: wait for it, then migrate and seed.
    deadline = time.monotonic() + 300
    while True:
        try:
            conn = connect()
            break
        except Exception as error:  # noqa: BLE001
            if time.monotonic() > deadline:
                log_line(event="start", result="failed", reason=f"database unreachable: {type(error).__name__}")
                return 3
            time.sleep(3)
    try:
        check_roles(conn)
        version = migrate(conn)
        seed(conn, config)
    except Exception as error:  # noqa: BLE001
        log_line(event="start", result="failed", reason=str(error)[:300])
        return 3
    finally:
        conn.close()
    pool = Pool(connect)
    store = Store(config, pool)
    notices = NoticeMaker(config, pool)
    store.after_commit = notices.poke
    # The wheel's terminals lived in the memory of the store before this
    # one: every lease it left live ends now, and each run is told so on its
    # next poll (docs/sessions.md, "The wheel").
    try:
        ended = store.expire_all_wheels("store_restart")
    except Exception as error:  # noqa: BLE001
        log_line(event="start", result="failed", reason=f"wheel leases: {type(error).__name__}")
        return 3
    if ended:
        log_line(event="wheel", result="expired_at_start", count=ended)
    reaper = wheels.Reaper(store, log=log_line)
    clock = Clock(store, connect)
    jwks = Jwks(lambda: fetch_url(config.jwks_url), config.jwks_ttl_seconds, config.jwks_max_stale_seconds, config.jwks_refetch_seconds, log=log_line)
    notifier = Notifier(connect)
    import coordination
    writer_port = WriterPort(store, config, notifier=notifier)
    coordinator = coordination.Worker(writer_port)
    writer = Server((bind, ports[0]), writer_port, **WRITER_LIMITS)
    introspector = Introspector(config, log=log_line) if config.introspect_key_file else None
    reader = Server((bind, ports[1]), ReaderPort(store, config, jwks, notifier, introspector=introspector), **READER_LIMITS)
    service = Server((bind, ports[3]), ServicePort(store, config, notifier), **SERVICE_LIMITS)
    threads = [threading.Thread(target=writer.serve_forever, name="writer", daemon=True),
               threading.Thread(target=reader.serve_forever, name="reader", daemon=True),
               threading.Thread(target=service.serve_forever, name="service", daemon=True),
               threading.Thread(target=notices.run, name="notices", daemon=True),
               threading.Thread(target=clock.run, name="clock", daemon=True),
               threading.Thread(target=reaper.run, name="wheel", daemon=True),
               threading.Thread(target=coordinator.run, name="coordination", daemon=True)]
    if config.traces_endpoint:
        # The log as spans in the trace store (otelspans.py): after commit, never holding an append.
        exporter = otelspans.Exporter(store, config.tenants, config.traces_endpoint, log=log_line)
        threading.Thread(target=exporter.run, name="traces", daemon=True).start()
    health = Server((bind, ports[2]), HealthPort(alive=lambda: all(t.is_alive() for t in threads), store=store), **HEALTH_LIMITS)
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_args: stop.set())
    for thread in threads:
        thread.start()
    threading.Thread(target=health.serve_forever, name="health", daemon=True).start()
    threading.Thread(target=notifier.run, name="listen", daemon=True).start()
    log_line(event="start", result="listening", ports=list(ports), schema=version, tenants=sorted(config.tenants),
             writers=sorted(w.name for w in config.writers), readers=sorted(r.name for r in config.readers), ghosts=len(config.ghost_ids),
             pats=bool(introspector), media=bool(config.media), publish=bool(config.publish_base))
    stop.wait()
    notifier.stop.set()
    notices.stop.set()
    clock.stop.set()
    coordinator.stop.set()
    for server in (health, service, reader, writer):
        server.shutdown()
        server.server_close()
    pool.close()
    log_line(event="stop")
    return 0


if __name__ == "__main__":
    sys.exit(main())
