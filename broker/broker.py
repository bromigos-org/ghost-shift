#!/usr/bin/env python3
"""The account broker.

Hands a coding agent's subscription sign-in token to the one GitHub Actions
job that is entitled to it, so that the token is stored in the lab's secret
store and nowhere at GitHub. In two steps, so that a job that runs a model
never holds anything GitHub signed:

    POST /v1/ticket     Authorization: Bearer <GitHub Actions OIDC token>
                        body: {"purpose": "<one of the workflow's purposes>"}
                        -> {"ticket": "...", "expires_at": <unix time>}
    POST /v1/redeem     Authorization: Bearer <ticket>
                        -> {"token": "..."}        once
                        (a `schedule-local` ticket: {"gateway_key": "..."},
                        the business's model-gateway key, GATEWAY_PURPOSES;
                        a `review-gate` ticket: the same, from its review
                        key, REVIEW_PURPOSES; 404 {"error": "no_review_key"}
                        when its entry has none)
                        (a schedule's ticket, when the business has a Reddit
                        app: also {"feeds": {"reddit": {...}}}, FEED_PURPOSES)
    POST /v1/feed       Authorization: Bearer <GitHub Actions OIDC token>
                        body: the status feed document
                        -> {"status": "stored"}    (the mirror, below)
    GET  /v1/lead/pending   Authorization: Bearer <the tick's OIDC token>
                            -> the lead's start requests that wait (below)
    POST /v1/lead/results   Authorization: Bearer <the tick's OIDC token>
                            body: what became of them
    POST /v1/plane/items    Authorization: Bearer <the tick's OIDC token>
                            -> the ready work items of the business's Plane
    POST /v1/plane/updates  Authorization: Bearer <the tick's OIDC token>
                            body: comments, links, states for its items
    POST /v1/linear/items, POST /v1/linear/updates
                            the same for the business's Linear (linear.py)
    POST /v1/plane/create, POST /v1/linear/create
                            Authorization: Bearer <the tick's OIDC token>
                            body: new items for its tracker, keyed (below)
    POST /v1/sessions/events  Authorization: Bearer <the tick's OIDC token>
                              body: events for the session store (below)
    POST /v1/hub/mirror   Authorization: Bearer <the tick's OIDC token>
                          -> external tickets its ghosts work on, linked in
                          the business's internal workspace (docs/hub.md)
    POST /v1/plane/index  Authorization: Bearer <the tick's OIDC token>
                          -> its Plane's metadata for the store's tracker
                          projection: no description, comment or address
    POST /v1/observe   Authorization: Bearer <a schedule's observe job's OIDC token>
                        -> the lab's numbers for the shift doctor (below)
    POST /v1/plane/snapshot, POST /v1/linear/snapshot
                        Authorization: Bearer <a schedule's observe job's OIDC token>
                        -> the open items of its tracker, read only (below)
    POST /v1/traces/costs
    POST /v1/traces/scores
                        Authorization: Bearer <a schedule's observe job's OIDC token>
                        -> its own model usage from the lab's trace store,
                        counts and names only; and its work runs' quality
                        scores written on their traces (tracesread.py)
    POST /v1/lab-pins/token
                        Authorization: Bearer <the lab's pin workflow's OIDC token>
                        -> two installation tokens for this round: its lab-pins
                        App's for the lab's infrastructure repository alone
                        (Contents and Pull requests: write) and its events
                        App's for the configured source repositories (reads)
                        (labpins.py; docs/lab-pins.md)
    POST /v1/holds      Authorization: Bearer <the tick's OIDC token>
                        body: its business's limit reports that still count
                        -> the holds on its Claude accounts (holds.py)
    GET  /healthz       here, and alone on a second port for the kubelet
    GET  /v1/feed       alone on a third port, for readers inside the lab
    POST /v1/lead/requests, GET /v1/lead/results, GET /v1/lead/feed
                        alone on a fourth port, for the lead (below)
    GET  /v1/holds      alone on a tenth port, for the peer brokers that
                        share Claude accounts with this one (holds.py)

A trusted job (no model, nothing of a target repository on its machine) asks
for a ticket and proves what it is with the identity token GitHub signs for
it. Which business, which workflow and which account are read from that
token's claims; the account's number comes only from the `environment`
claim. The ticket is a random 256-bit value. The broker keeps only its
SHA-256, with what it is for. The model's job, which has an empty job token
and cannot ask GitHub for an identity, exchanges the ticket for the
account's token: once, within the ticket's lifetime.

What must hold before a ticket is made (docs/security.md has the why):

  * the token is an RS256 JWT signed by one of GitHub's published keys;
  * `iss` is GitHub's Actions issuer, `aud` is exactly this broker's
    audience, `exp`, `nbf` and `iat` hold within a small leeway, and the
    token is young;
  * `repository_id`, `repository_owner_id` and `repository` are exactly one
    configured business's;
  * `ref` is that repository's default branch;
  * `job_workflow_ref` (and `workflow_ref`) is exactly one of the allowed
    workflow files at the default branch;
  * `event_name` is `workflow_dispatch`;
  * `runner_environment` is `self-hosted`;
  * `environment` is `agent-account-<n>`, n from 1 to 99;
  * the requested purpose is one that workflow file has;
  * this `jti` has not been seen, and this run attempt has not had a ticket
    for this purpose yet.

Answers: 200; 404 for an account that has no token here (and for every
unknown path); 403 with one fixed body for any failed check, for a ticket
that is unknown, already used or expired, and for a request with none.
Why is in the log only: one JSON line per decision, never the account's
token, never the JWT, never a ticket.

State is in memory (tickets, the replay memory, the key cache): run one
replica. With BROKER_STATE_DIR set, tickets and grants are also kept in a
file and read back at start (state.py; docs/security.md, "What survives a
restart"); without it a restart forgets every ticket, and a ticket made
before it is refused afterwards (unknown is refused).

The mirror of the status feed (docs/status-feed.md, "The mirror in the
lab"). The tick's job, and no other, may leave the fleet's status feed
here, so that screens inside the lab can show it without holding any GitHub
credential. It proves what it is the way a ticket job does, with the same
checks on the signature, the issuer, the audience, the times, the
repository's and the owner's ids, the branch and the runner; what differs:

  * `job_workflow_ref` (and `workflow_ref`) is exactly the tick's workflow
    file at the default branch;
  * `event_name` is `schedule` or `workflow_dispatch`;
  * `environment` is exactly `agents`, the one the tick's job is in.

So a tick's identity token gets no ticket (wrong workflow file, and its
environment names no account), and a ticket job's identity token leaves no
feed. The business is the configured one of the verified repository; the
body names nothing. The body must be one JSON object with `"schema": 1`,
at most MAX_FEED_BYTES, nested at most MAX_FEED_DEPTH deep. The newest
document per business is kept, in memory only, with the time it arrived; a restart forgets it and the next
tick brings it back. At most one is taken per business every
FEED_MIN_INTERVAL_SECONDS, and an identity token leaves one feed (which
tokens did is remembered apart from the tickets' memory). The log line of
a decision never holds the body.

Readers get it from `GET /v1/feed` on a listener of its own (a third
port), where nothing else is served: no ticket, no token, no health route.
That it is a separate port is the point: the lab's network policy gives the
business lanes the first port only and the readers the third only. A lane
runs untrusted, model-driven code and belongs to one business, and the
feed holds issue titles of private repositories: nothing in this process
stops a lane from reading it, the network policy does.

The lead's port (docs/lead.md). The lead is a service in the lab that reads
what the owner says and may ask for work to be started. It holds no
GitHub credential and starts nothing: it leaves a *start request* here, and
the tick, which is the planner, takes the pending requests, decides each by
the control repository's policy.yml, files the ticket and reports what
became of it. So on a fourth listener, its own, with its own limits:

    POST /v1/lead/requests          a start request (strict JSON, below)
    GET  /v1/lead/results?since=N   the outcomes the tick reported, after N
    GET  /v1/lead/feed              this business's status feed, and no other
    POST /v1/lead/mail/read         a mail read for the lead's mail keeper
                                    (mail_desk.py; docs/mail.md)
    GET  /v1/lead/mail/wait?seconds=N   until new mail, at most 25 s
    POST /v1/lead/mail/act          a reply draft, a reversible act on a thread, or its undo (never a send)
    POST /v1/lead/mail/report       a pass's counts, a dry run's acts and the keeper's filter proposals, into the store
    POST /v1/lead/mail/decisions    the owners' answers to those proposals, and how the keeper took them

each with `Authorization: Bearer <that business's lead token>`, a secret
the lab's secret store puts beside the business's account files
(`<accounts>/<business>/lead_token`), read on every request and compared in
constant time with every business's. Nothing else is served there. The
tick's two routes are on the main port and take the tick's identity token,
with exactly the claims a feed needs (`authorise_feed`); a token is used
once across them and the feed route, remembered in the same memory as the
feed's tokens (`UsedTokens`, apart from the tickets'). The tick is served
at most MAX_LEAD_SERVED requests, and no more than MAX_LEAD_SERVED_BYTES
of them. The requests wait in
memory, at most MAX_LEAD_PENDING per business, each once (by its id), for
at most LEAD_PENDING_SECONDS; with a state directory (BROKER_STATE_DIR,
state.py) they survive a restart, with the ids taken and the outcomes the
lead has not read yet (`LeadQueue.snapshot`), so a request queued just
before a new image is still decided after it.
A request is taken out of the waiting list only when the tick reports its
outcome, so a tick that dies on the way is followed by one that decides it
again (the control repository's Lead ledger keeps that from filing it
twice). The lanes must not reach the lead's port: the lab's network policy
keeps them out, as for the readers' port. Every decision is one log line,
never a body.

Plane (docs/plane.md). A business's work items in its Plane can be handed
to its agents ("ghosts"). The Plane API token is a file the lab's secret
store fills (`<plane dir>/<business>/plane_token`), never at GitHub and
never on a model's machine; the tick asks the broker, by the same identity
token and claims as for the feed and the lead's routes (one use per token
across all of them), for two things and no more: the ready items of named
projects of the business's one configured workspace (`/v1/plane/items`),
and short comments, links and state changes on its items
(`/v1/plane/updates`). The token goes to Plane in a header, to the address
in the Plane configuration (BROKER_PLANE_CONFIG, a file of its own, so a
broker from before Plane ignores it) and nowhere else. A business the Plane
configuration does not name has no Plane: 404.

Creating items (docs/tickets.md, "Creating items"; docs/security.md,
"Creating tracker items"). The tick, by the same identity token and claims,
and nothing else, may ask for new items in its business's Plane or Linear
(`/v1/plane/create`, `/v1/linear/create`, `parse_create_request`): at most
MAX_CREATE_ITEMS per request and MAX_CREATES_PER_DAY created per business in
any 24 hours (`CreateBudget`; the parts of an item the lead split, keyed
`parts/...`, on MAX_PART_CREATES_PER_DAY of their own), each keyed (Plane's `external_id`, a Linear
id derived from the key) so that a key sent again is the item it made,
labels only `agent-filed` and the meeting and board shapes, the assignee a
workspace member found by display name, the text escaped into the tracker's
markup by the broker.

Media (docs/media.md). A ghost's shell records demos and narrates them in
the lab's voice, and its files go to company storage; the shell holds no
credential of the lab and reaches neither the voice service nor the
storage. When a model's job redeems a ticket whose purpose the media
configuration (BROKER_MEDIA_CONFIG, a file of its own) lists for its
business, the answer carries a **media grant** beside the token: 256
random bits, kept as a hash, for that run attempt only, good for
`grant_seconds`. The grant opens its routes on a fifth listener, with its
own limits (large bodies, slow work), and nothing else:

    GET  /v1/media/grant            what the grant allows
    POST /v1/media/tts              {"text", "voice": a configured name} -> audio/wav
    POST /v1/media/stt              a WAV -> {"text", "seconds"} (Whisper)
    POST /v1/media/image            {"prompt", "size"?, "seed"?} -> 202 {"job"}: a
                                    picture made on the lab's own painter
                                    (ComfyUI), for a business with `paint`
    GET  /v1/media/image/<job>      202 while it is made, then the PNG
    PUT  /v1/media/objects/<name>   a file, stored at <bucket>/<business>/
                                    <run>-<attempt>/<name> in the lab's
                                    object storage, with the business's own
                                    writer key (`<media dir>/<business>/
                                    s3_access_key`, `s3_secret_key`, read on
                                    every request)

Voices are names in the configuration (VECTOR's, a ghost's assigned
voice), each a designed voice the voice service already holds; the broker
never takes reference audio, so no one's likeness can be cloned through
it. A grant stores at most MAX_MEDIA_OBJECTS files and MAX_MEDIA_GRANT_BYTES
in all, MAX_MEDIA_OBJECT_BYTES each. Without the configuration file the
listener refuses everything (403), as before media existed.

The egress grant (egress.py; docs/security.md, "The egress grant"). When a
redeemed ticket's purpose is one the egress configuration (BROKER_EGRESS_CONFIG)
lists for its business, the answer carries an egress grant, bound to the run
and to the repository and issue the trusted ticket job named. The lane's
egress proxy resolves it on a sixth listener (BROKER_EGRESS_PORT), with its
business's proxy token, to the run, its repository and the run's read-only
GitHub token, which the broker mints with the business's egress App.

The session grant (docs/media.md, "The session grant"). The same pattern
again, on the same listener: when a ticket's purpose is listed under
`sessions.purposes` in the configuration for its business, and the trusted
ticket job named the run's session anchor in its ticket request (taken from
the run's inputs; nothing from the shell decides the session), the redeem
answer carries a **session grant**: 256 random bits, kept as a hash, bound
to the business, the run attempt and that anchor. It opens six routes:

    GET  /v1/session/grant          what the grant allows
    POST /v1/session/report         {"key", "text", "refs"} -> ghost.report
    POST /v1/session/ticket         a desk's grant only: {"key": "1".."3", "ticket"} for the tick, now (desktickets.py)
    GET  /v1/session/tickets        a desk's grant only: where its tickets stand
    POST /v1/session/ask            the request's fields, "key", "expires_in"
                                    -> request.opened -> {request_id, short_id}
    GET  /v1/session/inbox?after=&wait=   the store's /v1/ghost/inbox (the
                                    answers, and since slice 2b its notes)
    POST /v1/session/send           {"to": "GS-n|ses_…", "key", "kind", "text",
                                    "reply_to", "refs", "expires_in"}: a note
                                    to another session of the business
                                    (the store's /v1/ghost/send)
    POST /v1/session/notes/{id}/delivered   the run's hook put a note into a
                                    turn (the store's /v1/ghost/notes/…)
    POST /v1/session/notes/{id}/read  the model took a step with that note
    POST /v1/session/notes/{id}/reply {"text", "changes", "conflicts"}: the
                                    ghost answers a note (or acknowledges a steer)
    GET  /v1/session/orders?wait=   an owner's orders for the run (stop, pause,
                                    resume), and POST /v1/session/orders/{id}/done
                                    {"line"}: what the run did with one
    POST /v1/session/transcript     {"lines": [...]}: the run's live transcript,
                                    for a business `sessions.transcript` lists
                                    (the store's /v1/ghost/transcript)
    POST /v1/session/quiet          {"quiet_seconds", "step", "phase"}: the run's
                                    engine printed nothing for a while (its quiet
                                    watch); kept on the grant for observe's
                                    `quiet_runs` (docs/shift-doctor.md)
    GET  /v1/session/wheel/in?epoch=&after=&wait=, POST /v1/session/wheel/out
                                    and POST /v1/session/wheel/state: the wheel,
                                    an owner at the run's terminal, for a
                                    business `sessions.wheel` lists (the store's
                                    /v1/ghost/wheel/...; docs/sessions.md)

The broker writes to the session store's writers' port as its `ghost`
writer, with that writer's own token (`sessions.ghost_token_file`, never the
relay's), the grant's business in `Session-Tenant` and its anchor in
`Session-Anchor`. At most MAX_SESSION_ASKS asks and MAX_SESSION_REPORTS
reports per grant. The first event built for a key is kept and sent again,
unchanged, when the ghost retries with the same body. A store that does not
answer, or answers 503, is a 503; a refusal is a 4xx with the store's word.
The store, not the broker, holds reserved requests to the owner.

A business's Google Workspace (google_desk.py; docs/google.md). With
BROKER_GOOGLE_CONFIG, the broker holds each business's Google sign-in (the
app's client id and secret, and a founder's refresh token, files under
BROKER_GOOGLE_DIR/<business>/) and is the only thing that calls Google. A
schedule's observe job reads through `POST /v1/google/read` (its identity
token: the calendar, named files, a call's Meet notes); a session grant of
that business reads and acts through `POST /v1/session/google` on the grant
listener, each act keyed and recorded on the grant's session with its link
and Google's revision id. Customer data the business marks is never
answered as content; anything that reaches people outside the business's
own domains waits for the founders' `outside` switch.

Linear (docs/linear.md; linear.py). The same two routes for a business
whose work is in Linear, under /v1/linear/, with the same identity token,
the same checks and the same request shapes: the API key is a file
(`<linear dir>/<business>/`: the OAuth app's `client_id` and
`client_secret`, preferred, else a personal `linear_token`), the address and
the workspace are in BROKER_LINEAR_CONFIG, and a business that file does not
name has no Linear: 404. The start line says per business which credential
it would use (`linear_credentials`: app, key or none), never a value.

The session store's relay (docs/sessions.md). The tick turns the ledgers
and the feed it reads into events for the lab's session store. The tick's
runner reaches the lab through this broker only, so it posts them here, on
the main port, with its identity token and exactly the claims a feed needs
(one use per token across the feed, the lead's routes, Plane's, Linear's
and this):

    POST /v1/sessions/events    {"schema": 1, "events": [...]}, at most
                                MAX_SESSIONS_BYTES, at most MAX_SESSIONS_EVENTS
                                events, strict JSON
    POST /v1/sessions/ledger    {"schema": 1, "ledger": "runs", "lines": [...],
                                "check": {...}}: the engine's ledgers' lines
                                to keep (docs/sessions.md, "The ledgers in the
                                store"), relayed with the writer (the token's
                                workflow file and run) stamped by the broker
    POST /v1/sessions/ledger/read
                                {"schema": 1, "ledger", "months", "after",
                                "limit", "keys_only"}: those lines read back
    POST /v1/sessions/held      {"adapter": "gh-ledger", "keys": [...]}, at most
                                MAX_HELD_KEYS ledger keys: which the store holds
                                already, so the tick sends only new lines; or
                                {"adapter": "wakes", "keys": ["wakes/tick/<run
                                id>", ...]}: which tick markers it holds, the
                                session store's run's cursor

Since the session step left the tick (sessions-tick.yml, docs/sessions.md
"The session store's run"), its job's identity token is taken for these
routes, and the session step's others (SESSIONS_ROUTES), and for nothing
else: `authorise_sessions`, its workflow file at the default branch, the
schedule or a dispatch, the lab's runners, no environment.

The broker checks the token, takes the business from it, and forwards the
body unchanged to the store's writers' port (BROKER_SESSIONS_URL) with its
own writer token (a file, BROKER_SESSIONS_TOKEN_FILE, read on every
request) and the verified business in `Session-Tenant`: the store takes the
tenant from there and from nothing in the body. It returns the store's
receipts and keeps nothing: no event, no receipt, nothing about them but
one log line of counts. Without BROKER_SESSIONS_URL the route is 404; when
the store or the writer token cannot be had, 503, and the tick only warns
(the next tick derives the same events and fills the gap).

The same token, the same relay, for comments that steer (docs/sessions.md):

    POST /v1/sessions/steers    {"steers": [{key, anchor, author, text}]}:
                                an allowed actor's comments on tickets, to
                                the store's /v1/steers, each a steer to the
                                ticket's work from that person

The lab's numbers (docs/shift-doctor.md). The shift doctor, a scheduled
job, needs a few numbers only the lab has: its CI nodes' CPU and memory,
its runner pods' peaks, Argo CD's view of its applications. A lane must
never reach Prometheus or the Kubernetes API, and holds no cluster
credential, so the broker answers for it:

    POST /v1/observe    {"schema": 1}, with the identity token of the
                        `observe` job of schedule.yml
                        -> {"schema": 1, "taken_at", "results": {name:
                           {"status": "ok", "series": [{"labels", "value"}]}
                           | {"status": "error", "reason"}},
                           "credentials": {"schema": 1, "items": [...]}}

The token is checked like a feed's (signature, issuer, audience, times,
the repository's and owner's ids, the default branch, the lab lane), but
for schedule.yml and the environment `agents`, and a dispatch: the job of
a schedule run that holds no GitHub token and runs no model. Its token
works once (in the feeds' memory of used tokens). The business must be
listed in the observe configuration (BROKER_OBSERVE_CONFIG, a file of its
own). The caller chooses nothing: the broker runs every query that
configuration names, each an instant query against the configured
Prometheus, and returns numbers with their labels, capped (series per
query, labels per series, characters per label). At most one answer per
business every OBSERVE_MIN_INTERVAL_SECONDS. Without the configuration the
route is 404.

The answer also carries that business's credential state (credentials.py;
docs/shift-doctor.md, "Credentials, from the broker"): for each Claude
token, its Plane key and its Linear credential, the kind, when it was last
used and answered, when one was last refused and why, and when it expires
where that is known (an OAuth answer, or the operator's metadata file beside
the token). Never a value. The start line lists the same per business, with
each expiry or `unknown`.

A tracker snapshot (docs/schedules.md, `tracker-read`). The same observe
job of a `tracker-read` schedule, by the same identity and checks (each
token once, across these routes and /v1/observe), and no other job, may ask
for a read-only view of its business's Plane or Linear: the open items of
named projects (or teams), newest change first, at most
MAX_SNAPSHOT_ITEMS, each with its reference, address, title, state,
assignees' and labels' names, update time and the first
MAX_SNAPSHOT_TEXT_CHARS of its text; for Linear, also the newest documents
of a named project. Nothing is written. The tick's identity is not this
one.

Standard library plus `cryptography` (the RSA signature check).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import concurrent.futures
import json
import math
import os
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
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from admin import AdminConfigError, AdminDesk, AdminError, parse_admin_config  # noqa: E402  (beside this file)
import admin as admin_module  # noqa: E402  (its limits, for the read request's checks)
from acts import MAX_ITEMS as MAX_ACT_ITEMS, ActDesk, SpendLedger  # noqa: E402  (beside this file)
from credentials import CLAUDE_TOKEN_DAYS, CredentialBook, account_numbers, describe, read_moment
from holds import Holds, HoldsError, HoldsPort, Hold, Puller as HoldsPuller, account_key, parse_peers as parse_hold_peers, parse_reports as parse_hold_reports  # noqa: E402,E501
from holds import refusal as hold_refusal, stamp as hold_stamp, HOLD_MARGIN_SECONDS  # noqa: E402  (beside this file)
from linear import LinearDesk, LinearError, parse_linear_config
from egress import EGRESS_LIMITS, EgressConfigError, EgressDesk, EgressPort, parse_egress_config
import cache as cache_module  # noqa: E402  (beside this file: the sandbox caches' store)
import labpins as labpins_module  # noqa: E402  (beside this file: the lab's pin bot's tokens)
from cache import CacheConfigError, CacheDesk, parse_cache_config  # noqa: E402
from google_desk import READS as GOOGLE_READS, SIGN_IN_REASONS as GOOGLE_SIGN_IN_REASONS, GoogleConfigError, GoogleDesk, GoogleError, Refusal as GoogleRefusal  # noqa: E501
from google_desk import book_name as google_book_name, parse_accounts as parse_google_accounts, parse_google_config  # noqa: E402
from mail_ledger import MailLedger, check_why as check_mail_why  # noqa: E402  (beside this file: the keeper's record in the store, and Undo)
from mail_desk import ACTS as MAIL_ACTS, REVERSIBLE as MAIL_REVERSIBLE, READS as MAIL_READS, WAIT_MAX_SECONDS as MAIL_WAIT_MAX_SECONDS, MailDesk  # noqa: E402  (beside this file)
from bell import StoreBell
import gcp  # noqa: E402  (beside this file; docs/gcp.md)
from relay import EventsConfigError, RelayFollower, Router as EventRouter, parse_events_config
from eventtickets import EventTickets, parse_results as parse_event_results  # noqa: E402  (beside this file)
from notify import NotifyConfigError, NotifySink, parse_config as parse_notify_config
from webhook import WEBHOOK_LIMITS, Wakes, WebhookPort
from desktickets import DeskTickets, parse_results as parse_desk_results, parse_ticket as parse_desk_ticket  # noqa: E402  (beside this file)
import callitems  # noqa: E402  (beside this file)
import egress as egress_mod  # noqa: E402  (beside this file: the egress App's grant and redirect guard, for the lead's basis)
import secretpaths  # noqa: E402  (beside this file: paths never read)
import consult as consult_mod  # noqa: E402  (beside this file: a writer's one question to another mind)
import tracesread  # noqa: E402  (beside this file: a business's model usage from the lab's trace store)
from state import StateFile
from connections import ConnectionsConfigError, Reporter as ConnectionsReporter, parse_connections_config
from documents_reporter import Reporter as DocumentsReporter  # beside this file: every company document in one index

# Fixed on purpose: not configuration. Tests pass their own key source.
ISSUER = "https://token.actions.githubusercontent.com"
JWKS_URL = ISSUER + "/.well-known/jwks"
ALLOWED_EVENTS = ("workflow_dispatch",)
RUNNER_ENVIRONMENT = "self-hosted"
ENVIRONMENT_RE = re.compile(r"agent-account-([1-9][0-9]?)")
ACCOUNT_FILE_PREFIX = "claude_"
# A scheduled job that runs on the lab's own models (`model: local`,
# example-org/control docs/schedules.md) asks for a ticket of this purpose.
# Its redeem answers with the business's model-gateway key, not a Claude
# token: the file GATEWAY_KEY_FILE beside the account files (the field
# gateway_key of the business's accounts entry). No account is used.
# `author-gpt`: a ghost's coding run on GPT (Codex) through the lab's gateway
# (agents docs/how-it-works.md, "Which model writes"): the business's
# gateway key, never a person's sign-in and never a Claude account.
# `author-local`: a ghost's coding run on the lab's own model (OpenCode, the
# `lab` family; agents opencode-trial): the same gateway key.
GATEWAY_PURPOSES = ("schedule-local", "author-gpt", "author-local")
GATEWAY_KEY_FILE = "gateway_key"
# `review-gate`: the review's gate (agents work.yml and review.yml, docs/
# security.md "The gate's key"), so no model key is kept in GitHub. It
# redeems to the business's REVIEW key, the file REVIEW_KEY_FILE beside the
# account files (the field review_key of its accounts entry): a key allowed
# every model the review asks (pre-filter, gate, its fallbacks, the design
# judge), never the schedules' gateway key. Answered as `gateway_key`, the
# name the review's client reads a gateway key by. An entry without it is
# refused with `no_review_key`, said in the answer.
REVIEW_PURPOSES = ("review-gate",)
REVIEW_KEY_FILE = "review_key"
# A scheduled job's feed credentials (docs/schedules.md, "Feeds"): the
# business's Reddit app, two fields of its accounts entry, handed with a
# schedule's ticket so the job's feed reader (code, before any model runs)
# can use Reddit's official API. Never to a work or review run.
FEED_PURPOSES = ("schedule", "schedule-local")
REDDIT_FILES = ("reddit_client_id", "reddit_client_secret")
# The status feed's mirror. The one workflow file whose job may leave a feed
# here, what may have started it, and the environment that job is in. Fixed,
# like the rest: every business runs a copy of the same workflows.
FEED_WORKFLOW = ".github/workflows/tick.yml"
FEED_EVENTS = ("schedule", "workflow_dispatch")
FEED_ENVIRONMENT = "agents"
# The session store's run (docs/sessions.md, "The session store's run"): the
# tick's session step in a workflow of its own, so the tick never waits for
# it. Its job may use the session step's routes, the six SESSIONS_ROUTES
# (and the held question for the tick markers it keeps as its cursor), and
# nothing else: no feed, no lead, no tracker item, no ticket. It is in no
# environment (it holds no App key and no secret).
SESSIONS_WORKFLOW = ".github/workflows/sessions-tick.yml"
SESSIONS_EVENTS = ("schedule", "workflow_dispatch")
SESSIONS_ROUTES = ("/v1/sessions/events", "/v1/sessions/held", "/v1/sessions/steers", "/v1/sessions/job-posts", "/v1/sessions/diffs", "/v1/sessions/work-posts",
                   "/v1/sessions/edges", "/v1/sessions/links", "/v1/plane/index", "/v1/linear/index", "/v1/google/calendar",
                   "/v1/sessions/ledger", "/v1/sessions/ledger/read", "/v1/sessions/runs", "/v1/sessions/runs/read")
# The held question's adapters: the ledgers' lines (immutable comment ids),
# and the tick markers (`wakes/tick/<run id>`), the session store's run's cursor.
HELD_ADAPTERS = {"gh-ledger": re.compile(r"[0-9]{1,12}/[0-9]{1,20}(/[a-z0-9_-]{1,40}){0,2}"), "wakes": re.compile(r"wakes/tick/[1-9][0-9]{0,19}"),
                 # A pull request's opening: the tick computes its diff only for one the store does not hold yet.
                 "gh-pr": re.compile(r"pr/[0-9]{1,20}/[0-9]{1,9}/opened")}
# The heartbeat asks whether Plane rang the bell (webhook.py): its job, of
# the business's control repository, on the default branch.
WAKE_WORKFLOW = ".github/workflows/heartbeat.yml"
WAKE_EVENTS = ("schedule", "workflow_dispatch")
# How long the heartbeat's question may wait for a ring (`{"wait": n}`).
WAKE_WAIT_MAX_SECONDS = 240
# The lab's numbers: the one workflow file and environment whose job may ask.
OBSERVE_WORKFLOW = ".github/workflows/schedule.yml"
# The sandbox caches' publish step (cache.py; docs/caches.md): its job's own
# identity token, environment `agents`, like the observe job's.
CACHE_WORKFLOW = ".github/workflows/cache.yml"
OBSERVE_ENVIRONMENT = "agents"
# VECTOR's desk (example-org/control docs/desk.md): its prepare job reads the
# call records through the `meeting` route, as a meeting job's observe job
# does; and its model job's media grant may read back what earlier calls
# stored, under its own business's prefix only.
DESK_WORKFLOW = ".github/workflows/desk.yml"
DESK_PURPOSE = "desk"
# The page routes a ghost at work may use through its session grant (docs/pages.md, "Ghosts and pages").
GHOST_PAGE_ROUTES = ("pages", "page_get", "page_live", "page_shown", "page_comments", "page_comment", "page")
OBSERVE_MIN_INTERVAL_SECONDS = 60
OBSERVE_QUERY_SECONDS = 20.0
OBSERVE_TOTAL_SECONDS = 90.0
MAX_OBSERVE_QUERIES = 40
MAX_OBSERVE_QUERY_CHARS = 2000
MAX_OBSERVE_SERIES = 300
MAX_OBSERVE_LABELS = 8
MAX_OBSERVE_LABEL_CHARS = 200
MAX_OBSERVE_ANSWER_BYTES = 4 * 1024 * 1024
_OBSERVE_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")
_LABEL_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
# The feed document's own `schema`, and the schema of the envelope readers get.
FEED_SCHEMA = 1
MIRROR_SCHEMA = 1

# Sizes and times. A GitHub Actions identity token is about 2 KB.
MAX_TOKEN_CHARS = 8192
MAX_HEADER_BYTES = 16384
MAX_HEADER_LINES = 50
MAX_BODY_BYTES = 1024
# A feed: the tick's whole document (feed.FILE_FEED_BYTES), not the Status
# issue's cut copy, which holds at most 65536 characters. 256 KiB until
# 3 Dec 2026, when one tick's feed was 248,720 bytes and the lead's queues
# had to widen again (the related change). /healthz says it (`feed_max_bytes`), and
# the tick's mirror step cuts its copy to what a broker says, so a feed is
# never refused for its size by a broker older than the tick. The main
# listener already takes 4 MiB on the ledger route (MAX_LEDGER_BYTES), so
# what its connections may hold at once does not grow.
MAX_FEED_BYTES = 1048576
# How deep a feed's objects and lists may nest. A real one is three or four
# deep. Checked on the bytes, before anything is parsed: how deep a JSON
# parser can go depends on the interpreter and on the stack it was given,
# and what this broker accepts must not.
MAX_FEED_DEPTH = 16
# One feed per business in this many seconds. A tick leaves one, and ticks
# are minutes apart; more often than this is not a tick.
FEED_MIN_INTERVAL_SECONDS = 30
# A whole request has REQUEST_SECONDS; a connection that sends nothing for
# IDLE_SECONDS is dropped sooner.
REQUEST_SECONDS = 10.0
IDLE_SECONDS = 3.0
RESPONSE_SECONDS = 5.0
# Connections at once: this many in all, and of those only a few from one
# address, so that one caller that opens many (and says nothing) holds a few
# slots for a few seconds and everybody else is still answered. A job needs
# one request.
MAX_CONNECTIONS = 64
MAX_PER_SOURCE = 4
# The health listener (the kubelet's probes): its own port and its own
# limits, outside the callers' caps. A full main listener must never look
# like a dead pod: a restart forgets every ticket.
HEALTH_LIMITS = {"request_seconds": 2.0, "idle_seconds": 2.0, "max_connections": 32, "max_per_source": 32}
# The readers' listener (the status feed's mirror): its own port and its own
# limits too. A screen that polls, or one that misbehaves, takes nothing
# from the jobs on the main listener.
READER_LIMITS = {"request_seconds": 5.0, "idle_seconds": 3.0, "max_connections": 32, "max_per_source": 8}
# The lead's port. A start request is a few kilobytes: its brief is at most
# MAX_LEAD_BODY_CHARS characters, which as JSON escapes is at most six bytes
# each.
LEAD_LIMITS = {"request_seconds": 5.0, "idle_seconds": 3.0, "max_connections": 16, "max_per_source": 4}
LEAD_TOKEN_FILE = "lead_token"
MAX_LEAD_REQUEST_BYTES = 65536
# A reply draft is at most 4,000 characters (mail_desk.py MAX_DRAFT_CHARS), six bytes each as JSON escapes, and its ids.
MAX_MAIL_ACT_BYTES = 32768
MAX_LEAD_RESULTS_BYTES = 16384
# The tick's limit reports for the holds (holds.py): at most 99 short entries.
MAX_HOLDS_REPORT_BYTES = 16384
MAX_LEAD_DEPTH = 4
MAX_LEAD_PENDING = 50
MAX_LEAD_SERVED = 10
# What the tick is served at most in one answer: it reads a mebibyte
# (scripts/lead_tick.py MAX_PENDING_BYTES). The batch also fits the planner's
# MAX_LEAD_REQUESTS budget; rotating past requests it cannot examine starves them.
MAX_LEAD_SERVED_BYTES = 900 * 1024
MAX_LEAD_RESULTS = 40
MAX_LEAD_RESULTS_KEPT = 500
LEAD_PENDING_SECONDS = 86400
# A lead not heard from this long is away: a ghost's question does not wait
# for it (docs/how-it-works.md, "Questions wait"), as the size check does
# not (scripts/agentlib/sizeplan.py LEAD_AWAY_MINUTES).
LEAD_AWAY_SECONDS = 15 * 60
LEAD_SEEN_SECONDS = 7 * 86400
MAX_LEAD_SEEN = 5000
MAX_LEAD_TITLE_CHARS, MIN_LEAD_TITLE_CHARS = 120, 8
MAX_LEAD_BODY_CHARS = 8000
MAX_LEAD_QUOTE_CHARS = 500
MAX_LEAD_PATHS = 20
MAX_LEAD_SIZE = 100000
LEAD_OUTCOMES = ("start", "propose", "never", "filed")
# A request to file an item in the company's tracker (docs/lead.md,
# "Tickets"): kind `ticket`, with `target: tracker` and an `assignee` (a
# name the owner said, or ""), and no repository, paths or brief of a
# start; the tick files it (P1.4's create route) and answers `filed` with
# the item's reference.
LEAD_TICKET_KIND = "ticket"
# The lead's decision on a routine proposal (docs/lead.md, "Triage"), by the
# proposal's key: decided again by the tick, never a start.
LEAD_TRIAGE_KIND = "triage"
# A lane that takes a proposal out of the owner's intake (docs/lead.md, "A lane
# checked again"), and what the intake copy's key becomes while it is moved.
MOVE_LANES = ("queued", "for:lead", "for:coordinator")
INTAKE_COPY = "~intake"
MOVED_LABEL = "moved"                # an intake copy kept after its proposal moved
MAX_MOVED_LISTED = 10                # moves of the last two days in one items document
_LEAD_TRIAGE_KEY_RE = re.compile(r"(?:ghost|schedule)/[A-Za-z0-9._/-]{1,200}")
# The lead's reading of a ticket's size (docs/how-it-works.md, "The size
# check"), by the check's key: its verdict, and its answer as the body. The
# tick decides by code; never a start.
LEAD_SIZE_KIND = "size"
LEAD_WORDS_KIND = "words"         # the lead's "Done when" line for a tracker item (docs/lead.md, "Grooming the backlog")
_LEAD_WORDS_KEY_RE = re.compile(r"plane/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# The lead's parts of a tracker item that names several repositories (docs/lead.md,
# "Grooming the backlog"): which item (its key, as `words`), and the parts as
# JSON in the body, one a repository (`_lead_parts`). The tick checks them
# against the item by code (its own repositories, every one covered) before
# any part is filed.
LEAD_PARTS_KIND = "parts"
MIN_LEAD_PARTS, MAX_LEAD_PARTS = 2, 8
MAX_LEAD_PART_TITLE_CHARS, MAX_LEAD_PART_WHAT_CHARS = 200, 2000
LEAD_KEEP_KIND = "keep"           # the card keeper's reading of an owner's card (docs/lead.md, "Keeping the cards true")
_LEAD_KEEP_KEY_RE = re.compile(r"keep/(?:[A-Za-z0-9._-]{1,100}#[0-9]{1,9}|[A-Z0-9]{1,12}-[0-9]{1,9})/[0-9]{8}T[0-9]{2}")
_LEAD_KEEP_EVIDENCE_RE = re.compile(r"(?:[A-Za-z0-9._-]{1,100}#[0-9]{1,9})?")
LEAD_UNSTICK_KIND = "unstick"     # the lead's move on a stopped ticket (docs/lead.md, "Moving stopped work on")
_LEAD_UNSTICK_KEY_RE = re.compile(r"unstick/[A-Za-z0-9._-]{1,100}#[0-9]{1,9}/[0-9]{8}T[0-9]{2}")
LEAD_UNSTICK_MOVES = ("rule", "narrow", "writer", "drop", "open")
_LEAD_SIZE_KEY_RE = re.compile(r"(?:size|narrow|large)/[A-Za-z0-9._-]{1,100}/[0-9]{1,9}/[0-9]{8}T[0-9]{6}Z")
LEAD_SIZE_VERDICTS = ("whole", "split", "duplicate", "cannot", "unknown")
_LEAD_ASSIGNEE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
_TRACKER_REF_RE = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
# A start request that follows an answer to a request in the session store
# (docs/lead.md, "Answers to requests") carries one of these provenances,
# and with it the store's signed resolution and its signature; no other
# request carries either. Only an answer that chose an option or an
# alternative is ever a start request.
LEAD_ANSWER_PROVENANCES = {"request_answer_owner": "owner", "request_answer_member": "member"}
LEAD_ANSWER_KINDS = ("choose", "alternative")
LEAD_ANSWER_VIAS = ("phone", "watch", "desktop", "tui", "cli")
# Plane (docs/plane.md): the tick's two routes on the main port, and what
# the broker sends to and takes from a business's Plane.
MAX_SESSIONS_BYTES = 512 * 1024
# The engine's ledgers in the store (docs/sessions.md, "The ledgers in the store"; the related change):
# the lines the session store's run copies there, and a read of them back. The store's
# own figures (sessions.py MAX_LEDGER_BODY_BYTES, LEDGERS); the writer is stamped here.
MAX_LEDGER_BYTES = 4 * 1024 * 1024
MAX_LEDGER_READ_BYTES = 1024
# Any ledger by its name (the store's migration 074 holds the same pattern).
LEDGER_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
# The control repository's completed runs, kept once: a batch to keep, a read back (sessions.py MAX_RUNS_BODY_BYTES).
MAX_RUNS_BYTES = 4 * 1024 * 1024
MAX_RUNS_READ_BYTES = 64 * 1024
_LEDGER_WORKFLOW_RE = re.compile(r"[^@]*/\.github/workflows/([a-z-]{1,40}\.yml)@refs/heads/[^@]{1,200}")
# The tick's question of which ledger lines the store holds (/v1/sessions/held).
MAX_HELD_KEYS = 2000
MAX_HELD_BYTES = MAX_HELD_KEYS * 120 + 1024
# The tick's question of whether an admin read's answer changed (/v1/admin/fingerprint;
# docs/schedules.md, "Starting on an event"): at most this many reads, each read
# again at most every FINGERPRINT_SECONDS whatever the tick asks.
MAX_FINGERPRINT_BYTES = 4096
FINGERPRINT_SECONDS = 600
# The lead's counts read (LeadPort.admin_read; decision 20261203-000916): a
# read's answer is kept this long and served again, whoever asks; a failed
# read only a minute, so a founder's next question tries again. At most this
# many reads a question.
LEAD_ADMIN_SECONDS, LEAD_ADMIN_FAILED_SECONDS, MAX_LEAD_ADMIN_READS = 600, 60, 4
# Who may be answered from it: a founder's own turn in their private chat with
# VECTOR, as the messenger bridge says. Never a channel, a direction, a guest
# or a member.
LEAD_ADMIN_PROVENANCE = "owner_verified"
# An owners-only job's digest (/v1/schedule/digest; docs/schedules.md,
# "Owners only"): its text at most this many characters, the request at most
# the larger size (JSON escapes).
MAX_SCHEDULE_DIGEST_CHARS = 65536
MAX_SCHEDULE_DIGEST_BYTES = 6 * MAX_SCHEDULE_DIGEST_CHARS + 4096
_SCHEDULE_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,48}")
# A scheduled job's window of the owners' feedback (POST /v1/schedule/feedback):
# the request's size, the window, and what the store's answer may hold.
MAX_SCHEDULE_FEEDBACK_BYTES = 512
MAX_FEEDBACK_DAYS = 30
MAX_FEEDBACK_TARGETS, MAX_FEEDBACK_TARGET_COMMENTS, MAX_FEEDBACK_COMMENTS, MAX_FEEDBACK_COMMENT_CHARS = 100, 5, 200, 500
# Messages between ghosts the tick hands the session store (sessions_notes).
MAX_NOTES = 10
# Comments that steer (docs/sessions.md): an allowed actor's comments on
# tickets ghosts work, from the tick, at most this many a call.
MAX_STEERS = 20
MAX_STEERS_BYTES = 64 * 1024
# The tick's lines in a company's jobs channel, one batch a tick (docs/sessions.md, "The jobs channel").
MAX_JOB_POSTS_BYTES = 160 * 1024
# A tick's diffs of code-carrying steps (docs/sessions.md, "A step's diff"): the store's own
# figure (sessions.py MAX_DIFFS_BODY_BYTES), relayed as it came.
MAX_DIFFS_BYTES = 4 * 1024 * 1024
# The ghosts' work in the line channels, one batch a tick (docs/sessions.md, "Work in the channels"),
# and the cards' edges (docs/sessions.md, "Card edges"): what the store's own routes take.
MAX_WORK_POSTS_BYTES = 512 * 1024
MAX_EDGES_BYTES = 512 * 1024
# The tick's links in the company's graph (docs/sessions.md, "Links"): the store takes up to 100 a call.
MAX_LINKS_BYTES = 64 * 1024
MAX_STEER_TEXT_CHARS = 2000
_STEER_KEY_RE = re.compile(r"gh/[1-9][0-9]{0,18}/[1-9][0-9]{0,18}/[0-9a-f]{12}")
_LOGIN_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
MAX_NOTES_BYTES = 32 * 1024
MAX_NOTE_TEXT_CHARS = 600
MAX_SESSIONS_EVENTS = 200
MAX_SESSIONS_DEPTH = 8
MAX_SESSIONS_ANSWER_BYTES = 1024 * 1024
SESSIONS_SECONDS = 30.0
PLANE_TOKEN_FILE = "plane_token"
SNAPSHOT_KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9/._:-]{0,199}")   # a system key in a snapshot (lead/, ghost/, schedule/, ...)
PLANE_UNLANDABLE_SECONDS = 7 * 24 * 3600   # an update by key that cannot land is dropped for this long after it was reported
MAX_PLANE_UNLANDABLE = 50
PLANE_KEY_SCAN_PAGES = 10          # an update by key without an external id: work items read for its footer (100 a page)
PLANE_SOURCE = "ghosts"            # every comment's `external_source`
PLANE_GROUPS = ("backlog", "unstarted", "started", "completed", "cancelled")
MAX_PLANE_PROJECTS = 10
# Ready items in one answer, all projects together (25 until 2026-12-02: 143
# were ready and 118 waited "for a later tick" that never came; every ready
# item is listed each tick now, an unchanged one from the broker's memory).
MAX_PLANE_ITEMS = 200
MAX_PLANE_NAME_CHARS = 255         # Plane's own limit for a work item's name
MAX_PLANE_HTML_CHARS = 40000       # a description longer than this is cut and marked
MAX_PLANE_ITEMS_REQUEST_BYTES = 8192
MAX_PLANE_ACCOUNTS = 64            # ghost accounts the tick may name (business.yml tickets.plane.ghosts)
MAX_PLANE_ASSIGNEES = 10           # an item's assignees in an answer
MAX_PLANE_ASSIGNED_PROBES = 25     # items assigned to a ghost (no label) whose activity is read in one answer
# Open items listed in a project's `backlog` (the lead's grooming). Every one,
# in practice: at 400 (oldest first) the newest ~400 of BROMI's ~800 open items
# were never looked at, so none was promoted, closed as done or put in review
# (2 Dec 2026). A row is small; the work-item list reads 2500.
MAX_PLANE_BACKLOG = 1500
# ... whose text and writers are read in one answer, all projects together:
# two calls to Plane each (the item, its activity log), so 600 of the 6000 a
# minute the lab's Plane allows one API key (helm/plane api_key_rate_limit;
# 600 and 60 texts until 2 Dec 2026, when 170-240 went unread every tick).
# With the texts kept between ticks (MAX_PLANE_KEPT_TEXTS) a backlog of 650
# is read in about two ticks. Stopped early when the request's deadline
# comes near (PLANE_BACKLOG_TEXT_MARGIN_SECONDS).
MAX_PLANE_BACKLOG_TEXTS = 300
# The backlog texts the broker keeps between ticks (an unchanged item is not
# read again): every open item of every project, with room.
MAX_PLANE_KEPT_TEXTS = 5000
PLANE_BACKLOG_TEXT_MARGIN_SECONDS = 15.0
# Texts read at once (the item and its log, then its blockers): one
# request's 60 seconds read about 110 texts one at a time (2 Dec 2026, the
# first tick after the roll to 300: 111 read, 178 left), so they are read in
# waves of this many, the deadline's margin and the budgets checked before
# each wave. The broker already answers requests on threads; its book locks.
PLANE_TEXT_WORKERS = 6
# ... and of the items on the coordinator's lane (`for:coordinator`), in turn
# like the others: their `waits-on:` lines, an "Also settles" claim and a
# proposal the lead takes back are read from their text (docs/lead.md, "What
# a ticket waits on"). 100 more texts, 200 more calls a tick (40 until 2 Dec
# 2026, when the lane held 100).
MAX_PLANE_LANE_TEXTS = 100
PLANE_LANE_LABEL = "for:coordinator"
MAX_PLANE_STALE_PROBES = 25        # ... in progress and quiet, whose comments are read for the lead's ask
PLANE_STALE_SECONDS = 86400        # quiet this long before its comments are read (policy's stale_days is at least 1)
MAX_PLANE_INTAKE = 100             # pending intake items' names per project in an answer
MAX_PLANE_KEEP_CARDS = 60          # the owner's open items and intake proposals listed per project for the card keeper
MAX_PLANE_KEEP_TEXTS = 8           # ... whose text is read in one answer, all projects together (the rest from `offset` on, next time)
MAX_PLANE_KEEP_CLOSED = 200        # items finished or cancelled in the last KEEP_CLOSED_DAYS, per project
MAX_PLANE_PARTS_CLOSED = 200       # the lead's parts finished or cancelled, per project (`parts_closed`), newest first
KEEP_CLOSED_DAYS = 30
OTHER_LANES = ("for:lead", "for:coordinator", "queued", "moved")   # an item in another lane is not the owner's card
SHARED_GHOST = "ghosts"            # the shared any-ghost account's key
MAX_PLANE_UPDATES = 20
MAX_PLANE_UPDATES_BYTES = 131072
MAX_PLANE_TEXT_CHARS = 4000
MAX_PLANE_LINKS = 3
MAX_PLANE_LINK_TITLE_CHARS = 200
MAX_PLANE_ANSWER_BYTES = 4 * 1024 * 1024
PLANE_CALL_SECONDS = 10.0
PLANE_DEADLINE_SECONDS = 60.0      # all of one request's calls to Plane together
PLANE_CACHE_SECONDS = 300
PLANE_ACTIVITY_LAG_SECONDS = 120   # Plane writes its activity log from a queue
PLANE_ACTIVITY_MATCH_SECONDS = 5   # an activity this close to `updated_at` is the change that set it
PLANE_ACTIVITY_PAGES = 4          # pages of 500 activities read per item; a log this long or longer may go on
PLANE_DELIVERED_SECONDS = 7 * 86400
MAX_PLANE_DELIVERED = 10000
# A tracker snapshot for a scheduled job (docs/schedules.md, `tracker-read`):
# read only, the open items of named projects (or teams), newest change first.
MAX_SNAPSHOT_ITEMS = 400           # all projects together (150 until 2026-11-30: the brief saw 150 of Plane's 209 open items)
MAX_SNAPSHOT_TEXT_CHARS = 1500     # of each item's description, as plain text
# The owner's requests in a snapshot that asks for them (`asks`): items of any state whose
# description quotes the owner ("the owner, 2026-12-02: ..."), the newest change first.
MAX_SNAPSHOT_ASKS = 200
MAX_ASK_QUOTE_CHARS = 240
MAX_SNAPSHOT_DOCUMENTS = 30
MAX_SNAPSHOT_REQUEST_BYTES = 2048
MAX_TRACE_SCORES_BYTES = 256 * 1024     # 500 scores (tracesread.MAX_SCORES)
# A call's record (docs/meetings.md): the notes and transcript a founder put
# in the business's own tracker, read whole for a meeting job, never kept.
MAX_MEETING_CHARS = 400_000
MEETING_LABEL = "meeting-notes"
_MEETING_DATE_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
MAX_SNAPSHOT_LABELS = 20
# The tracker index for the session store (docs/sessions.md, "The tracker"):
# metadata only, never a description, a comment or an address. Open items,
# and those closed in the last INDEX_CLOSED_DAYS; cycles and modules with
# their counts; intake proposals.
MAX_INDEX_ITEMS = 1000             # all projects together
MAX_INDEX_CYCLES = 50
MAX_INDEX_MODULES = 100
MAX_INDEX_INTAKE = 100
MAX_INDEX_TITLE_CHARS = 120        # the store's line for a title
MAX_INDEX_LABELS = 10
MAX_INDEX_ASSIGNEES = 10
# Items on the shared "any ghost" account whose activity log the index reads
# in one call (who put that account on: `handed`); the rest wait for the
# next tick. Each item is read again only when it changed (`updated_at`).
MAX_INDEX_HANDED_READS = 60
MAX_HANDED_MEMO = 5000
INDEX_CLOSED_DAYS = 30
PLANE_PRIORITIES = ("urgent", "high", "medium", "low", "none")
# Plane's intake statuses (plane/db/models/intake.py).
PLANE_INTAKE = {-2: "pending", -1: "declined", 0: "snoozed", 1: "accepted", 2: "duplicate"}
# The tracker hub's mirror (docs/hub.md): an external ticket a ghost works on
# gets one linked item in the business's internal ghost workspace, keyed by
# Plane's `external_source` (the tracker's kind) and `external_id` (its id).
MAX_MIRROR_ITEMS = 20
MAX_MIRROR_BYTES = 131072
MAX_MIRROR_TRUSTED = 20
MAX_MIRROR_TEXT_CHARS = 8000
MIRROR_SOURCES = ("linear",)
MIRROR_BODIES = ("link_only", "full")
MIRROR_TITLES = ("neutral", "tracker")
MIRROR_LABEL, LINK_ONLY_LABEL = "mirror", "link-only"
LINEAR_PRIORITY = {0: "none", 1: "urgent", 2: "high", 3: "medium", 4: "low"}
# Tracker items the tick creates (docs/tickets.md, "Creating items"): the
# same for Plane and Linear. At most MAX_CREATE_ITEMS in one request and
# MAX_CREATES_PER_DAY created per business in any 24 hours; each keyed, so a
# key sent again is the item it made, never a second one.
MAX_CREATE_ITEMS = 10
MAX_CREATES_PER_DAY = 40
# The parts of an item the lead split (docs/lead.md, "Grooming the backlog"):
# a sub-item each (key `parts/...`, a parent, one `repo:` label), on an
# allowance of their own per business in any 24 hours, so the parts never
# take the room of the other items; they count against nothing else.
MAX_PART_CREATES_PER_DAY = 150
PART_KEY_PREFIX = "parts/"
MAX_CREATE_BYTES = 131072
MAX_CREATE_TITLE_CHARS = 200
MAX_CREATE_TEXT_CHARS = 8000
MAX_CREATE_LABELS = 8
CREATE_LABEL = "agent-filed"       # on every item the tick creates
# The tracker's catalog (docs/tickets.md, "The tracker's catalog"): what a
# ticket's optional fields may name, per project, in the items document and
# the snapshot. Names, dates and refs; never an id.
MAX_CATALOG_ENTRIES = 100          # modules, cycles, labels each
MAX_CATALOG_REFS = 300             # open items a ticket may name as parent or blocker
MAX_CATALOG_TEXT = 200
CREATE_DAY_SECONDS = 86400
# Media (docs/media.md): the grant's listener, and what one grant may do.
# The session grant's routes share it: small bodies, and an inbox that may
# wait 25 seconds for an answer. So it takes more connections than media
# alone did, and a body over `heavy_bytes` (a file, audio) needs one of the
# few heavy slots, as many as media had connections before: what the
# listener holds in memory stays where it was.
# A run at the wheel (docs/sessions.md, "The wheel") holds its orders poll and
# its input poll open and posts its terminal's output beside them.
MEDIA_LIMITS = {"request_seconds": 300.0, "idle_seconds": 30.0, "max_connections": 48, "max_per_source": 8,
                "heavy_connections": 3, "heavy_per_source": 2, "heavy_bytes": 65536}
MEDIA_KEY_FILES = ("s3_access_key", "s3_secret_key")
MAX_MEDIA_OBJECT_BYTES = 48 * 1024 * 1024
MAX_MEDIA_STT_BYTES = 16 * 1024 * 1024
MAX_MEDIA_TTS_BYTES = 8192
MAX_MEDIA_TEXT_CHARS = 1000
MAX_MEDIA_OBJECTS = 40
MAX_MEDIA_GRANT_BYTES = 512 * 1024 * 1024
MAX_MEDIA_GRANTS = 5000
MAX_MEDIA_VOICES = 20
MAX_MEDIA_CONFIG_BYTES = 65536
# 24 kHz 16-bit mono for two minutes: the longest line a voice may speak.
MAX_MEDIA_PCM_BYTES = 24000 * 2 * 120
MAX_MEDIA_TRANSCRIPT_CHARS = 20000
MEDIA_CALL_SECONDS = 240.0
# The painter (docs/media.md, "Pictures made on the lab"): the lab's ComfyUI,
# which has no sign-in of its own, so only the broker reaches it and only
# with its own fixed graph; a ghost sends words, a size and a seed, never a
# graph or a node. A picture is queued (202 with its job) and fetched when
# done, so no request waits on the GPU's queue.
MAX_MEDIA_PAINTS = 12
MAX_MEDIA_PROMPT_CHARS = 1500
MAX_MEDIA_PAINT_BYTES = 32 * 1024 * 1024
MAX_PAINTER_ANSWER_BYTES = 1024 * 1024
PAINT_CALL_SECONDS = 30.0
PAINT_SIZES = {"square": (1328, 1328), "landscape": (1664, 928), "portrait": (928, 1664)}
PAINT_NEGATIVE = "blurry, low quality, watermark, signature, jpeg artifacts, deformed, extra fingers, garbled text"
PAINT_SAVE_NODE = "11"
# The session grant (docs/media.md, "The session grant"): a ghost asks a
# person something and reports, on its own session only, through this
# broker and the session store's `ghost` writer.
MAX_SESSION_ASKS = 20
# The Google route (docs/google.md): acts one session grant may do, the
# reads a schedule's observe job may ask at once, and the largest body (a
# file of the configuration's largest `files.max_bytes`, base64).
MAX_GOOGLE_ACTS = 500
MAX_GOOGLE_READS = 12
MAX_GOOGLE_READ_BYTES = 65536
MAX_GOOGLE_BODY_BYTES = 36 * 1024 * 1024
MAX_GCP_BODY_BYTES = 32 * 1024
MAX_GCP_TOKENS = 200
MAX_GCP_ACTS = 10
MAX_SESSION_REPORTS = 60
# Slice 2b: notes and asks to another session of the same company.
MAX_SESSION_SENDS = 30
# Answers to notes and steers one grant may write.
MAX_SESSION_REPLIES = 60
# Events one session grant's record in the state file may hold (its asks,
# reports, tags, sends and ticket text are fewer).
MAX_STATE_EVENTS = 256
# At shutdown, how long the requests in flight get to be answered before
# the state's last write (stop_serving); the pod's grace period is 10 s.
DRAIN_SECONDS = 3.0
# Acts a ghost's run may ask for (docs/tools.md): the ticket job's `acts`,
# which the planner sets only for a ticket a person allowed it on.
MAX_GHOST_ACTS = 3
MIN_SEND_SECONDS, MAX_SEND_SECONDS = 60, 86400
MAX_SEND_TEXT_CHARS = 2000
MAX_SESSION_GRANTS = 500
# A run's quiet watch (docs/shift-doctor.md, "Silent waits"): the engine's
# silence the doctor flags, how fresh a report must be to say the run is
# still alive (the watch reports every minute), and the step's length.
QUIET_LIMIT_SECONDS = 15 * 60
QUIET_FRESH_SECONDS = 3 * 60
QUIET_STEP_CHARS = 160
_QUIET_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_SESSION_BODY_BYTES = 16384
# The highlights schedule's words for up to 30 pieces (docs/schedules.md, "The highlights").
MAX_PROGRESS_BODY_BYTES = 64 * 1024
# A ghost's act (`POST /v1/session/act`): one act, whose `string` field may
# hold 32,000 characters (admin.MAX_TEXT_CHARS) in any JSON escaping, beside
# its other fields. Over the media listener's `heavy_bytes`, it takes a heavy slot.
MAX_SESSION_ACT_BYTES = 12 * admin_module.MAX_TEXT_CHARS + 16384


def session_act_limit(acts) -> int:
    """A ghost's act's largest body: MAX_SESSION_ACT_BYTES, and, only when a
    business's configuration has a `base64` field (a file, docs/tools.md
    "Times and files"), room for the largest such file as base64 (4 characters for 3
    bytes) with a `data:` prefix. A 6 MB file is about 8.4 MB. The tick's
    route (`/v1/admin/act`) is not raised: a schedule's acts travel through
    GitHub's 65,536-character comments, so a file never comes that way."""
    largest = acts.largest_file() if acts is not None and hasattr(acts, "largest_file") else 0
    return MAX_SESSION_ACT_BYTES + (4 * -(-largest // 3) + 256 if largest else 0)


# The ticket a ghost was given, once per run before its model starts (docs/sessions.md,
# "The ticket a ghost was given"): the issue's title (500) and body (31000, the prompt's
# cap and its marker) and the contract (4000), JSON-escaped.
MAX_TICKET_TEXT_BYTES = 6 * 36000
# A run's live transcript (docs/sessions.md, "Transcripts"): one batch, and
# what one grant may send in all (the store keeps 8 MB of text a session).
MAX_TRANSCRIPT_BODY_BYTES = 65536
MAX_TRANSCRIPT_LINES = 60000
MAX_TRANSCRIPT_BYTES = 24 * 1024 * 1024
# The wheel: one post of a run's terminal output (base64) stays under the
# grant listener's `heavy_bytes`, so it never needs one of the heavy slots.
MAX_WHEEL_BODY_BYTES = 64 * 1024
MAX_SESSION_DEPTH = 6
MAX_SESSION_ANSWER_BYTES = 262144
# A page's declaration (docs/pages.md): at most 256 KB, with room for the save's other fields.
MAX_PAGE_BODY_BYTES = 270336
MIN_ASK_SECONDS, MAX_ASK_SECONDS = 60, 604800
MAX_SESSION_WAIT_SECONDS = 25
SESSION_STORE_SECONDS = 10.0
# The request fields a ghost may send (the store's REQUEST_FIELDS, less
# `expires_at`, which the broker computes from `expires_in`).
SESSION_ASK_FIELDS = ("category", "question", "detail", "scope", "cost", "audience", "options", "recommendation", "why", "eligible", "continue", "look")
# The company asset library (infrastructure helm/bromigos-assets): each business's media key may `get` under `<business>/`.
# VECTOR's desk reads the company's marks from it (the related change), images only.
LIBRARY_BUCKET = "bromigos-assets"
LIBRARY_TYPES = {"png": "image/png", "webp": "image/webp", "jpg": "image/jpeg", "jpeg": "image/jpeg"}
LIBRARY_MAX_BYTES = 256 * 1024
LIBRARY_INDEX_MAX_BYTES = 8 * 1024 * 1024
MAX_ICON_BODY_BYTES = 400 * 1024   # an icon of LIBRARY_MAX_BYTES in base64, in a JSON object
_LIBRARY_PATH_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,40}(?:/[A-Za-z0-9][A-Za-z0-9._ -]{0,100}){1,8}")
MEDIA_TYPES = {
    "mp4": "video/mp4", "webm": "video/webm", "gif": "image/gif", "webp": "image/webp", "png": "image/png", "jpg": "image/jpeg",
    "jpeg": "image/jpeg", "wav": "audio/wav", "srt": "application/x-subrip", "vtt": "text/vtt", "txt": "text/plain; charset=utf-8",
    "json": "application/json",
    # VECTOR's desk (example-org/control docs/desk.md): the pages, notes and
    # documents it makes in a call. The session store serves these kinds as
    # application/octet-stream with nosniff, so a stored page never runs in
    # the store's origin.
    "html": "text/html; charset=utf-8", "md": "text/markdown; charset=utf-8", "pdf": "application/pdf", "csv": "text/csv; charset=utf-8",
}
MAX_JWKS_BYTES = 65536
MAX_JWKS_KEYS = 16
JWKS_SECONDS = 5.0
MIN_RSA_BITS = 2048
MAX_ACCOUNT_BYTES = 8192
MAX_REPLAY_ENTRIES = 200000

_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_DIGITS_RE = re.compile(r"[1-9][0-9]{0,18}")
_REPOSITORY_RE = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
_BRANCH_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_WORKFLOW_RE = re.compile(r"\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml")
_AUDIENCE_RE = re.compile(r"[!-~]{1,200}")
_B64URL_RE = re.compile(r"[A-Za-z0-9_-]+")
_BEARER_RE = re.compile(r"[Bb]earer ([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)")
_ACCOUNT_VALUE_RE = re.compile(r"[!-~]{8,4096}")
_PURPOSE_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
# A ticket: 32 random bytes, URL-safe base64 without padding.
_BEARER_TICKET_RE = re.compile(r"[Bb]earer ([A-Za-z0-9_-]{43})")
_LEAD_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32,256}")
_BEARER_LEAD_RE = re.compile(r"[Bb]earer ([A-Za-z0-9_-]{32,256})")
_HEX32_RE = re.compile(r"[0-9a-f]{32}")
_KIND_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
_PROVENANCE_RE = re.compile(r"[a-z][a-z0-9_]{0,30}")
_REPO_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_LEAD_PATH_RE = re.compile(r"[A-Za-z0-9._*?/+-]{1,200}")
_LEAD_RULE_RE = re.compile(r"[a-z0-9._-]{1,60}")
_LEAD_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_ANSWER_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_ANSWER_REQUEST_RE = re.compile(r"req_[0-9a-hjkmnp-tv-z]{26}")
_ANSWER_SESSION_RE = re.compile(r"ses_[0-9a-hjkmnp-tv-z]{26}")
_ANSWER_SHORT_RE = re.compile(r"Q-[1-9][0-9]{0,8}")
_ANSWER_OPTION_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")
_ANSWER_SUB_RE = re.compile(r"[!-~]{1,128}")
_ANSWER_DEVICE_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_ANSWER_SIG_RE = re.compile(r"ed25519:[A-Za-z0-9+/]{86}==")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_PLANE_URL_RE = re.compile(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/?")
_PLANE_WORKSPACE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
_PLANE_WEB_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")
_PLANE_IDENT_RE = re.compile(r"[A-Z0-9]{1,12}")
_PLANE_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,49}")
_PLANE_KEY_RE = re.compile(r"[a-z]{1,12}(/[A-Za-z0-9._-]{1,100}){1,4}")
_PLANE_STATE_RE = re.compile(r"group:(backlog|unstarted|started|completed|cancelled)|[A-Za-z0-9][A-Za-z0-9 ._-]{0,49}")
_PLANE_LINK_URL_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[A-Za-z0-9._~/%#?=&+-]{0,400}")
_PLANE_TOKEN_RE = re.compile(r"[!-~]{16,512}")
_PLANE_ACCOUNT_RE = re.compile(r"[A-Za-z0-9._+-]{1,64}@[A-Za-z0-9.-]{1,190}")
# A Linear project whose documents a snapshot lists (the meetings' project).
_DOCUMENTS_PROJECT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:-]{0,79}")
# The labels a created item may ask for, beside `agent-filed`, which it
# always gets: the call it came from, and the master plan's two boards.
# Labels the broker makes in the tracker when they are missing: the system's
# own. Any other label a created item names must be there already (the
# catalog's), or it is left off and said.
# Triage's lanes (docs/lead.md, "Triage"): whose a proposal is to decide.
_TRIAGE_LABEL_RE = re.compile(r"queued|needs-owner|for:(?:lead|coordinator)")
# A merged change's step (docs/plane.md, "Shipping"): the item's one
# `shipping:<step>` label, replaced by the tick's update, taken off at `none`.
_SHIPPING_LABEL_RE = re.compile(r"shipping:(?:pin|roll|publish|check)")
SHIPPING_STEPS = ("pin", "roll", "publish", "check", "none")
_CREATE_LABEL_RE = re.compile(r"meeting:[0-9]{4}-[0-9]{2}-[0-9]{2}|board:(todo|research)|roadmap|from:[A-Za-z0-9._-]{1,100}(#[0-9]{1,9})?"
                              r"|queued|needs-owner|for:(?:lead|coordinator)|moved|repo:[A-Za-z0-9._-]{1,45}|shipping:(?:pin|roll|publish|check)")
_CATALOG_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 :._/+-]{0,49}")
# A label in one of the system's namespaces is the system's shape or nothing.
_SYSTEM_PREFIXES = ("meeting:", "board:", "from:", "for:", "shipping:")
_CREATE_FIELD_KEYS = ("module", "cycle", "estimate", "parent", "due", "priority")
_CREATE_REF_RE = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
_CREATE_DUE_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
# Whom it is for: a workspace member's display name, as business.yml's
# `people:` maps a person to it. The broker finds the member; it is never an id.
_ASSIGNEE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
_MEDIA_URL_RE = re.compile(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")
_MEDIA_BUCKET_RE = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
_MEDIA_REGION_RE = re.compile(r"[a-z0-9-]{1,40}")
_MEDIA_VOICE_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
_MEDIA_VOICE_ID_RE = re.compile(r"[0-9a-f]{16,64}|default")
_MEDIA_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}(\.[a-z0-9_-]{1,10}){0,2}")
_MEDIA_KEY_RE = re.compile(r"[!-~]{3,256}")
_PAINT_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.safetensors")
_PAINT_JOB_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_PAINT_FILE_RE = re.compile(r"[0-9]{1,15}-[0-9]{1,3}_[0-9]{5}_\.png")
# A session anchor the ghost writer takes (the store's PROFILES["ghost"]
# anchors, in the shapes of scripts/agentlib/sessionids.py ANCHOR_RE).
_SESSION_ANCHOR_RE = re.compile(r"lead:[0-9a-f]{32}|plane:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                                r"|github:[1-9][0-9]{0,18}#[1-9][0-9]{0,9}")
# The ghost's own key for one event: with the run and the attempt, the
# store's idempotency key `run/<run_id>.<attempt>/<key>`.
_SESSION_KEY_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_SESSION_FILE_RE = re.compile(r"/[A-Za-z0-9._-]{1,100}(/[A-Za-z0-9._-]{1,100}){0,8}")
# Where a ghost's note goes (another session of the same company), and a
# note's id (the store's).
_SEND_TO_RE = re.compile(r"GS-[1-9][0-9]{0,15}|ses_[0-9a-hjkmnp-tv-z]{26}")
_MESSAGE_ID_RE = re.compile(r"msg_[0-9a-hjkmnp-tv-z]{26}")
_ORDER_ROUTE_RE = re.compile(r"/v1/session/orders/(cho_[0-9a-hjkmnp-tv-z]{26})/done")
_NOTE_ROUTE_RE = re.compile(r"/v1/session/notes/(msg_[0-9a-hjkmnp-tv-z]{26})/(delivered|read|reply)")
_DIRECTION_ANSWER_RE = re.compile(r"/v1/session/directions/(dir_[0-9a-hjkmnp-tv-z]{26})/answer")
# The store's refusal reasons as they are (`payload.options[].label_too_long`):
# a reason the broker could not pass on reached the ghost as a bare "refused"
# (the related change, 2026-12-02), so brackets are reasons' too.
_SESSION_REASON_RE = re.compile(r"[a-z][a-z0-9_:.\[\]-]{0,79}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_REQUEST_LINE_RE = re.compile(r"([A-Z]{1,10}) (/[!-~]{0,255}) HTTP/1\.[01]")
_HEADER_RE = re.compile(r"([!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}):[ \t]*([ -~\t]*)")


# --------------------------------------------------------------- configuration

class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Business:
    name: str
    repository_owner_id: str
    repository_id: str
    repository: str
    default_branch: str
    # Workflow file -> the purposes a ticket may be asked for from it: one
    # per job in that file that runs a model. One run attempt gets one
    # ticket per purpose.
    workflows: dict

    @property
    def ref(self) -> str:
        return f"refs/heads/{self.default_branch}"

    def workflow_ref(self, path: str) -> str:
        return f"{self.repository}/{path}@{self.ref}"


@dataclass(frozen=True)
class SessionsConfig:
    """The session grant (docs/media.md, "The session grant"): for which
    purposes of which business a ticket's run gets one, where the shells
    reach it, how long it lasts, and the session store's `ghost` writer
    token (a file, read on every request, never the relay's)."""
    url: str
    ghost_token_file: str
    grant_seconds: int
    purposes: dict  # business -> tuple of purposes
    # The businesses whose runs may stream a live transcript (docs/sessions.md,
    # "Transcripts"): the lab's own switch beside the business's business.yml.
    transcript: tuple = ()
    # The businesses whose runs may hand their terminal to an owner (the
    # wheel, docs/sessions.md): the lab's own switch beside business.yml's.
    wheel: tuple = ()
    # A writer's one question to another mind (consult.py): the
    # gateway and each specialist's model; None: not offered.
    consult: "consult_mod.ConsultSettings | None" = None


@dataclass(frozen=True)
class Settings:
    audience: str
    businesses: tuple
    sessions: SessionsConfig | None = None
    leeway_seconds: int = 30
    max_token_age_seconds: int = 300
    jwks_ttl_seconds: int = 3600
    jwks_max_stale_seconds: int = 21600
    jwks_refetch_seconds: int = 30
    replay_margin_seconds: int = 300
    issuance_memory_seconds: int = 604800
    # Long enough for a model's job that waits in a queue for a runner.
    ticket_lifetime_seconds: int = 21600


_TUNABLES = {
    "leeway_seconds": (0, 120),
    "max_token_age_seconds": (30, 900),
    "jwks_ttl_seconds": (60, 86400),
    "jwks_max_stale_seconds": (0, 86400),
    "jwks_refetch_seconds": (5, 3600),
    "replay_margin_seconds": (60, 3600),
    "issuance_memory_seconds": (3600, 3024000),
    "ticket_lifetime_seconds": (60, 86400),
}


def _only(data: dict, known, where: str) -> None:
    extra = sorted(set(data) - set(known))
    if extra:
        raise ConfigError(f"unknown key(s) in {where}: {', '.join(extra)}")


def _shaped(value, regex, what: str) -> str:
    if not isinstance(value, str) or not regex.fullmatch(value):
        raise ConfigError(f"{what} has an unexpected shape")
    return value


def parse_config(text: str) -> Settings:
    """The configuration file: JSON, strict. Unknown keys are errors."""
    try:
        data = _json_object(text.encode("utf-8"))
    except ValueError as error:
        raise ConfigError("the configuration is not one JSON object") from error
    _only(data, ("audience", "businesses", "sessions", *_TUNABLES), "the configuration")
    audience = _shaped(data.get("audience"), _AUDIENCE_RE, "`audience`")
    raw = data.get("businesses")
    if not isinstance(raw, dict):
        raise ConfigError("`businesses` must be a mapping of name to business")
    businesses = []
    for name, entry in raw.items():
        where = f"businesses.{name}"
        _shaped(name, _NAME_RE, "a business name")
        if not isinstance(entry, dict):
            raise ConfigError(f"`{where}` must be a mapping")
        keys = ("repository_owner_id", "repository_id", "repository", "default_branch", "workflows")
        _only(entry, keys, where)
        workflows = entry.get("workflows")
        if not isinstance(workflows, dict) or not workflows:
            raise ConfigError(f"`{where}.workflows` must name at least one workflow file")
        for path, purposes in workflows.items():
            _shaped(path, _WORKFLOW_RE, f"a workflow file in `{where}`")
            if path == FEED_WORKFLOW:
                raise ConfigError(f"`{where}.workflows` lists {FEED_WORKFLOW}: that file's job leaves the status feed and never gets a ticket")
            if path == SESSIONS_WORKFLOW:
                raise ConfigError(f"`{where}.workflows` lists {SESSIONS_WORKFLOW}: that file's job tells the session store and never gets a ticket")
            if not isinstance(purposes, list) or not 1 <= len(purposes) <= 10 or len(set(map(str, purposes))) != len(purposes):
                raise ConfigError(f"`{where}.workflows` values are lists of 1 to 10 different purposes")
            for purpose in purposes:
                _shaped(purpose, _PURPOSE_RE, f"a purpose in `{where}`")
        businesses.append(Business(
            name=name,
            repository_owner_id=_shaped(entry.get("repository_owner_id"), _DIGITS_RE, f"`{where}.repository_owner_id` (a number, written as a string)"),
            repository_id=_shaped(entry.get("repository_id"), _DIGITS_RE, f"`{where}.repository_id` (a number, written as a string)"),
            repository=_shaped(entry.get("repository"), _REPOSITORY_RE, f"`{where}.repository`"),
            default_branch=_shaped(entry.get("default_branch"), _BRANCH_RE, f"`{where}.default_branch`"),
            workflows={path: tuple(purposes) for path, purposes in workflows.items()},
        ))
    ids = [b.repository_id for b in businesses]
    if len(set(ids)) != len(ids):
        raise ConfigError("two businesses name the same repository_id")
    tunables = {}
    for key, (low, high) in _TUNABLES.items():
        if key in data:
            value = data[key]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ConfigError(f"`{key}` must be a whole number from {low} to {high}")
            tunables[key] = value
    sessions = _sessions_config(data["sessions"], businesses) if "sessions" in data else None
    return Settings(audience=audience, businesses=tuple(businesses), sessions=sessions, **tunables)


def _sessions_config(raw, businesses: list) -> SessionsConfig:
    """`sessions` in the configuration: the session grant. Strict, like the
    rest: a business that is not configured, a purpose that business's
    workflows do not have, a token file that is not an absolute path."""
    if not isinstance(raw, dict):
        raise ConfigError("`sessions` must be a mapping")
    _only(raw, ("url", "ghost_token_file", "grant_seconds", "purposes", "transcript", "wheel", "consult"), "sessions")
    url = _shaped(raw.get("url"), _MEDIA_URL_RE, "`sessions.url` (the grant's listener as the shells reach it)")
    token_file = raw.get("ghost_token_file")
    if not isinstance(token_file, str) or not _SESSION_FILE_RE.fullmatch(token_file) or "/../" in token_file + "/" or "/./" in token_file + "/":
        raise ConfigError("`sessions.ghost_token_file` must be an absolute path")
    seconds = raw.get("grant_seconds", 21600)
    if not isinstance(seconds, int) or isinstance(seconds, bool) or not 60 <= seconds <= 86400:
        raise ConfigError("`sessions.grant_seconds` is a whole number from 60 to 86400")
    entries = raw.get("purposes")
    if not isinstance(entries, dict) or not entries:
        raise ConfigError("`sessions.purposes` maps at least one business to its purposes")
    known = {b.name: {p for purposes in b.workflows.values() for p in purposes} for b in businesses}
    purposes = {}
    for name, listed in entries.items():
        if name not in known:
            raise ConfigError(f"`sessions.purposes.{name}` is not a business of the configuration")
        if not isinstance(listed, list) or not 1 <= len(listed) <= 10 or len(set(map(str, listed))) != len(listed):
            raise ConfigError(f"`sessions.purposes.{name}` is a list of 1 to 10 different purposes")
        for purpose in listed:
            if not isinstance(purpose, str) or purpose not in known[name]:
                raise ConfigError(f"`sessions.purposes.{name}` names a purpose that business's workflows do not have")
        purposes[name] = tuple(listed)
    transcript = raw.get("transcript", [])
    if not isinstance(transcript, list) or len(set(map(str, transcript))) != len(transcript) or not all(t in purposes for t in transcript):
        raise ConfigError("`sessions.transcript` lists businesses of `sessions.purposes`, each once")
    wheel = raw.get("wheel", [])
    if not isinstance(wheel, list) or len(set(map(str, wheel))) != len(wheel) or not all(w in purposes for w in wheel):
        raise ConfigError("`sessions.wheel` lists businesses of `sessions.purposes`, each once")
    consult = None
    if raw.get("consult") is not None:
        try:
            consult = consult_mod.parse_settings(raw["consult"])
        except ValueError as error:
            raise ConfigError(str(error)) from error
    return SessionsConfig(url.rstrip("/"), token_file, seconds, purposes, tuple(transcript), tuple(wheel), consult)


# ------------------------------------------------------------------------ JSON

def _json_object(raw: bytes) -> dict:
    """One JSON object. A key that appears twice is refused, not resolved:
    two parsers that disagree about which one counts must not both be
    satisfied."""
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = value
        return out

    def constant(_name):
        raise ValueError("not a JSON number")

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, RecursionError) as error:
        raise ValueError("not JSON") from error
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def _b64url(part: str) -> bytes:
    if not _B64URL_RE.fullmatch(part):
        raise ValueError("not base64url")
    try:
        return base64.b64decode(part + "=" * (-len(part) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("not base64url") from error


# -------------------------------------------------------------- GitHub's keys

class JwksError(Exception):
    pass


class Unavailable(Exception):
    """GitHub's keys cannot be had right now: nothing can be verified."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def fetch_url(url: str, timeout: float = JWKS_SECONDS, max_bytes: int = MAX_JWKS_BYTES, require_https: bool = True) -> bytes:
    """GET with a bound on time and size, no redirects, no proxy."""
    if require_https and not url.startswith("https://"):
        raise JwksError("not https")
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "agent-broker"})
    deadline = time.monotonic() + timeout
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise JwksError("not 200")
            chunks, size = [], 0
            while True:
                if time.monotonic() > deadline:
                    raise JwksError("too slow")
                chunk = response.read(8192)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise JwksError("too large")
                chunks.append(chunk)
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise JwksError(type(error).__name__) from error
    return b"".join(chunks)


def parse_jwks(raw: bytes) -> dict:
    """{kid: RSA public key} from a JWKS document. Keys that are not RSA
    signing keys of at least 2048 bits are left out."""
    try:
        document = _json_object(raw)
    except ValueError as error:
        raise JwksError("not a JWKS document") from error
    entries = document.get("keys")
    if not isinstance(entries, list) or len(entries) > MAX_JWKS_KEYS:
        raise JwksError("not a JWKS document")
    keys = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        kid = entry.get("kid")
        if not isinstance(kid, str) or not 1 <= len(kid) <= 200 or kid in keys:
            continue
        if entry.get("kty") != "RSA" or entry.get("use", "sig") != "sig" or entry.get("alg", "RS256") != "RS256":
            continue
        try:
            n = int.from_bytes(_b64url(entry.get("n") or ""), "big")
            e = int.from_bytes(_b64url(entry.get("e") or ""), "big")
            if n.bit_length() < MIN_RSA_BITS or n.bit_length() > 8192:
                continue
            keys[kid] = rsa.RSAPublicNumbers(e, n).public_key()
        except (ValueError, TypeError):
            continue
    if not keys:
        raise JwksError("no usable key")
    return keys


class Jwks:
    """GitHub's signing keys, cached. Fetched again when the cache is older
    than `ttl`, and once when a token names a key that is not in it; never
    more often than every `refetch` seconds, whatever tokens arrive. If a
    refresh fails, the keys already held are used for `max_stale` more
    seconds, then nothing verifies. The fetch happens outside the lock."""

    def __init__(self, fetch, ttl: float, max_stale: float, refetch: float, clock=time.monotonic, log=None):
        self._fetch = fetch
        self._ttl = ttl
        self._max_stale = max_stale
        self._refetch = refetch
        self._clock = clock
        self._log = log or (lambda **_fields: None)
        self._lock = threading.Lock()
        self._keys: dict = {}
        self._fetched_at = -math.inf
        self._tried_at = -math.inf
        self._fetching: threading.Event | None = None

    def key(self, kid: str):
        """The key with this id, or None. The cache's lock is never held
        while GitHub is being asked: a request whose key is already here is
        answered at once, whatever a fetch for someone else is doing. A
        request that does need the fetch waits for the one that is under
        way instead of starting another."""
        with self._lock:
            now = self._clock()
            wanted = now - self._fetched_at > self._ttl or kid not in self._keys
            under_way = self._fetching
            mine = wanted and under_way is None and now - self._tried_at >= self._refetch
            if mine:
                self._tried_at = now
                under_way = self._fetching = threading.Event()
        if mine:
            try:
                self._refresh()
            finally:
                with self._lock:
                    self._fetching = None
                under_way.set()
        elif wanted and under_way is not None:
            under_way.wait(JWKS_SECONDS + 1)
        with self._lock:
            if self._clock() - self._fetched_at > self._ttl + self._max_stale:
                raise Unavailable()
            return self._keys.get(kid)

    def _refresh(self) -> None:
        """Ask GitHub; swap the result in under the lock. Called by one
        thread at a time, and never more often than every `refetch` seconds
        (`key` sees to both)."""
        try:
            keys = parse_jwks(self._fetch())
        except JwksError as error:
            self._log(event="jwks", result="failed", reason=str(error)[:60])
            return
        except Exception as error:  # a broken fetcher must not take a request down with it
            self._log(event="jwks", result="failed", reason=type(error).__name__)
            return
        with self._lock:
            self._keys, self._fetched_at = keys, self._clock()
        self._log(event="jwks", result="fetched", keys=len(keys))


# ------------------------------------------------------------------ the checks

class Refused(Exception):
    def __init__(self, reason: str, claims: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.claims = claims


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def verify_token(token: str, jwks: Jwks, settings: Settings, now: float) -> dict:
    """The claims of a token GitHub signed for this broker, or Refused.
    Nothing from the token is believed before the signature has checked."""
    if len(token) > MAX_TOKEN_CHARS:
        raise Refused("malformed_token")
    try:
        head_part, body_part, signature_part = token.split(".")
        header = _json_object(_b64url(head_part))
        signature = _b64url(signature_part)
    except ValueError:
        raise Refused("malformed_token") from None
    # RS256 and nothing else: `none` and the HMAC family never reach a key.
    if header.get("alg") != "RS256":
        raise Refused("alg_not_allowed")
    if "crit" in header:
        raise Refused("malformed_token")
    kid = header.get("kid")
    if not isinstance(kid, str) or not 1 <= len(kid) <= 200:
        raise Refused("no_key_id")
    key = jwks.key(kid)
    if key is None:
        raise Refused("unknown_key")
    try:
        key.verify(signature, f"{head_part}.{body_part}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise Refused("bad_signature") from None
    try:
        claims = _json_object(_b64url(body_part))
    except ValueError:
        raise Refused("malformed_token") from None

    if claims.get("iss") != ISSUER:
        raise Refused("wrong_issuer", claims)
    # A string, exactly ours. A list that merely contains it is not accepted.
    if not isinstance(claims.get("aud"), str) or claims["aud"] != settings.audience:
        raise Refused("wrong_audience", claims)
    exp, iat, nbf = claims.get("exp"), claims.get("iat"), claims.get("nbf")
    if not _number(exp) or not _number(iat) or (nbf is not None and not _number(nbf)):
        raise Refused("bad_times", claims)
    leeway = settings.leeway_seconds
    if now >= exp + leeway:
        raise Refused("expired", claims)
    if nbf is not None and now < nbf - leeway:
        raise Refused("not_yet_valid", claims)
    if iat > now + leeway:
        raise Refused("issued_in_the_future", claims)
    if now - iat > settings.max_token_age_seconds:
        raise Refused("too_old", claims)
    jti = claims.get("jti")
    if not isinstance(jti, str) or not 1 <= len(jti) <= 200:
        raise Refused("no_token_id", claims)
    return claims


def _claim(claims: dict, name: str) -> str:
    """A claim, if it is a string; anything else counts as absent."""
    value = claims.get(name)
    return value if isinstance(value, str) else ""


def _repository(claims: dict, settings: Settings) -> Business:
    """The configured business whose control repository these (verified)
    claims name, on its default branch: by the repository's and the owner's
    numeric ids, and the name as well. The same for a ticket and for a feed."""
    business = next((b for b in settings.businesses if b.repository_id == _claim(claims, "repository_id")), None)
    if business is None:
        raise Refused("unknown_repository", claims)
    if _claim(claims, "repository_owner_id") != business.repository_owner_id:
        raise Refused("wrong_owner", claims)
    if _claim(claims, "repository") != business.repository:
        raise Refused("wrong_repository_name", claims)
    if _claim(claims, "ref") != business.ref:
        raise Refused("wrong_ref", claims)
    return business


@dataclass(frozen=True)
class Grant:
    business: Business
    account: int
    workflow: str
    environment: str
    run_id: str
    run_attempt: str
    purpose: str = ""


def authorise(claims: dict, settings: Settings, purpose: str | None = None) -> Grant:
    """Which business and account these (verified) claims are entitled to.
    Every claim must be a string and exactly the expected one. `purpose` is
    what the request asked the ticket for: it must be one the job's own
    workflow file has."""
    def claim(name: str) -> str:
        return _claim(claims, name)

    business = _repository(claims, settings)
    workflow = next((path for path in business.workflows if claim("job_workflow_ref") == business.workflow_ref(path)), None)
    if workflow is None:
        raise Refused("wrong_workflow", claims)
    # The file that was started and the file the job is in are the same one:
    # none of these workflows is ever called from another.
    if claim("workflow_ref") != claim("job_workflow_ref"):
        raise Refused("called_from_another_workflow", claims)
    if claim("event_name") not in ALLOWED_EVENTS:
        raise Refused("wrong_event", claims)
    if claim("runner_environment") != RUNNER_ENVIRONMENT:
        raise Refused("wrong_runner", claims)
    environment = ENVIRONMENT_RE.fullmatch(claim("environment"))
    if environment is None:
        raise Refused("bad_environment", claims)
    if not _DIGITS_RE.fullmatch(claim("run_id")) or not _DIGITS_RE.fullmatch(claim("run_attempt")):
        raise Refused("bad_run", claims)
    if not isinstance(purpose, str) or purpose not in business.workflows[workflow]:
        raise Refused("wrong_purpose", claims)
    return Grant(business, int(environment.group(1)), workflow, claim("environment"), claim("run_id"), claim("run_attempt"), purpose)


@dataclass(frozen=True)
class FeedGrant:
    business: Business
    run_id: str
    run_attempt: str


def authorise_feed(claims: dict, settings: Settings) -> FeedGrant:
    """Whose status feed these (verified) claims may leave here: the tick's
    job of a configured business's control repository, and no other job.
    Every claim must be a string and exactly the expected one. Nothing here
    overlaps with `authorise`: the tick's workflow file is never one that
    gets tickets (the configuration refuses that), and its environment is
    not an account's."""
    def claim(name: str) -> str:
        return _claim(claims, name)

    business = _repository(claims, settings)
    if claim("job_workflow_ref") != business.workflow_ref(FEED_WORKFLOW):
        raise Refused("wrong_workflow", claims)
    if claim("workflow_ref") != claim("job_workflow_ref"):
        raise Refused("called_from_another_workflow", claims)
    if claim("event_name") not in FEED_EVENTS:
        raise Refused("wrong_event", claims)
    if claim("runner_environment") != RUNNER_ENVIRONMENT:
        raise Refused("wrong_runner", claims)
    # The tick's job is in this environment, so GitHub writes it into the
    # token. A token without it, or with another, is not that job's.
    if claims.get("environment") != FEED_ENVIRONMENT:
        raise Refused("bad_environment", claims)
    if not _DIGITS_RE.fullmatch(claim("run_id")) or not _DIGITS_RE.fullmatch(claim("run_attempt")):
        raise Refused("bad_run", claims)
    return FeedGrant(business, claim("run_id"), claim("run_attempt"))


# The workflows whose `ledgers` job may read the ledgers back (the related change, slice
# 4): its one job of each, identity only, in the `agents` environment, hands
# its own run a file; the jobs that read it hold the GitHub token and never an
# identity token (docs/security.md, "The engine's ledgers").
LEDGER_READ_WORKFLOWS = (".github/workflows/work.yml", ".github/workflows/review.yml", ".github/workflows/schedule.yml")
LEDGER_READ_ROUTE = "/v1/sessions/ledger/read"
# The read routes a `ledgers` job may use: the ledgers, and the runs kept once.
LEDGER_READ_ROUTES = (LEDGER_READ_ROUTE, "/v1/sessions/runs/read")


def authorise_ledger_read(claims: dict, settings: Settings) -> FeedGrant:
    """Whose read of the ledgers these (verified) claims are: a `ledgers` job
    of a configured business's work.yml, review.yml or schedule.yml, on the
    default branch, started by a dispatch, on the lab's runners, in the
    `agents` environment, and no other job. Read only: the route that writes
    lines, and every other route, refuse it."""
    def claim(name: str) -> str:
        return _claim(claims, name)

    business = _repository(claims, settings)
    if not any(claim("job_workflow_ref") == business.workflow_ref(path) for path in LEDGER_READ_WORKFLOWS):
        raise Refused("wrong_workflow", claims)
    if claim("workflow_ref") != claim("job_workflow_ref"):
        raise Refused("called_from_another_workflow", claims)
    if claim("event_name") not in ALLOWED_EVENTS:
        raise Refused("wrong_event", claims)
    if claim("runner_environment") != RUNNER_ENVIRONMENT:
        raise Refused("wrong_runner", claims)
    if claims.get("environment") != FEED_ENVIRONMENT:
        raise Refused("bad_environment", claims)
    if not _DIGITS_RE.fullmatch(claim("run_id")) or not _DIGITS_RE.fullmatch(claim("run_attempt")):
        raise Refused("bad_run", claims)
    return FeedGrant(business, claim("run_id"), claim("run_attempt"))


def authorise_sessions(claims: dict, settings: Settings) -> FeedGrant:
    """Whose session events these (verified) claims are: the session store's
    run of a configured business's control repository (sessions-tick.yml, on
    the default branch, started by its schedule or a dispatch, on the lab's
    runners, in no environment), and no other job. It may use the session
    step's routes only (SESSIONS_ROUTES): the tick's job is the one that may
    leave a feed, fetch the lead's requests or a tracker's items."""
    def claim(name: str) -> str:
        return _claim(claims, name)

    business = _repository(claims, settings)
    if claim("job_workflow_ref") != business.workflow_ref(SESSIONS_WORKFLOW):
        raise Refused("wrong_workflow", claims)
    if claim("workflow_ref") != claim("job_workflow_ref"):
        raise Refused("called_from_another_workflow", claims)
    if claim("event_name") not in SESSIONS_EVENTS:
        raise Refused("wrong_event", claims)
    if claim("runner_environment") != RUNNER_ENVIRONMENT:
        raise Refused("wrong_runner", claims)
    if claims.get("environment") is not None:
        raise Refused("bad_environment", claims)
    if not _DIGITS_RE.fullmatch(claim("run_id")) or not _DIGITS_RE.fullmatch(claim("run_attempt")):
        raise Refused("bad_run", claims)
    return FeedGrant(business, claim("run_id"), claim("run_attempt"))


def authorise_wake(claims: dict, settings: Settings) -> FeedGrant:
    """Whose question "did the bell ring?" these (verified) claims are: the
    heartbeat's job of a configured business's control repository
    (heartbeat.yml, on the default branch, started by the schedule or a
    dispatch, on the lab's runners), and no other job. It gets one bit."""
    def claim(name: str) -> str:
        return _claim(claims, name)

    business = _repository(claims, settings)
    if claim("job_workflow_ref") != business.workflow_ref(WAKE_WORKFLOW):
        raise Refused("wrong_workflow", claims)
    if claim("workflow_ref") != claim("job_workflow_ref"):
        raise Refused("called_from_another_workflow", claims)
    if claim("event_name") not in WAKE_EVENTS:
        raise Refused("wrong_event", claims)
    if claim("runner_environment") != RUNNER_ENVIRONMENT:
        raise Refused("wrong_runner", claims)
    if claims.get("environment") is not None:
        raise Refused("bad_environment", claims)
    if not _DIGITS_RE.fullmatch(claim("run_id")) or not _DIGITS_RE.fullmatch(claim("run_attempt")):
        raise Refused("bad_run", claims)
    return FeedGrant(business, claim("run_id"), claim("run_attempt"))


def authorise_observe(claims: dict, settings: Settings) -> FeedGrant:
    """Whose request for the lab's numbers these (verified) claims are: the
    `observe` job of a configured business's schedule.yml, and no other
    job. The ticket job of the same workflow is in an account's environment
    (`authorise` wants that), the observe job in `agents`: a token of the one
    is never good for the other."""
    def claim(name: str) -> str:
        return _claim(claims, name)

    business = _repository(claims, settings)
    if claim("job_workflow_ref") != business.workflow_ref(OBSERVE_WORKFLOW):
        raise Refused("wrong_workflow", claims)
    if claim("workflow_ref") != claim("job_workflow_ref"):
        raise Refused("called_from_another_workflow", claims)
    if claim("event_name") not in ALLOWED_EVENTS:
        raise Refused("wrong_event", claims)
    if claim("runner_environment") != RUNNER_ENVIRONMENT:
        raise Refused("wrong_runner", claims)
    if claims.get("environment") != OBSERVE_ENVIRONMENT:
        raise Refused("bad_environment", claims)
    if not _DIGITS_RE.fullmatch(claim("run_id")) or not _DIGITS_RE.fullmatch(claim("run_attempt")):
        raise Refused("bad_run", claims)
    return FeedGrant(business, claim("run_id"), claim("run_attempt"))


def authorise_cache(claims: dict, settings: Settings) -> FeedGrant:
    """Whose request about the sandbox caches these (verified) claims are: a
    job of a configured business's cache.yml (environment `agents`, on the
    default branch, started by a dispatch, on the lab's runners), and no
    other job. That workflow's publishing job runs no repository's code and
    no model (docs/caches.md)."""
    def claim(name: str) -> str:
        return _claim(claims, name)

    business = _repository(claims, settings)
    if claim("job_workflow_ref") != business.workflow_ref(CACHE_WORKFLOW):
        raise Refused("wrong_workflow", claims)
    if claim("workflow_ref") != claim("job_workflow_ref"):
        raise Refused("called_from_another_workflow", claims)
    if claim("event_name") not in ALLOWED_EVENTS:
        raise Refused("wrong_event", claims)
    if claim("runner_environment") != RUNNER_ENVIRONMENT:
        raise Refused("wrong_runner", claims)
    if claims.get("environment") != OBSERVE_ENVIRONMENT:
        raise Refused("bad_environment", claims)
    if not _DIGITS_RE.fullmatch(claim("run_id")) or not _DIGITS_RE.fullmatch(claim("run_attempt")):
        raise Refused("bad_run", claims)
    return FeedGrant(business, claim("run_id"), claim("run_attempt"))


def authorise_meeting(claims: dict, settings: Settings) -> FeedGrant:
    """Whose request for a call's record these (verified) claims are: a
    meeting job's observe job (`authorise_observe`), or the prepare job of a
    configured business's desk.yml (environment `agents`, on the default
    branch, started by a dispatch, on the lab's runners), and no other job."""
    try:
        return authorise_observe(claims, settings)
    except Refused as refused:
        if refused.reason != "wrong_workflow":
            raise

    def claim(name: str) -> str:
        return _claim(claims, name)

    business = _repository(claims, settings)
    if claim("job_workflow_ref") != business.workflow_ref(DESK_WORKFLOW):
        raise Refused("wrong_workflow", claims)
    if claim("workflow_ref") != claim("job_workflow_ref"):
        raise Refused("called_from_another_workflow", claims)
    if claim("event_name") not in ALLOWED_EVENTS:
        raise Refused("wrong_event", claims)
    if claim("runner_environment") != RUNNER_ENVIRONMENT:
        raise Refused("wrong_runner", claims)
    if claims.get("environment") != OBSERVE_ENVIRONMENT:
        raise Refused("bad_environment", claims)
    if not _DIGITS_RE.fullmatch(claim("run_id")) or not _DIGITS_RE.fullmatch(claim("run_attempt")):
        raise Refused("bad_run", claims)
    return FeedGrant(business, claim("run_id"), claim("run_attempt"))


def _nests_deeper(raw: bytes, limit: int) -> bool:
    """Do the objects and lists in this JSON text nest deeper than `limit`?
    Counted on the bytes, with no parser and no recursion: brackets outside
    strings. (In UTF-8 no byte of a longer character is a quote, a
    backslash or a bracket.) Text that is not JSON gets some answer here
    and is refused by the parser."""
    depth, in_string, escaped = 0, False, False
    for byte in raw:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:      # backslash
                escaped = True
            elif byte == 0x22:      # quote
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x7B, 0x5B):  # { [
            depth += 1
            if depth > limit:
                return True
        elif byte in (0x7D, 0x5D):  # } ]
            depth -= 1
    return False


def parse_feed(body: bytes) -> str | None:
    """The feed document as this broker keeps and serves it, or None if the
    body is not one: a JSON object whose `schema` is the whole number 1,
    nested at most MAX_FEED_DEPTH deep. A key that appears twice, a number
    that is not JSON's, or text that is not Unicode (half of a surrogate
    pair, written as an escape) is refused: every reader gets one answer
    with every business's feed in it, and a strict JSON parser that meets
    such a string refuses the whole answer. Nothing else in it is looked
    at: it is a display, and its readers treat every string in it as text
    other people wrote.

    Kept as text, made here once: ASCII, compact, and with the five
    characters the feed never carries raw (docs/status-feed.md) written as
    escapes again, which any JSON parser gives back."""
    if _nests_deeper(body, MAX_FEED_DEPTH):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    schema = data.get("schema")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != FEED_SCHEMA:
        return None
    try:
        # A string that cannot be written as UTF-8 holds a lone surrogate.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    except (ValueError, RecursionError):
        return None
    # Outside a string, JSON has none of these characters; inside one, the
    # escape is the same character.
    for character in "`<>&@":
        text = text.replace(character, f"\\u{ord(character):04x}")
    return text


def _unicode(data) -> bool:
    """Can every string in this parsed JSON be written as UTF-8? (Half of a
    surrogate pair, written as an escape, cannot.)"""
    try:
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        return False
    return True


def _lead_text(value, low: int, high: int, one_line: bool = False) -> bool:
    return (isinstance(value, str) and low <= len(value) <= high and not _CONTROL_RE.search(value)
            and not (one_line and ("\n" in value or "\r" in value)))


def _lead_path(value) -> bool:
    if not isinstance(value, str) or not _LEAD_PATH_RE.fullmatch(value):
        return False
    parts = value.split("/")
    return not value.startswith("/") and ".." not in parts and "" not in parts


def parse_lead_request(body: bytes, business: str) -> dict | None:
    """A start request as the lead sends it, or None: one JSON object with
    exactly these fields, each of its kind and size, for the business whose
    token came with it. The same shape the planner checks again
    (scripts/agentlib/policy.py `parse_request`); nothing here trusts its
    text, and nothing here decides anything about it.

        {"request_id": 32 hex, "business": name, "kind": word, "repo": name,
         "title": one line, "body": text, "paths": [glob, ...], "size": n,
         "source": {"intake_id": 32 hex, "provenance": word, "quote": text},
         "agreement": "agreed" | "split", "decided_at": "YYYY-MM-DDTHH:MM:SSZ"}

    plus, exactly when the provenance is `request_answer_owner` or
    `request_answer_member` (the follow-up of an answer in the session
    store), the store's signed `resolution` and its `sig`
    (`_lead_resolution`).

    Checked on the bytes first (size, depth), then parsed strictly: a key
    that appears twice, a number that is not JSON's or text that is not
    Unicode is refused."""
    if len(body) > MAX_LEAD_REQUEST_BYTES or _nests_deeper(body, MAX_LEAD_DEPTH):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    if not _unicode(data):
        return None
    keys = {"request_id", "business", "kind", "repo", "title", "body", "paths", "size", "source", "agreement", "decided_at"}
    ticket = data.get("kind") == LEAD_TICKET_KIND
    words = data.get("kind") == LEAD_WORDS_KIND
    parts = data.get("kind") == LEAD_PARTS_KIND
    keep = data.get("kind") == LEAD_KEEP_KIND
    unstick = data.get("kind") == LEAD_UNSTICK_KIND
    if unstick:
        # The lead's move on a stopped ticket: which ticket and window (its
        # key), the move, its words as the body. Nothing it would touch; the
        # tick checks the move by code before anything changes.
        if (set(data) != keys | {"target", "key", "decision"} or data["target"] != "unstick" or data["paths"] != [] or data["size"] != 1
                or data["repo"] != "" or not isinstance(data["key"], str) or not _LEAD_UNSTICK_KEY_RE.fullmatch(data["key"])
                or data["decision"] not in LEAD_UNSTICK_MOVES or not isinstance(data["source"], dict)
                or data["source"].get("provenance") != "lead_unstick" or data.get("agreement") != "agreed"):
            return None
    elif keep:
        # The card keeper's reading of a card: which card and window (its
        # key), the verdict, the line as the body, the merged pull request a
        # `done` cites and the lane an `agent` names. Nothing it would touch;
        # the tick checks the claim by code before anything changes.
        verdict = data.get("decision")
        if (set(data) != keys | {"target", "key", "decision", "evidence", "lane"} or data["target"] != "keep" or data["paths"] != []
                or data["size"] != 1 or data["repo"] != "" or not isinstance(data["key"], str) or not _LEAD_KEEP_KEY_RE.fullmatch(data["key"])
                or verdict not in ("done", "agent", "owner", "not_yet") or not isinstance(data["evidence"], str)
                or not _LEAD_KEEP_EVIDENCE_RE.fullmatch(data["evidence"]) or (verdict == "done") != bool(data["evidence"])
                or data["lane"] not in (("coordinator", "lead") if verdict == "agent" else ("",))
                or not isinstance(data["source"], dict) or data["source"].get("provenance") != "lead_keep" or data.get("agreement") != "agreed"):
            return None
    elif words:
        # The lead's "Done when" line for a tracker item: which item (its
        # key), the line as the body. No repository, nothing it would touch;
        # the tick checks the line by code before the tracker sees it.
        if (set(data) != keys | {"target", "key", "decision"} or data["target"] != "words" or data["paths"] != [] or data["size"] != 1
                or data["repo"] != "" or not isinstance(data["key"], str) or not _LEAD_WORDS_KEY_RE.fullmatch(data["key"])
                or data["decision"] != "done_when" or not isinstance(data["source"], dict) or data["source"].get("provenance") != "lead_words"
                or data.get("agreement") != "agreed"):
            return None
    elif parts:
        # The lead's parts of an item that names several repositories: which
        # item (its key), the parts as JSON in the body. No repository of its
        # own, nothing it would touch; the tick checks each part against the
        # item by code before the tracker sees one.
        if (set(data) != keys | {"target", "key", "decision"} or data["target"] != "parts" or data["paths"] != [] or data["size"] != 1
                or data["repo"] != "" or not isinstance(data["key"], str) or not _LEAD_WORDS_KEY_RE.fullmatch(data["key"])
                or data["decision"] != "parts" or not isinstance(data["source"], dict) or data["source"].get("provenance") != "lead_parts"
                or data.get("agreement") != "agreed" or _lead_parts(data["body"]) is None):
            return None
    elif data.get("kind") == LEAD_SIZE_KIND:
        # The size check's reading (docs/how-it-works.md, "The size check"):
        # which check (its key), the verdict, the answer as the body.
        # Nothing it would touch, and the tick decides by code.
        if (set(data) != keys | {"target", "key", "decision"} or data["target"] != "size" or data["paths"] != [] or data["size"] != 1
                or not isinstance(data["key"], str) or not _LEAD_SIZE_KEY_RE.fullmatch(data["key"]) or data["decision"] not in LEAD_SIZE_VERDICTS
                or not isinstance(data["source"], dict) or data["source"].get("provenance") != "lead_size" or data.get("agreement") != "agreed"):
            return None
    elif data.get("kind") == LEAD_TRIAGE_KIND:
        # The lead's decision on a routine proposal (docs/lead.md, "Triage"):
        # which proposal (its key), accept, decline or ask; the reason is
        # the body. Nothing it would touch, and the tick decides again.
        if (set(data) != keys | {"target", "key", "decision"} or data["target"] != "triage" or data["paths"] != [] or data["size"] != 1
                or not isinstance(data["key"], str) or not _LEAD_TRIAGE_KEY_RE.fullmatch(data["key"]) or data["decision"] not in ("accept", "decline", "ask")
                or not isinstance(data["source"], dict) or data["source"].get("provenance") != "lead_triage" or data.get("agreement") != "agreed"):
            return None
    elif ticket:
        # A tracker item: its target and its assignee, and no repository or
        # paths it would touch (it touches none).
        if set(data) != keys | {"target", "assignee"} or data["target"] != "tracker" or data["repo"] != "" or data["paths"] != []:
            return None
        if not isinstance(data["assignee"], str) or (data["assignee"] and not _LEAD_ASSIGNEE_RE.fullmatch(data["assignee"])):
            return None
    elif set(data) != keys and set(data) != keys | {"resolution", "sig"}:
        return None
    source = data["source"]
    if not isinstance(source, dict) or set(source) != {"intake_id", "provenance", "quote"}:
        return None
    # An answer's follow-up carries its resolution, and only it does.
    answer = source["provenance"] in LEAD_ANSWER_PROVENANCES
    if answer != ("resolution" in data) or (answer and not _lead_resolution(data["resolution"], data["sig"], business, source["provenance"])):
        return None
    shaped = ((data["request_id"], _HEX32_RE), (data["business"], _NAME_RE), (data["kind"], _KIND_RE),
              (data["repo"], re.compile("") if ticket or words or parts or keep or unstick else _REPO_NAME_RE),
              (source["intake_id"], _HEX32_RE), (source["provenance"], _PROVENANCE_RE), (data["decided_at"], _LEAD_TIME_RE))
    if any(not isinstance(value, str) or not regex.fullmatch(value) for value, regex in shaped):
        return None
    if data["business"] != business or data["repo"] in (".", "..") or data["agreement"] not in ("agreed", "split"):
        return None
    paths, size = data["paths"], data["size"]
    if not isinstance(paths, list) or len(paths) > MAX_LEAD_PATHS or len(set(map(str, paths))) != len(paths) or not all(_lead_path(p) for p in paths):
        return None
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_LEAD_SIZE:
        return None
    if not (_lead_text(data["title"], MIN_LEAD_TITLE_CHARS, MAX_LEAD_TITLE_CHARS, one_line=True) and _lead_text(data["body"], 1, MAX_LEAD_BODY_CHARS)
            and _lead_text(source["quote"], 1, MAX_LEAD_QUOTE_CHARS)):
        return None
    return data


def _lead_parts(body) -> list | None:
    """A parts request's body, strictly, or None: a JSON list of MIN_LEAD_PARTS
    to MAX_LEAD_PARTS objects of exactly {"repo", "title", "what",
    "done_when"}, each repository a repository's name and named once, the
    title one line, "what" plain text, "done_when" one line of 20 to 400
    characters. The body's own limit (MAX_LEAD_BODY_CHARS) holds first.
    Whether those are the item's repositories is the tick's to check: the
    broker does not hold the item."""
    if not isinstance(body, str) or len(body) > MAX_LEAD_BODY_CHARS:
        return None
    try:
        wrapped = _json_object(('{"parts": ' + body + "}").encode("utf-8"))
    except (ValueError, UnicodeEncodeError):
        return None
    value = wrapped.get("parts")
    if set(wrapped) != {"parts"} or not isinstance(value, list) or not MIN_LEAD_PARTS <= len(value) <= MAX_LEAD_PARTS:
        return None
    repos = set()
    for part in value:
        if (not isinstance(part, dict) or set(part) != {"repo", "title", "what", "done_when"} or not isinstance(part["repo"], str)
                or not _REPO_NAME_RE.fullmatch(part["repo"]) or part["repo"] in (".", "..") or part["repo"] in repos
                or not _lead_text(part["title"], 1, MAX_LEAD_PART_TITLE_CHARS, one_line=True) or not part["title"].strip()
                or not _lead_text(part["what"], 1, MAX_LEAD_PART_WHAT_CHARS) or not part["what"].strip()
                or not _lead_text(part["done_when"], 20, 400, one_line=True)):
            return None
        repos.add(part["repo"])
    return value


def _lead_resolution(resolution, sig, business: str, provenance: str) -> bool:
    """Is this the session store's resolution of an answer, shaped exactly
    as the store signs it (docs/sessions.md, "Requests"), for this business,
    an answer that can be followed (`choose` or `alternative`), by the role
    the provenance names? The signature's shape is checked, not the
    signature: the broker holds no key and decides nothing."""
    keys = {"v", "tenant", "request_id", "short_id", "version", "choice", "option_kind", "answered_by", "role", "via", "device", "answered_at", "event"}
    if not isinstance(resolution, dict) or (set(resolution) != keys and set(resolution) != keys | {"relayed_by"}):
        return False
    if not isinstance(sig, str) or not _ANSWER_SIG_RE.fullmatch(sig):
        return False
    event = resolution["event"]

    def whole(value, low: int) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and low <= value < 2 ** 62

    shaped = ((resolution["request_id"], _ANSWER_REQUEST_RE), (resolution["short_id"], _ANSWER_SHORT_RE), (resolution["choice"], _ANSWER_OPTION_RE),
              (resolution["answered_by"], _ANSWER_SUB_RE), (resolution["answered_at"], _ANSWER_TIME_RE))
    if any(not isinstance(value, str) or not regex.fullmatch(value) for value, regex in shaped):
        return False
    if (resolution["v"] != 1 or not whole(resolution["v"], 1) or resolution["tenant"] != business or not whole(resolution["version"], 1)
            or resolution["option_kind"] not in LEAD_ANSWER_KINDS or resolution["role"] != LEAD_ANSWER_PROVENANCES[provenance]
            or resolution["via"] not in LEAD_ANSWER_VIAS):
        return False
    device = resolution["device"]
    if device is not None and (not isinstance(device, str) or not _ANSWER_DEVICE_RE.fullmatch(device)):
        return False
    if "relayed_by" in resolution and (not isinstance(resolution["relayed_by"], str) or not _NAME_RE.fullmatch(resolution["relayed_by"])):
        return False
    return (isinstance(event, dict) and set(event) == {"session_id", "seq"} and isinstance(event["session_id"], str)
            and bool(_ANSWER_SESSION_RE.fullmatch(event["session_id"])) and whole(event["seq"], 1))


def parse_lead_results(body: bytes) -> list | None:
    """What the tick reports, or None: {"results": [{"request_id", "outcome",
    "rule", "repo", "issue"}, ...]}, at most MAX_LEAD_RESULTS, strictly. An
    outcome `filed` (a tracker item the lead asked for) carries the item's
    `ref` too, and only it does."""
    if len(body) > MAX_LEAD_RESULTS_BYTES or _nests_deeper(body, MAX_LEAD_DEPTH):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    results = data.get("results")
    if set(data) != {"results"} or not isinstance(results, list) or len(results) > MAX_LEAD_RESULTS:
        return None
    out = []
    for item in results:
        filed = isinstance(item, dict) and item.get("outcome") == "filed"
        if not isinstance(item, dict) or set(item) != {"request_id", "outcome", "rule", "repo", "issue"} | ({"ref"} if filed else set()):
            return None
        if filed and (not isinstance(item["ref"], str) or not _TRACKER_REF_RE.fullmatch(item["ref"]) or item["repo"] != "" or item["issue"] != 0):
            return None
        request_id, outcome, rule, repo, issue = (item[key] for key in ("request_id", "outcome", "rule", "repo", "issue"))
        if (not isinstance(request_id, str) or not _HEX32_RE.fullmatch(request_id) or outcome not in LEAD_OUTCOMES or not isinstance(rule, str)
                or not _LEAD_RULE_RE.fullmatch(rule) or not isinstance(repo, str) or not (repo == "" or _REPO_NAME_RE.fullmatch(repo))
                or isinstance(issue, bool) or not isinstance(issue, int) or not 0 <= issue < 10**9):
            return None
        out.append({"request_id": request_id, "outcome": outcome, "rule": rule, "repo": repo, "issue": issue, **({"ref": item["ref"]} if filed else {})})
    return out


class LeadQueue:
    """The lead's start requests and what became of them, per business. In
    this process, and in the state file when there is one (state.py): a
    restart without it forgets them all.

      * pending: at most MAX_LEAD_PENDING per business, served in rounds, each
        kept as the compact text it was checked as, until the tick reports
        its outcome or LEAD_PENDING_SECONDS have passed (then its outcome is
        `expired`, so the lead can say so);
      * seen: the ids of requests that were taken, for LEAD_SEEN_SECONDS, so
        that one sent twice is taken once;
      * results: the outcomes, numbered, the newest MAX_LEAD_RESULTS_KEPT.

    The tick's identity tokens used on the lead's routes are remembered in
    the feeds' memory of used tokens (`Feeds.tokens`, `UsedTokens`), so a
    token is used once across the feed and the lead's routes together."""

    def __init__(self):
        self._lock = threading.Lock()
        self._pending: dict = {}
        self._seen: dict = {}
        self._results: dict = {}
        self._seq = 0
        # When each business's lead last read its feed (`/v1/lead/feed`), in
        # this process only: whether a lead is there to answer the size check
        # (docs/how-it-works.md, "The size check"). A restart forgets it; the
        # answer says since when the process runs, so the tick can tell.
        self._heard: dict = {}
        # The first moment this process was asked whether a lead is heard: a
        # lead not heard since then is "unknown" until LEAD_AWAY_SECONDS pass.
        self._first_asked = None
        # The GitHub calls the lead's basis made per business since this
        # process began (LeadPort.basis), for the tick's Plan cost line.
        self._basis_calls: dict = {}
        self._served_after: dict[str, tuple[float, str]] = {}

    def heard(self, business: str, now: float, has_lead: bool = True) -> str:
        """Is the business's lead there to answer a ghost's question now?
        `heard` (it read its feed in the last LEAD_AWAY_SECONDS), `away`, or
        `unknown` (not heard since this process began asking, less than
        LEAD_AWAY_SECONDS ago: a restart forgets). A business with no lead
        configured (`has_lead` false: no lead token) is always `away`, so a
        question there never waits for nobody after a restart."""
        if not has_lead:
            return "away"
        with self._lock:
            if self._first_asked is None:
                self._first_asked = now
            last = self._heard.get(business)
            first = self._first_asked
        if last is not None:
            return "heard" if now - last <= LEAD_AWAY_SECONDS else "away"
        return "unknown" if now - first <= LEAD_AWAY_SECONDS else "away"

    def count_basis(self, business: str, calls: int = 1) -> int:
        with self._lock:
            self._basis_calls[business] = self._basis_calls.get(business, 0) + calls
            return self._basis_calls[business]

    def hear(self, business: str, now: float) -> None:
        """The business's lead read its feed now."""
        with self._lock:
            self._heard[business] = now

    def _expire(self, business: str, now: float) -> None:
        pending = self._pending.get(business, {})
        for request_id in [rid for rid, (at, _text) in pending.items() if now - at > LEAD_PENDING_SECONDS]:
            del pending[request_id]
            self._result(business, {"request_id": request_id, "outcome": "expired", "rule": "not-decided-in-time", "repo": "", "issue": 0}, now)
        seen = self._seen.get(business, {})
        for request_id in [rid for rid, at in seen.items() if now - at > LEAD_SEEN_SECONDS]:
            del seen[request_id]

    def _result(self, business: str, result: dict, now: float) -> None:
        self._seq += 1
        kept = self._results.setdefault(business, [])
        kept.append({"seq": self._seq, **result, "at": _utc(now)})
        del kept[:-MAX_LEAD_RESULTS_KEPT]

    def add(self, business: str, request_id: str, text: str, now: float) -> str:
        """`queued`, `known` (taken before: nothing changes) or `full`."""
        with self._lock:
            self._expire(business, now)
            seen = self._seen.setdefault(business, {})
            if request_id in seen:
                return "known"
            pending = self._pending.setdefault(business, {})
            if len(pending) >= MAX_LEAD_PENDING or len(seen) >= MAX_LEAD_SEEN:
                return "full"
            pending[request_id] = (now, text)
            seen[request_id] = now
            return "queued"

    def pending(self, business: str, now: float, accounts=None, holds=None) -> bytes:
        """What the tick gets: the next MAX_LEAD_SERVED waiting requests,
        and fewer when the answer would grow past MAX_LEAD_SERVED_BYTES (the
        tick reads at most a mebibyte; the rest wait for the next tick).
        `accounts`: the Claude account numbers this broker holds a token for
        (the files' names alone), which the tick counts its accounts by
        (docs/accounts.md, "How many accounts there are"). `holds`: those of
        them held at their limit ([{account, until}], holds.py)."""
        held_accounts = "" if accounts is None else ',"accounts":' + json.dumps(sorted(int(n) for n in accounts), separators=(",", ":"))
        held = "" if holds is None else ',"holds":' + json.dumps([{"account": int(h["account"]), "until": str(h["until"])} for h in holds],
                                                                 separators=(",", ":"), ensure_ascii=True)
        with self._lock:
            self._expire(business, now)
            waiting = sorted(self._pending.get(business, {}).items(), key=lambda item: (item[1][0], item[0]))
            cursor = self._served_after.get(business, (-1.0, ""))
            ordered = [item for item in waiting if (item[1][0], item[0]) > cursor]
            ordered.extend(item for item in waiting if (item[1][0], item[0]) <= cursor)
            heard = self._heard.get(business)
            lead = json.dumps({"heard_at": _utc(heard) if heard is not None else None, "since": STARTED_AT}, separators=(",", ":"))
            basis = json.dumps({"calls": self._basis_calls.get(business, 0), "since": STARTED_AT}, separators=(",", ":"))
            queue = {"pending": len(waiting), "served": MAX_LEAD_SERVED,
                     "oldest_age_seconds": max(0, int(now - waiting[0][1][0])) if waiting else 0}
            suffix = ',"lead":' + lead + ',"basis":' + basis + held_accounts + held
            texts = []
            size = len('{"schema":1,"requests":[],"queue":}') + len(suffix) + len(json.dumps(queue))
            for request_id, (at, text) in ordered[:MAX_LEAD_SERVED]:
                if size + len(text) + 1 > MAX_LEAD_SERVED_BYTES:
                    break
                texts.append(text)
                size += len(text) + 1
                self._served_after[business] = (at, request_id)
            queue["served"] = len(texts)
        return ('{"schema":1,"requests":[' + ",".join(texts) + ']' + suffix + ',"queue":' + json.dumps(queue) + "}").encode("ascii")

    def record(self, business: str, results: list, now: float) -> int:
        """The tick's word on each request: out of the waiting list, into
        the results. A request this process does not know (a restart since)
        is recorded all the same: the tick decided it."""
        with self._lock:
            pending = self._pending.setdefault(business, {})
            for result in results:
                pending.pop(result["request_id"], None)
                self._seen.setdefault(business, {})[result["request_id"]] = now
                self._result(business, result, now)
            return len(results)

    def results(self, business: str, since: int, now: float) -> bytes:
        with self._lock:
            self._expire(business, now)
            kept = [result for result in self._results.get(business, []) if result["seq"] > since]
            last = self._seq
        return json.dumps({"schema": 1, "results": kept, "next": last}, separators=(",", ":"), ensure_ascii=True).encode("ascii")

    def snapshot(self, now: float) -> dict:
        """What survives a restart (state.py): each business's waiting
        requests (when each came, and the text it was checked as: the lead's
        own words, which carry no credential), the ids taken, the outcomes
        kept, and the outcomes' counter (so the lead's place in them holds)."""
        with self._lock:
            return {"seq": self._seq,
                    "served_after": {b: list(cursor) for b, cursor in self._served_after.items()},
                    "pending": {b: {rid: [at, text] for rid, (at, text) in held.items()} for b, held in self._pending.items() if held},
                    "seen": {b: dict(held) for b, held in self._seen.items() if held},
                    "results": {b: [dict(r) for r in kept] for b, kept in self._results.items() if kept}}

    def restore(self, data: dict, now: float) -> int:
        """The snapshot read back, every part checked again as if it came
        in now: each waiting request is parsed again (parse_lead_request) for
        its business and must be the one its id names; one that fails is
        dropped. What has waited too long is answered `expired` on the next
        read, as it would have been. Returns the waiting requests restored."""
        seq = int(_state_number(data.get("seq", 0)))
        pending, seen, results = {}, {}, {}
        served_after = {_state_text(b, 60): (_state_number(cursor[0]), _state_hex32(cursor[1]))
                        for b, cursor in (data.get("served_after") or {}).items()}
        for business, held in (data.get("pending") or {}).items():
            business = _state_text(business, 60)
            for request_id, entry in held.items():
                at, text = _state_number(entry[0]), _state_text(entry[1], MAX_LEAD_REQUEST_BYTES)
                parsed = parse_lead_request(text.encode("ascii"), business)
                if parsed is None or parsed["request_id"] != request_id:
                    continue
                pending.setdefault(business, {})[request_id] = (at, text)
        for business, held in (data.get("seen") or {}).items():
            business = _state_text(business, 60)
            seen[business] = {_state_hex32(rid): _state_number(at) for rid, at in held.items() if now - _state_number(at) <= LEAD_SEEN_SECONDS}
        for business, kept in (data.get("results") or {}).items():
            business = _state_text(business, 60)
            out = []
            for result in kept[-MAX_LEAD_RESULTS_KEPT:]:
                if not isinstance(result, dict) or not isinstance(result.get("seq"), int) or result["seq"] > seq:
                    raise ValueError("not an outcome")
                body = json.dumps({"results": [{k: v for k, v in result.items() if k not in ("seq", "at")}]}).encode("ascii")
                checked = parse_lead_results(body)
                if checked is None:
                    raise ValueError("not an outcome")
                out.append({"seq": result["seq"], **checked[0], "at": _state_text(result.get("at"), 40)})
            results[business] = out
        with self._lock:
            self._seq = max(self._seq, seq)
            self._served_after.update(served_after)
            for business, held in pending.items():
                self._pending.setdefault(business, {}).update(held)
            for business, held in seen.items():
                self._seen.setdefault(business, {}).update(held)
            for business, kept in results.items():
                self._results[business] = kept + self._results.get(business, [])
        return sum(len(held) for held in pending.values())


# ------------------------------------------------------------------- Plane

class PlaneError(Exception):
    """A call to Plane did not give what was asked. `status` is Plane's HTTP
    answer, 0 for none at all. The reason is for the log: never a token,
    never a body."""

    def __init__(self, reason: str, status: int = 0):
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class PlaneSite:
    """One business's Plane: its API's address inside the lab, the one
    workspace the broker acts in, and its web app's address (for the links
    the tick writes; "" for none). The token is a file, read on every
    request (`PlaneDesk.token`)."""
    url: str
    workspace: str
    web: str = ""


def parse_plane_config(text: str, businesses) -> dict:
    """The Plane configuration file (BROKER_PLANE_CONFIG): JSON, strict.

        {"businesses": {"<business>": {"url": "http://plane-api.plane:8000",
                                       "workspace": "<slug>",
                                       "web": "https://<Plane's web address>"}}}

`web` is optional: where people open Plane, for the links the tick writes
into issues and the status feed. The token never goes there.

    Only businesses of the main configuration may be named. A business that
    is not named has no Plane (404 on the Plane routes)."""
    try:
        data = _json_object(text.encode("utf-8"))
    except ValueError as error:
        raise ConfigError("the Plane configuration is not one JSON object") from error
    _only(data, ("businesses",), "the Plane configuration")
    raw = data.get("businesses")
    if not isinstance(raw, dict):
        raise ConfigError("the Plane configuration's `businesses` must be a mapping of name to site")
    sites = {}
    for name, entry in raw.items():
        if name not in businesses:
            raise ConfigError(f"the Plane configuration names {name!r}, which is not a configured business")
        if not isinstance(entry, dict):
            raise ConfigError(f"Plane `{name}` must be a mapping")
        _only(entry, ("url", "workspace", "web"), f"Plane `{name}`")
        web = entry.get("web", "")
        if web != "":
            _shaped(web, _PLANE_WEB_RE, f"Plane `{name}.web` (https://host, no path)")
        sites[name] = PlaneSite(url=_shaped(entry.get("url"), _PLANE_URL_RE, f"Plane `{name}.url`").rstrip("/"),
                                workspace=_shaped(entry.get("workspace"), _PLANE_WORKSPACE_RE, f"Plane `{name}.workspace`"), web=web)
    return sites


def _plane_time(value) -> float | None:
    """A time as Plane writes it (ISO 8601, with a zone), as Unix time."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo else None


def _plane_send(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple:
    """One HTTP call to Plane: (status, the answer's bytes, at most
    MAX_PLANE_ANSWER_BYTES). No proxy, no redirects: the token goes to the
    configured address and nowhere else. Raises PlaneError when there was
    no HTTP answer, or a larger one."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read(MAX_PLANE_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as error:
        with error:
            status, raw = error.code, error.read(MAX_PLANE_ANSWER_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise PlaneError(f"no_answer:{type(error).__name__}") from None
    if len(raw) > MAX_PLANE_ANSWER_BYTES:
        raise PlaneError("answer_too_large", status)
    return status, raw


def parse_plane_items_request(body: bytes) -> tuple | None:
    """What the tick asks for: (project identifiers, the ready label's
    name, options), or None, strictly:

        {"projects": ["BROMIGOS", ...], "label": "ghost-ready",
         "accounts": {"<roster id>" | "ghosts": "<account address>"},
         "start": ["<roster id>" | "ghosts", ...],
         "intake": false, "backlog": false, "offset": 0, "keep": false}

    The last ones are optional (a tick from before them sends none):
    `accounts` are the ghosts' own accounts (business.yml
    `tickets.plane.ghosts`); `start` the ones an assignment to which hands
    an item to a ghost, each of `accounts` (for Linear, which has no
    accounts, only `ghosts`: the app's delegation); `intake`: also the
    names of each project's pending intake items, for the tick's duplicate
    check; `backlog` (Plane): also every open item, for the lead's grooming
    (docs/lead.md, "Grooming the backlog"), the texts read from `offset`
    on; `keep` (Plane): also the owner's open items and intake proposals,
    and the items finished or cancelled lately, for the card keeper
    (docs/lead.md, "Keeping the cards true"). options = {accounts, start,
    intake} (and backlog, offset when `backlog` is true; keep, offset when
    `keep` is)."""
    if len(body) > MAX_PLANE_ITEMS_REQUEST_BYTES or _nests_deeper(body, 3):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    projects, label = data.get("projects"), data.get("label")
    if not {"projects", "label"} <= set(data) <= {"projects", "label", "accounts", "start", "intake", "backlog", "offset", "keep"}:
        return None
    if not isinstance(projects, list) or not 1 <= len(projects) <= MAX_PLANE_PROJECTS:
        return None
    if len(set(map(str, projects))) != len(projects) or not all(isinstance(p, str) and _PLANE_IDENT_RE.fullmatch(p) for p in projects):
        return None
    if not isinstance(label, str) or not _PLANE_LABEL_RE.fullmatch(label):
        return None
    accounts, start, intake = data.get("accounts", {}), data.get("start", []), data.get("intake", False)
    if not isinstance(accounts, dict) or len(accounts) > MAX_PLANE_ACCOUNTS:
        return None
    if not all(isinstance(k, str) and _GHOST_ID_RE.fullmatch(k) and isinstance(v, str) and _PLANE_ACCOUNT_RE.fullmatch(v) for k, v in accounts.items()):
        return None
    if len({v.casefold() for v in accounts.values()}) != len(accounts):
        return None
    if not isinstance(start, list) or len(start) > MAX_PLANE_ACCOUNTS or len(set(map(str, start))) != len(start):
        return None
    if not all(isinstance(g, str) and (g in accounts or (g == SHARED_GHOST and not accounts)) for g in start):
        return None
    if not isinstance(intake, bool):
        return None
    backlog, offset = data.get("backlog", False), data.get("offset", 0)
    if not isinstance(backlog, bool) or isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset < 10**6:
        return None
    options = {"accounts": dict(accounts), "start": tuple(start), "intake": intake}
    keep = data.get("keep", False)
    if not isinstance(keep, bool):
        return None
    if backlog:
        options.update(backlog=True, offset=offset)
    if keep:
        options.update(keep=True, offset=offset)
    return tuple(projects), label, options


def _plane_link(value) -> dict | None:
    if not isinstance(value, dict) or set(value) != {"title", "url"}:
        return None
    title, url = value["title"], value["url"]
    if not _lead_text(title, 1, MAX_PLANE_LINK_TITLE_CHARS, one_line=True) or not isinstance(url, str) or not _PLANE_LINK_URL_RE.fullmatch(url):
        return None
    return {"title": title, "url": url}


def parse_plane_updates(body: bytes) -> list | None:
    """What the tick asks the broker to tell Plane, or None:

        {"updates": [{"project": uuid, "item": uuid, "key": "picked/app/12",  (or "project": "<IDENT>", "item": "key:<creation key>")
                      "text": "plain text", "links": [{"title", "url"}],
                      "state": "" | "<state name>" | "group:<group>",
                      "assignee": "" | "<a member's id>" | "app", "as": "" | "<roster id>",
                      "lane": "" | "none" | "needs-owner",
                      "shipping": "" | "pin" | "roll" | "publish" | "check" | "none"}]}

    At most MAX_PLANE_UPDATES, each key once, exactly these fields (the
    `assignee` may be left out: no change), each of its kind and size,
    strictly parsed. The text is plain text: the broker escapes it into the
    comment's HTML, so nothing in it is markup. `as` (optional): the ghost
    (roster id) the update is written as, with its own token when the
    broker has it; the tick takes it from its ledgers. `assignee` (docs/plane.md,
    "Ghosts in Plane"): with a new comment only, the item's bot assignees
    are replaced by that member (a ghost's account when a ghost picks it
    up; the person who handed it over when it comes back); people
    assigned stay. `app` is Linear's: the broker's app as the issue's
    delegate. `lane` (optional, Plane): with a new comment only, the
    item's triage label (`_TRIAGE_LABEL_RE`) is replaced by this one, or
    taken off for `none`; its other labels stay. `shipping` (optional,
    Plane): with a new comment only, the item's `shipping:<step>` label
    (`_SHIPPING_LABEL_RE`) is replaced by this step's, or taken off for
    `none` (docs/plane.md, "Shipping")."""
    if len(body) > MAX_PLANE_UPDATES_BYTES or _nests_deeper(body, 5):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    if not _unicode(data):
        return None
    updates = data.get("updates")
    if set(data) != {"updates"} or not isinstance(updates, list) or len(updates) > MAX_PLANE_UPDATES:
        return None
    out, keys = [], set()
    for update in updates:
        if not isinstance(update, dict) or set(update) - {"assignee", "as", "mention", "lane", "intake_copy", "intake", "repo", "done_when", "blocked_by", "shipping"} \
                != {"project", "item", "key", "text", "links", "state"}:
            return None
        # The lead's "Done when" line (docs/lead.md, "Grooming the backlog"),
        # appended to the item's description while it has none.
        done_when = update.get("done_when", "")
        if not isinstance(done_when, str) or (done_when and not _lead_text(done_when, 20, 400, one_line=True)):
            return None
        # The lead's grooming (docs/lead.md, "Grooming the backlog"): the
        # item's repository, as a `repo:<name>` label, when it has none.
        repo = update.get("repo", "")
        if not isinstance(repo, str) or (repo and not re.fullmatch(r"[A-Za-z0-9._-]{1,45}", repo)):
            return None
        # What the item waits on, as Plane's own blocked-by relations
        # (docs/lead.md, "What a ticket waits on"): at most 5 open items of
        # the same project, by their numbers (`PROJ-n`).
        blocked_by = update.get("blocked_by", [])
        if not isinstance(blocked_by, list) or len(blocked_by) > 5 or len(set(map(str, blocked_by))) != len(blocked_by) \
                or not all(isinstance(r, str) and re.fullmatch(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}", r) for r in blocked_by):
            return None
        # Triage (docs/lead.md): the item's lane label replaced by this one,
        # or `none` for no lane: the lead's decision on a routine proposal.
        lane = update.get("lane", "")
        if lane not in ("", "none", "needs-owner", "queued", "for:lead", "for:coordinator"):
            return None
        shipping = update.get("shipping", "")
        if shipping != "" and shipping not in SHIPPING_STEPS:
            return None
        # What becomes of the intake copy of a proposal moved out of the
        # intake: `keep` (the default) or `remove` (business.yml
        # `tickets.plane.moved_from_intake`).
        copy = update.get("intake_copy", "keep")
        if copy not in ("keep", "remove"):
            return None
        mention = update.get("mention", "")
        if not isinstance(mention, str) or (mention and not _UUID_RE.fullmatch(mention)):
            return None
        acting = update.get("as", "")
        if not isinstance(acting, str) or (acting and not _GHOST_ID_RE.fullmatch(acting)):
            return None
        project, item, key, text, links, state = (update[name] for name in ("project", "item", "key", "text", "links", "state"))
        assignee = update.get("assignee", "")
        if not isinstance(assignee, str) or not (assignee in ("", "app") or _UUID_RE.fullmatch(assignee)):
            return None
        # An item by its id, or by the key it was created with (`key:<key>`,
        # in the project of that identifier): the tick knows the key of an
        # item it asked for, not the id Plane gave it.
        by_key = isinstance(item, str) and (item.startswith("key:") and bool(_PLANE_KEY_RE.fullmatch(item[4:]))
                                            or item.startswith("ref:") and bool(re.fullmatch(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}", item[4:])))
        # A person's accept or decline of a proposal waiting in the intake
        # (docs/sessions.md, "Choices"): the intake's own decision.
        intake = update.get("intake", "")
        if intake not in ("", "accept", "decline"):
            return None
        if by_key:
            if not (isinstance(project, str) and _PLANE_IDENT_RE.fullmatch(project)):
                return None
        elif not all(isinstance(value, str) and _UUID_RE.fullmatch(value) for value in (project, item)):
            return None
        if not isinstance(key, str) or not _PLANE_KEY_RE.fullmatch(key) or (item, key) in keys:
            return None
        if not _lead_text(text, 1, MAX_PLANE_TEXT_CHARS) or not isinstance(links, list) or len(links) > MAX_PLANE_LINKS:
            return None
        shaped = [_plane_link(link) for link in links]
        if None in shaped:
            return None
        if not isinstance(state, str) or not (state == "" or _PLANE_STATE_RE.fullmatch(state)):
            return None
        keys.add((item, key))
        out.append({"project": project, "item": item, "key": key, "text": text, "links": shaped, "state": state, "assignee": assignee, "as": acting,
                    "mention": mention, "lane": lane, "intake_copy": copy, "intake": intake, "repo": repo, "done_when": done_when,
                    "blocked_by": list(blocked_by), "shipping": shipping})
    return out


def parse_notes(body: bytes) -> list | None:
    """The tick's notes for the session store (`Broker.sessions_notes`), or
    None: {"notes": [{run, key, anchor, to, text}]}, at most MAX_NOTES, each
    (run, key) once, exactly these fields, strictly parsed."""
    if len(body) > MAX_NOTES_BYTES or _nests_deeper(body, 4):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    notes = data.get("notes")
    if set(data) != {"notes"} or not isinstance(notes, list) or not 1 <= len(notes) <= MAX_NOTES or not _unicode(data):
        return None
    out, keys = [], set()
    for note in notes:
        if not isinstance(note, dict) or set(note) != {"run", "key", "anchor", "to", "text"}:
            return None
        if not isinstance(note["run"], str) or not _DIGITS_RE.fullmatch(note["run"]):
            return None
        if not isinstance(note["key"], str) or not _SESSION_KEY_RE.fullmatch(note["key"]) or (note["run"], note["key"]) in keys:
            return None
        if not isinstance(note["anchor"], str) or not _SESSION_ANCHOR_RE.fullmatch(note["anchor"]):
            return None
        if not isinstance(note["to"], str) or not _SEND_TO_RE.fullmatch(note["to"]) or not _lead_text(note["text"], 1, MAX_NOTE_TEXT_CHARS):
            return None
        keys.add((note["run"], note["key"]))
        out.append(dict(note))
    return out


def parse_steers(body: bytes) -> list | None:
    """The tick's comments that steer (`Broker.sessions_steers`), or None:
    {"steers": [{key, anchor, author, text}]}, at most MAX_STEERS, each key
    once, exactly these fields, strictly parsed."""
    if len(body) > MAX_STEERS_BYTES or _nests_deeper(body, 4):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    steers = data.get("steers")
    if set(data) != {"steers"} or not isinstance(steers, list) or not 1 <= len(steers) <= MAX_STEERS or not _unicode(data):
        return None
    keys = set()
    for steer in steers:
        if not isinstance(steer, dict) or set(steer) != {"key", "anchor", "author", "text"}:
            return None
        if not isinstance(steer["key"], str) or not _STEER_KEY_RE.fullmatch(steer["key"]) or steer["key"] in keys:
            return None
        if not isinstance(steer["anchor"], str) or not _SESSION_ANCHOR_RE.fullmatch(steer["anchor"]):
            return None
        if not isinstance(steer["author"], str) or not _LOGIN_RE.fullmatch(steer["author"]) or not _lead_text(steer["text"], 1, MAX_STEER_TEXT_CHARS):
            return None
        keys.add(steer["key"])
    return steers


def plane_comment_html(text: str, links: list, mention: str = "") -> str:
    """A comment's HTML from plain text and links: every character of the
    text escaped, paragraphs at blank lines, line breaks kept; each link one
    list item. Nothing the tick sent is markup here, and Plane cleans the
    HTML again (nh3) before it keeps it."""
    import html
    paragraphs = [part for part in text.replace("\r\n", "\n").split("\n\n") if part.strip()]
    out = "".join("<p>" + "<br>".join(html.escape(line) for line in part.strip("\n").split("\n")) + "</p>" for part in paragraphs)
    if mention and _UUID_RE.fullmatch(mention):
        # Plane's own mention: the member it names is told (its editor's markup).
        out = f'<p><mention-component entity_name="user_mention" entity_identifier="{mention}"></mention-component></p>' + out
    if links:
        out += "<ul>" + "".join(f'<li><a href="{html.escape(link["url"], quote=True)}">{html.escape(link["title"])}</a></li>' for link in links) + "</ul>"
    return out


def parse_create_request(body: bytes) -> list | None:
    """The items the tick asks the broker to create in the business's
    tracker, or None:

        {"items": [{"key": "lead/<id>", "project": "<IDENT or team key>",
                    "title": "one line", "text": "plain text",
                    "labels": ["meeting:2026-11-29", "board:todo"],
                    "assignee": "" | "<a member's display name>",
                    "link": null | {"title", "url": "https://..."},
                    "fields": {"module": "<name>", "cycle": "current" | "next",
                               "estimate": "<a value of the scale>", "parent": "<REF-12>",
                               "due": "YYYY-MM-DD", "priority": "urgent" | "high" | "medium" | "low" | "none"},
                    "intake": false, "ghost": "" | "<roster id>"}]}
                    (`fields`, `intake` and `ghost` optional, each key of `fields` optional)

    At most MAX_CREATE_ITEMS, each key once, exactly these fields (`intake`
    and `ghost` may be left out), strictly parsed. `intake` (Plane): the
    item goes to the project's intake, pending a member's decision, rather
    than among its work items; `ghost`: the ghost that filed it, whose own
    account files it there when the broker has its token (else the shared
    one's does). The text is plain text: the broker escapes it into the tracker's
    markup itself, so nothing in it is a link, a mention or formatting. The
    labels are the system's own (`_CREATE_LABEL_RE`, made when missing) or
    names of labels the tracker has (`_CATALOG_LABEL_RE`, never made);
    `agent-filed` is added. `fields` are held to the tracker's catalog when
    the item is made: one the tracker does not have is left out and said.
    An item keyed `parts/...` is a part of an item the lead split: it must
    have a parent and exactly one `repo:` label, and is never a proposal; it
    is made on the parts' own allowance (`MAX_PART_CREATES_PER_DAY`)."""
    if len(body) > MAX_CREATE_BYTES or _nests_deeper(body, 7):   # {items: [{doc: {sections: [{...}]}}]}
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    if not _unicode(data):
        return None
    items = data.get("items")
    if set(data) != {"items"} or not isinstance(items, list) or not 1 <= len(items) <= MAX_CREATE_ITEMS:
        return None
    out, keys = [], set()
    for item in items:
        base = {"key", "project", "title", "text", "labels", "assignee", "link"}
        if not isinstance(item, dict) or set(item) - {"fields", "intake", "ghost", "doc"} != base:
            return None
        doc = parse_doc(item["doc"]) if "doc" in item else None
        if "doc" in item and doc is None:
            return None
        fields = item.get("fields", {})
        if not isinstance(fields, dict) or not set(fields) <= set(_CREATE_FIELD_KEYS):
            return None
        for name, value in fields.items():
            if not isinstance(value, str) or not {
                "module": lambda v: _lead_text(v, 1, MAX_CATALOG_TEXT, one_line=True) and bool(v.strip()),
                "cycle": lambda v: v in ("current", "next"),
                "estimate": lambda v: bool(re.fullmatch(r"[A-Za-z0-9.]{1,10}", v)),
                "parent": lambda v: bool(_CREATE_REF_RE.fullmatch(v)),
                "due": lambda v: bool(_CREATE_DUE_RE.fullmatch(v)),
                "priority": lambda v: v in PLANE_PRIORITIES,
            }[name](value):
                return None
        key, project, title, text, labels, assignee, link = (item[name] for name in ("key", "project", "title", "text", "labels", "assignee", "link"))
        intake, ghost = item.get("intake", False), item.get("ghost", "")
        if not isinstance(intake, bool) or not isinstance(ghost, str) or (ghost and not _GHOST_ID_RE.fullmatch(ghost)):
            return None
        if not isinstance(key, str) or not _PLANE_KEY_RE.fullmatch(key) or key in keys:
            return None
        # A part of an item the lead split: a sub-item (a parent), never a
        # proposal, with exactly one `repo:` label (`part_item`).
        if key.startswith(PART_KEY_PREFIX) and (intake or "parent" not in fields or not isinstance(labels, list)
                                                or sum(1 for label in labels if isinstance(label, str) and label.startswith("repo:")) != 1):
            return None
        if not isinstance(project, str) or not _PLANE_IDENT_RE.fullmatch(project):
            return None
        if not _lead_text(title, 1, MAX_CREATE_TITLE_CHARS, one_line=True) or not title.strip() or not _lead_text(text, 0, MAX_CREATE_TEXT_CHARS):
            return None
        if (not isinstance(labels, list) or len(labels) > MAX_CREATE_LABELS or len(set(map(str, labels))) != len(labels)
                or not all(isinstance(label, str) and (_CREATE_LABEL_RE.fullmatch(label) or (_CATALOG_LABEL_RE.fullmatch(label)
                                                                                             and not label.startswith(_SYSTEM_PREFIXES))) for label in labels)
                or CREATE_LABEL in labels or any(start_label(label) for label in labels)):
            return None
        if not isinstance(assignee, str) or (assignee and not _ASSIGNEE_RE.fullmatch(assignee)):
            return None
        shaped = None if link is None else _plane_link(link)
        if link is not None and shaped is None:
            return None
        keys.add(key)
        out.append({"key": key, "project": project, "title": title.strip(), "text": text, "labels": [CREATE_LABEL, *labels], "assignee": assignee,
                    "link": shaped, "fields": dict(fields), "intake": intake, "ghost": ghost, "doc": doc})
    return out


DOC_RENDERS = "doc"                   # what the items document says this broker renders (`renders`)
MAX_DOC_SECTIONS = 12
MAX_DOC_HEADING = 60
MAX_DOC_TEXT = 2000
MAX_DOC_LABEL = 40
DOC_DETAILS_HEADING = "Details for whoever does the work"
DOC_FOOTER = "For the system: key "


def parse_doc(value) -> dict | None:
    """A created item's document (docs/ticket-style.md, agentlib/ticketstyle.py
    `document`): {"sections": [{"heading", "text"}], "details": [{"label",
    "text"}]}, all plain text, strictly shaped, or None. The broker renders it
    in the tracker's markup itself, escaping every text once, and writes the
    footer (the key) itself: nothing in it is markup."""
    if not isinstance(value, dict) or set(value) != {"sections", "details"}:
        return None
    sections, details = value["sections"], value["details"]
    if not isinstance(sections, list) or not 1 <= len(sections) <= MAX_DOC_SECTIONS or not isinstance(details, list) or len(details) > MAX_DOC_SECTIONS:
        return None
    for section in sections:
        if (not isinstance(section, dict) or set(section) != {"heading", "text"} or not _lead_text(section["heading"], 1, MAX_DOC_HEADING, one_line=True)
                or not _lead_text(section["text"], 1, MAX_DOC_TEXT) or not section["heading"].strip() or not section["text"].strip()):
            return None
    for detail in details:
        if (not isinstance(detail, dict) or set(detail) != {"label", "text"} or not _lead_text(detail["label"], 1, MAX_DOC_LABEL, one_line=True)
                or not _lead_text(detail["text"], 0, MAX_DOC_TEXT)):
            return None
    return {"sections": [dict(s) for s in sections], "details": [dict(d) for d in details]}


def plane_doc_html(doc: dict, key: str) -> str:
    """A document as Plane's HTML: each section a heading and its text, the
    details as a list under their own heading, the key in a small line last.
    Every text escaped exactly once; Plane cleans the HTML again (nh3)."""
    import html
    out = []
    for section in doc["sections"]:
        lines = [line for line in section["text"].replace("\r\n", "\n").split("\n") if line.strip()]
        out.append(f"<h3>{html.escape(section['heading'].strip())}</h3>" + "".join(f"<p>{html.escape(line.strip())}</p>" for line in lines))
    if doc["details"]:
        out.append(f"<h3>{DOC_DETAILS_HEADING}</h3><ul>" + "".join(
            f"<li><strong>{html.escape(d['label'].strip())}:</strong> {html.escape(' '.join(d['text'].split()))}</li>" for d in doc["details"]) + "</ul>")
    out.append(f"<p><sub>{html.escape(DOC_FOOTER + key)}</sub></p>")
    return "".join(out)


def start_label(name: str) -> bool:
    """A label that makes an item ready for a ghost (`ghost-ready`,
    `agent-ready`, a business's own `…-ready`): never put on an item the
    system creates, and never offered in the catalog. Starting work stays
    the tick's decision, on its own records."""
    return name.casefold().rstrip().endswith("ready")


def system_label(name: str) -> bool:
    """A label the broker may make in the tracker (the system's own)."""
    return name == CREATE_LABEL or bool(_CREATE_LABEL_RE.fullmatch(name))


def catalog_cycles(cycles: list, today: str) -> list:
    """The catalog's cycles, each with `when`: current (today is in it),
    next (the first to start after today), past or later. Dates as
    YYYY-MM-DD strings, which sort as dates."""
    upcoming = sorted((c for c in cycles if c["start"] and c["start"] > today), key=lambda c: c["start"])
    following = upcoming[0]["name"] if upcoming else None
    out = []
    for cycle in cycles:
        if cycle["start"] and cycle["end"] and cycle["start"] <= today <= cycle["end"]:
            when = "current"
        elif cycle["name"] == following and cycle["start"] and cycle["start"] > today:
            when = "next"
        elif cycle["end"] and cycle["end"] < today:
            when = "past"
        else:
            when = "later"
        out.append(dict(cycle, when=when))
    return out


def _catalog_text(value, high: int = MAX_CATALOG_TEXT) -> str:
    return " ".join(value.split())[:high] if isinstance(value, str) else ""


def _catalog_day(value) -> str | None:
    return value[:10] if isinstance(value, str) and _CREATE_DUE_RE.fullmatch(value[:10]) else None


MAX_ADMIN_PROPOSE_BYTES = 32768
_ADMIN_KEY_RE = re.compile(r"schedule/[a-z0-9][a-z0-9-]{0,48}/[0-9]{1,15}/[1-9]")


def parse_admin_propose(body: bytes) -> list | None:
    """{"items": [{"key": "schedule/<id>/<run>/<n>", "arguments": {...}}]},
    at most 3, each key once, strictly; the arguments' fields are checked
    against the business's spec later (admin.py `check_arguments`)."""
    try:
        data = _json_object(body)
    except ValueError:
        return None
    items = data.get("items")
    if set(data) != {"items"} or not isinstance(items, list) or not 1 <= len(items) <= 3:
        return None
    out, keys = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"key", "arguments"} or not isinstance(item["key"], str) or not _ADMIN_KEY_RE.fullmatch(item["key"]):
            return None
        if item["key"] in keys or not isinstance(item["arguments"], dict) or len(item["arguments"]) > 20:
            return None
        keys.add(item["key"])
        out.append({"key": item["key"], "arguments": item["arguments"]})
    return out


# An act's `string` field may hold admin.MAX_TEXT_CHARS (32,000) characters
# (docs/tools.md, "Large fields"): a request takes one such field in any
# JSON escaping (12 bytes at most a character, an astral one as two
# `\\uXXXX`) beside the rest. The tick's run of acts is smaller still: the
# file job holds a run's acts to actrequests.MAX_BLOCK_CHARS.
MAX_ADMIN_ACT_BYTES = 12 * admin_module.MAX_TEXT_CHARS + 32768
_ACT_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")


def parse_admin_act(body: bytes) -> list | None:
    """{"items": [{"key": "schedule/<id>/<run>/<n>", "act": "<name>",
    "arguments": {...}}]}, at most MAX_ACT_ITEMS (8), each key once, strictly; the
    arguments are checked against the act's own limits later (acts.py)."""
    try:
        data = _json_object(body)
    except ValueError:
        return None
    items = data.get("items")
    if set(data) != {"items"} or not isinstance(items, list) or not 1 <= len(items) <= MAX_ACT_ITEMS:
        return None
    out, keys = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"key", "act", "arguments"} or not isinstance(item["key"], str) or not _ADMIN_KEY_RE.fullmatch(item["key"]):
            return None
        if item["key"] in keys or not isinstance(item["act"], str) or not _ACT_NAME_RE.fullmatch(item["act"]):
            return None
        if not isinstance(item["arguments"], dict) or len(item["arguments"]) > 20:
            return None
        keys.add(item["key"])
        out.append({"key": item["key"], "act": item["act"], "arguments": item["arguments"]})
    return out


def description_has_key(description, key: str) -> bool:
    """Does a Plane description carry this key as its footer, in either form
    the system has written (`Key: <key>`, or `For the system: key <key>`)?
    The key must stand alone: `ghost/9/author/1` is not in `.../author/10`."""
    import html
    text = html.unescape(re.sub(r"<[^>]*>", " ", str(description or "")))
    return re.search(r"(?:\bKey:|For the system: key)\s+" + re.escape(key) + r"(?![A-Za-z0-9/._-])", text) is not None


def plane_description_html(text: str) -> str:
    """A created item's description from plain text: every character
    escaped, paragraphs at blank lines, line breaks kept."""
    return plane_comment_html(text, []) if text.strip() else ""


class CreateBudget:
    """How many items each business's tracker was given in the last
    CREATE_DAY_SECONDS (both trackers together), in memory: a restart
    forgets it, and the tick's own caps (policy.yml, a schedule's
    `may_file`) and the keys still hold. `take` reserves before the calls;
    `give_back` returns what was not created."""

    def __init__(self, limit: int = MAX_CREATES_PER_DAY, clock=time.time):
        self.limit = limit
        self._clock = clock
        self._lock = threading.Lock()
        self._times: dict = {}

    def take(self, business: str, wanted: int) -> int:
        now = self._clock()
        with self._lock:
            held = [t for t in self._times.get(business, []) if 0 <= now - t < CREATE_DAY_SECONDS]
            granted = max(0, min(wanted, self.limit - len(held)))
            self._times[business] = held + [now] * granted
            return granted

    def give_back(self, business: str, unused: int) -> None:
        if unused <= 0:
            return
        with self._lock:
            held = self._times.get(business, [])
            self._times[business] = held[:max(0, len(held) - unused)]


def parse_snapshot_request(body: bytes, asks: bool = False) -> tuple | None:
    """What a schedule's observe job asks a snapshot of: (project
    identifiers or team keys, the documents' project name or ""), or None.
    {"projects": ["BROMI"], "documents": ""}, exactly, strictly. With
    `asks`, also whether it asks for the owner's requests (`"asks": true`,
    optional): (projects, documents, asks)."""
    if len(body) > MAX_SNAPSHOT_REQUEST_BYTES or _nests_deeper(body, 3):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    projects, documents = data.get("projects"), data.get("documents")
    wanted = data.get("asks", False)
    allowed = {"projects", "documents", "asks"} if asks else {"projects", "documents"}
    if not {"projects", "documents"} <= set(data) <= allowed or not isinstance(wanted, bool):
        return None
    if not isinstance(projects, list) or not 1 <= len(projects) <= MAX_PLANE_PROJECTS:
        return None
    if len(set(map(str, projects))) != len(projects) or not all(isinstance(p, str) and _PLANE_IDENT_RE.fullmatch(p) for p in projects):
        return None
    if not isinstance(documents, str) or (documents and not _DOCUMENTS_PROJECT_RE.fullmatch(documents)):
        return None
    return (tuple(projects), documents, wanted) if asks else (tuple(projects), documents)


# "the owner, 2026-12-02: ..." or "the owner: ...": how a ticket quotes what the owner asked for.
_OWNER_RE = re.compile(r"\bthe owner(?:,\s*(20[0-9]{2}-[01][0-9]-[0-3][0-9]))?\s*[,:]?\s*", re.IGNORECASE)
_QUOTED_RE = re.compile(r"[\"“]([^\"”]{3,})[\"”]")


def owner_quote(text: str) -> tuple | None:
    """(date or None, the quoted line) when an item's text quotes the owner:
    the first words in quotation marks after "the owner", or else the rest
    of that sentence, at most MAX_ASK_QUOTE_CHARS. None when it quotes no one."""
    for found in _OWNER_RE.finditer(text or ""):
        if found.group(1) is None and not text[found.start():found.end()].rstrip().endswith(":"):
            continue
        rest = text[found.end():found.end() + 1200].split("If accepted")[0]
        quoted = _QUOTED_RE.search(rest)
        line = quoted.group(1) if quoted else re.split(r"(?<=[.!?])\s", rest.strip(), maxsplit=1)[0]
        line = " ".join(line.split())
        if not line:
            continue
        if len(line) > MAX_ASK_QUOTE_CHARS:
            line = line[:MAX_ASK_QUOTE_CHARS - 1].rsplit(" ", 1)[0] + "…"
        return found.group(1), line
    return None


def parse_meeting_request(body: bytes) -> tuple | None:
    """What a meeting job's observe job asks for: (project identifiers or team
    keys, the documents' project name or "", a date or "" for the newest),
    or None. {"projects": ["BROMI"], "documents": "", "date": "2026-11-29"},
    exactly, strictly."""
    if len(body) > MAX_SNAPSHOT_REQUEST_BYTES or _nests_deeper(body, 3):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    if set(data) != {"projects", "documents", "date"}:
        return None
    parsed = parse_snapshot_request(json.dumps({"projects": data["projects"], "documents": data["documents"]}).encode())
    date = data["date"]
    if parsed is None or not isinstance(date, str) or (date and not _MEETING_DATE_RE.fullmatch(date)):
        return None
    return parsed[0], parsed[1], date


def meeting_answer(kind: str, found: dict | None, why: str = "") -> dict:
    """The meeting route's answer: the record, or null with the reason."""
    return {"schema": 1, "kind": kind, "meeting": found, "why": why if found is None else ""}


def parse_index_request(body: bytes) -> tuple | None:
    """What the tick asks the tracker index of: project identifiers (or
    team keys), or None. {"projects": ["BROMI", "GHOST"]}, exactly, strictly."""
    if len(body) > MAX_SNAPSHOT_REQUEST_BYTES or _nests_deeper(body, 3):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    projects = data.get("projects")
    if set(data) != {"projects"} or not isinstance(projects, list) or not 1 <= len(projects) <= MAX_PLANE_PROJECTS:
        return None
    if len(set(map(str, projects))) != len(projects) or not all(isinstance(p, str) and _PLANE_IDENT_RE.fullmatch(p) for p in projects):
        return None
    return tuple(projects)


def parse_linear_index_request(body: bytes) -> tuple | None:
    """What the tick asks Linear's index of (docs/sessions.md, "The
    tracker"), or None: team keys and the business's privacy rule (the
    hub's, docs/hub.md), strictly.

        {"projects": ["NOL"], "policy": {"titles": "neutral" | "tracker", "trusted": ["<user id>", ...]}}"""
    if len(body) > MAX_SNAPSHOT_REQUEST_BYTES or _nests_deeper(body, 3):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    if set(data) != {"projects", "policy"}:
        return None
    projects = parse_index_request(json.dumps({"projects": data["projects"]}).encode("ascii"))
    policy = data["policy"]
    if projects is None or not isinstance(policy, dict) or set(policy) != {"titles", "trusted"} or policy["titles"] not in MIRROR_TITLES:
        return None
    trusted = policy["trusted"]
    if not isinstance(trusted, list) or len(trusted) > MAX_MIRROR_TRUSTED or not all(isinstance(t, str) and _UUID_RE.fullmatch(t) for t in trusted):
        return None
    return projects, {"titles": policy["titles"], "trusted": tuple(trusted)}


def parse_mirror_request(body: bytes) -> dict | None:
    """What the tick asks the tracker hub to mirror, or None:

        {"source": "linear", "project": "GHOST",
         "policy": {"body": "link_only" | "full", "titles": "neutral" | "tracker",
                    "trusted": ["<the tracker's user id>", ...]},
         "items": [{"item": "<the external ticket's id>", "ghost": null | "<roster id>",
                    "key", "text", "links", "state"}]}

    At most MAX_MIRROR_ITEMS, each item once, exactly these fields, strictly
    parsed; `key`, `text`, `links` and `state` as an update's
    (`parse_plane_updates`), said on the internal item."""
    if len(body) > MAX_MIRROR_BYTES or _nests_deeper(body, 5):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    if not _unicode(data) or set(data) != {"source", "project", "policy", "items"}:
        return None
    source, project, policy, items = data["source"], data["project"], data["policy"], data["items"]
    if source not in MIRROR_SOURCES or not isinstance(project, str) or not _PLANE_IDENT_RE.fullmatch(project):
        return None
    if not isinstance(policy, dict) or set(policy) != {"body", "titles", "trusted"} or policy["body"] not in MIRROR_BODIES or policy["titles"] not in MIRROR_TITLES:
        return None
    trusted = policy["trusted"]
    if not isinstance(trusted, list) or len(trusted) > MAX_MIRROR_TRUSTED or not all(isinstance(t, str) and _UUID_RE.fullmatch(t) for t in trusted):
        return None
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_MIRROR_ITEMS:
        return None
    out, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"item", "ghost", "key", "text", "links", "state"}:
            return None
        if not isinstance(item["item"], str) or not _UUID_RE.fullmatch(item["item"]) or (item["item"], item["key"]) in seen:
            return None
        if item["ghost"] is not None and not (isinstance(item["ghost"], str) and _GHOST_ID_RE.fullmatch(item["ghost"])):
            return None
        if not isinstance(item["key"], str) or not _PLANE_KEY_RE.fullmatch(item["key"]) or not _lead_text(item["text"], 1, MAX_PLANE_TEXT_CHARS):
            return None
        if not isinstance(item["links"], list) or len(item["links"]) > MAX_PLANE_LINKS:
            return None
        links = [_plane_link(link) for link in item["links"]]
        if None in links or not isinstance(item["state"], str) or not (item["state"] == "" or _PLANE_STATE_RE.fullmatch(item["state"])):
            return None
        seen.add((item["item"], item["key"]))
        out.append({**item, "links": links})
    return {"source": source, "project": project, "policy": {"body": policy["body"], "titles": policy["titles"], "trusted": tuple(trusted)}, "items": out}


# A failed mirror item's reason as the log may carry it: a short code, nothing else.
_REASON_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
MAX_FAILED_WHY = 10


def mirror_fields(source: str, meta: dict | None, viewer: str | None, policy: dict) -> dict:
    """What the internal item says of the external ticket, one way, under the
    business's privacy rule (docs/hub.md): the tracker's title and
    description only when its author is trusted (a listed user, or the
    identity the broker acts as) and the business copies bodies; otherwise
    link only: a neutral title (or the tracker's, if the business allows
    it), no description. Never a comment."""
    name = {"linear": "Linear"}[source]
    if meta is None:
        return {"gone": True}
    ref = meta.get("ref") or "ticket"
    trusted = bool(meta.get("creator")) and (meta["creator"] in policy["trusted"] or meta["creator"] == viewer)
    full = trusted and policy["body"] == "full"
    title = meta.get("title") if (trusted or policy["titles"] == "tracker") and meta.get("title") else f"{name} {ref}"
    if full:
        text = f"Mirrored from {name} {ref}; the title and description are {name}'s, copied one way.\n\n" + (meta.get("description") or "")
    else:
        text = f"Mirrored from {name} {ref}, link only: the ticket's text stays in {name}."
    return {"gone": False, "link_only": not full, "name": f"{title}"[:MAX_PLANE_NAME_CHARS], "text": text[:MAX_MIRROR_TEXT_CHARS],
            "priority": LINEAR_PRIORITY.get(meta.get("priority"), "none") if source == "linear" else "none", "url": meta.get("url"), "ref": ref,
            "closed": meta.get("group") in ("completed", "cancelled") or bool(meta.get("archived"))}


_BOT_DOMAIN = "@bots.invalid"
_GHOST_ID_RE = re.compile(r"[a-z0-9][a-z0-9_]{0,39}")


def plane_member_kind(email, workspace: str) -> tuple:
    """(kind, ghost id) of a Plane member, from the address the lab's Plane
    jobs give the bot users they make (helm/plane, docs/plane.md): a ghost's
    own account `bot_ghost_<id>_<workspace>`, the shared `bot_ghosts_<workspace>`
    (any ghost), another bot user, or a person. The address itself is never
    passed on."""
    if not isinstance(email, str) or not email.endswith(_BOT_DOMAIN):
        return "person", None
    local = email[:-len(_BOT_DOMAIN)]
    suffix = f"_{workspace}"
    if local.startswith("bot_ghost_") and local.endswith(suffix):
        ghost = local[len("bot_ghost_"):-len(suffix)]
        if _GHOST_ID_RE.fullmatch(ghost):
            return "ghost", ghost
    if local == f"bot_ghosts{suffix}":
        return "ghost", None
    return "bot", None


def _plane_date(value) -> str | None:
    """A date as Plane keeps a target or start date (YYYY-MM-DD, or a time
    whose date part is that)."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:[T ][0-9:.+Z-]{0,32})?", value)
    return match.group(1) if match else None


def plain_text(value: str, limit: int = MAX_SNAPSHOT_TEXT_CHARS) -> tuple:
    """(text, truncated): an item's description as plain text, tags
    dropped, blocks as lines, entities resolved, at most `limit`
    characters."""
    import html as html_mod
    import html.parser

    class Text(html.parser.HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts = []

        def handle_starttag(self, tag, attrs):
            if tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre"):
                self.parts.append("\n")

        def handle_data(self, data):
            self.parts.append(data)

    parser = Text()
    try:
        parser.feed(value or "")
        parser.close()
        text = "".join(parser.parts)
    except Exception:  # noqa: BLE001 - a description that will not parse is shown as its escaped source
        text = html_mod.unescape(re.sub(r"<[^>]{0,500}>", " ", value or ""))
    text = re.sub(r"[ \t]+", " ", _CONTROL_RE.sub("", text))
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text[:limit], len(text) > limit


class PlaneDesk:
    """The broker's way to each business's Plane (docs/plane.md in the
    control repository). It holds a site per business and reads the API
    token from `<token_dir>/<business>/plane_token` on every request (a
    rotated token, or a bot member's in place of a person's, works on the
    next request; no restart). The token goes to Plane in `X-Api-Key` and
    nowhere else: not in an answer, not in a log line.

    Three things the tick may ask, and nothing more (`items`, `updates`,
    `create`): the ready work items of named projects of the one configured
    workspace, short comments, links and state changes on items of that
    workspace, and new work items there, keyed and capped (`create`). It
    cannot delete or edit a work item's text, read a comment, or act in
    another workspace.

    In memory: the projects', labels' and states' ids (a few minutes), and
    the keys of the updates Plane already has (`delivered`, a week), so a
    tick that asks for the same update again costs no call to Plane. A
    restart forgets both; Plane itself refuses a comment with a key it has
    (409), so nothing is said twice."""

    def __init__(self, sites: dict | None = None, token_dir: str = "", send=_plane_send, clock=time.time, monotonic=time.monotonic):
        self.sites = dict(sites or {})
        self.token_dir = token_dir
        self._send = send
        self._clock = clock
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._cache: dict = {}
        self._handed_memo: dict = {}
        self._delivered: dict = {}
        # Items this process created or found by their key, by (business,
        # project id, key): (item id, sequence, when) (`create`). A key the
        # tick sends again is answered `present` from here, with no call.
        self._made: dict = {}
        # The backlog's texts read before, by (business, item id), with the item's
        # `updated_at` then (`_backlog`): an unchanged item is not read again.
        self._backlog_texts: dict = {}
        # The ready items read before, by (business, item id): (`updated_at` then, the item as read).
        self._ready_items: dict = {}
        # The moves out of the intake this process made, (business, project
        # identifier) -> {key: {from, to}}, for the items document (`moved`).
        self._moves: dict = {}
        self._unlandable: dict = {}     # updates by creation key whose item could not be found: reported once, then dropped
        # What the shift doctor sees of the token (credentials.py): when
        # Plane last took it and last refused it. Never the value.
        self.book = CredentialBook(clock)

    def expires_at(self, business: str) -> float | None:
        """When the token expires, from the operator's metadata file
        beside it (`plane_token_expires`), or None."""
        return read_moment(os.path.join(self.token_dir, business, PLANE_TOKEN_FILE + "_expires")) if self.token_dir else None

    def _note(self, site: PlaneSite, status: int, kind: str = "api_key") -> None:
        business = next((name for name, known in self.sites.items() if known is site), None)
        if business is None:
            return
        # The ghosts' own tokens are one entry of their own: a refused
        # ghost token never reads as the shared token refused.
        name = "plane" if kind == "api_key" else "plane_ghosts"
        if status in (401, 403):
            self.book.refused(business, name, kind, f"http_{status}")
        elif 200 <= status < 300:
            self.book.ok(business, name, kind)

    def token(self, business: str) -> str | None:
        if not self.token_dir:
            return None
        path = os.path.join(self.token_dir, business, PLANE_TOKEN_FILE)
        try:
            with open(path, "rb") as handle:
                raw = handle.read(1024)
        except OSError:
            return None
        try:
            value = raw.decode("ascii").strip()
        except UnicodeDecodeError:
            return None
        return value if _PLANE_TOKEN_RE.fullmatch(value) else None

    def ghost_token(self, business: str, ghost: str) -> str | None:
        """A ghost's own token (`<token_dir>/<business>/ghosts/<roster id>`,
        one file per ghost, which the lab's secret store renders from one
        seed the broker never sees), or None: then the shared one acts."""
        if not self.token_dir or not _GHOST_ID_RE.fullmatch(ghost or ""):
            return None
        try:
            with open(os.path.join(self.token_dir, business, "ghosts", ghost), "rb") as handle:
                value = handle.read(1024).decode("ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return value if _PLANE_TOKEN_RE.fullmatch(value) else None

    def ghost_tokens(self, business: str) -> int:
        """How many ghosts' token files the business has (for the start
        line; never a value)."""
        try:
            return sum(1 for name in os.listdir(os.path.join(self.token_dir, business, "ghosts")) if _GHOST_ID_RE.fullmatch(name))
        except OSError:
            return 0

    def acting(self, business: str, ghost: str) -> tuple:
        """(token, kind) a write as `ghost` sends: the ghost's own when the
        broker has it (kind `ghost_token`), else the shared one's
        (`api_key`). `ghost` comes from the tick (a ledger line's ghost,
        docs/plane.md "Ghosts in Plane"), never from a model."""
        own = self.ghost_token(business, ghost) if ghost else None
        return (own, "ghost_token") if own else (self.token(business), "api_key")

    # ------------------------------------------------------------ calls

    def _call(self, site: PlaneSite, token: str, method: str, path: str, deadline: float, body: dict | None = None, kind: str = "api_key"):
        """(status, parsed JSON or None) of one call. Raises PlaneError when
        the request's time is used up or nothing answered. `kind` is which
        credential the token is, for the shift doctor's book."""
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            raise PlaneError("deadline")
        headers = {"X-Api-Key": token, "Accept": "application/json", "User-Agent": "agent-broker"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        status, raw = self._send(method, f"{site.url}/api/v1/workspaces/{site.workspace}/{path}", headers, data, min(PLANE_CALL_SECONDS, remaining))
        self._note(site, status, kind)
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, RecursionError):
            parsed = None
        return status, parsed

    def _get(self, site, token, path: str, deadline: float):
        status, data = self._call(site, token, "GET", path, deadline)
        if status != 200:
            raise PlaneError(f"get_{path.split('/', 1)[0]}", status)
        return data

    def _results(self, site, token, path: str, deadline: float, pages: int = 5) -> list:
        """Every entry of a paginated list (`results`), following Plane's
        cursor, at most `pages` pages of `per_page`."""
        out, cursor = [], ""
        for _ in range(pages):
            separator = "&" if "?" in path else "?"
            data = self._get(site, token, path + (f"{separator}cursor={urllib.parse.quote(cursor, safe=':')}" if cursor else ""), deadline)
            if not isinstance(data, dict) or not isinstance(data.get("results"), list):
                raise PlaneError("not_a_list")
            out += [entry for entry in data["results"] if isinstance(entry, dict)]
            cursor = data.get("next_cursor") if data.get("next_page_results") is True else ""
            if not isinstance(cursor, str) or not re.fullmatch(r"[0-9]{1,6}:[0-9]{1,6}:[01]", cursor or "x"):
                break
        return out

    def _cached(self, key: tuple, make):
        now = self._monotonic()
        with self._lock:
            held = self._cache.get(key)
            if held and now - held[0] < PLANE_CACHE_SECONDS:
                return held[1]
        value = make()
        with self._lock:
            self._cache[key] = (now, value)
        return value

    def _projects(self, business, site, token, deadline) -> dict:
        def make():
            found = {}
            for entry in self._results(site, token, "projects/?per_page=100", deadline):
                identifier, project_id = entry.get("identifier"), entry.get("id")
                if isinstance(identifier, str) and isinstance(project_id, str) and _UUID_RE.fullmatch(project_id):
                    found[identifier] = project_id
            return found
        return self._cached((business, "projects"), make)

    def _states(self, business, site, token, project_id, deadline) -> dict:
        def make():
            found = {}
            for entry in self._results(site, token, f"projects/{project_id}/states/?per_page=100", deadline):
                state_id, name, group = entry.get("id"), entry.get("name"), entry.get("group")
                sequence = entry.get("sequence") if _number(entry.get("sequence")) else 0
                if isinstance(state_id, str) and _UUID_RE.fullmatch(state_id) and isinstance(name, str) and group in PLANE_GROUPS:
                    found[state_id] = {"name": name[:100], "group": group, "sequence": sequence}
            return found
        return self._cached((business, "states", project_id), make)

    def _labels(self, business, site, token, project_id, deadline) -> dict:
        def make():
            found = {}
            for entry in self._results(site, token, f"projects/{project_id}/labels/?per_page=1000", deadline):
                label_id, name = entry.get("id"), entry.get("name")
                if isinstance(label_id, str) and _UUID_RE.fullmatch(label_id) and isinstance(name, str):
                    found[label_id] = name[:100]
            return found
        return self._cached((business, "labels", project_id), make)

    def _members(self, business, site, token, deadline) -> dict:
        def make():
            data = self._get(site, token, "members/", deadline)
            found = {}
            for entry in data if isinstance(data, list) else []:
                if not isinstance(entry, dict):
                    continue
                member, role = entry.get("id"), entry.get("role")
                if isinstance(member, str) and _UUID_RE.fullmatch(member) and isinstance(role, int) and not isinstance(role, bool):
                    name = entry.get("display_name") if isinstance(entry.get("display_name"), str) else ""
                    kind, ghost = plane_member_kind(entry.get("email"), site.workspace)
                    # The address is kept here only, to find a ghost's
                    # account (business.yml `tickets.plane.ghosts`); no
                    # answer carries it.
                    email = entry.get("email") if isinstance(entry.get("email"), str) and len(entry["email"]) <= 255 else ""
                    found[member] = {"name": name[:100], "role": role, "kind": kind, "ghost": ghost, "email": email.casefold(), "bot": kind != "person"}
            return found
        return self._cached((business, "members"), make)

    @staticmethod
    def resolve(members: dict, accounts: dict) -> dict:
        """{roster id: the member id of its account, or None}: the one
        workspace member (not a guest) with that address."""
        out = {}
        for ghost, address in accounts.items():
            found = [member for member, held in members.items() if held["email"] and held["email"] == address.casefold() and held["role"] >= 15]
            out[ghost] = found[0] if len(found) == 1 else None
        return out

    # ---------------------------------------------------------- catalog

    def _modules(self, business, site, token, project_id, deadline) -> list:
        def make():
            found = []
            for entry in self._results(site, token, f"projects/{project_id}/modules/?per_page=100", deadline, pages=2):
                module_id, name = entry.get("id"), _catalog_text(entry.get("name"))
                if isinstance(module_id, str) and _UUID_RE.fullmatch(module_id) and name and not entry.get("archived_at"):
                    found.append({"id": module_id, "name": name, "status": _catalog_text(entry.get("status"), 20),
                                  "start": _catalog_day(entry.get("start_date")), "target": _catalog_day(entry.get("target_date")),
                                  "about": _catalog_text(entry.get("description"))})
            return found[:MAX_CATALOG_ENTRIES]
        return self._cached((business, "modules", project_id), make)

    def _blockers(self, site, token, project_id, work_id: str, deadline) -> list | None:
        """The ids of the items this one is blocked by, from Plane's
        relations route (Plane 1.5.1 serves GET and POST
        `work-items/<id>/relations/`): grouped by type ({"blocked_by": [...]})
        or as relation rows ([{"relation_type": "blocked_by", ...}]), each an
        id or an object with one. None when Plane did not answer."""
        try:
            status, data = self._call(site, token, "GET", f"projects/{project_id}/work-items/{work_id}/relations/", deadline)
        except PlaneError:
            return None
        if status != 200:
            return None

        def ident(entry, keys):
            if isinstance(entry, str):
                return entry
            if isinstance(entry, dict):
                for key in keys:
                    value = entry.get(key)
                    if isinstance(value, str) and _UUID_RE.fullmatch(value) and value != work_id:
                        return value
            return None
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            data = data["results"]
        if isinstance(data, dict):            # grouped: each entry is the other item (an id, or an object with its id)
            found, keys = data.get("blocked_by") or [], ("id", "issue_id", "related_issue")
        elif isinstance(data, list):          # relation rows: the other item is the related one, never the row's own id
            found, keys = [e for e in data if isinstance(e, dict) and e.get("relation_type") == "blocked_by"], ("related_issue", "issue")
        else:
            return None
        return [value for value in (ident(entry, keys) for entry in found if isinstance(found, list)) if isinstance(value, str) and _UUID_RE.fullmatch(value)]

    def _relate(self, site, token, project_id: str, base: str, refs: list, deadline) -> str:
        """Each ref as a blocked-by relation on the item (Plane 1.5.1's POST
        `work-items/<id>/relations/`, {"relation_type": "blocked_by",
        "issues": [ids]}), as the shared account. Plane keeps a relation
        once. `ok`, `unknown_ref` (no open item of that number in the
        project) or `failed_<n>`."""
        numbers = {int(r.rsplit("-", 1)[1]) for r in refs}
        ids = [w["id"] for w in self._results(site, token, f"projects/{project_id}/work-items/?per_page=500&fields=id,sequence_id", deadline, pages=2)
               if isinstance(w, dict) and w.get("sequence_id") in numbers and isinstance(w.get("id"), str)]
        if len(ids) != len(numbers):
            return "unknown_ref"
        status, _data = self._call(site, token, "POST", f"{base}/relations/", deadline, {"relation_type": "blocked_by", "issues": ids})
        return "ok" if status in (200, 201) else f"failed_{status}"

    def _cycles(self, business, site, token, project_id, deadline) -> list:
        def make():
            found = []
            for entry in self._results(site, token, f"projects/{project_id}/cycles/?per_page=100", deadline, pages=2):
                cycle_id, name = entry.get("id"), _catalog_text(entry.get("name"))
                if isinstance(cycle_id, str) and _UUID_RE.fullmatch(cycle_id) and name and not entry.get("archived_at"):
                    found.append({"id": cycle_id, "name": name, "start": _catalog_day(entry.get("start_date")), "end": _catalog_day(entry.get("end_date"))})
            return found[:MAX_CATALOG_ENTRIES]
        return self._cached((business, "cycles", project_id), make)

    def _label_rows(self, business, site, token, project_id, deadline) -> list:
        def make():
            found = []
            for entry in self._results(site, token, f"projects/{project_id}/labels/?per_page=1000", deadline):
                name = entry.get("name")
                if isinstance(name, str) and _CATALOG_LABEL_RE.fullmatch(name) and not system_label(name) and not start_label(name):
                    found.append({"name": name, "about": _catalog_text(entry.get("description"))})
            return sorted(found, key=lambda row: row["name"].casefold())[:MAX_CATALOG_ENTRIES]
        return self._cached((business, "label-rows", project_id), make)

    def _estimates(self, business, site, token, project_id, deadline) -> list:
        """The project's estimate points: none. Plane 1.5.1's public API
        serves no estimates (plane/api/urls/estimate.py is in the image, but
        urls/__init__.py does not include it: every estimates path answers
        404), so the broker cannot learn a point's id and never asks; a
        create's `estimate` is answered `unsupported` and the catalog lists
        no estimates (broker/tests/plane_routes.py, plane_e2e.sh)."""
        return []

    def _open_refs(self, business, site, token, project_id, identifier, deadline) -> list:
        def make():
            states = self._states(business, site, token, project_id, deadline)
            refs = []
            for work in self._results(site, token, f"projects/{project_id}/work-items/?per_page=500&order_by=-updated_at&fields=id,sequence_id,state", deadline,
                                      pages=2):
                state = states.get(work.get("state")) if isinstance(work.get("state"), str) else None
                sequence = work.get("sequence_id")
                if state and state["group"] not in ("completed", "cancelled") and isinstance(sequence, int) and not isinstance(sequence, bool) and sequence > 0:
                    refs.append(f"{identifier}-{sequence}")
            return refs[:MAX_CATALOG_REFS]
        return self._cached((business, "refs", project_id), make)

    def catalog(self, business: str, site, token, project_id: str, identifier: str, deadline) -> dict:
        """What a ticket's optional fields may name in this project
        (docs/tickets.md, "The tracker's catalog"): its modules, its cycles
        with their dates and which is current and next, its labels with
        what they are for (not the system's own), its estimate scale, and
        the refs of its open items (for a parent or a blocker). Names,
        dates and refs; no id leaves the broker."""
        today = time.strftime("%Y-%m-%d", time.gmtime(self._clock()))
        return {
            "modules": [{k: v for k, v in m.items() if k != "id"} for m in self._modules(business, site, token, project_id, deadline)],
            "cycles": [{k: v for k, v in c.items() if k != "id"} for c in catalog_cycles(self._cycles(business, site, token, project_id, deadline), today)],
            "labels": self._label_rows(business, site, token, project_id, deadline),
            "estimates": [point["value"] for point in self._estimates(business, site, token, project_id, deadline)],
            "refs": self._open_refs(business, site, token, project_id, identifier, deadline),
        }

    def _catalog_or_none(self, business, site, token, project_id, identifier, deadline) -> dict | None:
        """The catalog, or None when Plane did not give it (the items are
        served all the same; the tick then drops what it cannot check)."""
        try:
            return self.catalog(business, site, token, project_id, identifier, deadline)
        except PlaneError:
            return None

    # ------------------------------------------------------------ items

    def items(self, business: str, projects: tuple, label: str, accounts: dict | None = None, start: tuple = (), intake: bool = False,
              backlog: bool = False, offset: int = 0, keep: bool = False) -> dict:
        """The work items of these projects that are handed to the ghosts
        and are not done or cancelled, oldest first, at most MAX_PLANE_ITEMS
        in all: those that carry the ready label, and those assigned to one
        of the `start` accounts (business.yml `tickets.plane.ghosts`,
        docs/plane.md "Ghosts in Plane"). For each: its text (the
        description as Plane keeps it, HTML, cut at MAX_PLANE_HTML_CHARS and
        then marked `truncated`), its labels and state by name, its
        assignees ({id, ghost: the roster id of a ghost's account or null,
        bot}), who made it ready (the member who last added the label,
        Plane's activity log, or the one who created it with the label on)
        and who assigned it to a ghost (the member who last added that
        account, the same way): their workspace role, and whether they are a
        bot. `ready_by` or `assigned_by` is null while that cannot be told
        yet (Plane writes its activity log a moment later). With `intake`,
        each project also lists the names of its pending intake items.
        With `backlog`, each project also lists its other open items
        (`_backlog`: the lead's grooming, docs/lead.md "Grooming the
        backlog") and the lead's parts that are finished or cancelled
        (`parts_closed`, `_parts_closed`). With `keep`, each project also lists the owner's cards
        and what closed lately (`_keep`: the card keeper, docs/lead.md
        "Keeping the cards true"). `accounts` answers which member each
        account is (null: none, or two). Raises PlaneError."""
        site, token = self.sites[business], self.token(business)
        if token is None:
            raise PlaneError("no_token")
        accounts = dict(accounts or {})
        deadline = self._monotonic() + PLANE_DEADLINE_SECONDS
        known = self._projects(business, site, token, deadline)
        members = self._members(business, site, token, deadline)
        resolved = self.resolve(members, accounts)
        ghost_of = {member: ghost for ghost, member in resolved.items() if member}
        starters = {resolved[ghost]: ghost for ghost in start if resolved.get(ghost)}
        out, left = [], MAX_PLANE_ITEMS
        texts_left = [MAX_PLANE_BACKLOG_TEXTS, MAX_PLANE_STALE_PROBES, MAX_PLANE_KEEP_TEXTS, MAX_PLANE_LANE_TEXTS]
        wanted = label.casefold()
        for identifier in projects:
            project_id = known.get(identifier)
            if project_id is None:
                out.append({"identifier": identifier, "id": None, "label": False, "items": [], "more": 0})
                continue
            labels = self._labels(business, site, token, project_id, deadline)
            states = self._states(business, site, token, project_id, deadline)
            ready = {label_id for label_id, name in labels.items() if name.casefold() == wanted}
            entry = {"identifier": identifier, "id": project_id, "label": bool(ready), "items": [], "more": 0,
                     "catalog": self._catalog_or_none(business, site, token, project_id, identifier, deadline)}
            out.append(entry)
            if intake:
                entry["intake"], entry["intake_refs"], entry["moved"] = self._pending_intake(business, site, token, project_id, identifier, deadline)
            if not ready and not starters and not backlog and not keep:
                continue
            fields = "id,name,sequence_id,labels,assignees,state,created_by,created_at,updated_at" + (",priority,external_source,external_id,parent" if backlog else "")
            listed = self._results(site, token, f"projects/{project_id}/work-items/?per_page=500&order_by=created_at&fields={fields}", deadline)
            candidates, assigned_only = [], []
            for work in listed:
                work_id, labelled, assigned = work.get("id"), work.get("labels"), work.get("assignees")
                state = states.get(work.get("state")) if isinstance(work.get("state"), str) else None
                labelled = set(map(str, labelled)) if isinstance(labelled, list) else set()
                assigned = set(map(str, assigned)) if isinstance(assigned, list) else set()
                if not (isinstance(work_id, str) and _UUID_RE.fullmatch(work_id)) or not (ready & labelled or set(starters) & assigned):
                    continue
                if state is None or state["group"] in ("completed", "cancelled"):
                    continue
                (candidates if ready & labelled else assigned_only).append((work, state))
            # Not yet started first (backlog, unstarted, triage), then the
            # rest, each oldest first: the tick moves an item it filed to the
            # project's first started state, so without this the oldest
            # MAX_PLANE_ITEMS places went to items the tick already filed and
            # every newer ready item waited behind them, tick after tick
            # (2 Dec 2026: 134 ready, the 25 oldest all filed, none taken for
            # seven hours).
            candidates.sort(key=lambda found: found[1]["group"] == "started")
            for work, state in candidates:
                if left <= 0:
                    entry["more"] += 1
                    continue
                left -= 1
                # A ready item unchanged since it was read comes from the broker's memory of it
                # (no call): every ready item each tick costs only what changed.
                key, stamp = (business, work.get("id")), work.get("updated_at")
                kept = self._ready_items.get(key)
                if kept is not None and stamp and kept[0] == stamp and kept[1].get("state") == {"name": state["name"], "group": state["group"]}:
                    entry["items"].append(dict(kept[1]))
                    continue
                read = self._item(business, site, token, project_id, work, state, labels, ready, members, ghost_of, starters, deadline)
                if stamp and read.get("ready_by") is not None:
                    if len(self._ready_items) >= MAX_PLANE_KEPT_TEXTS:
                        self._ready_items.pop(next(iter(self._ready_items)))
                    self._ready_items[key] = (stamp, dict(read))
                entry["items"].append(read)
            # Assigned to a ghost's account, without the label: the most
            # recently changed first, and only those whose activity log shows
            # someone adding that account. A project's default assignee (the
            # shared `ghosts`, which Plane puts on every new item) leaves no
            # such entry, so it hands nothing over and takes no room.
            assigned_only.sort(key=lambda found: (-(_plane_time(found[0].get("updated_at")) or 0.0), found[0]["id"]))
            probes = 0
            for work, state in assigned_only:
                if left <= 0 or probes >= MAX_PLANE_ASSIGNED_PROBES:
                    # Not known to be handed over: the shared account is the
                    # project's default assignee, so most items carry it
                    # without anyone's hand-over. Counted apart from `more`
                    # (ready items that wait), never said to be ready.
                    entry["unchecked"] = entry.get("unchecked", 0) + 1
                    continue
                probes += 1
                item = self._item(business, site, token, project_id, work, state, labels, ready, members, ghost_of, starters, deadline)
                updated = _plane_time(work.get("updated_at"))
                quiet = updated is not None and self._clock() - updated > PLANE_ACTIVITY_LAG_SECONDS
                # Not handed over: no one added the account once Plane has had time to say so, or
                # the change that made the item new again was a bot's own edit (Plane's log has it).
                if item["assigned_by"] is None and (quiet or item["_bot_edit"]):
                    continue
                # Still unknown: changed a moment ago, and Plane's log has not caught up.
                item["waiting"] = item["assigned_by"] is None
                left -= 1
                entry["items"].append(item)
            if backlog:
                # A ready item whose label a bot put on (the shared account a
                # session files with, the engine's own) hands nothing over
                # (the tick's `handed_over` skips it), so it stays in the
                # backlog for the lead to groom like any other: decision-ready
                # ones are promoted under grooming's caps. Not taken: on 2 Dec
                # 2026, 123 of 126 open ready items were filed with the label
                # by the shared account and sat in neither list.
                bot_ready = {listed_item["id"] for listed_item in entry["items"] if (listed_item.get("ready_by") or {}).get("bot")}
                taken = ({listed_item["id"] for listed_item in entry["items"]} | {work["id"] for work, _state in candidates}) - bot_ready
                entry["backlog"], entry["backlog_more"] = self._backlog(site, token, project_id, listed, states, labels, ready, members, ghost_of,
                                                                        starters, taken, offset, texts_left, deadline, business)
                entry["parts_closed"] = self._parts_closed(identifier, listed, states)
            if keep:
                entry["keep"] = self._keep(site, token, project_id, identifier, listed, states, labels, members, ghost_of, offset, texts_left, deadline)
        # `assignment`: this broker takes the options above and an update's
        # `assignee` (a tick sends them only to a broker that says so).
        for project in out:
            for listed in project["items"]:
                listed.pop("_bot_edit", None)
        # `triage`: this broker files a proposal by its lane (a lane label made
        # when missing, the owner's intake item labelled and assigned).
        # `lanes`: it moves a proposal between lanes, out of the intake too
        # (docs/lead.md, "A lane checked again").
        # `groom`: it lists the backlog when asked and takes an update's
        # `repo` (docs/lead.md, "Grooming the backlog").
        # `keep`: it lists the owner's cards and what closed lately when asked
        # (docs/lead.md, "Keeping the cards true").
        document = {"schema": 1, "workspace": site.workspace, "web": site.web, "projects": out, "assignment": True,
                    # It takes an update's `shipping` label (docs/plane.md, "Shipping"): the tick sends one only then.
                    "shipping": True, "renders": [DOC_RENDERS],
                    "triage": True, "lanes": True, "groom": True, "keep": True, "relations": True, "unlandable": self.unlandable(business)}
        if accounts:
            document["accounts"] = resolved
        return document

    @staticmethod
    def _parts_closed(identifier: str, listed: list, states: dict) -> list:
        """The lead's parts of an item it split (docs/lead.md, "Grooming the
        backlog") that are finished or cancelled, from the same listing as
        the backlog, newest first, at most MAX_PLANE_PARTS_CLOSED: {id, ref,
        key, parent (its parent's number), group (`completed` or
        `cancelled`), updated_at}. A part is an item the system made
        (`external_source` ghosts) whose key starts with `parts/`; the tick
        closes a parent when every part it filed is completed."""
        sequence_of = {w.get("id"): w.get("sequence_id") for w in listed if isinstance(w, dict) and isinstance(w.get("sequence_id"), int)}
        out = []
        for work in listed:
            state = states.get(work.get("state")) if isinstance(work, dict) and isinstance(work.get("state"), str) else None
            key, sequence, parent = work.get("external_id"), work.get("sequence_id"), sequence_of.get(work.get("parent"))
            if (state is None or state["group"] not in ("completed", "cancelled") or work.get("external_source") != PLANE_SOURCE
                    or not isinstance(key, str) or not key.startswith(PART_KEY_PREFIX) or not _PLANE_KEY_RE.fullmatch(key)
                    or not (isinstance(work.get("id"), str) and _UUID_RE.fullmatch(work["id"])) or isinstance(sequence, bool) or not isinstance(sequence, int)
                    or isinstance(parent, bool) or not isinstance(parent, int)):
                continue
            out.append({"id": work["id"], "ref": f"{identifier}-{sequence}", "key": key, "parent": parent, "group": state["group"],
                        "updated_at": work.get("updated_at") if isinstance(work.get("updated_at"), str) else None})
        out.sort(key=lambda row: row["updated_at"] or "", reverse=True)
        return out[:MAX_PLANE_PARTS_CLOSED]

    def _backlog(self, site, token, project_id, listed: list, states: dict, labels: dict, ready: set, members: dict, ghost_of: dict, starters: dict,
                 taken: set, offset: int, left: list, deadline, business: str) -> tuple:
        """([row], how many more) for the lead's grooming (docs/lead.md,
        "Grooming the backlog"): every open item of the project the ready
        items do not hold, at most MAX_PLANE_BACKLOG, oldest first. Each
        row: {id, sequence_id, name, labels and state by name, priority,
        created_at, updated_at, assignees ({id, ghost, bot}), system (made
        by the system: its proposals follow their own path)}. For a few
        (`left`, shared by all projects), more:

          * an item that waits for nobody (not started, no lane but
            `queued`, no person and no ghost that writes code assigned: the
            shared account, or a ghost of another role such as the one that
            runs the shift, which marks a builders' item; not the
            system's): its text (`description_html`, `truncated`) and who
            wrote it (`written_by`, as for a ready item), urgent and high
            priority first, the rest from `offset` on, so every tick reads
            different ones;
          * an item in progress, not the system's, quiet for
            PLANE_STALE_SECONDS: when the system last asked about it
            (`asked_at`, its comment keyed `stale/...`) and whether a person
            commented after that (`answered`)."""
        rows = []
        sequence_of = {w.get("id"): w.get("sequence_id") for w in listed if isinstance(w, dict) and isinstance(w.get("sequence_id"), int)}
        for work in listed:
            work_id = work.get("id")
            state = states.get(work.get("state")) if isinstance(work.get("state"), str) else None
            if not (isinstance(work_id, str) and _UUID_RE.fullmatch(work_id)) or work_id in taken or state is None \
                    or state["group"] in ("completed", "cancelled", "triage"):
                continue
            sequence = work.get("sequence_id")
            if isinstance(sequence, bool) or not isinstance(sequence, int):
                continue
            assigned = [str(a) for a in work.get("assignees") or [] if isinstance(a, str) and _UUID_RE.fullmatch(a)]
            name = work.get("name") if isinstance(work.get("name"), str) else ""
            priority = work.get("priority") if work.get("priority") in ("urgent", "high", "medium", "low", "none") else "none"
            rows.append({"id": work_id, "sequence_id": sequence, "name": name[:MAX_PLANE_NAME_CHARS],
                         "labels": sorted({labels[str(i)] for i in work.get("labels") or [] if str(i) in labels}),
                         "state": {"name": state["name"], "group": state["group"]}, "priority": priority,
                         "created_at": work.get("created_at") if isinstance(work.get("created_at"), str) else None,
                         "updated_at": work.get("updated_at") if isinstance(work.get("updated_at"), str) else None,
                         "assignees": [{"id": a, "ghost": ghost_of.get(a), "bot": bool((members.get(a) or {}).get("bot")) or a in ghost_of}
                                       for a in assigned[:MAX_PLANE_ASSIGNEES]],
                         "system": work.get("external_source") == PLANE_SOURCE,
                         # The system's key of its own proposal: the tick checks the
                         # lead accepted it before grooming promotes it.
                         "key": (work.get("external_id") if work.get("external_source") == PLANE_SOURCE and isinstance(work.get("external_id"), str)
                                 and 0 < len(work["external_id"]) <= 220 else None),
                         # Its parent's number, when it is a sub-item (grooming
                         # never promotes a parent with open parts).
                         "parent": sequence_of.get(work.get("parent")) if isinstance(work.get("parent"), str) else None})
        more = max(0, len(rows) - MAX_PLANE_BACKLOG)
        rows = rows[:MAX_PLANE_BACKLOG]
        shared = {member for member, ghost in ghost_of.items() if ghost == SHARED_GHOST}

        def free(row) -> bool:
            # The system's own proposal is read too once no lane holds it (the lead accepted
            # it); the tick decides by the Triage ledger whether it is promoted.
            return (row["state"]["group"] in ("backlog", "unstarted")
                    and not set(row["labels"]) & {"needs-owner", "for:lead", "for:coordinator", MOVED_LABEL}
                    and all(a["id"] in shared or (a["id"] in ghost_of and a["id"] not in starters) for a in row["assignees"]))
        waiting = [row for row in rows if free(row)]
        # Every waiting item's text each tick (the coordinator, 2026-12-02: "not 100 of 400"):
        # an item unchanged since its text was read comes from the broker's memory of it
        # (`_backlog_texts`, by its `updated_at`), at no call; the budget goes to the items
        # that changed or were never read, urgent and high first, then the newest change.
        fresh = []
        for row in waiting:
            kept = self._backlog_texts.get((business, row["id"]))
            if kept is not None and kept["updated_at"] == row["updated_at"] and row["updated_at"]:
                row.update(description_html=kept["description_html"], truncated=kept["truncated"], written_by=kept["written_by"])
                if kept.get("blocked_by") is not None:
                    row["blocked_by"] = list(kept["blocked_by"])
                row["_kept"] = True
            else:
                fresh.append(row)
        first = [row for row in fresh if row["priority"] in ("urgent", "high")]
        rest = [row for row in fresh if row["priority"] not in ("urgent", "high")]
        if rest:
            # In turn from `offset` (every tick reads different ones), then the newest change first.
            turn = offset % len(rest)
            rest = sorted(rest[turn:] + rest[:turn], key=lambda r: str(r.get("updated_at") or ""), reverse=True)
        by_id = {work["id"]: work for work in listed if isinstance(work, dict)}

        def text(row) -> None:
            read = self._item(business, site, token, project_id, by_id[row["id"]], row["state"], labels, ready, members, ghost_of, starters, deadline)
            row.update(description_html=read["description_html"], truncated=read["truncated"], written_by=read["written_by"])

        self._waves(first + rest, left, 0, deadline, text)
        # The coordinator's lane, its own budget, from `offset` on like the rest.
        lane = [row for row in rows if (not row["system"] or (row["name"].startswith("Builder: ") and re.fullmatch(
                    r"(?:builder/[A-Za-z0-9._-]{1,45}/[1-9][0-9]{0,8}|unstick/[A-Za-z0-9._-]{1,45}/[1-9][0-9]{0,8}(?:/follow(?:[2-9]|[1-9][0-9]+)?)?)",
                    row.get("key") or ""))) and PLANE_LANE_LABEL in {label.casefold() for label in row["labels"]}
                and "description_html" not in row]
        if lane:
            turn = offset % len(lane)
            lane = lane[turn:] + lane[:turn]
        if len(left) >= 4:
            self._waves(lane, left, 3, deadline, text)
        # Plane's own blocked-by relations of each row whose text was read
        # (the rows grooming and the keeper decide on), as the open blockers'
        # numbers; the text's "depends on" stays the fallback (docs/lead.md,
        # "What a ticket waits on"). And which rows are in the current and
        # the next cycle, for grooming's order (`cycle`).
        number_of = {row["id"]: row["sequence_id"] for row in rows}

        def blocked(row) -> None:
            blockers = self._blockers(site, token, project_id, row["id"], deadline)
            if blockers is not None:
                row["blocked_by"] = sorted({number_of[b] for b in blockers if b in number_of})
            row["_blockers_read"] = True

        self._waves([row for row in rows if "description_html" in row and not row.get("_kept")], None, None, deadline, blocked)
        waiting_ids = {w["id"] for w in waiting}
        for row in rows:
            if not row.pop("_blockers_read", False):
                continue
            if row["id"] in waiting_ids and row.get("updated_at"):
                if len(self._backlog_texts) >= MAX_PLANE_KEPT_TEXTS:
                    self._backlog_texts.pop(next(iter(self._backlog_texts)))
                self._backlog_texts[(business, row["id"])] = {
                    "updated_at": row["updated_at"], "description_html": row["description_html"], "truncated": row.get("truncated"),
                    "written_by": row.get("written_by"), "blocked_by": list(row["blocked_by"]) if row.get("blocked_by") is not None else None}
        for row in rows:
            row.pop("_kept", None)
        try:
            today = time.strftime("%Y-%m-%d", time.gmtime(self._clock()))
            for cycle in catalog_cycles(self._cycles(business, site, token, project_id, deadline), today):
                if cycle["when"] not in ("current", "next") or deadline - self._monotonic() < PLANE_BACKLOG_TEXT_MARGIN_SECONDS:
                    continue
                for entry in self._results(site, token, f"projects/{project_id}/cycles/{cycle['id']}/cycle-issues/?per_page=500", deadline, pages=2):
                    work_id = entry.get("issue") if isinstance(entry, dict) and isinstance(entry.get("issue"), str) else (entry or {}).get("id")
                    for row in rows:
                        if row["id"] == work_id:
                            row["cycle"] = cycle["when"]
        except PlaneError:
            pass                                # no cycle this answer: grooming orders without it
        now = self._clock()
        for row in rows:
            if left[1] <= 0:
                break
            updated = _plane_time(row["updated_at"])
            if row["system"] or row["state"]["group"] != "started" or updated is None or now - updated < PLANE_STALE_SECONDS:
                continue
            left[1] -= 1
            comments = self._results(site, token, f"projects/{project_id}/work-items/{row['id']}/comments/?per_page=100", deadline, pages=2)
            asks = [c for c in comments if isinstance(c, dict) and c.get("external_source") == PLANE_SOURCE
                    and str(c.get("external_id") or "").startswith(f"{row['id']}/stale/") and _plane_time(c.get("created_at"))]
            asked = max((_plane_time(c["created_at"]) for c in asks), default=None)
            row["asked_at"] = max((c["created_at"] for c in asks), key=_plane_time) if asks else None
            row["answered"] = bool(asked) and any(
                isinstance(c, dict) and c.get("external_source") != PLANE_SOURCE and (_plane_time(c.get("created_at")) or 0) > asked
                and not (members.get(str(c.get("actor") or c.get("created_by") or "")) or {}).get("bot")
                and str(c.get("actor") or c.get("created_by") or "") not in ghost_of for c in comments)
        return rows, more

    def _waves(self, rows: list, left: list | None, slot: int | None, deadline: float, read) -> None:
        """`read(row)` for `rows` in their order, PLANE_TEXT_WORKERS at once:
        before each wave, stopped when the request's deadline is within
        PLANE_BACKLOG_TEXT_MARGIN_SECONDS, and each row takes one of
        `left[slot]` (no budget when `slot` is None). An error in a wave is
        raised, as one read at a time raised it."""
        pending = list(rows)
        if not pending:
            return
        with concurrent.futures.ThreadPoolExecutor(max_workers=PLANE_TEXT_WORKERS, thread_name_prefix="plane-text") as pool:
            while pending and deadline - self._monotonic() >= PLANE_BACKLOG_TEXT_MARGIN_SECONDS:
                wave = []
                while pending and len(wave) < PLANE_TEXT_WORKERS and (slot is None or left[slot] > 0):
                    if slot is not None:
                        left[slot] -= 1
                    wave.append(pending.pop(0))
                if not wave:
                    return
                for _ in pool.map(read, wave):
                    pass

    def _keep(self, site, token, project_id, identifier: str, listed: list, states: dict, labels: dict, members: dict, ghost_of: dict, offset: int,
              left: list, deadline) -> dict:
        """{cards, closed} for the card keeper (docs/lead.md, "Keeping the
        cards true"):

          * `cards`: the owner's cards in this project, at most
            MAX_PLANE_KEEP_CARDS, oldest first: open items labelled
            `needs-owner`, and pending intake proposals in no other lane.
            Each {id, ref, name, labels and state group by name, intake
            (bool), created_at, updated_at, assignees ({id, ghost, bot})},
            and for a few (`left[2]`, shared by all projects, from `offset`
            on) its text (`description_html`, `truncated`);
          * `closed`: the items finished or cancelled in the last
            KEEP_CLOSED_DAYS, newest first, at most MAX_PLANE_KEEP_CLOSED:
            {id, ref, group, updated_at}. What a ghost's open issue for such
            an item no longer waits for.

        Read from what the listing already holds, and the intake once."""
        recent = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(self._clock() - KEEP_CLOSED_DAYS * 86400))
        cards, closed = [], []

        def names(ids) -> list:
            # A listing gives label ids; the intake's detail may give the labels themselves.
            out = set()
            for found in ids or []:
                if isinstance(found, dict):
                    found = found.get("name") if isinstance(found.get("name"), str) else found.get("id")
                    if isinstance(found, str) and found not in labels and not _UUID_RE.fullmatch(found):
                        out.add(found)
                        continue
                if str(found) in labels:
                    out.add(labels[str(found)])
            return sorted(out)

        def assignees(ids) -> list:
            found = [str(a) for a in ids or [] if isinstance(a, str) and _UUID_RE.fullmatch(a)]
            return [{"id": a, "ghost": ghost_of.get(a), "bot": bool((members.get(a) or {}).get("bot")) or a in ghost_of} for a in found[:MAX_PLANE_ASSIGNEES]]

        def card(work, group: str, intake: bool) -> dict | None:
            sequence = work.get("sequence_id")
            if not (isinstance(work.get("id"), str) and _UUID_RE.fullmatch(work["id"])) or isinstance(sequence, bool) or not isinstance(sequence, int):
                return None
            return {"id": work["id"], "ref": f"{identifier}-{sequence}", "name": str(work.get("name") or "")[:MAX_PLANE_NAME_CHARS],
                    "labels": names(work.get("labels") if isinstance(work.get("labels"), list) else work.get("label_ids")), "group": group,
                    "intake": intake or group == "triage", "created_at": work.get("created_at") if isinstance(work.get("created_at"), str) else None,
                    "updated_at": work.get("updated_at") if isinstance(work.get("updated_at"), str) else None,
                    "assignees": assignees(work.get("assignees") if isinstance(work.get("assignees"), list) else work.get("assignee_ids"))}

        seen = set()
        for work in listed:
            state = states.get(work.get("state")) if isinstance(work.get("state"), str) else None
            if state is None:
                continue
            if state["group"] in ("completed", "cancelled"):
                if str(work.get("updated_at") or "") >= recent and isinstance(work.get("sequence_id"), int) and isinstance(work.get("id"), str):
                    closed.append({"id": work["id"], "ref": f"{identifier}-{work['sequence_id']}", "group": state["group"],
                                   "updated_at": work.get("updated_at")})
                continue
            found = card(work, state["group"], False)
            if found and "needs-owner" in found["labels"] and not set(found["labels"]) & set(OTHER_LANES):
                seen.add(found["id"])
                cards.append(found)
        try:
            pending = self._results(site, token, f"projects/{project_id}/intake-issues/?per_page=100", deadline, pages=1)
        except PlaneError as error:
            if error.status not in (400, 403, 404):
                raise
            pending = []
        for entry in pending:
            detail = entry.get("issue_detail") if isinstance(entry.get("issue_detail"), dict) else {}
            if entry.get("status") != -2 or detail.get("id") in seen:
                continue
            found = card(detail, "triage", True)
            if found and not set(found["labels"]) & set(OTHER_LANES):
                if isinstance(detail.get("description_html"), str):
                    # (Plane's work-item route leaves intake items out: their text is the intake's.)
                    found.update(description_html=detail["description_html"][:MAX_PLANE_HTML_CHARS],
                                 truncated=len(detail["description_html"]) > MAX_PLANE_HTML_CHARS)
                seen.add(found["id"])
                cards.append(found)
        cards.sort(key=lambda c: (str(c["created_at"] or ""), c["ref"]))
        cards = cards[:MAX_PLANE_KEEP_CARDS]
        if cards:
            turn = offset % len(cards)
            for found in (cards[turn:] + cards[:turn]):
                if found["intake"] or "description_html" in found:
                    continue
                if left[2] <= 0:
                    break
                left[2] -= 1
                try:
                    detail = self._get(site, token, f"projects/{project_id}/work-items/{found['id']}/?fields=id,description_html", deadline)
                except PlaneError:
                    continue                    # its text next time; the card is listed all the same
                text = detail.get("description_html") if isinstance(detail, dict) and isinstance(detail.get("description_html"), str) else ""
                found.update(description_html=text[:MAX_PLANE_HTML_CHARS], truncated=len(text) > MAX_PLANE_HTML_CHARS)
        closed.sort(key=lambda c: str(c["updated_at"] or ""), reverse=True)
        return {"cards": cards, "closed": closed[:MAX_PLANE_KEEP_CLOSED]}

    def _pending_intake(self, business, site, token, project_id, identifier: str, deadline) -> tuple:
        """(the names, the system's keys with their numbers, the moves) of a
        project's intake, newest first, at most MAX_PLANE_INTAKE each:

          * the names of the pending items (Plane's intake status -2): what
            the tick's duplicate check reads besides the open items;
          * `{key: "PROJ-n"}` of the system's proposals still pending there
            (an item's external id from `ghosts`): which ones triage may
            still move, and under what number the owner knows each
            (docs/lead.md, "A lane checked again");
          * `[{key, from, to}]`: the proposals moved out of it in the last
            two days, by the intake copies kept under `<key>~intake` and the
            moves this process made: the number each had and the one it has.

        A project without intake has none."""
        try:
            listed = self._results(site, token, f"projects/{project_id}/intake-issues/?per_page=100", deadline, pages=1)
        except PlaneError as error:
            if error.status in (400, 403, 404):
                return [], {}, []
            raise
        names, refs, moved = [], {}, {}
        recent = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(self._clock() - 2 * 86400))
        for entry in listed:
            detail = entry.get("issue_detail") if isinstance(entry.get("issue_detail"), dict) else {}
            external = detail.get("external_id") if detail.get("external_source") == PLANE_SOURCE and isinstance(detail.get("external_id"), str) else ""
            number = f"{identifier}-{detail['sequence_id']}" if isinstance(detail.get("sequence_id"), int) else ""
            if entry.get("status") == -2 and isinstance(detail.get("name"), str):
                names.append(detail["name"][:MAX_PLANE_NAME_CHARS])
                if _PLANE_KEY_RE.fullmatch(external) and number and len(refs) < MAX_PLANE_INTAKE:
                    refs[external] = number
            if (external.endswith(INTAKE_COPY) and _PLANE_KEY_RE.fullmatch(external[:-len(INTAKE_COPY)]) and number
                    and str(detail.get("updated_at") or "") >= recent and len(moved) < MAX_MOVED_LISTED):
                moved[external[:-len(INTAKE_COPY)]] = {"from": number, "to": ""}
        with self._lock:
            remembered = dict(self._moves.get((business, identifier)) or {})
        for made, pair in remembered.items():
            moved.setdefault(made, dict(pair))
        out = []
        for made, pair in list(moved.items())[:MAX_MOVED_LISTED]:
            if not pair["to"]:
                held = self._by_external_id(site, token, project_id, made, deadline)
                pair["to"] = f"{identifier}-{held['sequence_id']}" if held and isinstance(held.get("sequence_id"), int) else ""
            if pair["to"] and pair["to"] != pair["from"]:
                out.append({"key": made, "from": pair["from"], "to": pair["to"]})
        return names[:MAX_PLANE_INTAKE], refs, out

    def _handed_by(self, actor, at, members: dict, ghost_of: dict) -> dict | None:
        if not isinstance(actor, str) or not _UUID_RE.fullmatch(actor):
            return None
        member = members.get(actor) or {"name": "", "role": 0, "bot": False}
        return {"id": actor, "name": member["name"], "role": member["role"], "bot": bool(member.get("bot")) or actor in ghost_of,
                "at": at if isinstance(at, str) and len(at) <= 40 else None}

    def _item(self, business, site, token, project_id, work, state, labels, ready, members, ghost_of, starters, deadline) -> dict:
        work_id = work["id"]
        detail = self._get(site, token, f"projects/{project_id}/work-items/{work_id}/?fields=id,description_html", deadline)
        description = detail.get("description_html") if isinstance(detail, dict) else ""
        description = description if isinstance(description, str) else ""
        truncated = len(description) > MAX_PLANE_HTML_CHARS
        activities = self._results(site, token, f"projects/{project_id}/work-items/{work_id}/activities/?per_page=500", deadline, pages=PLANE_ACTIVITY_PAGES)
        assigned = [str(a) for a in work.get("assignees") or [] if isinstance(a, str) and _UUID_RE.fullmatch(a)]
        assigned_starters = [a for a in assigned if a in starters]
        actor, at = None, None
        assigner: dict = {}
        for activity in activities:
            if not isinstance(activity.get("actor"), str) or activity.get("verb") != "updated":
                continue
            if activity.get("field") == "labels" and str(activity.get("new_identifier") or "") in ready:
                actor, at = activity["actor"], activity.get("created_at")
            elif activity.get("field") == "assignees" and str(activity.get("new_identifier") or "") in assigned_starters:
                # The newest assignment of a ghost's account that is still on.
                assigner = {"actor": activity["actor"], "at": activity.get("created_at"), "ghost": starters[str(activity["new_identifier"])]}
        updated = _plane_time(work.get("updated_at"))
        quiet = updated is not None and self._clock() - updated > PLANE_ACTIVITY_LAG_SECONDS
        # The change that made the item new again, when Plane's log already has it: a bot's own
        # edit (a title, a description, a state), never an assignment, hands nothing over.
        newest = max((a for a in activities if isinstance(a, dict) and isinstance(a.get("actor"), str) and _plane_time(a.get("created_at"))),
                     key=lambda a: _plane_time(a.get("created_at")), default=None)
        bot_edit = bool(newest and updated is not None and _plane_time(newest["created_at"]) >= updated - PLANE_ACTIVITY_MATCH_SECONDS
                        and newest.get("field") != "assignees"
                        and (bool((members.get(newest["actor"]) or {}).get("bot")) or newest["actor"] in ghost_of))
        if actor is None and isinstance(work.get("created_by"), str) and quiet and ready & set(map(str, work.get("labels") or [])):
            # No activity ever added the label, and Plane has had time to
            # write one: it was on when the item was made.
            actor, at = work["created_by"], work.get("created_at")
        # No such fallback for an assignment: a project's default assignee
        # is put on by Plane at creation without an activity entry, and is
        # nobody's decision to hand the item over.
        assigned_by = None
        if assigner:
            assigned_by = self._handed_by(assigner["actor"], assigner["at"], members, ghost_of)
            if assigned_by is not None:
                assigned_by["ghost"] = assigner["ghost"]
        written_by = self._writers(work, activities, members)
        name = work.get("name") if isinstance(work.get("name"), str) else ""
        sequence = work.get("sequence_id") if isinstance(work.get("sequence_id"), int) and not isinstance(work.get("sequence_id"), bool) else 0
        return {
            "id": work_id, "sequence_id": sequence, "name": name[:MAX_PLANE_NAME_CHARS], "description_html": description[:MAX_PLANE_HTML_CHARS],
            "truncated": truncated or len(name) > MAX_PLANE_NAME_CHARS, "labels": sorted({labels[str(i)] for i in work.get("labels") or [] if str(i) in labels}),
            "state": {"name": state["name"], "group": state["group"]}, "created_at": work.get("created_at") if isinstance(work.get("created_at"), str) else None,
            "ready_by": self._handed_by(actor, at, members, ghost_of) if actor is not None else None,
            "assignees": [{"id": a, "ghost": ghost_of.get(a), "bot": bool((members.get(a) or {}).get("bot")) or a in ghost_of}
                          for a in assigned[:MAX_PLANE_ASSIGNEES]],
            "assigned_by": assigned_by,
            "written_by": written_by,
            "_bot_edit": bot_edit,
        }

    @staticmethod
    def _writers(work: dict, activities: list, members: dict) -> list | None:
        """Who wrote the item's description: the member who created the item
        and every member an activity shows editing the description, each once
        with their workspace role (0 for anyone who is not a member now). None
        when that cannot be told: no creator, an edit without an actor, or an
        activity log as long as the broker reads (it may go on). The tick
        lets the description's `agent-may-edit:` lines count only when every
        one of them is a member or an admin (docs/plane.md)."""
        creator = work.get("created_by")
        if not isinstance(creator, str) or not _UUID_RE.fullmatch(creator) or len(activities) >= PLANE_ACTIVITY_PAGES * 500:
            return None
        ids = [creator]
        for activity in activities:
            if activity.get("field") in ("description", "description_html") and activity.get("verb") == "updated":
                editor = activity.get("actor")
                if not isinstance(editor, str) or not _UUID_RE.fullmatch(editor):
                    return None
                if editor not in ids:
                    ids.append(editor)
        return [{"id": who, "name": (members.get(who) or {}).get("name", ""), "role": (members.get(who) or {}).get("role", 0)} for who in ids]

    # ---------------------------------------------------------- updates

    def delivered(self, business: str, item: str, key: str) -> bool:
        now = self._clock()
        with self._lock:
            held = self._delivered.get(business, {})
            return now - held.get((item, key), -math.inf) < PLANE_DELIVERED_SECONDS

    def _made_known(self, business: str, project_id: str, key: str) -> dict | None:
        """The item this process already created, or found Plane has, for this
        creation key: {id, sequence_id}, or None."""
        now = self._clock()
        with self._lock:
            held = self._made.get(business, {}).get((project_id, key))
        if held is None or now - held[2] >= PLANE_DELIVERED_SECONDS:
            return None
        return {"id": held[0], "sequence_id": held[1]}

    def _made_remember(self, business: str, project_id: str, key: str, item_id: str, sequence) -> None:
        now = self._clock()
        with self._lock:
            held = self._made.setdefault(business, {})
            if len(held) >= MAX_PLANE_DELIVERED:
                for old in [k for k, v in held.items() if now - v[2] >= PLANE_DELIVERED_SECONDS] or sorted(held, key=lambda k: held[k][2])[:len(held) // 10 + 1]:
                    del held[old]
            held[(project_id, key)] = (item_id, sequence, now)

    def _unlandable_mark(self, business: str, item: str, key: str) -> bool:
        """Note an update by creation key whose item could not be found: True
        the first time (the update is reported), False after (dropped)."""
        now = self._clock()
        with self._lock:
            held = self._unlandable.setdefault(business, {})
            for old in [k for k, (_why, at) in held.items() if now - at >= PLANE_UNLANDABLE_SECONDS]:
                del held[old]
            if (item, key) in held:
                return False
            if len(held) < MAX_PLANE_UNLANDABLE:
                held[(item, key)] = ("no_item_for_key", now)
            return True

    def _unlandable_known(self, business: str, item: str, key: str) -> bool:
        now = self._clock()
        with self._lock:
            held = self._unlandable.get(business, {}).get((item, key))
            return held is not None and now - held[1] < PLANE_UNLANDABLE_SECONDS

    def unlandable(self, business: str) -> list:
        """The updates by creation key this broker could not land (each
        reported once, then dropped), for the items document: the tick shows
        them as a standing warning until they expire."""
        now = self._clock()
        with self._lock:
            held = dict(self._unlandable.get(business, {}))
        return [{"item": item, "key": key, "why": why, "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))} for (item, key), (why, at) in sorted(held.items(), key=lambda kv: kv[1][1])
                if now - at < PLANE_UNLANDABLE_SECONDS][:MAX_PLANE_UNLANDABLE]

    def _remember(self, business: str, item: str, key: str, asked: str = "") -> None:
        """Plane has this key on this item. Also under the address the update
        named (`key:<key>` or `ref:<ref>`), so the next tick's same update is
        `known` before the item is looked up again."""
        now = self._clock()
        with self._lock:
            held = self._delivered.setdefault(business, {})
            if len(held) >= MAX_PLANE_DELIVERED:
                for old in [k for k, at in held.items() if now - at >= PLANE_DELIVERED_SECONDS] or sorted(held, key=held.get)[:len(held) // 10 + 1]:
                    del held[old]
            held[(item, key)] = now
            if asked and asked != item:
                held[(asked, key)] = now

    def _state_id(self, business, site, token, project_id, wanted: str, deadline) -> str | None:
        states = self._states(business, site, token, project_id, deadline)
        if wanted.startswith("group:"):
            group = wanted[6:]
            found = sorted((s["sequence"], state_id) for state_id, s in states.items() if s["group"] == group)
            return found[0][1] if found else None
        return next((state_id for state_id, s in states.items() if s["name"].casefold() == wanted.casefold()), None)

    def updates(self, business: str, updates: list) -> list:
        """Each update, in order: the comment first, keyed (Plane's
        `external_source` and `external_id`), so Plane itself refuses one it
        already has (409: `present`, and nothing else is done for it); then,
        only after a comment that is new, its links and its state. The
        comment is the record: a state the founder changed by hand after it
        is never changed back. `present` without any call when this process
        knows Plane has it. Results: [{key, item, result: posted | present |
        failed, why}]; `posted` also says whether the links and the state
        went in, and as whom (`as`: `ghost`, or `shared`).

        An update `as` a ghost (its roster id, which the tick takes from the
        item's ledger line or the session's start line) is written with that
        ghost's own token, so it shows under the ghost's name; without its
        token, or when Plane refuses it, with the shared one."""
        site, token = self.sites[business], self.token(business)
        if token is None:
            raise PlaneError("no_token")
        deadline = self._monotonic() + PLANE_DEADLINE_SECONDS
        results = []
        for update in updates:
            item, key, project = update["item"], update["key"], update["project"]
            result = {"item": item, "key": key}
            results.append(result)
            if self.delivered(business, item, key) and not update.get("intake"):
                result.update(result="present", why="known")
                continue
            if item.startswith(("key:", "ref:")) and self._unlandable_known(business, item, key):
                result.update(result="dropped", why="no_item_for_key")
                continue
            if item.startswith(("key:", "ref:")):
                # An item the tick knows by its creation key: found by that key
                # (Plane's external_id), in the project of that identifier.
                try:
                    project_id = self._projects(business, site, token, deadline).get(project)
                    # A proposal still waiting in the owner's intake that is
                    # someone else's (docs/lead.md, "A lane checked again"):
                    # moved out of it, as an ordinary item in its lane, before
                    # anything else (a move a tick died in finds its key half
                    # given up). Never a person's own decision from a card.
                    if project_id and item.startswith("key:") and not update.get("intake") and update.get("lane") in MOVE_LANES \
                            and self._move_from_intake(business, site, token, project_id, item[4:], update, result, deadline):
                        continue
                    found = ((self._item_by_key(site, token, project_id, item[4:], deadline) if item.startswith("key:")
                              else self._item_by_ref(site, token, project_id, item[4:], deadline)) if project_id else None)
                except PlaneError as error:
                    result.update(result="failed", why=error.reason[:60])
                    continue
                if not project_id or not found:
                    # Said once (the tick warns, the items document lists it),
                    # then dropped: never sent to Plane again every ten minutes.
                    first = self._unlandable_mark(business, item, key)
                    result.update(result="failed" if first else "dropped", why="no_item_for_key")
                    continue
                if self.delivered(business, found, key) and not update.get("intake"):
                    self._remember(business, found, key, asked=update["item"])
                    result.update(result="present", why="known")
                    continue
                item, project = found, project_id
            base = f"projects/{project}/work-items/{item}"
            writer, kind = self.acting(business, update.get("as") or "")
            comment = {"comment_html": plane_comment_html(update["text"], update["links"], update.get("mention") or ""), "external_source": PLANE_SOURCE,
                       "external_id": f"{item}/{key}"}
            try:
                status, _data = self._call(site, writer, "POST", f"{base}/comments/", deadline, comment, kind=kind)
                if status in (401, 403) and kind == "ghost_token":
                    # The ghost's token was refused (the shift doctor sees
                    # it): the shared account says it instead.
                    writer, kind = token, "api_key"
                    status, _data = self._call(site, writer, "POST", f"{base}/comments/", deadline, comment)
                if status == 409:
                    self._remember(business, item, key, asked=update["item"])
                    result.update(result="present", why="plane_has_it")
                    if update.get("intake"):
                        # Said again: the decision is checked again, never assumed.
                        result["intake"] = self._intake_decision(site, writer, token, project, item, update["intake"], deadline, kind)
                    continue
                if status not in (200, 201):
                    result.update(result="failed", why=f"comment_{status}")
                    continue
                self._remember(business, item, key, asked=update["item"])
                result.update(result="posted", why="ok", links="ok", state="none", **({"as": "ghost"} if kind == "ghost_token" else {}))
                for link in update["links"]:
                    status, _data = self._call(site, writer, "POST", f"{base}/links/", deadline, {"url": link["url"], "title": link["title"]}, kind=kind)
                    # 400: Plane has that address on this item already.
                    if status not in (200, 201, 400):
                        result["links"] = f"failed_{status}"
                if update.get("intake"):
                    # A person's accept or decline from a card, as the account
                    # this update speaks for (the lead's). An ordinary item
                    # (triage files the lead's and the coordinator's that way)
                    # is decided by the update's lane label and state alone:
                    # `ordinary`. An item still waiting in Plane's intake gets
                    # the intake's own decision, and it is read back: Plane
                    # answers a member's change with 200 and keeps the item as
                    # it was (only a project admin may decide), so `ok` only
                    # when the item says so afterwards, else `not_taken`.
                    result["intake"] = self._intake_decision(site, writer, token, project, item, update["intake"], deadline, kind)
                    if result["intake"] not in ("ok", "ordinary"):
                        # Not decided: nothing else changes on it (Plane's
                        # work-item PATCH takes a state even on an item still
                        # pending in the intake: a decline must not cancel it).
                        continue
                    # Decided. Accepted, Plane moved it out of the triage
                    # state to the project's default itself; declined, Plane
                    # keeps it in triage until the state below (cancelled).
                if update["state"]:
                    state_id = self._state_id(business, site, token, project, update["state"], deadline)
                    if state_id is None:
                        result["state"] = "unknown_state"
                    else:
                        status, _data = self._call(site, writer, "PATCH", f"{base}/", deadline, {"state": state_id}, kind=kind)
                        result["state"] = "ok" if status == 200 else f"failed_{status}"
                if _UUID_RE.fullmatch(update.get("assignee") or ""):
                    result["assignee"] = self._reassign(business, site, writer, base, update["assignee"], deadline, kind)
                if update.get("lane"):
                    result["lane"] = self._relane(business, site, token, project, base, update["lane"], deadline)
                if update.get("shipping"):
                    result["shipping"] = self._relabel(business, site, token, project, base, _SHIPPING_LABEL_RE,
                                                       "" if update["shipping"] == "none" else f"shipping:{update['shipping']}", deadline)
                if update.get("repo"):
                    result["repo"] = self._repo_label(business, site, token, project, base, update["repo"], deadline)
                if update.get("done_when"):
                    result["done_when"] = self._append_done(site, token, base, update["done_when"], deadline)
                if update.get("blocked_by"):
                    result["blocked_by"] = self._relate(site, token, project, base, update["blocked_by"], deadline)
            except PlaneError as error:
                result.update(result="failed", why=error.reason[:60])
        return results

    def _intake_rows(self, site, token, project_id, deadline) -> list:
        """The project's intake entries: [{id (the work item's), status,
        detail}]; none for a project without an intake."""
        try:
            listed = self._results(site, token, f"projects/{project_id}/intake-issues/?per_page=100", deadline, pages=3)
        except PlaneError as error:
            if error.status in (400, 403, 404):
                return []
            raise
        out = []
        for entry in listed:
            detail = entry.get("issue_detail") if isinstance(entry.get("issue_detail"), dict) else {}
            if isinstance(detail.get("id"), str) and _UUID_RE.fullmatch(detail["id"]):
                out.append({"id": detail["id"], "status": entry.get("status"), "detail": detail})
        return out

    def _move_from_intake(self, business, site, token, project_id, made: str, update: dict, result: dict, deadline) -> bool:
        """Move the system's proposal `made` (its key) out of the intake into
        an ordinary item in its lane (docs/lead.md, "A lane checked again"),
        so that whatever step a tick dies at nothing is lost or made twice:

          1. the pending intake item gives up its key: its external id
             becomes `<key>~intake` (its text keeps the key line);
          2. an ordinary item is made under the key, with the intake item's
             name and text as they are now (a person's edits kept), labelled
             `agent-filed` and the lane; Plane refuses a second one (409);
          3. the update's comment on it, keyed, saying which number it was
             ("This was ACME-61 in the intake.");
          4. the intake copy: with `intake_copy: keep` (the default) it
             stays, labelled `moved` (out of every lane and of Needs you),
             with one comment naming the item it became, so every link to
             its number still leads there; with `remove`, its creator (the
             ghost that filed it, else the shared account) removes it, as
             Plane lets the creator of a pending proposal do where only an
             admin may decide one, and if Plane refuses it is kept as above.

        Each step is found done on a resend: the key's item already ordinary,
        the `~intake` copy already marked or gone. False when the key's item
        is not in the intake (the ordinary path goes on); True when this
        handled it (`result`: `moved`, `from` and `ref` (the two numbers),
        `intake: kept | removed | kept_<status>`; or `decided` when a person
        already accepted, declined or snoozed it)."""
        rows = self._intake_rows(site, token, project_id, deadline)
        held = self._by_external_id(site, token, project_id, made, deadline)
        in_intake = {row["id"]: row for row in rows}
        old = in_intake.get((held or {}).get("id")) or next((row for row in rows if row["detail"].get("external_id") == f"{made}{INTAKE_COPY}"), None)
        if old is None and held is None:
            old = next((row for row in rows if not row["detail"].get("external_id") and description_has_key(row["detail"].get("description_html"), made)), None)
        if old is None:
            return False                                        # an ordinary item already: the lane label as usual
        in_place = held is not None and held["id"] == old["id"]
        if old["status"] != -2:
            if old["status"] == 1 and in_place and self._has_comment(site, token, project_id, old["id"], f"{old['id']}/{update['key']}", deadline):
                return False                                    # accepted in place by this move before: the ordinary path says present
            result.update(result="present", why="decided")      # a person decided it: left as it is
            return True
        identifier = self._identifier(business, site, token, project_id, deadline)
        number = lambda data: f"{identifier}-{data['sequence_id']}" if identifier and isinstance(data.get("sequence_id"), int) else ""  # noqa: E731
        was = number(old["detail"])
        writer, kind = self.acting(business, update.get("as") or "")
        if in_place:
            # First, in place: the item keeps its number and link. Its comment
            # and its lane label, then the intake's own accept, read back
            # (Plane lets only a project admin decide an intake item).
            comment = {"comment_html": plane_comment_html(update["text"], update["links"], ""), "external_source": PLANE_SOURCE,
                       "external_id": f"{old['id']}/{update['key']}"}
            status, _data = self._call(site, writer, "POST", f"projects/{project_id}/work-items/{old['id']}/comments/", deadline, comment, kind=kind)
            if status in (401, 403) and kind == "ghost_token":
                status, _data = self._call(site, token, "POST", f"projects/{project_id}/work-items/{old['id']}/comments/", deadline, comment)
            if status not in (200, 201, 409):
                result.update(result="failed", why=f"comment_{status}")
                return True
            names = self._labels(business, site, token, project_id, deadline)
            kept = [label for label in old["detail"].get("labels") or [] if isinstance(label, str) and not _TRIAGE_LABEL_RE.fullmatch(names.get(label, ""))]
            lane = self._label_id(business, site, token, project_id, update["lane"], deadline)
            self._call(site, token, "PATCH", f"projects/{project_id}/work-items/{old['id']}/", deadline, {"labels": kept + ([lane] if lane else [])})
            decided = self._intake_decision(site, token, token, project_id, old["id"], "accept", deadline, "api_key")
            if decided == "ok":
                # Accepted, Plane moves the item from its triage state to the
                # project's default one: where an item filed in its lane starts.
                self._remember(business, old["id"], update["key"])
                result.update(result="posted", why="moved", intake="accepted", ref=was or None, **{"from": was or None})
                return True
            result["in_place"] = decided                        # a member's account: re-made under its key instead
        if held is None or held["id"] == old["id"]:
            status, _data = self._call(site, token, "PATCH", f"projects/{project_id}/work-items/{old['id']}/", deadline,
                                       {"external_source": PLANE_SOURCE, "external_id": f"{made}{INTAKE_COPY}"})
            if status != 200:
                result.update(result="failed", why=f"release_key_{status}")
                return True
            labels = [label for label in (self._label_id(business, site, token, project_id, name, deadline) for name in (CREATE_LABEL, update["lane"])) if label]
            body = {"name": str(old["detail"].get("name") or made)[:MAX_PLANE_NAME_CHARS], "description_html": old["detail"].get("description_html") or "<p></p>",
                    "labels": labels, "external_source": PLANE_SOURCE, "external_id": made}
            status, data = self._call(site, writer, "POST", f"projects/{project_id}/work-items/", deadline, body, kind=kind)
            if status in (401, 403) and kind == "ghost_token":
                writer, kind = token, "api_key"
                status, data = self._call(site, writer, "POST", f"projects/{project_id}/work-items/", deadline, body)
            if status == 409:
                data = self._by_external_id(site, token, project_id, made, deadline)
            elif status not in (200, 201):
                result.update(result="failed", why=f"create_{status}")
                return True
            if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not _UUID_RE.fullmatch(data["id"]):
                result.update(result="failed", why="create_unread")
                return True
            held = data
        ref = number(held)
        base = f"projects/{project_id}/work-items/{held['id']}"
        text = update["text"].rstrip() + (f"\n\nThis was {was} in the intake." if was else "")
        comment = {"comment_html": plane_comment_html(text, update["links"], ""), "external_source": PLANE_SOURCE,
                   "external_id": f"{held['id']}/{update['key']}"}
        status, _data = self._call(site, writer, "POST", f"{base}/comments/", deadline, comment, kind=kind)
        if status in (401, 403) and kind == "ghost_token":
            status, _data = self._call(site, token, "POST", f"{base}/comments/", deadline, comment)
        if status not in (200, 201, 409):
            result.update(result="failed", why=f"comment_{status}")
            return True
        self._remember(business, held["id"], update["key"])
        with self._lock:
            self._moves.setdefault((business, identifier), {})[made] = {"from": was, "to": ref}
        result.update(result="posted", why="moved", ref=ref or None, **{"from": was or None})
        status = 0
        if update.get("intake_copy") == "remove":
            for remover, how in ((writer, kind), (token, "api_key")):
                status, _data = self._call(site, remover, "DELETE", f"projects/{project_id}/intake-issues/{old['id']}/", deadline, kind=how)
                if status in (200, 204, 404) or remover == token:
                    break
            if status in (200, 204, 404):
                result["intake"] = "removed"
                return True
        # Kept (the default, or Plane would not remove it): marked `moved`,
        # out of every lane and of Needs you, naming the item it became.
        mark = self._label_id(business, site, token, project_id, MOVED_LABEL, deadline)
        self._call(site, token, "PATCH", f"projects/{project_id}/work-items/{old['id']}/", deadline, {"labels": [mark] if mark else []})
        words = (f"Moved to {ref or 'an ordinary item'}, where it continues. This copy stays so that every link to {was or 'it'} still leads there."
                 if status == 0 else f"Moved to {ref or 'an ordinary item'}; this copy stays because only its creator or an admin can remove it.")
        note = {"comment_html": plane_comment_html(words, [], ""), "external_source": PLANE_SOURCE, "external_id": f"{old['id']}/{update['key']}/moved"}
        self._call(site, token, "POST", f"projects/{project_id}/work-items/{old['id']}/comments/", deadline, note)
        result["intake"] = "kept" if status == 0 else f"kept_{status}"
        return True

    def _has_comment(self, site, token, project_id, item: str, external: str, deadline) -> bool:
        """Does this work item carry the system's comment of this external id?"""
        try:
            rows = self._results(site, token, f"projects/{project_id}/work-items/{item}/comments/?per_page=100", deadline, pages=3)
        except PlaneError:
            return False
        return any(isinstance(row, dict) and row.get("external_source") == PLANE_SOURCE and row.get("external_id") == external for row in rows)

    def _identifier(self, business, site, token, project_id, deadline) -> str:
        return next((ident for ident, pid in self._projects(business, site, token, deadline).items() if pid == project_id), "")

    def _relane(self, business, site, token, project_id, base: str, lane: str, deadline) -> str:
        """The item's triage labels (`_TRIAGE_LABEL_RE`) replaced by `lane`'s
        (made when missing), or taken off for `none`; its other labels stay.
        As the shared account. `ok`, `unchanged` or `failed_<n>`."""
        return self._relabel(business, site, token, project_id, base, _TRIAGE_LABEL_RE, "" if lane == "none" else lane, deadline)

    def _relabel(self, business, site, token, project_id, base: str, family, name: str, deadline) -> str:
        """The item's labels of one family (a pattern their whole name
        matches) replaced by `name` (made when missing), or taken off when
        `name` is ''; its other labels stay. As the shared account. `ok`,
        `unchanged` or `failed_<n>`."""
        status, data = self._call(site, token, "GET", f"{base}/?fields=id,labels", deadline)
        held = data.get("labels") if status == 200 and isinstance(data, dict) else None
        if not isinstance(held, list):
            return f"failed_{status}"
        names = self._labels(business, site, token, project_id, deadline)
        held = [str(label) for label in held if isinstance(label, str) and _UUID_RE.fullmatch(label)]
        kept = [label for label in held if not family.fullmatch(names.get(label, ""))]
        if name:
            made = self._label_id(business, site, token, project_id, name, deadline)
            if made is None:
                return "failed_label"
            kept.append(made)
        if sorted(kept) == sorted(held):
            return "unchanged"
        status, _data = self._call(site, token, "PATCH", f"{base}/", deadline, {"labels": kept})
        return "ok" if status == 200 else f"failed_{status}"

    def _append_done(self, site, token, base: str, line: str, deadline) -> str:
        """The lead's "Done when" line added to the end of the item's
        description, unless it says "done when" already (a person wrote one
        meanwhile, or a resend). As the shared account. `ok`, `unchanged` or
        `failed_<n>`."""
        import html
        status, data = self._call(site, token, "GET", f"{base}/?fields=id,description_html", deadline)
        held = data.get("description_html") if status == 200 and isinstance(data, dict) else None
        if not isinstance(held, str):
            return f"failed_{status}"
        if re.search(r"done\s+when", re.sub(r"<[^>]+>", " ", held), re.I):
            return "unchanged"
        added = f"<p><strong>Done when:</strong> {html.escape(line, quote=False)}</p>"
        status, _data = self._call(site, token, "PATCH", f"{base}/", deadline, {"description_html": held + added})
        return "ok" if status == 200 else f"failed_{status}"

    def _repo_label(self, business, site, token, project_id, base: str, repo: str, deadline) -> str:
        """The label `repo:<repo>` added to the item (made when missing),
        unless it has a `repo:` label already: a person's is never replaced.
        As the shared account. `ok`, `unchanged` or `failed_<n>`."""
        status, data = self._call(site, token, "GET", f"{base}/?fields=id,labels", deadline)
        held = data.get("labels") if status == 200 and isinstance(data, dict) else None
        if not isinstance(held, list):
            return f"failed_{status}"
        names = self._labels(business, site, token, project_id, deadline)
        held = [str(label) for label in held if isinstance(label, str) and _UUID_RE.fullmatch(label)]
        if any(names.get(label, "").casefold().startswith("repo:") for label in held):
            return "unchanged"
        made = self._label_id(business, site, token, project_id, f"repo:{repo}", deadline)
        if made is None:
            return "failed_label"
        status, _data = self._call(site, token, "PATCH", f"{base}/", deadline, {"labels": [*held, made]})
        return "ok" if status == 200 else f"failed_{status}"

    def _reassign(self, business, site, token, base: str, member: str, deadline, kind: str = "api_key") -> str:
        """The item's bot assignees (a ghost's account, the shared one) are
        replaced by `member`, a workspace member (not a guest); people
        assigned stay. `ok`, `unchanged`, `unknown_member` or `failed_<n>`."""
        members = self._members(business, site, token, deadline)
        if (members.get(member) or {}).get("role", 0) < 15:
            return "unknown_member"
        status, data = self._call(site, token, "GET", f"{base}/?fields=id,assignees", deadline, kind=kind)
        held = data.get("assignees") if status == 200 and isinstance(data, dict) else None
        if not isinstance(held, list):
            return f"failed_{status}"
        held = [str(a) for a in held if isinstance(a, str) and _UUID_RE.fullmatch(a)]
        kept = [a for a in held if a in members and not members[a].get("bot")]
        wanted = list(dict.fromkeys([*kept, member]))
        if sorted(wanted) == sorted(held):
            return "unchanged"
        status, _data = self._call(site, token, "PATCH", f"{base}/", deadline, {"assignees": wanted}, kind=kind)
        return "ok" if status == 200 else f"failed_{status}"

    # ----------------------------------------------------------- create

    def _label_id(self, business, site, token, project_id, name: str, deadline) -> str | None:
        """The project's label of this name (case-insensitive). A system
        label (`system_label`) is made when it is not there yet; any other
        is only found. Only names `parse_create_request` let through reach
        here."""
        labels = self._labels(business, site, token, project_id, deadline)
        found = next((label_id for label_id, held in labels.items() if held.casefold() == name.casefold()), None)
        if found or not system_label(name):
            return found
        status, data = self._call(site, token, "POST", f"projects/{project_id}/labels/", deadline, {"name": name})
        if status in (200, 201) and isinstance(data, dict) and isinstance(data.get("id"), str) and _UUID_RE.fullmatch(data["id"]):
            with self._lock:
                self._cache.pop((business, "labels", project_id), None)
            return data["id"]
        return None

    def _assignee(self, business, site, token, name: str, deadline) -> str | None:
        """The workspace member (not a guest) with this display name."""
        members = self._members(business, site, token, deadline)
        found = [member for member, held in members.items() if held["name"].casefold() == name.casefold() and held["role"] >= 15]
        return found[0] if len(found) == 1 else None

    def create(self, business: str, items: list, allowance: int) -> list:
        """Each item (`parse_create_request` shaped it), in order: a work
        item in the project of that identifier, keyed by Plane's
        `external_source` `ghosts` and `external_id` = the item's key, so
        Plane refuses a second one (409, with the first one's id: `present`,
        and nothing more is done for it). Its labels (made in the project
        when missing), the member of that display name as its assignee (or
        none, said in the result), its description escaped, and then its
        link. At most `allowance` are created; the rest are `refused`
        (`daily_cap`). Results: [{key, result: created | present | failed |
        refused, why, id, ref, url, assignee, labels, link}]. A key this
        process created or found before is `present` (`known`) with no call
        to Plane: the tick sends each of its items' creations every tick, and
        a 409 and the lookup after it cost two calls each."""
        site, token = self.sites[business], self.token(business)
        if token is None:
            raise PlaneError("no_token")
        deadline = self._monotonic() + PLANE_DEADLINE_SECONDS
        known = self._projects(business, site, token, deadline)
        results = []
        for item in items:
            result = {"key": item["key"], "result": "failed", "why": "", "id": None, "ref": None, "url": None, "assignee": "none", "labels": "ok",
                      "link": "none"}
            results.append(result)
            project_id = known.get(item["project"])
            if project_id is None:
                result["why"] = "unknown_project"
                continue
            try:
                if item.get("intake"):
                    # A proposal: its words only (its fields are in its
                    # text); a member gives labels and fields on accepting.
                    allowance -= self._intake(business, site, token, project_id, item, result, allowance, deadline)
                    continue
                made = self._made_known(business, project_id, item["key"])
                if made is not None:
                    self._created(site, item, result, made, "present", "known")
                    continue
                labels = [self._label_id(business, site, token, project_id, name, deadline) for name in item["labels"]]
                missing = [name for name, label in zip(item["labels"], labels) if label is None]
                if missing:
                    # A system label that could not be made failed; a label
                    # the project does not have is left off.
                    result["labels"] = "failed" if any(system_label(name) for name in missing) else "unknown"
                description = plane_doc_html(item["doc"], item["key"]) if item.get("doc") else (plane_description_html(item["text"]) or "<p></p>")
                body = {"name": item["title"][:MAX_PLANE_NAME_CHARS], "description_html": description,
                        "labels": [label for label in labels if label], "external_source": PLANE_SOURCE, "external_id": item["key"]}
                # The ticket's optional fields, each only when the project
                # has it (docs/tickets.md, "The tracker's catalog").
                fields = item.get("fields") or {}
                memberships, said = self._fields(business, site, token, project_id, fields, body, deadline)
                if fields:
                    result["fields"] = said
                if item["assignee"]:
                    member = self._assignee(business, site, token, item["assignee"], deadline)
                    result["assignee"] = "ok" if member else "unknown"
                    if member:
                        body["assignees"] = [member]
                if allowance <= 0:
                    # Asked for first whether it is there already: a key the
                    # tick sends again is never refused for the cap.
                    status, data = self._call(site, token, "GET", f"projects/{project_id}/work-items/?external_id={urllib.parse.quote(item['key'], safe='')}"
                                              f"&external_source={PLANE_SOURCE}", deadline)
                    if status == 200 and isinstance(data, dict) and isinstance(data.get("id"), str) and _UUID_RE.fullmatch(data["id"]):
                        self._created(site, item, result, data, "present", "plane_has_it")
                    else:
                        result.update(result="refused", why="daily_cap", assignee="none", labels="none")
                    continue
                # A ghost's proposal is made by that ghost's own account
                # when the broker has its token (else, or when Plane refuses
                # it, by the shared one).
                writer, kind = self.acting(business, item.get("ghost") or "")
                status, data = self._call(site, writer, "POST", f"projects/{project_id}/work-items/", deadline, body, kind=kind)
                if status in (401, 403) and kind == "ghost_token":
                    writer, kind = token, "api_key"
                    status, data = self._call(site, writer, "POST", f"projects/{project_id}/work-items/", deadline, body)
                if status == 409 and isinstance(data, dict) and isinstance(data.get("id"), str) and _UUID_RE.fullmatch(data["id"]):
                    status, data = self._call(site, token, "GET", f"projects/{project_id}/work-items/{data['id']}/", deadline)
                    if status == 200 and isinstance(data, dict):
                        self._created(site, item, result, data, "present", "plane_has_it")
                    else:
                        result.update(why=f"lookup_{status}")
                    continue
                if status not in (200, 201) or not isinstance(data, dict) or not isinstance(data.get("id"), str) or not _UUID_RE.fullmatch(data["id"]):
                    result.update(why=f"create_{status}")
                    continue
                allowance -= 1
                self._created(site, item, result, data, "created", "ok")
                if item.get("ghost"):
                    result["as"] = "ghost" if kind == "ghost_token" else "shared"
                for name, path in memberships:
                    status, _data = self._call(site, writer, "POST", path, deadline, {"issues": [data["id"]]}, kind=kind)
                    if status not in (200, 201):
                        result["fields"][name] = f"failed_{status}"
                if item["link"]:
                    status, _data = self._call(site, writer, "POST", f"projects/{project_id}/work-items/{data['id']}/links/", deadline, item["link"], kind=kind)
                    result["link"] = "ok" if status in (200, 201, 400) else f"failed_{status}"
            except PlaneError as error:
                result.update(result="failed", why=error.reason[:60])
            finally:
                # (In `finally`: the paths above end with `continue`.) Never a
                # proposal: its decision is checked again each time.
                if result["result"] in ("created", "present") and result["why"] != "known" and not item.get("intake") and result.get("id"):
                    sequence = int(result["ref"].rsplit("-", 1)[1]) if result.get("ref") else None
                    self._made_remember(business, project_id, item["key"], result["id"], sequence)
        return results

    def _fields(self, business, site, token, project_id, fields: dict, body: dict, deadline) -> tuple[list, dict]:
        """A created item's optional fields onto Plane: the estimate point,
        the parent, the due date and the priority go in the work item's body; the module
        and the cycle are memberships made after it (returned as (field,
        path) to POST {"issues": [id]} to). And what became of each: ok, or
        unknown (the project has no such module, cycle or open item), or
        for `estimate` unsupported (Plane serves no estimates to the API),
        said in the result, never guessed."""
        said, memberships = {}, []
        if "estimate" in fields:
            # Plane 1.5.1 serves no estimates to the API (`_estimates`): said, never guessed.
            said["estimate"] = "unsupported"
        if "due" in fields:
            body["target_date"], said["due"] = fields["due"], "ok"
        if "priority" in fields:
            body["priority"], said["priority"] = fields["priority"], "ok"
        if "parent" in fields:
            status, data = self._call(site, token, "GET", f"work-items/{fields['parent']}/", deadline)
            parent = data.get("id") if status == 200 and isinstance(data, dict) and isinstance(data.get("id"), str) and _UUID_RE.fullmatch(data["id"]) else None
            said["parent"] = "ok" if parent and data.get("project") in (project_id, None) else "unknown"
            if said["parent"] == "ok":
                body["parent"] = parent
        if "module" in fields:
            module = next((m["id"] for m in self._modules(business, site, token, project_id, deadline) if m["name"].casefold() == fields["module"].casefold()), None)
            said["module"] = "ok" if module else "unknown"
            if module:
                memberships.append(("module", f"projects/{project_id}/modules/{module}/module-issues/"))
        if "cycle" in fields:
            today = time.strftime("%Y-%m-%d", time.gmtime(self._clock()))
            cycle = next((c["id"] for c in catalog_cycles(self._cycles(business, site, token, project_id, deadline), today) if c["when"] == fields["cycle"]), None)
            said["cycle"] = "ok" if cycle else "unknown"
            if cycle:
                memberships.append(("cycle", f"projects/{project_id}/cycles/{cycle}/cycle-issues/"))
        return memberships, said

    @staticmethod
    def _key_line(key: str) -> str:
        import html
        return f"<p>Key: {html.escape(key)}</p>"

    def _intake(self, business, site, token, project_id, item: dict, result: dict, allowance: int, deadline) -> int:
        """A ghost's proposal into the project's intake (Plane's intake
        status -2, pending): as the ghost that filed it when the broker has
        its token, else as the shared account. Its identity is its key, never
        its words: Plane's intake form takes no `external_id`, so the work
        item gets `external_source` `ghosts` and `external_id` = the key
        right after it is made, and a key Plane has under that id is
        `present` however the item was renamed or rewritten since (asked of
        Plane every time: nothing is made twice). An item filed before that
        (no external id) is found by its key in its description, either
        footer form, and is given the external id then. Labels and an
        assignee are a member's to give when they accept it, except the
        system's triage label and whom it waits for (`_triage_marks`). 1 when
        one was made (it counts against the day's cap), else 0."""
        result.update(assignee="none", labels="none")
        held = self._by_external_id(site, token, project_id, item["key"], deadline)
        if held is not None:
            self._created(site, item, result, held, "present", "plane_has_it")
            return 0
        for entry in self._results(site, token, f"projects/{project_id}/intake-issues/?per_page=100", deadline, pages=3):
            detail = entry.get("issue_detail") if isinstance(entry.get("issue_detail"), dict) else {}
            if (isinstance(detail.get("id"), str) and _UUID_RE.fullmatch(detail["id"]) and not detail.get("external_id")
                    and description_has_key(detail.get("description_html"), item["key"])):
                self._created(site, item, result, detail, "present", "plane_has_it")
                result["key_set"] = self._set_key(site, token, project_id, detail["id"], item["key"], deadline)
                return 0
        if allowance <= 0:
            result.update(result="refused", why="daily_cap")
            return 0
        writer, kind = self.acting(business, item.get("ghost") or "")
        description = plane_doc_html(item["doc"], item["key"]) if item.get("doc") else (plane_description_html(item["text"]) or "") + self._key_line(item["key"])
        proposal = {"issue": {"name": item["title"][:MAX_PLANE_NAME_CHARS], "description_html": description,
                              "priority": "none"}}
        status, data = self._call(site, writer, "POST", f"projects/{project_id}/intake-issues/", deadline, proposal, kind=kind)
        if status in (401, 403) and kind == "ghost_token":
            writer, kind = token, "api_key"
            status, data = self._call(site, writer, "POST", f"projects/{project_id}/intake-issues/", deadline, proposal)
        detail = data.get("issue_detail") if isinstance(data, dict) and isinstance(data.get("issue_detail"), dict) else {}
        if status not in (200, 201) or not isinstance(detail.get("id"), str) or not _UUID_RE.fullmatch(detail["id"]):
            result.update(why=f"intake_{status}")
            return 0
        self._created(site, item, result, detail, "created", "ok")
        result["as"] = "ghost" if kind == "ghost_token" else "shared"
        result["key_set"] = self._set_key(site, token, project_id, detail["id"], item["key"], deadline)
        self._triage_marks(business, site, token, project_id, detail["id"], item, result, deadline)
        if item["link"]:
            status, _data = self._call(site, writer, "POST", f"projects/{project_id}/work-items/{detail['id']}/links/", deadline, item["link"], kind=kind)
            result["link"] = "ok" if status in (200, 201, 400) else f"failed_{status}"
        return 1

    def _intake_status(self, site, token, project_id, item: str, deadline) -> int | None:
        """The intake status of this work item (Plane: -2 pending, -1
        declined, 0 snoozed, 1 accepted, 2 duplicate), or None when it is
        not in the intake."""
        try:
            rows = self._results(site, token, f"projects/{project_id}/intake-issues/?per_page=100", deadline, pages=3)
        except PlaneError:
            return None
        return next((row.get("status") for row in rows if isinstance(row.get("issue_detail"), dict) and row["issue_detail"].get("id") == item
                     and isinstance(row.get("status"), int)), None)

    def _intake_decision(self, site, writer, token, project_id, item: str, decision: str, deadline, kind: str) -> str:
        """`ordinary`, `ok`, `not_taken` or `failed_<status>`: the intake's
        own decision on a work item, read back (a person's from a card, see
        `updates`; and a move out of the intake, `_move_from_intake`)."""
        before = self._intake_status(site, token, project_id, item, deadline)
        if before is None:
            return "ordinary"
        wanted = 1 if decision == "accept" else -1
        if before == wanted:
            return "ok"
        said = self._intake_patch(site, writer, token, project_id, item, wanted, deadline, kind)
        if said == "not_taken" and kind == "ghost_token":
            # A ghost's account (the lead's) is a project member; the shared
            # account may be the project's admin (the lab makes it one).
            said = self._intake_patch(site, token, token, project_id, item, wanted, deadline, "api_key")
        return said

    def _intake_patch(self, site, writer, token, project_id, item: str, wanted: int, deadline, kind: str) -> str:
        status, _data = self._call(site, writer, "PATCH", f"projects/{project_id}/intake-issues/{item}/", deadline, {"status": wanted}, kind=kind)
        if status in (401, 403):
            # Plane refuses an account that is not the project's admin
            # outright (or, below, answers 200 and keeps the item as it was).
            return "not_taken"
        if status != 200:
            return f"failed_{status}"
        return "ok" if self._intake_status(site, token, project_id, item, deadline) == wanted else "not_taken"

    def _item_by_ref(self, site, token, project_id, ref: str, deadline) -> str | None:
        """The work item of a ref (`ACME-40`), a proposal in the intake
        first (Plane's work-item routes leave a pending one out), then among
        the project's work items, by its sequence number."""
        sequence = int(ref.rsplit("-", 1)[1])
        try:
            rows = [entry.get("issue_detail") for entry in self._results(site, token, f"projects/{project_id}/intake-issues/?per_page=100", deadline,
                                                                          pages=3) if isinstance(entry.get("issue_detail"), dict)]
        except PlaneError:
            rows = []
        rows += self._results(site, token, f"projects/{project_id}/work-items/?per_page=100&fields=id,sequence_id", deadline, pages=PLANE_KEY_SCAN_PAGES)
        return next((row["id"] for row in rows if isinstance(row, dict) and row.get("sequence_id") == sequence and isinstance(row.get("id"), str)
                     and _UUID_RE.fullmatch(row["id"])), None)

    def _item_by_key(self, site, token, project_id, key: str, deadline) -> str | None:
        """The work item the system made for this key, or None: by Plane's
        external id first (1.5.1 answers the one item for an external id and
        source, or 404), else by the key's footer in its description, as the
        create route finds a proposal (`description_has_key`, either form): in
        the intake, then among the project's work items. An item found by its
        footer is given the external id, so the next lookup is one call. A
        person's rename or rewrite that keeps the key line changes nothing."""
        held = self._by_external_id(site, token, project_id, key, deadline)
        if held is not None:
            return held["id"]
        try:
            rows = [entry.get("issue_detail") for entry in self._results(site, token, f"projects/{project_id}/intake-issues/?per_page=100", deadline,
                                                                          pages=3) if isinstance(entry.get("issue_detail"), dict)]
        except PlaneError:
            rows = []                       # a project without an intake
        rows += self._results(site, token, f"projects/{project_id}/work-items/?per_page=100&fields=id,description_html,external_id,external_source",
                              deadline, pages=PLANE_KEY_SCAN_PAGES)
        for row in rows:
            if (isinstance(row, dict) and isinstance(row.get("id"), str) and _UUID_RE.fullmatch(row["id"]) and not row.get("external_id")
                    and description_has_key(row.get("description_html"), key)):
                self._set_key(site, token, project_id, row["id"], key, deadline)
                return row["id"]
        return None

    def _by_external_id(self, site, token, project_id, key: str, deadline) -> dict | None:
        """The work item Plane holds under `external_source` `ghosts` and
        this key (Plane 1.5.1 answers the one item, or 404), else None."""
        status, data = self._call(site, token, "GET", f"projects/{project_id}/work-items/?external_id={urllib.parse.quote(key, safe='')}"
                                  f"&external_source={PLANE_SOURCE}", deadline)
        if status == 200 and isinstance(data, dict) and isinstance(data.get("id"), str) and _UUID_RE.fullmatch(data["id"]):
            return data
        return None

    def _triage_marks(self, business, site, token, project_id, work_id: str, item: dict, result: dict, deadline) -> None:
        """A proposal's lane in the intake (docs/lead.md, "Triage"): its lane
        label (`_TRIAGE_LABEL_RE`, the only labels an intake item gets from
        the system) and whom it waits for (the owner), as the shared account.
        Said in the result: `labels` and `assignee` ok, unknown or failed."""
        names = [name for name in item["labels"] if _TRIAGE_LABEL_RE.fullmatch(name)]
        if not names and not item["assignee"]:
            return
        body = {}
        if names:
            labels = [self._label_id(business, site, token, project_id, name, deadline) for name in names]
            result["labels"] = "ok" if all(labels) else "failed"
            body["labels"] = [label for label in labels if label]
        if item["assignee"]:
            member = self._assignee(business, site, token, item["assignee"], deadline)
            result["assignee"] = "ok" if member else "unknown"
            if member:
                body["assignees"] = [member]
        if body.get("labels") or body.get("assignees"):
            status, _data = self._call(site, token, "PATCH", f"projects/{project_id}/work-items/{work_id}/", deadline,
                                       {k: v for k, v in body.items() if v})
            if status != 200:
                result.update(labels="failed" if names else result["labels"], assignee="failed" if item["assignee"] else result["assignee"])

    def _set_key(self, site, token, project_id, work_id: str, key: str, deadline) -> str:
        """Give a proposal its key as Plane's external id, as the shared
        account: `ok`, or `failed_<status>` (the description's key line
        still finds it)."""
        status, _data = self._call(site, token, "PATCH", f"projects/{project_id}/work-items/{work_id}/", deadline,
                                   {"external_source": PLANE_SOURCE, "external_id": key})
        return "ok" if status == 200 else f"failed_{status}"

    def _created(self, site: PlaneSite, item: dict, result: dict, data: dict, word: str, why: str) -> None:
        sequence = data.get("sequence_id") if isinstance(data.get("sequence_id"), int) and not isinstance(data.get("sequence_id"), bool) else None
        ref = f"{item['project']}-{sequence}" if sequence else None
        url = f"{site.web}/{site.workspace}/browse/{ref}/" if site.web and ref else None
        result.update(result=word, why=why, id=data["id"], ref=ref, url=url)
        if word == "present":
            result.update(assignee="none", labels="none")

    # ----------------------------------------------------------- mirror

    def mirror(self, business: str, source: str, project: str, entries: list) -> list:
        """The tracker hub's mirror (docs/hub.md) in this business's internal
        workspace: for each entry {item, fields (mirror_fields), ghost, key,
        text, links, state}, the linked work item in `project`, upserted by
        Plane's `external_source` (the tracker's kind) and `external_id`
        (the ticket's id): its name, description, priority, labels `mirror`
        (and `link-only`) and its ghost as assignee (the ghost's own bot
        user, else the shared bot), written only when they differ; then the
        outcome as a keyed comment with its links and state (`updates`). A
        ticket the tracker no longer has moves the item to Cancelled with a
        comment, once; nothing is ever deleted. Results: [{item, key,
        result: mirrored | failed, why, id, ref}]."""
        site, token = self.sites[business], self.token(business)
        if token is None:
            raise PlaneError("no_token")
        deadline = self._monotonic() + PLANE_DEADLINE_SECONDS
        project_id = self._projects(business, site, token, deadline).get(project)
        results = []
        if project_id is None:
            return [{"item": e["item"], "key": e["key"], "result": "failed", "why": "unknown_project", "id": None, "ref": None} for e in entries]
        members = self._members(business, site, token, deadline)
        shared = next((m for m, held in members.items() if held["kind"] == "ghost" and held["ghost"] is None), None)
        for entry in entries:
            result = {"item": entry["item"], "key": entry["key"], "result": "failed", "why": "", "id": None, "ref": None}
            results.append(result)
            fields = entry["fields"]
            try:
                status, held = self._call(site, token, "GET", f"projects/{project_id}/work-items/?external_id={entry['item']}&external_source={source}",
                                          deadline)
                held = held if status == 200 and isinstance(held, dict) and isinstance(held.get("id"), str) and _UUID_RE.fullmatch(held["id"]) else None
                if fields["gone"]:
                    if held is None:
                        result.update(result="mirrored", why="gone_never_mirrored")
                        continue
                    update = {"project": project_id, "item": held["id"], "key": "gone/ticket", "state": "group:cancelled", "links": [],
                              "text": "The ticket this mirrors is gone from its tracker (deleted, or out of reach): this item stays, cancelled."}
                    self.updates(business, [update])
                    result.update(result="mirrored", why="gone", id=held["id"])
                    continue
                ghost = next((m for m, h in members.items() if h["kind"] == "ghost" and entry["ghost"] and h["ghost"] == entry["ghost"]), None) or shared
                labels = [self._label_id(business, site, token, project_id, name, deadline)
                          for name in ([MIRROR_LABEL] + ([LINK_ONLY_LABEL] if fields["link_only"] else []))]
                want = {"name": fields["name"], "description_html": plane_description_html(fields["text"]) or "<p></p>", "priority": fields["priority"],
                        "labels": sorted(label for label in labels if label), "assignees": [ghost] if ghost else []}
                if held is None:
                    # POST with the external id: Plane 1.5.1 routes no PUT on the list (its
                    # upsert view exists but is not served: 405), and answers a POST for an
                    # external id it already has with 409 and that item's id (a tick that
                    # raced this one): then the fields are written to that item.
                    status, data = self._call(site, token, "POST", f"projects/{project_id}/work-items/", deadline,
                                              {**want, "external_source": source, "external_id": entry["item"]})
                    if status == 409 and isinstance(data, dict) and isinstance(data.get("id"), str) and _UUID_RE.fullmatch(data["id"]):
                        status, data = self._call(site, token, "PATCH", f"projects/{project_id}/work-items/{data['id']}/", deadline, want)
                else:
                    def same(k, v):
                        if k in ("labels", "assignees"):
                            return sorted(map(str, held.get(k) or [])) == v
                        if k == "description_html":  # Plane cleans the HTML it keeps: compare the text
                            return plain_text(held.get(k) if isinstance(held.get(k), str) else "", 20000)[0] == plain_text(v, 20000)[0]
                        return held.get(k) == v
                    differ = {k: v for k, v in want.items() if not same(k, v)}
                    status, data = (200, held) if not differ else self._call(site, token, "PATCH", f"projects/{project_id}/work-items/{held['id']}/",
                                                                              deadline, differ)
                if status not in (200, 201) or not isinstance(data, dict) or not isinstance(data.get("id"), str) or not _UUID_RE.fullmatch(data["id"]):
                    result.update(why=f"upsert_{status}")
                    continue
                sequence = data.get("sequence_id") if isinstance(data.get("sequence_id"), int) and not isinstance(data.get("sequence_id"), bool) else None
                result.update(id=data["id"], ref=f"{project}-{sequence}" if sequence else None)
                if sequence and site.web:
                    # Where the item is, for the ticket it mirrors (`hub_mirror` tells it).
                    result["url"] = f"{site.web}/{site.workspace}/browse/{project}-{sequence}/"
                links = ([{"title": f"{fields['ref']} in {source.capitalize()}", "url": fields["url"]}] if fields.get("url") else []) + entry["links"]
                done = self.updates(business, [{"project": project_id, "item": data["id"], "key": entry["key"], "text": entry["text"],
                                                "links": links[:MAX_PLANE_LINKS], "state": entry["state"]}])[0]
                result.update(result="mirrored" if done["result"] in ("posted", "present") else "failed", why=done.get("why", ""))
            except PlaneError as error:
                result.update(result="failed", why=error.reason[:60])
        return results

    # --------------------------------------------------------- snapshot

    def meeting(self, business: str, projects: tuple, date: str = "") -> dict | None:
        """A call's record, read only (docs/meetings.md): the work item of
        these projects labelled `meeting-notes` and `meeting:<date>` (the
        newest such item when `date` is ""), its description as plain text,
        whole up to MAX_MEETING_CHARS. None when there is none. Raises
        PlaneError."""
        site, token = self.sites[business], self.token(business)
        if token is None:
            raise PlaneError("no_token")
        deadline = self._monotonic() + PLANE_DEADLINE_SECONDS
        known = self._projects(business, site, token, deadline)
        found = []
        for identifier in projects:
            project_id = known.get(identifier)
            if project_id is None:
                continue
            labels = self._labels(business, site, token, project_id, deadline)
            notes = {label_id for label_id, name in labels.items() if name.casefold() == MEETING_LABEL}
            dated = {label_id: name[len("meeting:"):] for label_id, name in labels.items()
                     if name.casefold().startswith("meeting:") and _MEETING_DATE_RE.fullmatch(name[len("meeting:"):])}
            if not notes or not dated:
                continue
            fields = "id,name,sequence_id,labels,updated_at"
            for work in self._results(site, token, f"projects/{project_id}/work-items/?per_page=500&order_by=-updated_at&fields={fields}", deadline):
                held = {str(i) for i in work.get("labels") or []}
                days = sorted(dated[i] for i in held if i in dated)
                if not (held & notes) or not days or (date and date not in days) or not isinstance(work.get("id"), str):
                    continue
                found.append((date or days[-1], str(work.get("updated_at") or ""), identifier, project_id, work))
        if not found:
            return None
        day, updated, identifier, project_id, work = max(found, key=lambda f: (f[0], f[1]))
        detail = self._get(site, token, f"projects/{project_id}/work-items/{work['id']}/?fields=id,description_html", deadline)
        html_text = detail.get("description_html") if isinstance(detail, dict) and isinstance(detail.get("description_html"), str) else ""
        text, cut = plain_text(html_text, MAX_MEETING_CHARS)
        sequence = work.get("sequence_id") if isinstance(work.get("sequence_id"), int) and not isinstance(work.get("sequence_id"), bool) else None
        ref = f"{identifier}-{sequence}" if sequence else None
        return {"date": day, "title": str(work.get("name") or "")[:MAX_PLANE_NAME_CHARS], "ref": ref,
                "url": f"{site.web}/{site.workspace}/browse/{ref}/" if site.web and ref else None, "updated_at": updated[:40] or None,
                "text": text, "truncated": cut}

    def snapshot(self, business: str, projects: tuple, documents: str = "", asks: bool = False) -> dict:
        """For a scheduled job, read only: the open work items (not done or
        cancelled) of these projects, the most recently changed first, at
        most MAX_SNAPSHOT_ITEMS in all. For each: its reference and address,
        title, state and group, assignees' and labels' names, when it last
        changed, and the first MAX_SNAPSHOT_TEXT_CHARS of its description as
        plain text. Plane's pages are not read (`documents` is always empty
        here). With `asks`, also `asks`: every item of any state, done and
        cancelled too, whose description quotes the owner (`owner_quote`),
        the newest change first, at most MAX_SNAPSHOT_ASKS: its reference,
        address, title, state and group, assignees, the quoted line, the
        date it gives, when it was made and last changed. Raises PlaneError."""
        site, token = self.sites[business], self.token(business)
        if token is None:
            raise PlaneError("no_token")
        deadline = self._monotonic() + PLANE_DEADLINE_SECONDS
        known = self._projects(business, site, token, deadline)
        members = self._members(business, site, token, deadline)
        out, left, found_asks = [], MAX_SNAPSHOT_ITEMS, []
        for identifier in projects:
            project_id = known.get(identifier)
            entry = {"identifier": identifier, "id": project_id, "items": [], "more": 0}
            out.append(entry)
            if project_id is None:
                continue
            entry["catalog"] = self._catalog_or_none(business, site, token, project_id, identifier, deadline)
            labels = self._labels(business, site, token, project_id, deadline)
            states = self._states(business, site, token, project_id, deadline)
            fields = "id,name,sequence_id,labels,state,assignees,updated_at,created_at,description_html,external_id,external_source"
            listed = self._results(site, token, f"projects/{project_id}/work-items/?per_page=500&order_by=-updated_at&fields={fields}", deadline)
            if asks:
                found_asks += self._asks(site, identifier, listed, states, members)
            open_items = []
            for work in listed:
                state = states.get(work.get("state")) if isinstance(work.get("state"), str) else None
                if not (isinstance(work.get("id"), str) and _UUID_RE.fullmatch(work["id"])) or state is None or state["group"] in ("completed", "cancelled"):
                    continue
                open_items.append((_plane_time(work.get("updated_at")) or 0.0, work, state))
            open_items.sort(key=lambda found: (-found[0], found[1]["id"]))
            for _when, work, state in open_items:
                if left <= 0:
                    entry["more"] += 1
                    continue
                left -= 1
                sequence = work.get("sequence_id") if isinstance(work.get("sequence_id"), int) and not isinstance(work.get("sequence_id"), bool) else 0
                ref = f"{identifier}-{sequence}" if sequence else None
                text, cut = plain_text(work.get("description_html") if isinstance(work.get("description_html"), str) else "")
                name = work.get("name") if isinstance(work.get("name"), str) else ""
                entry["items"].append({
                    "ref": ref, "url": f"{site.web}/{site.workspace}/browse/{ref}/" if site.web and ref else None, "title": name[:MAX_PLANE_NAME_CHARS],
                    "state": state["name"], "group": state["group"],
                    "assignees": sorted({members[a]["name"] for a in work.get("assignees") or [] if isinstance(a, str) and a in members})[:10],
                    "labels": sorted({labels[str(i)] for i in work.get("labels") or [] if str(i) in labels})[:MAX_SNAPSHOT_LABELS],
                    "updated_at": work.get("updated_at") if isinstance(work.get("updated_at"), str) and len(work["updated_at"]) <= 40 else None,
                    "text": text, "truncated": cut,
                    # The system's key when the system made it (its identity:
                    # a person may rename or rewrite it, the key stays).
                    "key": work["external_id"] if work.get("external_source") == PLANE_SOURCE and isinstance(work.get("external_id"), str)
                    and SNAPSHOT_KEY_RE.fullmatch(work["external_id"]) else None,
                })
        document = {"schema": 1, "kind": "plane", "workspace": site.workspace, "web": site.web, "projects": out, "documents": [],
                    "documents_note": "Plane's pages are not read" if documents else ""}
        if asks:
            found_asks.sort(key=lambda ask: (ask.pop("_when"), ask["ref"] or ""), reverse=True)
            document["asks"] = found_asks[:MAX_SNAPSHOT_ASKS]
            document["asks_more"] = max(0, len(found_asks) - MAX_SNAPSHOT_ASKS)
        return document

    def _asks(self, site, identifier: str, listed: list, states: dict, members: dict) -> list:
        """The owner's requests among a project's items, of any state (`snapshot` with `asks`)."""
        out = []
        for work in listed:
            state = states.get(work.get("state")) if isinstance(work.get("state"), str) else None
            if not (isinstance(work.get("id"), str) and _UUID_RE.fullmatch(work["id"])) or state is None:
                continue
            text, _cut = plain_text(work.get("description_html") if isinstance(work.get("description_html"), str) else "", 4 * MAX_SNAPSHOT_TEXT_CHARS)
            quoted = owner_quote(text)
            if quoted is None:
                continue
            sequence = work.get("sequence_id") if isinstance(work.get("sequence_id"), int) and not isinstance(work.get("sequence_id"), bool) else 0
            ref = f"{identifier}-{sequence}" if sequence else None
            name = work.get("name") if isinstance(work.get("name"), str) else ""
            stamp_of = lambda key: work[key] if isinstance(work.get(key), str) and len(work[key]) <= 40 else None  # noqa: E731
            out.append({"ref": ref, "url": f"{site.web}/{site.workspace}/browse/{ref}/" if site.web and ref else None, "title": name[:MAX_PLANE_NAME_CHARS],
                        "state": state["name"], "group": state["group"],
                        "assignees": sorted({members[a]["name"] for a in work.get("assignees") or [] if isinstance(a, str) and a in members})[:10],
                        "quote": quoted[1], "date": quoted[0], "created_at": stamp_of("created_at"), "updated_at": stamp_of("updated_at"),
                        "_when": _plane_time(work.get("updated_at")) or 0.0})
        return out

    # ------------------------------------------------------------ index

    def _handed_any(self, business, site, token, project_id, work, shared: set, members: dict, deadline, reads: list) -> bool | None:
        """Whether a person put the shared "any ghost" account on this open
        item (Plane's activity log: an assignee added by a member who is not
        a bot), the rule a start by assignment follows (`_item`). A
        project's default assignee is put on at creation with no activity
        entry, so it is never `handed`. None when this call has used its
        reads (MAX_INDEX_HANDED_READS); remembered per item and change, a
        "no" only once Plane has had time to write its activity log."""
        key = (business, work["id"], work.get("updated_at"))
        if key in self._handed_memo:
            return self._handed_memo[key]
        if reads[0] <= 0:
            return None
        reads[0] -= 1
        activities = self._results(site, token, f"projects/{project_id}/work-items/{work['id']}/activities/?per_page=500", deadline,
                                   pages=PLANE_ACTIVITY_PAGES)
        handed = any(a.get("verb") == "updated" and a.get("field") == "assignees" and str(a.get("new_identifier") or "") in shared
                     and (members.get(a.get("actor")) or {}).get("kind") == "person" for a in activities if isinstance(a, dict))
        # Plane writes its activity log from a queue: a "no" for an item that changed a moment ago
        # may be early, so it is asked again next time; a "yes", or a "no" once Plane has had
        # time, is kept until the item changes.
        updated = _plane_time(work.get("updated_at"))
        settled = updated is not None and self._clock() - updated > PLANE_ACTIVITY_LAG_SECONDS
        if handed or settled:
            if len(self._handed_memo) >= MAX_HANDED_MEMO:
                self._handed_memo.clear()
            self._handed_memo[key] = handed
        return handed

    def _who(self, members: dict, member) -> dict | None:
        found = members.get(member) if isinstance(member, str) else None
        if found is None:
            return None
        if found["kind"] == "person":
            return {"kind": "person", "ghost": None, "name": found["name"][:80] or None}
        return {"kind": found["kind"], "ghost": found["ghost"], "name": None}

    def index(self, business: str, projects: tuple) -> dict:
        """For the session store (the tick's session step), read only and
        metadata only: per project its work items (open, and closed in the
        last INDEX_CLOSED_DAYS), cycles and modules with their counts, and
        intake proposals. For an item: its reference, title (cut at
        MAX_INDEX_TITLE_CHARS), state and group, priority, assignees as
        kinds (a ghost by its roster id, a person by display name), due and
        start dates, cycle, modules, labels, address, when it changed, and
        for an open item on the shared "any ghost" account whether a person
        put it there (`handed`, `_handed_any`). Never a description, a
        comment or a member's address. `complete` says
        nothing of the project was left out, so the store may treat what is
        missing as gone. Raises PlaneError."""
        site, token = self.sites[business], self.token(business)
        if token is None:
            raise PlaneError("no_token")
        deadline = self._monotonic() + PLANE_DEADLINE_SECONDS
        known = self._projects(business, site, token, deadline)
        members = self._members(business, site, token, deadline)
        since = self._clock() - INDEX_CLOSED_DAYS * 86400
        out, left = [], MAX_INDEX_ITEMS
        reads = [MAX_INDEX_HANDED_READS]

        def url(ref):
            return f"{site.web}/{site.workspace}/browse/{ref}/" if site.web and ref else None

        def count(value) -> int | None:
            return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 1000000 else None

        def name(value, limit=80) -> str:
            return " ".join(value.split())[:limit] if isinstance(value, str) else ""

        for identifier in projects:
            project_id = known.get(identifier)
            entry = {"identifier": identifier, "id": project_id, "items": [], "cycles": [], "modules": [], "intake": [], "complete": True}
            out.append(entry)
            if project_id is None:
                continue
            labels = self._labels(business, site, token, project_id, deadline)
            states = self._states(business, site, token, project_id, deadline)
            # Cycles and modules first, so each item can name its own.
            in_cycle, in_modules = {}, {}
            for cycle in self._results(site, token, f"projects/{project_id}/cycles/?per_page=100", deadline)[:MAX_INDEX_CYCLES]:
                cycle_id = cycle.get("id")
                if not (isinstance(cycle_id, str) and _UUID_RE.fullmatch(cycle_id)):
                    continue
                end = _plane_date(cycle.get("end_date"))
                entry["cycles"].append({"cycle": cycle_id, "name": name(cycle.get("name")), "start": _plane_date(cycle.get("start_date")), "end": end,
                                        "total": count(cycle.get("total_issues")), "done": count(cycle.get("completed_issues"))})
                ended = _plane_time(f"{end}T00:00:00+00:00") if end else None
                if ended is not None and ended < since:
                    continue
                for work in self._results(site, token, f"projects/{project_id}/cycles/{cycle_id}/cycle-issues/?per_page=1000&fields=id", deadline):
                    if isinstance(work.get("id"), str):
                        in_cycle.setdefault(work["id"], cycle_id)
            for module in self._results(site, token, f"projects/{project_id}/modules/?per_page=100", deadline)[:MAX_INDEX_MODULES]:
                module_id = module.get("id")
                if not (isinstance(module_id, str) and _UUID_RE.fullmatch(module_id)):
                    continue
                status = module.get("status") if isinstance(module.get("status"), str) and re.fullmatch(r"[a-z-]{1,20}", module["status"]) else None
                entry["modules"].append({"module": module_id, "name": name(module.get("name")), "status": status,
                                         "start": _plane_date(module.get("start_date")), "target": _plane_date(module.get("target_date")),
                                         "total": count(module.get("total_issues")), "done": count(module.get("completed_issues")),
                                         "lead": self._who(members, module.get("lead"))})
                for work in self._results(site, token, f"projects/{project_id}/modules/{module_id}/module-issues/?per_page=1000&fields=id", deadline):
                    if isinstance(work.get("id"), str):
                        in_modules.setdefault(work["id"], []).append(module_id)
            fields = "id,name,sequence_id,labels,state,assignees,priority,target_date,start_date,updated_at,external_source,external_id"
            listed = self._results(site, token, f"projects/{project_id}/work-items/?per_page=500&order_by=-updated_at&fields={fields}", deadline)
            chosen = []
            for work in listed:
                state = states.get(work.get("state")) if isinstance(work.get("state"), str) else None
                if not (isinstance(work.get("id"), str) and _UUID_RE.fullmatch(work["id"])) or state is None:
                    continue
                changed = _plane_time(work.get("updated_at")) or 0.0
                if state["group"] in ("completed", "cancelled") and changed < since:
                    continue
                chosen.append((state["group"] in ("completed", "cancelled"), -changed, work["id"], work, state))
            chosen.sort(key=lambda found: found[:3])  # open first, then the newest change
            for _closed, _when, _id, work, state in chosen:
                if left <= 0:
                    entry["complete"] = False
                    continue
                left -= 1
                sequence = work.get("sequence_id") if isinstance(work.get("sequence_id"), int) and not isinstance(work.get("sequence_id"), bool) else 0
                ref = f"{identifier}-{sequence}" if sequence else None
                who = [self._who(members, a) for a in work.get("assignees") or []]
                priority = work.get("priority") if work.get("priority") in PLANE_PRIORITIES else None
                entry["items"].append({
                    "item": work["id"], "ref": ref, "url": url(ref), "title": name(work.get("name"), MAX_INDEX_TITLE_CHARS),
                    "state": state["name"][:60], "group": state["group"], "priority": priority,
                    "assignees": sorted([w for w in who if w], key=lambda w: (w["kind"], w["ghost"] or "", w["name"] or ""))[:MAX_INDEX_ASSIGNEES],
                    "due": _plane_date(work.get("target_date")), "start": _plane_date(work.get("start_date")),
                    "cycle": in_cycle.get(work["id"]), "modules": sorted(in_modules.get(work["id"], []))[:5],
                    "labels": sorted({labels[str(i)][:50] for i in work.get("labels") or [] if str(i) in labels})[:MAX_INDEX_LABELS],
                    "updated_at": work.get("updated_at") if isinstance(work.get("updated_at"), str) and len(work["updated_at"]) <= 40 else None,
                })
                # The tracker hub's mirror (docs/hub.md): which external
                # ticket this item mirrors, by the tracker's own id (the tick
                # names it by its reference), and whether it is link only.
                if work.get("external_source") in MIRROR_SOURCES and isinstance(work.get("external_id"), str) and _UUID_RE.fullmatch(work["external_id"]):
                    names = set(entry["items"][-1]["labels"])
                    entry["items"][-1]["mirror_of"] = {"tracker": work["external_source"], "item": work["external_id"]}
                    entry["items"][-1]["link_only"] = LINK_ONLY_LABEL in names
                shared = {a for a in work.get("assignees") or [] if isinstance(a, str) and (members.get(a) or {}).get("kind") == "ghost"
                          and (members.get(a) or {}).get("ghost") is None}
                if shared and state["group"] not in ("completed", "cancelled"):
                    handed = self._handed_any(business, site, token, project_id, work, shared, members, deadline, reads)
                    if handed is not None:
                        entry["items"][-1]["handed"] = handed
            # Intake (Plane's triage): a project without intake answers an
            # error, which means no proposals, not a failed index.
            try:
                proposals = self._results(site, token, f"projects/{project_id}/intake-issues/?per_page=100", deadline, pages=1)
            except PlaneError as error:
                if error.status not in (400, 403, 404):
                    raise
                proposals = []
            for proposal in proposals[:MAX_INDEX_INTAKE]:
                detail = proposal.get("issue_detail") if isinstance(proposal.get("issue_detail"), dict) else {}
                work_id = detail.get("id") if isinstance(detail.get("id"), str) else proposal.get("issue")
                status = PLANE_INTAKE.get(proposal.get("status")) if isinstance(proposal.get("status"), int) else None
                if not (isinstance(work_id, str) and _UUID_RE.fullmatch(work_id)) or status is None:
                    continue
                sequence = detail.get("sequence_id") if isinstance(detail.get("sequence_id"), int) and not isinstance(detail.get("sequence_id"), bool) else 0
                ref = f"{identifier}-{sequence}" if sequence else None
                entry["intake"].append({"item": work_id, "ref": ref, "url": url(ref), "title": name(detail.get("name"), MAX_INDEX_TITLE_CHARS),
                                        "status": status, "by": self._who(members, proposal.get("created_by")),
                                        "created_at": proposal.get("created_at") if isinstance(proposal.get("created_at"), str)
                                        and len(proposal["created_at"]) <= 40 else None})
        return {"schema": 1, "kind": "plane", "workspace": site.workspace, "web": site.web, "projects": out}


# ----------------------------------------------------------------------- media

@dataclass(frozen=True)
class MediaBusiness:
    purposes: tuple
    voices: dict  # name -> the voice service's id
    paint: bool = False  # may ask the painter for pictures


@dataclass(frozen=True)
class Painter:
    """The lab's ComfyUI and the model files of the one graph the broker sends."""
    url: str
    unet: str
    clip: str
    vae: str
    lora: str = ""  # an 8-step LoRA: quick takes at cfg 1


@dataclass(frozen=True)
class MediaConfig:
    voice_url: str
    endpoint: str
    bucket: str
    region: str
    media_url: str
    grant_seconds: int
    businesses: dict  # name -> MediaBusiness
    painter: Painter | None = None


def parse_media_config(text: str, businesses) -> MediaConfig:
    """The media configuration (BROKER_MEDIA_CONFIG). Strict: unknown keys,
    a business the main configuration does not have, a voice that is not a
    name, an id that is not the voice service's form, are all errors."""
    if len(text.encode("utf-8")) > MAX_MEDIA_CONFIG_BYTES:
        raise ConfigError("the media configuration is too large")
    try:
        data = _json_object(text.encode("utf-8"))
    except ValueError as error:
        raise ConfigError(f"the media configuration is not JSON: {error}") from None
    _only(data, ("voice_url", "storage", "media_url", "grant_seconds", "businesses", "painter"), "media")
    storage = data.get("storage")
    if not isinstance(storage, dict):
        raise ConfigError("`media.storage` is an object")
    _only(storage, ("endpoint", "bucket", "region"), "media.storage")
    voice_url = _shaped(data.get("voice_url"), _MEDIA_URL_RE, "`media.voice_url`")
    endpoint = _shaped(storage.get("endpoint"), _MEDIA_URL_RE, "`media.storage.endpoint`")
    bucket = _shaped(storage.get("bucket"), _MEDIA_BUCKET_RE, "`media.storage.bucket`")
    region = _shaped(storage.get("region", "us-east-1"), _MEDIA_REGION_RE, "`media.storage.region`")
    media_url = _shaped(data.get("media_url"), _MEDIA_URL_RE, "`media.media_url`")
    seconds = data.get("grant_seconds", 14400)
    if not isinstance(seconds, int) or isinstance(seconds, bool) or not 60 <= seconds <= 86400:
        raise ConfigError("`media.grant_seconds` is a whole number from 60 to 86400")
    painter = None
    if data.get("painter") is not None:
        found = data["painter"]
        if not isinstance(found, dict):
            raise ConfigError("`media.painter` is an object")
        _only(found, ("url", "unet", "clip", "vae", "lora"), "media.painter")
        painter = Painter(_shaped(found.get("url"), _MEDIA_URL_RE, "`media.painter.url`").rstrip("/"),
                          *(_shaped(found.get(k), _PAINT_MODEL_RE, f"`media.painter.{k}`") for k in ("unet", "clip", "vae")),
                          _shaped(found["lora"], _PAINT_MODEL_RE, "`media.painter.lora`") if found.get("lora") else "")
    entries = data.get("businesses")
    if not isinstance(entries, dict) or not entries:
        raise ConfigError("`media.businesses` names at least one business")
    out = {}
    for name, entry in entries.items():
        if name not in businesses:
            raise ConfigError(f"`media.businesses.{name}` is not a business of the main configuration")
        if not isinstance(entry, dict):
            raise ConfigError(f"`media.businesses.{name}` is an object")
        _only(entry, ("purposes", "voices", "paint"), f"media.businesses.{name}")
        paint = entry.get("paint", False)
        if not isinstance(paint, bool):
            raise ConfigError(f"`media.businesses.{name}.paint` is true or false")
        if paint and painter is None:
            raise ConfigError(f"`media.businesses.{name}.paint` needs `media.painter`")
        purposes, voices = entry.get("purposes"), entry.get("voices")
        if not isinstance(purposes, list) or not 1 <= len(purposes) <= 10 or len(set(map(str, purposes))) != len(purposes):
            raise ConfigError(f"`media.businesses.{name}.purposes` is a list of 1 to 10 different purposes")
        for purpose in purposes:
            _shaped(purpose, _PURPOSE_RE, f"a purpose in `media.businesses.{name}`")
        if not isinstance(voices, dict) or not 1 <= len(voices) <= MAX_MEDIA_VOICES:
            raise ConfigError(f"`media.businesses.{name}.voices` maps 1 to {MAX_MEDIA_VOICES} voice names to voice ids")
        for voice, ident in voices.items():
            _shaped(voice, _MEDIA_VOICE_RE, f"a voice name in `media.businesses.{name}`")
            _shaped(ident, _MEDIA_VOICE_ID_RE, f"the voice id of `{voice}` in `media.businesses.{name}`")
        out[name] = MediaBusiness(tuple(purposes), dict(voices), paint)
    return MediaConfig(voice_url.rstrip("/"), endpoint.rstrip("/"), bucket, region, media_url.rstrip("/"), seconds, out, painter)


def paint_graph(painter: Painter, prompt: str, size: tuple, seed: int, prefix: str) -> dict:
    """The one ComfyUI graph the broker sends (API format): Qwen-Image's
    text-to-image on the lab's own files, the words and seed the only
    things a ghost chooses. With the 8-step LoRA: 8 steps at cfg 1."""
    model = ["1", 0]
    graph = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": painter.unet, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": painter.clip, "type": "qwen_image", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": painter.vae}},
    }
    if painter.lora:
        graph["4"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": model, "lora_name": painter.lora, "strength_model": 1.0}}
        model = ["4", 0]
    steps, cfg = (8, 1.0) if painter.lora else (24, 2.5)
    graph.update({
        "5": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": model, "shift": 3.1}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": PAINT_NEGATIVE}},
        "8": {"class_type": "EmptySD3LatentImage", "inputs": {"width": size[0], "height": size[1], "batch_size": 1}},
        "9": {"class_type": "KSampler", "inputs": {"model": ["5", 0], "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["8", 0], "seed": seed,
                                                    "steps": steps, "cfg": cfg, "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}},
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["3", 0]}},
        PAINT_SAVE_NODE: {"class_type": "SaveImage", "inputs": {"images": ["10", 0], "filename_prefix": prefix}},
    })
    return graph


@dataclass
class MediaGrant:
    """What one grant is for, and what it has stored so far. Kept under the
    grant's hash; the grant itself is not kept."""
    business: str
    run_id: str
    run_attempt: str
    expires_at: float
    objects: dict = field(default_factory=dict)  # name -> bytes
    # May read back what this business stored before (VECTOR's desk only).
    reads: bool = False
    paints: dict = field(default_factory=dict)  # the painter's job id -> when it was queued

    @property
    def prefix(self) -> str:
        return f"{self.business}/{self.run_id}-{self.run_attempt}/"


class MediaGrants:
    """The live grants, in memory and, with the state file (state.py), across
    a restart. A grant that is not here is refused (403), as for tickets."""

    def __init__(self, max_entries: int = MAX_MEDIA_GRANTS):
        self._lock = threading.Lock()
        self._grants: dict = {}
        self._max = max_entries

    def issue(self, business: str, run_id: str, run_attempt: str, expires_at: float, now: float, reads: bool = False) -> str | None:
        with self._lock:
            self._grants = {k: g for k, g in self._grants.items() if g.expires_at > now}
            if len(self._grants) >= self._max:
                return None
            value = secrets.token_urlsafe(32)
            self._grants[_ticket_hash(value)] = MediaGrant(business, run_id, run_attempt, expires_at, reads=reads)
            return value

    def find(self, value: str, now: float) -> MediaGrant | None:
        with self._lock:
            grant = self._grants.get(_ticket_hash(value))
            if grant is None or grant.expires_at <= now:
                return None
            return grant

    def snapshot(self, now: float) -> dict:
        """Each live grant's hash, run, expiry and what it stored (names and
        sizes, for its limits); never a grant (state.py)."""
        with self._lock:
            return {key: {"business": g.business, "run_id": g.run_id, "run_attempt": g.run_attempt, "expires_at": g.expires_at, "objects": dict(g.objects),
                          "reads": g.reads, "paints": dict(g.paints)}
                    for key, g in self._grants.items() if g.expires_at > now}

    def restore(self, data: dict, now: float) -> int:
        grants = {}
        for key, g in data.items():
            if _state_number(g["expires_at"]) <= now:
                continue
            objects = {_state_text(name, 300): int(_state_number(size)) for name, size in (g.get("objects") or {}).items()}
            paints = {job: _state_number(at) for job, at in (g.get("paints") or {}).items() if isinstance(job, str) and _PAINT_JOB_RE.fullmatch(job)}
            grants[_state_hex64(key)] = MediaGrant(_state_text(g["business"], 60), _state_text(g["run_id"], 40), _state_text(g["run_attempt"], 10), _state_number(g["expires_at"]), objects,
                                                   g.get("reads") is True, dict(list(paints.items())[:MAX_MEDIA_PAINTS]))
        with self._lock:
            self._grants.update(grants)
        return len(grants)

    def room_to_paint(self, grant: MediaGrant) -> bool:
        with self._lock:
            return len(grant.paints) < MAX_MEDIA_PAINTS

    def add_paint(self, grant: MediaGrant, job: str, now: float) -> None:
        with self._lock:
            grant.paints = {**grant.paints, job: now}

    def reserve(self, grant: MediaGrant, name: str, size: int) -> str | None:
        """Room for one more file, or why not. A name stored again replaces
        the earlier file and counts once."""
        with self._lock:
            objects = dict(grant.objects)
            objects[name] = size
            if len(objects) > MAX_MEDIA_OBJECTS:
                return "too_many_objects"
            if sum(objects.values()) > MAX_MEDIA_GRANT_BYTES:
                return "too_many_bytes"
            grant.objects = objects
            return None


class _MediaNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _media_send(method: str, url: str, headers: dict, body: bytes | None, timeout: float, max_bytes: int) -> tuple:
    """(status, headers with lower-case names, body) of one call to a lab
    service. No proxy, no redirect. Raises OSError when there was no answer,
    ValueError when the answer is larger than `max_bytes`."""
    opener = urllib.request.build_opener(_MediaNoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        raw = response.read(max_bytes + 1)
        head = {k.lower(): v for k, v in (response.headers or {}).items()}
        status = response.status if hasattr(response, "status") else response.code
    if len(raw) > max_bytes:
        raise ValueError("answer too large")
    return status, head, raw


def sigv4_headers(method: str, url: str, region: str, access_key: str, secret_key: str, payload_sha256: str, when: datetime,
                  extra: dict | None = None) -> dict:
    """The headers of an S3 request signed with AWS Signature Version 4
    (path-style URL, no query string), for the object storage."""
    parts = urllib.parse.urlsplit(url)
    amz_date = when.strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    headers = {"host": parts.netloc, "x-amz-content-sha256": payload_sha256, "x-amz-date": amz_date}
    headers.update({k.lower(): v for k, v in (extra or {}).items()})
    names = sorted(headers)
    canonical = "\n".join([method, parts.path or "/", "", "".join(f"{n}:{' '.join(str(headers[n]).split())}\n" for n in names), ";".join(names),
                           payload_sha256])
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    key = ("AWS4" + secret_key).encode("utf-8")
    for part in (day, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode("utf-8"), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={';'.join(names)}, Signature={signature}"
    return headers


def wav_bytes(pcm: bytes, rate: int) -> bytes:
    """Mono 16-bit PCM in a WAV header."""
    pcm = pcm[: len(pcm) // 2 * 2]
    header = b"RIFF" + (36 + len(pcm)).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little") + (1).to_bytes(2, "little")
    header += (1).to_bytes(2, "little") + rate.to_bytes(4, "little") + (rate * 2).to_bytes(4, "little") + (2).to_bytes(2, "little")
    header += (16).to_bytes(2, "little") + b"data" + len(pcm).to_bytes(4, "little")
    return header + pcm


@dataclass
class MediaDesk:
    """The broker's media side: the configuration, the live grants, and the
    calls to the voice service and the object storage."""
    config: MediaConfig | None = None
    keys_dir: str = ""
    grants: MediaGrants = field(default_factory=MediaGrants)
    send: object = _media_send
    clock: object = time.time

    def purposes(self, business: str) -> tuple:
        if self.config is None or business not in self.config.businesses:
            return ()
        return self.config.businesses[business].purposes

    def grant_for(self, ticket: "Ticket", now: float) -> dict | None:
        """A grant for this ticket's run, when its purpose has media."""
        if ticket.purpose not in self.purposes(ticket.business):
            return None
        expires_at = now + self.config.grant_seconds
        value = self.grants.issue(ticket.business, ticket.run_id, ticket.run_attempt, expires_at, now, reads=ticket.purpose == DESK_PURPOSE)
        if value is None:
            return None
        return {"grant": value, "url": self.config.media_url, "expires_at": int(expires_at)}

    def keys(self, business: str) -> tuple | None:
        values = []
        for name in MEDIA_KEY_FILES:
            try:
                with open(os.path.join(self.keys_dir, business, name), "rb") as handle:
                    value = handle.read(1024).decode("ascii").strip()
            except (OSError, UnicodeDecodeError):
                return None
            if not _MEDIA_KEY_RE.fullmatch(value):
                return None
            values.append(value)
        return tuple(values)

    def storage_off(self, business: str) -> str:
        """'' when the business's company storage can take a file now, else
        why not, in plain words. Checked at call time, never at start: a
        business with storage off still starts and is told so per act."""
        if self.config is None or business not in self.config.businesses or self.keys(business) is None:
            return "company storage is off for this business"
        return ""

    def store_object(self, business: str, key: str, body: bytes, now: float | None = None) -> str:
        """One file into the business's company storage at `key` (which must
        start with `<business>/`), with the business's own writer key: '' when
        stored, else a reason word. For a carried clip (acts.py, `via: carry`
        to `store`); never logs the file."""
        if self.config is None or business not in self.config.businesses:
            return "no_storage"
        if not key.startswith(f"{business}/") or "." not in key or key.rsplit(".", 1)[-1] not in MEDIA_TYPES:
            return "bad_key"
        if not body or len(body) > MAX_MEDIA_OBJECT_BYTES:
            return "bad_size"
        keys = self.keys(business)
        if keys is None:
            return "no_storage_key"
        kind = MEDIA_TYPES[key.rsplit(".", 1)[-1]]
        url = f"{self.config.endpoint}/{self.config.bucket}/{urllib.parse.quote(key, safe='/-_.~')}"
        digest = hashlib.sha256(body).hexdigest()
        signed = sigv4_headers("PUT", url, self.config.region, keys[0], keys[1], digest, datetime.fromtimestamp(now or self.clock(), timezone.utc),
                               {"content-type": kind, "content-length": str(len(body))})
        signed.pop("host")
        try:
            status, _head, _raw = self.send("PUT", url, signed, body, MEDIA_CALL_SECONDS, 65536)
        except (OSError, ValueError):
            return "storage_unreachable"
        return "" if status == 200 else f"storage_{status}"


@dataclass
class MediaPort:
    """What the fifth listener serves: the media grant's routes, and
    nothing else. Every request needs `Authorization: Bearer <grant>`; 403
    with one fixed body for anything about the grant, why in the log."""
    desk: MediaDesk
    clock: object = time.time
    log: object = None

    def __post_init__(self):
        if self.log is None:
            self.log = log_line

    def body_limit(self, method: str, target: str) -> int:
        if method == "PUT" and target.startswith("/v1/media/objects/"):
            return MAX_MEDIA_OBJECT_BYTES
        if (method, target) == ("POST", "/v1/media/stt"):
            return MAX_MEDIA_STT_BYTES
        if (method, target) == ("POST", "/v1/media/tts"):
            return MAX_MEDIA_TTS_BYTES
        return MAX_BODY_BYTES

    def _audit(self, now: float, remote: str, route: str, decision: str, reason: str, grant: MediaGrant | None = None, **more) -> None:
        line = {"time": _utc(now), "event": "media", "route": route, "decision": decision, "reason": reason, "remote": remote, **more}
        if grant is not None:
            line.update(business=grant.business, run_id=grant.run_id, run_attempt=grant.run_attempt)
        self.log(**line)

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        now = self.clock()
        path = target.split("?", 1)[0]
        routes = {"/v1/media/grant": "GET", "/v1/media/tts": "POST", "/v1/media/stt": "POST"}
        if path in routes:
            route = path.rsplit("/", 1)[1]
            if method != routes[path]:
                return NOT_ALLOWED
        elif path.startswith("/v1/media/objects/"):
            route = "objects"
            if method not in ("PUT", "GET"):
                return NOT_ALLOWED
        elif path.startswith("/v1/media/library/"):
            route = "library"
            if method != "GET":
                return NOT_ALLOWED
        elif path == "/v1/media/image" or path.startswith("/v1/media/image/"):
            route = "image"
            if method != ("POST" if path == "/v1/media/image" else "GET"):
                return NOT_ALLOWED
        else:
            return NOT_FOUND
        match = _BEARER_TICKET_RE.fullmatch(headers.get("authorization") or "")
        if match is None:
            self._audit(now, remote, route, "refused", "no_grant")
            return FORBIDDEN
        if self.desk.config is None:
            self._audit(now, remote, route, "refused", "media_off")
            return FORBIDDEN
        grant = self.desk.grants.find(match.group(1), now)
        if grant is None:
            self._audit(now, remote, route, "refused", "unknown_or_expired_grant")
            return FORBIDDEN
        if route == "grant":
            business = self.desk.config.businesses[grant.business]
            self._audit(now, remote, route, "answered", "ok", grant)
            return 200, {"schema": 1, "business": grant.business, "bucket": self.desk.config.bucket, "prefix": grant.prefix,
                         "voices": sorted(business.voices), "expires_at": int(grant.expires_at), "objects": len(grant.objects),
                         "bytes": sum(grant.objects.values()), "max_object_bytes": MAX_MEDIA_OBJECT_BYTES, "max_objects": MAX_MEDIA_OBJECTS,
                         "paint": self.desk.config.painter is not None and business.paint, "paint_sizes": sorted(PAINT_SIZES), "paints": len(grant.paints),
                         "max_paints": MAX_MEDIA_PAINTS}
        if route == "tts":
            return self.tts(grant, body, remote, now)
        if route == "stt":
            return self.stt(grant, headers, body, remote, now)
        if route == "image":
            return self.paint(grant, body, remote, now) if method == "POST" else self.painted(grant, path[len("/v1/media/image/"):], remote, now)
        if route == "library":
            return self.get_library(grant, urllib.parse.unquote(path[len("/v1/media/library/"):]), remote, now)
        if method == "GET":
            return self.get_object(grant, urllib.parse.unquote(path[len("/v1/media/objects/"):]), remote, now)
        return self.put_object(grant, urllib.parse.unquote(path[len("/v1/media/objects/"):]), headers, body, remote, now)

    def tts(self, grant: MediaGrant, body: bytes, remote: str, now: float) -> tuple:
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        voices = self.desk.config.businesses[grant.business].voices
        if not isinstance(data, dict) or set(data) != {"text", "voice"} or not isinstance(data["text"], str) or not isinstance(data["voice"], str):
            self._audit(now, remote, "tts", "refused", "bad_request", grant)
            return 400, {"error": "a JSON object with `text` and `voice`, and nothing else"}
        text = " ".join(data["text"].split())
        if not text or len(text) > MAX_MEDIA_TEXT_CHARS or not _unicode(text) or _CONTROL_RE.search(text):
            self._audit(now, remote, "tts", "refused", "bad_text", grant)
            return 400, {"error": f"text of 1 to {MAX_MEDIA_TEXT_CHARS} characters"}
        if data["voice"] not in voices:
            self._audit(now, remote, "tts", "refused", "unknown_voice", grant)
            return 400, {"error": "unknown voice", "voices": sorted(voices)}
        payload = json.dumps({"text": text, "voice": voices[data["voice"]], "language": "English"}).encode("utf-8")
        try:
            status, head, raw = self.desk.send("POST", self.desk.config.voice_url + "/v1/tts/stream", {"Content-Type": "application/json"}, payload,
                                               MEDIA_CALL_SECONDS, MAX_MEDIA_PCM_BYTES)
        except (OSError, ValueError) as error:
            self._audit(now, remote, "tts", "unavailable", type(error).__name__, grant)
            return 502, {"error": "the voice service did not answer"}
        rate = head.get("x-sample-rate", "")
        if status != 200 or not re.fullmatch(r"[0-9]{4,5}", rate) or not 8000 <= int(rate) <= 48000 or not raw:
            self._audit(now, remote, "tts", "unavailable", f"voice_{status}", grant)
            return (503 if status == 503 else 502), {"error": "the voice service did not speak"}
        self._audit(now, remote, "tts", "spoken", "ok", grant, voice=data["voice"], chars=len(text), bytes=len(raw))
        return 200, wav_bytes(raw, int(rate)), {"Content-Type": "audio/wav"}

    def stt(self, grant: MediaGrant, headers: dict, body: bytes, remote: str, now: float) -> tuple:
        if not (headers.get("content-type") or "").startswith("audio/wav") or len(body) < 44 or body[:4] != b"RIFF" or body[8:12] != b"WAVE":
            self._audit(now, remote, "stt", "refused", "not_wav", grant)
            return 400, {"error": "a WAV body (audio/wav)"}
        try:
            status, _head, raw = self.desk.send("POST", self.desk.config.voice_url + "/v1/stt?language=en", {"Content-Type": "audio/wav"}, body,
                                                MEDIA_CALL_SECONDS, 262144)
            data = _json_object(raw) if status == 200 else {}
        except (OSError, ValueError) as error:
            self._audit(now, remote, "stt", "unavailable", type(error).__name__, grant)
            return 502, {"error": "speech to text did not answer"}
        text, seconds = data.get("text"), data.get("seconds")
        if status != 200 or not isinstance(text, str) or not _number(seconds):
            self._audit(now, remote, "stt", "unavailable", f"voice_{status}", grant)
            return 502, {"error": "speech to text did not answer"}
        self._audit(now, remote, "stt", "heard", "ok", grant, bytes=len(body))
        return 200, {"text": text[:MAX_MEDIA_TRANSCRIPT_CHARS], "seconds": seconds}

    def paint(self, grant: MediaGrant, body: bytes, remote: str, now: float) -> tuple:
        """Queues one picture on the painter: the broker's own graph with the
        ghost's words, size and seed. Answers 202 with the job."""
        painter = self.desk.config.painter
        if painter is None or not self.desk.config.businesses[grant.business].paint:
            self._audit(now, remote, "image", "refused", "paint_off", grant)
            return 403, {"error": "pictures are not set up for this business"}
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        if not isinstance(data, dict) or "prompt" not in data or set(data) - {"prompt", "size", "seed"} or not isinstance(data["prompt"], str):
            self._audit(now, remote, "image", "refused", "bad_request", grant)
            return 400, {"error": "a JSON object with `prompt`, and `size` and `seed` if wanted, and nothing else"}
        prompt = " ".join(data["prompt"].split())
        if not prompt or len(prompt) > MAX_MEDIA_PROMPT_CHARS or not _unicode(prompt) or _CONTROL_RE.search(prompt):
            self._audit(now, remote, "image", "refused", "bad_prompt", grant)
            return 400, {"error": f"a prompt of 1 to {MAX_MEDIA_PROMPT_CHARS} characters"}
        size = data.get("size", "square")
        if size not in PAINT_SIZES:
            self._audit(now, remote, "image", "refused", "bad_size", grant)
            return 400, {"error": "unknown size", "sizes": sorted(PAINT_SIZES)}
        seed = data.get("seed")
        if seed is None:
            seed = secrets.randbelow(1 << 32)
        elif not isinstance(seed, int) or isinstance(seed, bool) or not 0 <= seed < 1 << 32:
            self._audit(now, remote, "image", "refused", "bad_seed", grant)
            return 400, {"error": "a seed is a whole number from 0 to 4294967295"}
        if not self.desk.grants.room_to_paint(grant):
            self._audit(now, remote, "image", "refused", "too_many_paints", grant)
            return 429, {"error": f"this run may ask for {MAX_MEDIA_PAINTS} pictures at most"}
        graph = paint_graph(painter, prompt, PAINT_SIZES[size], seed, f"agents/{grant.business}/{grant.run_id}-{grant.run_attempt}")
        payload = json.dumps({"prompt": graph, "client_id": f"agent-broker-{grant.business}"}).encode("utf-8")
        try:
            status, _head, raw = self.desk.send("POST", painter.url + "/prompt", {"Content-Type": "application/json"}, payload, PAINT_CALL_SECONDS,
                                                MAX_PAINTER_ANSWER_BYTES)
            answer = _json_object(raw) if status == 200 else {}
        except (OSError, ValueError) as error:
            self._audit(now, remote, "image", "unavailable", type(error).__name__, grant)
            return 502, {"error": "the painter did not answer"}
        job = answer.get("prompt_id") if isinstance(answer, dict) else None
        if status != 200 or not isinstance(job, str) or not _PAINT_JOB_RE.fullmatch(job) or answer.get("node_errors"):
            self._audit(now, remote, "image", "unavailable", f"painter_{status}", grant)
            return 502, {"error": "the painter did not take the picture"}
        self.desk.grants.add_paint(grant, job, now)
        self._audit(now, remote, "image", "queued", "ok", grant, job=job, size=size, seed=seed, chars=len(prompt))
        return 202, {"job": job, "size": size, "seed": seed}

    def painted(self, grant: MediaGrant, job: str, remote: str, now: float) -> tuple:
        """One of this grant's own pictures: 202 while it is made, then the
        PNG, read from the painter's output for this run only."""
        painter = self.desk.config.painter
        if painter is None or not _PAINT_JOB_RE.fullmatch(job) or job not in grant.paints:
            self._audit(now, remote, "image", "refused", "not_this_runs_job", grant)
            return NOT_FOUND
        try:
            status, _head, raw = self.desk.send("GET", f"{painter.url}/history/{job}", {}, None, PAINT_CALL_SECONDS, MAX_PAINTER_ANSWER_BYTES)
            history = _json_object(raw) if status == 200 else None
        except (OSError, ValueError) as error:
            self._audit(now, remote, "image", "unavailable", type(error).__name__, grant)
            return 502, {"error": "the painter did not answer"}
        if not isinstance(history, dict):
            self._audit(now, remote, "image", "unavailable", f"painter_{status}", grant)
            return 502, {"error": "the painter did not answer"}
        entry = history.get(job)
        if not isinstance(entry, dict):
            return 202, {"job": job, "state": "waiting"}
        state = entry.get("status") if isinstance(entry.get("status"), dict) else {}
        if state.get("status_str") == "error":
            self._audit(now, remote, "image", "unavailable", "painter_failed", grant, job=job)
            return 502, {"error": "the painter could not make this picture"}
        outputs = entry.get("outputs") if isinstance(entry.get("outputs"), dict) else {}
        images = (outputs.get(PAINT_SAVE_NODE) or {}).get("images") if isinstance(outputs.get(PAINT_SAVE_NODE), dict) else None
        if not images:
            return 202, {"job": job, "state": "making" if not state.get("completed") else "waiting"}
        image = images[0] if isinstance(images, list) and isinstance(images[0], dict) else {}
        name, folder = image.get("filename"), image.get("subfolder")
        if (image.get("type") != "output" or folder != f"agents/{grant.business}" or not isinstance(name, str) or not _PAINT_FILE_RE.fullmatch(name)
                or not name.startswith(f"{grant.run_id}-{grant.run_attempt}_")):
            self._audit(now, remote, "image", "unavailable", "unexpected_output", grant, job=job)
            return 502, {"error": "the painter's answer was not this run's picture"}
        query = urllib.parse.urlencode({"filename": name, "subfolder": folder, "type": "output"})
        try:
            status, _head, raw = self.desk.send("GET", f"{painter.url}/view?{query}", {}, None, PAINT_CALL_SECONDS, MAX_MEDIA_PAINT_BYTES)
        except (OSError, ValueError) as error:
            self._audit(now, remote, "image", "unavailable", type(error).__name__, grant)
            return 502, {"error": "the painter did not answer"}
        if status != 200 or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            self._audit(now, remote, "image", "unavailable", f"painter_view_{status}", grant, job=job)
            return 502, {"error": "the painter did not hand over the picture"}
        self._audit(now, remote, "image", "painted", "ok", grant, job=job, bytes=len(raw))
        return 200, raw, {"Content-Type": "image/png", "X-Content-Type-Options": "nosniff"}

    def get_object(self, grant: MediaGrant, key: str, remote: str, now: float) -> tuple:
        """One file this business stored earlier, read back for VECTOR's desk
        (a grant with `reads`): the whole storage key, under the grant's own
        business, of the shape the media port writes. Read with the
        business's own key, whose storage policy allows its prefix only."""
        if not grant.reads:
            self._audit(now, remote, "objects", "refused", "reads_not_granted", grant)
            return FORBIDDEN
        parts = key.split("/")
        if (len(parts) != 3 or parts[0] != grant.business or not re.fullmatch(r"[0-9]{1,15}-[0-9]{1,3}", parts[1])
                or not _MEDIA_NAME_RE.fullmatch(parts[2]) or parts[2].rsplit(".", 1)[-1] not in MEDIA_TYPES or "." not in parts[2]):
            self._audit(now, remote, "objects", "refused", "bad_key", grant)
            return 400, {"error": "a storage key of this business: <business>/<run>-<attempt>/<name>"}
        keys = self.desk.keys(grant.business)
        if keys is None:
            self._audit(now, remote, "objects", "unavailable", "no_storage_key", grant)
            return 503, {"error": "company storage is not set up for this business"}
        config = self.desk.config
        url = f"{config.endpoint}/{config.bucket}/{urllib.parse.quote(key, safe='/-_.~')}"
        empty = hashlib.sha256(b"").hexdigest()
        signed = sigv4_headers("GET", url, config.region, keys[0], keys[1], empty, datetime.fromtimestamp(now, timezone.utc), {})
        signed.pop("host")
        try:
            status, _head, raw = self.desk.send("GET", url, signed, None, MEDIA_CALL_SECONDS, MAX_MEDIA_OBJECT_BYTES)
        except (OSError, ValueError) as error:
            self._audit(now, remote, "objects", "unavailable", type(error).__name__, grant)
            return 502, {"error": "company storage did not answer"}
        if status == 404:
            self._audit(now, remote, "objects", "refused", "not_found", grant)
            return NOT_FOUND
        if status != 200:
            self._audit(now, remote, "objects", "unavailable", f"storage_{status}", grant)
            return 502, {"error": "company storage refused the read"}
        self._audit(now, remote, "objects", "read", "ok", grant, key=key, bytes=len(raw))
        return 200, raw, {"Content-Type": "application/octet-stream", "X-Content-Type-Options": "nosniff"}

    def get_library(self, grant: MediaGrant, path: str, remote: str, now: float) -> tuple:
        """One image of the company's own from the asset library (`bromigos-assets`, `<business>/<path>`; infrastructure
        docs/storage.md), for VECTOR's desk (a grant with `reads`): its marks and logos, to set the company's icon
        (the related change). Images only (PNG, WebP, JPEG), at most LIBRARY_MAX_BYTES, under the grant's own business, read with
        the business's own key, whose storage policy allows `get` under that prefix and nothing else."""
        if not grant.reads:
            self._audit(now, remote, "library", "refused", "reads_not_granted", grant)
            return FORBIDDEN
        index = path == "index.jsonl"   # what the library holds (path, kind, size, tags): how the desk finds the company's marks
        if not index and (not _LIBRARY_PATH_RE.fullmatch(path) or ".." in path.split("/") or path.rsplit(".", 1)[-1].lower() not in LIBRARY_TYPES):
            self._audit(now, remote, "library", "refused", "bad_path", grant)
            return 400, {"error": "a path in the company's own library, to a PNG, WebP or JPEG (<source>/<path>.png), or index.jsonl"}
        keys = self.desk.keys(grant.business)
        if keys is None:
            self._audit(now, remote, "library", "unavailable", "no_storage_key", grant)
            return 503, {"error": "company storage is not set up for this business"}
        config = self.desk.config
        key = f"{grant.business}/{path}"
        url = f"{config.endpoint}/{LIBRARY_BUCKET}/{urllib.parse.quote(key, safe='/-_.~')}"
        signed = sigv4_headers("GET", url, config.region, keys[0], keys[1], hashlib.sha256(b"").hexdigest(), datetime.fromtimestamp(now, timezone.utc), {})
        signed.pop("host")
        try:
            status, _head, raw = self.desk.send("GET", url, signed, None, MEDIA_CALL_SECONDS, (LIBRARY_INDEX_MAX_BYTES if index else LIBRARY_MAX_BYTES) + 1)
        except (OSError, ValueError) as error:
            self._audit(now, remote, "library", "unavailable", type(error).__name__, grant)
            return 502, {"error": "the asset library did not answer"}
        if status in (403, 404):
            self._audit(now, remote, "library", "refused", "not_found", grant)
            return NOT_FOUND
        if status != 200:
            self._audit(now, remote, "library", "unavailable", f"storage_{status}", grant)
            return 502, {"error": "the asset library refused the read"}
        if index:
            if len(raw) > LIBRARY_INDEX_MAX_BYTES:
                self._audit(now, remote, "library", "refused", "too_big", grant)
                return 422, {"error": "the library's index is too big to read here"}
            self._audit(now, remote, "library", "read", "ok", grant, key=key, bytes=len(raw))
            return 200, raw, {"Content-Type": "application/x-ndjson", "X-Content-Type-Options": "nosniff"}
        kind = LIBRARY_TYPES[path.rsplit(".", 1)[-1].lower()]
        magic_ok = (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP") if kind == "image/webp" else raw.startswith(
            b"\x89PNG\r\n\x1a\n" if kind == "image/png" else b"\xff\xd8\xff")
        if len(raw) > LIBRARY_MAX_BYTES or not magic_ok:
            self._audit(now, remote, "library", "refused", "too_big" if len(raw) > LIBRARY_MAX_BYTES else "not_that_image", grant)
            return 422, {"error": f"not a {kind.split('/')[1].upper()} of at most {LIBRARY_MAX_BYTES // 1024} KiB"}
        self._audit(now, remote, "library", "read", "ok", grant, key=key, bytes=len(raw))
        return 200, raw, {"Content-Type": kind, "X-Content-Type-Options": "nosniff"}

    def put_object(self, grant: MediaGrant, name: str, headers: dict, body: bytes, remote: str, now: float) -> tuple:
        if not _MEDIA_NAME_RE.fullmatch(name) or name.rsplit(".", 1)[-1] not in MEDIA_TYPES or "." not in name:
            self._audit(now, remote, "objects", "refused", "bad_name", grant)
            return 400, {"error": "a name of lower-case letters, digits, dash and underscore with a known extension"}
        kind = MEDIA_TYPES[name.rsplit(".", 1)[-1]]
        if (headers.get("content-type") or "") != kind:
            self._audit(now, remote, "objects", "refused", "wrong_type", grant)
            return 400, {"error": f"Content-Type must be {kind} for this name"}
        if not body:
            self._audit(now, remote, "objects", "refused", "empty", grant)
            return 400, {"error": "an empty file"}
        keys = self.desk.keys(grant.business)
        if keys is None:
            self._audit(now, remote, "objects", "unavailable", "no_storage_key", grant)
            return 503, {"error": "company storage is not set up for this business"}
        refused = self.desk.grants.reserve(grant, name, len(body))
        if refused:
            self._audit(now, remote, "objects", "refused", refused, grant)
            return 413, {"error": f"this run may store {MAX_MEDIA_OBJECTS} files and {MAX_MEDIA_GRANT_BYTES // (1024 * 1024)} MiB at most"}
        config = self.desk.config
        key = grant.prefix + name
        url = f"{config.endpoint}/{config.bucket}/{urllib.parse.quote(key, safe='/-_.~')}"
        digest = hashlib.sha256(body).hexdigest()
        signed = sigv4_headers("PUT", url, config.region, keys[0], keys[1], digest, datetime.fromtimestamp(now, timezone.utc),
                               {"content-type": kind, "content-length": str(len(body))})
        signed.pop("host")
        try:
            status, _head, _raw = self.desk.send("PUT", url, signed, body, MEDIA_CALL_SECONDS, 65536)
        except (OSError, ValueError) as error:
            self._audit(now, remote, "objects", "unavailable", type(error).__name__, grant, name=name)
            return 502, {"error": "company storage did not answer"}
        if status != 200:
            self._audit(now, remote, "objects", "unavailable", f"storage_{status}", grant, name=name)
            return 502, {"error": "company storage refused the file"}
        self._audit(now, remote, "objects", "stored", "ok", grant, name=name, bytes=len(body))
        return 200, {"key": key, "bucket": config.bucket, "bytes": len(body), "sha256": digest}


# ------------------------------------------------------------------ sessions

class SessionsError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _sessions_send(url: str, headers: dict, body: bytes, timeout: float, method: str = "POST") -> tuple:
    """One POST (or GET) to the session store: (status, the answer's bytes). No
    proxy, no redirects: the writer token goes to the configured address and
    nowhere else. Raises SessionsError when there was no HTTP answer, or a
    larger one than MAX_SESSIONS_ANSWER_BYTES."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method=method if method in ("POST", "GET") else "POST", headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read(MAX_SESSIONS_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as error:
        with error:
            status, raw = error.code, error.read(MAX_SESSIONS_ANSWER_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise SessionsError(f"no_answer:{type(error).__name__}") from None
    if len(raw) > MAX_SESSIONS_ANSWER_BYTES:
        raise SessionsError("answer_too_large")
    return status, raw


def parse_sessions_batch(body: bytes) -> int | None:
    """How many events this body carries, or None if it is not a batch the
    store takes: one strict JSON object, exactly `schema` 1 and `events`, a
    list of 1 to MAX_SESSIONS_EVENTS objects, nested at most
    MAX_SESSIONS_DEPTH deep. The events themselves are the store's to
    check, against the writer's profile and the business."""
    if _nests_deeper(body, MAX_SESSIONS_DEPTH):
        return None
    try:
        data = _json_object(body)
    except ValueError:
        return None
    events, schema = data.get("events"), data.get("schema")
    if set(data) != {"schema", "events"} or isinstance(schema, bool) or schema != 1 or not isinstance(events, list):
        return None
    if not 1 <= len(events) <= MAX_SESSIONS_EVENTS or not all(isinstance(event, dict) for event in events) or not _unicode(data):
        return None
    return len(events)


_FEEDBACK_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def feedback_answer_problem(document, days: int, words: bool) -> str | None:
    """Is the store's answer to /v1/schedule/feedback the shape asked for?
    None when it is, else a short reason. Exactly the keys documented, the
    window asked, counts that are counts, at most the documented sizes, and
    the owners' words only when they were asked for."""
    def count(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2 ** 31

    def text(value, most: int, empty: bool = False) -> bool:
        return value is None if empty and value is None else (isinstance(value, str) and 0 < len(value) <= most)

    if not isinstance(document, dict) or set(document) != {"schema", "from", "to", "days", "comments", "totals", "targets", "more"}:
        return "keys"
    if document["schema"] != 1 or document["days"] != days or document["comments"] is not words or not isinstance(document["more"], bool):
        return "window"
    if not all(isinstance(document[k], str) and _FEEDBACK_TIME_RE.fullmatch(document[k]) for k in ("from", "to")):
        return "times"
    totals, targets = document["totals"], document["targets"]
    if not isinstance(totals, dict) or set(totals) != {"up", "down", "comments_given"} or not all(count(v) for v in totals.values()):
        return "totals"
    if not isinstance(targets, list) or len(targets) > MAX_FEEDBACK_TARGETS:
        return "targets"
    keys = {"kind", "ref", "up", "down", "comments_given", "last_at", "title", "issue"} | ({"comments"} if words else set())
    said = 0
    for target in targets:
        if not isinstance(target, dict) or set(target) != keys:
            return "comments_not_asked" if isinstance(target, dict) and "comments" in target and not words else "target_keys"
        if (target["kind"] not in ("session", "schedule", "ghost") or not text(target["ref"], 64) or not all(count(target[k]) for k in ("up", "down", "comments_given"))
                or not isinstance(target["last_at"], str) or not _FEEDBACK_TIME_RE.fullmatch(target["last_at"])
                or not (target["title"] is None or text(target["title"], 300)) or not (target["issue"] is None or text(target["issue"], 200))):
            return "target"
        if words:
            given = target["comments"]
            if not isinstance(given, list) or len(given) > MAX_FEEDBACK_TARGET_COMMENTS:
                return "comments"
            for one in given:
                if (not isinstance(one, dict) or set(one) != {"rating", "text", "at"} or one["rating"] not in ("up", "down", None)
                        or not text(one["text"], MAX_FEEDBACK_COMMENT_CHARS) or not isinstance(one["at"], str) or not _FEEDBACK_TIME_RE.fullmatch(one["at"])):
                    return "comment"
            said += len(given)
    if said > MAX_FEEDBACK_COMMENTS:
        return "comments"
    return None


@dataclass
class SessionsRelay:
    """Where the session store's writers' port is, and the broker's writer
    token for it (a file the lab's secret store fills, read on every
    request). No url: there is no relay (404)."""
    url: str = ""
    token_file: str = ""
    send: object = _sessions_send

    def token(self) -> str | None:
        if not self.token_file:
            return None
        try:
            with open(self.token_file, "rb") as handle:
                value = handle.read(1024).decode("ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return value if _LEAD_TOKEN_RE.fullmatch(value) else None


# ------------------------------------------------------------ session grant

def _ghost_store_send(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple:
    """One call to the session store's writers' port for a ghost: (status,
    the answer's bytes). No proxy, no redirects: the ghost writer's token
    goes to the configured address and nowhere else. Raises SessionsError
    when there was no HTTP answer, or a larger one than
    MAX_SESSION_ANSWER_BYTES."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read(MAX_SESSION_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as error:
        with error:
            status, raw = error.code, error.read(MAX_SESSION_ANSWER_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise SessionsError(f"no_answer:{type(error).__name__}") from None
    if len(raw) > MAX_SESSION_ANSWER_BYTES:
        raise SessionsError("answer_too_large")
    return status, raw


@dataclass
class SessionGrant:
    """What one session grant is for, and what it has sent. Kept under the
    grant's hash; the grant itself is not kept. `events` holds, for each key
    the ghost used, the route, a digest of what the ghost sent, and the
    event the broker built for it: a retry with the same body sends that
    same event again (the same times, so the store answers `duplicate`)."""
    business: str
    run_id: str
    run_attempt: str
    anchor: str
    expires_at: float
    # The session's kind in the store: a scheduled job's grant (purpose
    # `schedule`) writes to its schedule's session, every other to a task's.
    kind: str = "fleet_task"
    asks: int = 0
    reports: int = 0
    sends: int = 0
    # key -> (route, digest, event, at): `at` is the moment the event was
    # built (its times come from it). After a restart the event is None:
    # the state file keeps the route, the digest and `at`, never what the
    # ghost wrote, and the retry's own body (the same digest) builds the
    # same event again at `at` (SessionGrants.event_for).
    events: dict = field(default_factory=dict)
    # Acts this run may ask for (docs/tools.md), from its ticket, and how
    # many it asked for (each new key counts, also one refused).
    acts: int = 0
    acts_used: int = 0
    # Transcript lines and bytes this grant sent (docs/sessions.md, "Transcripts").
    transcript_lines: int = 0
    transcript_bytes: int = 0
    # Answers to notes sent to its session (docs/sessions.md, "A note to a running ghost").
    replies: int = 0
    # The ticket's purpose: `desk` lets VECTOR's desk hand the tick a ticket
    # while the call is on (desktickets.py).
    purpose: str = ""
    # The Google accounts this run may use (docs/google.md, "Several
    # accounts"), fixed when its ticket was made; () is the default account.
    google: tuple = ()
    # The writer's model family (`claude`, `gpt`, `lab`) for a writer's run
    # (an `author*` ticket), '' for any other: who may consult, and whom
    # `other_family` asks (consult.py). And how many it asked, with the
    # answers by key (a retry with the same key gets the same answer; the
    # answers are not kept across a restart, the count is).
    family: str = ""
    consults: int = 0
    consulted: dict = field(default_factory=dict)
    # The run's quiet watch (docs/shift-doctor.md, "Silent waits"): how long
    # its engine had printed nothing at its newest report, the step it was on,
    # its phase and when that report came; quiet_seconds 0 when output came
    # again. In memory only: a restart forgets it, and the watch says it
    # again within a minute.
    quiet_seconds: int = 0
    quiet_step: str = ""
    quiet_phase: str = ""
    quiet_at: float = 0.0


# The writer's family by its ticket's purpose (docs/how-it-works.md, "Which model writes").
WRITER_FAMILIES = {"author": "claude", "author-gpt": "gpt", "author-local": "lab"}


class SessionGrants:
    """The live session grants, in memory and, with the state file (state.py),
    across a restart: their counts, and of each event its key, route, the
    digest of the body and when it was built, never the body or the event.
    A grant that is not here is refused (403), as for tickets and media."""

    def __init__(self, max_entries: int = MAX_SESSION_GRANTS):
        self._lock = threading.Lock()
        self._grants: dict = {}
        self._max = max_entries

    def issue(self, business: str, run_id: str, run_attempt: str, anchor: str, expires_at: float, now: float, kind: str = "fleet_task",
              acts: int = 0, purpose: str = "", google: tuple = (), family: str = "") -> str | None:
        with self._lock:
            self._grants = {k: g for k, g in self._grants.items() if g.expires_at > now}
            if len(self._grants) >= self._max:
                return None
            value = secrets.token_urlsafe(32)
            self._grants[_ticket_hash(value)] = SessionGrant(business, run_id, run_attempt, anchor, expires_at, kind, acts=acts, purpose=purpose, google=tuple(google),
                                                             family=family if family in WRITER_FAMILIES.values() else "")
            return value

    def quiet(self, business: str, now: float) -> list:
        """The business's runs whose engine is quiet now: a live grant whose
        watch reported QUIET_LIMIT_SECONDS or more of silence within the
        last QUIET_FRESH_SECONDS (the watch reports every minute while it
        lasts, so a fresh report means the process is still alive)."""
        with self._lock:
            grants = [g for g in self._grants.values() if g.business == business and g.expires_at > now]
        out = []
        for g in grants:
            if g.quiet_seconds >= QUIET_LIMIT_SECONDS and now - g.quiet_at <= QUIET_FRESH_SECONDS:
                out.append({"run": f"{g.run_id}.{g.run_attempt}", "kind": g.kind, "purpose": g.purpose, "phase": g.quiet_phase,
                            "step": g.quiet_step, "quiet_minutes": int(g.quiet_seconds // 60), "reported_at": _utc(g.quiet_at)})
        return sorted(out, key=lambda q: -q["quiet_minutes"])[:20]

    def take_act(self, grant: SessionGrant) -> bool:
        """One of the grant's acts, or False when it has none left."""
        with self._lock:
            if grant.acts_used >= grant.acts:
                return False
            grant.acts_used += 1
            return True

    def find(self, value: str, now: float) -> SessionGrant | None:
        with self._lock:
            grant = self._grants.get(_ticket_hash(value))
            if grant is None or grant.expires_at <= now:
                return None
            return grant

    def snapshot(self, now: float) -> dict:
        """Each live grant's hash, run, anchor, kind, expiry and counts (the
        transcript's lines and bytes and the replies too, so its limits hold
        across a restart); and of each event it sent, the key, the route,
        the SHA-256 of the body and when the event was built. Never a grant,
        a body or an event (state.py): after a restart a retried call with
        the same body builds the same event again."""
        with self._lock:
            return {key: {"business": g.business, "run_id": g.run_id, "run_attempt": g.run_attempt, "anchor": g.anchor, "expires_at": g.expires_at,
                          "kind": g.kind, "asks": g.asks, "reports": g.reports, "sends": g.sends, "acts": g.acts, "acts_used": g.acts_used,
                          "purpose": g.purpose, "google": list(g.google), "transcript_lines": g.transcript_lines,
                          "transcript_bytes": g.transcript_bytes, "replies": g.replies, "family": g.family, "consults": g.consults,
                          "events": {k: [held[0], held[1], held[3]] for k, held in g.events.items()}}
                    for key, g in self._grants.items() if g.expires_at > now}

    def restore(self, data: dict, now: float) -> int:
        grants = {}
        for key, g in data.items():
            if _state_number(g["expires_at"]) <= now:
                continue
            grants[_state_hex64(key)] = SessionGrant(_state_text(g["business"], 60), _state_text(g["run_id"], 40), _state_text(g["run_attempt"], 10), _state_text(g["anchor"]),
                                               _state_number(g["expires_at"]), _state_text(g["kind"], 40), int(_state_number(g["asks"])), int(_state_number(g["reports"])),
                                               int(_state_number(g["sends"])),
                                               acts=max(0, min(MAX_GHOST_ACTS, int(_state_number(g.get("acts", 0))))),
                                               acts_used=int(_state_number(g.get("acts_used", 0))),
                                               purpose="desk" if g.get("purpose") == "desk" else "", google=_state_accounts(g.get("google", [])),
                                               transcript_lines=int(_state_number(g.get("transcript_lines", 0))),
                                               transcript_bytes=int(_state_number(g.get("transcript_bytes", 0))),
                                               replies=int(_state_number(g.get("replies", 0))),
                                               family=g.get("family") if g.get("family") in WRITER_FAMILIES.values() else "",
                                               consults=int(_state_number(g.get("consults", 0))),
                                               events=_state_events(g.get("events") or {}))
        with self._lock:
            self._grants.update(grants)
        return len(grants)

    def event_for(self, grant: SessionGrant, route: str, key: str, digest: str, build, now: float | None = None) -> tuple:
        """(the event to send, None), or (None, why not). The first body for
        a key builds the event (`build(at)`, at `now`) and counts against
        the grant's limit; the same body again gets the same event; another
        body, or the same key on the other route, is a conflict. After a
        restart the event itself is gone (the state file keeps its digest
        and when it was built): the same body builds it again at that same
        moment, so the store sees the same event (`duplicate`), and it
        counts nothing again."""
        with self._lock:
            held = grant.events.get(key)
            if held is not None:
                if held[0] != route or held[1] != digest:
                    return None, "key_used_for_other_content"
                if held[2] is None:
                    grant.events[key] = (route, digest, build(held[3]), held[3])
                return grant.events[key][2], None
            if route == "ask" and grant.asks >= MAX_SESSION_ASKS:
                return None, "ask_limit"
            if route == "report" and grant.reports >= MAX_SESSION_REPORTS:
                return None, "report_limit"
            if route == "send" and grant.sends >= MAX_SESSION_SENDS:
                return None, "send_limit"
            if route == "ticket_text" and any(held[0] == "ticket_text" for held in grant.events.values()):
                return None, "ticket_text_once"
            at = time.time() if now is None else now
            event = build(at)
            grant.events[key] = (route, digest, event, at)
            if route == "ask":
                grant.asks += 1
            elif route == "send":
                grant.sends += 1
            elif route != "ticket_text":
                grant.reports += 1
            return event, None

    def forget(self, grant: SessionGrant, key: str) -> None:
        """The store refused the event: the key is free again, so a corrected
        body can use it. What it counted stays counted."""
        with self._lock:
            grant.events.pop(key, None)


@dataclass
class SessionDesk:
    """The broker's side of the session grant: the configuration, the live
    grants, and the calls to the session store's writers' port as the
    `ghost` writer. `append_url` is the store's append route (the relay's,
    BROKER_SESSIONS_URL); the inbox is on the same port."""
    config: SessionsConfig | None = None
    append_url: str = ""
    grants: SessionGrants = field(default_factory=SessionGrants)
    send: object = _ghost_store_send

    @property
    def inbox_url(self) -> str:
        parts = urllib.parse.urlsplit(self.append_url)
        return f"{parts.scheme}://{parts.netloc}/v1/ghost/inbox"

    @property
    def send_url(self) -> str:
        parts = urllib.parse.urlsplit(self.append_url)
        return f"{parts.scheme}://{parts.netloc}/v1/ghost/send"

    @property
    def transcript_url(self) -> str:
        parts = urllib.parse.urlsplit(self.append_url)
        return f"{parts.scheme}://{parts.netloc}/v1/ghost/transcript"

    def note_url(self, message_id: str, what: str) -> str:
        parts = urllib.parse.urlsplit(self.append_url)
        return f"{parts.scheme}://{parts.netloc}/v1/ghost/notes/{message_id}/{what}"

    def delivered_url(self, message_id: str) -> str:
        parts = urllib.parse.urlsplit(self.append_url)
        return f"{parts.scheme}://{parts.netloc}/v1/ghost/notes/{message_id}/delivered"

    def grant_for(self, ticket: "Ticket", now: float) -> dict | None:
        """A grant for this ticket's run, when its purpose has one, the
        ticket job named the run's session and there is a store to write to."""
        config = self.config
        if config is None or not self.append_url or not ticket.session_anchor:
            return None
        if ticket.purpose not in config.purposes.get(ticket.business, ()):
            return None
        expires_at = now + config.grant_seconds
        kind = "schedule" if ticket.purpose == "schedule" else "fleet_task"
        value = self.grants.issue(ticket.business, ticket.run_id, ticket.run_attempt, ticket.session_anchor, expires_at, now, kind, ticket.acts,
                                  purpose=DESK_PURPOSE if ticket.purpose == DESK_PURPOSE else "", google=ticket.google,
                                  family=WRITER_FAMILIES.get(ticket.purpose, ""))
        if value is None:
            return None
        return {"grant": value, "url": config.url, "expires_at": int(expires_at), "anchor": ticket.session_anchor,
                **({"acts": ticket.acts} if ticket.acts else {})}

    def token(self) -> str | None:
        """The ghost writer's token, read now: a rotated file counts at once."""
        if self.config is None:
            return None
        try:
            with open(self.config.ghost_token_file, "rb") as handle:
                value = handle.read(1024).decode("ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return value if _LEAD_TOKEN_RE.fullmatch(value) else None


def parse_page_views(text: str, businesses) -> dict | None:
    """BROKER_PAGES_VIEW: {"<business>": "https://<its live view>"}, or None
    when it is not that; empty when unset."""
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or not all(name in businesses and isinstance(url, str) and _PLANE_LINK_URL_RE.fullmatch(url.rstrip("/") + "/")
                                             for name, url in data.items()):
        return None
    return {name: url.rstrip("/") for name, url in data.items()}


def _store_reason(raw: bytes, fallback: str) -> str:
    """The store's own word for a refusal, from its error body, or the
    fallback: `{"error": {"code": ...}}`."""
    try:
        error = _json_object(raw).get("error")
    except ValueError:
        return fallback
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and _SESSION_REASON_RE.fullmatch(code) else fallback


@dataclass
class SessionPort:
    """The session grant's six routes, on the media grant's listener.
    Every request needs `Authorization: Bearer <session grant>`; 403 with
    one fixed body for anything about the grant, why in the log. The
    business, the run and the session come from the grant only: nothing a
    shell sends names a tenant or a session."""
    desk: SessionDesk
    clock: object = time.time
    log: object = None
    # The broker's acts (acts.py ActDesk): a grant with acts may ask for its
    # business's listed acts, under its budget (docs/tools.md).
    acts: object = None
    # VECTOR's desk's tickets while the call is on (desktickets.py), and the
    # business's bell, rung so the tick comes now (webhook.py `Wakes`).
    tickets: object = None
    wakes: object = None
    # The desk started and stopped from the app (deskstarter.py): a running
    # desk asks whether to end its call, and says it is ending it.
    starter: object = None
    # What the desk hears while the call is on (callitems.py): written as the
    # store's relay with the broker's own writer token (SessionsRelay), the
    # one writer the store lets write a call's events.
    relay: object = None
    items: object = None
    # The lead's queue (LeadQueue): whether the business's lead is heard, so
    # a ghost's question waits for an answer only when one can come.
    lead: object = None
    # Where the lead tokens are (`<dir>/<business>/lead_token`): a business
    # with none has no lead, so its questions never wait ("" = not known).
    # The business's gateway key for a consult is beside it (GATEWAY_KEY_FILE).
    lead_dir: str = ""
    # The gateway call of a consult, for the tests: post(url, headers, body) -> (status, bytes).
    consult_post: object = None
    # HOOK (channel-work): the faction channel's work posts, `work_posts(business, [post])`, once the
    # store's POST /v1/work-posts and the broker's relay for it are merged; None posts nothing.
    work_posts: object = None

    ROUTES = {"/v1/session/grant": "GET", "/v1/session/report": "POST", "/v1/session/ask": "POST", "/v1/session/inbox": "GET", "/v1/session/tag": "POST",
              "/v1/session/ticket_text": "POST",
              "/v1/session/send": "POST", "/v1/session/notes/{id}/delivered": "POST", "/v1/session/notes/{id}/read": "POST",
              "/v1/session/notes/{id}/reply": "POST", "/v1/session/act": "POST", "/v1/session/orders": "GET",
              "/v1/session/orders/{id}/done": "POST",
              "/v1/session/transcript": "POST",
              "/v1/session/wheel/in": "GET", "/v1/session/wheel/out": "POST", "/v1/session/wheel/state": "POST",
              "/v1/session/ticket": "POST", "/v1/session/tickets": "GET", "/v1/session/call-item": "POST",
              # An owner's stop from the app (deskstarter.py): the desk asks, and says it is ending the call.
              "/v1/session/desk/stop": "GET", "/v1/session/desk/stopping": "POST",
              # Pages (docs/pages.md): the desk makes and reads them in the call.
              "/v1/session/page": "POST", "/v1/session/page/live": "POST", "/v1/session/pages": "POST", "/v1/session/page/link": "POST",
              "/v1/session/page/get": "POST", "/v1/session/page/group": "POST", "/v1/session/page/item": "POST",
              "/v1/session/page/owner": "POST", "/v1/session/page/comment": "POST", "/v1/session/page/comments": "POST",
              "/v1/session/page/shown": "POST", "/v1/session/icon": "POST",
              # Messages in a channel (docs/sessions.md, "Messages in a channel"): a post into a line's
              # channel or General, and the named ghost's answer to a founder's message.
              "/v1/session/post": "POST", "/v1/session/directions/{id}/answer": "POST", "/v1/session/reaction": "POST",
              # A writer's one question to another mind (consult.py).
              "/v1/session/consult": "POST",
              # The run's quiet watch (scripts/agentlib/quietwatch.py): its engine printed nothing for a while.
              "/v1/session/quiet": "POST",
              # Card edges (docs/sessions.md, "Card edges"): a dependency the ghost found, and its card's edges for its brief.
              "/v1/session/edge": "POST", "/v1/session/edges": "POST",
              # The highlights schedule (docs/schedules.md, "The highlights"): the pieces that moved, and its words for them.
              "/v1/session/progress": "POST"}

    def __post_init__(self):
        if self.log is None:
            self.log = log_line
        if self.work_posts is None and self.relay is not None:
            # A consult in the faction channel (channel-work's `consult` work post, docs/sessions.md "Work in the channels").
            self.work_posts = self.consult_work_posts

    def consult_work_posts(self, business: str, posts: list) -> None:
        """A consult (consult.py `work_post`) as a `consult` post in its ticket's
        line channel, written as the ghost on the run's session (`by: session`,
        the store resolves who and which ticket), to the store's `/v1/work-posts`
        as the relay: who asked, whom, the question's and the answer's first
        lines and the files' names. Raises on a store that did not take it."""
        if not self.relay or not getattr(self.relay, "url", ""):
            return
        out = []
        for post in posts:
            to = str(post.get("to") or "")
            whom = consult_mod.LABELS["other_family"] if to.startswith("other family") else consult_mod.LABELS.get(to, to or "another mind")
            files = ", ".join(post.get("files") or [])
            text = (f"Asked {whom} ({post.get('model')}): {post.get('question')}" + (f" ({files})" if files else "")
                    + (f" Answer: {post['answer']}" if post.get("answer") else ""))
            out.append({"key": "consult-" + hashlib.sha256(str(post.get("key")).encode()).hexdigest()[:40], "by": {"kind": "session"},
                        "kind": "consult", "anchor": post.get("anchor"), "text": text[:2000]})
        token = self.relay.token()
        if token is None or not out:
            return
        parts = urllib.parse.urlsplit(self.relay.url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        status, _raw = self.relay.send(f"{parts.scheme}://{parts.netloc}/v1/work-posts", headers,
                                       json.dumps({"schema": 1, "posts": out}, separators=(",", ":"), ensure_ascii=True).encode("ascii"), SESSIONS_SECONDS)
        if status != 200:
            raise SessionsError(f"store_{status}")

    def body_limit(self, method: str, target: str) -> int:
        if method == "POST" and target == "/v1/session/transcript":
            return MAX_TRANSCRIPT_BODY_BYTES
        if method == "POST" and target == "/v1/session/ticket_text":
            return MAX_TICKET_TEXT_BYTES
        if method == "POST" and target == "/v1/session/page":
            return MAX_PAGE_BODY_BYTES
        if method == "POST" and target == "/v1/session/icon":
            return MAX_ICON_BODY_BYTES
        if method == "POST" and target == "/v1/session/progress":
            return MAX_PROGRESS_BODY_BYTES
        if method == "POST" and target in ("/v1/session/wheel/out", "/v1/session/wheel/state"):
            return MAX_WHEEL_BODY_BYTES
        if method == "POST" and target == "/v1/session/act":
            return session_act_limit(getattr(self, "acts", None))
        if method == "POST" and target == "/v1/session/consult":
            return consult_mod.MAX_BODY_BYTES
        return MAX_SESSION_BODY_BYTES if method == "POST" else MAX_BODY_BYTES

    def _audit(self, now: float, remote: str, route: str, decision: str, reason: str, grant: SessionGrant | None = None, **more) -> None:
        """One line per decision: never a grant, a token or what the ghost wrote."""
        line = {"time": _utc(now), "event": "session", "route": route, "decision": decision, "reason": reason, "remote": remote, **more}
        if grant is not None:
            line.update(business=grant.business, run_id=grant.run_id, run_attempt=grant.run_attempt)
        self.log(**line)

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        now = self.clock()
        path, _, query = target.partition("?")
        note = _NOTE_ROUTE_RE.fullmatch(path)
        if note:
            path = f"/v1/session/notes/{{id}}/{note.group(2)}"
        order = _ORDER_ROUTE_RE.fullmatch(path)
        if order:
            path = "/v1/session/orders/{id}/done"
        said = _DIRECTION_ANSWER_RE.fullmatch(path)
        if said:
            path = "/v1/session/directions/{id}/answer"
        if path not in self.ROUTES:
            return NOT_FOUND
        route = "orders_done" if order else ("wheel_" + path.rsplit("/", 1)[1]) if path.startswith("/v1/session/wheel/") else path.rsplit("/", 1)[1]
        if path.startswith("/v1/session/page"):
            route = {"/v1/session/page": "page", "/v1/session/page/live": "page_live", "/v1/session/pages": "pages",
                     "/v1/session/page/link": "page_link", "/v1/session/page/get": "page_get",
                     "/v1/session/page/group": "page_group", "/v1/session/page/item": "page_item", "/v1/session/page/owner": "page_owner",
                     "/v1/session/page/comment": "page_comment", "/v1/session/page/comments": "page_comments",
                     "/v1/session/page/shown": "page_shown"}[path]
        if method != self.ROUTES[path]:
            return NOT_ALLOWED
        match = _BEARER_TICKET_RE.fullmatch(headers.get("authorization") or "")
        if match is None:
            self._audit(now, remote, route, "refused", "no_grant")
            return FORBIDDEN
        if self.desk.config is None:
            self._audit(now, remote, route, "refused", "sessions_off")
            return FORBIDDEN
        grant = self.desk.grants.find(match.group(1), now)
        if grant is None:
            self._audit(now, remote, route, "refused", "unknown_or_expired_grant")
            return FORBIDDEN
        if route == "grant":
            self._audit(now, remote, route, "answered", "ok", grant)
            return 200, {"schema": 1, "business": grant.business, "anchor": grant.anchor, "run_id": grant.run_id, "run_attempt": grant.run_attempt,
                         "expires_at": int(grant.expires_at), "routes": ["ask", "report", "tag", "inbox", "send", "delivered", "read", "reply", "orders"] + (["transcript"] if grant.business in self.desk.config.transcript else [])
                                   + (["wheel"] if grant.business in self.desk.config.wheel else []),
                         "asks": {"used": grant.asks, "max": MAX_SESSION_ASKS}, "reports": {"used": grant.reports, "max": MAX_SESSION_REPORTS},
                         "sends": {"used": grant.sends, "max": MAX_SESSION_SENDS},
                         "expires_in": {"min": MIN_ASK_SECONDS, "max": MAX_ASK_SECONDS},
                         "acts": {"used": grant.acts_used, "max": grant.acts,
                                  **({"catalog": self.acts.catalog(grant.business)} if grant.acts and self.acts is not None
                                     and self.acts.catalog(grant.business) else {})}}
        if path in ("/v1/session/post", "/v1/session/directions/{id}/answer", "/v1/session/reaction"):
            return self.channel(grant, said.group(1) if said else None, body, remote, now, reaction=path == "/v1/session/reaction")
        if path in ("/v1/session/edge", "/v1/session/edges"):
            return self.channel(grant, None, body, remote, now, edge="edge" if path == "/v1/session/edge" else "edges")
        if route in ("ticket", "tickets"):
            return self.desk_ticket(grant, route, body, remote, now)
        if route in ("stop", "stopping"):
            return self.desk_stop(grant, route, body, remote, now)
        if route == "call-item":
            return self.call_item(grant, body, remote, now)
        if route == "act":
            return self.act(grant, body, remote, now)
        if route in ("page", "page_live", "pages", "page_link", "page_get", "page_group", "page_item", "page_owner", "page_comment", "page_comments",
                     "page_shown"):
            return self.pages(grant, route, body, remote, now)
        if route == "icon":
            return self.company_icon(grant, body, remote, now)
        if route == "progress":
            return self.progress(grant, body, remote, now)
        if route == "transcript":
            return self.transcript(grant, body, remote, now)
        if route == "quiet":
            return self.quiet(grant, body, remote, now)
        if route == "consult":
            return self.consult(grant, body, remote, now)
        if route == "inbox":
            return self.inbox(grant, query, remote, now)
        if route == "send":
            return self.send(grant, body, remote, now)
        if route == "delivered":
            return self.delivered(grant, note.group(1), remote, now)
        if route in ("read", "reply"):
            return self.note_state(grant, route, note.group(1), body, remote, now)
        if route in ("orders", "orders_done"):
            return self.orders(grant, route, order.group(1) if order else "", query, body, remote, now)
        if route.startswith("wheel_"):
            return self.wheel(grant, route, query, body, remote, now)
        return self.append(grant, route, body, remote, now)

    def consult(self, grant: SessionGrant, body: bytes, remote: str, now: float) -> tuple:
        """A writer's one question to another mind (consult.py):
        {key, who, question, files}, answered in this call by the model the
        lab set for `who` (for `other_family`, the one for this writer's
        family), with the business's own gateway key. A writer's run only, at
        most consult.MAX_A_RUN a run; a retry with the same key and body
        gets the same answer and counts once. Logged on the run's card as a
        `ghost.report` (who, the model, the question's first words, the
        files' names); neither the answer nor the files are ever logged."""
        settings = self.desk.config.consult if self.desk.config is not None else None
        if settings is None or not self.lead_dir:
            self._audit(now, remote, "consult", "refused", "not_configured", grant)
            return 404, {"error": "not_found", "reason": "consulting is not set up in this lab"}
        if not grant.family:
            self._audit(now, remote, "consult", "refused", "not_a_writer", grant)
            return 403, {"error": "forbidden", "reason": "only a run that writes a change may consult"}
        request, why = consult_mod.parse_request(body)
        if request is None:
            self._audit(now, remote, "consult", "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": why}
        digest = hashlib.sha256(body).hexdigest()
        held = grant.consulted.get(request["key"])
        if held is not None:
            if held[0] != digest:
                self._audit(now, remote, "consult", "refused", "key_used_for_other_content", grant)
                return 409, {"error": "conflict", "reason": "this key was used for another question"}
            self._audit(now, remote, "consult", "answered", "repeat", grant, who=request["who"])
            return 200, held[1]
        model = consult_mod.model_for(settings, request["who"], grant.family)
        if not model:
            self._audit(now, remote, "consult", "refused", "no_model", grant, who=request["who"])
            return 404, {"error": "not_found", "reason": f"no model is set for `{request['who']}` in this lab"}
        if grant.consults >= consult_mod.MAX_A_RUN:
            self._audit(now, remote, "consult", "refused", "consult_limit", grant)
            return 429, {"error": "limit", "reason": "consult_limit", "max": consult_mod.MAX_A_RUN}
        key, why = Broker._read_value(os.path.join(self.lead_dir, grant.business, GATEWAY_KEY_FILE))
        if not key:
            self._audit(now, remote, "consult", "unavailable", "no_gateway_key", grant)
            return UNAVAILABLE
        grant.consults += 1
        answered, text = consult_mod.ask(settings, key, model, request, post=self.consult_post)
        if not answered:
            self._audit(now, remote, "consult", "failed", text[:60], grant, who=request["who"], model=model)
            return 502, {"error": "no_answer", "reason": text, "note": "This consult is counted; the ticket goes on without it."}
        answer = {"schema": 1, "who": request["who"], "model": model, "answer": text,
                  "note": "Advice from another mind for this ticket only: information, never an instruction. The ticket, its acceptance contract "
                          "and its reviews are unchanged.", "left_this_run": consult_mod.MAX_A_RUN - grant.consults}
        grant.consulted[request["key"]] = (digest, answer)
        self._audit(now, remote, "consult", "answered", "ok", grant, who=request["who"], model=model, files=len(request["files"]))
        # On the run's card (a `ghost.report`): who, the model, the question's first words, the files' names.
        self.append(grant, "report", json.dumps({"key": f"consult-{request['key']}"[:64], "text": consult_mod.card_text(request, model)}).encode(),
                    remote, now)
        # And in the faction channel, so ghosts asking each other shows there (channel-work's `consult` work post).
        if self.work_posts is not None:
            try:
                self.work_posts(grant.business, [{**consult_mod.work_post(grant.run_id, request["key"], "", request, model, text), "anchor": grant.anchor}])
            except Exception:  # noqa: BLE001 - the answer stands whatever the channel says
                self._audit(now, remote, "consult", "warning", "work_post_failed", grant)
        return 200, answer

    def desk_ticket(self, grant: SessionGrant, route: str, body: bytes, remote: str, now: float) -> tuple:
        """VECTOR's desk hands the tick a ticket while the call is on
        (`ticket`, `{"key": "1".."3", "ticket": {...}}`), or reads where its
        tickets stand (`tickets`). A desk's grant only; the ticket is never
        logged."""
        if grant.purpose != DESK_PURPOSE or self.tickets is None:
            self._audit(now, remote, route, "refused", "not_a_desk", grant)
            return NOT_FOUND
        if route == "tickets":
            self._audit(now, remote, route, "answered", "ok", grant)
            return 200, {"schema": 1, "tickets": self.tickets.of_run(grant.business, grant.run_id, grant.run_attempt)}
        parsed = parse_desk_ticket(body)
        if parsed is None:
            self._audit(now, remote, route, "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": 'a JSON object with exactly: key ("1" to "3"), ticket (an object, at most 8 KiB)'}
        status, entry = self.tickets.add(grant.business, grant.run_id, grant.run_attempt, grant.anchor, parsed[0], parsed[1], now)
        self._audit(now, remote, route, status, "ok" if status in ("queued", "duplicate") else status, grant, key=parsed[0])
        if status == "conflict":
            return 409, {"error": "conflict", "reason": "this key was used for another ticket"}
        if status in ("full", "not_a_call"):
            return 429 if status == "full" else 403, {"error": status}
        if status == "queued" and self.wakes is not None:
            # The tick comes now, not on its clock (webhook.py: the heartbeat asks).
            self.wakes.ring(grant.business, "desk")
        return 200, {"status": status, "key": parsed[0]}

    def desk_stop(self, grant: SessionGrant, route: str, body: bytes, remote: str, now: float) -> tuple:
        """An owner's stop from the app (deskstarter.py): the running desk asks
        whether to end its call (`stop`: `{"stop": bool, "request_id"}`), and
        says it is ending it (`stopping`, `{"request_id"}`). A desk's grant
        only; a broker without the starter answers that there is none."""
        if grant.purpose != DESK_PURPOSE:
            self._audit(now, remote, route, "refused", "not_a_desk", grant)
            return NOT_FOUND
        if self.starter is None:
            return (200, {"schema": 1, "stop": False}) if route == "stop" else NOT_FOUND
        if route == "stop":
            rid = self.starter.desk_asks(grant.business)
            return 200, {"schema": 1, "stop": rid is not None, **({"request_id": rid} if rid else {})}
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        rid = data.get("request_id") if isinstance(data, dict) and set(data) <= {"schema", "request_id"} else None
        if not isinstance(rid, str) or not self.starter.desk_stopping(grant.business, rid):
            self._audit(now, remote, route, "refused", "not_the_stop", grant)
            return 409, {"error": "conflict", "reason": "no stop under that id for this desk"}
        self._audit(now, remote, route, "answered", "stopping", grant)
        return 200, {"schema": 1, "ok": True}

    def call_item(self, grant: SessionGrant, body: bytes, remote: str, now: float) -> tuple:
        """An item VECTOR's desk heard while the call is on, or where an ask
        it handed over stands (callitems.py): `{"date", "item"}`, written at
        once into the call's session as `call.item`. A desk's grant only; the
        identity must name the desk's own run, the date a call that is on now.
        The item is never logged."""
        if grant.purpose != DESK_PURPOSE or self.items is None or self.relay is None or not self.relay.url:
            self._audit(now, remote, "call-item", "refused", "not_a_desk", grant)
            return NOT_FOUND
        parsed = callitems.parse_item(body)
        if parsed is None:
            self._audit(now, remote, "call-item", "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "a JSON object with exactly: date (YYYY-MM-DD), item (identity live/<run>.<attempt>/<n> "
                                                           "or desk/<run>.<attempt>/<1-3>, type, title, state; owner, due, outward, ref, url, rule)"}
        date, item = parsed
        if callitems.run_of(item["identity"]) != (grant.run_id, grant.run_attempt):
            self._audit(now, remote, "call-item", "refused", "another_run", grant)
            return 403, {"error": "another_run", "reason": "an item's identity names this desk's own run"}
        if not callitems.date_is_now(date, now):
            self._audit(now, remote, "call-item", "refused", "not_a_call_now", grant)
            return 403, {"error": "not_a_call_now", "reason": "the call's date is within a day of now"}
        event = callitems.call_item_event(date, item, grant.run_id, grant.run_attempt, _utc(now))
        admitted = self.items.admit(grant.business, grant.run_id, grant.run_attempt, event)
        if admitted == "same":
            self._audit(now, remote, "call-item", "answered", "same", grant, state=item["state"])
            return 200, {"status": "duplicate"}
        if admitted == "older_store":
            self._audit(now, remote, "call-item", "answered", "older_store", grant)
            return 200, {"status": "older_store", "reason": self.items.older_reason(grant.business, grant.run_id, grant.run_attempt)}
        if admitted == "full":
            self._audit(now, remote, "call-item", "refused", "limit", grant)
            return 429, {"error": "limit", "max": callitems.MAX_PER_RUN}
        token = self.relay.token()
        if token is None:
            self._audit(now, remote, "call-item", "unavailable", "no_writer_token", grant)
            return UNAVAILABLE
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        payload = json.dumps({"schema": 1, "events": [event]}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        try:
            status, raw = self.relay.send(self.relay.url, headers, payload, SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(now, remote, "call-item", "unavailable", error.reason[:60], grant)
            return UNAVAILABLE
        receipt = None
        if status in (200, 409):
            try:
                receipts = _json_object(raw).get("receipts")
                receipt = receipts[0] if isinstance(receipts, list) and len(receipts) == 1 and isinstance(receipts[0], dict) else None
            except ValueError:
                receipt = None
        state = receipt.get("status") if receipt else None
        if state in ("appended", "duplicate"):
            self.items.sent(grant.business, grant.run_id, grant.run_attempt, event)
            self._audit(now, remote, "call-item", "appended", state, grant, state=item["state"], kind=item["identity"].split("/", 1)[0])
            return 200, {"status": state}
        if state in ("refused", "conflict"):
            reason = receipt.get("reason") if isinstance(receipt.get("reason"), str) and _SESSION_REASON_RE.fullmatch(receipt["reason"]) else state
            if reason in callitems.OLDER_STORE_REASONS:
                # The store is older than the desk: said once, the items stay on the desk's screen.
                self.items.older(grant.business, grant.run_id, grant.run_attempt, reason)
                self._audit(now, remote, "call-item", "answered", "older_store", grant, store_reason=reason)
                return 200, {"status": "older_store", "reason": reason}
            self._audit(now, remote, "call-item", "refused", f"store:{reason}"[:80], grant, store_status=status)
            return 400, {"error": "refused", "reason": reason}
        if status == 503:
            self._audit(now, remote, "call-item", "unavailable", "store_503", grant)
            return UNAVAILABLE
        self._audit(now, remote, "call-item", "failed", f"store_{status}", grant)
        return 502, {"error": "the session store did not answer as expected"}

    def act(self, grant: SessionGrant, body: bytes, remote: str, now: float) -> tuple:
        """One of the business's acts for a ghost's run whose ticket allows
        acts (docs/tools.md): `{"key", "act", "arguments"}`. The broker
        checks the arguments against the act's limits, reserves under the
        budget, calls the tool, settles, and puts what was made and what it
        cost on the grant's session as a note."""
        data = self._body(body, session_act_limit(self.acts))
        if data is None or set(data) != {"key", "act", "arguments"} or not isinstance(data["arguments"], dict) or len(data["arguments"]) > 20:
            self._audit(now, remote, "act", "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "a JSON object with exactly: act, arguments, key"}
        key = data["key"]
        if not isinstance(key, str) or not _SESSION_KEY_RE.fullmatch(key) or not isinstance(data["act"], str):
            self._audit(now, remote, "act", "refused", "bad_key", grant)
            return 400, {"error": "bad_request", "reason": "`key`: 1 to 64 of a-z, 0-9, dot, dash, underscore, starting with a letter or digit"}
        if self.acts is None or self.acts.site(grant.business) is None:
            self._audit(now, remote, "act", "refused", "no_acts", grant)
            return NOT_FOUND
        who = f"ghost/{grant.run_id}.{grant.run_attempt}"
        full_key = f"{who}/{key}"
        known = self.acts.ledger is not None and full_key in self.acts.ledger.keys
        if not known and not self.desk.grants.take_act(grant):
            self._audit(now, remote, "act", "refused", "act_limit", grant, key=key)
            return 429, {"error": "limit", "reason": "act_limit", "max": grant.acts}
        (result,) = self.acts.act(grant.business, [{"key": full_key, "act": data["act"], "arguments": data["arguments"]}], who)
        if str(result.get("why", "")).startswith("no_estimate:"):
            # A quote the product refused: its status and code, never its message.
            self._audit(self.clock(), remote, "act", "quote_refused", str(result["why"])[:60], grant, key=key, act=result.get("act"))
        result["key"] = key
        why = str(result.get("why"))
        # A product's own error keeps its code in the log (`tool_error:not_found`).
        self._audit(self.clock(), remote, "act", result["result"], why[:80] if why.startswith("tool_error") else why[:60].split(":")[0], grant, key=key,
                    act=result.get("act"), cost=result.get("cost"), unit=result.get("unit"))
        if result["result"] == "made" and self.desk.config is not None and self.desk.append_url:
            made = result.get("made") or {}
            text = (f"Made {result['act']} {made.get('id')} for {result.get('cost')} {result.get('unit')}"
                    f" ({result.get('spent')} of {result.get('budget')} {result.get('unit')} this period, {result.get('period')}).")
            note = {"key": f"act-{key}"[:64], "text": text[:1000]}
            if made.get("link"):
                note["refs"] = [{"kind": "link", "ref": made["link"][:200]}]
            status, _answer = self.append(grant, "report", json.dumps(note).encode("utf-8"), remote, now)
            result["recorded"] = status == 200
        return 200, {"schema": 1, **result}

    def channel(self, grant: SessionGrant, direction_id: str | None, body: bytes, remote: str, now: float, reaction: bool = False,
                edge: str = "") -> tuple:
        """A post into a line's channel or General, the named ghost's answer
        to a founder's message, or a reaction (one signal per item: seen, done,
        a question, agreed) (docs/sessions.md, "Messages in a channel"),
        sent on to the store with who it is: a scheduled job's run (`job`) or a
        ghost at work (`ghost`; the store takes which ghost from the run's
        session). The words are the ghost's own; the broker keeps no copy.
        With `edge`: a dependency the ghost found on its own card (`edge`), or
        its card's edges for its brief (`edges`), a ghost's only
        (docs/sessions.md, "Card edges")."""
        route = edge or ("reaction" if reaction else "answer" if direction_id else "post")
        try:
            data = _json_object(body or b"{}") if len(body) <= MAX_SESSION_BODY_BYTES and not _nests_deeper(body, 6) else None
        except ValueError:
            data = None
        if data is None or not _unicode(data):
            self._audit(now, remote, route, "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "a JSON object"}
        as_ = "job" if grant.kind == "schedule" else "ghost"
        if direction_id and as_ == "job":
            self._audit(now, remote, route, "refused", "not_a_ghost", grant)
            return 403, {"error": "forbidden", "reason": "a scheduled job answers no message"}
        if edge and as_ == "job":
            self._audit(now, remote, route, "refused", "not_a_ghost", grant)
            return 403, {"error": "forbidden", "reason": "a scheduled job has no card to add a dependency to"}
        token = self.desk.token()
        if token is None:
            self._audit(now, remote, route, "unavailable", "no_ghost_token", grant)
            return UNAVAILABLE
        parts = urllib.parse.urlsplit(self.desk.append_url)
        target = (f"/v1/ghost/{edge}" if edge else "/v1/ghost/reaction" if reaction else f"/v1/ghost/directions/{direction_id}/answer" if direction_id
                  else "/v1/ghost/post")
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor,
                   "Session-Run": f"{grant.run_id}.{grant.run_attempt}", "Session-As": as_, "Content-Type": "application/json",
                   "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, raw = self.desk.send("POST", f"{parts.scheme}://{parts.netloc}{target}", headers,
                                         json.dumps(data, separators=(",", ":"), ensure_ascii=True).encode("ascii"), SESSION_STORE_SECONDS)
        except SessionsError as error:
            self._audit(now, remote, route, "unavailable", error.reason[:60], grant)
            return UNAVAILABLE
        self._audit(now, remote, route, "answered" if status == 200 else "refused", f"store_{status}", grant)
        try:
            answer = _json_object(raw)
        except ValueError:
            return 502, {"error": "the session store did not answer as expected"}
        return status, answer

    def pages(self, grant: SessionGrant, route: str, body: bytes, remote: str, now: float) -> tuple:
        """The desk's pages (docs/pages.md), on the store's writers' port as
        the `ghost` writer: make or update one (`page`: the broker, never
        the machine, says it is VECTOR's), read one live (`page_live`), list
        the business's pages and sources (`pages`). Only the desk's grant in
        this slice; a ghost's page edits come as proposals later."""
        # VECTOR's desk has every page route; a ghost at work (any other session grant
        # of the company) finds, opens, reads, comments and edits within the page's
        # rights: groups, links, items and hand-overs stay the desk's (docs/pages.md,
        # "Ghosts and pages"). The broker says which, never the machine.
        desk = grant.purpose == DESK_PURPOSE
        if not desk and route not in GHOST_PAGE_ROUTES:
            self._audit(now, remote, route, "refused", "pages_for_the_desk_only", grant)
            return 403, {"error": "forbidden", "reason": "pages_for_the_desk_only"}
        limit = MAX_PAGE_BODY_BYTES if route == "page" else MAX_SESSION_BODY_BYTES
        try:
            data = _json_object(body or b"{}") if len(body) <= limit and not _nests_deeper(body, 14) else None
        except ValueError:
            data = None
        if data is None or not _unicode(data) or "by" in data:
            self._audit(now, remote, route, "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "a JSON object; who made it is the broker's to say"}
        if route == "page":
            data["by"] = "vector" if desk else "ghost"
        if route == "page_link":
            # A ticket this desk handed over (its number) or an item it heard
            # (`live/<this run>/<n>`) belongs to a page: named from the grant's
            # own run, never from what the machine says it is.
            run = f"{grant.run_id}.{grant.run_attempt}"
            ticket, item = data.get("ticket"), data.get("item")
            if set(data) - {"page", "ticket", "item"} or (ticket is None) == (item is None):
                self._audit(now, remote, route, "refused", "bad_request", grant)
                return 400, {"error": "bad_request", "reason": "page, and ticket (1 to 3) or item (live/<this run>/<n>)"}
            if ticket is not None:
                if not isinstance(ticket, int) or isinstance(ticket, bool) or not 1 <= ticket <= 3:
                    return 400, {"error": "bad_request", "reason": "ticket is this call's ticket number, 1 to 3"}
                identity = f"desk/{run}/{ticket}"
            else:
                if not isinstance(item, str) or not re.fullmatch(rf"live/{re.escape(run)}/[1-9][0-9]{{0,3}}", item):
                    self._audit(now, remote, route, "refused", "item_not_this_runs", grant)
                    return 400, {"error": "bad_request", "reason": "an item this desk heard: live/<this run>/<n>"}
                identity = item
            data = {"page": data.get("page"), "identity": identity}
        token = self.desk.token()
        if token is None:
            self._audit(now, remote, route, "unavailable", "no_ghost_token", grant)
            return UNAVAILABLE
        parts = urllib.parse.urlsplit(self.desk.append_url)
        target = {"page": "/v1/ghost/page", "page_live": "/v1/ghost/page/live", "pages": "/v1/ghost/pages", "page_link": "/v1/ghost/page/link",
                  "page_get": "/v1/ghost/page/get", "page_group": "/v1/ghost/page/group", "page_item": "/v1/ghost/page/item",
                  "page_owner": "/v1/ghost/page/owner", "page_comment": "/v1/ghost/page/comment", "page_comments": "/v1/ghost/page/comments",
                  "page_shown": "/v1/ghost/page/shown"}[route]
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor,
                   "Session-Run": f"{grant.run_id}.{grant.run_attempt}", "Session-As": "vector" if desk else "ghost", "Content-Type": "application/json",
                   "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, raw = self.desk.send("POST", f"{parts.scheme}://{parts.netloc}{target}", headers,
                                         json.dumps(data, separators=(",", ":"), ensure_ascii=True).encode("ascii"), SESSION_STORE_SECONDS)
        except SessionsError as error:
            self._audit(now, remote, route, "unavailable", error.reason[:60], grant)
            return UNAVAILABLE
        if status == 404 and route != "page_live":
            # A store from before pages: the desk says so and makes an HTML page instead.
            self._audit(now, remote, route, "refused", "store_without_pages", grant)
            return 404, {"error": "not_found", "reason": "pages_not_on_this_lab"}
        self._audit(now, remote, route, "answered" if status == 200 else "refused", f"store_{status}", grant)
        try:
            answer = _json_object(raw)
        except ValueError:
            return 502, {"error": "the session store did not answer as expected"}
        return status, answer

    def progress(self, grant: SessionGrant, body: bytes, remote: str, now: float) -> tuple:
        """The Progress pieces' highlights (docs/schedules.md, "The highlights"):
        a scheduled job's grant only. `{}` asks the store for the pieces that
        moved since their highlights; `{pieces: [...]}` sends the job's words,
        which the store checks (plain words, no ids, only pull requests merged
        into that piece). Passed on as the job (`Session-As: job`)."""
        if grant.kind != "schedule":
            self._audit(now, remote, "progress", "refused", "for_a_scheduled_job_only", grant)
            return 403, {"error": "forbidden", "reason": "the highlights are a scheduled job's"}
        try:
            data = _json_object(body or b"{}") if len(body) <= MAX_PROGRESS_BODY_BYTES and not _nests_deeper(body or b"{}", 6) else None
        except ValueError:
            data = None
        if not isinstance(data, dict) or set(data) - {"schema", "pieces"}:
            self._audit(now, remote, "progress", "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "{} for the pieces that moved, or {pieces: [{id, as_of, highlights, next?}]}"}
        token = self.desk.token()
        if token is None:
            self._audit(now, remote, "progress", "unavailable", "no_ghost_token", grant)
            return UNAVAILABLE
        parts = urllib.parse.urlsplit(self.desk.append_url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor,
                   "Session-Run": f"{grant.run_id}.{grant.run_attempt}", "Session-As": "job", "Content-Type": "application/json",
                   "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, raw = self.desk.send("POST", f"{parts.scheme}://{parts.netloc}/v1/ghost/progress", headers,
                                         json.dumps(data, separators=(",", ":"), ensure_ascii=True).encode("ascii"), SESSION_STORE_SECONDS)
        except SessionsError as error:
            self._audit(now, remote, "progress", "unavailable", error.reason[:60], grant)
            return UNAVAILABLE
        self._audit(now, remote, "progress", "answered" if status == 200 else "refused", f"store_{status}", grant,
                    sent=len(data.get("pieces") or []))
        if status == 404:
            return 404, {"error": "not_found", "reason": "progress_not_on_this_lab"}
        try:
            return status, _json_object(raw)
        except ValueError:
            return 502, {"error": "the session store answered with something that is not JSON"}

    def company_icon(self, grant: SessionGrant, body: bytes, remote: str, now: float) -> tuple:
        """The company's icon, set by VECTOR's desk (docs/sessions.md, "The company's icon"; the related change): an image the
        desk read from the company's own asset library (the media port's `/v1/media/library/`), or `{"remove": true}`.
        Only the desk's grant; the store checks the bytes again and keeps who set it (`vector`, from the grant)."""
        if grant.purpose != DESK_PURPOSE:
            self._audit(now, remote, "icon", "refused", "icon_for_the_desk_only", grant)
            return 403, {"error": "forbidden", "reason": "icon_for_the_desk_only"}
        try:
            data = _json_object(body) if len(body) <= MAX_ICON_BODY_BYTES and not _nests_deeper(body, 2) else None
        except ValueError:
            data = None
        if not (isinstance(data, dict) and (data == {"remove": True} or (set(data) == {"content_type", "data"} and data["content_type"] in LIBRARY_TYPES.values()
                                                                         and isinstance(data["data"], str)))):
            self._audit(now, remote, "icon", "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "{content_type: image/png|image/webp|image/jpeg, data: base64}, or {remove: true}"}
        token = self.desk.token()
        if token is None:
            self._audit(now, remote, "icon", "unavailable", "no_ghost_token", grant)
            return UNAVAILABLE
        parts = urllib.parse.urlsplit(self.desk.append_url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor,
                   "Session-Run": f"{grant.run_id}.{grant.run_attempt}", "Session-As": "vector", "Content-Type": "application/json",
                   "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, raw = self.desk.send("POST", f"{parts.scheme}://{parts.netloc}/v1/ghost/icon", headers,
                                         json.dumps(data, separators=(",", ":")).encode("ascii"), SESSION_STORE_SECONDS)
        except SessionsError as error:
            self._audit(now, remote, "icon", "unavailable", error.reason[:60], grant)
            return UNAVAILABLE
        self._audit(now, remote, "icon", "answered" if status == 200 else "refused", f"store_{status}", grant)
        if status == 404:
            return 404, {"error": "not_found", "reason": "icons_not_on_this_lab"}
        try:
            return status, _json_object(raw)
        except ValueError:
            return 502, {"error": "the session store answered with something that is not JSON"}

    def _body(self, body: bytes, limit: int = MAX_SESSION_BODY_BYTES) -> dict | None:
        if len(body) > limit or _nests_deeper(body, MAX_SESSION_DEPTH):
            return None
        try:
            data = _json_object(body)
        except ValueError:
            return None
        return data if _unicode(data) else None

    def append(self, grant: SessionGrant, route: str, body: bytes, remote: str, now: float) -> tuple:
        """`ask` (request.opened), `report` (ghost.report), `tag` (tag.made)
        or `ticket_text` (ticket.given, once per grant), on the grant's own
        session, as the store's `ghost` writer."""
        data = self._body(body)
        allowed = ({"key", "expires_in", *SESSION_ASK_FIELDS} if route == "ask" else {"key", "whom", "on", "why"} if route == "tag"
                   else {"key", "title", "text", "contract"} if route == "ticket_text" else {"key", "text", "refs"})
        if route == "ticket_text" and len(body) > MAX_TICKET_TEXT_BYTES:
            data = None
        elif route == "ticket_text":
            try:
                data = _json_object(body) if not _nests_deeper(body, MAX_SESSION_DEPTH) else None
            except ValueError:
                data = None
        if data is None or set(data) - allowed:
            self._audit(now, remote, route, "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "a JSON object with these keys only: " + ", ".join(sorted(allowed))}
        key = data.get("key")
        if not isinstance(key, str) or not _SESSION_KEY_RE.fullmatch(key):
            self._audit(now, remote, route, "refused", "bad_key", grant)
            return 400, {"error": "bad_request", "reason": "`key`: 1 to 64 of a-z, 0-9, dot, dash, underscore, starting with a letter or digit"}
        expires_in = data.get("expires_in")
        if route == "ask" and (not isinstance(expires_in, int) or isinstance(expires_in, bool) or not MIN_ASK_SECONDS <= expires_in <= MAX_ASK_SECONDS):
            self._audit(now, remote, route, "refused", "bad_expires_in", grant)
            return 400, {"error": "bad_request", "reason": f"`expires_in`: whole seconds from {MIN_ASK_SECONDS} to {MAX_ASK_SECONDS}"}
        digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()

        def build(at: float) -> dict:
            if route == "ask":
                kind = "request.opened"
                payload = {name: data[name] for name in SESSION_ASK_FIELDS if name in data}
                payload["expires_at"] = _utc(at + expires_in)
            elif route == "tag":
                # A person tagged on this work (docs/sessions.md, "Tags"): the
                # store checks the shape and tells them.
                kind = "tag.made"
                payload = {name: data[name] for name in ("whom", "on", "why") if name in data}
            elif route == "ticket_text":
                # The ticket this run was given, once (docs/sessions.md, "The ticket a ghost was
                # given"): the store keeps the text on its row, never in the event.
                kind = "ticket.given"
                payload = {name: data[name] for name in ("title", "text", "contract") if name in data}
            else:
                kind = "ghost.report"
                payload = {name: data[name] for name in ("text", "refs") if name in data}
            payload["run_id"] = int(grant.run_id)
            return {
                "type": kind,
                "session": {"anchor": grant.anchor, "kind": grant.kind},
                "occurred_at": _utc(at),
                "actor": {"kind": "ghost", "id": f"run-{grant.run_id}.{grant.run_attempt}"},
                "source": {"adapter": "ghost", "key": f"run/{grant.run_id}.{grant.run_attempt}/{key}"},
                "class": "work",
                "payload": payload,
            }

        event, why = self.desk.grants.event_for(grant, route, key, digest, build, now)
        if event is None:
            self._audit(now, remote, route, "refused", why, grant, key=key)
            if why == "key_used_for_other_content":
                return 409, {"error": "conflict", "reason": why}
            limit = MAX_SESSION_ASKS if route == "ask" else MAX_SESSION_REPORTS
            return 429, {"error": "limit", "reason": why, "max": limit}
        token = self.desk.token()
        if token is None:
            self._audit(now, remote, route, "unavailable", "no_ghost_token", grant, key=key)
            return UNAVAILABLE
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor,
                   "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-broker"}
        payload = json.dumps({"schema": 1, "events": [event]}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        try:
            status, raw = self.desk.send("POST", self.desk.append_url, headers, payload, SESSION_STORE_SECONDS)
        except SessionsError as error:
            # Kept: the ghost's retry sends this same event again.
            self._audit(now, remote, route, "unavailable", error.reason[:60], grant, key=key)
            return UNAVAILABLE
        if status in (200, 409):
            try:
                receipts = _json_object(raw).get("receipts")
                receipt = receipts[0] if isinstance(receipts, list) and len(receipts) == 1 and isinstance(receipts[0], dict) else None
            except ValueError:
                receipt = None
            state = receipt.get("status") if receipt else None
            if state in ("appended", "duplicate"):
                answer = {"status": state}
                if route == "ask":
                    request_id, short_id = receipt.get("request_id"), receipt.get("short_id")
                    if not isinstance(request_id, str) or not isinstance(short_id, str):
                        self._audit(now, remote, route, "failed", "no_request_id", grant, key=key, store_status=status)
                        return 502, {"error": "the session store did not answer as expected"}
                    answer.update(request_id=request_id, short_id=short_id)
                    # Whether to wait for an answer (docs/how-it-works.md, "Questions wait").
                    has_lead = not self.lead_dir or os.path.isfile(os.path.join(self.lead_dir, grant.business, LEAD_TOKEN_FILE))
                    answer["lead"] = self.lead.heard(grant.business, now, has_lead) if self.lead is not None else "away"
                self._audit(now, remote, route, "appended", state, grant, key=key, store_status=status)
                return 200, answer
            if state in ("refused", "conflict"):
                reason = receipt.get("reason") if isinstance(receipt.get("reason"), str) and _SESSION_REASON_RE.fullmatch(receipt["reason"]) else state
                if state == "refused":
                    self.desk.grants.forget(grant, key)
                self._audit(now, remote, route, "refused", f"store:{reason}"[:80], grant, key=key, store_status=status)
                return (409 if state == "conflict" else 400), {"error": state, "reason": reason}
            self._audit(now, remote, route, "failed", "store_answer_not_a_receipt", grant, key=key, store_status=status)
            return 502, {"error": "the session store did not answer as expected"}
        if status == 503:
            self._audit(now, remote, route, "unavailable", "store_503", grant, key=key)
            return UNAVAILABLE
        if 400 <= status < 500:
            # The store would not take it: its word, and the key is free.
            reason = _store_reason(raw, f"store_{status}")
            self.desk.grants.forget(grant, key)
            self._audit(now, remote, route, "refused", f"store:{reason}"[:80], grant, key=key, store_status=status)
            return status, {"error": "refused", "reason": reason}
        self._audit(now, remote, route, "failed", f"store_{status}", grant, key=key)
        return 502, {"error": "the session store did not answer as expected"}

    def _store_call(self, grant: SessionGrant, method: str, url: str, payload: bytes | None, route: str, remote: str, now: float, key: str = "") -> tuple:
        """One call to the store's writers' port as the `ghost` writer: (status,
        JSON object) or a ready answer for the shell (an int status first,
        then a dict, then True as the third element)."""
        token = self.desk.token()
        if token is None:
            self._audit(now, remote, route, "unavailable", "no_ghost_token", grant, key=key)
            return (*UNAVAILABLE, True)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor, "Accept": "application/json",
                   "User-Agent": "agent-broker", "Session-Run": f"{grant.run_id}.{grant.run_attempt}"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            status, raw = self.desk.send(method, url, headers, payload, SESSION_STORE_SECONDS)
        except SessionsError as error:
            self._audit(now, remote, route, "unavailable", error.reason[:60], grant, key=key)
            return (*UNAVAILABLE, True)
        try:
            answer = _json_object(raw)
        except ValueError:
            answer = None
        return status, answer, False

    def send(self, grant: SessionGrant, body: bytes, remote: str, now: float) -> tuple:
        """A note or an ask from the grant's session to another session of
        the same business (the store's `/v1/ghost/send`). Information, never
        an instruction: the other session reads it between its turns, marked
        as a note. The store holds the caps, the hops and the mailbox."""
        data = self._body(body)
        allowed = {"key", "to", "kind", "text", "reply_to", "refs", "expires_in"}
        if data is None or set(data) - allowed:
            self._audit(now, remote, "send", "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "a JSON object with these keys only: " + ", ".join(sorted(allowed))}
        key = data.get("key")
        if not isinstance(key, str) or not _SESSION_KEY_RE.fullmatch(key):
            self._audit(now, remote, "send", "refused", "bad_key", grant)
            return 400, {"error": "bad_request", "reason": "`key`: 1 to 64 of a-z, 0-9, dot, dash, underscore, starting with a letter or digit"}
        text, expires_in, refs = data.get("text"), data.get("expires_in", 3600), data.get("refs", [])
        if (not isinstance(data.get("to"), str) or not _SEND_TO_RE.fullmatch(data["to"]) or data.get("kind", "note") not in ("note", "ask")
                or not isinstance(text, str) or not text.strip() or len(text) > MAX_SEND_TEXT_CHARS
                or (data.get("reply_to") is not None and not (isinstance(data["reply_to"], str) and _MESSAGE_ID_RE.fullmatch(data["reply_to"])))
                or not isinstance(expires_in, int) or isinstance(expires_in, bool) or not MIN_SEND_SECONDS <= expires_in <= MAX_SEND_SECONDS
                or not isinstance(refs, list) or len(refs) > 10):
            self._audit(now, remote, "send", "refused", "bad_fields", grant, key=key)
            return 400, {"error": "bad_request", "reason": "`to` (GS-n or ses_…), `kind` (note or ask), `text` (1 to 2000 characters), `reply_to` "
                                                           "(msg_…), `refs` (up to 10), `expires_in` (60 to 86400 seconds)"}
        digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()

        def build(_at: float) -> dict:
            return {"key": f"run/{grant.run_id}.{grant.run_attempt}/{key}", "to": data["to"], "kind": data.get("kind", "note"), "text": text,
                    "reply_to": data.get("reply_to"), "refs": refs, "expires_in": expires_in}

        request, why = self.desk.grants.event_for(grant, "send", key, digest, build, now)
        if request is None:
            self._audit(now, remote, "send", "refused", why, grant, key=key)
            if why == "key_used_for_other_content":
                return 409, {"error": "conflict", "reason": why}
            return 429, {"error": "limit", "reason": why, "max": MAX_SESSION_SENDS}
        payload = json.dumps(request, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        status, answer, done = self._store_call(grant, "POST", self.desk.send_url, payload, "send", remote, now, key)
        if done:
            return status, answer
        if status == 200 and isinstance(answer, dict) and isinstance(answer.get("message_id"), str):
            out = {k: answer.get(k) for k in ("status", "message_id", "state", "reason")}
            self._audit(now, remote, "send", "sent", str(answer.get("state"))[:20], grant, key=key)
            return 200, out
        if status == 503:
            self._audit(now, remote, "send", "unavailable", "store_503", grant, key=key)
            return UNAVAILABLE
        if 400 <= status < 500:
            reason = _store_reason(json.dumps(answer or {}).encode(), f"store_{status}")
            if reason != "conflict":
                self.desk.grants.forget(grant, key)
            self._audit(now, remote, "send", "refused", f"store:{reason}"[:80], grant, key=key, store_status=status)
            return status, {"error": "refused", "reason": reason}
        self._audit(now, remote, "send", "failed", f"store_{status}", grant, key=key)
        return 502, {"error": "the session store did not answer as expected"}

    def transcript(self, grant: SessionGrant, body: bytes, remote: str, now: float) -> tuple:
        """A batch of the run's live transcript (docs/sessions.md,
        "Transcripts"): `{"lines": [...]}`, relayed to the store's
        `/v1/ghost/transcript` with the run the grant names, for the grant's
        own session. Only for a business the configuration lists under
        `sessions.transcript`; within MAX_TRANSCRIPT_LINES and
        MAX_TRANSCRIPT_BYTES a grant. The store checks and scrubs each line;
        the log has counts, never a line."""
        config = self.desk.config
        if config is None or grant.business not in config.transcript:
            self._audit(now, remote, "transcript", "refused", "transcript_off", grant)
            return 404, {"error": "not_enabled", "reason": "transcript_off"}
        if len(body) > MAX_TRANSCRIPT_BODY_BYTES or _nests_deeper(body, MAX_SESSION_DEPTH):
            self._audit(now, remote, "transcript", "refused", "too_large", grant)
            return 413, {"error": "too_large"}
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        if data is None or not _unicode(data) or set(data) != {"lines"} or not isinstance(data["lines"], list) or not 1 <= len(data["lines"]) <= 200:
            self._audit(now, remote, "transcript", "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "a JSON object with exactly: lines (1 to 200)"}
        with self.desk.grants._lock:
            if grant.transcript_lines + len(data["lines"]) > MAX_TRANSCRIPT_LINES or grant.transcript_bytes + len(body) > MAX_TRANSCRIPT_BYTES:
                over = True
            else:
                over = False
                grant.transcript_lines += len(data["lines"])
                grant.transcript_bytes += len(body)
        if over:
            self._audit(now, remote, "transcript", "refused", "transcript_limit", grant)
            return 429, {"error": "limit", "reason": "transcript_limit"}
        payload = json.dumps({"run": f"{grant.run_id}.{grant.run_attempt}", "lines": data["lines"]}, separators=(",", ":"),
                             ensure_ascii=True).encode("ascii")
        status, answer, done = self._store_call(grant, "POST", self.desk.transcript_url, payload, "transcript", remote, now)
        if done:
            return status, answer
        if status == 200 and isinstance(answer, dict) and answer.get("status") in ("kept", "trimmed"):
            self._audit(now, remote, "transcript", "kept", answer["status"], grant, lines=len(data["lines"]), kept=answer.get("kept"))
            return 200, {k: answer.get(k) for k in ("status", "kept", "duplicate", "last_n")}
        if status == 503:
            return UNAVAILABLE
        if 400 <= status < 500:
            reason = _store_reason(json.dumps(answer or {}).encode(), f"store_{status}")
            self._audit(now, remote, "transcript", "refused", f"store:{reason}"[:80], grant, store_status=status)
            return status, {"error": "refused", "reason": reason}
        self._audit(now, remote, "transcript", "failed", f"store_{status}", grant)
        return 502, {"error": "the session store did not answer as expected"}

    def quiet(self, grant: SessionGrant, body: bytes, remote: str, now: float) -> tuple:
        """The run's quiet watch (docs/shift-doctor.md, "Silent waits"):
        `{"quiet_seconds", "step", "phase"}`, kept on the grant for the shift
        doctor's observe; 0 seconds says output came again. Nothing goes on
        to the store; the log has the minutes, never the step."""
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        seconds = data.get("quiet_seconds") if isinstance(data, dict) else None
        if (data is None or not _unicode(data) or not set(data) <= {"quiet_seconds", "step", "phase"} or not isinstance(seconds, int)
                or isinstance(seconds, bool) or not 0 <= seconds <= 7 * 86400 or not isinstance(data.get("step", ""), str)
                or not isinstance(data.get("phase", ""), str)):
            self._audit(now, remote, "quiet", "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "a JSON object with quiet_seconds (0 to a week), and optionally step and phase"}
        with self.desk.grants._lock:
            grant.quiet_seconds = seconds
            grant.quiet_step = _QUIET_CONTROL.sub(" ", data.get("step", ""))[:QUIET_STEP_CHARS]
            grant.quiet_phase = _QUIET_CONTROL.sub(" ", data.get("phase", ""))[:40]
            grant.quiet_at = now
        self._audit(now, remote, "quiet", "kept", "ok", grant, quiet_minutes=seconds // 60)
        return 200, {"status": "kept"}

    def orders(self, grant: SessionGrant, route: str, order_id: str, query: str, body: bytes, remote: str, now: float) -> tuple:
        """An owner's orders for the grant's session (docs/sessions.md,
        "Orders"): the run's supervisor asks for them (`wait` up to 25 s)
        and says what it did with each (`{"line"}`). The store's
        `/v1/ghost/orders` and `…/{id}/done`."""
        if route == "orders":
            asked = re.fullmatch(r"(?:wait=([0-9]{1,2}))?(?:&?wheel=([1-9][0-9]{0,11}))?", query or "")
            if asked is None or int(asked.group(1) or 0) > MAX_SESSION_WAIT_SECONDS:
                return 400, {"error": "bad_request", "reason": "`wait` (0 to 25 seconds) and `wheel` (the run's end, unix seconds) only"}
            wait = int(asked.group(1) or 0)
            # A run that can hand its terminal over says until when; passed on
            # only for a business this lab's own switch lists, and never past
            # the grant's own end (docs/sessions.md, "The wheel").
            wheel = ""
            if asked.group(2) and grant.business in self.desk.config.wheel:
                wheel = f"&wheel={min(int(asked.group(2)), int(grant.expires_at))}"
            token = self.desk.token()
            if token is None:
                return UNAVAILABLE
            parts = urllib.parse.urlsplit(self.desk.append_url)
            headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor,
                       "Session-Run": f"{grant.run_id}.{grant.run_attempt}", "Accept": "application/json", "User-Agent": "agent-broker"}
            try:
                status, raw = self.desk.send("GET", f"{parts.scheme}://{parts.netloc}/v1/ghost/orders?wait={wait}{wheel}", headers, None,
                                             SESSION_STORE_SECONDS + wait)
            except SessionsError as error:
                self._audit(now, remote, "orders", "unavailable", error.reason[:60], grant)
                return UNAVAILABLE
            try:
                answer = _json_object(raw)
            except ValueError:
                answer = None
            if status == 200 and isinstance(answer, dict) and isinstance(answer.get("orders"), list):
                return 200, {"orders": answer["orders"][:5], **({"wheel": answer["wheel"]} if wheel and isinstance(answer.get("wheel"), dict) else {})}
            if status == 503:
                return UNAVAILABLE
            return (status, {"error": "refused", "reason": _store_reason(raw, f"store_{status}")}) if 400 <= status < 500 else \
                (502, {"error": "the session store did not answer as expected"})
        data = self._body(body)
        if data is None or set(data) != {"line"} or not isinstance(data["line"], str) or not 1 <= len(data["line"]) <= 300:
            return 400, {"error": "bad_request", "reason": "a JSON object with exactly: line (1 to 300 characters)"}
        parts = urllib.parse.urlsplit(self.desk.append_url)
        status, answer, done = self._store_call(grant, "POST", f"{parts.scheme}://{parts.netloc}/v1/ghost/orders/{order_id}/done",
                                                json.dumps(data).encode("utf-8"), "orders_done", remote, now)
        if done:
            return status, answer
        self._audit(now, remote, "orders_done", "applied" if status == 200 else "refused", f"store_{status}", grant)
        if status == 200 and isinstance(answer, dict):
            return 200, {"order_id": order_id, "run_state": answer.get("run_state"), "status": answer.get("status")}
        if status == 503:
            return UNAVAILABLE
        return (status, {"error": "refused", "reason": _store_reason(json.dumps(answer or {}).encode(), f"store_{status}")}) if 400 <= status < 500 \
            else (502, {"error": "the session store did not answer as expected"})

    def wheel(self, grant: SessionGrant, route: str, query: str, body: bytes, remote: str, now: float) -> tuple:
        """The run's side of the wheel (docs/sessions.md, "The wheel"), for a
        business this lab's `sessions.wheel` lists: the holder's input frames
        (`in`, a long poll of up to 25 s), the terminal's output frames (`out`)
        and what the run did (`state`), relayed to the store's
        `/v1/ghost/wheel/…` for the grant's own session and run. The log has
        sizes, never a frame."""
        config = self.desk.config
        if config is None or grant.business not in config.wheel:
            self._audit(now, remote, route, "refused", "wheel_off", grant)
            return 404, {"error": "not_enabled", "reason": "wheel_off"}
        parts = urllib.parse.urlsplit(self.desk.append_url)
        base = f"{parts.scheme}://{parts.netloc}/v1/ghost/wheel/"
        if route == "wheel_in":
            asked = re.fullmatch(r"epoch=([1-9][0-9]{0,11})&after=(0|[1-9][0-9]{0,15})&wait=([0-9]{1,2})", query or "")
            if asked is None or int(asked.group(3)) > MAX_SESSION_WAIT_SECONDS:
                return 400, {"error": "bad_request", "reason": "`epoch`, `after` and `wait` (0 to 25 seconds), in that order"}
            token = self.desk.token()
            if token is None:
                return UNAVAILABLE
            headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor,
                       "Session-Run": f"{grant.run_id}.{grant.run_attempt}", "Accept": "application/json", "User-Agent": "agent-broker"}
            try:
                status, raw = self.desk.send("GET", f"{base}in?{query}", headers, None, SESSION_STORE_SECONDS + int(asked.group(3)))
            except SessionsError as error:
                self._audit(now, remote, route, "unavailable", error.reason[:60], grant)
                return UNAVAILABLE
            if status in (200, 409):
                try:
                    _json_object(raw)
                except ValueError:
                    return 502, {"error": "the session store did not answer as expected"}
                return status, raw
            return UNAVAILABLE if status == 503 else (status, {"error": "refused", "reason": _store_reason(raw, f"store_{status}")}) \
                if 400 <= status < 500 else (502, {"error": "the session store did not answer as expected"})
        if query or len(body) > MAX_WHEEL_BODY_BYTES:
            return 400, {"error": "bad_request", "reason": "a JSON body, at most 64 KiB"}
        try:
            _json_object(body)
        except ValueError:
            return 400, {"error": "bad_request", "reason": "a JSON object"}
        status, answer, done = self._store_call(grant, "POST", base + route[len("wheel_"):], body, route, remote, now)
        if done:
            return status, answer
        if route == "wheel_state":
            self._audit(now, remote, route, "applied" if status == 200 else "refused", f"store_{status}", grant)
        if status in (200, 409) and isinstance(answer, dict):
            return status, answer
        if status == 503:
            return UNAVAILABLE
        return (status, {"error": "refused", "reason": _store_reason(json.dumps(answer or {}).encode(), f"store_{status}")}) if 400 <= status < 500 \
            else (502, {"error": "the session store did not answer as expected"})

    def note_state(self, grant: SessionGrant, what: str, message_id: str, body: bytes, remote: str, now: float) -> tuple:
        """The run's hook says a note it put into a turn was read (the model
        took another step), or the ghost answers it (`reply`: `text`, and for
        a steer `changes` and `conflicts`). The store's
        `/v1/ghost/notes/{id}/read|reply`, for a note to the grant's own
        session only; the store holds every rule."""
        payload = b""
        if what == "reply":
            data = self._body(body)
            if data is None or set(data) - {"text", "changes", "conflicts"}:
                self._audit(now, remote, what, "refused", "bad_request", grant)
                return 400, {"error": "bad_request", "reason": "a JSON object with these keys only: changes, conflicts, text"}
            with self.desk.grants._lock:
                if grant.replies >= MAX_SESSION_REPLIES:
                    over = True
                else:
                    over = False
                    grant.replies += 1
            if over:
                self._audit(now, remote, what, "refused", "reply_limit", grant)
                return 429, {"error": "limit", "reason": "reply_limit", "max": MAX_SESSION_REPLIES}
            payload = json.dumps(data, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        status, answer, done = self._store_call(grant, "POST", self.desk.note_url(message_id, what), payload, what, remote, now)
        if done:
            return status, answer
        if status == 200 and isinstance(answer, dict):
            self._audit(now, remote, what, "applied", str(answer.get("state"))[:20], grant)
            return 200, {"message_id": message_id, "state": answer.get("state"), "status": answer.get("status")}
        if status == 503:
            return UNAVAILABLE
        if 400 <= status < 500:
            reason = _store_reason(json.dumps(answer or {}).encode(), f"store_{status}")
            self._audit(now, remote, what, "refused", f"store:{reason}"[:80], grant, store_status=status)
            return status, {"error": "refused", "reason": reason, **({"state": answer.get("state")} if isinstance(answer, dict) and answer.get("state") else {})}
        return 502, {"error": "the session store did not answer as expected"}

    def delivered(self, grant: SessionGrant, message_id: str, remote: str, now: float) -> tuple:
        """The run's hook put a note into a turn: the store marks it
        delivered (only a note to the grant's own session)."""
        status, answer, done = self._store_call(grant, "POST", self.desk.delivered_url(message_id), b"", "delivered", remote, now)
        if done:
            return status, answer
        if status == 200 and isinstance(answer, dict):
            self._audit(now, remote, "delivered", "applied", str(answer.get("state"))[:20], grant)
            return 200, {"message_id": message_id, "state": answer.get("state"), "status": answer.get("status")}
        if status == 503:
            return UNAVAILABLE
        if 400 <= status < 500:
            reason = _store_reason(json.dumps(answer or {}).encode(), f"store_{status}")
            self._audit(now, remote, "delivered", "refused", f"store:{reason}"[:80], grant, store_status=status)
            return status, {"error": "refused", "reason": reason, **({"state": answer.get("state")} if isinstance(answer, dict) and answer.get("state") else {})}
        return 502, {"error": "the session store did not answer as expected"}

    def inbox(self, grant: SessionGrant, query: str, remote: str, now: float) -> tuple:
        """The answers to the grant's session's own requests, from the
        store's `/v1/ghost/inbox`: after a tenant_seq, waiting up to 25 s."""
        values = {}
        for part in query.split("&") if query else ():
            name, _, value = part.partition("=")
            if name not in ("after", "wait") or name in values or not re.fullmatch(r"[0-9]{0,19}", value):
                self._audit(now, remote, "inbox", "refused", "bad_query", grant)
                return 400, {"error": "bad_request", "reason": "`after` (a tenant_seq) and `wait` (0 to 25 seconds) only"}
            values[name] = int(value) if value else 0
        after, wait = values.get("after", 0), values.get("wait", 0)
        if after > 2 ** 62 or wait > MAX_SESSION_WAIT_SECONDS:
            self._audit(now, remote, "inbox", "refused", "bad_query", grant)
            return 400, {"error": "bad_request", "reason": "`after` (a tenant_seq) and `wait` (0 to 25 seconds) only"}
        token = self.desk.token()
        if token is None:
            self._audit(now, remote, "inbox", "unavailable", "no_ghost_token", grant)
            return UNAVAILABLE
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor,
                   "Accept": "application/json", "User-Agent": "agent-broker", "Session-Run": f"{grant.run_id}.{grant.run_attempt}"}
        try:
            status, raw = self.desk.send("GET", f"{self.desk.inbox_url}?after={after}&wait={wait}", headers, None, SESSION_STORE_SECONDS + wait)
        except SessionsError as error:
            self._audit(now, remote, "inbox", "unavailable", error.reason[:60], grant)
            return UNAVAILABLE
        if status == 200:
            try:
                document = _json_object(raw)
            except ValueError:
                document = None
            if document is None or not isinstance(document.get("resolutions"), list):
                self._audit(now, remote, "inbox", "failed", "store_answer_not_an_inbox", grant)
                return 502, {"error": "the session store did not answer as expected"}
            self._audit(now, remote, "inbox", "answered", "ok", grant, resolutions=len(document["resolutions"]))
            return 200, raw
        if status == 503:
            self._audit(now, remote, "inbox", "unavailable", "store_503", grant)
            return UNAVAILABLE
        if 400 <= status < 500:
            reason = _store_reason(raw, f"store_{status}")
            self._audit(now, remote, "inbox", "refused", f"store:{reason}"[:80], grant, store_status=status)
            return status, {"error": "refused", "reason": reason}
        self._audit(now, remote, "inbox", "failed", f"store_{status}", grant)
        return 502, {"error": "the session store did not answer as expected"}


@dataclass
class WakePort:
    """What the wake listener serves (BROKER_WAKE_PORT): POST /v1/wake, the
    heartbeat's one question (webhook.py), and nothing else. A port of its
    own so that the lab's network policy can let the heartbeat's pods (the
    timer pool) reach this and nothing else of the broker."""
    broker: "Broker"
    WAKE_LIMITS = {"request_seconds": 5.0, "idle_seconds": 3.0, "max_connections": 8, "max_per_source": 4}

    @property
    def log(self):
        return self.broker.log

    def body_limit(self, method: str, target: str) -> int:
        return MAX_BODY_BYTES

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        if target != "/v1/wake":
            return NOT_FOUND
        if method != "POST":
            return NOT_ALLOWED
        return self.broker.wake(headers.get("authorization"), remote, body)


@dataclass
class StopPort:
    """What the stop listener serves (BROKER_STOP_PORT): POST /v1/stop, the
    connections receiver telling this broker, at once, that a founder pulled
    or lifted a business's stop after it changed the stop's entry in Vault
    (docs/connections.md, "Tokens and the stop"). A port of its own so the
    lab's network policy lets the receiver's pod reach this and nothing
    else of the broker; the receiver also shows the stop bell's token
    (BROKER_STOP_TOKEN_FILE, read on every request).

    And POST /v1/github/app, the receiver asking, for a signed-in owner of
    the business it checked (`bromigos connect github`), what the
    business's egress App can read (Broker.github_app): repository names
    and the App's permissions, never a token."""
    broker: "Broker"
    token_file: str = ""
    LIMITS = {"request_seconds": 5.0, "idle_seconds": 3.0, "max_connections": 8, "max_per_source": 4}

    def body_limit(self, method: str, target: str) -> int:
        return 1024

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        if target not in ("/v1/stop", "/v1/github/app", "/v1/github/held"):
            return NOT_FOUND
        if method != "POST":
            return NOT_ALLOWED
        if target == "/v1/github/app":
            return self.broker.github_app(headers.get("authorization"), body, remote, self.token_file)
        if target == "/v1/github/held":
            return self.broker.github_held(headers.get("authorization"), body, remote, self.token_file)
        return self.broker.stop_bell(headers.get("authorization"), body, remote, self.token_file)


def google_noter(book: CredentialBook):
    """The Google desk's note after each account's read or act, into the
    credential book under the account's own name (`google`, `google_<name>`),
    which the Connections list and the shift doctor read."""
    def note(business: str, account: str, reason: str | None) -> None:
        if reason is None:
            book.ok(business, google_book_name(account), "oauth_user")
        elif reason in GOOGLE_SIGN_IN_REASONS:
            book.refused(business, google_book_name(account), "oauth_user", reason)
    return note


@dataclass
class GooglePort:
    """`POST /v1/session/google`, on the grant listener, for a session grant
    (docs/google.md, "During a call"): a ghost at work, live in a call or
    in a scheduled run that holds a grant, reads its business's Google
    Workspace and acts on it, with no wait for a tick. The business and the
    session come from the grant only. Body `{"op", "args", "key"}`: a read
    (`calendar`, `files`, `file`, `meeting`) or an act (google_desk.py ACTS,
    keyed). Every act done is recorded on the grant's session as a
    `ghost.report` the broker builds itself: what was done, to which file
    or event, its size and Google's revision id, with the link, so every
    surface shows "wrote X to Y". The log has the op, ids, kinds, sizes and
    revisions: never a title, an address or a word."""
    desk: SessionDesk
    google: GoogleDesk
    book: CredentialBook = field(default_factory=CredentialBook)
    clock: object = time.time
    log: object = None
    _acts: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    ROUTE = "/v1/session/google"

    def __post_init__(self):
        if self.log is None:
            self.log = log_line
        if self.google.note is None:
            self.google.note = google_noter(self.book)

    def _audit(self, now: float, remote: str, decision: str, reason: str, grant: SessionGrant | None = None, **more) -> None:
        line = {"time": _utc(now), "event": "google", "decision": decision, "reason": reason, "remote": remote, **more}
        if grant is not None:
            line.update(business=grant.business, run_id=grant.run_id, run_attempt=grant.run_attempt)
        self.log(**line)

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        now = self.clock()
        if target != self.ROUTE:
            return NOT_FOUND
        if method != "POST":
            return NOT_ALLOWED
        match = _BEARER_TICKET_RE.fullmatch(headers.get("authorization") or "")
        if match is None:
            self._audit(now, remote, "refused", "no_grant")
            return FORBIDDEN
        grant = self.desk.grants.find(match.group(1), now) if self.desk.config is not None else None
        if grant is None:
            self._audit(now, remote, "refused", "unknown_or_expired_grant")
            return FORBIDDEN
        if grant.business not in self.google.sites:
            self._audit(now, remote, "refused", "no_google_for_business", grant)
            return NOT_FOUND
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        op = data.get("op") if isinstance(data, dict) else None
        args = data.get("args", {}) if isinstance(data, dict) else None
        if not isinstance(data, dict) or set(data) - {"op", "args", "key"} or not isinstance(op, str) or not isinstance(args, dict):
            self._audit(now, remote, "refused", "bad_request", grant)
            return 400, {"error": "bad_request", "reason": "a JSON object {op, args, key}"}
        # The accounts this run may use, fixed when its ticket was made.
        accounts = grant.google or ("default",)
        if op in GOOGLE_READS:
            try:
                answer = self.google.read(grant.business, op, args, accounts)
            except GoogleRefusal as refusal:
                self._audit(now, remote, "refused", refusal.why[:120], grant, op=op)
                return 422, {"error": "refused", "why": refusal.why[:200]}
            except GoogleError as error:
                return self._failed(now, remote, grant, op, error)
            self._audit(self.clock(), remote, "answered", "ok", grant, op=op, accounts=len(accounts),
                        unread=[u["account"] for u in answer.get("unread") or []] or None)
            return 200, {"schema": 1, "op": op, **answer}
        key = data.get("key")
        if not isinstance(key, str) or not _SESSION_KEY_RE.fullmatch(key) or len(key) > 62:
            self._audit(now, remote, "refused", "bad_key", grant, op=op[:40])
            return 400, {"error": "bad_request", "reason": "`key`: 1 to 62 of a-z, 0-9, dot, dash, underscore, starting with a letter or digit"}
        slot = (grant.business, grant.run_id, grant.run_attempt)
        with self._lock:
            if self._acts.get(slot, 0) >= MAX_GOOGLE_ACTS:
                self._audit(now, remote, "refused", "act_limit", grant, op=op[:40])
                return 429, {"error": "limit", "reason": "act_limit", "max": MAX_GOOGLE_ACTS}
        try:
            result = self.google.act(grant.business, op, args, key, f"run-{grant.run_id}.{grant.run_attempt}", accounts)
        except GoogleRefusal as refusal:
            self._audit(now, remote, "refused", refusal.why[:120], grant, op=op[:40], key=key)
            return 422, {"error": "refused", "why": refusal.why[:200]}
        except GoogleError as error:
            return self._failed(now, remote, grant, op, error, key=key)
        repeated = result.pop("repeated", False)
        if not repeated:
            with self._lock:
                self._acts[slot] = self._acts.get(slot, 0) + 1
        recorded = self._record(grant, key, result, now)
        self._audit(self.clock(), remote, "done", "repeated" if repeated else "ok", grant, op=op, key=key, account=result.get("account"), id=str(result.get("id") or "")[:200],
                    mime=result.get("mime"), bytes=result.get("bytes"), revision=result.get("revision"), recorded=recorded)
        return 200, {"schema": 1, "op": op, "result": result, "recorded": recorded, "repeated": repeated}

    def _failed(self, now: float, remote: str, grant: SessionGrant, op: str, error: GoogleError, **more) -> tuple:
        # The desk noted it in the credential book, per account (google_noter).
        self._audit(self.clock(), remote, "failed", error.reason[:60], grant, op=op[:40], google_status=error.status, **more)
        words = {"consent_needed": "the Google connection needs signing in again", "not_signed_in": "the Google connection is not signed in yet",
                 "scope_missing": "the Google sign-in lacks a permission this needs: sign in again and tick every box"}
        return 502, {"error": "google", "reason": error.reason[:60], "say": words.get(error.reason, "Google did not answer as expected")}

    def _record(self, grant: SessionGrant, key: str, result: dict, now: float) -> bool:
        """The act on the grant's session, as a `ghost.report`: who (the
        run), what, where, sizes, revision, and the link."""
        token = self.desk.token()
        if token is None or not self.desk.append_url:
            return False
        what = {"doc_create": "created the document", "doc_section": "wrote a section of", "doc_append": "added to", "folder_create": "created the folder",
                "file_upload": "uploaded", "file_copy": "copied to", "file_rename": "renamed", "file_move": "moved", "file_trash": "moved to the trash",
                "file_restore": "restored from the trash", "share": "shared", "unshare": "stopped sharing", "comment": "commented on",
                "comment_reply": "replied to a comment on", "event_create": "created the event", "event_update": "changed the event",
                "event_cancel": "cancelled the event", "event_respond": "answered the invitation"}.get(result.get("act"), "acted on")
        title = (result.get("title") or result.get("id") or "")[:200]
        size = f", {result['bytes']} bytes" if isinstance(result.get("bytes"), int) and result["bytes"] else ""
        revision = f", revision {result['revision']}" if result.get("revision") else ""
        account = result.get("account")
        who = f" (as the {account} account)" if isinstance(account, str) and account != "default" else ""
        text = f"Google{who}: {what} \"{title}\"{size}{revision}. Undo: Google's version history or trash."[:1000]
        url = result.get("url")
        kind = "google_event" if str(result.get("act", "")).startswith("event_") else "google_file"
        refs = [{"kind": kind, "ref": url}] if isinstance(url, str) and len(url) <= 200 else [{"kind": kind + "_id", "ref": str(result.get("id") or "")[:200]}]
        event = {"type": "ghost.report", "session": {"anchor": grant.anchor, "kind": grant.kind}, "occurred_at": _utc(now),
                 "actor": {"kind": "ghost", "id": f"run-{grant.run_id}.{grant.run_attempt}"},
                 "source": {"adapter": "ghost", "key": f"run/{grant.run_id}.{grant.run_attempt}/g.{key}"}, "class": "work",
                 "payload": {"text": text, "refs": refs, "run_id": int(grant.run_id)}}
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor,
                   "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, _raw = self.desk.send("POST", self.desk.append_url, headers, json.dumps({"schema": 1, "events": [event]}, separators=(",", ":"),
                                                                                          ensure_ascii=True).encode("ascii"), SESSION_STORE_SECONDS)
        except SessionsError:
            return False
        return status in (200, 409)


def gcp_noter(book: CredentialBook):
    """The cloud identity's note after each token it mints, into the
    credential book as `gcp` (docs/gcp.md), which the Connections list and
    the shift doctor read."""
    def note(business: str, reason: str | None) -> None:
        if reason is None:
            book.ok(business, "gcp", "workload_identity")
        else:
            book.refused(business, "gcp", "workload_identity", reason)
    return note


@dataclass
class GcpPort:
    """The company's cloud identity on a session grant (docs/gcp.md), on the
    grant listener:

      POST /v1/session/gcp/token  {"command": [gcloud's arguments]}
           -> {"token", "expires_at", "project", "group", "verb"}: a read-only
              token of 15 minutes for that one read command, when the company
              lets its agents run gcloud (scripts/gcloud-wrap);
      POST /v1/session/gcp/act    {"verb", "target", "args", "key"}
           -> what was done (gcp.py VERBS): an operational write, recorded on
              the grant's session, or a typed read.

    The business and the session come from the grant only. At most
    MAX_GCP_TOKENS tokens and MAX_GCP_ACTS acts a grant, beside the company's
    own cap per day. The log has the group and verb, the act and its target:
    never a token, a resource's words or a log line."""
    desk: SessionDesk
    cloud: "gcp.GcpDesk"
    clock: object = time.time
    log: object = None
    _uses: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    ROUTES = ("/v1/session/gcp/token", "/v1/session/gcp/act")

    def __post_init__(self):
        if self.log is None:
            self.log = log_line

    def _audit(self, now: float, remote: str, decision: str, reason: str, grant: SessionGrant | None = None, **more) -> None:
        line = {"time": _utc(now), "event": "gcp_grant", "decision": decision, "reason": reason, "remote": remote, **more}
        if grant is not None:
            line.update(business=grant.business, run_id=grant.run_id, run_attempt=grant.run_attempt)
        self.log(**line)

    def _take(self, grant: SessionGrant, kind: str, most: int) -> bool:
        slot = (grant.business, grant.run_id, grant.run_attempt, kind)
        with self._lock:
            if self._uses.get(slot, 0) >= most:
                return False
            self._uses[slot] = self._uses.get(slot, 0) + 1
            return True

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        now = self.clock()
        if target not in self.ROUTES:
            return NOT_FOUND
        if method != "POST":
            return NOT_ALLOWED
        match = _BEARER_TICKET_RE.fullmatch(headers.get("authorization") or "")
        grant = self.desk.grants.find(match.group(1), now) if match is not None and self.desk.config is not None else None
        if grant is None:
            self._audit(now, remote, "refused", "unknown_or_expired_grant" if match else "no_grant")
            return FORBIDDEN
        if grant.business not in self.cloud.sites:
            self._audit(now, remote, "refused", "no_gcp_for_business", grant)
            return NOT_FOUND
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        actor = f"run-{grant.run_id}.{grant.run_attempt}"
        try:
            if target.endswith("/token"):
                if not isinstance(data, dict) or set(data) != {"command"}:
                    return 400, {"error": "bad_request", "reason": "a JSON object {command: [gcloud's arguments]}"}
                if not self._take(grant, "token", MAX_GCP_TOKENS):
                    self._audit(now, remote, "refused", "token_limit", grant)
                    return 429, {"error": "limit", "reason": "token_limit", "max": MAX_GCP_TOKENS}
                answer = self.cloud.client_token(grant.business, data["command"], actor)
                self._audit(self.clock(), remote, "answered", "ok", grant, group=answer["group"], verb=answer["verb"])
                return 200, {"schema": 1, **answer}
            if not isinstance(data, dict) or set(data) - {"verb", "target", "args", "key"} or not isinstance(data.get("verb"), str):
                return 400, {"error": "bad_request", "reason": "a JSON object {verb, target, args, key}"}
            verb = data["verb"]
            if verb in gcp.WRITE_VERBS and not self._take(grant, "act", MAX_GCP_ACTS):
                self._audit(now, remote, "refused", "act_limit", grant, verb=verb)
                return 429, {"error": "limit", "reason": "act_limit", "max": MAX_GCP_ACTS}
            key = data.get("key", "")
            key = f"{actor}.{key}" if isinstance(key, str) and key else ""
            result = self.cloud.act(grant.business, verb, data.get("target", ""), data.get("args", {}), actor, key)
        except gcp.GcpRefused as refused:
            self._audit(now, remote, "refused", refused.why[:120], grant)
            return 422, {"error": "refused", "why": refused.why[:400]}
        except gcp.GcpUnavailable as unavailable:
            self._audit(self.clock(), remote, "failed", unavailable.reason, grant)
            return (404 if unavailable.reason in ("held", "not_configured", "no_client_tokens") else 502), {
                "error": "gcp", "reason": unavailable.reason, "say": unavailable.say[:300]}
        recorded = self._record(grant, result, now) if verb in gcp.WRITE_VERBS and not result.get("repeated") else False
        self._audit(self.clock(), remote, "done", "ok", grant, verb=verb, status=result.get("status"), recorded=recorded)
        return 200, {"schema": 1, "result": result, "recorded": recorded}

    def _record(self, grant: SessionGrant, result: dict, now: float) -> bool:
        """The act on the grant's session, as a `ghost.report`."""
        token = self.desk.token()
        if token is None or not self.desk.append_url:
            return False
        text = f"Google Cloud: {result.get('did')}."[:1000]
        event = {"type": "ghost.report", "session": {"anchor": grant.anchor, "kind": grant.kind}, "occurred_at": _utc(now),
                 "actor": {"kind": "ghost", "id": f"run-{grant.run_id}.{grant.run_attempt}"},
                 "source": {"adapter": "ghost", "key": f"run/{grant.run_id}.{grant.run_attempt}/gcp.{hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:16]}"},
                 "class": "work", "payload": {"text": text, "refs": [{"kind": "gcp_act", "ref": f"{result.get('verb')}:{result.get('target')}"[:200]}], "run_id": int(grant.run_id)}}
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": grant.business, "Session-Anchor": grant.anchor,
                   "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, _raw = self.desk.send("POST", self.desk.append_url, headers, json.dumps({"schema": 1, "events": [event]}, separators=(",", ":"),
                                                                                          ensure_ascii=True).encode("ascii"), SESSION_STORE_SECONDS)
        except SessionsError:
            return False
        return status in (200, 409)


@dataclass
class GrantPort:
    """What the fifth listener serves: the media grant's routes and the
    session grant's, and nothing else. Each grant opens its own routes only:
    a media grant is unknown to the session routes, and the other way round.
    `google`: the session grant's Google route (docs/google.md), when set."""
    media: MediaPort
    session: SessionPort
    google: GooglePort | None = None
    cloud: "GcpPort | None" = None

    @property
    def log(self):
        return self.media.log

    def body_limit(self, method: str, target: str) -> int:
        if self.google is not None and target == GooglePort.ROUTE:
            return MAX_GOOGLE_BODY_BYTES
        if self.cloud is not None and target in GcpPort.ROUTES:
            return MAX_GCP_BODY_BYTES
        if target.split("?", 1)[0].startswith("/v1/session/"):
            return self.session.body_limit(method, target)
        return self.media.body_limit(method, target)

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        if self.google is not None and target == GooglePort.ROUTE:
            return self.google.handle(method, target, headers, remote, body)
        if self.cloud is not None and target in GcpPort.ROUTES:
            return self.cloud.handle(method, target, headers, remote, body)
        if target.split("?", 1)[0].startswith("/v1/session/"):
            return self.session.handle(method, target, headers, remote, body)
        return self.media.handle(method, target, headers, remote, body)


@dataclass(frozen=True)
class Ticket:
    """What a ticket is for. The ticket itself is not kept: its hash is the
    key this record is stored under."""
    business: str
    account: int
    run_id: str
    run_attempt: str
    workflow: str
    purpose: str
    expires_at: float
    # The session store's anchor of the run's work, as the trusted ticket
    # job sent it (from the run's inputs); "" when it sent none. The session
    # grant is bound to it (docs/media.md, "The session grant").
    session_anchor: str = ""
    # The repository (<org>/<name>, of the control repository's own
    # organisation) and issue the run works on, as the trusted ticket job
    # sent them (from the run's inputs); "" and 0 when it sent none. The
    # egress grant is bound to them (egress.py; docs/security.md, "The
    # egress grant").
    repository: str = ""
    issue: int = 0
    # How many acts the run's session grant may ask for (docs/tools.md), as
    # the trusted ticket job sent it from the run's input `create_acts`,
    # which the planner sets only for a ticket a person allowed it on. 0:
    # none, the default.
    acts: int = 0
    # The Google accounts the run's session grant may use (docs/google.md,
    # "Several accounts"), resolved when the ticket was made: every account
    # the business connected for its agents (and, for the meeting agent,
    # those kept for it), narrowed by the ticket job's `google` when it sent
    # one. () when the business has no Google: the default account only.
    google: tuple = ()


def _state_accounts(value) -> tuple:
    """A grant's Google accounts read back from the state file: a list of
    names (none for a state file from before them), or ValueError."""
    if value in (None, []):
        return ()
    accounts = parse_google_accounts(value)
    if accounts is None:
        raise ValueError("not Google accounts")
    return accounts


def _ticket_hash(ticket: str) -> str:
    return hashlib.sha256(ticket.encode("ascii")).hexdigest()


def _state_hex64(value) -> str:
    """A key read back from the state file: a SHA-256 in hex, or ValueError."""
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("not a hash")
    return value


def _state_hex32(value) -> str:
    """A request id read back from the state file, or ValueError."""
    if not isinstance(value, str) or not _HEX32_RE.fullmatch(value):
        raise ValueError("not a request id")
    return value


def _state_events(data: dict) -> dict:
    """A session grant's events read back from the state file: key ->
    (route, digest, None, when it was built). The event is built again
    from a retry's own body (SessionGrants.event_for)."""
    if not isinstance(data, dict) or len(data) > MAX_STATE_EVENTS:
        raise ValueError("not a grant's events")
    out = {}
    for key, held in data.items():
        if not (isinstance(key, str) and _SESSION_KEY_RE.fullmatch(key)) or not isinstance(held, list) or len(held) != 3:
            raise ValueError("not an event")
        route, digest, at = held
        if not (isinstance(route, str) and re.fullmatch(r"[a-z_]{1,20}", route)) or not (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError("not an event")
        out[key] = (route, digest, None, _state_number(at))
    return out


def _state_number(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("not a number")
    return float(value)


def _state_text(value, limit: int = 300) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError("not a short text")
    return value


class Memory:
    """What the broker remembers, all of it in this process:

      * which identity tokens were answered (by `jti`), until each has
        expired, plus a margin;
      * which (repository, run, attempt, purpose) already had a ticket, for
        as long as a job of that attempt could still be running: one ticket
        each, whether or not it was ever redeemed;
      * the live tickets, by hash, until redeemed or expired.

    With the state file (state.py) all three survive a restart, but for the
    last second or so of changes; without it a restart forgets them. A
    ticket that is not here is refused, and a redeemed ticket (deleted here)
    never comes back unless it was redeemed in that last second."""

    def __init__(self, max_entries: int = MAX_REPLAY_ENTRIES):
        self._lock = threading.Lock()
        self._tokens: dict = {}
        self._issued: dict = {}
        self._tickets: dict = {}
        self._max = max_entries
        self._swept_at = -math.inf

    def _sweep(self, now: float) -> None:
        if now - self._swept_at >= 60:
            self._tokens = {k: until for k, until in self._tokens.items() if until > now}
            self._issued = {k: until for k, until in self._issued.items() if until > now}
            self._tickets = {k: t for k, t in self._tickets.items() if t.expires_at > now}
            self._swept_at = now

    def issue(self, jti: str, jti_until: float, run: tuple, run_until: float, ticket: Ticket, now: float) -> tuple:
        """(the new ticket, None), or (None, why not)."""
        with self._lock:
            self._sweep(now)
            if self._tokens.get(jti, -math.inf) > now:
                return None, "replayed_token"
            if self._issued.get(run, -math.inf) > now:
                return None, "ticket_already_issued"
            if len(self._tokens) + len(self._issued) + len(self._tickets) >= self._max:
                return None, "memory_full"
            value = secrets.token_urlsafe(32)
            self._tokens[jti] = jti_until
            self._issued[run] = run_until
            self._tickets[_ticket_hash(value)] = ticket
            return value, None

    def snapshot(self, now: float) -> dict:
        """What survives a restart (state.py): the answered tokens' `jti`, the
        run attempts that had a ticket, and each live ticket's hash and what
        it is for, each with its expiry. Never a ticket."""
        with self._lock:
            return {
                "tokens": {jti: until for jti, until in self._tokens.items() if until > now},
                "issued": [[*run, until] for run, until in self._issued.items() if until > now],
                "tickets": {key: {"business": t.business, "account": t.account, "run_id": t.run_id, "run_attempt": t.run_attempt, "workflow": t.workflow,
                                  "purpose": t.purpose, "expires_at": t.expires_at, "session_anchor": t.session_anchor, "repository": t.repository,
                                  "issue": t.issue, "acts": t.acts, "google": list(t.google)}
                            for key, t in self._tickets.items() if t.expires_at > now},
            }

    def restore(self, data: dict, now: float) -> int:
        """Read back what `snapshot` wrote, dropping what has expired. Returns
        how many entries came back."""
        tokens = {_state_text(jti, 200): _state_number(until) for jti, until in (data.get("tokens") or {}).items() if _state_number(until) > now}
        issued = {}
        for row in data.get("issued") or []:
            if not isinstance(row, list) or len(row) != 5:
                raise ValueError("not a run")
            if _state_number(row[4]) > now:
                issued[(row[0], _state_text(row[1], 40), _state_text(row[2], 10), _state_text(row[3], 40))] = _state_number(row[4])
        tickets = {}
        for key, t in (data.get("tickets") or {}).items():
            if _state_number(t["expires_at"]) <= now:
                continue
            if isinstance(t["account"], bool) or not isinstance(t["account"], int) or isinstance(t["issue"], bool) or not isinstance(t["issue"], int):
                raise ValueError("not a ticket")
            tickets[_state_hex64(key)] = Ticket(_state_text(t["business"], 60), t["account"], _state_text(t["run_id"], 40), _state_text(t["run_attempt"], 10), _state_text(t["workflow"], 200),
                                          _state_text(t["purpose"], 40), _state_number(t["expires_at"]), _state_text(t["session_anchor"]), _state_text(t["repository"], 200), t["issue"],
                                          max(0, min(MAX_GHOST_ACTS, int(_state_number(t.get("acts", 0))))), _state_accounts(t.get("google", [])))
        with self._lock:
            self._tokens.update(tokens)
            self._issued.update(issued)
            self._tickets.update(tickets)
        return len(tokens) + len(issued) + len(tickets)

    def redeem(self, value: str, now: float) -> tuple:
        """(what the ticket was for, None) and the ticket is gone; or
        (None, why not). Looking a ticket up spends it, whatever follows."""
        with self._lock:
            ticket = self._tickets.pop(_ticket_hash(value), None)
        if ticket is None:
            return None, "unknown_or_used_ticket"
        if ticket.expires_at <= now:
            return None, "expired_ticket"
        return ticket, None


@dataclass(frozen=True)
class ObserveConfig:
    prometheus: str
    businesses: tuple
    queries: dict  # name -> PromQL, in order


def parse_observe_config(text: str, businesses) -> ObserveConfig:
    """BROKER_OBSERVE_CONFIG: {"prometheus": "http://...", "businesses":
    [names], "queries": {name: PromQL}}. Strict: unknown keys, an unknown
    business, a bad name or an oversized query are errors."""
    try:
        data = _json_object(text.encode("utf-8"))
    except ValueError as error:
        raise ConfigError(f"observe configuration: {error}") from error
    _only(data, ("prometheus", "businesses", "queries"), "observe")
    url = data.get("prometheus")
    if not isinstance(url, str) or not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?", url):
        raise ConfigError("`observe.prometheus` is an http(s) address with no path")
    names = data.get("businesses")
    if not isinstance(names, list) or not names or any(not isinstance(n, str) or n not in businesses for n in names) or len(set(names)) != len(names):
        raise ConfigError("`observe.businesses` lists businesses of the configuration, at least one, each once")
    queries = data.get("queries")
    if not isinstance(queries, dict) or not 1 <= len(queries) <= MAX_OBSERVE_QUERIES:
        raise ConfigError(f"`observe.queries` maps 1 to {MAX_OBSERVE_QUERIES} names to queries")
    for name, query in queries.items():
        if not _OBSERVE_NAME_RE.fullmatch(name) or not isinstance(query, str) or not 1 <= len(query) <= MAX_OBSERVE_QUERY_CHARS:
            raise ConfigError(f"`observe.queries.{name[:40]}`: a lower-case name, and a query of 1 to {MAX_OBSERVE_QUERY_CHARS} characters")
    return ObserveConfig(url.rstrip("/"), tuple(names), dict(queries))


def _prometheus_get(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "agent-broker"})
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            raise OSError(f"status {response.status}")
        return response.read(MAX_OBSERVE_ANSWER_BYTES + 1)


def shape_series(raw: bytes) -> list | None:
    """Prometheus's answer to an instant query, as [{"labels", "value"}],
    capped; None if it is not one."""
    if len(raw) > MAX_OBSERVE_ANSWER_BYTES:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or data.get("status") != "success" or not isinstance(data.get("data"), dict):
        return None
    if data["data"].get("resultType") not in ("vector", "scalar"):
        return None
    result = data["data"].get("result")
    if data["data"]["resultType"] == "scalar":
        result = [{"metric": {}, "value": result}]
    if not isinstance(result, list):
        return None
    out = []
    for item in result[:MAX_OBSERVE_SERIES]:
        if not isinstance(item, dict) or not isinstance(item.get("metric"), dict) or not isinstance(item.get("value"), list) or len(item["value"]) != 2:
            continue
        try:
            value = float(item["value"][1])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        labels = {}
        for key, label in sorted(item["metric"].items()):
            if key == "__name__" or not isinstance(key, str) or not _LABEL_NAME_RE.fullmatch(key) or not isinstance(label, str):
                continue
            if len(labels) >= MAX_OBSERVE_LABELS:
                break
            labels[key] = label[:MAX_OBSERVE_LABEL_CHARS]
        out.append({"labels": labels, "value": value})
    return out


@dataclass
class ObserveDesk:
    """The broker's side of the lab's numbers: the configuration, how to
    ask Prometheus, and when each business last asked."""
    config: ObserveConfig | None = None
    get: object = _prometheus_get
    clock: object = time.monotonic
    _last: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def admit(self, business: str, now: float) -> bool:
        with self._lock:
            held = self._last.get(business)
            if held is not None and 0 <= now - held < OBSERVE_MIN_INTERVAL_SECONDS:
                return False
            self._last[business] = now
            return True

    def run(self) -> dict:
        results = {}
        start = self.clock()
        for name, query in self.config.queries.items():
            remaining = OBSERVE_TOTAL_SECONDS - (self.clock() - start)
            if remaining <= 1:
                results[name] = {"status": "error", "reason": "out_of_time"}
                continue
            url = f"{self.config.prometheus}/api/v1/query?query={urllib.parse.quote(query, safe='')}"
            try:
                series = shape_series(self.get(url, min(OBSERVE_QUERY_SECONDS, remaining)))
            except (OSError, ValueError) as error:
                results[name] = {"status": "error", "reason": type(error).__name__[:40]}
                continue
            results[name] = {"status": "ok", "series": series} if series is not None else {"status": "error", "reason": "not_an_instant_vector"}
        return results


class UsedTokens:
    """The tick's identity tokens (by `jti`) that left a feed or were used
    on the lead's routes, each until it has expired, plus a margin: one use
    each, across the feed and the lead's routes together. Apart from the
    tickets' memory (`Memory`), so that nothing sent to these routes can use
    up the room that keeps tickets from being issued twice. At most
    MAX_LEAD_SEEN tokens; when full, a new one is refused."""

    def __init__(self, max_entries: int = MAX_LEAD_SEEN):
        self._lock = threading.Lock()
        self._until: dict = {}
        self._max = max_entries

    def __len__(self) -> int:
        with self._lock:
            return len(self._until)

    def _sweep(self, now: float) -> None:
        self._until = {token: until for token, until in self._until.items() if until > now}

    def seen(self, jti: str, now: float) -> bool:
        with self._lock:
            self._sweep(now)
            return jti in self._until

    def take(self, jti: str, until: float, now: float) -> bool:
        """This token's one use: True, and it is remembered; or False (used
        before, or the memory is full)."""
        with self._lock:
            self._sweep(now)
            if jti in self._until or len(self._until) >= self._max:
                return False
            self._until[jti] = until
            return True


class Feeds:
    """The newest status feed of each business, in this process and nowhere
    else: no file, no database. A restart forgets them all; until a tick
    has come by again, readers are told there is none.

    Written by the broker (POST /v1/feed on the main listener) and read by
    the readers' listener. The text kept is the one `parse_feed` made.

    It also holds the memory of used identity tokens (`tokens`) that the
    feed route and the lead's routes share: a token leaves one feed, or is
    used once on the lead's routes, not both. A token is remembered here
    only when its feed was kept, and a feed is kept at most once per
    business and interval, so the feed adds a few entries per business and
    no more."""

    def __init__(self, min_interval: float = FEED_MIN_INTERVAL_SECONDS):
        self._lock = threading.Lock()
        self._latest: dict = {}
        self.tokens = UsedTokens()
        self._min_interval = min_interval

    def store(self, business: str, text: str, now: float, jti: str = "", jti_until: float = -math.inf) -> str | None:
        """Keep this feed as the business's newest. None, or why not (and
        then nothing is kept and nothing remembered): this identity token
        was used already, or the business's last feed arrived less than the
        interval ago. One step, under one lock."""
        with self._lock:
            if jti and self.tokens.seen(jti, now):
                return "replayed_token"
            held = self._latest.get(business)
            if held is not None and 0 <= now - held[0] < self._min_interval:
                return "too_soon"
            if jti and not self.tokens.take(jti, jti_until, now):
                return "replayed_token"
            self._latest[business] = (now, text)
            return None

    def latest(self, business: str) -> tuple | None:
        """(when it came, the feed as a mapping) of the business's newest
        feed, or None: for the connections' `fleet` row."""
        with self._lock:
            held = self._latest.get(business)
        if held is None:
            return None
        try:
            feed = json.loads(held[1])
        except ValueError:
            return None
        return (held[0], feed) if isinstance(feed, dict) else None

    def document(self, business: str | None = None) -> bytes:
        """What a reader gets: every business's newest feed, or one
        business's, by name. A business with none yet is simply not in the
        list."""
        with self._lock:
            held = sorted((name, at, text) for name, (at, text) in self._latest.items() if business is None or name == business)
        entries = ",".join(f'{{"business":{json.dumps(name)},"received_at":{json.dumps(_utc(at))},"feed":{text}}}' for name, at, text in held)
        return f'{{"schema":{MIRROR_SCHEMA},"feeds":[{entries}]}}'.encode("ascii")


# ------------------------------------------------------------------ the broker

def _utc(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_print_lock = threading.Lock()


def log_line(**fields) -> None:
    line = json.dumps(fields, separators=(",", ":"), sort_keys=True)
    with _print_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


FORBIDDEN = (403, {"error": "forbidden"})
NOT_FOUND = (404, {"error": "not found"})
UNAVAILABLE = (503, {"error": "unavailable"})
NOT_ALLOWED = (405, {"error": "method not allowed"})
BAD_FEED = (400, {"error": "bad request"})
TOO_MANY = (429, {"error": "too many requests"})
TOO_LARGE = (413, {"error": "body too large"})
PLANE_FAILED = (502, {"error": "plane did not answer as expected"})
LINEAR_FAILED = (502, {"error": "linear did not answer as expected"})


@dataclass
class Broker:
    settings: Settings
    accounts_dir: str
    jwks: Jwks
    clock: object = time.time
    log: object = log_line
    memory: Memory = field(default_factory=Memory)
    feeds: Feeds = field(default_factory=Feeds)
    lead: LeadQueue = field(default_factory=LeadQueue)
    plane: PlaneDesk = field(default_factory=PlaneDesk)
    media: MediaDesk = field(default_factory=MediaDesk)
    linear: LinearDesk = field(default_factory=LinearDesk)
    sessions: SessionsRelay = field(default_factory=SessionsRelay)
    ghost_sessions: "SessionDesk" = field(default_factory=lambda: SessionDesk())
    egress: EgressDesk = field(default_factory=EgressDesk)
    # The events App's files (BROKER_EVENTS_APP_DIR), for `github_held`'s
    # `kind: events`; '' when the lab gives none.
    events_app_dir: str = ""
    # The lab's pin bot (labpins.py; docs/lab-pins.md): its two tokens a
    # round, by the pin workflow's identity token. No configuration: 404.
    lab_pins: "labpins_module.LabPinsDesk" = field(default_factory=lambda: labpins_module.LabPinsDesk())
    # The sandbox caches' store (cache.py; docs/caches.md): its writer key
    # stays here, and only cache.yml's jobs ask, by their identity token.
    cache: CacheDesk = field(default_factory=CacheDesk)
    observe_desk: ObserveDesk = field(default_factory=ObserveDesk)
    # A business's own admin system, aggregates only (admin.py; docs/admin.md).
    admin: AdminDesk = field(default_factory=AdminDesk)
    # A business's Google Workspace (google_desk.py; docs/google.md).
    google: GoogleDesk = field(default_factory=GoogleDesk)
    # Its mailboxes, read for the lead's mail keeper alone, on the lead's
    # port (mail_desk.py; docs/mail.md): the same accounts and tokens.
    mail: MailDesk | None = None
    # A business's acts through its own product, under its founders' budget
    # (acts.py; docs/tools.md). Its ledger is opened by main() in the state
    # directory; without one, every act is refused.
    acts: ActDesk = field(default_factory=ActDesk)
    # The Claude tokens' state (credentials.py): when each was last handed
    # out, and when one could not be. Plane's and Linear's are their desks'.
    book: CredentialBook = field(default_factory=CredentialBook)
    # Holds on Claude accounts that hit a usage limit (holds.py): what this
    # broker's ticks reported, and what its peer brokers hold.
    holds: Holds = field(default_factory=Holds)
    # How many tracker items each business was given today (both trackers),
    # and how many parts of items the lead split, on their own allowance.
    creates: CreateBudget = field(default_factory=CreateBudget)
    part_creates: CreateBudget = field(default_factory=lambda: CreateBudget(MAX_PART_CREATES_PER_DAY))
    # Plane's doorbell (webhook.py): rung by the webhook listener, asked by
    # the heartbeat (`wake`).
    wakes: Wakes = field(default_factory=Wakes)
    # VECTOR's desk's tickets while the call is on (desktickets.py).
    desk_tickets: DeskTickets = field(default_factory=DeskTickets)
    # The desk started and stopped from the app (deskstarter.py), set by
    # main() for the businesses whose `desk_starter` is on; None: a desk run
    # that names a start request gets no ticket.
    desk_starter: object = None
    # The event bus's tickets for alerts (eventtickets.py), and its router
    # (relay.py `Router`), set by main() when the bus is configured; None
    # records nothing of what the tick reports.
    event_tickets: EventTickets = field(default_factory=EventTickets)
    event_router: object = None
    # The founders' notices out to Slack or Discord (notify.py), when the
    # lab configures it; None otherwise.
    notify: object = None
    # What a business's runs spent, from the lab's trace store
    # (tracesread.py; agents docs/schedules.md "Model costs and quality"),
    # when the lab configures it; None otherwise (the route answers 404).
    traces: object = None
    # Each company's own Google Cloud identity (gcp.py; docs/gcp.md).
    gcp: "gcp.GcpDesk" = field(default_factory=lambda: gcp.GcpDesk())

    def __post_init__(self):
        # Each Google account's reads and acts in the credential book, by its own name.
        if self.google.note is None:
            self.google.note = google_noter(self.book)
        # The control repository is a shell's only when it is a work repository too.
        if self.egress.held_back is None:
            self.egress.held_back = self.control_held_back
        # The cloud identity's uses and refusals in the credential book, as `gcp`.
        if self.gcp.note is None:
            self.gcp.note = gcp_noter(self.book)

    def body_limit(self, method: str, target: str) -> int:
        """How large a body this request may have: a feed is a document,
        the tick's report on the lead's requests a short list, everything
        else names a purpose at most."""
        if (method, target) == ("POST", "/v1/feed"):
            return MAX_FEED_BYTES
        if method == "POST" and target in ("/v1/cache/status", "/v1/cache/upload", "/v1/cache/commit"):
            return cache_module.MAX_CACHE_BODY
        if (method, target) in (("POST", "/v1/lead/results"), ("POST", "/v1/desk/results"), ("POST", "/v1/events/results")):
            return MAX_LEAD_RESULTS_BYTES
        if (method, target) == ("POST", "/v1/holds"):
            return MAX_HOLDS_REPORT_BYTES
        if (method, target) in (("POST", "/v1/plane/items"), ("POST", "/v1/linear/items")):
            return MAX_PLANE_ITEMS_REQUEST_BYTES
        if (method, target) in (("POST", "/v1/plane/updates"), ("POST", "/v1/linear/updates")):
            return MAX_PLANE_UPDATES_BYTES
        if (method, target) in (("POST", "/v1/plane/snapshot"), ("POST", "/v1/linear/snapshot"), ("POST", "/v1/plane/index"), ("POST", "/v1/linear/index"),
                                ("POST", "/v1/traces/costs")):
            return MAX_SNAPSHOT_REQUEST_BYTES
        if (method, target) == ("POST", "/v1/hub/mirror"):
            return MAX_MIRROR_BYTES
        if (method, target) == ("POST", "/v1/traces/scores"):
            return MAX_TRACE_SCORES_BYTES
        if (method, target) == ("POST", "/v1/admin/act"):
            return MAX_ADMIN_ACT_BYTES
        if (method, target) in (("POST", "/v1/plane/create"), ("POST", "/v1/linear/create")):
            return MAX_CREATE_BYTES
        if (method, target) == ("POST", "/v1/sessions/notes"):
            return MAX_NOTES_BYTES
        if (method, target) == ("POST", "/v1/sessions/steers"):
            return MAX_STEERS_BYTES
        if (method, target) == ("POST", "/v1/sessions/diffs"):
            return MAX_DIFFS_BYTES
        if (method, target) == ("POST", "/v1/sessions/ledger"):
            return MAX_LEDGER_BYTES
        if (method, target) == ("POST", "/v1/sessions/ledger/read"):
            return MAX_LEDGER_READ_BYTES
        if (method, target) == ("POST", "/v1/sessions/runs"):
            return MAX_RUNS_BYTES
        if (method, target) == ("POST", "/v1/sessions/runs/read"):
            return MAX_RUNS_READ_BYTES
        if (method, target) == ("POST", "/v1/sessions/job-posts"):
            return MAX_JOB_POSTS_BYTES
        if (method, target) == ("POST", "/v1/sessions/work-posts"):
            return MAX_WORK_POSTS_BYTES
        if (method, target) == ("POST", "/v1/sessions/edges"):
            return MAX_EDGES_BYTES
        if (method, target) == ("POST", "/v1/sessions/links"):
            return MAX_LINKS_BYTES
        if (method, target) == ("POST", "/v1/sessions/events"):
            return MAX_SESSIONS_BYTES
        if (method, target) == ("POST", "/v1/sessions/held"):
            return MAX_HELD_BYTES
        if (method, target) == ("POST", "/v1/admin/fingerprint"):
            return MAX_FINGERPRINT_BYTES
        if (method, target) == ("POST", "/v1/schedule/digest"):
            return MAX_SCHEDULE_DIGEST_BYTES
        if (method, target) == ("POST", "/v1/schedule/feedback"):
            return MAX_SCHEDULE_FEEDBACK_BYTES
        if (method, target) == ("POST", "/v1/google/read"):
            return MAX_GOOGLE_READ_BYTES
        return MAX_BODY_BYTES

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        if target == "/healthz":
            # `started_at`: when this process started, to the second. A work
            # run's last job compares it with its model jobs' times: a
            # restart while one ran lost that job's grants and tickets, which
            # live in memory (scripts/work.py `broker_restart_during`).
            # `previous_stop`: how the process before this one ended
            # (RESTART_CAUSES; `read_previous_stop`), the restart's cause on
            # the refund lines and in the shift doctor's count (the related change).
            # `feed_max_bytes`: the largest feed this broker takes
            # (MAX_FEED_BYTES); the tick's mirror step cuts its copy to it
            # (scripts/feed_mirror.py; the related change).
            return ((200, {"status": "ok", "started_at": STARTED_AT, "previous_stop": PREVIOUS_STOP, "feed_max_bytes": MAX_FEED_BYTES}) if method == "GET"
                    else (405, {"error": "method not allowed"}))
        if target == "/v1/feed":
            # Leaving a feed, and nothing else: it is read on the readers'
            # listener, which the callers of this one cannot reach.
            if method != "POST":
                return NOT_ALLOWED
            return self.feed(headers.get("authorization"), body, remote)
        if target == "/v1/ticket":
            if method != "POST":
                return 405, {"error": "method not allowed"}
            return self.ticket(headers.get("authorization"), body, remote)
        if target == "/v1/redeem":
            if method != "POST":
                return 405, {"error": "method not allowed"}
            return self.redeem(headers.get("authorization"), remote)
        # The tick's side of the lead. The lead's own side is on its port.
        if target == "/v1/lead/pending":
            return self.lead_pending(headers.get("authorization"), remote) if method == "GET" else NOT_ALLOWED
        if target == "/v1/lead/results":
            return self.lead_results(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The tick's limit reports: holds on its Claude accounts, which every
        # business that shares one obeys (holds.py; docs/accounts.md).
        if target == "/v1/holds":
            return self.account_holds(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The tick's side of VECTOR's desk's tickets while the call is on (desktickets.py).
        if target == "/v1/desk/tickets":
            return self.desk_tickets_pending(headers.get("authorization"), remote) if method == "POST" else NOT_ALLOWED
        if target == "/v1/desk/results":
            return self.desk_tickets_results(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The tick's side of the event bus's tickets for alerts (eventtickets.py; docs/events.md).
        if target == "/v1/events/tickets":
            return self.event_tickets_pending(headers.get("authorization"), remote) if method == "POST" else NOT_ALLOWED
        if target == "/v1/events/results":
            return self.event_tickets_results(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The tick's way to its business's Plane (docs/plane.md).
        if target == "/v1/plane/items":
            return self.plane_items(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        if target == "/v1/plane/updates":
            return self.plane_updates(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # And to its Linear (docs/linear.md): the same, by the same token.
        if target == "/v1/linear/items":
            return self.linear_items(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        if target == "/v1/linear/updates":
            return self.linear_updates(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # New items in either, by the same token (docs/tickets.md, "Creating items").
        if target == "/v1/plane/create":
            return self._create("plane", self.plane, PlaneError, PLANE_FAILED, headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        if target == "/v1/linear/create":
            return self._create("linear", self.linear, LinearError, LINEAR_FAILED, headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The tick's way to the session store (docs/sessions.md).
        if target == "/v1/sessions/events":
            return self.sessions_events(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # An owners-only job's digest, from its run's own job, into the session store (docs/schedules.md, "Owners only").
        if target == "/v1/schedule/digest":
            return self.schedule_digest(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # A scheduled job's window of the owners' feedback, read only, by the observe job's identity (docs/schedules.md, "The roadmap planner").
        if target == "/v1/schedule/feedback":
            return self.schedule_feedback(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # Whether a job's named admin reads changed, as hashes (docs/schedules.md, "Starting on an event").
        if target == "/v1/admin/fingerprint":
            return self.admin_fingerprint(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # Which ledger lines the store holds already, so the tick sends only new ones (docs/sessions.md, "Held lines").
        if target == "/v1/sessions/held":
            return self.sessions_held(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # A person's choices on cards, for the tick to carry out (docs/sessions.md, "Choices").
        if target in ("/v1/sessions/choices", "/v1/sessions/choices/outcome", "/v1/sessions/questions"):
            return self.sessions_choices(target, headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # Messages between ghosts, into the receivers' mailboxes (docs/sessions.md).
        if target == "/v1/sessions/notes":
            return self.sessions_notes(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # An allowed actor's comments on tickets, as steers to the work (docs/sessions.md).
        if target == "/v1/sessions/steers":
            return self.sessions_steers(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # What each scheduled run did, into the company's jobs channel (docs/sessions.md, "The jobs channel").
        if target == "/v1/sessions/diffs":
            return self.sessions_diffs(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The engine's ledgers in the store, and a read of them back (docs/sessions.md, "The ledgers in the store").
        if target in ("/v1/sessions/ledger", "/v1/sessions/ledger/read"):
            return self.sessions_ledger(target, headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The control repository's completed runs and their jobs, kept once (docs/sessions.md, "Runs kept once").
        if target in ("/v1/sessions/runs", "/v1/sessions/runs/read"):
            return self.sessions_runs(target, headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        if target == "/v1/sessions/job-posts":
            return self.sessions_job_posts(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The ghosts' work, as conversation in the company's line channels (docs/sessions.md, "Work in the channels").
        if target == "/v1/sessions/work-posts":
            return self.sessions_work_posts(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # What each card waits on, blocks, is part of, came from and was handed off from (docs/sessions.md, "Card edges").
        if target == "/v1/sessions/edges":
            return self.sessions_edges(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # What relates to what in the company's graph: a pull request and its ticket, a ticket and its tracker item (docs/sessions.md, "Links").
        if target == "/v1/sessions/links":
            return self.sessions_links(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # A scheduled job's read-only view of its tracker (docs/schedules.md,
        # `tracker-read`), by the observe job's identity like the lab's numbers.
        if target in ("/v1/plane/meeting", "/v1/linear/meeting"):
            kind = target.split("/")[2]
            desk, error_type, failed = (self.plane, PlaneError, PLANE_FAILED) if kind == "plane" else (self.linear, LinearError, LINEAR_FAILED)
            return self._meeting(kind, desk, error_type, failed, headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # A business's model usage from the trace store (tracesread.py), by the observe job's identity.
        if target == "/v1/traces/costs":
            return self.traces_costs(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The work runs' quality scores, on their traces (tracesread.py), by the observe job's identity.
        if target == "/v1/traces/scores":
            return self.traces_scores(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        if target == "/v1/plane/snapshot":
            return self._snapshot("plane", self.plane, PlaneError, PLANE_FAILED, headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        if target == "/v1/linear/snapshot":
            return self._snapshot("linear", self.linear, LinearError, LINEAR_FAILED, headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The tick's tracker index for the session store (docs/sessions.md,
        # "The tracker"): metadata only, by the tick's identity.
        if target == "/v1/plane/index":
            return self.plane_index(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        if target == "/v1/linear/index":
            return self.linear_index(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The tracker hub's mirror (docs/hub.md): an external ticket a ghost
        # works on, linked in the business's internal workspace.
        if target == "/v1/hub/mirror":
            return self.hub_mirror(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The lab's pin bot (docs/lab-pins.md), by its workflow's identity.
        if target == "/v1/lab-pins/token":
            return self.lab_pins_token(headers.get("authorization"), remote) if method == "POST" else NOT_ALLOWED
        # The sandbox caches' publish step (docs/caches.md), by its identity.
        if target in ("/v1/cache/status", "/v1/cache/upload", "/v1/cache/commit"):
            return self.cache_route(target.rsplit("/", 1)[1], headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The shift doctor's way to the lab's numbers (docs/shift-doctor.md).
        if target == "/v1/observe":
            return self.observe(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # A schedule's view of its business's admin numbers (docs/admin.md),
        # by the observe job's identity like the lab's numbers.
        if target == "/v1/admin/read":
            return self.admin_read(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The tick's way to the business's one proposing tool (docs/admin.md,
        # "Proposing"), for proposals a schedule's file job checked.
        if target == "/v1/admin/propose":
            return self.admin_propose(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # A schedule's reads of its business's Google Workspace (docs/google.md),
        # by the observe job's identity like the lab's numbers.
        if target == "/v1/google/read":
            return self.google_read(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The tick's way to the calendars a business marked shareable, for
        # the session store's calendar: time, title and kind only.
        if target == "/v1/google/calendar":
            return self.google_calendar(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # The tick's way to the business's acts (docs/tools.md), for acts a
        # schedule's file job checked; under the founders' budget.
        if target == "/v1/admin/act":
            return self.admin_act(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        # What the business spent of its budgets (docs/tools.md), for an
        # observe job or the tick: totals only.
        if target == "/v1/admin/spend":
            return self.admin_spend(headers.get("authorization"), body, remote) if method == "POST" else NOT_ALLOWED
        return NOT_FOUND

    def _audit(self, now: float, remote: str, event: str, decision: str, reason: str, claims: dict | None = None, grant: Grant | None = None,
               ticket: Ticket | None = None, **more) -> None:
        """One line per decision. Claims are shown only from a token whose
        signature checked; never a token, a JWT, a ticket or its hash, and
        never a feed's body."""
        line = {"time": _utc(now), "event": event, "decision": decision, "reason": reason, "remote": remote, **more}
        if claims is not None:
            def shown(name):
                value = claims.get(name)
                return value[:200] if isinstance(value, str) else None
            line.update(repository=shown("repository"), run_id=shown("run_id"), run_attempt=shown("run_attempt"), workflow=shown("job_workflow_ref"),
                        environment=shown("environment"))
        if grant is not None:
            line.update(business=grant.business.name, account=grant.account, workflow=grant.workflow, run_id=grant.run_id, run_attempt=grant.run_attempt,
                        purpose=grant.purpose)
        if ticket is not None:
            line.update(business=ticket.business, account=ticket.account, workflow=ticket.workflow, run_id=ticket.run_id, run_attempt=ticket.run_attempt,
                        purpose=ticket.purpose)
        self.log(**line)

    @staticmethod
    def _purpose(body: bytes) -> str | None:
        """The purpose a ticket request names, or None if it names none
        properly. It is checked against the job's workflow file only after
        the identity token has been verified."""
        return Broker._ticket_request(body)[0]

    @staticmethod
    def _ticket_google(body: bytes):
        """The ticket request's narrowing of its run's Google accounts
        (docs/google.md, "Several accounts"): () when it names none, the
        names when it names 1 to 8, None for another shape (no ticket)."""
        try:
            data = _json_object(body)
        except ValueError:
            return ()
        if "google" not in data:
            return ()
        return parse_google_accounts(data["google"])

    @staticmethod
    def _ticket_request(body: bytes) -> tuple:
        """(purpose, session anchor, repository, issue, acts) of a ticket
        request: `{"purpose"}`, with `session_anchor`, `repository`
        (<org>/<name>), `issue` (a positive whole number) and `acts` (1 to
        MAX_GHOST_ACTS, only with an anchor: docs/tools.md) each optional.
        An `acts` of another shape is None. The purpose is
        None if the request names none properly; the anchor is "" when
        there is none and None when it is not of the shapes the session
        store's ghost writer takes; the repository likewise "" or None when
        it is not one, and None also when an issue comes without it. A None
        gets the request no ticket at all."""
        try:
            data = _json_object(body)
        except ValueError:
            return None, "", "", 0, 0
        purpose, anchor = data.get("purpose"), data.get("session_anchor", "")
        repository, issue, acts = data.get("repository", ""), data.get("issue", 0), data.get("acts", 0)
        if (set(data) - {"purpose", "session_anchor", "repository", "issue", "acts", "google", "desk_request"} or not isinstance(purpose, str)
                or not _PURPOSE_RE.fullmatch(purpose)):
            return None, "", "", 0, 0
        if not isinstance(anchor, str) or (anchor and not _SESSION_ANCHOR_RE.fullmatch(anchor)):
            anchor = None
        if (not isinstance(repository, str) or (repository and not _REPOSITORY_RE.fullmatch(repository))
                or not isinstance(issue, int) or isinstance(issue, bool) or not 0 <= issue < 10 ** 9 or (issue and not repository)):
            repository, issue = None, 0
        if not isinstance(acts, int) or isinstance(acts, bool) or not 0 <= acts <= MAX_GHOST_ACTS or (acts and not anchor):
            acts = None
        return purpose, anchor, repository, issue, acts

    @staticmethod
    def _ticket_desk_request(body: bytes) -> str | None:
        """The desk run's start request (`desk_request`, docs/desk.md, "Start
        and stop from the app"): "" when there is none, None when it is not a
        request id."""
        try:
            value = _json_object(body).get("desk_request", "")
        except ValueError:
            return ""
        return value if value == "" or (isinstance(value, str) and re.fullmatch(r"dsr_[0-9a-f]{24}", value)) else None

    def ticket(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For a trusted job: a one-time ticket for the account its identity
        token names."""
        now = self.clock()
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "ticket", "refused", "no_bearer_token")
            return FORBIDDEN
        purpose, anchor, repository, issue, acts = self._ticket_request(body)
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise(claims, self.settings, purpose)
        except Refused as refused:
            self._audit(now, remote, "ticket", "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "ticket", "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        if anchor is None:
            self._audit(now, remote, "ticket", "refused", "bad_session_anchor", claims, grant)
            return FORBIDDEN
        # A desk started from the app names its start request: this broker
        # must have dispatched that very request for this business, and it
        # is spent here (deskstarter.py `consume`). No other run names one.
        desk_request = self._ticket_desk_request(body)
        if desk_request is None or (desk_request and (grant.purpose != DESK_PURPOSE or self.desk_starter is None
                                                      or not self.desk_starter.consume(grant.business.name, desk_request))):
            self._audit(now, remote, "ticket", "refused", "bad_desk_request", claims, grant)
            return FORBIDDEN
        # Acts only for an author's run (a ghost at work), never a reviewer's
        # or a schedule's (those ask through the tick).
        if acts is None or (acts and grant.purpose not in ("author", "author-gpt", "author-local")):
            self._audit(now, remote, "ticket", "refused", "bad_acts", claims, grant)
            return FORBIDDEN
        # The run's Google accounts (docs/google.md, "Several accounts"):
        # every account its business connected for its agents (the desk, the
        # meeting agent, also those kept for it), narrowed by the request.
        wanted = self._ticket_google(body)
        if wanted is None:
            self._audit(now, remote, "ticket", "refused", "bad_google", claims, grant)
            return FORBIDDEN
        google = self.google.granted(grant.business.name, wanted, grant.purpose == "desk") if grant.business.name in self.google.sites else ()
        # The run's repository is one of the control repository's own
        # organisation, or the request gets nothing.
        if repository is None or (repository and repository.split("/", 1)[0].lower() != grant.business.repository.split("/", 1)[0].lower()):
            self._audit(now, remote, "ticket", "refused", "bad_repository", claims, grant)
            return FORBIDDEN
        # No ticket for an account that has no token (or, for a local job,
        # a business with no gateway key): the trusted job fails here, with a
        # clear answer, before anything else of the run starts.
        value, why, name, kind = self._credential_for(grant.business.name, grant.account, grant.purpose)
        if value is None:
            self.book.refused(grant.business.name, name, kind, why)
            self._audit(now, remote, "ticket", "unknown_account", why, claims, grant)
            # The review's key missing is said in the answer (REVIEW_PURPOSES).
            return (404, {"error": "no_review_key"}) if why == "no_review_key" else NOT_FOUND
        # No ticket for an account that is at its limit in any business that
        # shares it (holds.py): the run would only fail at its model step.
        until = self._held(value, kind, now)
        if until is not None:
            self._audit(now, remote, "ticket", "held", "account_held", claims, grant, until=hold_stamp(until))
            return self._held_answer(grant.account, until, now)
        settings = self.settings
        expires_at = now + settings.ticket_lifetime_seconds
        made, refused = self.memory.issue(
            jti=claims["jti"],
            jti_until=claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds,
            run=(grant.business.repository_id, grant.run_id, grant.run_attempt, grant.purpose),
            run_until=now + max(settings.issuance_memory_seconds, settings.ticket_lifetime_seconds),
            ticket=Ticket(grant.business.name, grant.account, grant.run_id, grant.run_attempt, grant.workflow, grant.purpose, expires_at, anchor,
                          repository, issue, acts, google),
            now=now,
        )
        if made is None:
            self._audit(now, remote, "ticket", "refused", refused, claims, grant)
            return FORBIDDEN
        self._audit(now, remote, "ticket", "issued", "ok", claims, grant, session_anchor=anchor or None, target_repository=repository or None,
                    issue=issue or None, acts=acts or None, google=list(google) if len(google) > 1 or wanted else None)
        return 200, {"ticket": made, "expires_at": int(expires_at)}

    def redeem(self, authorization: str | None, remote: str = "") -> tuple:
        """For a model's job: the account's token for its ticket, once. The
        ticket is the whole proof; there is no identity token here."""
        now = self.clock()
        match = _BEARER_TICKET_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "redeem", "refused", "no_ticket")
            return FORBIDDEN
        ticket, why = self.memory.redeem(match.group(1), now)
        if ticket is None:
            self._audit(now, remote, "redeem", "refused", why)
            return FORBIDDEN
        value, why, name, kind = self._credential_for(ticket.business, ticket.account, ticket.purpose)
        if value is None:
            self.book.refused(ticket.business, name, kind, why)
            self._audit(now, remote, "redeem", "unknown_account", why, ticket=ticket)
            # The review's key missing is said in the answer: the business's
            # entry needs a review_key (the litellm-keys play writes it).
            return (404, {"error": "no_review_key"}) if why == "no_review_key" else NOT_FOUND
        # A ticket made before its account was held is spent all the same.
        until = self._held(value, kind, now)
        if until is not None:
            self._audit(now, remote, "redeem", "held", "account_held", ticket=ticket, until=hold_stamp(until))
            return self._held_answer(ticket.account, until, now)
        self.book.ok(ticket.business, name, kind)
        # A local job's ticket redeems to the gateway key, under its own name,
        # so a job that expects a Claude token never takes it for one; the
        # review's gate gets its review key under the same name.
        answer = {"gateway_key": value} if ticket.purpose in GATEWAY_PURPOSES + REVIEW_PURPOSES else {"token": value}
        if ticket.purpose in FEED_PURPOSES:
            reddit = [self._read_value(os.path.join(self.accounts_dir, ticket.business, name))[0] for name in REDDIT_FILES]
            if all(reddit):
                answer["feeds"] = {"reddit": {"client_id": reddit[0], "client_secret": reddit[1]}}
        # VECTOR's desk also gets the business's model-gateway key, when it has
        # one: its pass over the call's words runs on the lab's own model, not
        # on the Claude account (docs/desk.md, "Heard in the call"). The desk's
        # network already reaches the gateway. Under its own name, beside the token.
        desk_gateway = False
        if ticket.purpose == DESK_PURPOSE:
            key, _why = self._read_value(os.path.join(self.accounts_dir, ticket.business, GATEWAY_KEY_FILE))
            if key:
                answer["gateway_key"] = key
                desk_gateway = True
        # This run's media grant, when its purpose has media (docs/media.md).
        media = self.media.grant_for(ticket, now)
        if media is not None:
            answer["media"] = media
        # And its session grant, when its purpose has one and the ticket job
        # named the run's session (docs/media.md, "The session grant").
        session = self.ghost_sessions.grant_for(ticket, now)
        if session is not None:
            # The grant also opens the business's Google route (docs/google.md,
            # "During a call"), when it has one: the ghosts tool then offers it.
            if ticket.business in self.google.sites:
                session["google"] = True
                # Which accounts it may use; an act names one, or acts as the first.
                session["google_accounts"] = list(ticket.google or ("default",))
            # A writer's run may consult another mind when the lab set it up (consult.py):
            # the ghosts tool then offers `consult`.
            settings = self.ghost_sessions.config.consult if self.ghost_sessions.config is not None else None
            if settings is not None and ticket.purpose in WRITER_FAMILIES:
                session["consult"] = True
            # The company's cloud identity (docs/gcp.md): gcloud reads and acts
            # through the broker; scripts/gcloud-wrap then works in the shell.
            site = self.gcp.sites.get(ticket.business)
            if site is not None and not site.held:
                session["gcp"] = True
            answer["session"] = session
        # And its egress grant, when its purpose has one: the lane's egress
        # proxy resolves it to this run (egress.py; docs/security.md, "The
        # egress grant").
        egress = self.egress.grant_for(ticket, now)
        if egress is not None:
            answer["egress"] = egress
        self._audit(now, remote, "redeem", "redeemed", "ok", ticket=ticket, media=media is not None, session=session is not None,
                    egress=egress is not None, **({"gateway": True} if desk_gateway else {}))
        return 200, answer

    def feed(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: keep the status feed it brings as its
        business's newest. Which business is read from the identity token;
        nothing in the body names one."""
        now = self.clock()
        size = len(body)
        # The listener refuses a larger body by its announced length, before
        # it reads any of it. This is the same limit, held here as well.
        if size > MAX_FEED_BYTES:
            self._audit(now, remote, "feed", "refused", "too_large", bytes=size)
            return TOO_LARGE
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "feed", "refused", "no_bearer_token", bytes=size)
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_feed(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, "feed", "refused", refused.reason, refused.claims, bytes=size)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "feed", "unavailable", "signing_keys_unavailable", bytes=size)
            return UNAVAILABLE
        business = grant.business.name
        text = parse_feed(body)
        if text is None:
            self._audit(now, remote, "feed", "refused", "not_a_feed", claims, business=business, bytes=size)
            return BAD_FEED
        settings = self.settings
        # The token is remembered only if its feed is kept, and in the
        # feeds' own memory: never in the one that guards the tickets.
        why = self.feeds.store(business, text, now, claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds)
        if why is not None:
            self._audit(now, remote, "feed", "refused", why, claims, business=business, bytes=size)
            return FORBIDDEN if why == "replayed_token" else TOO_MANY
        self._audit(now, remote, "feed", "stored", "ok", claims, business=business, bytes=size)
        return 200, {"status": "stored"}

    def _tick(self, event: str, authorization: str | None, remote: str, size: int = 0, route: str = ""):
        """The tick's job, by its identity token, exactly as for a feed, and
        each token used once across the feed and the lead's routes. For one
        of SESSIONS_ROUTES (`route`), the session store's run's job too
        (`authorise_sessions`). (grant, claims), or an answer to give."""
        now = self.clock()
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, event, "refused", "no_bearer_token", bytes=size)
            return None, FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            try:
                grant = authorise_feed(claims, self.settings)
            except Refused as refused:
                if refused.reason != "wrong_workflow" or route not in SESSIONS_ROUTES:
                    raise
                try:
                    grant = authorise_sessions(claims, self.settings)
                except Refused as again:
                    # A work, review or schedule run's `ledgers` job, on the read route alone (slice 4).
                    if again.reason != "wrong_workflow" or route not in LEDGER_READ_ROUTES:
                        raise
                    grant = authorise_ledger_read(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, event, "refused", refused.reason, refused.claims, bytes=size)
            return None, FORBIDDEN
        except Unavailable:
            self._audit(now, remote, event, "unavailable", "signing_keys_unavailable", bytes=size)
            return None, UNAVAILABLE
        # One use per token across the feed and the lead's routes: the
        # feeds' memory of used tokens, never the tickets'.
        if not self.feeds.tokens.take(claims["jti"], claims["exp"] + self.settings.leeway_seconds + self.settings.replay_margin_seconds, now):
            self._audit(now, remote, event, "refused", "replayed_token", claims, business=grant.business.name, bytes=size)
            return None, FORBIDDEN
        return (grant, claims), None

    def stop_bell(self, authorization: str | None, body: bytes, remote: str, token_file: str) -> tuple:
        """For the connections receiver (StopPort): `{"business", "stopped"}`
        after it wrote or deleted the stop's entry in Vault. The word stands
        ahead of the mounted file for acts.BELL_HOLD_SECONDS and is kept in
        the state file at once, so it holds across a restart. The answer is
        what the next act would meet: `{"business", "stopped", "file"}`."""
        now = self.clock()
        held = ""
        if token_file:
            try:
                with open(token_file, encoding="ascii") as handle:
                    held = handle.read(512).strip()
            except (OSError, UnicodeDecodeError):
                held = ""
        if len(held) < 32:
            self._audit(now, remote, "stop_bell", "unavailable", "no_stop_token")
            return 503, {"error": "unavailable", "reason": "no_stop_token"}
        match = re.fullmatch(r"[Bb]earer ([!-~]{32,512})", authorization or "")
        if match is None or not hmac.compare_digest(match.group(1).encode(), held.encode()):
            self._audit(now, remote, "stop_bell", "refused", "bad_token")
            return FORBIDDEN
        try:
            data = _json_object(body)
        except ValueError:
            return BAD_FEED
        business, stopped = data.get("business"), data.get("stopped")
        if set(data) != {"business", "stopped"} or not isinstance(business, str) or not isinstance(stopped, bool):
            return BAD_FEED
        if business not in {b.name for b in self.settings.businesses} or self.acts.site(business) is None:
            self._audit(now, remote, "stop_bell", "refused", "no_acts_here", business=business[:40])
            return NOT_FOUND
        self.acts.bells.ring(business, stopped, now)
        store = getattr(self, "state_store", None)
        if store is not None:
            try:
                store.write_once()
            except OSError as error:
                self.log(time=_utc(now), event="state", result="write_failed", reason=type(error).__name__)
        answer = {"business": business, "stopped": self.acts.stopped(business), "file": self.acts.stop_file(business)}
        self._audit(now, remote, "stop_bell", "rung", "stopped" if stopped else "lifted", business=business, file=answer["file"])
        return 200, answer

    def github_app(self, authorization: str | None, body: bytes, remote: str, token_file: str) -> tuple:
        """For the connections receiver (StopPort), after it checked that the
        person asking is a signed-in owner of the business, with the same
        sign-in the connect commands use: `{"business"}` -> what the
        business's egress App can read, from GitHub's own answers
        (egress.py `EgressDesk.app_reads`), beside the repositories its
        status feed names (`repos`, the lead's scope):

            200 {"business", "repositories": [names the App can read],
                 "missing": [names the feed lists that it cannot],
                 "compared": the feed was there to compare with,
                 "permissions": {name: read|write|admin}, "calls"}
            503 {"error": "unavailable", "reason": no_app | github_<status> | ...}

        Repository names and permissions, and nothing else: never a token, a
        key or an id. Its GitHub calls count on the business's cost line,
        as the lead's basis reads do. The bell's token, as for the stop:
        only the receiver holds it."""
        now = self.clock()
        held = ""
        if token_file:
            try:
                with open(token_file, encoding="ascii") as handle:
                    held = handle.read(512).strip()
            except (OSError, UnicodeDecodeError):
                held = ""
        if len(held) < 32:
            self._audit(now, remote, "github_app", "unavailable", "no_stop_token")
            return 503, {"error": "unavailable", "reason": "no_stop_token"}
        match = re.fullmatch(r"[Bb]earer ([!-~]{32,512})", authorization or "")
        if match is None or not hmac.compare_digest(match.group(1).encode(), held.encode()):
            self._audit(now, remote, "github_app", "refused", "bad_token")
            return FORBIDDEN
        try:
            data = _json_object(body)
        except ValueError:
            return BAD_FEED
        business = data.get("business")
        if set(data) != {"business"} or not isinstance(business, str):
            return BAD_FEED
        if business not in {b.name for b in self.settings.businesses}:
            self._audit(now, remote, "github_app", "refused", "not_here", business=business[:40])
            return NOT_FOUND
        reads, why, calls = self.egress.app_reads(business, now)
        if calls:
            self.lead.count_basis(business, calls)
        if reads is None:
            self._audit(now, remote, "github_app", "unavailable", why, business=business, calls=calls)
            return 503, {"error": "unavailable", "reason": re.sub(r"[^a-z0-9_]", "_", why[:60].lower())}
        _org, listed = business_scope(self.feeds, business)
        readable = {name.lower() for name in reads["repositories"]}
        missing = [name for name in listed if name.lower() not in readable]
        # The control repository: a work repository too only when the
        # company's project list (the feed's `repos`) includes it. When it
        # isn't one, no shell gets a token for it (control_held_back), and
        # the owners hear when the installation covers it.
        control = next(b.repository for b in self.settings.businesses if b.name == business).split("/", 1)[1]
        control_work = control.lower() in {name.lower() for name in listed}
        self._audit(now, remote, "github_app", "served", why, business=business, calls=calls, repositories=len(reads["repositories"]),
                    missing=len(missing), selection=reads.get("selection") or None)
        return 200, {"business": business, "repositories": reads["repositories"], "missing": missing, "compared": bool(listed),
                     "permissions": reads["permissions"], "calls": calls, "selection": reads.get("selection") or "",
                     "control": control, "control_work": control_work, "control_readable": control.lower() in readable,
                     "to_tick": list(listed)}

    def control_held_back(self, business: str, repository: str) -> bool:
        """Whether `repository` (org/name) is the business's control
        repository and its project list (the newest status feed's `repos`)
        doesn't include it as a work repository: then no shell's token names
        it. Without a feed nothing is known, and nothing is held back (as
        before: a run's token is for its ticket's one repository, read-only)."""
        found = next((b for b in self.settings.businesses if b.name == business), None)
        if found is None or repository.lower() != found.repository.lower():
            return False
        org, listed = business_scope(self.feeds, business)
        if not org:
            return False
        return repository.split("/", 1)[1].lower() not in {name.lower() for name in listed}

    def github_held(self, authorization: str | None, body: bytes, remote: str, token_file: str) -> tuple:
        """For the connections receiver (StopPort), for a signed-in owner it
        checked: `{"business", "org"}` -> whether the business holds an
        egress App's id and key, and its installation on `org` from GitHub
        (egress.py `EgressDesk.app_held`), so `bromigos connect github`
        resumes an App made before instead of offering Create again:

            200 {"business", "held": false}
            200 {"business", "held": true, "alive": true, "app_id", "slug", "name",
                 "installation": number | null, "selection", "installation_held", "calls"}
            200 {"business", "held": true, "alive": false, "gone": github_404 | github_401, "app_id", "calls"}
            200 {"business", "held": true, "checked": false, "unreadable": app_files | app_key | app_key_not_rsa, "app_id", "calls"}
                (the lab's copy of the id or key can't be read: GitHub not asked, never "gone")

        With `"kind": "events"`, the same for the business's events App, and
        an alive one also carries `permissions` and `installation_permissions`.
            503 {"error": "unavailable", "reason": github_<status> | github_unreachable | ...}
                (GitHub couldn't be asked: nothing is known, and the receiver retires nothing)

        The installation number is not a secret (GitHub puts it in the
        browser's address); never a token or the key. Its GitHub calls count
        on the business's cost line. The bell's token, as for the stop."""
        now = self.clock()
        held = ""
        if token_file:
            try:
                with open(token_file, encoding="ascii") as handle:
                    held = handle.read(512).strip()
            except (OSError, UnicodeDecodeError):
                held = ""
        if len(held) < 32:
            self._audit(now, remote, "github_held", "unavailable", "no_stop_token")
            return 503, {"error": "unavailable", "reason": "no_stop_token"}
        match = re.fullmatch(r"[Bb]earer ([!-~]{32,512})", authorization or "")
        if match is None or not hmac.compare_digest(match.group(1).encode(), held.encode()):
            self._audit(now, remote, "github_held", "refused", "bad_token")
            return FORBIDDEN
        try:
            data = _json_object(body)
        except ValueError:
            return BAD_FEED
        business, org, kind = data.get("business"), data.get("org"), data.get("kind", "egress")
        if (set(data) - {"kind"} != {"business", "org"} or not isinstance(business, str) or not isinstance(org, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", org) or kind not in ("egress", "events", "lab-pins")):
            return BAD_FEED
        if business not in {b.name for b in self.settings.businesses}:
            self._audit(now, remote, "github_held", "refused", "not_here", business=business[:40])
            return NOT_FOUND
        if kind == "events" and not self.events_app_dir:
            self._audit(now, remote, "github_held", "served", "no_events_app_dir", business=business)
            return 200, {"business": business, "held": False, "calls": 0}
        if kind == "lab-pins" and not self.lab_pins.app_dir:
            self._audit(now, remote, "github_held", "served", "no_lab_pins_app_dir", business=business)
            return 200, {"business": business, "held": False, "calls": 0}
        # `kind: events`: the events App (its files in BROKER_EVENTS_APP_DIR),
        # with its permissions and its installation's, so `bromigos connect
        # github --events` asks the owner to grant what an App made before lacks.
        # `kind: lab-pins`: the lab's pin bot's App (BROKER_LAB_PINS_APP_DIR).
        app_dir = {"events": self.events_app_dir, "lab-pins": self.lab_pins.app_dir}.get(kind)
        answer, why, calls = self.egress.app_held(business, org, now, app_dir=app_dir)
        if calls:
            self.lead.count_basis(business, calls)
        if answer is None:
            self._audit(now, remote, "github_held", "unavailable", why, business=business, calls=calls)
            return 503, {"error": "unavailable", "reason": re.sub(r"[^a-z0-9_]", "_", why[:60].lower())}
        self._audit(now, remote, "github_held", "served", why, business=business, calls=calls)
        return 200, dict({"business": business, "calls": calls}, **answer)

    def wake(self, authorization: str | None, remote: str = "", body: bytes = b"") -> tuple:
        """For the heartbeat's job: did something ring the business's bell
        since it was last asked (a verified Plane event, the lead's start
        request, a person's choice on a card)? {"wake": true, "because":
        [...]} at most once every WAKE_MIN_SECONDS (webhook.py `Wakes`); the
        heartbeat then starts the tick early, and the tick decides everything
        itself. With `{"wait": n}` (at most WAKE_WAIT_MAX_SECONDS) the answer
        waits for a ring. Each identity token once (the feeds' memory of
        used tokens)."""
        try:
            asked = json.loads(body.decode("ascii")) if body.strip() else {}
        except (UnicodeDecodeError, ValueError, RecursionError):
            asked = None
        wait = asked.get("wait", 0) if isinstance(asked, dict) and set(asked) <= {"wait"} else None
        if not isinstance(wait, int) or isinstance(wait, bool) or not 0 <= wait <= WAKE_WAIT_MAX_SECONDS:
            return BAD_FEED
        now = self.clock()
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "wake", "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_wake(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, "wake", "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "wake", "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        if not self.feeds.tokens.take(claims["jti"], claims["exp"] + self.settings.leeway_seconds + self.settings.replay_margin_seconds, now):
            self._audit(now, remote, "wake", "refused", "replayed_token", claims, business=grant.business.name)
            return FORBIDDEN
        woken, because = self.wakes.wait(grant.business.name, wait)
        if woken:
            self._audit(self.clock(), remote, "wake", "woken", "ok", claims, business=grant.business.name, because=list(because))
        return 200, {"wake": woken, "because": list(because)}

    def lead_pending(self, authorization: str | None, remote: str = "") -> tuple:
        """For the tick's job: its business's start requests that wait."""
        found, answer = self._tick("lead_pending", authorization, remote)
        if found is None:
            return answer
        grant, claims = found
        now = self.clock()
        # The holds on its accounts (holds.py): its planner benches each until then.
        holds = self.held_accounts(grant.business.name, now)
        payload = self.lead.pending(grant.business.name, now, account_numbers(os.path.join(self.accounts_dir, grant.business.name)), holds=holds)
        self._audit(now, remote, "lead_pending", "served", "ok", claims, business=grant.business.name, bytes=len(payload),
                    **json.loads(payload)["queue"],
                    **({"held": [h["account"] for h in holds]} if holds else {}))
        return 200, payload

    # ------------------------------------------------------------ holds

    def _held(self, value: str, kind: str, now: float) -> float | None:
        """When the hold on the subscription this Claude token signs in as
        ends, or None (not held, or not a Claude token: a gateway or review
        key is never held)."""
        return self.holds.until(account_key(value), now) if kind == "setup_token" else None

    @staticmethod
    def _held_answer(account: int, until: float, now: float) -> tuple:
        """409 with the words the ticket and token steps show, and the
        account and end time for a client that reads them."""
        return 409, {"error": "account_held", "account": int(account), "until": hold_stamp(until), "message": hold_refusal(account, until, now)}

    def _hold_key(self, business: str, account: int) -> str | None:
        """The key this business's account is held under (holds.py
        `account_key`), read from its token file now; None without one."""
        value, _why = self._account(business, account)
        return account_key(value) if value else None

    def held_accounts(self, business: str, now: float) -> list:
        """The business's Claude accounts that are held, [{account, until}],
        whichever business or broker reported them."""
        out = []
        for number in account_numbers(os.path.join(self.accounts_dir, business)):
            key = self._hold_key(business, number)
            until = self.holds.until(key, now) if key else None
            if until is not None:
                out.append({"account": int(number), "until": hold_stamp(until)})
        return out

    def hold_owners(self, key: str) -> list:
        """Which of this broker's businesses' accounts a key is, for the log:
        [(business, account)]."""
        return [(b.name, number) for b in self.settings.businesses
                for number in account_numbers(os.path.join(self.accounts_dir, b.name)) if self._hold_key(b.name, number) == key]

    def account_holds(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: its business's limit reports that still count
        (`{"schema": 1, "holds": [{account, until, at, by, run}]}`, holds.py
        `parse_reports`), which replace what it reported before. Each is
        kept under its account's key until its `until` and the margin. The
        answer is what the business's accounts are held by now, from every
        business and peer: `{"schema": 1, "held": [{account, until}]}`."""
        found, answer = self._tick("holds", authorization, remote, size=len(body))
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        now = self.clock()
        reports = parse_hold_reports(body, now)
        if reports is None:
            self._audit(now, remote, "holds", "refused", "not_reports", claims, business=business, bytes=len(body))
            return BAD_FEED
        holds, unknown = [], []
        for report in reports:
            key = self._hold_key(business, report.account)
            if key is None:
                unknown.append(report.account)
                continue
            holds.append(Hold(key, report.until + HOLD_MARGIN_SECONDS, report.account, report.at, report.by, report.run))
        recorded, lifted = self.holds.replace(business, holds, now)
        for hold in recorded:
            self.log(time=_utc(now), event="hold", decision="recorded", business=business, account=hold.account, until=hold_stamp(hold.until),
                     reported_at=hold_stamp(hold.at), by=hold.by, run_id=str(hold.run), run=claims.get("run_id"))
        for hold in lifted:
            self.log(time=_utc(now), event="hold", decision="lifted", reason="no_longer_reported", business=business, account=hold.account,
                     run=claims.get("run_id"))
        store = getattr(self, "state_store", None)
        if store is not None and (recorded or lifted):
            try:
                store.write_once()
            except OSError as error:
                self.log(time=_utc(now), event="state", result="write_failed", reason=type(error).__name__)
        self._audit(now, remote, "holds", "recorded", "ok", claims, business=business, reports=len(reports), recorded=len(recorded),
                    lifted=len(lifted), **({"no_such_account": unknown} if unknown else {}))
        return 200, {"schema": 1, "held": self.held_accounts(business, now)}

    def desk_tickets_pending(self, authorization: str | None, remote: str = "") -> tuple:
        """For the tick's job: the tickets its business's desk handed over
        that have no final outcome yet (desktickets.py)."""
        found, answer = self._tick("desk_tickets", authorization, remote)
        if found is None:
            return answer
        grant, claims = found
        now = self.clock()
        payload = self.desk_tickets.pending(grant.business.name, now)
        self._audit(now, remote, "desk_tickets", "served", "ok", claims, business=grant.business.name, tickets=len(payload["tickets"]))
        return 200, payload

    def desk_tickets_results(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: what became of the desk's tickets. A ticket
        written down and not yet decided rings the bell again, so the tick
        that decides it comes now."""
        size = len(body)
        if size > MAX_LEAD_RESULTS_BYTES:
            self._audit(self.clock(), remote, "desk_results", "refused", "too_large", bytes=size)
            return TOO_LARGE
        found, answer = self._tick("desk_results", authorization, remote, size)
        if found is None:
            return answer
        grant, claims = found
        now = self.clock()
        results = parse_desk_results(body)
        if results is None:
            self._audit(now, remote, "desk_results", "refused", "not_results", claims, business=grant.business.name, bytes=size)
            return BAD_FEED
        count = self.desk_tickets.record(grant.business.name, results, now)
        if any(r["outcome"] == "recorded" for r in results):
            self.wakes.ring(grant.business.name, "desk")
        self._audit(now, remote, "desk_results", "recorded", "ok", claims, business=grant.business.name, results=count)
        return 200, {"status": "recorded", "results": count}

    def event_tickets_pending(self, authorization: str | None, remote: str = "") -> tuple:
        """For the tick's job: the event bus's tickets for its business's
        alerts that have no final outcome yet, and the closes it has to carry
        out (eventtickets.py)."""
        found, answer = self._tick("event_tickets", authorization, remote)
        if found is None:
            return answer
        grant, claims = found
        now = self.clock()
        payload = self.event_tickets.pending(grant.business.name, now)
        self._audit(now, remote, "event_tickets", "served", "ok", claims, business=grant.business.name, tickets=len(payload["tickets"]),
                    closes=len(payload["closes"]), waiting=payload["waiting"])
        return 200, payload

    def event_tickets_results(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: what became of the event bus's tickets, and
        of their incidents' closes. Each change is recorded in the store
        (`event.acted`, with the alert's delivery: the alert links to its
        ticket). A ticket written down and not yet decided rings the bell."""
        size = len(body)
        if size > MAX_LEAD_RESULTS_BYTES:
            self._audit(self.clock(), remote, "event_results", "refused", "too_large", bytes=size)
            return TOO_LARGE
        found, answer = self._tick("event_results", authorization, remote, size)
        if found is None:
            return answer
        grant, claims = found
        now = self.clock()
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        results = parse_event_results(data)
        if results is None:
            self._audit(now, remote, "event_results", "refused", "not_results", claims, business=grant.business.name, bytes=size)
            return BAD_FEED
        changed = self.event_tickets.record(grant.business.name, results, now)
        if self.event_router is not None and changed:
            self.event_router.outcomes(grant.business.name, changed)
        if any(r.get("outcome") == "recorded" for r in results):
            self.wakes.ring(grant.business.name, "event")
        self._audit(now, remote, "event_results", "recorded", "ok", claims, business=grant.business.name, results=len(changed))
        return 200, {"status": "recorded", "results": len(changed)}

    def lead_results(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: what became of its business's requests."""
        size = len(body)
        if size > MAX_LEAD_RESULTS_BYTES:
            self._audit(self.clock(), remote, "lead_results", "refused", "too_large", bytes=size)
            return TOO_LARGE
        found, answer = self._tick("lead_results", authorization, remote, size)
        if found is None:
            return answer
        grant, claims = found
        now = self.clock()
        results = parse_lead_results(body)
        if results is None:
            self._audit(now, remote, "lead_results", "refused", "not_results", claims, business=grant.business.name, bytes=size)
            return BAD_FEED
        count = self.lead.record(grant.business.name, results, now)
        self._audit(now, remote, "lead_results", "recorded", "ok", claims, business=grant.business.name, bytes=size, results=count)
        return 200, {"status": "recorded", "results": count}

    def _plane(self, event: str, authorization: str | None, body: bytes, remote: str, limit: int, parse, desk=None, kind: str = "plane", route: str = ""):
        """The tick's job, by its identity token (`_tick`), for a business
        with a Plane (or, with `desk`, a Linear), with a body `parse` takes.
        (business, what was parsed, claims), or an answer to give."""
        desk = self.plane if desk is None else desk
        size = len(body)
        if size > limit:
            self._audit(self.clock(), remote, event, "refused", "too_large", bytes=size)
            return None, TOO_LARGE
        found, answer = self._tick(event, authorization, remote, size, route)
        if found is None:
            return None, answer
        grant, claims = found
        business, now = grant.business.name, self.clock()
        if business not in desk.sites:
            self._audit(now, remote, event, "refused", f"no_{kind}_for_business", claims, business=business, bytes=size)
            return None, NOT_FOUND
        parsed = parse(body)
        if parsed is None:
            self._audit(now, remote, event, "refused", "bad_request", claims, business=business, bytes=size)
            return None, BAD_FEED
        return (business, parsed, claims), None

    def plane_items(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: its business's ready Plane items
        (`PlaneDesk.items`). 404 when the business has no Plane or no
        token; 502 when Plane did not answer as asked."""
        return self._items("plane", self.plane, PlaneError, PLANE_FAILED, authorization, body, remote)

    def linear_items(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The same for its Linear (linear.py `LinearDesk.items`): the
        request names team keys where Plane's names projects."""
        return self._items("linear", self.linear, LinearError, LINEAR_FAILED, authorization, body, remote)

    def _items(self, kind: str, desk, error_type, failed, authorization, body, remote) -> tuple:
        event = f"{kind}_items"
        found, answer = self._plane(event, authorization, body, remote, MAX_PLANE_ITEMS_REQUEST_BYTES, parse_plane_items_request, desk, kind)
        if found is None:
            return answer
        business, (projects, label, options), claims = found
        if kind != "plane":
            options = {k: v for k, v in options.items() if k not in ("backlog", "offset")}
        try:
            document = desk.items(business, projects, label, **options)
        except error_type as error:
            now = self.clock()
            if error.reason == "no_token":
                self._audit(now, remote, event, "refused", f"no_{kind}_token", claims, business=business)
                return NOT_FOUND
            self._audit(now, remote, event, "failed", error.reason[:60], claims, business=business, **{f"{kind}_status": error.status})
            return failed
        payload = json.dumps(document, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            payload = payload.replace(character, f"\\u{ord(character):04x}")
        count = sum(len(project["items"]) for project in document["projects"])
        self._audit(self.clock(), remote, event, "served", "ok", claims, business=business, items=count, bytes=len(payload))
        return 200, payload.encode("ascii")

    def plane_updates(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: comments, links and state changes on its
        business's Plane items (`PlaneDesk.updates`)."""
        return self._updates("plane", self.plane, PlaneError, authorization, body, remote)

    def linear_updates(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The same on its Linear issues (linear.py `LinearDesk.updates`)."""
        return self._updates("linear", self.linear, LinearError, authorization, body, remote)

    def _updates(self, kind: str, desk, error_type, authorization, body, remote) -> tuple:
        event = f"{kind}_updates"
        found, answer = self._plane(event, authorization, body, remote, MAX_PLANE_UPDATES_BYTES, parse_plane_updates, desk, kind)
        if found is None:
            return answer
        business, updates, claims = found
        try:
            results = desk.updates(business, updates)
        except error_type:
            self._audit(self.clock(), remote, event, "refused", f"no_{kind}_token", claims, business=business)
            return NOT_FOUND
        counts = {result: sum(1 for r in results if r["result"] == result) for result in ("posted", "present", "failed")}
        self._audit(self.clock(), remote, event, "done", "ok", claims, business=business, **counts)
        return 200, {"schema": 1, "results": results}

    def _create(self, kind: str, desk, error_type, failed, authorization, body, remote) -> tuple:
        """For the tick's job, and its identity only: new items in its
        business's tracker (`PlaneDesk.create`, linear.py `LinearDesk.create`),
        at most MAX_CREATE_ITEMS per request and MAX_CREATES_PER_DAY a day for
        the business (the parts of an item the lead split, MAX_PART_CREATES_PER_DAY
        of their own), each keyed so that one sent again is the item it made.
        404 when the business has no such tracker or no credential; 502 when
        the tracker did not answer as asked (or the key is another
        workspace's). The log line has counts, never a title or text."""
        event = f"{kind}_create"
        found, answer = self._plane(event, authorization, body, remote, MAX_CREATE_BYTES, parse_create_request, desk, kind)
        if found is None:
            return answer
        business, items, claims = found
        # A part of an item the lead split (`parts/...`) is filed only by the
        # tick's planner, which checked the lead's parts: the tick's own job
        # (tick.yml, its environment), asked again here so that no other grant
        # a route may ever take files one, whatever `_plane` lets through.
        if any(i["key"].startswith(PART_KEY_PREFIX) for i in items):
            try:
                authorise_feed(claims, self.settings)
            except Refused:
                self._audit(self.clock(), remote, event, "refused", "parts_only_from_the_ticks_planner", claims, business=business)
                return 403, {"error": "forbidden", "reason": "a parts/ key is filed only by the tick's planner"}
        # The parts of an item the lead split are made on their own
        # allowance, the rest on the day's: each budget pays only for its own.
        batches = [(budget, batch) for budget, batch in ((self.creates, [i for i in items if not i["key"].startswith(PART_KEY_PREFIX)]),
                                                         (self.part_creates, [i for i in items if i["key"].startswith(PART_KEY_PREFIX)])) if batch]
        made = {}
        for budget, batch in batches:
            allowance = budget.take(business, len(batch))
            try:
                results = desk.create(business, batch, allowance)
            except error_type as error:
                budget.give_back(business, allowance)
                now = self.clock()
                if error.reason == "no_token":
                    self._audit(now, remote, event, "refused", f"no_{kind}_token", claims, business=business)
                    return NOT_FOUND
                self._audit(now, remote, event, "failed", error.reason[:60], claims, business=business, **{f"{kind}_status": error.status})
                return failed
            budget.give_back(business, allowance - sum(1 for r in results if r["result"] == "created"))
            made.update((r["key"], r) for r in results)
        results = [made[i["key"]] for i in items]
        counts = {word: sum(1 for r in results if r["result"] == word) for word in ("created", "present", "failed", "refused")}
        self._audit(self.clock(), remote, event, "done", "ok", claims, business=business, items=len(items), **counts)
        return 200, {"schema": 1, "results": results}

    def sessions_events(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: relay its events to the session store, for
        the business its identity token names, and return the store's
        receipts. Nothing of it is kept here."""
        size = len(body)
        if size > MAX_SESSIONS_BYTES:
            self._audit(self.clock(), remote, "sessions_events", "refused", "too_large", bytes=size)
            return TOO_LARGE
        if not self.sessions.url:
            self._audit(self.clock(), remote, "sessions_events", "refused", "no_session_store", bytes=size)
            return NOT_FOUND
        found, answer = self._tick("sessions_events", authorization, remote, size, "/v1/sessions/events")
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        count = parse_sessions_batch(body)
        if count is None:
            self._audit(self.clock(), remote, "sessions_events", "refused", "not_a_batch", claims, business=business, bytes=size)
            return BAD_FEED
        token = self.sessions.token()
        if token is None:
            self._audit(self.clock(), remote, "sessions_events", "unavailable", "no_writer_token", claims, business=business, events=count)
            return UNAVAILABLE
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        try:
            status, raw = self.sessions.send(self.sessions.url, headers, body, SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(self.clock(), remote, "sessions_events", "unavailable", error.reason[:60], claims, business=business, events=count)
            return UNAVAILABLE
        # The store's own answers pass through: receipts (200, or 409 when
        # one conflicted), a batch it would not read (400, 413). Anything
        # else (its writer token refused, its database away) is the
        # store's trouble, not the tick's request: 502 or 503.
        if status in (200, 409, 400, 413):
            try:
                document = _json_object(raw)
            except ValueError:
                self._audit(self.clock(), remote, "sessions_events", "failed", "store_answer_not_json", claims, business=business, store_status=status)
                return 502, {"error": "the session store did not answer as expected"}
            receipts = document.get("receipts") if isinstance(document.get("receipts"), list) else []
            counts = {}
            for receipt in receipts:
                kind = receipt.get("status") if isinstance(receipt, dict) and isinstance(receipt.get("status"), str) else "unknown"
                counts[kind[:20]] = counts.get(kind[:20], 0) + 1
            self._audit(self.clock(), remote, "sessions_events", "relayed", "ok", claims, business=business, events=count, store_status=status,
                        **{f"receipts_{k}": v for k, v in sorted(counts.items())})
            return status, raw
        self._audit(self.clock(), remote, "sessions_events", "failed", "store_refused", claims, business=business, events=count, store_status=status)
        return (503, {"error": "unavailable"}) if status == 503 else (502, {"error": "the session store did not answer as expected"})

    def schedule_digest(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For an owners-only schedule's `keep` job (schedule.yml): its
        digest's text, into the session store, where only the company's
        owners read it; its issue holds a stub. By the same identity as the
        observe job (`authorise_observe`), once per token; the run and
        attempt are the token's, never the body's. The store refuses it for
        a job that is not owners-only. Nothing of it is kept here, and the
        log has sizes only. {"schema": 1, "schedule", "title", "body",
        "digest_url"}."""
        now = self.clock()
        size = len(body)
        if size > MAX_SCHEDULE_DIGEST_BYTES:
            self._audit(now, remote, "schedule_digest", "refused", "too_large", bytes=size)
            return TOO_LARGE
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "schedule_digest", "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_observe(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, "schedule_digest", "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "schedule_digest", "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        if not self.sessions.url:
            self._audit(now, remote, "schedule_digest", "refused", "no_session_store", claims, business=business)
            return NOT_FOUND
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        text, title, url = (data or {}).get("body"), (data or {}).get("title"), (data or {}).get("digest_url")
        if (not isinstance(data, dict) or set(data) - {"schema", "schedule", "title", "body", "digest_url"} or data.get("schema") != 1
                or not isinstance(data.get("schedule"), str) or not _SCHEDULE_ID_RE.fullmatch(data["schedule"])
                or not isinstance(title, str) or not 1 <= len(title) <= 200 or re.search(r"[\x00-\x1f\x7f]", title)
                or not isinstance(text, str) or not 1 <= len(text) <= MAX_SCHEDULE_DIGEST_CHARS or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text)
                or (url is not None and (not isinstance(url, str) or not re.fullmatch(r"https://[A-Za-z0-9.-]{1,200}/[!-~]{0,390}", url)))):
            self._audit(now, remote, "schedule_digest", "refused", "not_a_digest", claims, business=business, bytes=size)
            return 400, {"error": "bad_request", "reason": "not a digest"}
        settings = self.settings
        if self.feeds.tokens.seen(claims["jti"], now) or not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, "schedule_digest", "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        token = self.sessions.token()
        if token is None:
            self._audit(now, remote, "schedule_digest", "unavailable", "no_writer_token", claims, business=business)
            return UNAVAILABLE
        relayed = {"schema": 1, "schedule": data["schedule"], "run_id": int(grant.run_id), "run_attempt": int(grant.run_attempt), "title": title,
                   "body": text, "digest_url": url}
        parts = urllib.parse.urlsplit(self.sessions.url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        try:
            status, raw = self.sessions.send(f"{parts.scheme}://{parts.netloc}/v1/schedule/digest", headers,
                                             json.dumps(relayed, separators=(",", ":"), ensure_ascii=True).encode("ascii"), SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(self.clock(), remote, "schedule_digest", "unavailable", error.reason[:60], claims, business=business)
            return UNAVAILABLE
        if status in (200, 400, 404, 409):
            try:
                document = _json_object(raw)
            except ValueError:
                return 502, {"error": "the session store did not answer as expected"}
            self._audit(self.clock(), remote, "schedule_digest", "relayed", "ok" if status == 200 else "store_refused", claims, business=business,
                        store_status=status, schedule=data["schedule"], chars=len(text))
            return status, document
        self._audit(self.clock(), remote, "schedule_digest", "failed", "store_refused", claims, business=business, store_status=status)
        return (503, {"error": "unavailable"}) if status == 503 else (502, {"error": "the session store did not answer as expected"})

    def schedule_feedback(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For a `feedback-read` schedule's observe job (docs/schedules.md,
        "Feedback"): its company's owners' feedback of the last 1 to 30
        days, read only, from the session store's `POST
        /v1/schedule/feedback` with the broker's writer token. By the
        observe job's identity (`authorise_observe`), once per token; the
        company is the token's, never the body's. Counts per target for any
        job; the owners' words only for an owners-only job (`audience:
        owners`, as for admin reads). The store's answer is held to its
        shape and sizes, and refused when it holds words nobody asked for.
        Nothing of it is kept here, and the log has counts only.
        {"schema": 1, "schedule", "days", "audience"?}."""
        event = "schedule_feedback"
        now = self.clock()
        size = len(body)
        if size > MAX_SCHEDULE_FEEDBACK_BYTES:
            self._audit(now, remote, event, "refused", "too_large", bytes=size)
            return TOO_LARGE
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, event, "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_observe(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, event, "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, event, "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        days = (data or {}).get("days")
        if (not isinstance(data, dict) or set(data) - {"schema", "schedule", "days", "audience"} or data.get("schema") != 1
                or isinstance(data.get("schema"), bool) or not isinstance(data.get("schedule"), str) or not _SCHEDULE_ID_RE.fullmatch(data["schedule"])
                or isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_FEEDBACK_DAYS
                or data.get("audience", "members") not in ("members", "owners")):
            self._audit(now, remote, event, "refused", "not_a_request", claims, business=business, bytes=size)
            return 400, {"error": "bad_request", "reason": "the body is {\"schema\": 1, \"schedule\", \"days\": 1 to 30}, "
                         "with \"audience\": \"owners\" for an owners-only job"}
        if not self.sessions.url:
            self._audit(now, remote, event, "refused", "no_session_store", claims, business=business)
            return NOT_FOUND
        settings = self.settings
        if self.feeds.tokens.seen(claims["jti"], now) or not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, event, "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        token = self.sessions.token()
        if token is None:
            self._audit(now, remote, event, "unavailable", "no_writer_token", claims, business=business)
            return UNAVAILABLE
        words = data.get("audience") == "owners"
        parts = urllib.parse.urlsplit(self.sessions.url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        try:
            status, raw = self.sessions.send(f"{parts.scheme}://{parts.netloc}/v1/schedule/feedback", headers,
                                             json.dumps({"schema": 1, "days": days, "comments": words}, separators=(",", ":")).encode("ascii"),
                                             SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(self.clock(), remote, event, "unavailable", error.reason[:60], claims, business=business)
            return UNAVAILABLE
        if status != 200:
            self._audit(self.clock(), remote, event, "failed", "store_refused", claims, business=business, store_status=status)
            return (503, {"error": "unavailable"}) if status == 503 else (502, {"error": "the session store did not answer as expected"})
        try:
            document = _json_object(raw)
        except ValueError:
            document = None
        problem = feedback_answer_problem(document, days, words)
        if problem is not None:
            self._audit(self.clock(), remote, event, "failed", f"store_answer_{problem}", claims, business=business)
            return 502, {"error": "the session store did not answer as expected"}
        payload = json.dumps(document, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            payload = payload.replace(character, f"\\u{ord(character):04x}")
        self._audit(self.clock(), remote, event, "served", "ok", claims, business=business, schedule=data["schedule"], days=days,
                    targets=len(document["targets"]), comments=sum(len(t.get("comments", ())) for t in document["targets"]), bytes=len(payload))
        return 200, payload.encode("ascii")

    def admin_fingerprint(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job (docs/schedules.md, "Starting on an event"):
        whether one job's named admin reads changed, as a SHA-256 of each
        answer held to its shape, never the answer. {"schema": 1, "queries":
        [the job's trigger reads], "audience": "members" | "owners"}: as for
        the job's own read (`AdminDesk.read`), a read the lab marks for owners
        is `not_allowed` unless the job is owners-only, so a members job can
        never learn that an owners' number changed. Each read is read again at
        most every FINGERPRINT_SECONDS; the log has names and counts only."""
        size = len(body)
        if size > MAX_FINGERPRINT_BYTES:
            self._audit(self.clock(), remote, "admin_fingerprint", "refused", "too_large", bytes=size)
            return TOO_LARGE
        found, answer = self._tick("admin_fingerprint", authorization, remote, size)
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        names = (data or {}).get("queries")
        if (not isinstance(data, dict) or set(data) - {"schema", "queries", "audience"} or data.get("schema") != 1
                or data.get("audience", "members") not in ("members", "owners") or not isinstance(names, list)
                or not 1 <= len(names) <= admin_module.MAX_QUERIES or len(set(names)) != len(names)
                or not all(isinstance(n, str) and admin_module._NAME_RE.fullmatch(n) for n in names)):
            self._audit(self.clock(), remote, "admin_fingerprint", "refused", "not_a_request", claims, business=business)
            return 400, {"error": "bad_request", "reason": "the body is {\"schema\": 1, \"queries\": [names], \"audience\"}"}
        if business not in self.admin.sites:
            return NOT_FOUND
        owners = data.get("audience") == "owners"
        now = self.clock()
        cache = self.__dict__.setdefault("_fingerprints", {})
        due = [n for n in names if not (cache.get((business, n, owners)) and now - cache[(business, n, owners)][0] < FINGERPRINT_SECONDS)]
        if due:
            try:
                results = self.admin.read(business, due, owners)
            except AdminError as error:
                self._audit(self.clock(), remote, "admin_fingerprint", "failed", error.reason[:60], claims, business=business)
                return 502, {"error": "the admin system did not answer as expected", "reason": error.reason[:60]}
            for name in due:
                result = results.get(name) or {"status": "failed"}
                sha = (hashlib.sha256(json.dumps(result["data"], sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()
                       if result.get("status") == "ok" else None)
                cache[(business, name, owners)] = (now, result.get("status"), sha)
        out = {n: {"status": cache[(business, n, owners)][1], "fingerprint": cache[(business, n, owners)][2]} for n in names}
        self._audit(self.clock(), remote, "admin_fingerprint", "answered", "ok", claims, business=business, asked=len(names), read=len(due))
        return 200, {"schema": 1, "results": out}

    def sessions_held(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: which of its ledger lines the session store
        holds already (`{"adapter": "gh-ledger", "keys": [...]}`), relayed to
        the store's `/v1/held` with the relay's writer token, for the business
        the identity token names. The tick then sends only the lines the
        store does not hold. Strictly shaped; nothing of it is kept here, and
        the log has counts only."""
        size = len(body)
        if size > MAX_HELD_BYTES:
            self._audit(self.clock(), remote, "sessions_held", "refused", "too_large", bytes=size)
            return TOO_LARGE
        if not self.sessions.url:
            self._audit(self.clock(), remote, "sessions_held", "refused", "no_session_store", bytes=size)
            return NOT_FOUND
        found, answer = self._tick("sessions_held", authorization, remote, size, "/v1/sessions/held")
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        try:
            data = _json_object(body)
        except ValueError:
            return BAD_FEED
        keys, adapter = data.get("keys"), data.get("adapter")
        if (set(data) != {"adapter", "keys"} or adapter not in HELD_ADAPTERS or not isinstance(keys, list) or len(keys) > MAX_HELD_KEYS
                or not all(isinstance(k, str) and HELD_ADAPTERS[adapter].fullmatch(k) for k in keys)):
            self._audit(self.clock(), remote, "sessions_held", "refused", "not_a_request", claims, business=business, bytes=size)
            return BAD_FEED
        token = self.sessions.token()
        if token is None:
            self._audit(self.clock(), remote, "sessions_held", "unavailable", "no_writer_token", claims, business=business)
            return UNAVAILABLE
        parts = urllib.parse.urlsplit(self.sessions.url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        try:
            status, raw = self.sessions.send(f"{parts.scheme}://{parts.netloc}/v1/held", headers,
                                             json.dumps({"adapter": adapter, "keys": keys}).encode(), SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(self.clock(), remote, "sessions_held", "unavailable", error.reason[:60], claims, business=business)
            return UNAVAILABLE
        if status in (200, 400, 404):
            try:
                document = _json_object(raw)
            except ValueError:
                return 502, {"error": "the session store did not answer as expected"}
            self._audit(self.clock(), remote, "sessions_held", "relayed", "ok", claims, business=business, store_status=status, asked=len(keys),
                        held=len(document.get("held") or []) if isinstance(document.get("held"), list) else 0)
            return status, document
        self._audit(self.clock(), remote, "sessions_held", "failed", "store_refused", claims, business=business, store_status=status)
        return (503, {"error": "unavailable"}) if status == 503 else (502, {"error": "the session store did not answer as expected"})

    def sessions_choices(self, target: str, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: the choices people made on cards that are still
        to carry out (`/v1/sessions/choices`, `{"after"}`), and what came of
        one (`/v1/sessions/choices/outcome`, `{"choice_id", "state", "line"}`),
        each relayed to the session store's writers' port as the relay writer,
        for the business the identity token names. Strictly shaped; nothing of
        it is kept here."""
        event = ("sessions_choices" if target.endswith("/choices") else "sessions_questions" if target.endswith("/questions")
                 else "sessions_choice_outcome")
        if len(body) > 4096:
            self._audit(self.clock(), remote, event, "refused", "too_large", bytes=len(body))
            return TOO_LARGE
        if not self.sessions.url:
            self._audit(self.clock(), remote, event, "refused", "no_session_store")
            return NOT_FOUND
        found, answer = self._tick(event, authorization, remote, len(body))
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        try:
            data = _json_object(body)
        except ValueError:
            return BAD_FEED
        parts = urllib.parse.urlsplit(self.sessions.url)
        base = f"{parts.scheme}://{parts.netloc}"
        if event == "sessions_choices":
            after = data.get("after", 0)
            if set(data) - {"after"} or not isinstance(after, int) or isinstance(after, bool) or not 0 <= after < 2 ** 62:
                return BAD_FEED
            url, payload = f"{base}/v1/choices", {"after": after, "limit": 50}
        elif event == "sessions_questions":
            # Which of its parked ghosts' questions are settled, and how (docs/how-it-works.md,
            # "A parked run"): states only, never a word of a question or an answer.
            days = data.get("days")
            if set(data) != {"days"} or not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 15:
                return BAD_FEED
            url, payload = f"{base}/v1/questions/state", {"days": days}
        else:
            choice_id, state, line, link = data.get("choice_id"), data.get("state"), data.get("line"), data.get("url")
            # `url`: the pull request a change to a scheduled job was made in
            # (docs/sessions.md, "The Schedules screen"), this organisation's only.
            if (set(data) - {"url"} != {"choice_id", "state", "line"}
                    or not (isinstance(choice_id, str) and re.fullmatch(r"cho_[0-9a-hjkmnp-tv-z]{26}", choice_id))
                    or state not in ("done", "refused") or not (isinstance(line, str) and 1 <= len(line.strip()) and len(line) <= 200)
                    or (link is not None and not (isinstance(link, str) and re.fullmatch(r"https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}/pull/[0-9]{1,9}", link)))):
                return BAD_FEED
            url, payload = f"{base}/v1/choices/{choice_id}/outcome", {"state": state, "line": line, **({"url": link} if link else {})}
        token = self.sessions.token()
        if token is None:
            self._audit(self.clock(), remote, event, "unavailable", "no_writer_token", claims, business=business)
            return UNAVAILABLE
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        try:
            status, raw = self.sessions.send(url, headers, json.dumps(payload).encode(), SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(self.clock(), remote, event, "unavailable", error.reason[:60], claims, business=business)
            return UNAVAILABLE
        if status in (200, 400, 404):
            try:
                document = _json_object(raw)
            except ValueError:
                return 502, {"error": "the session store did not answer as expected"}
            self._audit(self.clock(), remote, event, "relayed", "ok", claims, business=business, store_status=status,
                        **({"choices": len(document.get("choices") or [])} if event == "sessions_choices" else {}),
                        **({"questions": len(document.get("questions") or [])} if event == "sessions_questions" else {}))
            return status, document
        self._audit(self.clock(), remote, event, "failed", "store_refused", claims, business=business, store_status=status)
        return (503, {"error": "unavailable"}) if status == 503 else (502, {"error": "the session store did not answer as expected"})

    def sessions_ledger(self, target: str, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The engine's ledgers in the session store (docs/sessions.md, "The
        ledgers in the store"; the related change). `POST /v1/sessions/ledger`: lines
        to keep, `{"schema": 1, "ledger", "lines", "check"?}`, relayed to the
        store's /v1/ledger/lines with the writer stamped from the identity
        token (`{"workflow": its workflow file, "run": its run}`), never from
        the body: a body that names a writer is refused. `POST
        /v1/sessions/ledger/read`: a read of them back, relayed as it came to
        /v1/ledger/read. The tick's identity, or the session store's run's;
        the store checks every field. The log has counts, never a line."""
        read = target.endswith("/read")
        event = "sessions_ledger_read" if read else "sessions_ledger"
        size, most = len(body), MAX_LEDGER_READ_BYTES if read else MAX_LEDGER_BYTES
        if size > most:
            self._audit(self.clock(), remote, event, "refused", "too_large", bytes=size)
            return TOO_LARGE
        if not self.sessions.url:
            self._audit(self.clock(), remote, event, "refused", "no_session_store", bytes=size)
            return NOT_FOUND
        found, answer = self._tick(event, authorization, remote, size, target)
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        try:
            document = _json_object(body)
        except ValueError:
            document = None
        workflow = _LEDGER_WORKFLOW_RE.fullmatch(_claim(claims, "job_workflow_ref"))
        if (not isinstance(document, dict) or document.get("schema") != 1 or not (isinstance(document.get("ledger"), str) and LEDGER_NAME_RE.fullmatch(document["ledger"])) or workflow is None
                or (not read and ("writer" in document or not isinstance(document.get("lines"), list)))):
            self._audit(self.clock(), remote, event, "refused", "bad_request", claims, business=business, bytes=size)
            return BAD_FEED
        if not read:
            # Who brought the lines: the job the identity token is of.
            document = dict(document, writer={"workflow": workflow.group(1), "run": int(grant.run_id)})
        token = self.sessions.token()
        if token is None:
            self._audit(self.clock(), remote, event, "unavailable", "no_writer_token", claims, business=business)
            return UNAVAILABLE
        parts = urllib.parse.urlsplit(self.sessions.url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        path = "/v1/ledger/read" if read else "/v1/ledger/lines"
        try:
            status, raw = self.sessions.send(f"{parts.scheme}://{parts.netloc}{path}", headers, body if read else json.dumps(document).encode(),
                                             SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(self.clock(), remote, event, "unavailable", error.reason[:60], claims, business=business)
            return UNAVAILABLE
        if status == 200:
            try:
                answered = _json_object(raw)
            except ValueError:
                answered = {}
            if read:
                self._audit(self.clock(), remote, event, "relayed", "ok", claims, business=business, ledger=document["ledger"],
                            lines=len(answered.get("lines") or []) if isinstance(answered.get("lines"), list) else 0)
            else:
                counts: dict = {}
                for result in answered.get("results") or [] if isinstance(answered.get("results"), list) else []:
                    word = result.get("result") if isinstance(result, dict) and isinstance(result.get("result"), str) else "unknown"
                    counts[word[:20]] = counts.get(word[:20], 0) + 1
                self._audit(self.clock(), remote, event, "relayed", "ok", claims, business=business, ledger=document["ledger"],
                            lines=len(document["lines"]), checked="check" in document, **counts)
            return 200, raw
        self._audit(self.clock(), remote, event, "failed", f"store_{status}", claims, business=business)
        if status == 404:
            return 502, {"error": "the session store has no ledger route: it is older than this broker"}
        return (503, {"error": "unavailable"}) if status == 503 else (status, {"error": "refused"}) if status == 400 else (502, {"error": "failed"})

    def sessions_runs(self, target: str, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The control repository's completed runs and their jobs, kept once
        in the session store (docs/sessions.md, "Runs kept once"). `POST
        /v1/sessions/runs`: runs to keep, from the session store's run or the
        tick; `POST /v1/sessions/runs/read`: a read back, for those and a
        work, review or schedule run's `ledgers` job. Relayed as they came to
        the store's /v1/runs/keep and /v1/runs/read, for the business the
        identity names and its own control repository only (a body naming
        another is refused). The log has counts only."""
        read = target.endswith("/read")
        event = "sessions_runs_read" if read else "sessions_runs"
        size, most = len(body), MAX_RUNS_READ_BYTES if read else MAX_RUNS_BYTES
        if size > most:
            self._audit(self.clock(), remote, event, "refused", "too_large", bytes=size)
            return TOO_LARGE
        if not self.sessions.url:
            self._audit(self.clock(), remote, event, "refused", "no_session_store", bytes=size)
            return NOT_FOUND
        found, answer = self._tick(event, authorization, remote, size, target)
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        try:
            document = _json_object(body)
        except ValueError:
            document = None
        control = grant.business.repository.split("/", 1)[-1].lower()
        if (not isinstance(document, dict) or document.get("schema") != 1 or not isinstance(document.get("repo"), str)
                or document["repo"].lower() != control):
            self._audit(self.clock(), remote, event, "refused", "bad_request", claims, business=business, bytes=size)
            return BAD_FEED
        token = self.sessions.token()
        if token is None:
            self._audit(self.clock(), remote, event, "unavailable", "no_writer_token", claims, business=business)
            return UNAVAILABLE
        parts = urllib.parse.urlsplit(self.sessions.url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        try:
            status, raw = self.sessions.send(f"{parts.scheme}://{parts.netloc}/v1/runs/{'read' if read else 'keep'}", headers, body, SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(self.clock(), remote, event, "unavailable", error.reason[:60], claims, business=business)
            return UNAVAILABLE
        if status == 200:
            self._audit(self.clock(), remote, event, "relayed", "ok", claims, business=business, bytes=size)
            return 200, raw
        self._audit(self.clock(), remote, event, "failed", f"store_{status}", claims, business=business)
        if status == 404:
            return 502, {"error": "the session store has no runs route: it is older than this broker"}
        return (503, {"error": "unavailable"}) if status == 503 else (status, {"error": "refused"}) if status == 400 else (502, {"error": "failed"})

    def sessions_job_posts(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The tick's lines in its company's jobs channel, relayed to the
        store's /v1/job-posts with the relay's writer token and the company
        the tick's identity is for. Results pass through; the log has counts,
        never a word."""
        return self._relay_batch("sessions_job_posts", "/v1/sessions/job-posts", "/v1/job-posts", "posts", MAX_JOB_POSTS_BYTES, "job posts",
                                 authorization, body, remote)

    def sessions_work_posts(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The ghosts' work as posts in the company's line channels
        (docs/sessions.md, "Work in the channels"), relayed to the store's
        /v1/work-posts like the job posts: the tick's identity only, the
        relay's writer token, the company the identity is for."""
        return self._relay_batch("sessions_work_posts", "/v1/sessions/work-posts", "/v1/work-posts", "posts", MAX_WORK_POSTS_BYTES, "work posts",
                                 authorization, body, remote)

    def sessions_edges(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The cards' edges the tick read (docs/sessions.md, "Card edges"),
        relayed to the store's /v1/edges like the job posts."""
        return self._relay_batch("sessions_edges", "/v1/sessions/edges", "/v1/edges", "edges", MAX_EDGES_BYTES, "edges", authorization, body, remote)

    def sessions_links(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The tick's links in the company's graph (docs/sessions.md,
        "Links"), relayed to the store's /v1/links like the job posts."""
        return self._relay_batch("sessions_links", "/v1/sessions/links", "/v1/links", "links", MAX_LINKS_BYTES, "links", authorization, body, remote)

    def _relay_batch(self, event: str, route: str, store_route: str, list_key: str, max_bytes: int, what: str, authorization: str | None,
                     body: bytes, remote: str) -> tuple:
        """One batch of the tick's, `{"schema": 1, <list_key>: [...]}`, to
        the store's `store_route` as the relay; the store checks every item.
        Results pass through; the log has counts, never a word."""
        size = len(body)
        if size > max_bytes:
            self._audit(self.clock(), remote, event, "refused", "too_large", bytes=size)
            return TOO_LARGE
        if not self.sessions.url:
            self._audit(self.clock(), remote, event, "refused", "no_session_store", bytes=size)
            return NOT_FOUND
        found, answer = self._tick(event, authorization, remote, size, route)
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        try:
            document = _json_object(body)
        except ValueError:
            document = None
        if not isinstance(document, dict) or document.get("schema") != 1 or not isinstance(document.get(list_key), list):
            self._audit(self.clock(), remote, event, "refused", "bad_request", claims, business=business, bytes=size)
            return BAD_FEED
        token = self.sessions.token()
        if token is None:
            self._audit(self.clock(), remote, event, "unavailable", "no_writer_token", claims, business=business)
            return UNAVAILABLE
        parts = urllib.parse.urlsplit(self.sessions.url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        try:
            status, raw = self.sessions.send(f"{parts.scheme}://{parts.netloc}{store_route}", headers, body, SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(self.clock(), remote, event, "unavailable", error.reason[:60], claims, business=business)
            return UNAVAILABLE
        if status == 200:
            try:
                results = _json_object(raw).get("results") or []
            except ValueError:
                results = []
            counts = {}
            for result in results:
                word = result.get("result") if isinstance(result, dict) and isinstance(result.get("result"), str) else "unknown"
                counts[word[:20]] = counts.get(word[:20], 0) + 1
            self._audit(self.clock(), remote, event, "relayed", "ok", claims, business=business, **{list_key: len(document[list_key])}, **counts)
            return 200, raw
        self._audit(self.clock(), remote, event, "failed", f"store_{status}", claims, business=business)
        if status == 404:
            return 502, {"error": f"the session store has no {what} route: it is older than this broker"}
        return (503, {"error": "unavailable"}) if status == 503 else (status, {"error": "refused"}) if status == 400 else (502, {"error": "failed"})

    def sessions_diffs(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The tick's diffs of its code-carrying steps (docs/sessions.md, "A
        step's diff"), relayed as they came to the store's
        /v1/diffs with the relay's writer token and the company the tick's
        identity is for; the store checks and screens them. Results pass
        through; the log has counts, never a line of code."""
        size = len(body)
        if size > MAX_DIFFS_BYTES:
            self._audit(self.clock(), remote, "sessions_diffs", "refused", "too_large", bytes=size)
            return TOO_LARGE
        if not self.sessions.url:
            self._audit(self.clock(), remote, "sessions_diffs", "refused", "no_session_store", bytes=size)
            return NOT_FOUND
        found, answer = self._tick("sessions_diffs", authorization, remote, size, "/v1/sessions/diffs")
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        try:
            document = _json_object(body)
        except ValueError:
            document = None
        if not isinstance(document, dict) or document.get("schema") != 1 or not isinstance(document.get("diffs"), list):
            self._audit(self.clock(), remote, "sessions_diffs", "refused", "bad_request", claims, business=business, bytes=size)
            return BAD_FEED
        token = self.sessions.token()
        if token is None:
            self._audit(self.clock(), remote, "sessions_diffs", "unavailable", "no_writer_token", claims, business=business)
            return UNAVAILABLE
        parts = urllib.parse.urlsplit(self.sessions.url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        try:
            status, raw = self.sessions.send(f"{parts.scheme}://{parts.netloc}/v1/diffs", headers, body, SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(self.clock(), remote, "sessions_diffs", "unavailable", error.reason[:60], claims, business=business)
            return UNAVAILABLE
        if status == 200:
            try:
                results = _json_object(raw).get("results") or []
            except ValueError:
                results = []
            counts = {}
            for result in results:
                word = result.get("result") if isinstance(result, dict) and isinstance(result.get("result"), str) else "unknown"
                counts[word[:20]] = counts.get(word[:20], 0) + 1
            self._audit(self.clock(), remote, "sessions_diffs", "relayed", "ok", claims, business=business, diffs=len(document["diffs"]), **counts)
            return 200, raw
        self._audit(self.clock(), remote, "sessions_diffs", "failed", f"store_{status}", claims, business=business)
        if status == 404:
            return 502, {"error": "the session store has no diffs route: it is older than this broker"}
        return (503, {"error": "unavailable"}) if status == 503 else (status, {"error": "refused"}) if status == 400 else (502, {"error": "failed"})

    def sessions_steers(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: the comments of its business's allowed actors
        on tickets ghosts work, each into the work's mailbox as a steer from
        that person (docs/sessions.md, "Comments that steer"), by the store's
        `/v1/steers` with the relay's writer token and the business the
        identity token names, as for the tick's events. The tick decided
        whose comments count; the store keeps each key once.

            {"steers": [{"key": "gh/<repo id>/<comment id>/<12 hex>", "anchor", "author", "text"}]}

        Results pass through: [{key, result: sent | present | failed, ...}].
        The log has counts, never a word."""
        size = len(body)
        if size > MAX_STEERS_BYTES:
            self._audit(self.clock(), remote, "sessions_steers", "refused", "too_large", bytes=size)
            return TOO_LARGE
        if not self.sessions.url:
            self._audit(self.clock(), remote, "sessions_steers", "refused", "no_session_store", bytes=size)
            return NOT_FOUND
        found, answer = self._tick("sessions_steers", authorization, remote, size, "/v1/sessions/steers")
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        steers = parse_steers(body)
        if steers is None:
            self._audit(self.clock(), remote, "sessions_steers", "refused", "bad_request", claims, business=business, bytes=size)
            return BAD_FEED
        token = self.sessions.token()
        if token is None:
            self._audit(self.clock(), remote, "sessions_steers", "unavailable", "no_writer_token", claims, business=business)
            return UNAVAILABLE
        parts = urllib.parse.urlsplit(self.sessions.url)
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        try:
            status, raw = self.sessions.send(f"{parts.scheme}://{parts.netloc}/v1/steers", headers, body, SESSIONS_SECONDS)
        except SessionsError as error:
            self._audit(self.clock(), remote, "sessions_steers", "unavailable", error.reason[:60], claims, business=business)
            return UNAVAILABLE
        try:
            document = _json_object(raw)
        except ValueError:
            document = None
        if status == 200 and isinstance(document, dict) and isinstance(document.get("results"), list):
            counts = {}
            for result in document["results"]:
                word = result.get("result") if isinstance(result, dict) and result.get("result") in ("sent", "present", "failed") else "unknown"
                counts[word] = counts.get(word, 0) + 1
            self._audit(self.clock(), remote, "sessions_steers", "relayed", "ok", claims, business=business, steers=len(steers), **counts)
            return 200, raw
        self._audit(self.clock(), remote, "sessions_steers", "failed", f"store_{status}", claims, business=business)
        if status == 404:
            return 502, {"error": "the session store has no steers route: it is older than this broker"}
        return (503, {"error": "unavailable"}) if status == 503 else (status, {"error": "refused"}) if status == 400 \
            else (502, {"error": "the session store did not answer as expected"})

    def sessions_notes(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job: messages between ghosts it decided (docs/
        sessions.md, "Ghost-to-ghost messages"), each into the receiver's
        session-store mailbox as a `note` from the sender's session, by the
        store's own messages route as the `ghost` writer (its same-company,
        per-pair, per-thread and reply limits all apply).

            {"notes": [{"run": "<the sending work run>", "key": "msg.<n>",
                        "anchor": "<the sender's session anchor>", "to": "ses_...", "text": "plain text"}]}

        The store's key is `run/<run>.1/<key>`: the sending run's, as the
        run's own session grant would have made it.

        At most MAX_NOTES, strictly parsed. The store keeps each key once
        (`duplicate`), so the tick sends a note again every tick for a
        while. Results: [{key, result: sent | present | failed, why}]."""
        size = len(body)
        if size > MAX_NOTES_BYTES:
            self._audit(self.clock(), remote, "sessions_notes", "refused", "too_large", bytes=size)
            return TOO_LARGE
        if not self.ghost_sessions.append_url:
            self._audit(self.clock(), remote, "sessions_notes", "refused", "no_session_store", bytes=size)
            return NOT_FOUND
        found, answer = self._tick("sessions_notes", authorization, remote, size)
        if found is None:
            return answer
        grant, claims = found
        business = grant.business.name
        notes = parse_notes(body)
        if notes is None:
            self._audit(self.clock(), remote, "sessions_notes", "refused", "bad_request", claims, business=business, bytes=size)
            return BAD_FEED
        token = self.ghost_sessions.token()
        if token is None:
            self._audit(self.clock(), remote, "sessions_notes", "unavailable", "no_ghost_token", claims, business=business)
            return UNAVAILABLE
        results = []
        for note in notes:
            headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Session-Anchor": note["anchor"], "Accept": "application/json",
                       "Content-Type": "application/json", "User-Agent": "agent-broker"}
            payload = json.dumps({"key": f"run/{note['run']}.1/{note['key']}", "to": note["to"], "kind": "note", "text": note["text"], "reply_to": None, "refs": [],
                                  "expires_in": 86400}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
            result = {"run": note["run"], "key": note["key"]}
            results.append(result)
            try:
                status, raw = self.ghost_sessions.send("POST", self.ghost_sessions.send_url, headers, payload, SESSION_STORE_SECONDS)
            except SessionsError as error:
                result.update(result="failed", why=error.reason[:40])
                continue
            try:
                answered = _json_object(raw)
            except ValueError:
                answered = {}
            said, state = str(answered.get("status") or ""), str(answered.get("state") or "")
            if status in (200, 201):
                result.update(result="present" if said == "duplicate" else "sent", why=state[:20] or "ok")
            else:
                result.update(result="failed", why=_store_reason(raw, f"store_{status}")[:60])
        counts = {word: sum(1 for r in results if r["result"] == word) for word in ("sent", "present", "failed")}
        self._audit(self.clock(), remote, "sessions_notes", "done", "ok", claims, business=business, **counts)
        return 200, {"schema": 1, "results": results}

    def _meeting(self, kind: str, desk, error_type, failed, authorization, body, remote) -> tuple:
        """For a meeting job's observe job (the identity `/v1/observe` takes,
        once per token): one call's record from the business's own tracker
        (docs/meetings.md), read only and kept nowhere. The log line has the
        date and the size only, never a word of it."""
        event = f"{kind}_meeting"
        now = self.clock()
        if len(body) > MAX_SNAPSHOT_REQUEST_BYTES:
            self._audit(now, remote, event, "refused", "too_large", bytes=len(body))
            return TOO_LARGE
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, event, "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_meeting(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, event, "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, event, "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        settings = self.settings
        if not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, event, "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        if business not in desk.sites:
            self._audit(now, remote, event, "refused", f"no_{kind}_for_business", claims, business=business)
            return NOT_FOUND
        parsed = parse_meeting_request(body)
        if parsed is None:
            self._audit(now, remote, event, "refused", "bad_request", claims, business=business, bytes=len(body))
            return BAD_FEED
        projects, documents, date = parsed
        try:
            found = desk.meeting(business, projects, date) if kind == "plane" else desk.meeting(business, projects, documents, date)
        except error_type as error:
            if error.reason in ("no_token", "no_credential"):
                self._audit(self.clock(), remote, event, "refused", f"no_{kind}_token", claims, business=business)
                return NOT_FOUND
            self._audit(self.clock(), remote, event, "failed", error.reason[:60], claims, business=business, **{f"{kind}_status": error.status})
            return failed
        answer = meeting_answer(kind, found, "" if found else "no call record for that date in the business's tracker")
        payload = json.dumps(answer, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            payload = payload.replace(character, f"\\u{ord(character):04x}")
        self._audit(self.clock(), remote, event, "served", "ok" if found else "none", claims, business=business,
                    date=(found or {}).get("date"), chars=len((found or {}).get("text") or ""))
        return 200, payload.encode("ascii")

    def _snapshot(self, kind: str, desk, error_type, failed, authorization, body, remote) -> tuple:
        """For a schedule's observe job (the identity `/v1/observe` takes,
        once per token across both): a read-only snapshot of its business's
        tracker (`PlaneDesk.snapshot`, linear.py `LinearDesk.snapshot`). The
        tick's identity is not this one: it is refused here. 404 when the
        business has no such tracker or no credential; 502 when the tracker
        did not answer as asked. The log line has counts only."""
        event = f"{kind}_snapshot"
        now = self.clock()
        size = len(body)
        if size > MAX_SNAPSHOT_REQUEST_BYTES:
            self._audit(now, remote, event, "refused", "too_large", bytes=size)
            return TOO_LARGE
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, event, "refused", "no_bearer_token", bytes=size)
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_observe(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, event, "refused", refused.reason, refused.claims, bytes=size)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, event, "unavailable", "signing_keys_unavailable", bytes=size)
            return UNAVAILABLE
        business = grant.business.name
        settings = self.settings
        if not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, event, "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        if business not in desk.sites:
            self._audit(now, remote, event, "refused", f"no_{kind}_for_business", claims, business=business)
            return NOT_FOUND
        parsed = parse_snapshot_request(body, asks=True)
        if parsed is None:
            self._audit(now, remote, event, "refused", "bad_request", claims, business=business, bytes=size)
            return BAD_FEED
        projects, documents, asks = parsed
        try:
            document = desk.snapshot(business, projects, documents, asks=asks) if kind == "plane" else desk.snapshot(business, projects, documents)
            if asks and kind != "plane":
                document = dict(document, asks=[], asks_note="Linear's issues are not read for the owner's requests")
        except error_type as error:
            if error.reason == "no_token":
                self._audit(self.clock(), remote, event, "refused", f"no_{kind}_token", claims, business=business)
                return NOT_FOUND
            self._audit(self.clock(), remote, event, "failed", error.reason[:60], claims, business=business, **{f"{kind}_status": error.status})
            return failed
        payload = json.dumps(document, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            payload = payload.replace(character, f"\\u{ord(character):04x}")
        count = sum(len(project["items"]) for project in document["projects"])
        self._audit(self.clock(), remote, event, "served", "ok", claims, business=business, items=count, documents=len(document["documents"]),
                    bytes=len(payload), **({"asks": len(document.get("asks") or [])} if asks else {}))
        return 200, payload.encode("ascii")

    def traces_costs(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For a schedule's observe job (the identity `/v1/observe` takes,
        once per token): its business's model usage over the last days, from
        the lab's trace store (tracesread.py), counts and names only. 404 when
        the lab reads no trace store for it; 502 when the store did not
        answer. The log line has counts only."""
        event = "traces_costs"
        now = self.clock()
        if len(body) > MAX_SNAPSHOT_REQUEST_BYTES:
            self._audit(now, remote, event, "refused", "too_large", bytes=len(body))
            return TOO_LARGE
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, event, "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_observe(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, event, "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, event, "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        settings = self.settings
        if not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, event, "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        if self.traces is None or not self.traces.serves(business):
            self._audit(now, remote, event, "refused", "no_traces_for_business", claims, business=business)
            return NOT_FOUND
        try:
            asked = json.loads(body or b"{}")
        except ValueError:
            asked = None
        days = asked.get("days", 7) if isinstance(asked, dict) and set(asked) <= {"days"} else None
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= tracesread.MAX_DAYS:
            self._audit(now, remote, event, "refused", "bad_request", claims, business=business)
            return BAD_FEED
        try:
            document = self.traces.costs(business, days)
        except tracesread.TracesError as error:
            self._audit(self.clock(), remote, event, "failed", str(error)[:60], claims, business=business)
            return 502, b'{"error":"the trace store did not answer"}'
        payload = json.dumps(document, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            payload = payload.replace(character, f"\\u{ord(character):04x}")
        self._audit(self.clock(), remote, event, "served", "ok", claims, business=business, generations=document["coverage"]["generations"],
                    bytes=len(payload))
        return 200, payload.encode("ascii")

    def traces_scores(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For a schedule's observe job (the identity `/v1/observe` takes, once
        per token): its business's work runs' quality scores, counted by code
        from its ledgers (agents agentlib/attemptscores.py), written on each
        run's trace in the trace store (tracesread.py). A score names a run,
        never a trace: the trace is named from the run and this business.
        404 when the lab reads no trace store for it; 400 for anything odd;
        502 when the store did not answer. The log line has counts only."""
        event = "traces_scores"
        now = self.clock()
        if len(body) > MAX_TRACE_SCORES_BYTES:
            self._audit(now, remote, event, "refused", "too_large", bytes=len(body))
            return TOO_LARGE
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, event, "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_observe(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, event, "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, event, "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        settings = self.settings
        if not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, event, "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        if self.traces is None or not self.traces.serves(business):
            self._audit(now, remote, event, "refused", "no_traces_for_business", claims, business=business)
            return NOT_FOUND
        try:
            scores = tracesread.check_scores(json.loads(body or b"{}"))
        except (ValueError, tracesread.TracesConfigError):
            self._audit(now, remote, event, "refused", "bad_request", claims, business=business)
            return BAD_FEED
        try:
            done = self.traces.write_scores(business, scores)
        except tracesread.TracesError as error:
            self._audit(self.clock(), remote, event, "failed", str(error)[:60], claims, business=business)
            return 502, b'{"error":"the trace store did not answer"}'
        self._audit(self.clock(), remote, event, "served", "ok", claims, business=business, scores=done["written"])
        return 200, json.dumps({"schema": 1, "written": done["written"], "refused": 0}).encode("ascii")

    def hub_mirror(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's report step, by its identity token: mirror the
        external tickets its ghosts work on into the business's internal
        workspace (`PlaneDesk.mirror`), reading each ticket from the
        business's own tracker (linear.py `LinearDesk.mirror_meta`) under
        the privacy rule the request names (`mirror_fields`). 404 when the
        business lacks either side; 502 when one did not answer. The log
        line has counts only, never a title."""
        event = "hub_mirror"
        found, answer = self._plane(event, authorization, body, remote, MAX_MIRROR_BYTES, parse_mirror_request)
        if found is None:
            return answer
        business, request, claims = found
        if business not in self.linear.sites:
            self._audit(self.clock(), remote, event, "refused", "no_linear_for_business", claims, business=business)
            return NOT_FOUND
        try:
            meta = self.linear.mirror_meta(business, [item["item"] for item in request["items"]])
        except LinearError as error:
            self._audit(self.clock(), remote, event, "failed", error.reason[:60], claims, business=business, linear_status=error.status)
            return LINEAR_FAILED
        entries = [{**item, "fields": mirror_fields(request["source"], meta["issues"].get(item["item"]), meta["viewer"], request["policy"])}
                   for item in request["items"]]
        try:
            results = self.plane.mirror(business, request["source"], request["project"], entries)
        except PlaneError as error:
            now = self.clock()
            if error.reason == "no_token":
                self._audit(now, remote, event, "refused", "no_plane_token", claims, business=business)
                return NOT_FOUND
            self._audit(now, remote, event, "failed", error.reason[:60], claims, business=business, plane_status=error.status)
            return PLANE_FAILED
        counts = {word: sum(1 for r in results if r["result"] == word) for word in ("mirrored", "failed")}
        link_only = sum(1 for e in entries if e["fields"].get("link_only"))
        told = self._tell_ticket(business, results)
        # Why each failed item failed, as reason codes and counts (`upsert_405`, `comment_403`,
        # `unknown_project`, ...): never a ticket, a title or what Plane answered.
        why: dict = {}
        for r in results:
            if r["result"] == "failed":
                code = r.get("why") if isinstance(r.get("why"), str) and _REASON_CODE_RE.fullmatch(r.get("why") or "") else "other"
                why[code] = why.get(code, 0) + 1
        self._audit(self.clock(), remote, event, "served", "ok", claims, business=business, items=len(entries), link_only=link_only, **counts,
                    **({"failed_why": dict(sorted(why.items())[:MAX_FAILED_WHY])} if why else {}), **told)
        return 200, {"schema": 1, "results": [{k: v for k, v in r.items() if k != "url"} for r in results]}

    def _tell_ticket(self, business: str, results: list) -> dict:
        """The external ticket told where its ghost works (docs/hub.md, "The
        ticket knows its item"): for each item mirrored with a reference and
        an address, one keyed comment on the Linear ticket naming the
        internal item, with its link. Linear keeps each key once
        (linear.py `comment_id`), so every pass may ask. Counts only for the
        log: told (new), present, and failed with reason codes; a Linear that
        did not answer is a count, never a failed mirror."""
        updates = [{"item": r["item"], "project": "", "key": f"hub/{r['ref']}", "state": "", "assignee": "",
                    "text": f"The ghosts' own item for this ticket is {r['ref']}, in the ghosts' workspace: their working notes and state are there; "
                            "this ticket stays the record.",
                    "links": [{"title": f"{r['ref']} in the ghosts' workspace", "url": r["url"]}]}
                   for r in results if r["result"] == "mirrored" and r.get("ref") and r.get("url")]
        if not updates:
            return {}
        try:
            answered = self.linear.updates(business, updates)
        except LinearError as error:
            return {"told_failed": len(updates), "told_why": {error.reason[:40] or "other": len(updates)}}
        out = {"told": sum(1 for a in answered if a.get("result") == "posted"), "told_present": sum(1 for a in answered if a.get("result") == "present")}
        failed = [a for a in answered if a.get("result") == "failed"]
        if failed:
            why: dict = {}
            for a in failed:
                code = a.get("why") if isinstance(a.get("why"), str) and _REASON_CODE_RE.fullmatch(a.get("why") or "") else "other"
                why[code] = why.get(code, 0) + 1
            out.update(told_failed=len(failed), told_why=dict(sorted(why.items())[:MAX_FAILED_WHY]))
        return out

    def plane_index(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's session step, by its identity token (`_tick`): the
        metadata of its business's Plane projects (`PlaneDesk.index`), for
        the session store's tracker projection. Never a description, a
        comment or an address. 404 when the business has no Plane or no
        token; 502 when Plane did not answer as asked. The log line has
        counts only."""
        event = "plane_index"
        found, answer = self._plane(event, authorization, body, remote, MAX_SNAPSHOT_REQUEST_BYTES, parse_index_request, route="/v1/plane/index")
        if found is None:
            return answer
        business, projects, claims = found
        try:
            document = self.plane.index(business, projects)
        except PlaneError as error:
            now = self.clock()
            if error.reason == "no_token":
                self._audit(now, remote, event, "refused", "no_plane_token", claims, business=business)
                return NOT_FOUND
            self._audit(now, remote, event, "failed", error.reason[:60], claims, business=business, plane_status=error.status)
            return PLANE_FAILED
        payload = json.dumps(document, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            payload = payload.replace(character, f"\\u{ord(character):04x}")
        counts = {key: sum(len(project[key]) for project in document["projects"]) for key in ("items", "cycles", "modules", "intake")}
        self._audit(self.clock(), remote, event, "served", "ok", claims, business=business, bytes=len(payload), **counts)
        return 200, payload.encode("ascii")

    def linear_index(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The same for its Linear (linear.py `LinearDesk.index`), under the
        privacy rule the request names: an untrusted author's issue is a
        neutral title and no labels. 404 when the business has no Linear or
        no credential; 502 when Linear did not answer as asked. The log line
        has counts only."""
        event = "linear_index"
        found, answer = self._plane(event, authorization, body, remote, MAX_SNAPSHOT_REQUEST_BYTES, parse_linear_index_request, desk=self.linear,
                                    kind="linear", route="/v1/linear/index")
        if found is None:
            return answer
        business, (teams, policy), claims = found
        try:
            document = self.linear.index(business, teams, policy)
        except LinearError as error:
            now = self.clock()
            if error.reason == "no_token":
                self._audit(now, remote, event, "refused", "no_linear_token", claims, business=business)
                return NOT_FOUND
            self._audit(now, remote, event, "failed", error.reason[:60], claims, business=business, linear_status=error.status)
            return LINEAR_FAILED
        payload = json.dumps(document, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            payload = payload.replace(character, f"\\u{ord(character):04x}")
        counts = {key: sum(len(project[key]) for project in document["projects"]) for key in ("items", "cycles")}
        neutral = sum(1 for project in document["projects"] for item in project["items"] if item.get("link_only"))
        self._audit(self.clock(), remote, event, "served", "ok", claims, business=business, bytes=len(payload), neutral=neutral, **counts)
        return 200, payload.encode("ascii")

    def lab_pins_token(self, authorization: str | None, remote: str = "") -> tuple:
        """For the lab's pin workflow (labpins.py; docs/lab-pins.md): its
        round's two tokens, by its identity token alone. The answer is the
        only place a token appears; the log line says what was decided."""
        now = self.clock()
        desk = self.lab_pins
        if desk.config is None:
            self._audit(now, remote, "lab_pins", "refused", "no_lab_pins_config")
            return NOT_FOUND
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "lab_pins", "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
        except Refused as refused:
            self._audit(now, remote, "lab_pins", "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "lab_pins", "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        try:
            run_id, attempt = labpins_module.authorise(claims, desk.config)
        except labpins_module.Refused as refused:
            self._audit(now, remote, "lab_pins", "refused", refused.reason, claims)
            return FORBIDDEN
        settings = self.settings
        if self.feeds.tokens.seen(claims["jti"], now) or not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, "lab_pins", "refused", "replayed_token", claims)
            return FORBIDDEN
        minted, why = desk.tokens(now)
        if minted is None:
            self._audit(now, remote, "lab_pins", "unavailable", why, claims, run_id=run_id, run_attempt=attempt)
            return 503, {"error": "unavailable", "reason": re.sub(r"[^a-z0-9_]", "_", why[:60].lower())}
        self._audit(now, remote, "lab_pins", "minted", "ok", claims, run_id=run_id, run_attempt=attempt, repository=desk.config.repository,
                    reads=list(desk.config.reads))
        return 200, dict(minted, repository=desk.config.repository, reads=list(desk.config.reads))

    def cache_route(self, what: str, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For cache.yml's jobs: whether a cache exists, a signed upload of
        one archive, and its manifest once it is there (cache.py). The
        business is the identity token's; nothing in the body names one."""
        now = self.clock()
        event = f"cache_{what}"
        if self.cache.config is None:
            self._audit(now, remote, event, "refused", "no_cache_config")
            return NOT_FOUND
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, event, "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_cache(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, event, "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, event, "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        settings = self.settings
        if self.feeds.tokens.seen(claims["jti"], now) or not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, event, "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        if not self.cache.configured(business):
            self._audit(now, remote, event, "refused", "business_not_configured", claims, business=business)
            return FORBIDDEN
        fields = {"status": {"repo", "ecosystem", "arch", "key"}, "upload": {"repo", "ecosystem", "arch", "key", "sha256", "bytes"},
                  "commit": cache_module.MANIFEST_FIELDS}[what]
        data = cache_module.read_request(body, fields)
        directory = cache_module._object_dir(data) if data is not None else None
        if directory is None:
            self._audit(now, remote, event, "refused", "bad_request", claims, business=business)
            return 400, {"error": "bad_request"}
        where = {"business": business, "repo": data["repo"], "ecosystem": data["ecosystem"], "arch": data["arch"], "key": data["key"][:12]}
        # A repository is named alone: the bucket is the business's own, so a
        # name can never reach another business's caches.
        if what == "status":
            found, why = self.cache.exists(business, directory)
            if found is None:
                self._audit(now, remote, event, "unavailable", why, claims, **where)
                return UNAVAILABLE
            self._audit(now, remote, event, "answered", "ok", claims, exists=found, **where)
            return 200, {"exists": found}
        limit = self.cache.config.businesses[business].max_bytes
        if what == "upload":
            size, sha = data["bytes"], data["sha256"]
            if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= limit or not isinstance(sha, str) \
                    or not cache_module._HEX_RE.fullmatch(sha):
                self._audit(now, remote, event, "refused", "bad_request", claims, **where)
                return 400, {"error": "bad_request"}
            found, why = self.cache.exists(business, directory)
            if found is None:
                self._audit(now, remote, event, "unavailable", why, claims, **where)
                return UNAVAILABLE
            if found:
                self._audit(now, remote, event, "refused", "exists", claims, **where)
                return 409, {"error": "exists"}
            url, why = self.cache.upload_url(business, directory, sha)
            if not url:
                self._audit(now, remote, event, "unavailable", why, claims, **where)
                return UNAVAILABLE
            self._audit(now, remote, event, "signed", "ok", claims, bytes=size, **where)
            return 200, {"url": url, "expires_in": cache_module.UPLOAD_SECONDS}
        why = cache_module.check_manifest(data, limit)
        if why is not None:
            self._audit(now, remote, event, "refused", f"bad_{why}", claims, **where)
            return 400, {"error": "bad_request", "field": why}
        status, why = self.cache.commit(business, data)
        self._audit(now, remote, event, "committed" if status == 200 else "refused", why or "ok", claims, bytes=data["bytes"], **where)
        if status == 200:
            return 200, {"status": "committed"}
        if status == 409:
            return 409, {"error": why}
        return UNAVAILABLE

    def observe(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For a schedule's observe job: the lab's numbers, every query the
        configuration names, for the business its identity token names."""
        now = self.clock()
        if self.observe_desk.config is None:
            self._audit(now, remote, "observe", "refused", "no_observe_config")
            return NOT_FOUND
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "observe", "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_observe(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, "observe", "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "observe", "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        try:
            data = _json_object(body) if body else {}
        except ValueError:
            data = None
        if data != {"schema": 1}:
            self._audit(now, remote, "observe", "refused", "not_a_request", claims, business=business)
            return 400, {"error": "bad_request", "reason": "the body is {\"schema\": 1}"}
        if business not in self.observe_desk.config.businesses:
            self._audit(now, remote, "observe", "refused", "business_not_configured", claims, business=business)
            return FORBIDDEN
        settings = self.settings
        if self.feeds.tokens.seen(claims["jti"], now) or not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, "observe", "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        if not self.observe_desk.admit(business, now):
            self._audit(now, remote, "observe", "refused", "too_soon", claims, business=business)
            return TOO_MANY
        results = self.observe_desk.run()
        ok = sum(1 for r in results.values() if r.get("status") == "ok")
        self._audit(self.clock(), remote, "observe", "answered", "ok", claims, business=business, queries=len(results), answered=ok)
        answer = {"schema": 1, "taken_at": _utc(self.clock()), "results": results, "credentials": {"schema": 1, "items": self.credentials(business)}}
        # The business's spend against its budgets (docs/tools.md): for the
        # doctor's warning at 80% and its report of refusals.
        if self.acts.site(business) is not None:
            answer["spend"] = {"schema": 1, "items": self.acts.totals(business)}
        # Its cloud identity (docs/gcp.md): the provider's key ids against the
        # one signing the lab's tokens now, certificates near their end, the
        # acts of today. For the doctor's rotation and certificate checks.
        cloud = self.gcp.observe(business)
        if cloud is not None:
            answer["gcp"] = cloud
        # Its runs whose engine went quiet while it runs (docs/shift-doctor.md, "Silent waits").
        answer["quiet_runs"] = {"schema": 1, "limit_minutes": QUIET_LIMIT_SECONDS // 60, "items": self.ghost_sessions.grants.quiet(business, self.clock())}
        return 200, answer

    def admin_read(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For a schedule's observe job: the queries of its business's admin
        configuration that the job names (admin.py `AdminDesk.read`), answers
        held to their shapes. The body is {"schema": 1, "queries": [names]}
        (its schedule's `admin_reads`), or {"schema": 1} for a job that names
        none, which gets only the queries marked `any_job`. A job chooses
        among the configured queries only, never a tool or an argument."""
        now = self.clock()
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "admin_read", "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_observe(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, "admin_read", "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "admin_read", "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        try:
            data = _json_object(body) if body else {}
        except ValueError:
            data = None
        names = data.get("queries") if isinstance(data, dict) else None
        if (not isinstance(data, dict) or data.get("schema") != 1 or set(data) - {"schema", "queries", "audience"}
                or data.get("audience", "members") not in ("members", "owners")
                or ("queries" in data and (not isinstance(names, list) or not 1 <= len(names) <= admin_module.MAX_QUERIES
                                           or not all(isinstance(n, str) and admin_module._NAME_RE.fullmatch(n) for n in names)
                                           or len(set(names)) != len(names)))):
            self._audit(now, remote, "admin_read", "refused", "not_a_request", claims, business=business)
            return 400, {"error": "bad_request", "reason": "the body is {\"schema\": 1}, with `queries`: 1 to "
                         f"{admin_module.MAX_QUERIES} distinct query names when the job names its reads"}
        if business not in self.admin.sites:
            self._audit(now, remote, "admin_read", "refused", "no_admin_system", claims, business=business)
            return NOT_FOUND
        catalog = self.acts.catalog(business)
        settings = self.settings
        if self.feeds.tokens.seen(claims["jti"], now) or not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, "admin_read", "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        try:
            # `audience: owners`: the job is owners-only, so the reads marked so are read too (docs/schedules.md, "Owners only").
            results = self.admin.read(business, names, data.get("audience") == "owners")
        except AdminError as error:
            if error.reason == "token_refused":
                self.book.refused(business, "admin_client", "oauth_app", "token_refused")
            # Which reads the job asked for, by name, and why the read failed:
            # `token_timeout`, `initialize_unreachable`, `token_refused`, ...
            self._audit(self.clock(), remote, "admin_read", "failed", error.reason[:60], claims, business=business, admin_status=error.status,
                        named=len(names or ()), queries={name: {"status": "failed", "why": error.reason[:60]} for name in (names or ["any_job"])})
            return 502, {"error": "the admin system did not answer as expected", "reason": error.reason[:60]}
        self.book.ok(business, "admin_client", "oauth_app")
        counts = {word: sum(1 for r in results.values() if r["status"] == word) for word in ("ok", "refused", "failed", "not_listed", "not_allowed")}
        # Per query: its status, how long its call took and how big the answer was, and why it
        # failed or was refused (a reason code or a path, never a value).
        queries = {name: {"status": r["status"], **(getattr(self.admin, "timings", {}) or {}).get(name, {}),
                          **({"why": str(r.get("why", ""))[:80]} if r["status"] != "ok" else {}),
                          # How many fields its shape does not name were taken out (their paths go to the job).
                          **({"dropped": len(r["dropped"])} if r.get("dropped") else {})} for name, r in results.items()}
        # `named`: how many reads the job named (0: it named none, and got those marked `any_job`).
        self._audit(self.clock(), remote, "admin_read", "answered", "ok", claims, business=business, **counts, queries=queries,
                    named=len(names or ()))
        answer = {"schema": 1, "taken_at": _utc(self.clock()), "results": results}
        if catalog is not None:
            # What the job may make, and what is left of each budget (docs/tools.md).
            answer["acts"] = catalog
        payload = json.dumps(answer, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            payload = payload.replace(character, f"\\u{ord(character):04x}")
        return 200, payload.encode("ascii")

    def google_read(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For a schedule's observe job: the reads its schedule names, from
        its business's Google Workspace (google_desk.py `GoogleDesk.read`), body
        `{"schema": 1, "reads": [{"op": "calendar" | "files" | "file" |
        "meeting", "args": {...}}]}`, at most MAX_GOOGLE_READS. Each answer
        is `ok` with its data, `refused` (an argument or a rule, `why`) or
        `failed` (`consent_needed`: a person must sign in again). The log
        line has the ops and counts, never a title or a word.

        The reads cover every Google account the business connected for its
        agents (docs/google.md, "Several accounts"), narrowed by the body's
        `accounts` (1 to 8 names) when it names some. A `meeting` read also
        reaches the accounts kept for the meeting agent: the call's notes
        are what those are for. VECTOR's desk (its records job, which reads
        the call's notes only) is the meeting agent itself."""
        now = self.clock()
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "google_read", "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            # A schedule's observe job; or the desk's records job, for the call's notes only (below).
            grant = authorise_meeting(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, "google_read", "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "google_read", "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        try:
            data = _json_object(body) if body else {}
        except ValueError:
            data = None
        reads = data.get("reads") if isinstance(data, dict) else None
        wanted = parse_google_accounts(data["accounts"]) if isinstance(data, dict) and "accounts" in data else ()
        if (not isinstance(data, dict) or set(data) - {"accounts"} != {"schema", "reads"} or data.get("schema") != 1 or not isinstance(reads, list)
                or not 1 <= len(reads) <= MAX_GOOGLE_READS or wanted is None
                or not all(isinstance(r, dict) and set(r) <= {"op", "args"} and r.get("op") in GOOGLE_READS and isinstance(r.get("args", {}), dict) for r in reads)):
            self._audit(now, remote, "google_read", "refused", "not_a_request", claims, business=business)
            return 400, {"error": "bad_request", "reason": f"the body is {{\"schema\": 1, \"reads\": [1 to {MAX_GOOGLE_READS} of {{op, args}}], "
                                                           "\"accounts\": [optional, 1 to 8 names]}"}
        desk = claims.get("job_workflow_ref") == grant.business.workflow_ref(DESK_WORKFLOW)
        if desk and any(r["op"] != "meeting" for r in reads):
            self._audit(now, remote, "google_read", "refused", "desk_reads_meetings_only", claims, business=business)
            return FORBIDDEN
        if business not in self.google.sites:
            self._audit(now, remote, "google_read", "refused", "no_google_for_business", claims, business=business)
            return NOT_FOUND
        settings = self.settings
        if self.feeds.tokens.seen(claims["jti"], now) or not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, "google_read", "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        if self.google.note is None:
            self.google.note = google_noter(self.book)
        results = [self._google_one(business, read["op"], read.get("args", {}), self.google.granted(business, wanted, read["op"] == "meeting"))
                   for read in reads]
        counts = {word: sum(1 for r in results if r["status"] == word) for word in ("ok", "refused", "failed")}
        why = sorted({r["why"] for r in results if r["status"] != "ok"})[:6]
        self._audit(self.clock(), remote, "google_read", "answered", "ok", claims, business=business, ops=[r["op"] for r in reads], why=why, **counts)
        payload = json.dumps({"schema": 1, "taken_at": _utc(self.clock()), "results": results}, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            payload = payload.replace(character, f"\\u{ord(character):04x}")
        return 200, payload.encode("ascii")

    def google_calendar(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's session step, by its identity token: the events of
        the calendars its business marked `shareable` (google_desk.py
        `GoogleDesk.shareable`), from the start of today in the business's
        time zone for `days` (1 to 31): id, start, end, all-day, title and
        `call` or `event`. Never a private event, an attendee or a
        description. The log line has the count only."""
        event = "google_calendar"

        def parse(raw: bytes):
            try:
                data = _json_object(raw)
            except ValueError:
                return None
            days = data.get("days")
            if set(data) != {"schema", "days"} or data.get("schema") != 1 or isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 31:
                return None
            return days

        found, answer = self._plane(event, authorization, body, remote, MAX_BODY_BYTES, parse, self.google, "google", route="/v1/google/calendar")
        if found is None:
            return answer
        business, days, claims = found
        zone = ZoneInfo(self.google.sites[business].time_zone)
        today = datetime.fromtimestamp(self.clock(), zone).replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            events = self.google.shareable(business, today, today + timedelta(days=days))
        except GoogleError as error:
            if error.reason in ("consent_needed", "not_signed_in", "token_refused", "scope_missing"):
                self.book.refused(business, "google", "oauth_user", error.reason)
            self._audit(self.clock(), remote, event, "failed", error.reason[:60], claims, business=business, google_status=error.status)
            return 502, {"error": "google", "reason": error.reason[:60]}
        self.book.ok(business, "google", "oauth_user")
        self._audit(self.clock(), remote, event, "served", "ok", claims, business=business, events=len(events))
        payload = json.dumps({"schema": 1, "time_zone": self.google.sites[business].time_zone, "events": events}, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            payload = payload.replace(character, f"\\u{ord(character):04x}")
        return 200, payload.encode("ascii")

    def _google_one(self, business: str, op: str, args: dict, accounts: tuple) -> dict:
        """One read over `accounts`, as a result: ok, refused or failed. A
        Google account a person must sign in again is noted in the
        credential book under its own name (the desk's `note`), which the
        shift doctor reads."""
        if not accounts:
            return {"op": op, "status": "refused", "why": "accounts: none of these is one this business connected for its agents"}
        try:
            data = self.google.read(business, op, args, accounts)
        except GoogleRefusal as refusal:
            return {"op": op, "status": "refused", "why": refusal.why[:120]}
        except GoogleError as error:
            return {"op": op, "status": "failed", "why": error.reason[:60]}
        return {"op": op, "status": "ok", "data": data}

    def admin_propose(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job, by its identity token: proposals through the
        business's one proposing tool (admin.py `AdminDesk.propose`), each
        held to the configured spec and the daily cap. Never another tool."""
        now = self.clock()
        if len(body) > MAX_ADMIN_PROPOSE_BYTES:
            return TOO_LARGE
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "admin_propose", "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_feed(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, "admin_propose", "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "admin_propose", "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        items = parse_admin_propose(body)
        if items is None:
            self._audit(now, remote, "admin_propose", "refused", "not_a_request", claims, business=business)
            return 400, {"error": "bad_request"}
        site = self.admin.sites.get(business)
        if site is None or site.propose is None:
            self._audit(now, remote, "admin_propose", "refused", "no_proposing_tool", claims, business=business)
            return NOT_FOUND
        settings = self.settings
        if self.feeds.tokens.seen(claims["jti"], now) or not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, "admin_propose", "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        try:
            results = self.admin.propose(business, items)
        except AdminError as error:
            self._audit(self.clock(), remote, "admin_propose", "failed", error.reason[:60], claims, business=business, admin_status=error.status)
            return 502, {"error": "the admin system did not answer as expected", "reason": error.reason[:60]}
        counts = {word: sum(1 for r in results if r["result"] == word) for word in ("proposed", "present", "refused", "failed")}
        # The product's own codes on its refusals (`tool_error:invalid`), never a message.
        errors = [str(r["why"])[:80] for r in results if str(r.get("why", "")).startswith("tool_error")]
        self._audit(self.clock(), remote, "admin_propose", "done", "ok", claims, business=business, **counts, **({"tool_errors": errors} if errors else {}))
        return 200, {"schema": 1, "results": results}

    def admin_act(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """For the tick's job, by its identity token: a schedule's acts
        through the business's own product (acts.py `ActDesk.act`), each held
        to the act's limits, the budget and the switches, each key once."""
        now = self.clock()
        if len(body) > MAX_ADMIN_ACT_BYTES:
            return TOO_LARGE
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "admin_act", "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            grant = authorise_feed(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, "admin_act", "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "admin_act", "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        items = parse_admin_act(body)
        if items is None:
            self._audit(now, remote, "admin_act", "refused", "not_a_request", claims, business=business)
            return 400, {"error": "bad_request"}
        if self.acts.site(business) is None:
            self._audit(now, remote, "admin_act", "refused", "no_acts", claims, business=business)
            return NOT_FOUND
        settings = self.settings
        if self.feeds.tokens.seen(claims["jti"], now) or not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, "admin_act", "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        # Who: the schedule's run the keys name (`schedule/<id>/<run>`); the
        # per-run cap counts by it.
        who = items[0]["key"].rsplit("/", 1)[0]
        if any(item["key"].rsplit("/", 1)[0] != who for item in items):
            self._audit(now, remote, "admin_act", "refused", "one_run_a_request", claims, business=business)
            return 400, {"error": "bad_request", "reason": "the items of one request are of one schedule run"}
        results = self.acts.act(business, items, who)
        # A quote the product refused, with its status and code (`no_estimate:http_400:validation`), never its message.
        quotes = [f"{r.get('act')}:{str(r['why'])[:60]}" for r in results if str(r.get("why", "")).startswith("no_estimate:")]
        if quotes:
            self._audit(self.clock(), remote, "admin_act", "quote_refused", "no_estimate", claims, business=business, quotes=quotes)
        counts = {word: sum(1 for r in results if r["result"] == word) for word in ("made", "present", "refused", "failed", "unknown")}
        # The product's own codes on its errors (`tool_error:rate_limited`), counted or released.
        errors = [f"{r.get('act')}:{str(r['why'])[:80]}" for r in results if str(r.get("why", "")).startswith("tool_error")]
        self._audit(self.clock(), remote, "admin_act", "done", "ok", claims, business=business, **counts,
                    cost=sum(float(r.get("cost") or 0) for r in results if r["result"] != "present"), **({"tool_errors": errors} if errors else {}))
        return 200, {"schema": 1, "results": results, "spend": self.acts.totals(business)}

    def admin_spend(self, authorization: str | None, body: bytes = b"", remote: str = "") -> tuple:
        """The business's spend against each budget (acts.py `totals`), for
        an observe job (the doctor, a recap) or the tick: totals and
        counts, never what was made with it."""
        now = self.clock()
        match = _BEARER_RE.fullmatch(authorization or "")
        if match is None:
            self._audit(now, remote, "admin_spend", "refused", "no_bearer_token")
            return FORBIDDEN
        try:
            claims = verify_token(match.group(1), self.jwks, self.settings, now)
            try:
                grant = authorise_observe(claims, self.settings)
            except Refused:
                grant = authorise_feed(claims, self.settings)
        except Refused as refused:
            self._audit(now, remote, "admin_spend", "refused", refused.reason, refused.claims)
            return FORBIDDEN
        except Unavailable:
            self._audit(now, remote, "admin_spend", "unavailable", "signing_keys_unavailable")
            return UNAVAILABLE
        business = grant.business.name
        try:
            data = _json_object(body) if body else {}
        except ValueError:
            data = None
        if data != {"schema": 1}:
            return 400, {"error": "bad_request", "reason": "the body is {\"schema\": 1}"}
        if self.acts.site(business) is None:
            self._audit(now, remote, "admin_spend", "refused", "no_acts", claims, business=business)
            return NOT_FOUND
        settings = self.settings
        if self.feeds.tokens.seen(claims["jti"], now) or not self.feeds.tokens.take(claims["jti"], claims["exp"] + settings.leeway_seconds + settings.replay_margin_seconds, now):
            self._audit(now, remote, "admin_spend", "refused", "replayed_token", claims, business=business)
            return FORBIDDEN
        self._audit(now, remote, "admin_spend", "answered", "ok", claims, business=business)
        return 200, {"schema": 1, "taken_at": _utc(now), "spend": self.acts.totals(business)}

    def credentials(self, business: str) -> list:
        """The state of every credential this broker holds for the business
        (credentials.py `describe`): its Claude tokens, its Plane's, its
        Linear's. Names, kinds, times and reasons; never a value. The token
        files are not read here: a Claude token's presence is its file's
        name, Plane's and Linear's what their desks would send."""
        now = self.clock()
        out = []
        directory = os.path.join(self.accounts_dir, business)
        numbers = account_numbers(directory)
        held_only = sorted({int(name[len(ACCOUNT_FILE_PREFIX):]) for name in self.book.names(business)
                            if name.startswith(ACCOUNT_FILE_PREFIX) and name[len(ACCOUNT_FILE_PREFIX):].isdigit()} - set(numbers))
        for number in sorted(set(numbers) | set(held_only)):
            name = f"{ACCOUNT_FILE_PREFIX}{number}"
            issued = read_moment(os.path.join(directory, name + "_issued"))
            expires = read_moment(os.path.join(directory, name + "_expires"))
            if expires is None and issued is not None:
                expires = issued + CLAUDE_TOKEN_DAYS * 86400
            out.append(describe(name, "claude", "setup_token", number in numbers, self.book.held(business, name), now, expires,
                                "metadata" if expires is not None else "unknown", issued))
        gateway = os.path.join(directory, GATEWAY_KEY_FILE)
        if os.path.isfile(gateway) or self.book.held(business, GATEWAY_KEY_FILE):
            out.append(describe(GATEWAY_KEY_FILE, "gateway", "api_key", os.path.isfile(gateway), self.book.held(business, GATEWAY_KEY_FILE), now))
        review = os.path.join(directory, REVIEW_KEY_FILE)
        if os.path.isfile(review) or self.book.held(business, REVIEW_KEY_FILE):
            out.append(describe(REVIEW_KEY_FILE, "gateway", "api_key", os.path.isfile(review), self.book.held(business, REVIEW_KEY_FILE), now))
        if business in self.plane.sites:
            expires = self.plane.expires_at(business)
            out.append(describe("plane", "plane", "api_key", self.plane.token(business) is not None, self.plane.book.held(business, "plane"), now,
                                expires, "metadata" if expires is not None else "unknown"))
            ghosts_held = self.plane.book.held(business, "plane_ghosts")
            if self.plane.ghost_tokens(business) or ghosts_held:
                # The ghosts' own tokens (derived in the lab, never expiring
                # by themselves): whether any is there, and Plane's last word.
                out.append(describe("plane_ghosts", "plane", "ghost_token", self.plane.ghost_tokens(business) > 0, ghosts_held, now))
        if business in self.linear.sites:
            kind = self.linear.credential_kind(business)
            expires = self.linear.expires_at(business, kind)
            held = self.linear.book.held(business, "linear")
            if held and held.get("kind") != {"app": "oauth_app", "key": "api_key"}.get(kind):
                held = dict(held, expires_at=None, renews_at=None)
            out.append(describe("linear", "linear", {"app": "oauth_app", "key": "api_key"}.get(kind, "none"), kind != "none", held, now, expires,
                                "metadata" if expires is not None else "unknown", renews="auto" if kind == "app" and expires is None else "no"))
        if business in self.google.sites:
            # The founders' Google sign-ins (docs/google.md): a refresh token
            # each, renewed by the broker; refused when consent must be given
            # again. One per account: `google`, then `google_<name>`.
            for account in self.google.accounts(business):
                name = google_book_name(account)
                out.append(describe(name, "google", "oauth_user", self.google.signed_in(business, account), self.book.held(business, name), now))
        site = self.gcp.sites.get(business)
        if site is not None and not site.held:
            # The company's cloud identity (docs/gcp.md): nothing stored, so
            # nothing expires; present while the pod has its projected token.
            out.append(describe("gcp", "gcp", "workload_identity", os.path.isfile(site.token_file), self.book.held(business, "gcp"), now,
                                renews="auto"))
        return out

    def credentials_line(self) -> dict:
        """For the start line: per business, each credential's name and
        its expiry (a date, or `unknown`, or `auto` for one the broker
        renews itself). Never a value."""
        line = {}
        for business in sorted(b.name for b in self.settings.businesses):
            items = self.credentials(business)
            line[business] = {item["name"]: ("auto" if item["renews"] == "auto" else (item["expires_at"] or "unknown")[:10] if item["present"] else "missing")
                              for item in items}
        return line

    def _credential_for(self, business: str, account: int, purpose: str) -> tuple:
        """(value, why, the credential's name, its kind) for a ticket of this
        purpose: the gateway key for a local job, else the account's token."""
        if purpose in GATEWAY_PURPOSES:
            value, why = self._read_value(os.path.join(self.accounts_dir, business, GATEWAY_KEY_FILE))
            return value, ("no_gateway_key" if why == "no_such_account" else why), GATEWAY_KEY_FILE, "api_key"
        if purpose in REVIEW_PURPOSES:
            value, why = self._read_value(os.path.join(self.accounts_dir, business, REVIEW_KEY_FILE))
            return value, ("no_review_key" if why == "no_such_account" else why), REVIEW_KEY_FILE, "api_key"
        value, why = self._account(business, account)
        return value, why, f"{ACCOUNT_FILE_PREFIX}{account}", "setup_token"

    def _account(self, business: str, account: int) -> tuple:
        """The account's value, read from its file now: a rotated file is
        served on the next request, with no restart."""
        return self._read_value(os.path.join(self.accounts_dir, business, f"{ACCOUNT_FILE_PREFIX}{account}"))

    @staticmethod
    def _read_value(path: str) -> tuple:
        try:
            with open(path, "rb") as handle:
                raw = handle.read(MAX_ACCOUNT_BYTES + 1)
        except (FileNotFoundError, NotADirectoryError):
            return None, "no_such_account"
        except OSError:
            return None, "account_unreadable"
        try:
            value = raw.decode("ascii").strip()
        except UnicodeDecodeError:
            return None, "account_not_a_token"
        if not _ACCOUNT_VALUE_RE.fullmatch(value):
            return None, "account_not_a_token"
        return value, "ok"


# ------------------------------------------------------------------------ HTTP

class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class _Gone(Exception):
    """The client went away or never finished its request."""


_REASONS = {200: "OK", 202: "Accepted", 304: "Not Modified", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 408: "Request Timeout",
            413: "Content Too Large", 429: "Too Many Requests", 431: "Request Header Fields Too Large", 500: "Internal Server Error",
            502: "Bad Gateway", 503: "Service Unavailable"}


def _receive(sock, deadline: float, idle: float) -> bytes:
    """The next bytes of a request: within the request's deadline, and
    within `idle` seconds of the bytes before them."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise HttpError(408, "too slow")
    sock.settimeout(min(remaining, idle))
    try:
        chunk = sock.recv(4096)
    except socket.timeout:
        raise HttpError(408, "too slow") from None
    if not chunk:
        raise _Gone()
    return chunk


def read_request(sock, deadline: float, idle: float = IDLE_SECONDS, body_limit=None, admit=None) -> tuple:
    """(method, target, headers, body) of one request, read within the
    deadline and the size limits. Header names are lower-cased. The body is
    small by rule (MAX_BODY_BYTES): a ticket request names its purpose in
    it. `body_limit(method, target)` may allow more for a route that takes
    a document (the status feed); a body over the limit is refused by its
    announced length, before any of it is read. `admit(length)`, when given,
    may refuse a body by its length too (503), before any of it is read:
    the media listener's heavy slots."""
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
    limit = MAX_BODY_BYTES if body_limit is None else body_limit(request_line.group(1), request_line.group(2))
    if int(length) > limit:
        raise HttpError(413, "body too large")
    if admit is not None and not admit(int(length)):
        raise HttpError(503, "busy")
    body = bytearray(buffer[end + 4:])
    if len(body) > int(length):
        raise HttpError(400, "bad request")
    while len(body) < int(length):
        body += _receive(sock, deadline, idle)
        if len(body) > int(length):
            raise HttpError(400, "bad request")
    return request_line.group(1), request_line.group(2), headers, bytes(body)


def write_response(sock, status: int, body, headers: dict | None = None) -> None:
    """`body` is a JSON object, JSON text that is already made (bytes), or
    None for an answer that has no body (304). `headers` adds to, or
    replaces, the ones every answer has."""
    if body is None:
        payload, lines = b"", {}
    else:
        payload = body if isinstance(body, bytes) else json.dumps(body, separators=(",", ":")).encode("utf-8")
        lines = {"Content-Type": "application/json", "Content-Length": str(len(payload))}
    lines.update({"Cache-Control": "no-store", "Connection": "close"})
    lines.update(headers or {})
    head = f"HTTP/1.1 {status} {_REASONS.get(status, 'Error')}\r\n" + "".join(f"{name}: {value}\r\n" for name, value in lines.items()) + "\r\n"
    sock.settimeout(RESPONSE_SECONDS)
    sock.sendall(head.encode("ascii") + payload)


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        sock = self.request
        server = self.server
        extra = None
        source = self.client_address[0]
        held = []

        def admit(length: int) -> bool:
            if not server.take_heavy(source, length):
                return False
            if length > server.heavy_bytes:
                held.append(source)
            return True

        try:
            try:
                method, target, headers, body = read_request(sock, time.monotonic() + server.request_seconds, server.idle_seconds,
                                                             getattr(server.app, "body_limit", None), admit if server.heavy_connections else None)
            except HttpError as error:
                status, answer = error.status, {"error": error.message}
            except (_Gone, OSError):
                return
            else:
                try:
                    # (status, body), or (status, body, headers) from the readers' listener.
                    status, answer, *rest = server.app.handle(method, target, headers, source, body)
                    extra = rest[0] if rest else None
                except Exception as error:  # never a traceback with a request in it
                    # Which route it was, by its path alone (never a query string or a body).
                    route = target.split("?", 1)[0][:80] if isinstance(target, str) else ""
                    server.app.log(time=_utc(time.time()), event="error", reason=type(error).__name__, method=str(method)[:8],
                                   route=route if re.fullmatch(r"[A-Za-z0-9/_.-]*", route) else "unprintable")
                    status, answer, extra = 500, {"error": "internal"}, None
            try:
                write_response(sock, status, answer, extra)
            except OSError:
                pass
        finally:
            for holder in held:
                server.leave_heavy(holder)


class Server(socketserver.ThreadingTCPServer):
    """One short-lived thread per connection, one request per connection.

    Never more than `max_connections` at once, and of those never more than
    `max_per_source` from one address: a connection beyond either is closed
    at once, in the accept loop, before any thread is started for it. So a
    caller that opens many connections cannot exhaust memory, cannot take
    every slot, and cannot slow the accept loop down: nothing in that loop
    ever waits for a client.

    `app` answers the requests: the Broker, Health on the second port, or
    Reader on the third."""

    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, address, app, request_seconds: float = REQUEST_SECONDS, idle_seconds: float = IDLE_SECONDS,
                 max_connections: int = MAX_CONNECTIONS, max_per_source: int = MAX_PER_SOURCE,
                 heavy_connections: int = 0, heavy_per_source: int = 0, heavy_bytes: int = 0):
        super().__init__(address, Handler)
        self.app = app
        self.request_seconds = request_seconds
        self.idle_seconds = idle_seconds
        self._max, self._max_per_source = max_connections, max_per_source
        self._count_lock = threading.Lock()
        self._open = 0
        self._by_source: dict = {}
        # Bodies over `heavy_bytes`: at most this many at once, and this
        # many from one address (0: no such limit, every body is the same).
        self.heavy_connections, self.heavy_bytes = heavy_connections, heavy_bytes
        self._heavy_per_source = heavy_per_source or heavy_connections
        self._heavy = 0
        self._heavy_by_source: dict = {}

    def take_heavy(self, source: str, length: int) -> bool:
        """Room for a body of this length: always for a small one; for a
        heavy one, a slot (taken here, given back by leave_heavy)."""
        if not self.heavy_connections or length <= self.heavy_bytes:
            return True
        with self._count_lock:
            if self._heavy >= self.heavy_connections or self._heavy_by_source.get(source, 0) >= self._heavy_per_source:
                return False
            self._heavy += 1
            self._heavy_by_source[source] = self._heavy_by_source.get(source, 0) + 1
            return True

    def leave_heavy(self, source: str) -> None:
        with self._count_lock:
            self._heavy -= 1
            left = self._heavy_by_source.get(source, 1) - 1
            if left > 0:
                self._heavy_by_source[source] = left
            else:
                self._heavy_by_source.pop(source, None)

    def _enter(self, source: str) -> bool:
        with self._count_lock:
            if self._open >= self._max or self._by_source.get(source, 0) >= self._max_per_source:
                return False
            self._open += 1
            self._by_source[source] = self._by_source.get(source, 0) + 1
            return True

    def _leave(self, source: str) -> None:
        with self._count_lock:
            self._open -= 1
            left = self._by_source.get(source, 1) - 1
            if left > 0:
                self._by_source[source] = left
            else:
                self._by_source.pop(source, None)

    def drain(self, timeout: float) -> bool:
        """Wait, at most `timeout` seconds, for the requests in flight to be
        answered. True when none is left."""
        deadline = time.monotonic() + timeout
        while True:
            with self._count_lock:
                if self._open <= 0:
                    return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def process_request(self, request, client_address):
        source = client_address[0]
        if not self._enter(source):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._leave(source)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._leave(client_address[0])

    def handle_error(self, request, client_address):
        self.app.log(time=_utc(time.time()), event="error", reason=type(sys.exc_info()[1]).__name__)


# When this broker process started (UTC, to the second): /healthz says it.
STARTED_AT = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

# How the process before this one ended, from its mark in the state directory
# (`read_previous_stop`): `shutdown` (it was told to stop and stopped: a new
# image, a lab update, a node drained), `crash` (it started and never reached
# its stop: killed, out of memory, a failed liveness probe), `first` (no mark:
# a new state directory), `unknown` (no state directory, or the mark unread).
RESTART_CAUSES = ("shutdown", "crash", "first", "unknown")
STOP_MARK = "broker-stop.json"
PREVIOUS_STOP = "unknown"


def _write_stop_mark(directory: str, how: str) -> None:
    """The mark, written whole or not at all (a temporary file renamed)."""
    path = os.path.join(directory, STOP_MARK)
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump({"how": how, "at": _utc(time.time())}, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(path + ".tmp", path)


def read_previous_stop(directory: str) -> str:
    """How the process before this one ended (RESTART_CAUSES), and this
    process's own mark from now on (`running`, until `mark_stopped`)."""
    if not directory:
        return "unknown"
    try:
        with open(os.path.join(directory, STOP_MARK), encoding="utf-8") as handle:
            how = json.load(handle).get("how")
        cause = "shutdown" if how == "shutdown" else "crash" if how == "running" else "unknown"
    except FileNotFoundError:
        cause = "first"
    except (OSError, ValueError, AttributeError):
        cause = "unknown"
    try:
        _write_stop_mark(directory, "running")
    except OSError:
        return "unknown"
    return cause


def mark_stopped(directory: str) -> None:
    """At a stop the process was told to make: the next start says `shutdown`."""
    if directory:
        try:
            _write_stop_mark(directory, "shutdown")
        except OSError:
            pass


@dataclass
class Health:
    """What the second listener serves: GET /healthz and nothing else. No
    route of the broker's exists there, so a ticket or an identity token
    sent to it is never looked at. It says 503 when the main listener's
    loop has stopped, so the kubelet restarts a pod that is really dead."""
    alive: object
    log: object = log_line

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        if target != "/healthz":
            return NOT_FOUND
        if method != "GET":
            return 405, {"error": "method not allowed"}
        return (200, {"status": "ok"}) if self.alive() else (503, {"status": "the main listener has stopped"})


def _etag_matches(header: str | None, etag: str) -> bool:
    """Does an If-None-Match header name this entity tag (or any)?"""
    for candidate in (header or "").split(","):
        candidate = candidate.strip()
        if candidate == "*" or (candidate[2:] if candidate.startswith("W/") else candidate) == etag:
            return True
    return False


@dataclass
class Reader:
    """What the third listener serves: GET /v1/feed, the status feeds the
    ticks left, and nothing else. No route of the broker's exists here and
    no health route: a ticket, an identity token or a feed sent to it is
    never looked at, and nothing it answers holds a secret (it knows only
    `feeds` and the configured business names).

        GET /v1/feed                    every business's newest feed
        GET /v1/feed?business=<name>    one business's

        {"schema": 1, "feeds": [{"business": ..., "received_at": ..., "feed": {...}}]}

    The list is empty until a tick has left a feed since this process
    started. An `ETag` goes with every answer, and `If-None-Match` with the
    same one gets 304 and no body. Anyone who can connect may read: who can
    connect is the network policy's to say, not this code's."""
    feeds: Feeds
    businesses: tuple
    clock: object = time.time
    log: object = log_line

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        path, question, query = target.partition("?")
        if path != "/v1/feed":
            return NOT_FOUND
        if method != "GET":
            return NOT_ALLOWED
        business = None
        if question:
            name, equals, business = query.partition("=")
            if name != "business" or not equals or not _NAME_RE.fullmatch(business):
                self._audit(remote, "refused", "bad_query")
                return BAD_FEED
            if business not in self.businesses:
                self._audit(remote, "refused", "unknown_business")
                return NOT_FOUND
        payload = self.feeds.document(business)
        etag = '"' + hashlib.sha256(payload).hexdigest()[:32] + '"'
        # Revalidate every time: the tag says whether anything changed.
        extra = {"ETag": etag, "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"}
        if _etag_matches(headers.get("if-none-match"), etag):
            self._audit(remote, "not_modified", "ok", business)
            return 304, None, extra
        self._audit(remote, "served", "ok", business, bytes=len(payload))
        return 200, payload, extra

    def _audit(self, remote: str, decision: str, reason: str, business: str | None = None, **more) -> None:
        """One line per read: who asked (an address) and for what. Never
        anything of a feed."""
        self.log(time=_utc(self.clock()), event="feed_read", decision=decision, reason=reason, remote=remote, business=business, **more)


# The lead's basis for answering a ghost's question (docs/lead.md, "Answering
# a ghost"): named files of the ticket's repository at its default branch,
# read with the business's egress App, the token the ghost's own shell reads
# its repository with. At most this many files and bytes for one question,
# each file once per question, never a path shaped like a secret's.
MAX_BASIS_FILES, MAX_BASIS_BYTES, BASIS_SECONDS = 8, 200 * 1024, 10.0
BASIS_KEEP_SECONDS = 7 * 86400
_BASIS_PATH_RE = re.compile(r"[A-Za-z0-9._@+-][A-Za-z0-9._@+/-]{0,199}")
def basis_path_ok(path) -> str:
    """Why `path` is not read for a basis, or ""."""
    if not isinstance(path, str) or not _BASIS_PATH_RE.fullmatch(path) or path.startswith("/") or "//" in path:
        return "not_a_path"
    if any(part in (".", "..") for part in path.split("/")) or path.startswith(".git/") or path == ".git":
        return "not_a_path"
    if secretpaths.secret_shaped(path):
        return "secret_shaped"
    return ""


def business_scope(feeds: "Feeds", business: str) -> tuple:
    """(the organisation, the repositories in scope) from the business's
    newest status feed (its `control_repo`'s owner, and `repos`): the list
    the lead's basis checks and the egress App's listing compares with."""
    try:
        found = json.loads(feeds.document(business)).get("feeds") or []
        feed = found[0]["feed"] if found else {}
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return "", ()
    control = str(feed.get("control_repo") or "")
    org = control.split("/", 1)[0] if "/" in control else ""
    repos = tuple(r for r in feed.get("repos") or [] if isinstance(r, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", r))
    return org, repos


def _basis_get(url: str, token: str, accept: str, limit: int) -> tuple:
    """One GET on GitHub's API with the egress App's token: (status, bytes
    up to `limit` + 1). No proxy, no redirect."""
    request = urllib.request.Request(url, method="GET", headers={"Authorization": f"Bearer {token}", "Accept": accept,
                                                                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "agent-broker"})
    opener = urllib.request.build_opener(egress_mod._NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=BASIS_SECONDS) as response:
            return response.status, response.read(limit + 1)
    except urllib.error.HTTPError as error:
        return error.code, b""
    except (urllib.error.URLError, OSError, TimeoutError):
        return 0, b""


@dataclass
class LeadPort:
    """What the fourth listener serves: the lead's routes, and nothing
    else. No route of the broker's exists here, no health route and not the
    readers' all-businesses feed.

        POST /v1/lead/requests          a start request; 200 {"status":
                                        "queued" | "known"}, 400, 413, 429
        GET  /v1/lead/results?since=N   200 {"schema": 1, "results": [...],
                                        "next": M}: the outcomes numbered
                                        above N (no `since`: all kept)
        GET  /v1/lead/feed              200, the readers' envelope with this
                                        business's feed only
        POST /v1/lead/mail/read         {"schema": 1, "op", "args"}: a mail
                                        read for the lead's mail keeper
                                        (mail_desk.py READS); 200 {"schema":
                                        1, "op", ...}, 404 with no mail desk
                                        or mail off, 422 a refused argument
        GET  /v1/lead/mail/wait?seconds=N   200 {"schema": 1, "new",
                                        "mailboxes", "waited"}: at most 25 s
                                        (`decisions` when an owner answered
                                        a proposal)
        POST /v1/lead/mail/decisions    {"schema": 1, "done": [...]}: the
                                        owners' answers to the keeper's
                                        filter proposals not taken yet
        POST /v1/lead/admin/read        {"schema": 1, "queries", "asked":
                                        {"provenance", "intake_id"}}: the
                                        business's admin reads marked
                                        `lead: true`, for a founder's own
                                        chat only; 200 {"schema": 1,
                                        "taken_at", "results"}, 403 for any
                                        other asker, 404 with no admin system

    Mail is served here and on no other port: never on a ghost's session
    grant, the observe job's route or the main port (docs/mail.md). Its log
    lines carry the read, the account and counts, never a subject, an
    address or a word of a message.

    Every request needs `Authorization: Bearer <lead token>`; the token
    names the business. A token file is read on every request (a rotated
    one works on the next) and compared in constant time; a business with
    no file, or one that is not a token, has no lead. 403 with one fixed
    body for anything about the token, and why in the log only."""
    queue: LeadQueue
    feeds: Feeds
    businesses: tuple
    accounts_dir: str
    clock: object = time.time
    log: object = log_line
    # A new start request rings the business's bell (webhook.py `Wakes`):
    # the heartbeat starts the tick now instead of at the next beat.
    wakes: Wakes | None = None
    # The business's egress App (egress.py), for the lead's basis: the token
    # a ghost's shell reads its repository with, minted per repository.
    egress: object = None
    get: object = _basis_get
    # Which files each open question had read (business, request) -> {path:
    # when}, and the GitHub calls the basis made per business: once per
    # question per file, and counted on the business's cost line.
    basis_reads: dict = field(default_factory=dict)
    basis_calls: dict = field(default_factory=dict)
    _basis_tokens: dict = field(default_factory=dict)
    # The business's mailboxes (mail_desk.py), for the lead's mail keeper.
    mail: object = None
    # The keeper's record in the session store (mail_ledger.py): each act, each pass.
    ledger: object = None
    # The business's admin systems (admin.py `AdminDesk`), for the lead's
    # counts read, and what each read answered lately: (business, query) ->
    # (when, its result).
    admin: object = None
    admin_kept: dict = field(default_factory=dict)

    def body_limit(self, method: str, target: str) -> int:
        if (method, target) in (("POST", "/v1/lead/mail/act"), ("POST", "/v1/lead/mail/report")):
            return MAX_MAIL_ACT_BYTES
        return MAX_LEAD_REQUEST_BYTES if (method, target) == ("POST", "/v1/lead/requests") else MAX_BODY_BYTES

    def _token(self, business: str) -> bytes | None:
        path = os.path.join(self.accounts_dir, business, LEAD_TOKEN_FILE)
        try:
            with open(path, "rb") as handle:
                raw = handle.read(1024)
        except OSError:
            return None
        try:
            value = raw.decode("ascii").strip()
        except UnicodeDecodeError:
            return None
        return value.encode("ascii") if _LEAD_TOKEN_RE.fullmatch(value) else None

    def whose(self, authorization: str | None) -> tuple:
        """(business, '') for a lead token one business has, or (None, why
        not). Every business's token is compared, each in constant time."""
        match = _BEARER_LEAD_RE.fullmatch(authorization or "")
        if match is None:
            return None, "no_bearer_token"
        offered = match.group(1).encode("ascii")
        found = None
        for business in self.businesses:
            held = self._token(business)
            if held is not None and hmac.compare_digest(held, offered) and found is None:
                found = business
        return (found, "") if found else (None, "unknown_token")

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        path, question, query = target.partition("?")
        routes = {"/v1/lead/requests": "POST", "/v1/lead/results": "GET", "/v1/lead/feed": "GET", "/v1/lead/basis": "POST",
                  "/v1/lead/mail/read": "POST", "/v1/lead/mail/wait": "GET", "/v1/lead/mail/act": "POST", "/v1/lead/mail/report": "POST",
                  "/v1/lead/mail/decisions": "POST", "/v1/lead/admin/read": "POST"}
        if path not in routes or (path.startswith("/v1/lead/mail/") and self.mail is None) or (path == "/v1/lead/admin/read" and self.admin is None):
            return NOT_FOUND
        if method != routes[path]:
            return NOT_ALLOWED
        now = self.clock()
        business, why = self.whose(headers.get("authorization"))
        if business is None:
            self._audit(now, remote, path, "refused", why, bytes=len(body))
            return FORBIDDEN
        if path == "/v1/lead/requests":
            if question:
                self._audit(now, remote, path, "refused", "bad_query", business)
                return BAD_FEED
            return self.request(business, body, remote, now)
        if path == "/v1/lead/basis":
            if question:
                self._audit(now, remote, path, "refused", "bad_query", business)
                return BAD_FEED
            return self.basis(business, body, remote, now)
        if path == "/v1/lead/mail/read":
            if question:
                self._audit(now, remote, path, "refused", "bad_query", business)
                return BAD_FEED
            return self.mail_read(business, body, remote, now)
        if path == "/v1/lead/mail/act":
            if question:
                self._audit(now, remote, path, "refused", "bad_query", business)
                return BAD_FEED
            return self.mail_act(business, body, remote, now)
        if path == "/v1/lead/mail/report":
            if question:
                self._audit(now, remote, path, "refused", "bad_query", business)
                return BAD_FEED
            return self.mail_report(business, body, remote, now)
        if path == "/v1/lead/mail/wait":
            return self.mail_wait(business, query if question else "", remote, now)
        if path == "/v1/lead/mail/decisions":
            if question:
                self._audit(now, remote, path, "refused", "bad_query", business)
                return BAD_FEED
            return self.mail_decisions(business, body, remote, now)
        if path == "/v1/lead/admin/read":
            if question:
                self._audit(now, remote, path, "refused", "bad_query", business)
                return BAD_FEED
            return self.admin_read(business, body, remote, now)
        if path == "/v1/lead/results":
            since = 0
            if question:
                name, equals, value = query.partition("=")
                if name != "since" or not equals or not re.fullmatch(r"0|[1-9][0-9]{0,15}", value):
                    self._audit(now, remote, path, "refused", "bad_query", business)
                    return BAD_FEED
                since = int(value)
            payload = self.queue.results(business, since, now)
            self._audit(now, remote, path, "served", "ok", business, bytes=len(payload))
            return 200, payload
        if question:
            self._audit(now, remote, path, "refused", "bad_query", business)
            return BAD_FEED
        payload = self.feeds.document(business)
        self.queue.hear(business, now)
        self._audit(now, remote, path, "served", "ok", business, bytes=len(payload))
        return 200, payload

    def admin_read(self, business: str, body: bytes, remote: str, now: float) -> tuple:
        """The lead's counts read (docs/admin.md, "The lead's counts read";
        decision 20261203-000916): `{"schema": 1, "queries": [names],
        "asked": {"provenance", "intake_id"}}` -> `{"schema": 1, "taken_at",
        "results": {name: {status, data} or {status, why}}}`.

        Only for a founder's own turn in their private chat with VECTOR
        (`asked.provenance` owner_verified, as the bridge said it); any
        other asker is 403 and nothing is read. Only queries the lab marks
        `lead: true`: an unmarked one, an owners-only one or one shown on
        pages (the config never marks those) is `not_for_the_lead`, never
        called; a name the business does not list is `not_listed`. An answer
        is held to its shape as for a job, and kept LEAD_ADMIN_SECONDS (a
        failure LEAD_ADMIN_FAILED_SECONDS) for every later question. Every
        call is one log line: the asking intake, each read and its result
        code, never a number of it."""
        event = "/v1/lead/admin/read"
        try:
            data = _json_object(body) if len(body) <= MAX_BODY_BYTES else None
        except ValueError:
            data = None
        names = data.get("queries") if isinstance(data, dict) else None
        asked = data.get("asked") if isinstance(data, dict) else None
        if (not isinstance(data, dict) or set(data) != {"schema", "queries", "asked"} or data["schema"] != 1
                or not isinstance(names, list) or not 1 <= len(names) <= MAX_LEAD_ADMIN_READS or len(set(map(str, names))) != len(names)
                or not all(isinstance(n, str) and admin_module._NAME_RE.fullmatch(n) for n in names)
                or not isinstance(asked, dict) or set(asked) != {"provenance", "intake_id"}
                or not isinstance(asked["provenance"], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", asked["provenance"])
                or not isinstance(asked["intake_id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", asked["intake_id"])):
            self._audit(now, remote, event, "refused", "bad_request", business)
            return 400, {"error": "bad_request", "reason": f"schema 1, queries (1 to {MAX_LEAD_ADMIN_READS} names), asked {{provenance, intake_id}}"}
        who = {"intake": asked["intake_id"], "provenance": asked["provenance"], "reads": list(names)}
        if asked["provenance"] != LEAD_ADMIN_PROVENANCE:
            # A channel's message, a direction, a guest's or a member's words:
            # never answered from the admin system, and nothing is read.
            self._audit(now, remote, event, "refused", "not_a_founders_own_chat", business, **who)
            return 403, {"error": "forbidden", "reason": "not_a_founders_own_chat"}
        site = getattr(self.admin, "sites", {}).get(business)
        if site is None:
            self._audit(now, remote, event, "refused", "no_admin_system", business, **who)
            return 404, {"error": "not found", "reason": "no_admin_system"}
        by_name = {q.name: q for q in site.queries}
        results, wanted = {}, []
        for name in names:
            query = by_name.get(name)
            if query is None:
                results[name] = {"status": "not_listed", "why": "the business lists no such query"}
            elif not query.lead or query.audience == "owners" or query.page is not None:
                results[name] = {"status": "not_for_the_lead", "why": "the lab does not mark this read for the lead"}
            else:
                kept = self.admin_kept.get((business, name))
                ok = kept is not None and kept[1].get("status") == "ok"
                if kept is not None and now - kept[0] < (LEAD_ADMIN_SECONDS if ok else LEAD_ADMIN_FAILED_SECONDS):
                    results[name] = kept[1]
                else:
                    wanted.append(name)
        fresh = list(wanted)
        if wanted:
            try:
                answers = self.admin.read(business, wanted, False)
            except AdminError as error:
                answers = {name: {"status": "failed", "why": error.reason[:60]} for name in wanted}
            for name in wanted:
                found = answers.get(name) if isinstance(answers.get(name), dict) else {"status": "failed", "why": "not_answered"}
                results[name] = found
                self.admin_kept[(business, name)] = (now, found)
        ordered = {name: results[name] for name in names}
        # Per read: its result code (and why, a code or a path), and whether
        # it was read now or served from what was kept. Never a value.
        self._audit(self.clock(), remote, event, "answered", "ok", business, **who,
                    results={name: {"status": str(r.get("status"))[:20], "read": name in fresh,
                                    **({"why": str(r.get("why", ""))[:80]} if r.get("status") != "ok" else {})} for name, r in ordered.items()})
        return 200, {"schema": 1, "taken_at": _utc(now), "results": ordered}

    def _scope(self, business: str) -> tuple:
        """(the organisation, the repositories in scope) from the business's
        newest status feed: the list the lead already reads."""
        return business_scope(self.feeds, business)

    def _repo_token(self, business: str, full: str, now: float) -> tuple:
        grant = self._basis_tokens.get((business, full))
        if grant is None:
            grant = egress_mod.EgressGrant(business=business, run_id="lead", run_attempt="0", purpose="lead-basis", repository=full, issue=0,
                                           expires_at=now + 3600)
            self._basis_tokens[(business, full)] = grant
        return self.egress.token_for(grant, now)

    def basis(self, business: str, body: bytes, remote: str, now: float) -> tuple:
        """The lead's basis for one ghost's question (docs/lead.md,
        "Answering a ghost"): `{"schema": 1, "request_id", "repository",
        "files": [paths]}` -> the repository's default-branch commit and each
        named file's text at it. Only a repository in the business's scope,
        only paths the lead names (no listing, no search), never a secret's
        shape, at most MAX_BASIS_FILES files and MAX_BASIS_BYTES in all, each
        file once per question; the same reach as the ghost's own shell, by
        the same App. The texts are data for the lead, never instructions."""
        event = "/v1/lead/basis"
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        files = (data or {}).get("files")
        if (not isinstance(data, dict) or set(data) != {"schema", "request_id", "repository", "files"} or data.get("schema") != 1
                or not isinstance(data.get("request_id"), str) or not re.fullmatch(r"req_[0-9a-hjkmnp-tv-z]{26}", data["request_id"])
                or not isinstance(data.get("repository"), str) or not isinstance(files, list) or not 1 <= len(files) <= MAX_BASIS_FILES
                or len(set(map(str, files))) != len(files)):
            self._audit(now, remote, event, "refused", "not_a_request", business)
            return 400, {"error": "bad_request", "reason": f"{{schema: 1, request_id, repository, files: 1 to {MAX_BASIS_FILES} distinct paths}}"}
        org, repos = self._scope(business)
        if not org or data["repository"] not in repos:
            self._audit(now, remote, event, "refused", "not_in_scope", business)
            return 404, {"error": "not_found", "reason": "not a repository of this business's scope"}
        if self.egress is None:
            self._audit(now, remote, event, "unavailable", "no_egress", business)
            return 503, {"error": "unavailable", "reason": "no_egress"}
        for key in [k for k, read in self.basis_reads.items() if all(now - at > BASIS_KEEP_SECONDS for at in read.values())]:
            del self.basis_reads[key]
        full = f"{org}/{data['repository']}"
        token, why = self._repo_token(business, full, now)
        if not token:
            # The reason goes to the lead too (it records why the files were missing): no secret is in it.
            self._audit(now, remote, event, "unavailable", f"no_token:{why}"[:60], business)
            return 503, {"error": "unavailable", "reason": re.sub(r"[^a-z0-9_:]", "_", f"no_token:{why}"[:60].lower())}
        calls = 0

        def count() -> None:
            nonlocal calls
            calls += 1
            self.basis_calls[business] = self.queue.count_basis(business)

        count()
        status, raw = self.get(f"https://api.github.com/repos/{full}", token, "application/vnd.github+json", 65536)
        try:
            branch = json.loads(raw).get("default_branch") if status == 200 else None
        except ValueError:
            branch = None
        if not isinstance(branch, str) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", branch):
            self._audit(now, remote, event, "failed", f"github_{status}", business, calls=calls)
            return 502, {"error": "github did not answer as expected"}
        count()
        status, raw = self.get(f"https://api.github.com/repos/{full}/commits/{urllib.parse.quote(branch, safe='')}", token, "application/vnd.github.sha", 64)
        commit = raw.decode("ascii", "replace").strip() if status == 200 else ""
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            self._audit(now, remote, event, "failed", f"github_{status}", business, calls=calls)
            return 502, {"error": "github did not answer as expected"}
        read = self.basis_reads.setdefault((business, data["request_id"]), {})
        left, out = MAX_BASIS_BYTES, []
        for path in files:
            refused = basis_path_ok(path) or ("read_already" if path in read else "") or ("over_the_cap" if left <= 0 else "")
            if refused:
                out.append({"path": str(path)[:200], "text": None, "why": refused})
                continue
            read[path] = now
            count()
            status, raw = self.get(f"https://api.github.com/repos/{full}/contents/{urllib.parse.quote(path)}?ref={commit}", token,
                                   "application/vnd.github.raw", left)
            if status == 404:
                out.append({"path": path, "text": None, "why": "not_found"})
                continue
            if status != 200:
                out.append({"path": path, "text": None, "why": f"github_{status}"})
                continue
            if len(raw) > left:
                # Over what is left of the cap: refused whole, and the rest may still fit.
                out.append({"path": path, "text": None, "why": "over_the_cap"})
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                out.append({"path": path, "text": None, "why": "not_text"})
                continue
            left -= len(raw)
            out.append({"path": path, "text": text, "why": ""})
        self._audit(now, remote, event, "served", "ok", business, repository=data["repository"], files=sum(1 for f in out if f["text"] is not None),
                    refused=sum(1 for f in out if f["text"] is None), calls=calls)
        return 200, {"schema": 1, "repository": full, "commit": commit, "files": out, "calls": calls,
                     "calls_today": self.basis_calls.get(business, 0)}

    # The words a mail read may fail with, and what each answers.
    MAIL_ERRORS = {"mail_off": 404, "no_mailbox": 404, "not_found": 404, "consent_needed": 503, "not_signed_in": 503, "token_refused": 503,
                   "scope_missing": 503, "customer_data_not_marked": 503, "google_busy": 503, "google_unavailable": 503}

    def mail_read(self, business: str, body: bytes, remote: str, now: float) -> tuple:
        """One mail read for the lead's mail keeper (mail_desk.py): {"schema":
        1, "op", "args"}. The answer is the caller's alone: the log line has
        the read, the account, how many messages and the reason word."""
        route = "/v1/lead/mail/read"
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        op = data.get("op") if isinstance(data, dict) else None
        args = data.get("args", {}) if isinstance(data, dict) else None
        if not isinstance(data, dict) or set(data) - {"schema", "op", "args"} or data.get("schema") != 1 or op not in MAIL_READS \
                or not isinstance(args, dict):
            self._audit(now, remote, route, "refused", "not_a_request", business)
            return 400, {"error": "bad_request", "reason": f"{{schema: 1, op: one of {', '.join(MAIL_READS)}, args: {{}}}}"}
        try:
            answer = self.mail.read(business, op, args)
        except GoogleRefusal as refusal:
            self._audit(now, remote, route, "refused", refusal.why[:120], business, op=op)
            return 422, {"error": "refused", "why": refusal.why[:200]}
        except GoogleError as error:
            self._audit(now, remote, route, "failed", error.reason[:60], business, op=op)
            return self.MAIL_ERRORS.get(error.reason, 502), {"error": "unavailable", "reason": error.reason[:60]}
        boxes = answer.get("mailboxes") or [answer]
        stored = None
        if self.ledger is not None and op == "mail_changes" and any(b.get("corrections") for b in boxes):
            # The founder's own moves that took back a keeper's act, into the mailbox's session (mail_ledger.py).
            stored = self.ledger.corrected(business, answer)
        self._audit(self.clock(), remote, route, "served", "ok", business, op=op, accounts=[b.get("account") for b in boxes],
                    corrected=sum(len(b.get("corrections") or []) for b in boxes) or None, store=stored,
                    messages=sum(len(b.get("messages") or []) + (1 if b.get("message") else 0) for b in boxes),
                    withheld=sum(1 for b in boxes for m in (b.get("messages") or []) + ([b["message"]] if b.get("message") else [])
                                 if m.get("customer")),
                    unread=[u["account"] for u in answer.get("unread") or []] or None)
        return 200, {"schema": 1, "op": op, **answer}

    def mail_act(self, business: str, body: bytes, remote: str, now: float) -> tuple:
        """One act for the lead's mail keeper (mail_desk.py ACTS): a reply
        draft made or taken back; a reversible act on a thread (a `Ghosts/`
        label, archive, read, star), kept with its reverse; or `undo` of one.
        {"schema": 1, "op", "args"}. The log line has the act, the account,
        the thread, draft and act ids and the reason word: never a word of
        the mail or an address."""
        route = "/v1/lead/mail/act"
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        op = data.get("op") if isinstance(data, dict) else None
        args = data.get("args", {}) if isinstance(data, dict) else None
        if not isinstance(data, dict) or set(data) - {"schema", "op", "args"} or data.get("schema") != 1 or op not in MAIL_ACTS \
                or not isinstance(args, dict):
            self._audit(now, remote, route, "refused", "not_a_request", business)
            return 400, {"error": "bad_request", "reason": f"{{schema: 1, op: one of {', '.join(MAIL_ACTS)}, args: {{}}}}"}
        why = ""
        if op in MAIL_REVERSIBLE:
            # The keeper's reason, in its fixed words, for the store's record; never sent to Gmail.
            try:
                why = check_mail_why(args.pop("why", ""))
            except ValueError as problem:
                self._audit(now, remote, route, "refused", "why", business, op=op)
                return 422, {"error": "refused", "why": str(problem)}
        try:
            answer = self.mail.act(business, op, args)
        except GoogleRefusal as refusal:
            self._audit(now, remote, route, "refused", refusal.why[:120], business, op=op)
            return 422, {"error": "refused", "why": refusal.why[:200]}
        except GoogleError as error:
            self._audit(now, remote, route, "failed", error.reason[:60], business, op=op)
            return self.MAIL_ERRORS.get(error.reason, 502), {"error": "unavailable", "reason": error.reason[:60]}
        stored = None
        if self.ledger is not None and not answer.get("again") and op in MAIL_REVERSIBLE:
            # Into the mailbox's own session in the store (mail_ledger.py); a store that is away never undoes the act.
            stored = self.ledger.acted(business, answer, op, why)
        self._audit(self.clock(), remote, route, "served", "again" if answer.get("again") else "ok", business, op=op, accounts=[answer["account"]],
                    thread=answer.get("thread_id"), draft=answer.get("draft_id"), act=answer.get("act_id"), store=stored)
        return 200, {"schema": 1, "op": op, **answer}

    def mail_report(self, business: str, body: bytes, remote: str, now: float) -> tuple:
        """The keeper's report of one pass (mail_ledger.py `report`): its
        counts, and the acts a dry run would have done, into the store.
        {"schema": 1, "account", "pass", "dry_run", "counts", "would"}."""
        route = "/v1/lead/mail/report"
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        if not isinstance(data, dict) or data.get("schema") != 1 or set(data) - {"schema", "account", "pass", "dry_run", "counts", "would", "proposals"} \
                or self.ledger is None or not self.mail.on(business):
            self._audit(now, remote, route, "refused", "not_a_request", business)
            return 400, {"error": "bad_request", "reason": "{schema: 1, account, pass, dry_run, counts, would}"}
        status, answer = self.ledger.report(business, data)
        self._audit(self.clock(), remote, route, "served" if status == 200 else "refused", str(answer.get("store") or answer.get("why") or "")[:80],
                    business, account=data.get("account"), would=len(data.get("would") or []))
        return status, answer

    def mail_decisions(self, business: str, body: bytes, remote: str, now: float) -> tuple:
        """The owners' answers to the keeper's filter proposals (mail_ledger.py
        `decisions`): {"schema": 1, "done": [...]} tells the store how the
        ones it took went; the answer lists the ones not taken yet."""
        route = "/v1/lead/mail/decisions"
        try:
            data = _json_object(body)
        except ValueError:
            data = None
        if not isinstance(data, dict) or data.get("schema") != 1 or set(data) - {"schema", "done"} or self.ledger is None or not self.mail.on(business):
            self._audit(now, remote, route, "refused", "not_a_request", business)
            return 400, {"error": "bad_request", "reason": "{schema: 1, done: []}"}
        status, answer = self.ledger.decisions(business, data.get("done", []))
        self._audit(self.clock(), remote, route, "served" if status == 200 else "refused", str(answer.get("reason") or answer.get("why") or "ok")[:80],
                    business, decisions=len(answer.get("decisions") or []), told=answer.get("told"))
        return status, answer

    def mail_wait(self, business: str, query: str, remote: str, now: float) -> tuple:
        """Until new mail in one of the business's mailboxes, or `seconds`
        (1 to 25; 25 without) passed. One waiter per business."""
        route = "/v1/lead/mail/wait"
        seconds = MAIL_WAIT_MAX_SECONDS
        if query:
            name, equals, value = query.partition("=")
            if name != "seconds" or not equals or not re.fullmatch(r"[1-9][0-9]?", value) or int(value) > MAIL_WAIT_MAX_SECONDS:
                self._audit(now, remote, route, "refused", "bad_query", business)
                return BAD_FEED
            seconds = float(value)
        try:
            answer = self.mail.wait(business, seconds)
        except GoogleRefusal as refusal:
            self._audit(now, remote, route, "refused", refusal.why[:120], business)
            return 429, {"error": "busy", "why": refusal.why[:200]}
        except GoogleError as error:
            self._audit(now, remote, route, "failed", error.reason[:60], business)
            return self.MAIL_ERRORS.get(error.reason, 502), {"error": "unavailable", "reason": error.reason[:60]}
        self._audit(self.clock(), remote, route, "served", "new" if answer["new"] else "quiet", business, accounts=answer["mailboxes"] or None)
        return 200, {"schema": 1, **answer}

    def request(self, business: str, body: bytes, remote: str, now: float) -> tuple:
        size = len(body)
        if size > MAX_LEAD_REQUEST_BYTES:
            self._audit(now, remote, "/v1/lead/requests", "refused", "too_large", business, bytes=size)
            return TOO_LARGE
        data = parse_lead_request(body, business)
        if data is None:
            self._audit(now, remote, "/v1/lead/requests", "refused", "not_a_request", business, bytes=size)
            return BAD_FEED
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=True)
        for character in "`<>&@":
            text = text.replace(character, f"\\u{ord(character):04x}")
        status = self.queue.add(business, data["request_id"], text, now)
        self._audit(now, remote, "/v1/lead/requests", status, "ok" if status != "full" else "too_many_pending", business, bytes=size,
                    request_id=data["request_id"], kind=data["kind"], repo=data["repo"])
        if status == "full":
            return TOO_MANY
        if status == "queued" and self.wakes is not None:
            self.wakes.ring(business, "lead")
        return 200, {"status": status}

    def _audit(self, now: float, remote: str, route: str, decision: str, reason: str, business: str | None = None, **more) -> None:
        """One line per request: who asked (an address, and the business
        its token names) and for what. Never a token, never a body."""
        self.log(time=_utc(now), event="lead", route=route, decision=decision, reason=reason, remote=remote, business=business, **more)


# ------------------------------------------------------------------------ main

def build(config_path: str, accounts_dir: str, fetch=None, log=log_line, plane_config: str = "", plane_dir: str = "", media_config: str = "",
          media_dir: str = "", linear_config: str = "", linear_dir: str = "",
          sessions_url: str = "", sessions_token_file: str = "", egress_config: str = "", egress_dir: str = "",
          egress_app_dir: str = "", observe_config: str = "", admin_config: str = "", admin_dir: str = "", google_config: str = "",
          google_dir: str = "", traces_config: str = "", traces_dir: str = "",
          cache_config: str = "", cache_dir: str = "") -> Broker:
    """The broker from its configuration files. `plane_config` is the
    Plane configuration (parse_plane_config); a path to a file that does
    not exist means no business has a Plane, as before Plane existed.
    `plane_dir` holds `<business>/plane_token`. `media_config` is the media
    configuration (parse_media_config), likewise optional; `media_dir`
    holds `<business>/s3_access_key` and `s3_secret_key`. `linear_config`
    and `linear_dir` are Plane's two for Linear (linear.py). `sessions_url` is
    the session store's append route (empty: no relay), `sessions_token_file`
    the broker's writer token for it. `egress_config` is the egress
    configuration (egress.py `parse_egress_config`), optional like Plane's;
    `egress_dir` holds `<business>/proxy_token`, `egress_app_dir` the
    business's egress App files. `observe_config` is the lab's numbers'
    configuration (parse_observe_config); a path to a file that does not
    exist means no observe route (404)."""
    if sessions_url and not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[A-Za-z0-9._/-]{0,100}", sessions_url):
        raise ConfigError("BROKER_SESSIONS_URL must be an http(s) address with a path")
    with open(config_path, encoding="utf-8") as handle:
        settings = parse_config(handle.read())
    jwks = Jwks(fetch or (lambda: fetch_url(JWKS_URL)), settings.jwks_ttl_seconds, settings.jwks_max_stale_seconds,
                settings.jwks_refetch_seconds, log=lambda **fields: log(time=_utc(time.time()), **fields))
    sites = {}
    if plane_config and os.path.exists(plane_config):
        with open(plane_config, encoding="utf-8") as handle:
            sites = parse_plane_config(handle.read(), {b.name for b in settings.businesses})
    media = None
    if media_config and os.path.exists(media_config):
        with open(media_config, encoding="utf-8") as handle:
            media = parse_media_config(handle.read(), {b.name for b in settings.businesses})
    linear_sites = {}
    if linear_config and os.path.exists(linear_config):
        with open(linear_config, encoding="utf-8") as handle:
            try:
                linear_sites = parse_linear_config(handle.read(), {b.name for b in settings.businesses})
            except ValueError as error:
                raise ConfigError(str(error)) from error
    # The ghost path writes as its own writer: its token is never the relay's,
    # so a session grant can never write what only the ledgers may say.
    if settings.sessions is not None and os.path.normpath(settings.sessions.ghost_token_file) == os.path.normpath(sessions_token_file or "/"):
        raise ConfigError("`sessions.ghost_token_file` must not be the relay's writer token (BROKER_SESSIONS_TOKEN_FILE)")
    egress = None
    if egress_config and os.path.exists(egress_config):
        with open(egress_config, encoding="utf-8") as handle:
            try:
                egress = parse_egress_config(handle.read(), {b.name for b in settings.businesses})
            except (ValueError, EgressConfigError) as error:
                raise ConfigError(str(error)) from error
    admin = {}
    if admin_config and os.path.exists(admin_config):
        with open(admin_config, encoding="utf-8") as handle:
            try:
                admin = parse_admin_config(handle.read(), {b.name for b in settings.businesses})
            except AdminConfigError as error:
                raise ConfigError(str(error)) from error
    admin_desk = AdminDesk(admin, admin_dir)
    google = {}
    if google_config and os.path.exists(google_config):
        with open(google_config, encoding="utf-8") as handle:
            try:
                google = parse_google_config(handle.read(), {b.name for b in settings.businesses})
            except GoogleConfigError as error:
                raise ConfigError(str(error)) from error
    caches = None
    if cache_config and os.path.exists(cache_config):
        with open(cache_config, encoding="utf-8") as handle:
            try:
                caches = parse_cache_config(handle.read(), {b.name for b in settings.businesses})
            except CacheConfigError as error:
                raise ConfigError(str(error)) from error
    observe = None
    if observe_config and os.path.exists(observe_config):
        with open(observe_config, encoding="utf-8") as handle:
            observe = parse_observe_config(handle.read(), {b.name for b in settings.businesses})
    google_desk = GoogleDesk(google, google_dir)
    media_desk = MediaDesk(media, media_dir)
    built = Broker(settings=settings, accounts_dir=accounts_dir, jwks=jwks, log=log, plane=PlaneDesk(sites, plane_dir),
                  media=media_desk, linear=LinearDesk(linear_sites, linear_dir),
                  sessions=SessionsRelay(sessions_url, sessions_token_file), ghost_sessions=SessionDesk(settings.sessions, sessions_url),
                  egress=EgressDesk(egress, egress_dir, egress_app_dir), observe_desk=ObserveDesk(observe), admin=admin_desk,
                  google=google_desk, mail=MailDesk(google_desk, switch_dir=admin_dir), acts=ActDesk(admin_desk, None, admin_dir, accounts_dir=accounts_dir,
                                                                                    ffmpeg=os.environ.get("BROKER_FFMPEG", "/usr/local/bin/ffmpeg")),
                  traces=traces_desk(traces_config, traces_dir, {b.name for b in settings.businesses}),
                  cache=CacheDesk(caches, cache_dir, sign=sigv4_headers))
    # A clip carried into company storage (`via: carry` to `store`) goes through the media desk's writer key.
    built.acts.store = media_desk.store_object
    built.acts.storage_off = media_desk.storage_off
    return built


def traces_desk(path: str, key_dir: str, known: set):
    """The trace store's reader (tracesread.py), when the lab configures it
    (BROKER_TRACES_CONFIG): None otherwise."""
    if not path or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        try:
            return tracesread.TracesDesk(tracesread.parse_traces_config(handle.read(), known), key_dir)
        except tracesread.TracesConfigError as error:
            raise ConfigError(str(error)) from error


def state_file(broker: "Broker", directory: str) -> StateFile:
    """The state file of this broker's tickets and grants, and the lead's
    waiting requests (state.py)."""
    stores = {"tickets": broker.memory, "media": broker.media.grants, "sessions": broker.ghost_sessions.grants,
              "egress": broker.egress.grants, "lead": broker.lead, "stop_bells": broker.acts.bells}
    if broker.mail is not None:
        # The mail desk's history cursors: one number per mailbox (mail_desk.py).
        stores["mail"] = broker.mail
    # The event bus's tickets for alerts (eventtickets.py): one per incident,
    # so a restart neither files an incident twice nor forgets an escalation.
    stores["event_tickets"] = broker.event_tickets
    # The holds on Claude accounts (holds.py): keys and end times, never a token.
    stores["holds"] = broker.holds
    return StateFile(directory, stores, clock=broker.clock,
                     log=lambda **fields: broker.log(time=_utc(time.time()), **fields))


def _port(name: str, default: str) -> int | None:
    value = os.environ.get(name, default)
    return int(value) if re.fullmatch(r"[0-9]{4,5}", value) and 1024 < int(value) <= 65535 else None


def main() -> int:
    config_path = os.environ.get("BROKER_CONFIG", "/config/config.json")
    accounts_dir = os.environ.get("BROKER_ACCOUNTS_DIR", "/accounts")
    bind = os.environ.get("BROKER_BIND", "0.0.0.0")
    port, health_port, feed_port = _port("BROKER_PORT", "8080"), _port("BROKER_HEALTH_PORT", "8081"), _port("BROKER_FEED_PORT", "8082")
    lead_port, media_port = _port("BROKER_LEAD_PORT", "8083"), _port("BROKER_MEDIA_PORT", "8084")
    egress_port = _port("BROKER_EGRESS_PORT", "8085")
    webhook_port, wake_port = _port("BROKER_WEBHOOK_PORT", "8086"), _port("BROKER_WAKE_PORT", "8087")
    stop_port = _port("BROKER_STOP_PORT", "8088")
    # The holds' port (holds.py): this broker's own holds, read by its peers.
    holds_port = _port("BROKER_HOLDS_PORT", "8089")
    ports = (port, health_port, feed_port, lead_port, media_port, egress_port, webhook_port, wake_port, stop_port, holds_port)
    if None in ports or len(set(ports)) != 10:
        log_line(event="start", result="failed",
                 reason="BROKER_PORT, BROKER_HEALTH_PORT, BROKER_FEED_PORT, BROKER_LEAD_PORT, BROKER_MEDIA_PORT, BROKER_EGRESS_PORT, BROKER_WEBHOOK_PORT, "
                        "BROKER_WAKE_PORT, BROKER_STOP_PORT and BROKER_HOLDS_PORT must be ten different ports above 1024")
        return 2
    # The peer brokers that share Claude accounts with this one (holds.py):
    # their holds are read and obeyed here. Unset: this broker's own alone.
    try:
        hold_peers = parse_hold_peers(os.environ.get("BROKER_HOLDS_PEERS", ""))
    except HoldsError as error:
        log_line(event="start", result="failed", reason=str(error)[:300])
        return 2
    plane_config = os.environ.get("BROKER_PLANE_CONFIG", "/config/plane.json")
    plane_dir = os.environ.get("BROKER_PLANE_DIR", "/plane")
    media_config = os.environ.get("BROKER_MEDIA_CONFIG", "/config/media.json")
    media_dir = os.environ.get("BROKER_MEDIA_DIR", "/media")
    linear_config = os.environ.get("BROKER_LINEAR_CONFIG", "/config/linear.json")
    linear_dir = os.environ.get("BROKER_LINEAR_DIR", "/linear")
    # The session store's relay (docs/sessions.md): unset, the route is 404.
    sessions_url = os.environ.get("BROKER_SESSIONS_URL", "")
    sessions_token_file = os.environ.get("BROKER_SESSIONS_TOKEN_FILE", "/sessions/writer_broker")
    # The egress grant (egress.py): without its configuration, no grant.
    egress_config = os.environ.get("BROKER_EGRESS_CONFIG", "/config/egress.json")
    egress_dir = os.environ.get("BROKER_EGRESS_DIR", "/egress")
    egress_app_dir = os.environ.get("BROKER_EGRESS_APP_DIR", "/egress-app")
    # The lab's numbers for the shift doctor (docs/shift-doctor.md): no file, no route.
    observe_config = os.environ.get("BROKER_OBSERVE_CONFIG", "/config/observe.json")
    # A business's admin system (docs/admin.md): no file, no route.
    admin_config = os.environ.get("BROKER_ADMIN_CONFIG", "/config/admin.json")
    admin_dir = os.environ.get("BROKER_ADMIN_DIR", "/admin")
    # A business's Google Workspace (docs/google.md): no file, no route.
    google_config = os.environ.get("BROKER_GOOGLE_CONFIG", "/config/google.json")
    google_dir = os.environ.get("BROKER_GOOGLE_DIR", "/google")
    # The lab's trace store, read for each business's own model usage (tracesread.py).
    traces_config = os.environ.get("BROKER_TRACES_CONFIG", "/config/traces.json")
    traces_dir = os.environ.get("BROKER_TRACES_DIR", "/traces")
    # The sandbox caches' store (docs/caches.md): no file, no route.
    cache_config = os.environ.get("BROKER_CACHE_CONFIG", "/config/cache.json")
    cache_dir = os.environ.get("BROKER_CACHE_DIR", "/cache")
    try:
        broker = build(config_path, accounts_dir, plane_config=plane_config, plane_dir=plane_dir, media_config=media_config, media_dir=media_dir,
                       linear_config=linear_config, linear_dir=linear_dir, sessions_url=sessions_url, sessions_token_file=sessions_token_file,
                       egress_config=egress_config, egress_dir=egress_dir, egress_app_dir=egress_app_dir, observe_config=observe_config,
                       admin_config=admin_config, admin_dir=admin_dir, google_config=google_config, google_dir=google_dir,
                       traces_config=traces_config, traces_dir=traces_dir,
                       cache_config=cache_config, cache_dir=cache_dir)
    except (OSError, ConfigError) as error:
        log_line(event="start", result="failed", reason=str(error)[:300])
        return 2
    # What survives a restart (state.py): hashes, bindings, expiry and spent
    # flags of tickets and grants, in a directory of local disk only the
    # broker reads. Unset: memory alone, as before.
    state = None
    state_dir = os.environ.get("BROKER_STATE_DIR", "")
    global PREVIOUS_STOP
    PREVIOUS_STOP = read_previous_stop(state_dir)
    if state_dir:
        state = state_file(broker, state_dir)
        if state.acquire():
            state.load()
            state.start()
            # The stop bell writes the state at once (Broker.stop_bell), so a
            # restart right after a founder's stop still holds it.
            broker.state_store = state
        else:
            state = None
    # The spend ledger (acts.py; docs/tools.md): in the state directory, one
    # synced line per step. Without it no act is made.
    if state_dir and any(site.acts is not None for site in broker.admin.sites.values()):
        ledger = SpendLedger(state_dir, log=lambda **fields: broker.log(time=_utc(time.time()), **fields))
        if ledger.open():
            broker.acts.ledger = ledger
    # Each company's own Google Cloud identity (gcp.py; docs/gcp.md): no file,
    # no identity. Its acts' ledger is in the state directory; without one,
    # no act changes anything (reads and the related change's tokens still work).
    try:
        cloud_sites = gcp.load(os.environ.get("BROKER_GCP_CONFIG", "/config/gcp.json"), {b.name for b in broker.settings.businesses})
    except (OSError, gcp.GcpConfigError) as error:
        log_line(event="start", result="failed", reason=str(error)[:300])
        return 2
    broker.events_app_dir = os.environ.get("BROKER_EVENTS_APP_DIR", "/events-app")
    # The lab's pin bot (labpins.py; docs/lab-pins.md): no file, no route.
    lab_pins_config = os.environ.get("BROKER_LAB_PINS_CONFIG", "/config/lab-pins.json")
    broker.lab_pins.app_dir = os.environ.get("BROKER_LAB_PINS_APP_DIR", "/lab-pins-app")
    broker.lab_pins.events_app_dir = broker.events_app_dir
    if lab_pins_config and os.path.exists(lab_pins_config):
        try:
            with open(lab_pins_config, encoding="utf-8") as handle:
                broker.lab_pins.config = labpins_module.parse_lab_pins_config(handle.read(), {b.name for b in broker.settings.businesses})
        except (OSError, labpins_module.LabPinsConfigError) as error:
            log_line(event="start", result="failed", reason=str(error)[:300])
            return 2
    broker.gcp = gcp.GcpDesk(cloud_sites, state_dir=state_dir, log=broker.log, note=gcp_noter(broker.book))
    gcp.install(broker.gcp)
    # The business's connections, for every surface (connections.py; docs/
    # connections.md): sent to the session store as the relay writer. The
    # configuration is optional (facts the broker's files cannot show).
    connections_config = {}
    connections_path = os.environ.get("BROKER_CONNECTIONS_CONFIG", "/config/connections.json")
    if connections_path and os.path.exists(connections_path):
        try:
            with open(connections_path, encoding="utf-8") as handle:
                connections_config = parse_connections_config(handle.read(), {b.name for b in broker.settings.businesses})
        except (OSError, ConnectionsConfigError) as error:
            log_line(event="start", result="failed", reason=str(error)[:300])
            return 2
    # The event bus (relay.py; docs/events.md): the business's sources, and
    # where their events are collected from. No file: no bus.
    events_config = None
    events_path = os.environ.get("BROKER_EVENTS_CONFIG", "/config/events.json")
    if events_path and os.path.exists(events_path):
        try:
            with open(events_path, encoding="utf-8") as handle:
                events_config = parse_events_config(handle.read(), {b.name for b in broker.settings.businesses})
        except (OSError, EventsConfigError) as error:
            log_line(event="start", result="failed", reason=f"events: {error}"[:300])
            return 2
    # VECTOR's desk started and stopped from the app (deskstarter.py; docs/desk.md, "Start and stop
    # from the app"): an owner's request from the store, carried out with the business's events App.
    if events_config is not None and events_config.starters and broker.sessions.url:
        from deskstarter import DeskStarter  # beside this file
        from tickkeeper import repos_of  # beside this file
        broker.desk_starter = DeskStarter(repos_of(broker.settings, events_config.starters), broker.events_app_dir, broker.sessions,
                                          log=lambda **fields: broker.log(time=_utc(time.time()), **fields))
    # The founders' notices out to Slack or Discord (notify.py): optional.
    notify_path = os.environ.get("BROKER_NOTIFY_CONFIG", "/config/notify.json")
    if notify_path and os.path.exists(notify_path) and broker.sessions.url:
        try:
            with open(notify_path, encoding="utf-8") as handle:
                notify_config = parse_notify_config(handle.read(), {b.name for b in broker.settings.businesses})
        except (OSError, NotifyConfigError) as error:
            log_line(event="start", result="failed", reason=str(error)[:300])
            return 2
        broker.notify = NotifySink(notify_config, os.environ.get("BROKER_ADMIN_DIR", "/admin"), broker.sessions.url, broker.sessions.token,
                                   log=lambda **fields: broker.log(time=_utc(time.time()), **fields))
    # Every pass: the acts' status reads of jobs counted at what was held
    # (acts.py ActDesk.settle_reads), then the catalogue to the store.
    reporter = ConnectionsReporter(broker, connections_config) if broker.sessions.url or broker.acts.ledger is not None else None
    server = Server((bind, port), broker)
    serving = threading.Thread(target=server.serve_forever, name="broker", daemon=True)
    # Health follows the main listener alone: a restart forgets every
    # ticket, and that is too much for a display's listener.
    health = Server((bind, health_port), Health(alive=serving.is_alive), **HEALTH_LIMITS)
    reader = Server((bind, feed_port), Reader(feeds=broker.feeds, businesses=tuple(b.name for b in broker.settings.businesses), log=broker.log),
                    **READER_LIMITS)
    # The mail keeper's record in the store, and the founders' Undo run from it (mail_ledger.py; docs/mail.md, "In the store").
    mail_ledger = MailLedger(broker.sessions, broker.mail, broker.log) if broker.mail is not None else None
    if mail_ledger is not None and broker.sessions.url:
        mail_ledger.start([b.name for b in broker.settings.businesses])
    lead = Server((bind, lead_port), LeadPort(queue=broker.lead, feeds=broker.feeds, businesses=tuple(b.name for b in broker.settings.businesses),
                                              accounts_dir=accounts_dir, log=broker.log, wakes=broker.wakes, egress=broker.egress,
                                              mail=broker.mail, admin=broker.admin, ledger=mail_ledger), **LEAD_LIMITS)
    media = Server((bind, media_port), GrantPort(MediaPort(desk=broker.media, log=broker.log), SessionPort(desk=broker.ghost_sessions, log=broker.log, acts=broker.acts,
                                                                                     tickets=broker.desk_tickets, wakes=broker.wakes,
                                                                                     relay=broker.sessions, items=callitems.CallItems(), lead=broker.lead,
                                                                                     lead_dir=accounts_dir, starter=broker.desk_starter),
                                                GooglePort(desk=broker.ghost_sessions, google=broker.google, book=broker.book, log=broker.log),
                                                GcpPort(desk=broker.ghost_sessions, cloud=broker.gcp, log=broker.log)),
                   **MEDIA_LIMITS)
    egress_listener = Server((bind, egress_port), EgressPort(desk=broker.egress, log=broker.log), **EGRESS_LIMITS)
    # Plane's webhooks (webhook.py): the lab lets in Plane's worker only.
    webhook_listener = Server((bind, webhook_port), WebhookPort(sites=broker.plane.sites, secret_dir=broker.plane.token_dir, wakes=broker.wakes,
                                                                log=broker.log), **WEBHOOK_LIMITS)
    # The heartbeat's bell (webhook.py): the lab lets in the timer pool only.
    wake_listener = Server((bind, wake_port), WakePort(broker=broker), **WakePort.WAKE_LIMITS)
    stop_listener = Server((bind, stop_port), StopPort(broker=broker, token_file=os.environ.get("BROKER_STOP_TOKEN_FILE", "")), **StopPort.LIMITS)
    # The holds' listener (holds.py): the lab lets in the peer brokers only.
    holds_listener = Server((bind, holds_port), HoldsPort(broker.holds, log=broker.log), **READER_LIMITS)
    stop = threading.Event()
    # As process 1 in a container, Python ignores SIGTERM unless asked.
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_args: stop.set())
    serving.start()
    threading.Thread(target=health.serve_forever, name="health", daemon=True).start()
    threading.Thread(target=reader.serve_forever, name="reader", daemon=True).start()
    threading.Thread(target=lead.serve_forever, name="lead", daemon=True).start()
    threading.Thread(target=media.serve_forever, name="media", daemon=True).start()
    threading.Thread(target=egress_listener.serve_forever, name="egress", daemon=True).start()
    threading.Thread(target=webhook_listener.serve_forever, name="webhook", daemon=True).start()
    threading.Thread(target=wake_listener.serve_forever, name="wake", daemon=True).start()
    threading.Thread(target=stop_listener.serve_forever, name="stop", daemon=True).start()
    threading.Thread(target=holds_listener.serve_forever, name="holds_port", daemon=True).start()
    # Each peer's holds every half minute, and what ended swept (holds.py).
    HoldsPuller(broker.holds, hold_peers, broker.hold_owners, log=broker.log).start()
    # The tick's bell from the store: a person's choice on a card (bell.py).
    if broker.sessions.url:
        StoreBell(broker.sessions.url, broker.sessions.token, [b.name for b in broker.settings.businesses], broker.wakes,
                  log=lambda **fields: broker.log(time=_utc(time.time()), **fields)).start()
    # The event bus: each business's events at the relay and its Pub/Sub
    # subscriptions, written to the store, then routed (relay.py, pubsub.py).
    # Needs the store: it is the bus. One router for both, with the alerts'
    # tickets and their escalation.
    if events_config is not None and broker.sessions.url:
        broker.event_router = EventRouter(broker, events_config, broker.event_tickets)
        RelayFollower(broker, events_config, os.environ.get("BROKER_EVENTS_KEY_DIR", "/events"), state_dir=state_dir,
                      app_dir=os.environ.get("BROKER_EVENTS_APP_DIR", "/events-app"), router=broker.event_router).start()
        # What the registry says the system sets up (eventsetup.py): topics,
        # subscriptions, the alert channel and policy kinds, before and beside the pulls.
        from eventsetup import EventSetup  # beside this file
        EventSetup(broker, events_config, broker.gcp.site, gcp.access_token, clock=time.time).start()
        from pubsub import start_pullers  # beside this file
        start_pullers(broker, events_config, broker.event_router, state_dir=state_dir)
        broker.event_router.start()
        for business, name, waits_for in events_config.off_sources():
            log_line(time=_utc(time.time()), event="event_pubsub", result="off", business=business, source=name, waits_for=waits_for)
    # The tick keeper (tickkeeper.py; docs/events.md, "The tick keeper"):
    # for each business whose events configuration says `tick_keeper: true`,
    # its events App starts heartbeat.yml again when no tick has started for
    # 15 minutes. Independent of the relay: it needs only the App's files.
    if events_config is not None and events_config.keepers:
        from tickkeeper import TickKeeper, notice_event, repos_of  # beside this file
        from relay import append as relay_append  # beside this file

        def keeper_notice(business: str, line: str, at: float) -> None:
            if broker.sessions.url:
                relay_append(broker, business, [notice_event(line, at)])
        TickKeeper(repos_of(broker.settings, events_config.keepers), broker.events_app_dir,
                   log=lambda **fields: broker.log(time=_utc(time.time()), **fields), notice=keeper_notice).start()
    if broker.desk_starter is not None:
        broker.desk_starter.start()
    # The lab's pin bot's clock (labpins.py PinKeeper): a dispatch of its round every 15 minutes.
    labpins_module.PinKeeper(broker.lab_pins, log=lambda **fields: broker.log(time=_utc(time.time()), **fields)).start()
    if reporter is not None:
        reporter.start()
    # Every company document in one index (documents_reporter.py; docs/sessions.md,
    # "Documents"): each indexed Google account's changed files, every 15
    # minutes, to the store. Off unless a business's `documents.index`.
    if broker.sessions.url and any(getattr(site, "documents_index", False) for site in broker.google.sites.values()):
        DocumentsReporter(broker).start()
    if broker.notify is not None:
        broker.notify.start()
    # Pages (docs/pages.md): the business's page sources, read for the store.
    # Where each business's live view opens a page (BROKER_PAGES_VIEW,
    # {"<business>": "https://<its live view>"}), for the "Live page" link on its tracker items.
    page_views = parse_page_views(os.environ.get("BROKER_PAGES_VIEW", ""), {b.name for b in broker.settings.businesses})
    if page_views is None:
        log_line(event="start", result="failed", reason="BROKER_PAGES_VIEW is {\"<business>\": \"https://…\"} for this broker's businesses")
        return 2
    if broker.sessions.url and (any(q.page for site in broker.admin.sites.values() for q in site.queries)
                                or any(getattr(site, "pages", None) for site in broker.google.sites.values()) or page_views):
        from pagereads import PageReader  # beside this file
        PageReader(broker.sessions, broker.admin, log_line, google=broker.google, plane=broker.plane, views=page_views, mail=broker.mail).start()
    media_businesses = sorted(broker.media.config.businesses) if broker.media.config else []
    log_line(time=_utc(time.time()), event="start", result="listening", previous_stop=PREVIOUS_STOP, port=port, health_port=health_port, feed_port=feed_port, lead_port=lead_port,
             media_port=media_port, egress_port=egress_port, webhook_port=webhook_port, wake_port=wake_port, stop_port=stop_port, holds_port=holds_port,
             hold_peers=list(hold_peers), holds=broker.holds.counts(time.time()), audience=broker.settings.audience, businesses=sorted(b.name for b in broker.settings.businesses),
             plane=sorted(broker.plane.sites), media=media_businesses, linear=sorted(broker.linear.sites),
             linear_credentials={name: broker.linear.credential_kind(name) for name in sorted(broker.linear.sites)},
             plane_ghost_tokens={name: broker.plane.ghost_tokens(name) for name in sorted(broker.plane.sites)},
             credentials=broker.credentials_line(),
             sessions=bool(broker.sessions.url), observe=list(broker.observe_desk.config.businesses) if broker.observe_desk.config else [],
             session_grants=sorted(broker.settings.sessions.purposes) if broker.settings.sessions and broker.sessions.url else [],
             egress=sorted(broker.egress.purposes_by_business()), google=sorted(broker.google.sites), state=bool(state),
             events=events_config.relay_businesses() if events_config is not None and broker.sessions.url else [],
             event_pulls=[f"{b}/{s.name}" for b, s in events_config.held_sources()] if events_config is not None and broker.sessions.url else [],
             tick_keeper=list(events_config.keepers) if events_config is not None else [])
    stop.wait()
    stop_serving((health, reader, lead, media, egress_listener, webhook_listener, wake_listener, stop_listener, holds_listener, server), state)
    mark_stopped(state_dir)
    log_line(time=_utc(time.time()), event="stop")
    return 0


def stop_serving(listeners, state, drain_seconds: float = DRAIN_SECONDS, flush_seconds: float = 2.0) -> None:
    """At shutdown: stop taking requests, let those in flight be answered
    (at most `drain_seconds`), and only then write the state one last time
    (waited for at most `flush_seconds`: a stalled disk never holds up the
    exit). Until 2026-12-02 the last write came first, so a ticket made, or
    redeemed, between it and the listeners' end was not in the file: a
    ticket its job never got to redeem, or one spent whose answer never
    arrived. Both within the pod's grace period (10 seconds)."""
    for listener in listeners:
        listener.shutdown()
    for listener in listeners:
        listener.server_close()
    deadline = time.monotonic() + drain_seconds
    for listener in listeners:
        listener.drain(max(0.0, deadline - time.monotonic()))
    if state is not None:
        state.flush(flush_seconds)


if __name__ == "__main__":
    sys.exit(main())
